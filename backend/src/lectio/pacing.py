"""语速预算模型 —— 让讲稿在时间上可控。

来源
----
做法借自开源项目 **speaker**（`AI272/speaker`，Codex skill，v0.8 的
"Timing And Pacing Model"）：

- 中文口播按 **165 字/分钟** 估算（学术讲授语速，已经吸收了自然停顿）；
- 从目标时长里**先扣掉固定开销**（每页转场 3 秒 + 全局 12% 安全余量），
  再把剩下的秒数折算成字数预算；
- 预算**按内容权重**分到每一页，而不是平均分。

为什么必须控时
--------------
不控时的讲稿，50 页能讲出 90 分钟的视频。教师给的目标是
「每一节不超过 10 分钟」，所以这里按**节**分配预算：先算这一节的可用秒数，
再分到每一页，最后逐页核对、对超得多的页做一次压缩。

三个概念分清楚
--------------
- **口播字数**：只数要念出来的字。标点不计，`[停顿]` 标记不计，
  连续的西文/数字串（如 `RGB`、`H.264`）整体算 1 个字。
  这和 Word 的「字数」不是一回事，见 `count_spoken_chars()`。
- **预算**：这一页允许的口播字数上限，由本节目标时长反推。
- **预计时长**：`口播字数 / 语速 + 停顿数 × 1.5 秒`。

本模块是**纯计算**：不联网、不调模型、可单测。
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any, Sequence

#: CJK Radicals Supplement（\u2e80-\u2eff）中 NFKC 不会自动转换的常见简化部首 → 标准汉字
_CJK_RADICAL_SUPPLEMENT_MAP: dict[str, str] = {
    "⺠": "民", "⻄": "西", "⻅": "见", "⻆": "角", "⻇": "角",
    "⻈": "讠", "⻉": "贝", "⻊": "足", "⻋": "车", "⻌": "辶",
    "⻍": "辶", "⻐": "钅", "⻑": "长", "⻒": "长", "⻓": "长",
    "⻔": "门", "⻕": "阝", "⻖": "阝", "⻗": "雨", "⻘": "青",
    "⻙": "韦", "⻚": "页", "⻛": "风", "⻜": "飞", "⻝": "食",
    "⻞": "食", "⻟": "食", "⻠": "饣", "⻡": "首", "⻢": "马",
    "⻣": "骨", "⻤": "鬼", "⻥": "鱼", "⻦": "鸟", "⻧": "卤",
    "⻨": "麦", "⻩": "黄", "⻪": "黾", "⻫": "齐", "⻬": "齐",
    "⻭": "齿", "⻮": "齿", "⻯": "龙", "⻰": "龙", "⻱": "龟",
    "⻲": "龟", "⻳": "龟", "⻁": "虎", "⻂": "衤", "⻃": "西",
}
_KANGXI_COMPAT_RE = re.compile(r"[\u2e80-\u2eff\u2f00-\u2fdf\uf900-\ufaff]")


def normalize_cjk_radicals(text: str) -> str:
    """将 PDF/macOS PPT 常见的康熙部首与兼容汉字（如 ⾮/⽀/⽋/⼀/⼆/⼋/⼤/⼊/⻔）归一化为标准汉字。

    仅转换康熙部首/部首扩展/CJK 兼容汉字区，保持数学上下标（如 `x²`）、序号与标点原样。
    """
    if not text or not _KANGXI_COMPAT_RE.search(text):
        return text

    def _repl(match: re.Match[str]) -> str:
        ch = match.group(0)
        mapped = _CJK_RADICAL_SUPPLEMENT_MAP.get(ch)
        if mapped is not None:
            return mapped
        return unicodedata.normalize("NFKC", ch)

    return _KANGXI_COMPAT_RE.sub(_repl, text)

# ---------------------------------------------------------------- 默认参数

#: 中文口播语速（字/分钟）。
#:
#: **默认值来自实测，不是借来的经验值**：edge-tts 的
#: `zh-CN-XiaoxiaoNeural` 在 `+0%` 档位下实测 **244 字/分钟**。
#: 两次独立测量（同一个量法，见 `speech_rate.py`）：
#:   · 13,181 字 / 3251 秒 → 243.3
#:   · 20,613 字 / 5064 秒 → 244.2 原始、244.9 扣掉停顿（2026-11-08）
#: 取 244。前端 `lib/pacing.ts` 的常量必须与这里一致——
#: 曾经前端写 244、后端写 243，界面上算出来的时长与后端跑出来的差一点点，
#: 对不上账。
#:
#: 换音色或换 `--tts-rate` 都要重新校准：
#:     python -m backend.speech_rate            # 只读、不联网、不改文件
#: `tts.calibration_hint()` 也会在合成完自动对账并告诉你该改成多少。
#:
#: 曾经用过 speaker 的 165（那是「学术讲授」的人工语速），
#: 结果预算说「90 分钟」的讲稿实际只念 54 分钟，差 47%。
CHARS_PER_MIN = 244.0

#: 每翻一页的固定开销（秒）。成片口径下这只是很小的余量：
#: 视频里页面是硬切的，本身不占时间，留一点是为了不让每页卡得死死的。
TRANSITION_SECONDS = 3.0

#: 每个 `[停顿]` 标记占用的时间（秒）。
#: **实测 edge-tts 的停顿上限约 0.5 秒**（句号 +0.48s、省略号 +0.19s、换行 +0s），
#: 不是 speaker 假设的 1.5 秒（那是人工朗读刻意停顿的量）。
PAUSE_SECONDS = 0.5

#: 全局安全余量。
#:
#: **成片口径下是 0**：视频的时长就等于音频时长，没有「观众反应」「临场超时」
#: 需要留白 —— 留 12% 只会让成片比目标短 10 分钟。
#: （做「现场演讲排练稿」时才需要余量，那时把它调回 0.1~0.15。）
BUFFER_RATIO = 0.0

#: 每一节的目标时长上限（分钟）。教师口径：「一节」= `4.1` 这一级。
SECTION_TARGET_MINUTES = 10.0

#: 按几级节号分组：2 = 节（`4.1`），3 = 小节（`4.1.1`），4 = 按知识点。
#: 老师说「小节只要 4.1、4.2」，所以默认按两级分；生成参数里可以切回三级或按知识点。
DEFAULT_SECTION_LEVEL = 2

#: 以前默认按三级分。读老的 pacing.json 缺这个字段时按它算，已经生成的章保持原样。
LEGACY_SECTION_LEVEL = 3

#: 按知识点划分视频与讲稿预算的档位常量。
SECTION_LEVEL_KP = 4

#: **整份课件的目标时长（分钟）**。教师口径：「一个 PPT 要讲一个半小时」。
#: 这一条比单节上限更硬：小节数一多，10 分钟/节 会直接超掉整堂课，
#: 所以实际生效的单节预算 = `min(SECTION_TARGET_MINUTES, 整章 ÷ 小节数)`。
CHAPTER_TARGET_MINUTES = 90.0

#: 一页最少给多少字预算（封面页、过渡页也要说一两句）。
MIN_PAGE_BUDGET = 30

#: 一页最多给多少字预算（防止某一页把整节的预算吃光）。
#:
#: **注意它不能低于「本节总预算」**，否则只有 1 页的小节永远讲不满：
#: 踩过的坑 —— 第1章的 `1.1`/`1.1.2`/`1.2`/`1.3.1` 都只有 1 页，
#: 按 10 分钟该给 1443 字，被这个 600 卡住后每节只能讲 3:44，
#: 五个小节直接丢掉 24 分钟，整章 55:58 怎么也到不了 90 分钟。
#: 所以 `audit()` 里实际用的是 `max(MAX_PAGE_BUDGET, 本节总预算)`。
#: 权重本身已经夹在 60~400 之间、按比例分配，本来也不会被某一页吃光。
MAX_PAGE_BUDGET = 600

#: 分预算时的权重上下限，按现有讲义字数取。
MIN_WEIGHT = 60
MAX_WEIGHT = 400

#: 超出预算多少才算「需要压缩」。10% 以内不折腾 —— 为此多烧一次 API 不值得。
OVERRUN_TOLERANCE = 1.10

#: 低于预算多少算「讲得比计划短」。
#:
#: 以前预算既是上限也是要讲够的量，低于 85% 就让模型补一次。补出来的大多是
#: 课件里没有的背景、例子和换着说法的重复，老师说讲稿扯远、凑字数。
#: 现在整章时长只是上限：这个比例只用来在时长表里标一下，默认不再补写
#: （`RunConfig.fill_to_budget` 打开才补，见 pipeline）。
MIN_FILL_RATIO = 0.85

#: 一页讲稿最多是这页讲义口播字数的几倍。
#:
#: 讲稿是念的，比讲义多一点口语和承接，但不该凭空多出一倍。
#: 第1章实测：只有 1 页的小节（1.1、1.2、1.3.1）按 10 分钟分到一千多字的预算，
#: 讲义只有 200~330 字，模型只能往里填课件没有的东西（第22页讲义 212 字、讲稿 1191 字）。
#: 所以每页预算再按内容封顶：讲义字数 × 1.2（收紧口语冗余与防御性打补丁空间）。
#: 省下来的时间先让给同一节里内容多的页，整节都封顶了就让给别的节；
#: 全章都封顶了，整章就比目标短，时长表写「本章内容约够 N 分钟」。
CONTENT_RATIO = 1.2

#: 认不出节号时的兜底分组名。
UNLABELED_SECTION = "未编号"

#: 封面/目录这类「还没有节号」的页单独成组时，组目标时长上限为 2 分钟；
#: 实际单页讲稿预算还会被 `PAGE_KIND_MAX_CHARS`（封面 65 字 / 目录 80 字 / 小结 65 字）进一步收紧。
UNLABELED_MINUTES = 2.0

#: PPT 页面分类（4 类粗粒度，供控时与题库过滤兼容使用：封面页 / 目录/过渡页 / 正文页 / 小结/致谢页）
PAGE_KIND_LABELS: dict[str, str] = {
    "cover": "封面页",
    "toc": "目录/过渡页",
    "content": "正文页",
    "ending": "小结/致谢页",
}
NON_CONTENT_KINDS: frozenset[str] = frozenset({"cover", "toc", "ending"})

#: PPT 页面细粒度 6 分类（外加兼容 ending），供阶段①/④专属提示词与多模型路由使用：
#: 封面页 / 大纲页 / 目录页 / 正文纯文字页 / 正文纯图片页 / 正文文字+图片页（+ 小结/致谢页）
PAGE_CATEGORY_LABELS: dict[str, str] = {
    "cover": "封面页",
    "outline": "大纲页",
    "toc": "目录页",
    "body_text": "正文纯文字页",
    "body_image": "正文纯图片页",
    "body_mixed": "正文文字+图片页",
    "ending": "小结/致谢页",
}
NON_CONTENT_CATEGORIES: frozenset[str] = frozenset({"cover", "outline", "toc", "ending"})
#: 非正文页口播讲稿字数上限（简短开场 / 大纲概览 / 导览 / 收尾，绝不注水）
PAGE_KIND_MAX_CHARS: dict[str, int] = {
    "cover": 65,
    "outline": 120,
    "toc": 80,
    "ending": 65,
}

#: 页面分类持久化文件（存放在章产物目录，支持 `{"manual": {...}, "ai": {...}}` 与旧版扁平 `{"16": "content"}`）
PAGE_KINDS_FILE = "page-kinds.json"


def _parse_kind_map(raw: Any) -> dict[int, str]:
    if not isinstance(raw, dict):
        return {}
    out: dict[int, str] = {}
    for k, v in raw.items():
        try:
            pg = int(k)
        except (TypeError, ValueError):
            continue
        kind = str(v or "").strip()
        if pg > 0 and kind in PAGE_KIND_LABELS:
            out[pg] = kind
    return out


def _write_page_kind_state(directory: Any, manual: dict[int, str], ai: dict[int, str]) -> None:
    import json
    import os
    from pathlib import Path

    d = Path(directory)
    d.mkdir(parents=True, exist_ok=True)
    target = d / PAGE_KINDS_FILE
    if not manual and not ai:
        target.unlink(missing_ok=True)
        return
    payload: dict[str, Any] = {}
    if manual:
        payload["manual"] = {str(k): v for k, v in sorted(manual.items())}
    if ai:
        payload["ai"] = {str(k): v for k, v in sorted(ai.items())}
    tmp = target.with_name(target.name + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, target)


def load_page_kind_state(directory: Any) -> tuple[dict[int, str], dict[int, str]]:
    """读取 `(manual, ai)` 两层页面分类：人工修改的 `manual` 优先级永远高于 AI 分类 `ai`。"""
    import json
    from pathlib import Path

    if not directory:
        return {}, {}
    path = Path(directory) / PAGE_KINDS_FILE
    if not path.is_file():
        return {}, {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}, {}
    if not isinstance(raw, dict):
        return {}, {}
    if "manual" in raw or "ai" in raw:
        return _parse_kind_map(raw.get("manual")), _parse_kind_map(raw.get("ai"))
    # 兼容旧版扁平结构 `{"16": "content"}`：一律视为人工覆写
    return _parse_kind_map(raw), {}


def load_manual_page_kinds(directory: Any) -> dict[int, str]:
    manual, _ = load_page_kind_state(directory)
    return manual


def has_ai_page_kinds(directory: Any) -> bool:
    _, ai = load_page_kind_state(directory)
    return bool(ai)


def load_page_kind_overrides(directory: Any) -> dict[int, str]:
    """读取本章生效的页面分类覆写 `{页码: 'cover'|'toc'|'content'|'ending'}`（manual 覆盖 ai）。"""
    manual, ai = load_page_kind_state(directory)
    return {**ai, **manual}


def save_page_kind_override(directory: Any, page: int, kind: str) -> dict[int, str]:
    """写入或清除某一页的人工页面分类；空串表示撤销人工覆写，退回 AI 或自动识别。"""
    kind_clean = str(kind or "").strip()
    if kind_clean and kind_clean not in PAGE_KIND_LABELS:
        raise ValueError(f"不支持的页面分类：{kind_clean}")
    manual, ai = load_page_kind_state(directory)
    if kind_clean:
        manual[int(page)] = kind_clean
    else:
        manual.pop(int(page), None)
    _write_page_kind_state(directory, manual, ai)
    return manual


def save_ai_page_kinds(directory: Any, ai_kinds: dict[int, str]) -> dict[int, str]:
    """持久化整章 AI 全局页面分类（绝不覆盖 `manual` 中已人工锁定的页面）。"""
    clean_ai = _parse_kind_map(ai_kinds)
    manual, _ = load_page_kind_state(directory)
    _write_page_kind_state(directory, manual, clean_ai)
    return {**clean_ai, **manual}


def coarse_kind_to_category(kind: str, raw_text: str = "", *, has_figure: bool = False) -> str:
    """将 4 类粗粒度页面分类映射为 6 类细粒度 `page_type`（供提示词与控时使用）。"""
    k = str(kind or "").strip()
    if k in ("cover", "toc", "ending"):
        return k
    from .config import VISION_REQUIRED_CHARS

    if len((raw_text or "").strip()) < VISION_REQUIRED_CHARS:
        return "body_image"
    return "body_mixed" if has_figure else "body_text"


def apply_page_kind_overrides(slides: Sequence[Any], directory: Any) -> dict[int, str]:
    """把目录中持久化的人工/AI 页面分类覆写应用到 Slide 列表的 `page_type` 上。"""
    overrides = load_page_kind_overrides(directory)
    if not overrides:
        return {}
    for s in slides:
        idx = int(getattr(s, "index", 0) or 0)
        kind = overrides.get(idx)
        if not kind:
            continue
        raw_text = str(getattr(s, "raw_text", "") or "")
        has_figure = bool(getattr(s, "has_figure", False))
        s.page_type = coarse_kind_to_category(kind, raw_text, has_figure=has_figure)
    return overrides


_AI_CLASSIFY_SYSTEM = (
    "你是高校课件结构分析助手。请结合整份 PPT 的前后页节奏与各页文字摘要，找出其中的非正文页。\n"
    "仅区分 3 类非正文页（其余页默认全为正文页 content）：\n"
    "- cover：课程/章节封面页（通常在首页，含课名/章名/主讲人/学院/日期等，无具体知识展开）；\n"
    "- toc：目录页或纯章节/部分/步骤/任务过渡页（例如目录清单，或全页仅 1~2 行简短大标题如「步骤八：模型调优」「Part 3 案例分析」「第一部分 概述」而无正文讲解）；\n"
    "- ending：末尾的致谢页、谢谢观看、Q&A、纯课后作业/本章小结收尾页。\n"
    "重要判别原则：\n"
    "1. 含公式、定义、代码、表格、算例、坐标数值、架构图/示意图讲解的页面，即使文字很少或有编号，都属于正文页，不要放进 toc；\n"
    "2. 部分封面页或过渡页角落可能带有校徽/装饰底图而被标为「含图」，请以整份课件的前后结构和文字意图为准，不要仅凭「含图」就把纯过渡页当正文；\n"
    "3. 仅输出严格 JSON 对象，不要解释或附加 Markdown：{\"cover\":[1],\"toc\":[2,15],\"ending\":[59]}（无则空数组）。"
)


def classify_deck_with_llm(
    slides: Sequence[Any],
    client: Any,
    model: str,
    directory: Any = None,
) -> dict[int, str]:
    """用 1 次纯文本大模型调用结合整章上下文分类每页 PPT（cover / toc / content / ending）。

    只让模型输出少量非正文页码（通常 30~80 token），速度快、成本极低；
    若传入 `directory` 则持久化至 `page-kinds.json` 的 `ai` 层并保留人工锁定页 `manual`。
    """
    import json

    ordered = sorted(slides, key=lambda s: int(getattr(s, "index", 0) or 0))
    valid_indices = [int(getattr(s, "index", 0) or 0) for s in ordered if int(getattr(s, "index", 0) or 0) > 0]
    if len(valid_indices) < 2:
        return {}
    valid_set = set(valid_indices)

    lines: list[str] = []
    for s in ordered:
        idx = int(getattr(s, "index", 0) or 0)
        if idx <= 0:
            continue
        raw = str(getattr(s, "raw_text", "") or "").strip()
        one_line = " / ".join(ln.strip() for ln in raw.splitlines() if ln.strip())
        snippet = one_line[:110] + ("…" if len(one_line) > 110 else "")
        fig = "含图" if getattr(s, "has_figure", False) else "无图"
        chars = len(re.sub(r"\s+", "", raw))
        lines.append(f"第{idx}页 | {chars}字 | {fig} | {snippet or '（无文字）'}")

    user_msg = f"本课件共 {len(valid_indices)} 页，请识别其中所有非正文页（cover / toc / ending）：\n" + "\n".join(lines)
    reply = client.chat(
        model,
        [
            {"role": "system", "content": _AI_CLASSIFY_SYSTEM},
            {"role": "user", "content": user_msg},
        ],
        temperature=0.1,
        max_tokens=800,
    )
    text = (reply or "").strip()
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("AI 页面分类未返回合法 JSON 对象")
    data = json.loads(text[start:end + 1])
    if not isinstance(data, dict):
        raise ValueError("AI 页面分类 JSON 根对象不是字典")

    def _pick_pages(key: str) -> set[int]:
        vals = data.get(key)
        if not isinstance(vals, list):
            return set()
        picked: set[int] = set()
        for item in vals:
            try:
                pg = int(item)
            except (TypeError, ValueError):
                continue
            if pg in valid_set:
                picked.add(pg)
        return picked

    cover_set = _pick_pages("cover")
    ending_set = _pick_pages("ending") - cover_set
    toc_set = _pick_pages("toc") - cover_set - ending_set

    non_content_total = len(cover_set) + len(ending_set) + len(toc_set)
    # 防止模型幻觉把整份正文课件一半以上都判为非正文
    if len(valid_indices) >= 8 and non_content_total > len(valid_indices) * 0.5:
        raise ValueError(f"AI 分类异常：非正文页占比过高（{non_content_total}/{len(valid_indices)}）")

    ai_result: dict[int, str] = {}
    for idx in valid_indices:
        if idx in cover_set:
            ai_result[idx] = "cover"
        elif idx in ending_set:
            ai_result[idx] = "ending"
        elif idx in toc_set:
            ai_result[idx] = "toc"
        else:
            ai_result[idx] = "content"

    if directory:
        save_ai_page_kinds(directory, ai_result)
        apply_page_kind_overrides(slides, directory)
    else:
        for s in ordered:
            idx = int(getattr(s, "index", 0) or 0)
            if idx in ai_result:
                s.page_type = coarse_kind_to_category(
                    ai_result[idx],
                    str(getattr(s, "raw_text", "") or ""),
                    has_figure=bool(getattr(s, "has_figure", False)),
                )
    return ai_result

#: 整份课件一个节号都认不出来时，按每 N 页一组兜底，保住「10 分钟一节」的约束。
FALLBACK_BLOCK_PAGES = 10

#: 一页最多允许几个 `[停顿]` 标记。标记太多会把讲稿切成碎句。
MAX_PAUSES_PER_PAGE = 2

#: 平均每页预算低于这个数，就在时长表里提醒「这一节讲得很紧」。
THIN_PAGE_BUDGET = 60

#: 一节的预算不到讲义字数的这个比例，就算「时间偏紧」。
#:
#: 不压缩时讲稿一般是讲义的 0.7~0.9 倍。第1章按节分组、单节 10 分钟：1.1 节 16 页
#: 只分到讲义的 42%，讲稿被压成「呈四趋势」「信息六类：」这种电报体。
#: 以前时长表把这种情况写成「本章内容约够 28 分钟」，像是内容少，其实是单节上限卡住了。
SQUEEZE_RATIO = 0.6

#: 停顿标记。用中文方括号，方便教师肉眼扫，也方便 TTS 前一条正则剥掉。
PAUSE_MARK = "[停顿]"

_PAUSE_RE = re.compile(r"\[\s*(?:停顿|pause)\s*\]", re.IGNORECASE)
_ANY_MARK_RE = re.compile(r"\[[^\[\]]{0,12}\]")
_CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]")
_LATIN_RUN_RE = re.compile(r"[A-Za-z0-9]+")

#: 排除计量单位/规格后缀，避免将 `2.26MB`、`44.1kHz`、`2.4GHz`、`3.5mm`、`5.1声道` 等误认成节号。
_UNIT_EN_MULTI = (
    r"mb|kb|gb|tb|pb|hz|khz|mhz|ghz|mm|cm|dm|km|px|pt|fps|bps|kbps|mbps|gbps"
    r"|db|bit|bits|byte|bytes|ms|us|ns|mah|wh|kw|mw|kv|mv|kg|mg|ml"
)
_UNIT_EN_SINGLE = r"[bmsvwgkl](?=$|[\s,，。.；;：:、！!？?（）()/\\|~～]|字|元|级)"
_UNIT_CN = (
    r"声道(?!数)|分钟|小时|毫秒|微秒|纳秒|分贝|赫兹|千赫|兆赫|吉赫|字节|千字节|兆字节|吉字节"
    r"|毫米|厘米|分米|千米|英寸|英尺"
    r"|倍|折(?![叠射线])|万(?![维物])|亿|元(?![件素宇数器宵旦])|秒"
    r"|分(?![辨类析割频布支层区步解享组子母])"
    r"|版(?:[ \t\r]*$|[，,。.；;：:、！!？?（）()/\-~～]|本(?![控管]))"
)
#: 行首带项目符号且后接孤立数字（如 `• 1.1` 浮点数示例）不当作节号，带项目符号时必须同行跟标题文字。
_BULLET_BARE_NUM_RE = r"(?![ \t]*(?:[•·▪●◆■□▸▹►][ \t]*|[\-\*][ \t]+)\d{1,2}(?:\.\d{1,2}){1,3}[ \t\r]*$)"
#: 允许行首可选项目符号（如 `• 2.1、...`、`▪ 2.1 ...`、`· 2.1`、`- 2.1 ...`），避免负号 `-1.2` 误匹配。
_HEADING_LEAD_RE = rf"^{_BULLET_BARE_NUM_RE}[ \t]*(?:[•·▪●◆■□▸▹►][ \t]*|[\-\*][ \t]+)?"
#: 显式标题分隔符（带顿号/冒号/全角点/点+空格时绝不是物理计量单位，如 `2.1、K-means聚类`、`2.1、K近邻算法`）。
_HEADING_SEP_EXPLICIT_RE = r"(?:[、：:．]|\.(?=[ \t]))"
#: 允许节号后接常见标题分隔符（如 `2.1、...`、`2.1：...`、`2.1: ...`、`2.1 - ...`、`2.1. ...`）。
_HEADING_SEP_RE = r"(?:[、：:．\-—–]|\.(?=[ \t]))?"
_HEADING_TAIL_RE = (
    r"(?![0-9]|\.[0-9])"
    r"(?=[ \t\r]*$"
    rf"|[ \t]*{_HEADING_SEP_EXPLICIT_RE}[ \t]*(?:[\u3400-\u4dbf\u4e00-\u9fff]|[A-Za-z][A-Za-z0-9 +.#/_&'\-]*)"
    rf"|[ \t]*{_HEADING_SEP_RE}[ \t]*(?!{_UNIT_CN})[\u3400-\u4dbf\u4e00-\u9fff]"
    rf"|[ \t]*{_HEADING_SEP_RE}[ \t]*(?!(?i:(?:{_UNIT_EN_MULTI}))(?![A-Za-z]))"
    rf"(?!(?i:(?:{_UNIT_EN_SINGLE})))"
    r"[A-Za-z][A-Za-z0-9 +.#/_&'-]*(?:[ \t\r]*$|[\u3400-\u4dbf\u4e00-\u9fff（）()：:、—\-]))"
)

#: 节号：1.1 / 1.1.1 / 2.1、程序设计语言发展历史 / • 2.1、... / 5.3.1 Premiere简介。
#: 允许编号后跟行尾、分隔符、中文或英文词，但排除计量单位与算式。
_SECTION_RE = re.compile(
    rf"{_HEADING_LEAD_RE}(\d{{1,2}}(?:\.\d{{1,2}}){{1,3}}){_HEADING_TAIL_RE}",
    re.MULTILINE,
)

#: 节号每一段的数值上限。小节号不会有 26 这么大，"2.26" 这种小数会被挡掉。
_MAX_SECTION_PART = 20

_CN_DIGITS: dict[str, int] = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
_CN_UNIT_SUFFIX_RE = r"(?:部分|模块|单元|[节篇])"
_CN_SECTION_RE = re.compile(
    rf"{_HEADING_LEAD_RE}(?:([一二三四五六七八九十]{{1,3}})[、．.][ \t]*([^\r\n]+)|(第[一二三四五六七八九十\d]{{1,3}}{_CN_UNIT_SUFFIX_RE})[ \t]*(?:[、：:．.\-—–][ \t]*)?([^\r\n]*))\r?$",
    re.MULTILINE,
)
_CN_SENTENCE_END = re.compile(r"[。！？!?]")


def parse_cn_ordinal(token: str) -> int | None:
    """将中文数字或「第X节/部分/...」序数词解析为 1..20 的整数，非法则返回 None。"""
    s = str(token or "").strip()
    if s.startswith("第"):
        s = re.sub(rf"^第(.+?){_CN_UNIT_SUFFIX_RE}?$", r"\1", s)
    if not s:
        return None
    if s.isdigit():
        val = int(s)
        return val if 1 <= val <= _MAX_SECTION_PART else None
    if s == "十":
        return 10
    if len(s) == 1 and s in _CN_DIGITS:
        return _CN_DIGITS[s]
    if len(s) == 2 and s[0] == "十" and s[1] in _CN_DIGITS:
        val = 10 + _CN_DIGITS[s[1]]
        return val if val <= _MAX_SECTION_PART else None
    if len(s) == 2 and s[0] in _CN_DIGITS and s[1] == "十":
        val = _CN_DIGITS[s[0]] * 10
        return val if val <= _MAX_SECTION_PART else None
    if len(s) == 3 and s[0] in _CN_DIGITS and s[1] == "十" and s[2] in _CN_DIGITS:
        val = _CN_DIGITS[s[0]] * 10 + _CN_DIGITS[s[2]]
        return val if val <= _MAX_SECTION_PART else None
    return None


def _clean_cn_title(raw_title: str) -> str:
    return re.sub(r"\s+", " ", str(raw_title or "")).strip().strip(" ·•▪-—–:：、．.")


def _valid_cn_heading(num: str, title: str) -> bool:
    if parse_cn_ordinal(num) is None:
        return False
    if num.startswith("第"):
        return title == "" or (1 <= len(title) <= 32 and not _CN_SENTENCE_END.search(title))
    return 2 <= len(title) <= 32 and not _CN_SENTENCE_END.search(title)


def detect_cn_headings(raw_text: str) -> list[tuple[str, str]]:
    """识别一页中的中文序号节标题（如 `一、绿色转型意义重大`、`第一节 绪论`）。"""
    out: list[tuple[str, str]] = []
    for m in _CN_SECTION_RE.finditer(normalize_cjk_radicals(raw_text or "")):
        if m.group(1):
            num = m.group(1)
            title = _clean_cn_title(m.group(2) or "")
        else:
            num = m.group(3)
            title = _clean_cn_title(m.group(4) or "")
        if _valid_cn_heading(num, title):
            out.append((num, title))
    return out


def detect_cn_section(raw_text: str) -> str:
    """从一页中抽取单一中文序号节标识；同一页出现多个不同大节时视为目录页，返回空串。"""
    found = detect_cn_headings(raw_text)
    uniq = list(dict.fromkeys(num for num, _ in found))
    return uniq[0] if len(uniq) == 1 else ""


# ---------------------------------------------------------------- 文本度量

def count_spoken_chars(text: str) -> int:
    """数「要念出来的字」。

    - 汉字：每个算 1 个字；
    - 连续的西文/数字串（`RGB`、`H.264`、`1024`）：整体算 1 个字；
    - 标点、空白、`[停顿]` 之类的标记：都不算。

    所以这个数会比 Word 的「字数」小 10%~15%（Word 把标点也算进去）。
    宁可把预算算紧一点，也不要讲超时。
    """
    t = _PAUSE_RE.sub(" ", text or "")
    t = _ANY_MARK_RE.sub(" ", t)
    cjk = len(_CJK_RE.findall(t))
    latin = len(_LATIN_RUN_RE.findall(t))
    return cjk + latin


def count_pauses(text: str) -> int:
    """数这一页有几个 `[停顿]` 标记。"""
    return len(_PAUSE_RE.findall(text or ""))


def strip_pause_marks(text: str) -> str:
    """剥掉所有停顿标记，得到「可以直接送 TTS」的干净稿。

    同时收拾标记留下的空行和多余空格。
    """
    t = _PAUSE_RE.sub("", text or "")
    t = re.sub(r"[ \t]{2,}", " ", t)
    t = re.sub(r" *\n *", "\n", t)
    t = re.sub(r"\n{3,}", "\n\n", t)
    return t.strip()


def estimate_seconds(text: str, chars_per_min: float = CHARS_PER_MIN) -> float:
    """估算这段稿子念出来要多久（秒）。"""
    if chars_per_min <= 0:
        return 0.0
    chars = count_spoken_chars(text)
    return chars / chars_per_min * 60.0 + count_pauses(text) * PAUSE_SECONDS


def format_time(seconds: float) -> str:
    """把秒数写成 `12:34` / `0:45`，给人看。"""
    total = max(0, int(round(seconds)))
    return f"{total // 60}:{total % 60:02d}"


# ---------------------------------------------------------------- 预算计算

def char_budget_for_section(
    n_pages: int,
    target_minutes: float = SECTION_TARGET_MINUTES,
    chars_per_min: float = CHARS_PER_MIN,
    buffer_ratio: float = BUFFER_RATIO,
) -> int:
    """一节的口播字数预算。

        gross     = 目标分钟 × 60
        reserved  = 每页转场 3 秒 × 页数 + gross × 12%
        usable    = gross - reserved
        字数预算   = usable / 60 × 语速

    实测举例：一节 10 页、目标 10 分钟 →
        600 - (30 + 72) = 498 秒 → 498 / 60 × 244 ≈ 2025 字。
    """
    n = max(0, int(n_pages))
    if n == 0:
        return 0
    gross = max(0.0, float(target_minutes)) * 60.0
    reserved = TRANSITION_SECONDS * n + buffer_ratio * gross
    usable = max(0.0, gross - reserved)
    return int(usable / 60.0 * max(0.0, chars_per_min))


def allocate_page_budgets(
    weights: Sequence[float],
    total_budget: int,
    min_page: int = MIN_PAGE_BUDGET,
    max_page: int = MAX_PAGE_BUDGET,
    caps: Sequence[int | None] | None = None,
) -> list[int]:
    """按内容权重把一节的总预算分到各页。

    - 权重来自现有讲义的字数（夹在 60~400 之间），所以「内容多」的页多分一点，
      封面/目录页少分一点，而不是平均分；
    - 每页不超过 `max_page`，也不超过它自己的内容上限 `caps[i]`（讲义字数 × 1.5，
      `None` 表示没有讲义、不封顶）。碰到上限的页封顶，多出来的按权重再分给没封顶的页；
      全都封顶了，总和就比 `total_budget` 小，那是内容本来就只有这么多；
    - 每页不低于 `min_page`（封面页也得说两句话）；
    - **保证总和不超过 `total_budget`**：如果 `min_page` 把总和顶超了，
      就从最长的页开始往下削。削不动（页数太多、总预算太小）就如实超着，
      由审计标出来，而不是偷偷放宽。
    """
    if not weights:
        return []
    n = len(weights)
    if total_budget <= 0:
        return [min_page] * n

    w = [min(float(MAX_WEIGHT), max(float(MIN_WEIGHT), float(x))) for x in weights]
    limit = [float(max_page) if caps is None or caps[i] is None
             else float(max(min_page, min(max_page, int(caps[i])))) for i in range(n)]
    share = [0.0] * n
    free = set(range(n))
    remaining = float(total_budget)
    while free and remaining > 1e-9:
        wsum = sum(w[i] for i in free)
        capped = [i for i in free if remaining * w[i] / wsum >= limit[i]]
        if not capped:
            for i in free:
                share[i] = remaining * w[i] / wsum
            break
        for i in capped:
            share[i] = limit[i]
            remaining -= limit[i]
            free.discard(i)
    out = [max(min_page, int(round(x))) for x in share]

    over = sum(out) - total_budget
    if over > 0:
        order = sorted(range(n), key=lambda i: out[i], reverse=True)
        guard = 0
        while over > 0 and guard < 10000:
            changed = False
            for i in order:
                if over <= 0:
                    break
                if out[i] > min_page:
                    out[i] -= 1
                    over -= 1
                    changed = True
            if not changed:
                break
            guard += 1
    return out


# ---------------------------------------------------------------- 节识别

def _valid_section(label: str) -> bool:
    parts = label.split(".")
    if not (2 <= len(parts) <= 4):
        return False
    try:
        return all(
            not (len(p) > 1 and p.startswith("0")) and 0 < int(p) <= _MAX_SECTION_PART
            for p in parts
        )
    except ValueError:
        return False


def detect_section(raw_text: str, level: int = 2) -> str:
    """从一页的文字层里认出它属于哪一节，返回 `1.1` 这样的节号。

    这套课件的节号就写在页面左上角的文本框里（如 `1.1.1数字媒体的概念`），
    所以从文字层就能直接读出来，不需要视觉模型。

    取**最具体**的那一个（`1.1.1` 优先于 `1.1`），再按 `level` 截断：
    level=2 → `1.1`（节），level=3 → `1.1.1`（小节）。

    识别不出来返回空串，由调用方沿用上一页的节号。
    """
    norm = normalize_cjk_radicals(raw_text or "")
    labels = [m.group(1) for m in _SECTION_RE.finditer(norm)
              if _valid_section(m.group(1))]
    if not labels:
        return ""
    most = max(labels, key=lambda s: (len(s.split(".")), len(s)))
    parts = most.split(".")
    return ".".join(parts[:max(1, int(level))])


def assign_sections(slides: Sequence[Any], level: int = 2) -> list[tuple[str, list[Any]]]:
    """把连续页按节分组，并把节号写回 `slide.section`。

    三条规则：
    1. 页面上没有节号时**沿用上一页的节号** —— 这套课件里续页确实不带标题；
    2. 同一个节号出现在不连续的位置时**合并成一组** —— 10 分钟的目标
       是针对整节的，不是针对某一段连续页码；
    3. **整份课件一个节号都没有**时，按每 `FALLBACK_BLOCK_PAGES` 页一组兜底，
       否则整章会被当成一节，10 分钟的约束就形同虚设。
    """
    labels = [detect_section(getattr(s, "raw_text", ""), level) for s in slides]
    if labels and not any(labels):
        cn_labels = [detect_cn_section(getattr(s, "raw_text", "")) for s in slides]
        uniq_cn = [x for x in dict.fromkeys(cn_labels) if x]
        if len(uniq_cn) >= 2 or (len(uniq_cn) == 1 and uniq_cn[0].startswith("第")):
            labels = cn_labels
        else:
            return _block_fallback(slides)

    order: list[str] = []
    buckets: dict[str, list[Any]] = {}
    current = ""
    for s, label in zip(slides, labels):
        if label:
            current = label
        elif not current:
            current = UNLABELED_SECTION
        s.section = current
        if current not in buckets:
            buckets[current] = []
            order.append(current)
        buckets[current].append(s)
    return [(k, buckets[k]) for k in order]


def _block_fallback(slides: Sequence[Any]) -> list[tuple[str, list[Any]]]:
    """认不出节号时的兜底：每 10 页算一组。"""
    groups: list[tuple[str, list[Any]]] = []
    for start in range(0, len(slides), FALLBACK_BLOCK_PAGES):
        block = list(slides[start:start + FALLBACK_BLOCK_PAGES])
        key = f"第{block[0].index}–{block[-1].index}页"
        for s in block:
            s.section = key
        groups.append((key, block))
    return groups


_CHAPTER_COVER_RE = re.compile(r"^[ \t]*第[一二三四五六七八九十百\d]+[章讲单元]", re.MULTILINE)
_SEC_PREFIX_RE = re.compile(r"^(\d{1,2}(?:\.\d{1,2}){1,3})(?:\b|\s|[、：:．\-—–]|$)")
_TOC_HEADER_RE = re.compile(
    r"(?:^|\n)[ \t]*(?:本[章节课]|课程|章节)?目[ \t]*录[ \t]*(?:$|\n)"
    r"|(?:^|\n)[ \t]*CONTENTS[ \t]*(?:$|\n)",
    re.IGNORECASE,
)
_OUTLINE_HEADER_RE = re.compile(
    r"(?:^|\n)[ \t]*(?:[一二三四五六七八九十\d]+[、.．:：\s]*)?"
    r"(?:(?:本[章节课]|课程|章节|教学|学习)?(?:大[ \t]*纲|提[ \t]*纲|学习目标|教学目标|知识目标|能力目标|素养目标|思政目标"
    r"|知识框架|知识结构|内容框架|知识脉络|学习要点|本章要点|本节要点|核心要点|教学重难点|重点与难点|重难点|课程导学|章节导学|本章导学)"
    r"|OUTLINE|AGENDA|LEARNING[ \t]+OBJECTIVES|OBJECTIVES)[ \t：:]*(?:$|\n)",
    re.IGNORECASE,
)
_OUTLINE_INLINE_RE = re.compile(
    r"(?:^|\n)[ \t]*(?:本[章节课]|课程|章节|教学|学习)?(?:大[ \t]*纲|提[ \t]*纲|学习目标|教学目标|知识目标|能力目标|素养目标|思政目标"
    r"|知识框架|知识结构|内容框架|知识脉络|教学重难点|重点与难点|课程导学|章节导学|本章导学)[ \t]*[：:]",
)
_OBJECTIVE_LINE_RE = re.compile(
    r"(?:^|\n)[ \t]*(?:(?:[•·▪●◆■□▸▹►\-*]|\d+[、.．)）]|[（(]\d+[)）]|[一二三四五六七八九十]+[、.．])[ \t]*)?"
    r"(?:熟练掌握|重点掌握|掌握|深入理解|理解|熟悉|了解|学会|能够|培养|树立|具备|明确)",
)
_OUTLINE_FOCUS_RE = re.compile(r"(?:重点|难点|目标)[ \t]*[：:]")
_COVER_EXTRA_RE = re.compile(
    r"特色教材|参考教材|普通高等教育|高等学校.*教材|主讲人?|授课教师|出版社|学院|课程名称|教学课件"
)
_ENDING_RE = re.compile(
    r"谢谢观看|感谢聆听|谢谢大家|感谢观看|敬请指正|Thank\s*You|THE\s*END"
    r"|本章小结|本节小结|课程小结|课后作业|思考与练习|作业与思考|Q\s*&\s*A",
    re.IGNORECASE,
)
_ENDING_THANKS_RE = re.compile(r"谢谢观看|感谢聆听|谢谢大家|感谢观看|Thank\s*You|THE\s*END", re.IGNORECASE)
_CHAPTER_ENUM_COUNT_RE = re.compile(r"第[一二三四五六七八九十百\d]+[章讲]")


_MATH_EXPR_RE = re.compile(r"[=∑∏√∫≈≠≤≥±÷×^]|(?:\|\s*[a-zA-Z0-9])")
_BARE_NUM_LINE_RE = re.compile(r"^[ \t]*[\(\[（【]?\s*-?\d+(?:\.\d+)?(?:\s*[,，;；\s]\s*-?\d+(?:\.\d+)?)*\s*[\)\]）】]?[ \t]*$")
_SHORT_DIVIDER_RE = re.compile(
    r"^(?:[•·▪●◆■□▸▹►\-\*\s]*)"
    r"(?:(?:步骤|任务|阶段|专题|模块|项目|部分|篇章|环节|实验|案例|情景)\s*[一二三四五六七八九十百零\d]+(?:[/／&、与和][一二三四五六七八九十百零\d]+)?"
    r"|第\s*[一二三四五六七八九十百零\d]+\s*(?:部分|篇|模块|单元|阶段|节)"
    r"|(?:Part|Section|Unit|Step|Module|Chapter|Topic|Task)\s*[A-Za-z\d]+)"
    r"(?:[ \t]*[：:、.\-—–·\s]|$)",
    re.IGNORECASE,
)


def _is_heading_like_sec_match(raw: str, match: re.Match[str]) -> bool:
    """过滤掉数学坐标/表格里的裸小数（如独占一行的 `1.5`、`2.3`），仅保留真实节号标题。"""
    line_end = raw.find("\n", match.end())
    rest = (raw[match.end():] if line_end < 0 else raw[match.end():line_end]).strip()
    if rest:
        if rest[0] in "=+-*/×÷<>≤≥,，;)）】]}":
            return False
        return bool(re.search(r"[\u3400-\u4dbf\u4e00-\u9fffA-Za-z]", rest))
    # 编号独占一行（竖排标题）：看下一条非空行是否为短标题而非纯数字/算式
    if line_end < 0:
        return False
    for nxt in raw[line_end + 1:].splitlines():
        nxt = nxt.strip()
        if not nxt:
            continue
        if _BARE_NUM_LINE_RE.match(nxt) or _MATH_EXPR_RE.search(nxt):
            return False
        return len(nxt) <= 28 and bool(re.search(r"[\u3400-\u4dbf\u4e00-\u9fffA-Za-z]", nxt))
    return False


def classify_slide(index: int, total_pages: int, raw_text: str, note_text: str = "") -> str:
    """将单页 PPT 分为 4 类：`cover`（封面页）、`toc`（目录/过渡页）、`ending`（小结/致谢页）、`content`（正文页）。"""
    raw = normalize_cjk_radicals(raw_text or "").strip()
    compact = re.sub(r"\s+", "", raw)
    note_chars = count_spoken_chars(note_text) if note_text else 0
    if not compact:
        return "cover" if index == 1 and total_pages > 1 and note_chars < 180 else "content"

    # 1. 小结 / 致谢页
    if _ENDING_THANKS_RE.search(raw) and len(compact) <= 90:
        return "ending"
    if total_pages >= 3 and index >= total_pages - 1 and _ENDING_RE.search(raw) and len(compact) <= 180 and note_chars < 220:
        return "ending"

    # 2. 目录 / 节过渡页（合并为一类）
    sec_matches = [
        m for m in _SECTION_RE.finditer(raw)
        if _valid_section(m.group(1)) and _is_heading_like_sec_match(raw, m)
    ]
    level2 = {".".join(m.group(1).split(".")[:2]) for m in sec_matches if m.group(1).count(".") == 1}
    level3 = {".".join(m.group(1).split(".")[:3]) for m in sec_matches if m.group(1).count(".") >= 2}
    if _TOC_HEADER_RE.search(raw):
        return "toc"
    has_math_expr = bool(_MATH_EXPR_RE.search(raw))
    if len(level2) >= 2 and len(compact) <= 320 and not has_math_expr:
        return "toc"
    if len(set(_CHAPTER_ENUM_COUNT_RE.findall(raw))) >= 3 and len(compact) <= 260 and not has_math_expr:
        return "toc"
    if len(level3) >= 3 and len(compact) <= 220 and not has_math_expr:
        return "toc"
    # 纯二级节过渡页：仅有单个二级节标题（不含三级小节、无长正文展开、且不含「——子主题」破折号副标题）
    if len(level2) == 1 and not level3 and len(compact) <= 45 and note_chars < 180 and not has_math_expr and "——" not in raw and "--" not in raw:
        lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
        non_head = [
            ln for ln in lines
            if not _SECTION_RE.match(ln) and not _CHAPTER_COVER_RE.match(ln) and ln not in ("目录", "本章内容")
        ]
        if len("".join(non_head)) <= 16:
            return "toc"
    # 通用短标题过渡页兜底（如「步骤八：模型调优」「任务二：数据清洗」「Part 3 案例分析」，无正文展开且无句末标点）
    if len(compact) <= 35 and note_chars < 180 and not has_math_expr and not _CN_SENTENCE_END.search(raw):
        non_empty_lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
        if 1 <= len(non_empty_lines) <= 2 and _SHORT_DIVIDER_RE.match(non_empty_lines[0]):
            return "toc"

    # 3. 封面页
    if index == 1:
        if (_CHAPTER_COVER_RE.search(raw) or _COVER_EXTRA_RE.search(raw)) and not sec_matches and len(compact) <= 150:
            return "cover"
        if not sec_matches and len(compact) <= 60 and note_chars < 180:
            return "cover"
    if not sec_matches and _CHAPTER_COVER_RE.search(raw) and len(compact) <= 120 and note_chars < 180:
        return "cover"

    return "content"


def _is_outline_page(raw: str, compact: str) -> bool:
    """判断一页是否属于大纲页（教学/学习目标、知识框架、重难点提纲或结构导图），与纯目录页区分。"""
    if not compact or _TOC_HEADER_RE.search(raw):
        return False
    if len(compact) <= 450 and (_OUTLINE_HEADER_RE.search(raw) or _OUTLINE_INLINE_RE.search(raw)):
        return True
    if len(compact) <= 320:
        obj_hits = len(_OBJECTIVE_LINE_RE.findall(raw))
        focus_hits = len(_OUTLINE_FOCUS_RE.findall(raw))
        if obj_hits >= 2 or (obj_hits >= 1 and focus_hits >= 1) or focus_hits >= 2:
            return True
    return False


def classify_page_category(
    index: int,
    total_pages: int,
    raw_text: str,
    *,
    has_figure: bool = False,
    note_text: str = "",
    vision_threshold: int | None = None,
) -> str:
    """将单页 PPT 分为 6 类（外加兼容 ending）：

    - `cover`：封面页
    - `outline`：大纲页（学习/教学目标、知识框架、重难点提纲、思维导图大纲）
    - `toc`：目录页（章节编号导航、纯章节过渡页）
    - `body_text`：正文纯文字页
    - `body_image`：正文纯图片页（文字为空或极少，语义主要在画面里）
    - `body_mixed`：正文文字+图片页（文字充足且含有效内容图）
    - `ending`：小结/致谢页（兼容已有控时与过滤逻辑）
    """
    raw = normalize_cjk_radicals(raw_text or "").strip()
    compact = re.sub(r"\s+", "", raw)
    if vision_threshold is None:
        from .config import VISION_REQUIRED_CHARS
        threshold = VISION_REQUIRED_CHARS
    else:
        threshold = int(vision_threshold)

    base = classify_slide(index, total_pages, raw, note_text)
    if base == "ending":
        return "ending"
    # 明确的大纲/目标/框架页优先于普通正文与多节号目录判定（但带明确「目录/Contents」标题的仍归 toc）
    if _is_outline_page(raw, compact):
        return "outline"
    if base in ("cover", "toc"):
        return base

    # 正文三模态细分
    if len(raw) < threshold:
        return "body_image"
    if has_figure:
        return "body_mixed"
    return "body_text"


def summarize_kinds_label(kinds: Sequence[str]) -> str:
    """将一组非正文页面的分类汇总为清晰的中文标签（替代「未编号」或裸「1.1」）。"""
    uniq = set(kinds)
    has_cover = "cover" in uniq
    has_toc = "toc" in uniq
    has_end = "ending" in uniq
    if has_cover and has_toc and not has_end:
        return "封面与目录"
    if has_cover and not has_toc and not has_end:
        return "封面页"
    if has_toc and not has_cover and not has_end:
        return "目录/过渡页"
    if has_end and not has_cover and not has_toc:
        return "小结/致谢页"
    if has_cover or has_toc or has_end:
        parts = []
        if has_cover:
            parts.append("封面")
        if has_toc:
            parts.append("目录/过渡")
        if has_end:
            parts.append("小结")
        return "与".join(parts) + "页"
    return "目录/过渡页"


def _extract_kp_items(knowledge_data: Any) -> tuple[list[tuple[str, str, list[int]]], dict[int, str], set[int]]:
    """把两种格式的 `knowledge_data` 统一抽成 `[(sec_num, pt_title, pages), ...]`、页→节号映射与 loose 集合。"""
    items: list[tuple[str, str, list[int]]] = []
    page_sec: dict[int, str] = {}
    loose: set[int] = set()

    def clean_pages(raw_pages: Any) -> list[int]:
        out: set[int] = set()
        for v in raw_pages if isinstance(raw_pages, (list, tuple, set)) else []:
            try:
                n = int(v)
            except (TypeError, ValueError):
                continue
            if n > 0:
                out.add(n)
        return sorted(out)

    def norm_sec(raw_sec: str) -> str:
        s = (raw_sec or "").strip()
        if not s or s == "本章":
            return ""
        m = _SEC_PREFIX_RE.match(s)
        if m and _valid_section(m.group(1)):
            return m.group(1)
        return s

    if isinstance(knowledge_data, dict):
        for v in knowledge_data.get("loose") or []:
            try:
                loose.add(int(v))
            except (TypeError, ValueError):
                continue
        for sec in knowledge_data.get("sections") or []:
            if not isinstance(sec, dict):
                continue
            sec_num = norm_sec(str(sec.get("number") or sec.get("section") or ""))
            for pg in clean_pages(sec.get("pages")):
                if sec_num and pg not in page_sec:
                    page_sec[pg] = sec_num
            for pt in sec.get("points") or []:
                if not isinstance(pt, dict):
                    continue
                title = str(pt.get("title") or pt.get("name") or "").strip()
                pages = clean_pages(pt.get("pages"))
                if title and pages:
                    items.append((sec_num, title, pages))
    elif isinstance(knowledge_data, (list, tuple)):
        for pt in knowledge_data:
            if not isinstance(pt, dict):
                continue
            sec_num = norm_sec(str(pt.get("section") or pt.get("number") or ""))
            title = str(pt.get("title") or pt.get("name") or "").strip()
            pages = clean_pages(pt.get("pages"))
            if title and pages:
                items.append((sec_num, title, pages))

    return items, page_sec, loose


def _is_toc_or_chapter_cover(raw_text: str) -> bool:
    """识别本章目录（列了 2 个以上两级节号）或短章封面/结束页。"""
    text = raw_text or ""
    level2 = {
        ".".join(m.group(1).split(".")[:2])
        for m in _SECTION_RE.finditer(text)
        if _valid_section(m.group(1)) and m.group(1).count(".") == 1
    }
    if len(level2) >= 2:
        return True
    if not level2 and _CHAPTER_COVER_RE.search(text) and len(re.sub(r"\s", "", text)) <= 120:
        return True
    return False


def assign_knowledge_groups(slides: Sequence[Any], knowledge_data: Any) -> list[tuple[str, list[Any]]]:
    """按知识点把 `slides` 归组，并将组名写回 `slide.section`。

    - 兼容 `knowledge.load()` 完整字典与扁平列表两种输入格式；
    - 忽略 `pages` 为空的空知识点；若无任何有效带页码知识点，回退 `assign_sections(slides, 3)`；
    - 同页被多个知识点引用时归入首个引用它的知识点，保证每张 slide 在 `groups` 中恰出现一次；
    - 未被知识点覆盖的封面/目录/小结页归入 `UNLABELED_SECTION`（章首/章尾或无节号）或各自节兜底。
    """
    if not slides:
        return []
    kp_items, sec_by_page, loose_pages = _extract_kp_items(knowledge_data)
    if not kp_items:
        return assign_sections(slides, 3)

    slide_pages = [int(getattr(s, "index", 0) or 0) for s in slides]
    valid_page_set = set(slide_pages)
    # 预分配：每个页码归入首个引用它的知识点
    page_to_kp: dict[int, int] = {}
    kp_assigned_pages: list[list[int]] = []
    for kp_idx, (_, _, pages) in enumerate(kp_items):
        claimed = [pg for pg in pages if pg in valid_page_set and pg not in page_to_kp]
        for pg in claimed:
            page_to_kp[pg] = kp_idx
        kp_assigned_pages.append(claimed)

    if not page_to_kp:
        return assign_sections(slides, 3)

    # 生成唯一组名（仅针对实际分配到页面的知识点；重名自动区分）
    used_names: set[str] = set()
    kp_group_name: dict[int, str] = {}
    for kp_idx, (sec_num, pt_title, _) in enumerate(kp_items):
        if not kp_assigned_pages[kp_idx]:
            continue
        if sec_num and sec_num != "本章":
            base = pt_title if pt_title.startswith(sec_num + " ") else f"{sec_num} {pt_title}".strip()
        else:
            base = pt_title
        name = base
        suffix = 2
        while name in used_names:
            name = f"{base}（{suffix}）"
            suffix += 1
        used_names.add(name)
        kp_group_name[kp_idx] = name

    covered_positions = [pos for pos, pg in enumerate(slide_pages) if pg in page_to_kp]
    first_cov = min(covered_positions)
    last_cov = max(covered_positions)

    order: list[str] = []
    buckets: dict[str, list[Any]] = {}
    carried_sec = ""
    for pos, (s, pg) in enumerate(zip(slides, slide_pages)):
        raw_text = getattr(s, "raw_text", "") or ""
        own_sec = "" if _is_toc_or_chapter_cover(raw_text) else detect_section(raw_text, 2)
        if own_sec:
            carried_sec = own_sec
        elif pg in sec_by_page:
            carried_sec = sec_by_page[pg]

        if pg in page_to_kp:
            group_key = kp_group_name[page_to_kp[pg]]
        else:
            if pg in loose_pages or _is_toc_or_chapter_cover(raw_text):
                group_key = UNLABELED_SECTION
            elif pos < first_cov or pos > last_cov:
                # 章首/章尾未被知识点覆盖的页：若自身带明确节号则归该节，否则归未编号（封面/目录/小结）
                group_key = own_sec or sec_by_page.get(pg) or UNLABELED_SECTION
            else:
                group_key = own_sec or sec_by_page.get(pg) or carried_sec or UNLABELED_SECTION

        s.section = group_key
        if group_key not in buckets:
            buckets[group_key] = []
            order.append(group_key)
        buckets[group_key].append(s)

    return [(k, buckets[k]) for k in order]


# ---------------------------------------------------------------- 审计

@dataclass
class PageTiming:
    """一页的时长账。"""

    page: int = 0
    section: str = ""
    chars: int = 0
    budget: int = 0
    pauses: int = 0
    seconds: float = 0.0
    over: bool = False          # 超出预算（严格）
    severe: bool = False        # 超出 10% 以上，值得压缩一次
    under: bool = False         # 低于预算 85% 以上，讲不够，要补一次
    expanded: bool = False      # 是否已经补过一次

    def to_dict(self) -> dict[str, Any]:
        return {
            "page": self.page,
            "section": self.section,
            "chars": self.chars,
            "budget": self.budget,
            "pauses": self.pauses,
            "seconds": round(self.seconds, 1),
            "time": format_time(self.seconds),
            "over": self.over,
            "severe": self.severe,
            "under": self.under,
            "expanded": self.expanded,
        }


@dataclass
class SectionTiming:
    """一节的时长账。"""

    section: str = ""
    pages: list[int] = field(default_factory=list)
    chars: int = 0
    budget: int = 0
    seconds: float = 0.0
    target_minutes: float = SECTION_TARGET_MINUTES
    #: 这一节讲义的口播字数（没有讲义是 0）
    note_chars: int = 0

    @property
    def over(self) -> bool:
        return self.seconds > self.target_minutes * 60.0

    @property
    def budget_ratio(self) -> float:
        """预算是讲义字数的几倍（没有讲义返回 0）。"""
        return self.budget / self.note_chars if self.note_chars else 0.0

    @property
    def squeezed(self) -> bool:
        """时间偏紧：预算不到讲义的 `SQUEEZE_RATIO`，讲稿只能删展开、留要点。"""
        return self.note_chars > 0 and self.budget_ratio < SQUEEZE_RATIO

    @property
    def under(self) -> bool:
        """这一节讲得不够（低于目标 85%）。"""
        return self.seconds < self.target_minutes * 60.0 * MIN_FILL_RATIO

    def to_dict(self) -> dict[str, Any]:
        return {
            "section": self.section,
            "pages": list(self.pages),
            "page_count": len(self.pages),
            "chars": self.chars,
            "budget": self.budget,
            "seconds": round(self.seconds, 1),
            "time": format_time(self.seconds),
            "target_minutes": self.target_minutes,
            "over": self.over,
            "under": self.under,
            "note_chars": self.note_chars,
            "budget_ratio": round(self.budget_ratio, 2),
            "squeezed": self.squeezed,
        }


@dataclass
class PacingReport:
    """整份讲稿的时长审计结果。"""

    target_minutes: float = SECTION_TARGET_MINUTES
    chars_per_min: float = CHARS_PER_MIN
    section_level: int = 2
    pages: list[PageTiming] = field(default_factory=list)
    sections: list[SectionTiming] = field(default_factory=list)

    #: 整章目标时长（分钟）。「一个 PPT 讲一个半小时」就是它。
    chapter_minutes: float = CHAPTER_TARGET_MINUTES
    #: 实际生效的单节上限：整章时长按水填充分给各节后，最长的一节能拿到多少分钟
    #: （不超过 target_minutes）。节多的时候它会低于 target_minutes，时长表里会说明是哪一条在起作用。
    effective_section_minutes: float = SECTION_TARGET_MINUTES
    #: 不注水的话这一章的内容够讲多少分钟（每页按讲义字数 × 1.5 封顶；不管单节上限）。
    #: 0 表示还没有讲义、算不出来。
    content_minutes: float = 0.0
    #: 各节分到的时长加起来（受单节上限、整章上限和内容三方面约束）。0 表示没有讲义。
    plan_minutes: float = 0.0
    #: 整章时长有没有参与限制。按知识点分段时不参与（2026-11-19）：老师要的是一个个知识点短视频，
    #: 不出整章视频，整章总时长只是各知识点加起来的结果；拿它当上限会把内容多的知识点压短。
    #: 这时 `chapter_minutes` 照样记着（切回按节分段时还用得上），只是不起作用。
    chapter_limited: bool = True

    @property
    def total_chars(self) -> int:
        return sum(p.chars for p in self.pages)

    @property
    def total_seconds(self) -> float:
        return sum(p.seconds for p in self.pages)

    @property
    def chapter_over(self) -> bool:
        """整章是否超过目标时长。不限整章时长时没有「超」这回事。"""
        return self.chapter_limited and self.total_seconds > self.chapter_minutes * 60.0

    @property
    def content_limited(self) -> bool:
        """内容撑不满整章目标：时长表和界面写「本章内容约够 N 分钟」。"""
        return self.chapter_limited and 0 < self.content_minutes < self.chapter_minutes - 0.5

    @property
    def plan_seconds(self) -> float:
        """这一章计划讲多久：有讲义时是各节分到的时长之和，没有讲义按整章目标
        （不限整章时长又没有讲义时没有计划可比，就是实际时长）。"""
        if self.plan_minutes > 0:
            return self.plan_minutes * 60.0
        if not self.chapter_limited:
            return self.total_seconds
        return self.chapter_minutes * 60.0

    @property
    def chapter_short(self) -> bool:
        """还没有讲义时，讲稿比整章目标短了 15% 以上。

        有讲义时不再判「讲不够」：每页预算是讲义 × 1.5 的上限，讲稿通常只有讲义的
        0.7~0.9 倍，拿上限比永远「短」。真正要提醒的是时间偏紧的节（`squeezed_sections`）。
        """
        if self.content_minutes > 0:
            return False
        return self.total_seconds < self.plan_seconds * MIN_FILL_RATIO

    @property
    def shortfall_seconds(self) -> float:
        """离计划还差多少秒（够了就返回 0）。"""
        return max(0.0, self.plan_seconds - self.total_seconds)

    @property
    def under_pages(self) -> list[PageTiming]:
        return [p for p in self.pages if p.under]

    @property
    def under_sections(self) -> list[SectionTiming]:
        return [s for s in self.sections if s.under]

    @property
    def section_limit_is_binding(self) -> bool:
        """是「整章时长」在压单节预算，还是「单节上限」在起作用。"""
        return self.effective_section_minutes < self.target_minutes - 1e-9

    @property
    def over_pages(self) -> list[PageTiming]:
        return [p for p in self.pages if p.over]

    @property
    def severe_pages(self) -> list[PageTiming]:
        return [p for p in self.pages if p.severe]

    @property
    def over_sections(self) -> list[SectionTiming]:
        return [s for s in self.sections if s.over]

    @property
    def squeezed_sections(self) -> list[SectionTiming]:
        return [s for s in self.sections if s.squeezed and s.section != UNLABELED_SECTION]

    def to_dict(self) -> dict[str, Any]:
        return {
            "target_minutes_per_section": self.target_minutes,
            "chapter_minutes": self.chapter_minutes,
            "chapter_limited": self.chapter_limited,
            "effective_section_minutes": round(self.effective_section_minutes, 2),
            "section_limit_binding": self.section_limit_is_binding,
            "chars_per_min": self.chars_per_min,
            "section_level": self.section_level,
            "total_chars": self.total_chars,
            "total_seconds": round(self.total_seconds, 1),
            "total_time": format_time(self.total_seconds),
            "chapter_over": self.chapter_over,
            "chapter_short": self.chapter_short,
            "content_minutes": round(self.content_minutes, 1),
            "content_limited": self.content_limited,
            "plan_minutes": round(self.plan_minutes, 1),
            "squeezed_sections": [s.section for s in self.squeezed_sections],
            "shortfall_seconds": round(self.shortfall_seconds, 1),
            "shortfall_time": format_time(self.shortfall_seconds),
            "over_page_count": len(self.over_pages),
            "under_page_count": len(self.under_pages),
            "over_pages": [p.page for p in self.over_pages],
            "under_pages": [p.page for p in self.under_pages],
            "over_sections": [s.section for s in self.over_sections],
            "under_sections": [s.section for s in self.under_sections],
            "sections": [s.to_dict() for s in self.sections],
            "pages": [p.to_dict() for p in self.pages],
        }


def _slide_text(slide: Any) -> str:
    """优先量讲稿，没有讲稿就退回讲义/原文（用于还没生成讲稿时的预估）。"""
    for attr in ("script", "script_clean", "note_final", "note", "raw_text"):
        v = getattr(slide, attr, "")
        if v:
            return str(v)
    return ""


def _slide_weight(slide: Any) -> float:
    text = getattr(slide, "note_final", "") or getattr(slide, "note", "") \
        or getattr(slide, "raw_text", "")
    return float(len(text))


def content_cap(slide: Any) -> int | None:
    """这一页讲稿最多给多少字：讲义口播字数 × `CONTENT_RATIO`。

    还没有讲义（预检时只有文字层）返回 None，不封顶：拿文字层算会把预算压得太小。
    """
    note = getattr(slide, "note_final", "") or getattr(slide, "note", "")
    if not note:
        return None
    return max(MIN_PAGE_BUDGET, int(count_spoken_chars(note) * CONTENT_RATIO))


def minutes_for_chars(chars: float, n_pages: int, chars_per_min: float = CHARS_PER_MIN,
                      buffer_ratio: float = BUFFER_RATIO) -> float:
    """`char_budget_for_section` 反过来：念完这么多字（含每页转场）要几分钟。"""
    if chars_per_min <= 0:
        return 0.0
    seconds = chars / chars_per_min * 60.0 + TRANSITION_SECONDS * max(0, n_pages)
    return seconds / max(1e-9, 1.0 - buffer_ratio) / 60.0


def fill_minutes(needs: Sequence[float], available: float) -> tuple[list[float], float]:
    """水填充：每节拿 `min(需要, L)`，L 取到总和刚好用完 `available`。

    都满足得了就各拿各的需要，返回的 L 是无穷大（整章时长没在压任何一节）。
    需要是无穷大（没有讲义、算不出来）的节就是等分：和以前 `整章 ÷ 节数` 一样。
    """
    if not needs:
        return [], float("inf")
    if sum(needs) <= available:
        return list(needs), float("inf")
    remaining = max(0.0, float(available))
    order = sorted(needs)
    level = remaining / len(order)
    for i, need in enumerate(order):
        level = remaining / (len(order) - i)
        if need >= level:
            break
        remaining -= need
    return [min(need, level) for need in needs], level


def audit(
    slides: Sequence[Any],
    section_minutes: float = SECTION_TARGET_MINUTES,
    chars_per_min: float = CHARS_PER_MIN,
    level: int = 2,
    chapter_minutes: float = CHAPTER_TARGET_MINUTES,
    knowledge_points: Any = None,
) -> PacingReport:
    """算好每页预算（写回 `slide.section` / `slide.char_budget`）并给出时长账。

    幂等：跑一次给「还没写讲稿」的页算预算，生成完再跑一次就是最终审计。

    **两条时长约束怎么同时满足**：

    - 单节上限（`section_minutes`，默认 10 分钟；`level == SECTION_LEVEL_KP` 时为单知识点上限）；
    - 整章目标（`chapter_minutes`，默认 90 分钟，「一个 PPT 讲一个半小时」）。

    小节一多这两条就打架（实测第5章 18 个小节，10 分钟/节 = 180 分钟，
    是整章目标的两倍）。

    **按知识点分段时只有前一条**：整章时长不参与（`PacingReport.chapter_limited` 是 False），
    每个知识点拿 `min(单知识点上限, 内容需要)`，整章总时长是加出来的结果。

    **两条都是上限，不是要讲满的量**。每节先算「不注水要讲多久」：
    每页按讲义字数 × 1.5 封顶（`content_cap`），合起来折成分钟，再夹到单节上限以内。
    然后把整章时长水填充给各节（`fill_minutes`）：内容少的节拿它需要的，
    省下来的给内容多的节。全都满足了整章就比目标短，`content_minutes` 记下内容够讲多久。
    还没有讲义时每节的需要算不出来，退回等分：`min(section_minutes, 整章 ÷ 节数)`。
    封面/目录那类「未编号」组不参与分配，最多给 `UNLABELED_MINUTES`，从整章里先扣掉。
    """
    if int(level) == SECTION_LEVEL_KP:
        groups = assign_knowledge_groups(slides, knowledge_points)
    else:
        groups = assign_sections(slides, level)
    total_pages = max((int(getattr(s, "index", 0) or 0) for s in slides), default=len(slides))
    slide_kinds = {
        id(s): (
            str(getattr(s, "page_type", "") or "").strip()
            if str(getattr(s, "page_type", "") or "").strip() in PAGE_CATEGORY_LABELS
            else classify_page_category(
                int(getattr(s, "index", 0) or 0),
                total_pages,
                getattr(s, "raw_text", "") or "",
                has_figure=bool(getattr(s, "has_figure", False)),
                note_text=getattr(s, "note_final", "") or getattr(s, "note", "") or "",
            )
        )
        for s in slides
    }
    caps: dict[int, int | None] = {}
    for s in slides:
        base_cap = content_cap(s)
        kind_cap = PAGE_KIND_MAX_CHARS.get(slide_kinds[id(s)])
        if base_cap is not None and kind_cap is not None:
            caps[id(s)] = min(base_cap, kind_cap)
        else:
            caps[id(s)] = base_cap

    def need(members: Sequence[Any]) -> float:
        page_caps = [caps[id(s)] for s in members]
        if any(c is None for c in page_caps):
            return float("inf")
        return minutes_for_chars(sum(page_caps), len(members), chars_per_min)

    needs = {key: need(members) for key, members in groups}
    unlabeled = min(UNLABELED_MINUTES, needs.get(UNLABELED_SECTION, UNLABELED_MINUTES))
    real = [key for key, _ in groups if key != UNLABELED_SECTION]
    available = max(0.0, float(chapter_minutes) - (unlabeled if UNLABELED_SECTION in needs else 0.0))
    chapter_limited = int(level) != SECTION_LEVEL_KP and chapter_minutes > 0
    if chapter_limited:
        shares, fill_level = fill_minutes(
            [min(float(section_minutes), needs[key]) for key in real], available)
    else:
        shares, fill_level = [min(float(section_minutes), needs[key]) for key in real], float("inf")
    targets = dict(zip(real, shares))
    effective = min(float(section_minutes), fill_level)

    content = plan = 0.0
    if all(v != float("inf") for v in needs.values()):
        extra = unlabeled if UNLABELED_SECTION in needs else 0.0
        content = sum(needs[key] for key in real) + extra
        plan = sum(shares) + extra

    report = PacingReport(target_minutes=section_minutes,
                          chars_per_min=chars_per_min,
                          section_level=int(level),
                          chapter_minutes=chapter_minutes,
                          effective_section_minutes=effective,
                          content_minutes=content,
                          plan_minutes=plan,
                          chapter_limited=chapter_limited)

    for key, members in groups:
        # 封面/目录这类「还没进正文」的页不给满，最多 2 分钟
        target = unlabeled if key == UNLABELED_SECTION else targets[key]
        total_budget = char_budget_for_section(len(members), target, chars_per_min)
        budgets = allocate_page_budgets(
            [_slide_weight(s) for s in members], total_budget,
            # 单页上限不能低于本节总预算，否则「只有 1 页的小节」分不到时间；
            # 真正卡住它的是内容上限（讲义字数 × 1.5）
            max_page=max(MAX_PAGE_BUDGET, total_budget),
            caps=[caps[id(s)] for s in members])

        sec = SectionTiming(section=key, target_minutes=target,
                            note_chars=sum(count_spoken_chars(
                                getattr(s, "note_final", "") or getattr(s, "note", ""))
                                for s in members))
        for slide, budget in zip(members, budgets):
            slide.char_budget = budget
            text = _slide_text(slide)
            chars = count_spoken_chars(text)
            seconds = estimate_seconds(text, chars_per_min)
            row = PageTiming(
                page=int(getattr(slide, "index", 0)),
                section=key,
                chars=chars,
                budget=budget,
                pauses=count_pauses(text),
                seconds=seconds,
                over=chars > budget,
                severe=chars > budget * OVERRUN_TOLERANCE,
                under=chars < budget * MIN_FILL_RATIO,
                expanded=bool(getattr(slide, "expanded", False)),
            )
            report.pages.append(row)
            sec.pages.append(row.page)
            sec.chars += chars
            sec.budget += budget
            sec.seconds += seconds
        report.sections.append(sec)

    return report


# ---------------------------------------------------------------- 给人看的表

def summary_line(report: PacingReport) -> str:
    """一行话总结，给 CLI 打印用。"""
    parts = [f"预计口播 {format_time(report.total_seconds)}"
             f"（{report.total_chars} 字，按 {report.chars_per_min:.0f} 字/分钟）"]
    if report.content_limited:
        parts.append(f"本章内容约够 {report.content_minutes:.0f} 分钟"
                     f"（整章上限 {report.chapter_minutes:g} 分钟，不注水）")
    if report.chapter_over:
        parts.append(f"⚠️ 超过整章上限 {report.chapter_minutes:g} 分钟"
                     f"（超 {format_time(report.total_seconds - report.chapter_minutes * 60)}）")
    elif report.chapter_short:
        parts.append(f"比计划短 {format_time(report.shortfall_seconds)}")
    elif not report.chapter_limited:
        parts.append(f"按知识点分段，每个知识点不超过 {report.target_minutes:g} 分钟，不限整章时长")
    elif not report.content_limited:
        parts.append(f"✅ 在整章上限 {report.chapter_minutes:g} 分钟以内")
    if report.squeezed_sections:
        names = "、".join(f"{s.section}（{len(s.pages)} 页 {s.target_minutes:.0f} 分钟，"
                          f"约为讲义的 {s.budget_ratio:.0%}）" for s in report.squeezed_sections[:5])
        parts.append(f"⚠️ {len(report.squeezed_sections)} 节时间偏紧：{names}")
    if report.over_sections:
        names = "、".join(f"{s.section}（{format_time(s.seconds)}/"
                          f"{s.target_minutes:g} 分钟）" for s in report.over_sections[:5])
        parts.append(f"⚠️ {len(report.over_sections)} 节超预算：{names}")
    if report.over_pages:
        pages = "、".join(str(p.page) for p in report.over_pages[:10])
        parts.append(f"超预算页 {len(report.over_pages)} 页（第 {pages} 页）")
    return "；".join(parts)


def format_pages(pages: Sequence[int], limit: int = 12) -> str:
    """把页码列表写成人看的样子。

    连续就写 `7–12`；**不连续就照实列**（`7、8、11、12`）。
    踩过的坑：同一个节号可能出现在不连续的位置（页面文字里同时出现
    `5.1.2` 和 `5.1.3` 的引用），按 key 合并分组之后，用「首–末」表示
    页码范围会写出 `7–12` 和 `10–13` 这种**互相重叠**的假区间。
    """
    if not pages:
        return ""
    ordered = sorted(pages)
    if len(ordered) == 1:
        return str(ordered[0])
    if ordered == list(range(ordered[0], ordered[-1] + 1)):
        return f"{ordered[0]}–{ordered[-1]}"
    shown = "、".join(str(p) for p in ordered[:limit])
    return shown + (f" 等 {len(ordered)} 页" if len(ordered) > limit else "")


def render_markdown(report: PacingReport, title: str = "") -> str:
    """把审计结果写成 `时长表.md`。"""
    head = f"# {title} 讲稿时长表\n" if title else "# 讲稿时长表\n"
    lines = [
        head,
        f"> 语速按 **{report.chars_per_min:.0f} 字/分钟**（中文口播，已含自然停顿）；"
        f"每页转场 {TRANSITION_SECONDS:.0f} 秒；每个 `{PAUSE_MARK}` "
        f"{PAUSE_SECONDS:.1f} 秒；全局余量 {BUFFER_RATIO:.0%}。\n",
        (f"> 两条上限：**整章不超过 {report.chapter_minutes:g} 分钟**"
         f"（一个 PPT 一堂课），**每{'知识点' if report.section_level == SECTION_LEVEL_KP else '节'}不超过 {report.target_minutes:g} 分钟**"
         + ("（按知识点分组）。" if report.section_level == SECTION_LEVEL_KP
            else f"（按 {report.section_level} 级节号分组）。")
         + "都是上限，不是要讲满的量："
         f"每页预算按讲义字数 × {CONTENT_RATIO:g} 封顶。\n"
         if report.chapter_limited else
         f"> 上限：**每个知识点不超过 {report.target_minutes:g} 分钟**（按知识点分组，一个知识点一段短视频）；"
         f"不限整章时长，整章总时长是各知识点加起来的结果。是上限，不是要讲满的量："
         f"每页预算按讲义字数 × {CONTENT_RATIO:g} 封顶。\n"),
        (f"> **本章内容约够 {report.content_minutes:.0f} 分钟**，比整章上限短，不注水。\n"
         if report.content_limited else ""),
        (f"> 实际生效的单节上限 = **{report.effective_section_minutes:.1f} 分钟**"
         + ("（节数偏多，是整章时长在压单节）\n" if report.section_limit_is_binding
            else "（单节上限没被整章时长压低）\n")
         if report.chapter_limited else ""),
        f"> 合计：**{report.total_chars} 字 / 预计 {format_time(report.total_seconds)}**"
        + (f"　⚠️ 超整章上限 {format_time(report.total_seconds - report.chapter_minutes * 60)}\n"
           if report.chapter_over
           else (f"　比计划短 {format_time(report.shortfall_seconds)}\n"
                 if report.chapter_short else "\n")),
    ]

    if report.under_sections:
        lines.append("\n比计划短 "
                     f"{1 - MIN_FILL_RATIO:.0%} 以上的节："
                     + "、".join(f"`{s.section}`（{format_time(s.seconds)}/"
                                 f"{s.target_minutes:.1f} 分钟）"
                                 for s in report.under_sections[:12])
                     + "\n")

    if report.squeezed_sections:
        lines.append("\n⚠️ 时间偏紧的节（预算不到讲义字数的 "
                     f"{SQUEEZE_RATIO:.0%}，讲稿只能删掉展开、留要点）："
                     + "、".join(f"`{s.section}`（{len(s.pages)} 页 / {s.target_minutes:.1f} 分钟 / "
                                 f"约为讲义的 {s.budget_ratio:.0%}）"
                                 for s in report.squeezed_sections) + "\n")

    if report.over_sections:
        lines.append("\n⚠️ 超出目标时长的小节："
                     + "、".join(f"`{s.section}`（{format_time(s.seconds)}）"
                                 for s in report.over_sections) + "\n")

    lines.append("\n## 按节汇总\n")
    lines.append("| 节 | 页数 | 页码 | 口播字数 | 预算 | 预计时长 | 目标 | 状态 |")
    lines.append("| --- | ---: | --- | ---: | ---: | ---: | ---: | --- |")
    for s in report.sections:
        span = format_pages(s.pages)
        if s.over:
            state = f"⚠️ 超 {format_time(s.seconds - s.target_minutes * 60)}"
        elif s.under:
            state = f"短 {format_time(s.target_minutes * 60 - s.seconds)}"
        else:
            state = "✅"
        lines.append(f"| `{s.section}` | {len(s.pages)} | {span} | {s.chars} | "
                     f"{s.budget} | {format_time(s.seconds)} | "
                     f"{s.target_minutes:.1f} 分钟 | {state} |")

    thin = [s for s in report.sections
            if s.pages and s.budget / len(s.pages) < THIN_PAGE_BUDGET]
    if thin:
        lines.append("\n> ⚠️ 下面这些节**页数多、目标时长短**，平均每页只有不到 "
                     f"{THIN_PAGE_BUDGET} 字，讲稿会很紧："
                     + "、".join(f"`{s.section}`（{len(s.pages)} 页 / "
                                 f"平均 {s.budget // len(s.pages)} 字）" for s in thin) + "。\n"
                     "> 要么拆成两节，要么把 `--section-minutes` 调大。\n")

    lines.append("\n## 逐页明细\n")
    lines.append("| 页 | 节 | 口播字数 | 预算 | 停顿 | 预计时长 | 状态 |")
    lines.append("| ---: | --- | ---: | ---: | ---: | ---: | --- |")
    for p in report.pages:
        if p.severe:
            state = "⚠️ 超预算较多"
        elif p.over:
            state = "略超"
        elif p.under:
            state = "偏短" + ("（已补过）" if p.expanded else "")
        else:
            state = "✅"
        lines.append(f"| {p.page} | `{p.section}` | {p.chars} | {p.budget} | "
                     f"{p.pauses} | {format_time(p.seconds)} | {state} |")
    lines.append(f"| **合计** | | **{report.total_chars}** | "
                 f"**{sum(p.budget for p in report.pages)}** | "
                 f"**{sum(p.pauses for p in report.pages)}** | "
                 f"**{format_time(report.total_seconds)}** | |")

    lines.append("\n## 怎么调\n")
    lines.append(f"- 某页超预算：改这一页的讲义（删掉重复表述），再 `--regen-pages N` 重跑该页。\n")
    if report.content_limited:
        lines.append(f"- 本章内容约够 {report.content_minutes:.0f} 分钟，比整章上限短："
                     f"讲稿按内容写，不凑时长。确实要讲满，得在课件里补内容，"
                     f"或者加 `--fill-to-budget`（会让模型补写，容易扯远）。\n")
    if report.squeezed_sections:
        lines.append("- 时间偏紧的节：想讲完整，调大单节上限，或改按小节（4.1.1）分组，"
                     "再重新生成讲稿。\n")
    if report.chapter_short:
        lines.append(f"- 讲稿比计划短 {format_time(report.shortfall_seconds)}：模型写得比上限短，"
                     f"内容讲清楚了就不用管；觉得某页讲得太简略，改这一页讲义后重新生成该页。\n")
    if report.chapter_over:
        lines.append(f"- 整章超时：这一章的内容量装不进 {report.chapter_minutes:g} 分钟，"
                     f"要么拆成两个 PPT，要么把 `--chapter-minutes` 调大。\n")
    if report.section_limit_is_binding:
        lines.append(f"- 单节预算被压到 {report.effective_section_minutes:.1f} 分钟，"
                     f"是因为小节数 × {report.target_minutes:g} 分钟超过了整章目标；"
                     f"想让每节讲得更从容，就得减少小节数或加长整章时间。\n")
    lines.append("- 教师反馈「上次讲超了」：用 `--speech-rate` 传实测语速"
                 "（例如 30 分钟讲了 5400 字 → 180 字/分钟）重跑。\n")
    return "\n".join(lines)
