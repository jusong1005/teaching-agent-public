"""字幕：把 edge-tts 的逐句时间变成可用的字幕文件。

时间从哪来（这是关键）
----------------------
**不是估算的**。edge-tts 合成时边发 `SentenceBoundary` 事件（offset/duration，
单位 100 纳秒），`tts.edge_synth()` 顺手就收下来了。实测精度：一页 681 字的讲稿
发出 37 条边界，最后一条结束于 171.01 s，音频总长 171.07 s —— 只差 0.06 s。

计划书 8.3 写的两条路（「优先用 TTS 逐句时长」/「拿不到则按字符数摊分」），
我们走的是**第一条**，不需要第二条的估算。

需要做的是「切短」
------------------
句子边界是按 `。！？` 切的，一条可能长达 50 多字（实测最长 52 字 / 12.7 秒），
一行字幕放不下。所以对过长的句子**在标点处再切一刀**，
并把这一句的**精确时长按字数比例**分给各小段 —— 大时间轴仍然精确，
只有句子内部是均分。

产物
----
    output/<章名>/subtitle/
    ├── all.srt            成片字幕（绝对时间，给整片用）
    ├── all.vtt            同上，WebVTT 格式
    ├── page_001.srt       单页字幕（**页内相对时间**，给单页片段烧字幕用）
    ├── page_001.json      程序可读：{page, start, end, text} 列表
    └── cues.json          全部字幕的合并清单
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Sequence

from . import pacing

#: 一条字幕的字数上限。中文一行约 20 字，两行 40 字；
#: 取 24 是为了尽量一行放下（教学视频字幕越短越好读）。
MAX_CUE_CHARS = 24

#: 一条字幕的最短显示时间。太短会一闪而过，看不清。
MIN_CUE_SECONDS = 0.8

#: 断句用的标点（按优先级）。切的时候保留标点在前一段末尾。
#:
#: **句末标点也要列进来**：cue 一般是一整句、内部只有逗号，但句尾那个 `。`
#: 恰恰是最好的切点（意味着「不用切」）。漏了它就会退化成硬切 —— 实测踩过。
_SPLIT_MARKS = "，、；：,;:。！？!?…"
_SPACE_RE = re.compile(r"[\r\n\t\u3000 ]+")
_ASCII_TOKEN_RE = re.compile(r"[A-Za-z0-9.]")


def _clean_cue_text(text: str | None) -> str:
    """把多行文本和连续空白压成单行，避免烧录进视频时竖着叠成很多行挡住课件。"""
    return _SPACE_RE.sub(" ", text or "").strip()


@dataclass
class Cue:
    """一条字幕。"""

    page: int = 0
    start: float = 0.0          # 绝对时间（成片时间轴，秒）
    end: float = 0.0
    text: str = ""
    #: 是否由「过长的句子切短」产生
    split: bool = False

    @property
    def seconds(self) -> float:
        return max(0.0, self.end - self.start)

    def to_dict(self) -> dict[str, Any]:
        return {"page": self.page, "start": round(self.start, 3),
                "end": round(self.end, 3), "text": self.text}


# ---------------------------------------------------------------- 切短

def split_text(text: str, max_chars: int = MAX_CUE_CHARS) -> list[str]:
    """把一句太长的话切成几段，尽量在标点处切。

    找标点的顺序（`HARD_CAP` 是硬上限）：

    1. 先在 `[max_chars/2, max_chars]` 里找 —— 最理想，一行放得下；
    2. 找不到就往后放宽到 `HARD_CAP` 再找 —— **宁可让这条字幕占两行，
       也不要在没有标点的地方硬切**。实测踩过：`……完整链` | `条来概括。`
       把「链条」这个词劈成了两半，读起来莫名其妙；
    3. 还是没有标点（一长串没有停顿的话）才硬切。

    标点跟着前一段走。
    """
    t = _clean_cue_text(text)
    if len(t) <= max_chars:
        return [t] if t else []

    hard_cap = max(max_chars * 2, max_chars + 8)
    parts: list[str] = []
    rest = t
    while len(rest) > max_chars:
        limit = min(len(rest), hard_cap)
        cut = -1
        # ① 理想窗口：找标点
        for i in range(min(max_chars, limit) - 1, max_chars // 2 - 1, -1):
            if rest[i] in _SPLIT_MARKS:
                cut = i + 1
                break
        # ② 放宽到 hard_cap：找最早的标点（宁可两行，不劈词）
        if cut <= 0:
            for i in range(max_chars, limit):
                if rest[i] in _SPLIT_MARKS:
                    cut = i + 1
                    break
        # ③ 无标点（如目录/条目列表）：在空格处断句，避免劈开编号或短语
        if cut <= 0:
            for i in range(min(max_chars, limit) - 1, max_chars // 2 - 1, -1):
                if rest[i] == " ":
                    cut = i + 1
                    break
        if cut <= 0:
            for i in range(max_chars, limit):
                if rest[i] == " ":
                    cut = i + 1
                    break
        # ④ 实在没有任何停顿才硬切；硬切时尽量别把连续字母/数字（如 03、4K、H.264）劈成两半
        if cut <= 0:
            cut = max_chars
            if cut < len(rest) and _ASCII_TOKEN_RE.match(rest[cut - 1]) and _ASCII_TOKEN_RE.match(rest[cut]):
                back = cut - 1
                while back > max_chars // 2 and _ASCII_TOKEN_RE.match(rest[back - 1]):
                    back -= 1
                if back > max_chars // 2:
                    cut = back
        parts.append(rest[:cut].strip())
        rest = rest[cut:].strip()
    if rest:
        parts.append(rest)
    return [p for p in parts if p]


def split_cue(page: int, start: float, end: float, text: str,
              max_chars: int = MAX_CUE_CHARS) -> list[Cue]:
    """把一条（可能很长的）句子按字数切成几条，时长按字数比例分配。"""
    pieces = split_text(text, max_chars)
    if not pieces:
        return []
    if len(pieces) == 1:
        return [Cue(page=page, start=start, end=end, text=pieces[0])]

    weights = [max(1, pacing.count_spoken_chars(p)) for p in pieces]
    total = sum(weights)
    span = max(0.0, end - start)
    out: list[Cue] = []
    cursor = start
    for i, (piece, w) in enumerate(zip(pieces, weights)):
        seg = span * w / total
        seg_end = end if i == len(pieces) - 1 else cursor + seg
        out.append(Cue(page=page, start=cursor, end=seg_end, text=piece, split=True))
        cursor = seg_end
    return out


# ---------------------------------------------------------------- 组装

def build_cues(pages: Sequence[Any], max_chars: int = MAX_CUE_CHARS) -> list[Cue]:
    """把每页的逐句时间拼成**成片时间轴**上的字幕。

    `pages` 每项要有 `page` / `seconds` / `cues`（`tts.PageAudio` 就能直接用）。
    页内时间是相对的，所以要加上这一页在成片里的起始秒数 —— 逐页累加即可，
    和视频拼接用的正是同一套时长，不会漂。
    """
    out: list[Cue] = []
    cursor = 0.0
    for p in pages:
        page = int(_get(p, "page", 0))
        seconds = float(_get(p, "seconds", 0.0) or 0.0)
        raw = list(_get(p, "cues", []) or [])
        for c in raw:
            text = (c.get("text") or "").strip()
            if not text:
                continue
            start = cursor + float(c.get("start") or 0.0)
            end = cursor + float(c.get("end") or 0.0)
            if end <= start:
                continue
            out.extend(split_cue(page, start, end, text, max_chars))
        cursor += seconds
    return _tidy(out)


def _get(item: Any, key: str, default: Any = None) -> Any:
    if isinstance(item, dict):
        return item.get(key, default)
    return getattr(item, key, default)


def _tidy(cues: list[Cue]) -> list[Cue]:
    """收拾重叠和过短的字幕。

    实测 edge-tts 的相邻边界会重叠约 0.05 秒（前一句的结束略晚于后一句的开始），
    重叠的字幕在播放器里会闪烁，所以要压平。
    """
    out: list[Cue] = []
    for c in cues:
        if out and c.start < out[-1].end:
            c.start = out[-1].end
        if c.end - c.start < MIN_CUE_SECONDS:
            c.end = c.start + MIN_CUE_SECONDS
        if c.end <= c.start:
            continue
        out.append(c)
    return out


# ---------------------------------------------------------------- 输出格式

def _srt_time(seconds: float) -> str:
    ms = max(0, int(round(seconds * 1000)))
    h, ms = divmod(ms, 3600000)
    m, ms = divmod(ms, 60000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def _vtt_time(seconds: float) -> str:
    return _srt_time(seconds).replace(",", ".")


def render_srt(cues: Sequence[Cue], offset: float = 0.0) -> str:
    """SRT 文本。`offset` 会从每条时间上减掉（写单页字幕时用）。"""
    blocks = []
    for i, c in enumerate(cues, 1):
        start = max(0.0, c.start - offset)
        end = max(start + 0.05, c.end - offset)
        line = _clean_cue_text(c.text)
        blocks.append(f"{i}\n{_srt_time(start)} --> {_srt_time(end)}\n{line}\n")
    return "\n".join(blocks)


def render_vtt(cues: Sequence[Cue]) -> str:
    blocks = ["WEBVTT", ""]
    for i, c in enumerate(cues, 1):
        line = _clean_cue_text(c.text)
        blocks.append(f"{i}\n{_vtt_time(c.start)} --> {_vtt_time(c.end)}\n{line}\n")
    return "\n".join(blocks)


def build_page_cues(
    page: int,
    raw_cues: Sequence[dict[str, Any]],
    max_chars: int = MAX_CUE_CHARS,
) -> list[Cue]:
    """构建单页相对时间轴字幕（供单页视频烧录及流水线提前编码复用，确保与批量写出字节一致）。"""
    out: list[Cue] = []
    for c in raw_cues or ():
        text = (c.get("text") or "").strip()
        if not text:
            continue
        start = max(0.0, float(c.get("start") or 0.0))
        end = float(c.get("end") or 0.0)
        if end <= start:
            continue
        out.extend(split_cue(page, start, end, text, max_chars))
    return _tidy(out)


def write_page_subtitle(
    page: int,
    raw_cues: Sequence[dict[str, Any]],
    out_dir: Path,
    max_chars: int = MAX_CUE_CHARS,
) -> Path | None:
    """写出单页的 `subtitle/page_NNN.srt` 与 `page_NNN.json`（页内相对时间）；无字幕时返回 None。"""
    cues = build_page_cues(page, raw_cues, max_chars)
    if not cues:
        return None
    sub_dir = Path(out_dir) / "subtitle"
    sub_dir.mkdir(parents=True, exist_ok=True)
    srt_path = sub_dir / f"page_{page:03d}.srt"
    json_path = sub_dir / f"page_{page:03d}.json"
    srt_path.write_text(render_srt(cues, offset=0.0), encoding="utf-8")
    json_path.write_text(
        json.dumps(
            [{"page": c.page, "start": round(c.start, 3), "end": round(c.end, 3), "text": c.text}
             for c in cues],
            ensure_ascii=False, indent=1,
        ),
        encoding="utf-8",
    )
    return srt_path


def write_subtitles(
    pages: Sequence[Any],
    out_dir: Path,
    max_chars: int = MAX_CUE_CHARS,
) -> dict[str, Any]:
    """写出全部字幕文件，返回 {路径们} + 字幕条数。

    单页字幕（`page_NNN.srt`）用**页内相对时间** —— 它是给「单页片段烧字幕」
    用的，片段自己的时间轴就是从 0 开始。成片字幕（`all.srt`）用绝对时间。
    """
    out_dir = Path(out_dir)
    sub_dir = out_dir / "subtitle"
    sub_dir.mkdir(parents=True, exist_ok=True)

    all_cues = build_cues(pages, max_chars)
    page_files: list[Path] = []
    seen_pages: set[int] = set()
    for p in pages:
        page = int(_get(p, "page", 0))
        if page in seen_pages:
            continue
        seen_pages.add(page)
        raw = list(_get(p, "cues", []) or [])
        srt_path = write_page_subtitle(page, raw, out_dir, max_chars)
        if srt_path is not None:
            page_files.append(srt_path)
    page_files.sort()

    all_srt = sub_dir / "all.srt"
    all_srt.write_text(render_srt(all_cues), encoding="utf-8")
    all_vtt = sub_dir / "all.vtt"
    all_vtt.write_text(render_vtt(all_cues), encoding="utf-8")
    cues_json = sub_dir / "cues.json"
    cues_json.write_text(json.dumps(
        {"count": len(all_cues),
         "pages": len(page_files),
         "items": [c.to_dict() for c in all_cues]},
        ensure_ascii=False, indent=1), encoding="utf-8")

    return {"subtitle_dir": sub_dir, "srt": all_srt, "vtt": all_vtt,
            "cues_json": cues_json, "page_files": page_files,
            "count": len(all_cues)}


def render_markdown(result: dict[str, Any], title: str, pages: Sequence[Any] = ()) -> str:
    """写出给人看的 `字幕清单.md`。"""
    cues = json.loads(Path(result["cues_json"]).read_text(encoding="utf-8"))["items"]
    lines = [
        f"# {title} · 字幕清单",
        "",
        f"> 共 **{result['count']}** 条字幕，覆盖 {len(result['page_files'])} 页。",
        "> 时间来自 edge-tts 的逐句边界事件（不是估算），"
        f"单条字幕上限 {MAX_CUE_CHARS} 字，过长的句子在标点处切短。",
        "",
        "## 产物",
        "",
        "| 文件 | 用途 | 时间基准 |",
        "| --- | --- | --- |",
        "| `subtitle/all.srt` | 整片外挂字幕 | 成片绝对时间 |",
        "| `subtitle/all.vtt` | 同上，WebVTT（网页播放器用） | 成片绝对时间 |",
        "| `subtitle/page_NNN.srt` | 单页片段烧字幕 | **页内相对时间** |",
        "| `subtitle/page_NNN.json` | 程序可读 | 页内相对时间 |",
        "| `subtitle/cues.json` | 全部字幕合并 | 成片绝对时间 |",
        "",
        "## 抽样（前 12 条）",
        "",
        "| 页 | 起 | 止 | 时长 | 文本 |",
        "| ---: | ---: | ---: | ---: | --- |",
    ]
    for c in cues[:12]:
        lines.append(f"| {c['page']} | {pacing.format_time(c['start'])} | "
                     f"{pacing.format_time(c['end'])} | "
                     f"{c['end'] - c['start']:.1f}s | {c['text']} |")
    if len(cues) > 12:
        lines.append(f"| … | | | | 其余 {len(cues) - 12} 条见 `subtitle/cues.json` |")

    longest = max((c["end"] - c["start"] for c in cues), default=0)
    lines += [
        "",
        f"最长一条 {longest:.1f} 秒，最短 "
        f"{min((c['end'] - c['start'] for c in cues), default=0):.1f} 秒。",
        "",
        "> 单页字幕的时间是**页内相对**的，因为单页片段自己的时间轴从 0 开始。",
        "> 成片字幕是绝对时间，两者相差该页在成片里的起始秒数。",
        "",
    ]
    return "\n".join(lines)
