"""质量自检（提示词 P7）—— 把「模型幻觉」变成教师看得见的待复核清单。

为什么需要这一步
----------------
阶段① 的提示词已经要求「严格依据 PPT 内容」，但**要求不等于保证**。
实测风险有三类：

1. **编造**：模型补出 PPT 上没有的知识点（图多字少的页面最容易发生，
   比如第3章第6页只有 14 个字「比较」，模型很可能自行发挥）。
2. **遗漏**：漏掉页面上的关键结论或公式。
3. **不一致**：数字、术语、单位与原文对不上。

光靠提示词压不住这三类问题，靠人工逐页核对 296 页也不现实。
所以让**模型自己对照「文字层原文」找茬**，输出一张带页码的待复核清单——
教师只需要看清单里的几十条，而不是 296 页。

设计取舍
--------
- **只标记、不改写**。自检结果不自动覆盖讲义正文。
  原因：自检本身也会出错，自动改写可能把对的改错，而且教师会失去对内容的掌控感。
  正确做法是「提示 + 让人决定」。
- **只检查文字量足够的页面**。纯图页没有原文可对照，自检无从下手。
- **输出两种格式**：`quality.json` 给程序用，`待复核清单.md` 给人看。
"""

from __future__ import annotations

import concurrent.futures as futures
import re
import threading
import time
import unicodedata
from dataclasses import dataclass, field
from typing import Any

from pathlib import Path

from .config import RunConfig
from .llm import BudgetExceeded, LLMClient
from .models import Slide
from . import prompts


# ---------------------------------------------------------------- 数据模型

#: 问题类型（与提示词里的检查项一一对应）
ISSUE_TYPES = {
    "编造": "讲义里出现了 PPT 页面上没有的知识点",
    "遗漏": "讲义漏掉了 PPT 页面上的关键结论或公式",
    "不一致": "讲义中的数字、术语、单位与 PPT 页面不一致",
    "其他": "其他可疑之处",
}


@dataclass
class Issue:
    """一条待复核问题。"""

    page: int = 0
    kind: str = "其他"          # 编造 / 遗漏 / 不一致 / 其他
    note_excerpt: str = ""      # 讲义原文片段
    source_excerpt: str = ""    # PPT 原文片段
    raw: str = ""               # 模型原始输出，排错用

    def to_dict(self) -> dict[str, Any]:
        return {
            "page": self.page,
            "kind": self.kind,
            "note_excerpt": self.note_excerpt,
            "source_excerpt": self.source_excerpt,
        }


@dataclass
class QualityReport:
    """一次质量自检的汇总。"""

    checked: int = 0
    issues: list[Issue] = field(default_factory=list)
    failed_pages: list[int] = field(default_factory=list)
    seconds: float = 0.0

    #: 跳过原因 → 页数。分开统计，因为不同原因对教师的含义完全不同：
    #: 「讲义与原文相同」说明阶段① 失败了，是要处理的；
    #: 「上次已失败」说明这次是刻意跳过，是正常的。
    skip_reasons: dict[str, int] = field(default_factory=dict)
    #: 跳过的页码明细（便于教师定位）
    skipped_pages: dict[str, list[int]] = field(default_factory=dict)
    #: 程序判定为误报而没有列入清单的条数：原因 → 条数（见 `filter_issues`）
    filtered: dict[str, int] = field(default_factory=dict)

    def skip(self, reason: str, page: int) -> None:
        self.skip_reasons[reason] = self.skip_reasons.get(reason, 0) + 1
        self.skipped_pages.setdefault(reason, []).append(page)

    @property
    def skipped(self) -> int:
        return sum(self.skip_reasons.values())

    @property
    def pages_with_issues(self) -> int:
        return len({i.page for i in self.issues})

    def by_kind(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for i in self.issues:
            counts[i.kind] = counts.get(i.kind, 0) + 1
        return counts

    def issues_of(self, page: int) -> list[Issue]:
        return [i for i in self.issues if i.page == page]

    def to_dict(self) -> dict[str, Any]:
        return {
            "checked": self.checked,
            "skipped": self.skipped,
            "skip_reasons": self.skip_reasons,
            "skipped_pages": self.skipped_pages,
            "pages_with_issues": self.pages_with_issues,
            "issue_count": len(self.issues),
            "by_kind": self.by_kind(),
            "failed_pages": self.failed_pages,
            "filtered": self.filtered,
            "seconds": round(self.seconds, 1),
            "issues": [i.to_dict() for i in self.issues],
        }


# ---------------------------------------------------------------- 解析

#: 模型返回「无」的各种写法
_NO_ISSUE = re.compile(r"^\s*(无|沒有|没有|none|n/?a|无问题|未发现问题)[。\.\s]*$", re.IGNORECASE)

#: 一行问题的格式：问题类型 | 讲义原文片段 | PPT原文片段
_LINE = re.compile(r"^\s*(?P<kind>[^|]{1,20}?)\s*\|\s*(?P<note>.*?)\s*\|\s*(?P<src>.*?)\s*$")

# ---- 分块格式（实测 deepseek-chat 会这么写，光靠提示词压不住）
#
#     问题1：问题类型：讲义中出现了 PPT 页面上没有的知识点（模型自行发散）
#     讲义原文片段：……
#     PPT 原文片段：……
#
# 每条问题的起始标记
_ISSUE_HEAD = re.compile(r"(?m)^\s*(?:问题\s*)?\d+\s*[：:.、)]\s*")
# 块内的三个字段标签。分隔符允许是行首，也允许是「；：。」等 —— 实测模型
# 会把一条问题写成一行：「问题1：问题类型：X；讲义原文片段：Y；PPT原文片段：Z」。
_SEP = r"(?:^|[\n；;。：:，,])\s*"
_LABEL_KIND = re.compile(_SEP + r"(?:问题类型|类型)\s*[：:]\s*", re.MULTILINE)
_LABEL_NOTE = re.compile(_SEP + r"(?:讲义原文片段|讲义片段|讲义原文)\s*[：:]\s*", re.MULTILINE)
_LABEL_SRC = re.compile(
    _SEP + r"(?:PPT\s*(?:页面)?原文片段|PPT\s*原文|PPT原文)\s*[：:]\s*", re.MULTILINE)

#: 类型名的关键词线索。**编造排在最前**：它和「遗漏」都会命中「没有」这类词，
#: 而提示词里「编造」的完整描述是「讲义中出现了 PPT 页面上没有的知识点」，
#: 模型经常原样抄回来，所以要认得这句话。
_KIND_HINTS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("编造", ("幻", "虚构", "杜撰", "发散", "无中生有", "凭空",
              "页面上没有", "原文没有", "PPT上没有", "PPT 上没有", "没有的知识点")),
    ("遗漏", ("遗漏", "缺", "漏", "未提及", "没提到", "没有提到", "未覆盖")),
    ("不一致", ("不一致", "不符", "矛盾", "对不上", "错", "偏差")),
)


def normalize_kind(raw: str) -> str:
    """把模型写的类型名归一到有限的几类。"""
    t = (raw or "").strip()
    for key in ISSUE_TYPES:
        if key in t:
            return key
    for kind, words in _KIND_HINTS:
        if any(w in t for w in words):
            return kind
    return "其他"


def _split_blocks(body: str) -> list[str]:
    """把自检输出切成「一条问题一块」。

    优先按「问题1：」这类起始标记切；没有标记就按空行切。
    """
    heads = list(_ISSUE_HEAD.finditer(body))
    if heads:
        blocks: list[str] = []
        for i, h in enumerate(heads):
            stop = heads[i + 1].start() if i + 1 < len(heads) else len(body)
            block = body[h.end():stop].strip()
            if block:
                blocks.append(block)
        if blocks:
            return blocks
    return [b.strip() for b in re.split(r"\n\s*\n", body) if b.strip()]


def _labeled_fields(block: str) -> tuple[str, str, str]:
    """从一块里按标签抠出 (类型, 讲义片段, PPT 片段)。抠不到就都返回空串。"""
    marks: list[tuple[int, int, str]] = []
    for name, rx in (("kind", _LABEL_KIND), ("note", _LABEL_NOTE), ("src", _LABEL_SRC)):
        m = rx.search(block)
        if m:
            marks.append((m.start(), m.end(), name))
    if not marks:
        return "", "", ""

    marks.sort()
    values = {"kind": "", "note": "", "src": ""}
    for i, (_, end, name) in enumerate(marks):
        stop = marks[i + 1][0] if i + 1 < len(marks) else len(block)
        values[name] = " ".join(block[end:stop].split()).strip()
    return values["kind"], values["note"], values["src"]


def _parse_pipe_lines(block: str, page: int) -> list[Issue]:
    """按「类型 | 讲义 | PPT」逐行解析（提示词里约定的格式）。"""
    out: list[Issue] = []
    for raw_line in block.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        # 去掉常见的列表前缀
        line = re.sub(r"^\s*(?:[-*+]|\d+[\.\)])\s*", "", line)
        if not line or _NO_ISSUE.match(line):
            continue
        # 去掉可能的表头
        if line.startswith("问题类型") and "讲义" in line:
            continue

        m = _LINE.match(line)
        if m:
            out.append(Issue(
                page=page,
                kind=normalize_kind(m.group("kind")),
                note_excerpt=m.group("note")[:200],
                source_excerpt=m.group("src")[:200],
                raw=line[:400],
            ))
        else:
            out.append(Issue(
                page=page, kind="其他",
                note_excerpt=line[:200], source_excerpt="", raw=line[:400],
            ))
    return out


def parse_issues(text: str, page: int) -> list[Issue]:
    """解析模型的自检输出。

    约定格式（写在 P7 提示词里）：
        问题类型 | 讲义原文片段 | PPT原文片段
    没有问题时模型应只输出「无」。

    实测模型经常不守格式，退化成「问题1：问题类型：…／讲义原文片段：…」的分块写法，
    所以这里**两种都认**。再解析不出来，也当成一条「其他」保留下来 ——
    宁可多留一条让人判断，也不要静默丢掉。
    """
    body = (text or "").strip()
    if not body or _NO_ISSUE.match(body):
        return []

    # 去掉模型可能加的代码块围栏
    body = re.sub(r"^```[a-zA-Z]*\s*", "", body)
    body = re.sub(r"\s*```$", "", body)

    out: list[Issue] = []
    for block in _split_blocks(body):
        kind, note, src = _labeled_fields(block)
        if kind or note or src:
            out.append(Issue(
                page=page,
                kind=normalize_kind(kind),
                note_excerpt=note[:200],
                source_excerpt=src[:200],
                raw=block[:400],
            ))
            continue
        out.extend(_parse_pipe_lines(block, page))
    return out


# ---------------------------------------------------------------- 主流程

def checks_with_image(slide: Slide) -> bool:
    """所有读图生成讲义的页（含字少读图页与图文混排页），只要渲染图存在，质检时都把图一并给模型。

    以前只给图文混排页发图、`text_scarce`（字少读图页）不发图，导致纯文本质检对着 6 个字标题、
    孤立字母或丢失上标的残缺文字层（如 `26种` 实际是 `2^6种`）大量误报「不一致」「遗漏」。
    改为「宁多发图，不丢证据」；渲染图找不到时退回纯文本，由 `filter_issues` 过滤盲区误报。
    """
    return (slide.used_vision
            and bool(slide.image_path) and Path(slide.image_path).is_file())


def check_page(client: LLMClient, cfg: RunConfig, slide: Slide) -> list[Issue]:
    """检查单页。异常时抛给调用方处理。图文混排页带上渲染图、走读图模型（`checks_with_image`）。"""
    prompt = prompts.PROMPT_QUALITY_CHECK.format(
        note=slide.body[:6000],
        raw_text=(slide.source_text or "").strip()[:6000],
    )
    if checks_with_image(slide):
        from .textutil import shrink_for_api

        text = client.chat_with_image(cfg.vision_model, prompt + prompts.QUALITY_FIGURE_BLOCK,
                                      shrink_for_api(Path(slide.image_path)),
                                      temperature=0.1, max_tokens=1200)
    else:
        text = client.chat_text(cfg.text_model, prompt, temperature=0.1, max_tokens=1200)
    return parse_issues(text, slide.index)


# ---------------------------------------------------------------- 误报过滤

#: 被过滤掉的原因（进报告，方便核对过滤得对不对）
DROP_TRANSITION = "衔接语"
DROP_HEADING = "标题或节号"
DROP_VISION = "内容来自图片"
DROP_TRUNCATED = "原文被截断"
DROP_ABBREVIATION = "只差英文缩写"
DROP_READING = "只差数字读法"
DROP_WORDING = "只差标点或虚词"

_PAREN_ABBR = re.compile(r"[（(][A-Za-z]{1,8}[）)]")
_NUMBER = re.compile(r"\d+(?:\.\d+)?")
_CJK = re.compile(r"[\u4e00-\u9fff]")


def _loose(text: str) -> str:
    """比较用的宽松形式：去掉括号里的英文缩写、标点、斜杠和「的」。"""
    return _squeeze(_PAREN_ABBR.sub("", text or "")).replace("/", "").replace("的", "")


def _same_number_read_aloud(note_part: str, src_part: str) -> bool:
    """PPT 片段是算式或「数字 + 单位」，讲义把结果念成了汉字（31MB / 三十一兆字节）。"""
    from .evals import mentions                 # 评测里已有「数字的中文读法」

    if _CJK.search(src_part) and len(_CJK.findall(src_part)) > 2:
        return False                            # 原文是一句话，不是算式
    result = src_part.rsplit("=", 1)[-1]
    numbers = _NUMBER.findall(result)
    if not numbers or _NUMBER.search(note_part):
        return False                            # 讲义里也有阿拉伯数字 → 让人看
    return all(mentions(note_part, n) for n in numbers)


def _is_scarce_vision_false_mismatch(note_part: str, src_part: str, raw_text: str = "") -> bool:
    """文字极少且缺少渲染图的读图页（退回纯文本质检时）：质检只看得到孤立标签（如 `B`、`C`、`JAVA`）、
    页标题（如 `二进制的产生`）或引导语（如 `使用库中函数的格式如下：`），会把讲义从截图里读出的内容
    误判为「不一致」。含数字的比对仍保留，防止漏掉真实数值偏差。
    """
    if _NUMBER.search(src_part):
        return False
    a, b = _squeeze(note_part), _squeeze(src_part)
    if not b:
        return True
    if len(b) <= 4:
        return True
    if re.fullmatch(r"[A-Za-z0-9_.\s/+\\-]+", src_part):
        return True
    if src_part.rstrip().endswith((":", "：")):
        return True
    if raw_text and _is_heading(src_part, raw_text):
        return True
    overlap = set(_CJK.findall(note_part)) & set(_CJK.findall(src_part))
    if not overlap:
        return True
    if len(a) >= 15 and len(overlap) < 2:
        return True
    return False

_SQUEEZE = re.compile(r"[\s，,。.；;：:、！!？?（）()《》“”\"'‘’\-—·]+")
_SECTION_HEAD = re.compile(r"^\d+(?:\.\d+)+")
_SENTENCE = re.compile(r"[。！？!?；;\n]+")
_EMPTY_EXCERPTS = {"", "无", "（无对应内容）", "(无对应内容)", "无对应内容"}


def _squeeze(text: str) -> str:
    return _SQUEEZE.sub("", unicodedata.normalize("NFKC", text or ""))


def _came_from(excerpt: str, text: str) -> bool:
    """片段里有没有哪一句出自 `text`（去掉标点和空白后比）。"""
    body = _squeeze(text)
    for sentence in _SENTENCE.split(excerpt or ""):
        key = _squeeze(sentence)
        if len(key) >= 8 and key[:20] in body:
            return True
    return False


def _is_heading(excerpt: str, raw_text: str) -> bool:
    """PPT 片段是不是页面标题或节号（讲义不念它不算遗漏）。"""
    lines = [line.strip() for line in (raw_text or "").splitlines() if line.strip()]
    parts = [p.strip() for p in re.split(r"[\n|]", excerpt or "") if p.strip()]
    if not parts or not lines:
        return False
    title = _squeeze(lines[0])
    for part in parts:
        for piece in part.split(" "):
            key = _squeeze(piece)
            if not key:
                continue
            if _SECTION_HEAD.match(piece.strip()) and len(key) <= 30:
                continue
            if key == title and len(key) <= 30:
                continue
            return False
    return True


def filter_issues(slide: Slide, issues: list[Issue]) -> tuple[list[Issue], dict[str, int]]:
    """去掉程序能判定的误报。返回（保留的, 过滤原因 → 条数）。

    实测第 1 章 19 条待复核里一大半是这四类（都不是讲义的问题）：

    - **衔接语**：「编造」的那句话不在阶段① 的初稿里，是阶段③ 加的过渡，
      内容来自前后页，本页原文里当然没有；
    - **标题或节号**：「遗漏」的是「1.1.1 数字媒体的概念」这种标题；
    - **内容来自图片**：这一页是读图生成的，文字层只有一两行（不到 `VISION_REQUIRED_CHARS` 字），
      讲义里的内容在图上，拿文字层判不了「编造」。图文混排的页（字够多、因为有内容图才读图）不放过：
      文字部分编出来的照样要查，质检时把图也给模型（`checks_with_image`），从图里补的句子对着图核；
    - **原文被截断**：「不一致」的两边只差在 PPT 文字层少了尾巴（WPS Office / WPS Offic）。

    只在有把握时过滤；拿不准的照常留给人看。
    """
    kept: list[Issue] = []
    dropped: dict[str, int] = {}

    def drop(reason: str) -> None:
        dropped[reason] = dropped.get(reason, 0) + 1

    first_draft = slide.note or ""
    # 只有在读图页既没有识别原文、质检时又拿不到渲染图（盲查纯文字）时，才按「内容来自图片」兜底过滤
    blind_scarce_vision = (
        slide.used_vision and slide.text_scarce
        and not slide.recognized_text and not checks_with_image(slide)
    )
    for issue in issues:
        note_part = (issue.note_excerpt or "").strip()
        src_part = (issue.source_excerpt or "").strip()
        if issue.kind == "编造":
            if blind_scarce_vision:
                drop(DROP_VISION)
                continue
            if (first_draft and slide.note_final and note_part not in _EMPTY_EXCERPTS
                    and _came_from(note_part, slide.note_final)      # 确实是终稿里的原话
                    and not _came_from(note_part, first_draft)):    # 而初稿里没有 → 衔接时加的
                drop(DROP_TRANSITION)
                continue
        elif issue.kind == "遗漏":
            if _is_heading(src_part if src_part not in _EMPTY_EXCERPTS else note_part, slide.source_text):
                drop(DROP_HEADING)
                continue
        elif issue.kind == "不一致":
            if (blind_scarce_vision
                    and _is_scarce_vision_false_mismatch(note_part, src_part, slide.source_text)):
                drop(DROP_VISION)
                continue
            a, b = _squeeze(note_part), _squeeze(src_part)
            # 只差一两个字的尾巴才算截断；差得多的是模型引用得短，照常留给人看
            if a and b and a != b and len(b) >= 4 and a.startswith(b) and len(a) - len(b) <= 2:
                drop(DROP_TRUNCATED)
                continue
            # 只是少了括号里的英文缩写：中央处理器 / 中央处理器（CPU）
            if a and b and b.startswith(a) and re.fullmatch(r"[A-Za-z]{1,8}", b[len(a):] or "-"):
                drop(DROP_ABBREVIATION)
                continue
            if a and b and _loose(note_part) == _loose(src_part):
                drop(DROP_WORDING)
                continue
            if note_part and src_part and _same_number_read_aloud(note_part, src_part):
                drop(DROP_READING)
                continue
        kept.append(issue)
    return kept, dropped


#: 缓存里记录质量自检尝试用的阶段名
QUALITY_STAGE = "quality_check"

#: 跳过自检的原因。分开命名是为了让报告能说清楚「为什么跳过」——
#: 全都归成「缺文字层」会误导教师：明明有文字层，只是讲义是失败降级的产物。
SKIP_NO_SOURCE = "缺文字层"
SKIP_NOTE_EQUALS_SOURCE = "讲义与原文相同（阶段① 可能是失败降级的产物）"
SKIP_ALREADY_FAILED = "上次自检已失败"


def skip_reason(slide: Slide) -> str | None:
    """这一页该跳过自检吗？返回原因，不需要跳过则返回 None。

    四个条件：
    1. 有文字层原文 —— 没有原文就没法对照，自检只会得到模型的又一次发挥
    2. 有讲义正文
    3. **讲义不是「阶段① 失败后退化的原文」** —— 那种情况下
       「讲义 == 原文」，自检必然报「无问题」，纯属浪费调用
    """
    raw = (slide.source_text or "").strip()
    body = slide.body.strip()
    if not raw:
        return SKIP_NO_SOURCE
    if not body:
        return SKIP_NO_SOURCE
    if body == raw:
        return SKIP_NOTE_EQUALS_SOURCE
    return None


def is_checkable(slide: Slide) -> bool:
    """这一页值不值得做质量自检。"""
    return skip_reason(slide) is None


def run_quality_check(
    slides: list[Slide],
    client: LLMClient,
    cfg: RunConfig,
    only_pages: set[int] | None = None,
    cache=None,
    verbose: bool = True,
) -> QualityReport:
    """对全部（或指定）页面做质量自检。

    传了 cache 就会记住「这一页试过且失败了」，
    下次运行不再重试 —— 与生成阶段的行为保持一致，
    避免配上 401 这类错误时每次重跑都白烧一轮调用。
    """
    report = QualityReport()
    targets: list[Slide] = []

    for s in slides:
        if only_pages and s.index not in only_pages:
            continue
        reason = skip_reason(s)
        if reason is not None:
            report.skip(reason, s.index)
            continue
        if cache is not None and cache.should_skip_attempt(s.index, QUALITY_STAGE):
            report.skip(SKIP_ALREADY_FAILED, s.index)
            continue
        targets.append(s)

    if not targets:
        if verbose:
            print("  没有可自检的页面")
            for reason, n in report.skip_reasons.items():
                print(f"    {reason}：{n} 页")
        return report

    t0 = time.time()
    lock = threading.Lock()

    def work(s: Slide) -> None:
        try:
            issues, dropped = filter_issues(s, check_page(client, cfg, s))
            with lock:
                report.issues.extend(issues)
                for reason, n in dropped.items():
                    report.filtered[reason] = report.filtered.get(reason, 0) + n
                if cache is not None:
                    cache.mark_attempted(s.index, QUALITY_STAGE, ok=True)
        except BudgetExceeded:
            raise                       # 预算到顶：整次运行停下，不记成这一页自检失败
        except Exception:
            with lock:
                report.failed_pages.append(s.index)
                if cache is not None:
                    cache.mark_attempted(s.index, QUALITY_STAGE, ok=False)

    client.stage = QUALITY_STAGE
    try:
        with futures.ThreadPoolExecutor(max_workers=cfg.workers) as pool:
            list(pool.map(work, targets))
    finally:
        if cache is not None:
            cache.save()

    report.checked = len(targets)
    report.seconds = time.time() - t0
    report.issues.sort(key=lambda i: (i.page, i.kind))
    return report


# ---------------------------------------------------------------- 输出

def render_markdown(report: QualityReport, title: str) -> str:
    """生成给人看的待复核清单。"""
    lines = [
        f"# {title} · 待复核清单",
        "",
        "> 由质量自检（提示词 P7）自动生成，**只做提示，不自动修改讲义**。",
        f"> 检查了 {report.checked} 页，跳过 {report.skipped} 页，"
        f"发现 {len(report.issues)} 条待复核项，涉及 {report.pages_with_issues} 页。",
        "",
    ]

    if report.skip_reasons:
        lines += ["## 跳过的页面", ""]
        for reason, n in report.skip_reasons.items():
            pages = report.skipped_pages.get(reason, [])
            shown = "、".join(str(p) for p in pages[:15])
            more = f" 等 {len(pages)} 页" if len(pages) > 15 else ""
            lines.append(f"- **{reason}**：{n} 页（第 {shown}{more} 页）")
        lines += [
            "",
            "> 「讲义与原文相同」通常意味着该页的**阶段① 生成失败了**，"
            "讲义退化成 PPT 原文。这类页需要重跑：`--regen-pages <页码>`",
            "",
        ]

    if report.failed_pages:
        pages = "、".join(str(p) for p in sorted(report.failed_pages))
        lines += [f"⚠️ 以下页面自检失败，未能给出结论：第 {pages} 页", ""]

    if not report.issues:
        lines += ["✅ 没有发现需要复核的问题。", ""]
        return "\n".join(lines)

    kinds = report.by_kind()
    lines += ["## 问题分布", ""]
    for kind, desc in ISSUE_TYPES.items():
        if kind in kinds:
            lines.append(f"- **{kind}**（{kinds[kind]} 条）：{desc}")
    lines += ["", "---", ""]

    lines += ["## 逐页明细", ""]
    current_page = None
    for issue in report.issues:
        if issue.page != current_page:
            current_page = issue.page
            lines += [f"### 第 {issue.page} 页", ""]
        lines.append(f"- **{issue.kind}**")
        if issue.note_excerpt:
            lines.append(f"  - 讲义：{issue.note_excerpt}")
        if issue.source_excerpt:
            lines.append(f"  - PPT 原文：{issue.source_excerpt}")
        lines.append("")

    lines += [
        "---",
        "",
        "## 怎么用这份清单",
        "",
        "1. 打开对应的讲义页面（`notes/page_XXX.md`），对照 PPT 原页看一遍。",
        "2. **判断是模型错了还是自检错了**——自检本身也会误报。",
        "3. 确认有问题就改讲义；确认是误报可以忽略。",
        "4. 改完讲义后，该页需要重新生成语音与视频（后续功能）。",
        "",
        "> 注意：这份清单**不代表讲义有问题**，只代表「值得看一眼」。",
        "> 实测经验是误报率不低，但漏报（真问题没被找出来）同样存在。",
        "",
    ]
    return "\n".join(lines)
