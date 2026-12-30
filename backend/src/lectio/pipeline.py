"""讲义生成的三阶段流水线 + 讲稿阶段。

    阶段① 逐页出初稿     文字量不足的页才调用视觉模型
    阶段② 提取每页主题    为阶段③ 提供跨页语义锚点
    阶段③ 前后页衔接优化  只做衔接，不改内容
    阶段④ 改写成口播讲稿  按节控时（每一节不超过 N 分钟），借自 speaker 的语速预算模型
    （可选）质量自检      对照文字层原文找茬，输出待复核清单

为什么分三步而不是一次生成整篇
------------------------------
原系统（网页版）验证过的结论：一次性生成整篇讲义容易出现信息割裂、
逻辑不连贯。分开之后每步只解决一个问题：
    ① 保证单页信息完整（看图看全）
    ② 把每页压成一句话，作为跨页的语义锚点
    ③ 只做衔接，不碰内容
    ④ 只做「书面 → 口语 + 控时」，不增删知识点

讲义和讲稿为什么要分开
----------------------
**讲义是给人看的**：可以分点、可以回看、不关心读出来多久。
**讲稿是给人念的**：必须口语、短句，而且**必须卡在时间里**——
不控时的讲稿，50 页能讲出 90 分钟的视频。所以阶段④ 会先按节算好
每页的字数预算（`pacing.py`），再让模型按预算写；超得多的页再压一次。

断点续跑
--------
每个阶段都会查缓存：已经产出过的页面直接跳过。
缓存按阶段粒度记录（`note` / `topic` / `note_final` / `script` 各自独立），
所以「只重跑第 12 页的讲稿」不会连带把它的主题和衔接一起清掉。
"""

from __future__ import annotations

import concurrent.futures as futures
import inspect
import re
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from . import contracts, knowledge, pacing, prompts, providers
from .cache import Cache
from .config import RunConfig, needs_vision
from .llm import ApiError, BudgetExceeded, LLMClient
from .models import Slide
from .textutil import clean_note, clean_script, shrink_for_api, speech_symbols

#: 每完成多少页落一次盘。太小会让磁盘 IO 变频繁，太大会丢更多进度。
FLUSH_EVERY = 5

#: 上一页结尾取多少个字，用来给模型做衔接提示。
PREV_TAIL_CHARS = 80

#: 同一阶段连续多少页无一成功地连续失败即触发熔断，避免账号欠费/服务宕机时空跑几十页
FATAL_CONSECUTIVE = 5
_FATAL_HTTP_STATUSES = (401, 402, 403, 404)
_FATAL_ERR_RE = re.compile(
    r"InvalidApiKey|Arrearage|AccessDenied|InsufficientBalance|"
    r"非本机服务地址必须使用\s*https|目标地址不允许",
    re.IGNORECASE,
)


class FatalStageError(RuntimeError):
    """阶段执行中遇到鉴权/欠费/地址错误或连续熔断，提前停止整条流水线。"""


def is_fatal_llm_error(err: Exception) -> bool:
    """判断错误是否属于无法自愈的全局配置/鉴权/欠费错误（单次即应熔断停止）。"""
    if isinstance(err, ValueError):
        return True
    status = getattr(err, "status", None)
    if status in _FATAL_HTTP_STATUSES:
        return True
    return bool(_FATAL_ERR_RE.search(str(err)))


class StageRunner:
    """带缓存与落盘的阶段执行器。

    把「跳过已完成的页」「每 N 页落盘」「记录失败」这几件事收在一处，
    各个阶段只关心自己的业务逻辑。
    """

    def __init__(self, cache: Cache | None, total: int, label: str,
                 stage: str, verbose: bool = True,
                 only_pages: set[int] | None = None) -> None:
        self.cache = cache
        self.only_pages = only_pages
        self.total = total
        self.label = label
        self.stage = stage
        self.verbose = verbose
        self.skipped = 0
        self.done = 0
        self._lock = threading.Lock()
        self._since_flush = 0
        self._consecutive_failures = 0
        self._abort_reason = ""

    @property
    def aborted(self) -> bool:
        return bool(self._abort_reason)

    @property
    def abort_reason(self) -> str:
        return self._abort_reason

    def record_error(self, err: Exception) -> bool:
        """记录一次单页失败；命中致命错误或连续失败达到阈值时立刻熔断。"""
        msg = str(err).strip()[:240] or type(err).__name__
        with self._lock:
            self._consecutive_failures += 1
            if not self._abort_reason and (
                is_fatal_llm_error(err) or self._consecutive_failures >= FATAL_CONSECUTIVE
            ):
                self._abort_reason = msg
            return bool(self._abort_reason)

    def raise_if_aborted(self) -> None:
        if not self._abort_reason:
            return
        if self.verbose:
            print(
                f"  ⏹ {self.label}遇到致命或连续错误，已提前停止（跳过剩余页）：{self._abort_reason}",
                file=sys.stderr,
                flush=True,
            )
        raise FatalStageError(f"{self.label}提前停止：{self._abort_reason}")

    def should_skip(self, slide: Slide, fields: tuple[str, ...], stale=None) -> bool:
        """判断这一页能否跳过。

        两种情况都跳过：
        1. 缓存里有非空产物 → 直接用
        2. 之前试过但失败了 → 不自动重试

        第 2 条很关键：配上 401 这类不会自愈的错误，
        如果失败页每次都重试，重跑一次就白烧一轮 API。
        教师想重试失败页时用 --retry-failed 显式要求。

        `stale(page)` 是**额外的作废判断**：返回 True 表示「缓存里的产物
        虽然非空，但已经不适用了」（典型场景：教师改了 `--section-minutes`，
        每页的字数预算跟着变，旧的讲稿不能再复用）。作废时产物不复用、
        重新生成，但「失败页不重试」的规则照旧。

        `only_pages`（--pages）：没选中的页一律跳过，缓存里有什么就用什么。
        """
        if self.only_pages is not None and slide.index not in self.only_pages:
            if self.cache is not None:
                self.cache.apply_to_slide(slide, fields)
            with self._lock:
                self.skipped += 1
            return True

        if self.cache is None:
            return False

        if stale is not None and stale(self.cache.get_page(slide.index)):
            return self._skip_failed(slide)

        if self.cache.apply_to_slide(slide, fields):
            with self._lock:
                self.skipped += 1
            return True

        return self._skip_failed(slide)

    def _skip_failed(self, slide: Slide) -> bool:
        """「这个阶段的这一页试过且失败了」→ 跳过，并保留缓存里的报错原因供下游与报告使用。"""
        if (self.cache is not None
                and self.cache.was_attempted(slide.index, self.stage)
                and self.cache.failed_stages(slide.index)):
            cached_error = str(self.cache.get_page(slide.index).get("error") or "")
            if cached_error and not slide.error:
                slide.error = cached_error
            with self._lock:
                self.skipped += 1
            return True
        return False

    def finish_one(self, slide: Slide, ok: bool) -> None:
        """一页处理完，写缓存并视情况落盘。"""
        if ok:
            with self._lock:
                self._consecutive_failures = 0
        if self.cache is None:
            return
        with self._lock:
            self.cache.put_page(slide)
            self.cache.mark_attempted(slide.index, self.stage, ok)
            if ok:
                self.cache.set_prompt_version(
                    slide.index, self.stage, prompts.stage_version(self.stage))
            self.done += 1
            self._since_flush += 1
            need_flush = self._since_flush >= FLUSH_EVERY
            if need_flush:
                self._since_flush = 0
                self.cache.save()
        if self.verbose and need_flush:
            progress = self.done + self.skipped
            print(f"    进度 {progress}/{self.total}", file=sys.stderr)

    def finalize(self) -> None:
        """阶段收尾：补一次落盘 + 打印统计。"""
        if self.cache is not None:
            self.cache.save()
        if self.verbose and self._since_flush > 0:
            progress = self.done + self.skipped
            print(f"    进度 {progress}/{self.total}", file=sys.stderr)
            self._since_flush = 0
        if self.verbose and self.skipped:
            print(f"    复用缓存 {self.skipped} 页")


# ---------------------------------------------------------------- 输出规则

def generate_checked(call, prompt: str, check, retry: bool = True, accept=None):
    """生成 → 按输出规则检查 → 违规就带着原因重写一次。返回 (文本, 仍未解决的违规)。

    - `call(prompt)` 发请求并返回清洗后的文本；
    - `check(text)` 返回违规说明列表（空 = 合格）；
    - `accept(text)` 是采用重写稿的额外条件（讲稿用它保证重写后字数还在预算内）。

    重写稿只有在**违规更少**时才采用。预算到顶的异常照常往外抛；
    重写时的其它失败（超时、限流）不算这一页失败，留用第一版。
    """
    text = call(prompt)
    issues = check(text) if text else []
    if not issues or not retry:
        return text, issues
    try:
        second = call(prompt + contracts.feedback(issues, text))
    except BudgetExceeded:
        raise
    except Exception:
        return text, issues
    if not second:
        return text, issues
    second_issues = check(second)
    if len(second_issues) < len(issues) and (accept is None or accept(second)):
        return second, second_issues
    return text, issues


def _note_issues(slide: Slide, stage: str, issues: list[str]) -> None:
    if issues:
        slide.contract_issues[stage] = issues
    else:
        slide.contract_issues.pop(stage, None)


# ---------------------------------------------------------------- 阶段①

_adapt_text_only_slide_prompt = prompts.adapt_text_only_slide_prompt


def _resolve_page_type(slide: Slide, total_pages: int, *, include_note: bool = False) -> str:
    """确定单页的 6 分类标签（优先保留外部已指定的合法分类，否则按特征实时归类）。"""
    preset = str(slide.page_type or "").strip()
    if preset in pacing.PAGE_CATEGORY_LABELS:
        return preset
    note_text = slide.body if include_note else ""
    kind = pacing.classify_page_category(
        slide.index,
        total_pages,
        slide.raw_text or "",
        has_figure=bool(slide.has_figure),
        note_text=note_text,
    )
    slide.page_type = kind
    return kind


def stage1_notes(
    slides: list[Slide],
    client: LLMClient,
    cfg: RunConfig,
    cache: Cache | None = None,
    verbose: bool = True,
) -> float:
    """逐页生成讲义初稿。返回耗时（秒）。

    分流策略是省钱的关键：先归类页面（封面 / 大纲 / 目录 / 正文纯文 / 正文纯图 / 正文图文），
    再按页面类型与是否读图组装对应专属提示词；实测第1章 28 页里只有少量页面需要看图，
    其余文字量充足且无内容图的页直接走文本请求，省掉图片上传。
    """
    t0 = time.time()
    runner = StageRunner(cache, len(slides), "阶段①", "stage1_notes", verbose,
                         only_pages=cfg.only_pages)
    client.stage = "stage1_notes"
    total_pages = max((s.index for s in slides), default=len(slides))

    def work(s: Slide) -> None:
        if runner.aborted:
            return
        page_type = _resolve_page_type(s, total_pages)
        if runner.should_skip(s, ("note",)):
            return

        # 走不走读图看文字层（raw）；给模型当依据的原文用 source_text（读图识别过就是识别结果）
        raw = (s.raw_text or "").strip()
        use_vision = bool(cfg.vision_decision(raw, s.has_figure) and s.image_path)
        prompt = prompts.build_slide_prompt(
            s.source_text, page_type=page_type, use_vision=use_vision)

        page_t0 = time.time()
        ok = True
        try:
            if use_vision:
                img = shrink_for_api(Path(s.image_path))
                s.note, issues = generate_checked(
                    lambda p: clean_note(client.chat_with_image(cfg.vision_model, p, img)),
                    prompt, contracts.check_note, cfg.contract_retry)
                s.used_vision = True
            else:
                # 文字量足够且无内容图：不传图，直接走文本模型与对应纯文字/非正文分类提示词。
                s.note, issues = generate_checked(
                    lambda p: clean_note(client.chat_text(cfg.text_model, p)),
                    prompt,
                    contracts.check_note, cfg.contract_retry)
                s.used_vision = False
            _note_issues(s, "stage1_notes", issues)
        except BudgetExceeded:
            ok = None                   # 整次运行要停：这一页不算失败，也不写缓存
            raise
        except Exception as e:
            ok = False
            s.error = str(e)[:300]
            # 失败就留空，**不要把原文写进 note**。以前这里是 `s.note = raw`：
            # 原文非空，会被缓存当成"这一页已有初稿"，于是 --retry-failed 只重跑主题和衔接，
            # 读图那一步再也不会调用，最后产出的是"润色过的 PPT 原文"。
            # 不丢内容由 `Slide.body` 保证：note 为空时它自己退到 raw_text。
            s.note = ""
            runner.record_error(e)
        finally:
            s.seconds = round(time.time() - page_t0, 2)
            if ok is not None:
                runner.finish_one(s, ok)

    try:
        with futures.ThreadPoolExecutor(max_workers=cfg.workers) as pool:
            list(pool.map(work, slides))
    finally:
        runner.finalize()               # 中途停下（预算到顶）也要把已完成的页落盘
    runner.raise_if_aborted()
    return time.time() - t0


# ---------------------------------------------------------------- 阶段②

def stage2_topics(
    slides: list[Slide],
    client: LLMClient,
    cfg: RunConfig,
    cache: Cache | None = None,
    verbose: bool = True,
) -> float:
    """为每页讲义提取一句话主题。返回耗时（秒）。"""
    t0 = time.time()
    runner = StageRunner(cache, len(slides), "阶段②", "stage2_topics", verbose,
                         only_pages=cfg.only_pages)
    client.stage = "stage2_topics"

    def work(s: Slide) -> None:
        if runner.aborted:
            return
        if not s.note:
            s.topic = ""
            return
        if runner.should_skip(s, ("topic",)):
            return
        ok = True
        try:
            topic, _ = generate_checked(
                lambda p: client.chat_text(cfg.text_model, p,
                                           temperature=0.2, max_tokens=200).strip(),
                prompts.PROMPT_TOPIC.format(text=s.note[:2000]),
                contracts.check_topic, cfg.contract_retry)
            s.topic = topic.replace("\n", " ")[:120]
        except BudgetExceeded:
            ok = None                   # 整次运行要停：这一页不算失败，也不写缓存
            raise
        except Exception as e:
            ok = False
            s.topic = ""
            s.error = (s.error + " | " + str(e))[:300]
            runner.record_error(e)
        finally:
            if ok is not None:
                runner.finish_one(s, ok)

    try:
        with futures.ThreadPoolExecutor(max_workers=cfg.workers) as pool:
            list(pool.map(work, slides))
    finally:
        runner.finalize()               # 中途停下（预算到顶）也要把已完成的页落盘
    runner.raise_if_aborted()
    return time.time() - t0


# ---------------------------------------------------------------- 阶段③

def stage3_coherence(
    slides: list[Slide],
    client: LLMClient,
    cfg: RunConfig,
    cache: Cache | None = None,
    verbose: bool = True,
) -> float:
    """结合前后页主题给讲义补开头、结尾的过渡句。返回耗时（秒）。

    模型只写两句过渡（`开头：……` / `结尾：……`），正文由程序原样拼回去。
    以前让模型改写整段讲义，再查长度比例，正文还是会被换说法、补内容。
    """
    t0 = time.time()
    topics = [s.topic for s in slides]
    runner = StageRunner(cache, len(slides), "阶段③", "stage3_coherence", verbose,
                         only_pages=cfg.only_pages)
    client.stage = "stage3_coherence"
    cur_stage3_ver = prompts.stage_version("stage3_coherence")

    def work(pair: tuple[int, Slide]) -> None:
        if runner.aborted:
            return
        i, s = pair
        if not s.note:
            s.note_final = s.note
            return
        stale = lambda page: bool(page.get("note_final")) and bool(
            (page.get("prompt_versions") or {}).get("stage3_coherence")
        ) and (page.get("prompt_versions") or {}).get("stage3_coherence") != cur_stage3_ver
        if runner.should_skip(s, ("note_final",), stale=stale):
            return

        prev_topic = topics[i - 1] if i > 0 and topics[i - 1] else "无（当前为第一页）"
        next_topic = (topics[i + 1]
                      if i + 1 < len(slides) and topics[i + 1]
                      else "无（当前为最后一页）")
        ok = True
        try:
            reply, issues = generate_checked(
                lambda p: (client.chat_text(
                    cfg.text_model, p, temperature=0.3, max_tokens=512) or "").strip(),
                prompts.PROMPT_COHERENCE.format(
                    prev_topic=prev_topic, current_note=s.note, next_topic=next_topic),
                contracts.check_transitions, cfg.contract_retry)
            head, tail = contracts.usable_transitions(reply)
            s.note_final = contracts.compose_transitions(s.note, head, tail)
            _note_issues(s, "stage3_coherence", issues)
        except BudgetExceeded:
            ok = None                   # 整次运行要停：这一页不算失败，也不写缓存
            raise
        except Exception as e:
            ok = False
            s.note_final = s.note
            s.error = (s.error + " | " + str(e))[:300]
            runner.record_error(e)
        finally:
            if ok is not None:
                runner.finish_one(s, ok)

    try:
        with futures.ThreadPoolExecutor(max_workers=cfg.workers) as pool:
            list(pool.map(work, list(enumerate(slides))))
    finally:
        runner.finalize()               # 中途停下（预算到顶）也要把已完成的页落盘
    runner.raise_if_aborted()
    return time.time() - t0


# ---------------------------------------------------------------- 阶段④

def _script_max_tokens(char_budget: int) -> int:
    """给讲稿留多少输出 token。

    中文一个 token 大约对应 1~1.5 个字，按预算的 2 倍给，再兜一个下限，
    避免预算小的页被截断（截断的讲稿比超预算更糟）。
    """
    return max(512, min(4096, int(max(0, char_budget) * 2) + 256))


SCRIPT_CHECK_STAGE = "script_check"


def check_script_sentences(client: LLMClient, cfg: RunConfig, slide: Slide,
                           text: str, prompt: str) -> tuple[str, list[str]]:
    """成稿检查：讲稿按句编号交给模型，挑出编造、扯远、凑字数的句子。

    返回 (处理后的讲稿, 记给老师看的条目)。要删的不超过四成就直接删掉；
    超过就说明这一版整体跑偏了，带着这些句子整页重写一次。
    检查本身出错（网络、回答不是 JSON）时讲稿原样保留，不能乱删。
    """
    sentences = contracts.split_sentences(text)
    shown = [pacing.strip_pause_marks(x).strip() for x in sentences]
    index = [i for i, x in enumerate(shown) if x]
    if len(index) < 2:
        return text, []
    try:
        reply = client.chat_text(
            cfg.text_model,
            prompts.build_script_check_prompt([shown[i] for i in index], slide.body, slide.source_text),
            temperature=0.1, max_tokens=512)
    except BudgetExceeded:
        raise
    except Exception:
        return text, []
    flagged = contracts.parse_script_check(reply, len(index))
    if not flagged:
        return text, []
    drop = {index[no - 1]: why for no, why in flagged.items()}
    notes = [f"{why}：{shown[i]}" for i, why in sorted(drop.items())]
    if len(drop) <= max(1, int(len(index) * contracts.SCRIPT_CHECK_MAX_DROP)):
        kept = "".join(x for i, x in enumerate(sentences) if i not in drop).strip()
        if kept:
            return kept, [f"删去 {len(drop)} 句：{n}" for n in notes]
        return text, notes
    try:
        second = clean_script(client.chat_text(
            cfg.text_model,
            prompt + contracts.feedback(
                [f"这句{why}，不要再写这类内容：{shown[i]}" for i, why in sorted(drop.items())], text),
            temperature=0.4, max_tokens=_script_max_tokens(slide.char_budget)))
    except BudgetExceeded:
        raise
    except Exception:
        second = ""
    if second.strip():
        return second, [f"整页重写过，原稿 {len(drop)} 句有问题：{n}" for n in notes]
    return text, notes


def audit_pacing(
    slides: list[Slide],
    *,
    section_minutes: float,
    chars_per_min: float,
    level: int,
    chapter_minutes: float,
    knowledge_points: dict[str, Any] | None = None,
) -> pacing.PacingReport:
    """调用 `pacing.audit`，兼容是否支持 `knowledge_points` 参数的不同版本与测试桩。"""
    kwargs: dict[str, Any] = {
        "section_minutes": section_minutes,
        "chars_per_min": chars_per_min,
        "level": level,
        "chapter_minutes": chapter_minutes,
    }
    if knowledge_points is not None:
        try:
            sig = inspect.signature(pacing.audit)
            accepts_kp = (
                "knowledge_points" in sig.parameters
                or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())
            )
        except (TypeError, ValueError):
            accepts_kp = False
        if accepts_kp:
            kwargs["knowledge_points"] = knowledge_points
    return pacing.audit(slides, **kwargs)


def _is_real_llm_client(client: Any) -> bool:
    """区分真实 `lectio.llm.LLMClient` 与单测里的 FakeLLM，避免额外消耗固定队列响应。"""
    if client is None or getattr(client, "_is_fake", False):
        return False
    if getattr(client, "_allow_auto_knowledge", False):
        return True
    return type(client).__module__ == "lectio.llm" and hasattr(client, "chat")


def _ensure_text_layer_for_knowledge(slides: list[Slide], out_dir: Path) -> None:
    """首次运行尚未落盘 `report.json` / `文字层.md` 时，补一份 `文字层.md` 供 `knowledge` 识别节与总页数。"""
    if (out_dir / "report.json").exists() or (out_dir / "文字层.md").exists():
        return
    out_dir.mkdir(parents=True, exist_ok=True)
    title = out_dir.name
    lines = [f"# {title}（文字层抽取结果）\n"]
    for s in slides:
        lines.append(f"\n---\n\n## 第 {s.index} 页\n")
        lines.append((s.raw_text or "（文字层为空）") + "\n")
    (out_dir / "文字层.md").write_text("\n".join(lines), encoding="utf-8")


def ensure_knowledge_points(
    slides: list[Slide],
    client: Any,
    cfg: RunConfig,
    out_dir: Path,
    *,
    force_regen: bool = False,
    cache: Cache | None = None,
    verbose: bool = True,
) -> dict[str, Any]:
    """在讲义完成后确保 `知识点.json` 已就绪（老师改过的 `source == 'edited'` 绝不覆盖）。"""
    saved = knowledge._read_saved(out_dir)
    if saved is not None:
        if saved.get("source") == "edited" or not force_regen:
            _ensure_text_layer_for_knowledge(slides, out_dir)
            return knowledge.load(out_dir)
    elif (
        cache is not None
        and cache.data.get("knowledge_attempted")
        and not force_regen
        and not cfg.retry_failed
    ):
        _ensure_text_layer_for_knowledge(slides, out_dir)
        return knowledge.load(out_dir)

    _ensure_text_layer_for_knowledge(slides, out_dir)
    note_pages = [
        SimpleNamespace(index=s.index, text=s.body)
        for s in slides
        if (s.body or "").strip()
    ]
    if note_pages and _is_real_llm_client(client):
        prev_stage = getattr(client, "stage", "")
        client.stage = "knowledge"
        if verbose:
            print("\n[知识点] 自动抽取本章知识点与页码映射 ...")
        try:
            res = knowledge.generate(client, cfg.text_model, out_dir, note_pages)
            if verbose:
                print(f"  完成，共抽取 {res.get('points', 0)} 个知识点")
        except BudgetExceeded:
            raise
        except Exception as e:
            if verbose:
                print(f"  ⚠️ 自动抽取知识点未完成（不影响主流程）：{e}", file=sys.stderr)
        finally:
            client.stage = prev_stage
            if cache is not None:
                cache.data["knowledge_attempted"] = True
                cache.save()
    return knowledge.load(out_dir)


def stage4_scripts(
    slides: list[Slide],
    client: LLMClient,
    cfg: RunConfig,
    cache: Cache | None = None,
    verbose: bool = True,
) -> tuple[float, pacing.PacingReport]:
    """把讲义改写成按节控时的口播讲稿。返回 (耗时, 时长审计)。

    这一步和前面三个阶段的分工：
    - 前面三个阶段保证「内容对、讲得全」；
    - 这一步只做两件事：**换成口语**、**卡进时间**。知识点不增不减。

    控时的做法（借自 speaker）：
    1. 先按节算预算（纯计算，写在 `slide.char_budget` 上）。预算是上限：
       每页还按讲义字数 × 1.5 封顶，内容少的页不会分到一大笔要它填满的字数；
    2. 预算写进提示词，让模型一次写到位；
    3. 写超 10% 以上的页，再做一次**定向压缩**（只压这一页，不重写全篇）；
    4. 讲得短不再补写（`cfg.fill_to_budget` 打开才补）；
    5. 打开质量检查时，成稿再对照讲义查一遍，编造、扯远、凑字数的句子删掉。
    """
    t0 = time.time()

    kp = cfg.knowledge_points
    if kp is None and cfg.section_level == 4 and cfg.out_dir is not None:
        kp = knowledge.load(cfg.out_dir)

    # 1) 先算预算。这一步是确定性的，跑在并发之前，保证每页拿到的预算一致。
    initial_report = audit_pacing(
        slides, section_minutes=cfg.section_minutes,
        chars_per_min=cfg.speech_rate, level=cfg.section_level,
        chapter_minutes=cfg.chapter_minutes,
        knowledge_points=kp if cfg.section_level == 4 else None,
    )

    runner = StageRunner(cache, len(slides), "阶段④", "stage4_scripts", verbose,
                         only_pages=cfg.only_pages)
    client.stage = "stage4_scripts"

    # 2) 每页在「本节」里的位置，以及上一页的结尾，用于衔接
    place: dict[int, tuple[int, int]] = {}
    if initial_report.sections:
        for sec in initial_report.sections:
            for i, page_no in enumerate(sec.pages, start=1):
                place[page_no] = (i, len(sec.pages))
    else:
        for _, members in pacing.assign_sections(slides, cfg.section_level):
            for i, s in enumerate(members, start=1):
                place[s.index] = (i, len(members))
    order = {s.index: i for i, s in enumerate(slides)}
    total_pages = max((s.index for s in slides), default=len(slides))
    style_hint = providers.script_style_block()
    style_hash = prompts.fingerprint(style_hint) if style_hint else ""
    cur_stage4_ver = prompts.stage_version("stage4_scripts")

    def work(s: Slide) -> None:
        if runner.aborted:
            return
        if not s.body:
            return
        # 阶段①（常见如视觉读图）失败且无讲义正文时，不拿残缺文字层原文硬凑出假讲稿
        if s.error and not s.note and not s.note_final:
            return
        page_type = _resolve_page_type(s, total_pages, include_note=True)
        # 预算变了、讲稿提示词升级了、或教师切换了讲稿风格/自定义提示词 → 自动重写讲稿
        def stale(page: dict[str, Any]) -> bool:
            if not page.get("script"):
                return False
            if page.get("char_budget") not in (None, 0, s.char_budget):
                return True
            if str(page.get("script_style_hash") or "") != style_hash:
                return True
            pv = (page.get("prompt_versions") or {}).get("stage4_scripts")
            return bool(pv) and pv != cur_stage4_ver

        if runner.should_skip(s, ("script", "script_clean"), stale=stale):
            return

        page_in_section, section_pages = place.get(s.index, (1, 1))
        prev_tail = ""
        i = order.get(s.index, 0)
        if i > 0:
            prev = slides[i - 1]
            prev_text = prev.script or prev.note_final or prev.note or ("" if prev.error else prev.body)
            prev_tail = prev_text[-PREV_TAIL_CHARS:]

        page_t0 = time.time()
        ok = True
        try:
            prompt = prompts.build_script_prompt(
                note=s.body,
                raw_text=s.source_text,
                section=s.section,
                page=s.index,
                page_in_section=page_in_section,
                section_pages=section_pages,
                prev_tail=prev_tail,
                char_budget=s.char_budget,
                max_pauses=pacing.MAX_PAUSES_PER_PAGE,
                style_hint=style_hint,
                page_type=page_type,
            )
            text = clean_script(client.chat_text(
                cfg.text_model, prompt,
                temperature=0.4, max_tokens=_script_max_tokens(s.char_budget)))

            chars = pacing.count_spoken_chars(text)

            # 3a) 超预算的页压一次。压完更长就保留原稿 —— 压缩本身也会翻车。
            if s.char_budget and chars > s.char_budget * pacing.OVERRUN_TOLERANCE:
                shorter = clean_script(client.chat_text(
                    cfg.text_model,
                    prompts.build_compress_prompt(text, s.char_budget),
                    temperature=0.2, max_tokens=_script_max_tokens(s.char_budget)))
                if shorter and pacing.count_spoken_chars(shorter) < chars:
                    text = shorter
                    s.compressed = True
                    chars = pacing.count_spoken_chars(text)

            # 3b) 讲得短默认不再强行扩写凑字（避免把短页反复车轱辘改写）；仅当显式开启 fill_to_budget 时补写一次。
            do_fill = bool(cfg.fill_to_budget)
            low = pacing.MIN_FILL_RATIO if do_fill else 0.0
            if (do_fill and s.char_budget
                    and chars < s.char_budget * pacing.MIN_FILL_RATIO):
                longer = clean_script(client.chat_text(
                    cfg.text_model,
                    prompts.build_expand_prompt(text, s.body, s.source_text, s.char_budget),
                    temperature=0.4, max_tokens=_script_max_tokens(s.char_budget)))
                longer_chars = pacing.count_spoken_chars(longer)
                if longer_chars > chars and longer_chars <= s.char_budget * pacing.OVERRUN_TOLERANCE:
                    text = longer
                    s.expanded = True
                    chars = longer_chars

            # 3c) 成稿后先自动收敛多余停顿标记，再按输出规则查一遍（位置词、元话语等）。
            #     违规就重写一次；重写稿要同时满足"违规更少"和"字数还在预算内"才采用。
            text = contracts.cap_pauses(text, pacing.MAX_PAUSES_PER_PAGE)
            source = s.body + "\n" + (s.source_text or "")
            issues = contracts.check_script(text, pacing.MAX_PAUSES_PER_PAGE, source)
            if issues and cfg.contract_retry:
                try:
                    second = clean_script(client.chat_text(
                        cfg.text_model, prompt + contracts.feedback(issues, text),
                        temperature=0.4, max_tokens=_script_max_tokens(s.char_budget)))
                except BudgetExceeded:
                    raise
                except Exception:
                    second = ""
                if second:
                    second = contracts.cap_pauses(second, pacing.MAX_PAUSES_PER_PAGE)
                    second_issues = contracts.check_script(
                        second, pacing.MAX_PAUSES_PER_PAGE, source)
                    if (len(second_issues) < len(issues) and contracts.within_budget(
                            second, s.char_budget, low, pacing.OVERRUN_TOLERANCE)):
                        text, issues = second, second_issues
            _note_issues(s, "stage4_scripts", issues)

            # 3d) 打开质量检查时，成稿对照讲义和原文再查一遍：
            #     编造、扯远、凑字数的句子自动删掉或整页重写；已自动处理的记录不再写入待复核。
            if cfg.quality_check:
                text, _ = check_script_sentences(client, cfg, s, text, prompt)
                text = contracts.cap_pauses(text, pacing.MAX_PAUSES_PER_PAGE)
                s.contract_issues.pop(SCRIPT_CHECK_STAGE, None)

            s.script = text
            s.script_clean = pacing.strip_pause_marks(text)
        except BudgetExceeded:
            ok = None                   # 整次运行要停：这一页不算失败，也不写缓存
            raise
        except Exception as e:
            ok = False
            s.error = (s.error + " | " + str(e))[:300]
            s.script = ""
            s.script_clean = ""
            runner.record_error(e)
        finally:
            s.seconds = round(time.time() - page_t0, 2)
            if ok is not None:
                runner.finish_one(s, ok)
                if ok and cache is not None:
                    with runner._lock:
                        cached_page = cache.get_page(s.index)
                        if style_hash:
                            cached_page["script_style_hash"] = style_hash
                        else:
                            cached_page.pop("script_style_hash", None)

    try:
        with futures.ThreadPoolExecutor(max_workers=cfg.workers) as pool:
            list(pool.map(work, slides))
    finally:
        runner.finalize()               # 中途停下（预算到顶）也要把已完成的页落盘
    runner.raise_if_aborted()
    # 4) 生成完再审计一次，这次量的是讲稿本身
    report = audit_pacing(
        slides, section_minutes=cfg.section_minutes,
        chars_per_min=cfg.speech_rate, level=cfg.section_level,
        chapter_minutes=cfg.chapter_minutes,
        knowledge_points=kp if cfg.section_level == 4 else None,
    )
    if verbose:
        n_ok = sum(1 for s in slides if s.script)
        n_zip = sum(1 for s in slides if s.compressed)
        print(f"  完成 {n_ok}/{len(slides)} 页讲稿"
              f"（其中 {n_zip} 页因超预算被压缩）")
        print(f"  {pacing.summary_line(report)}")
    return time.time() - t0, report


# ---------------------------------------------------------------- 阶段⑤

SPEECH_STAGE = "stage5_speech"


def stage5_speech(
    slides: list[Slide],
    client: LLMClient,
    cfg: RunConfig,
    cache: Cache | None = None,
    verbose: bool = True,
) -> float:
    """讲稿里带算式、符号的页，改写出一份朗读稿（`Slide.script_tts`）。返回耗时（秒）。

    只处理 `speech_symbols` 查得出问题的页：实测第 1 章 28 页里只有个位数的页需要，
    其余页讲稿阶段已经写成了能念的话，再过一遍模型只会白花钱、还可能改坏。

    朗读稿跟着讲稿走：缓存里记着它对应的讲稿指纹（`script_tts_src`），
    讲稿一变（重新生成、教师改过）旧的朗读稿就不再使用。
    改写后字数变化过大的不采用（宁可念原稿，也不念一份丢了内容的稿子）。
    """
    t0 = time.time()
    client.stage = SPEECH_STAGE
    only = cfg.only_pages
    todo: list[Slide] = []
    reused = 0

    for s in slides:
        if not s.script:
            s.script_tts, s.script_tts_src = "", ""
            continue
        src = prompts.fingerprint(s.script)
        cached = cache.get_page(s.index) if cache is not None else {}
        if cached.get("script_tts_src") == src:
            s.script_tts, s.script_tts_src = str(cached.get("script_tts") or ""), src
            reused += 1 if s.script_tts else 0
            continue
        s.script_tts, s.script_tts_src = "", ""
        if not speech_symbols(s.script):
            s.contract_issues.pop(SPEECH_STAGE, None)
            continue
        if only is not None and s.index not in only:
            continue
        if (cache is not None and cache.was_attempted(s.index, SPEECH_STAGE)
                and SPEECH_STAGE in cache.failed_stages(s.index)):
            continue                    # 试过且失败：不自动重试（--retry-failed 会清掉这个记录）
        todo.append(s)

    lock = threading.Lock()
    state = {"consecutive_failures": 0, "abort_reason": ""}

    def work(s: Slide) -> None:
        if state["abort_reason"]:
            return
        ok = True
        try:
            text, issues = generate_checked(
                lambda p: clean_script(client.chat_text(
                    cfg.text_model, p, temperature=0.2,
                    max_tokens=_script_max_tokens(pacing.count_spoken_chars(s.script)))),
                prompts.PROMPT_TERM_NORMALIZE.format(script=s.script),
                lambda t: contracts.check_speech(t, s.script), cfg.contract_retry,
                accept=lambda t: contracts.speech_length_ok(t, s.script))
            if text and contracts.speech_length_ok(text, s.script):
                s.script_tts = text
            s.script_tts_src = prompts.fingerprint(s.script)
            _note_issues(s, SPEECH_STAGE, issues)
        except BudgetExceeded:
            ok = None
            raise
        except Exception as e:
            ok = False
            s.error = (s.error + " | " + str(e)).strip(" |")[:300]
            with lock:
                state["consecutive_failures"] += 1
                if not state["abort_reason"] and (
                    is_fatal_llm_error(e) or state["consecutive_failures"] >= FATAL_CONSECUTIVE
                ):
                    state["abort_reason"] = str(e).strip()[:240] or type(e).__name__
        finally:
            if ok is not None:
                with lock:
                    if ok:
                        state["consecutive_failures"] = 0
                    if cache is not None:
                        cache.put_page(s)
                        cache.mark_attempted(s.index, SPEECH_STAGE, ok)
                        if ok:
                            cache.set_prompt_version(
                                s.index, SPEECH_STAGE, prompts.stage_version(SPEECH_STAGE))

    try:
        if todo:
            with futures.ThreadPoolExecutor(max_workers=cfg.workers) as pool:
                list(pool.map(work, todo))
    finally:
        if cache is not None:
            cache.save()
    if state["abort_reason"]:
        if verbose:
            print(
                f"  ⏹ 阶段⑤遇到致命或连续错误，已提前停止：{state['abort_reason']}",
                file=sys.stderr,
                flush=True,
            )
        raise FatalStageError(f"阶段⑤提前停止：{state['abort_reason']}")
    if verbose:
        done = sum(1 for s in todo if s.script_tts)
        print(f"  需要改写 {len(todo)} 页，完成 {done} 页"
              + (f"，复用缓存 {reused} 页" if reused else ""))
    return time.time() - t0


# ---------------------------------------------------------------- 编排

def run_pipeline(
    slides: list[Slide],
    client: LLMClient,
    cfg: RunConfig,
    cache: Cache | None = None,
    verbose: bool = True,
) -> dict[str, float]:
    """跑完整的流水线，返回各阶段耗时。

    讲稿阶段（阶段④）的时长审计结果不在这里返回 —— 它是纯计算结果，
    调用方拿 `pacing.audit(slides, ...)` 再算一次即可（幂等、零成本）。
    """
    stage_seconds: dict[str, float] = {}
    if cfg.out_dir is not None:
        pacing.apply_page_kind_overrides(slides, cfg.out_dir)

    if verbose:
        print("\n[阶段①] 逐页生成讲义初稿 ...")
    stage_seconds["stage1_notes"] = stage1_notes(slides, client, cfg, cache, verbose)
    if cache is not None:
        cache.mark_stage("stage1_notes", stage_seconds["stage1_notes"])
        cache.save()
    if verbose:
        ok = sum(1 for s in slides if s.note)
        n_vision = sum(1 for s in slides if s.used_vision)
        print(f"  完成 {ok}/{len(slides)} 页，耗时 {stage_seconds['stage1_notes']:.1f}s"
              f"（其中 {n_vision} 页用了视觉模型）")

    if cfg.run_coherence:
        if verbose:
            print("\n[阶段②] 提取每页主题 ...")
        stage_seconds["stage2_topics"] = stage2_topics(slides, client, cfg, cache, verbose)
        if cache is not None:
            cache.mark_stage("stage2_topics", stage_seconds["stage2_topics"])
            cache.save()
        if verbose:
            print(f"  完成，耗时 {stage_seconds['stage2_topics']:.1f}s")

        if verbose:
            print("\n[阶段③] 前后页衔接优化 ...")
        stage_seconds["stage3_coherence"] = stage3_coherence(
            slides, client, cfg, cache, verbose)
        if cache is not None:
            cache.mark_stage("stage3_coherence", stage_seconds["stage3_coherence"])
            cache.save()
        if verbose:
            print(f"  完成，耗时 {stage_seconds['stage3_coherence']:.1f}s")
    else:
        for s in slides:
            s.note_final = s.note
        if verbose:
            print("\n[阶段②③] 已按 --no-coherence 跳过")

    if cfg.out_dir is not None:
        t_kp = time.time()
        kp_data = ensure_knowledge_points(
            slides, client, cfg, cfg.out_dir,
            force_regen=not cfg.resume,
            cache=cache, verbose=verbose,
        )
        if cfg.knowledge_points is None:
            cfg.knowledge_points = kp_data
        if (cfg.out_dir / knowledge.FILE_NAME).exists():
            stage_seconds.setdefault("knowledge", round(time.time() - t_kp, 2))

    if cfg.script:
        if verbose:
            print(f"\n[阶段④] 改写成口播讲稿"
                  f"（整章不超过 {cfg.chapter_minutes:g} 分钟，"
                  f"每个小节不超过 {cfg.section_minutes:g} 分钟，"
                  f"语速 {cfg.speech_rate:g} 字/分钟）...")
        stage_seconds["stage4_scripts"], _ = stage4_scripts(
            slides, client, cfg, cache, verbose)
        if cache is not None:
            cache.mark_stage("stage4_scripts", stage_seconds["stage4_scripts"])
            cache.save()
        if verbose:
            print(f"  完成，耗时 {stage_seconds['stage4_scripts']:.1f}s")

        if cfg.speech_normalize:
            if verbose:
                print("\n[阶段⑤] 把算式和符号改成朗读稿 ...")
            stage_seconds[SPEECH_STAGE] = stage5_speech(slides, client, cfg, cache, verbose)
            if cache is not None:
                cache.mark_stage(SPEECH_STAGE, stage_seconds[SPEECH_STAGE])
                cache.save()
    else:
        if verbose:
            print("\n[阶段④] 已按 --no-script 跳过")

    return stage_seconds


# ---------------------------------------------------------------- 统计辅助

def summarize(slides: list[Slide]) -> dict[str, int]:
    """给 CLI 打印用的分流统计。"""
    need = sum(1 for s in slides if needs_vision(s.text_len, s.has_figure))
    return {
        "total": len(slides),
        "need_vision": need,
        "with_figure": sum(1 for s in slides if s.has_figure and not s.text_scarce),
        "text_only": len(slides) - need,
    }


def warn_if_all_failed(slides: list[Slide]) -> bool:
    """如果所有页都失败了，提醒一句（常见原因是 Key 不对）。"""
    if slides and all(s.error for s in slides):
        print("\n⚠️ 所有页面都失败了。常见原因：\n"
              "   - API Key 不正确或已过期（HTTP 401）\n"
              "   - base_url 填错\n"
              "   - 模型名不存在（HTTP 404）\n"
              "   详见 report.json 的 failed 字段。", file=sys.stderr)
        return True
    return False
