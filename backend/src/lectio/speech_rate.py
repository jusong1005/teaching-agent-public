"""用**真实音频**校准口播语速。

为什么要单独一个模块
--------------------
`pacing.py` 里有个常量 `CHARS_PER_MIN`（默认 243），整个时长预算都建在它上面：
预算算多算少、一页讲够没讲够、成片多长，全看它准不准。但它一直是**估**出来的。

而实际上答案就在磁盘上：`audio/page_NNN.mp3` 是 edge-tts 按讲稿合成出来的，
mp3 头里的时长（mutagen 读，纯 Python，不用 ffmpeg）就是"这段话念出来要多久"。
于是可以得到**实测语速**：

    实测语速 = 这一页要念的字数 × 60 ÷ 这一页的音频秒数

两处必要的校正：

1. **减掉句间停顿**：讲稿里的 `[停顿]` 会被合成成静音（默认 0.5 秒/个），
   它不属于"念字"的时间。所以"有效语速"用 `音频秒数 − 停顿数 × PAUSE_SECONDS` 做分母；
   同时也报出未校正的 raw 值，方便对比。
2. **只数要念的字**：用 `pacing.count_spoken_chars`（标点、markdown 标记、
   `[停顿]` 这类方括号提示都不算），和预算用的是同一个计数器。

两者一起，才能回答"现在这个 243 到底偏了多少"。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator

from . import pacing

#: 现行标准值（写进文档、界面上拿来对比的那个数）。
#: 依据：2026-11-08 用 `python -m backend.speech_rate` 量了 28 页真实音频——
#:   20,613 字 / 84.4 分钟 → 原始 244.2、扣掉停顿 244.9 字/分钟。
#: 取整到 244（前端 `lib/pacing.ts` 早已用 244，这里统一过来）。
STANDARD_CHARS_PER_MIN = 244.0

#: 判定"口径不一致"的容差：实测与声明差 2% 以内算同一口径
TOLERANCE = 0.02


def _read_mp3_seconds(path: Path) -> tuple[float | None, str]:
    """读 mp3 精确时长。优先 mutagen；没有就按 MPEG 帧头码率估算（兼容 48k/96k/128k，兜底 48kbps）。"""
    if not path.exists():
        return None, "missing"
    try:
        from mutagen.mp3 import MP3  # 纯 Python，只读头

        return float(MP3(str(path)).info.length), "mutagen"
    except ImportError:
        from . import tts

        raw = path.read_bytes()
        if not raw:
            return None, "unreadable"
        return round(tts.estimate_mp3_seconds(raw), 3), "estimated-bytes"
    except Exception:  # 损坏文件
        return None, "unreadable"


def _page_markdown(directory: Path, index: int) -> str:
    """这一页要念的文本：优先逐页讲稿文件，退回 report.json 里的 script_clean。"""
    speech_file = directory / "讲稿" / f"page_{index:03d}.md"
    if speech_file.exists():
        return speech_file.read_text(encoding="utf-8", errors="ignore")
    report = directory / "report.json"
    if report.exists():
        try:
            data = json.loads(report.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            return ""
        for page in data.get("pages") or []:
            if int(page.get("index") or 0) == index:
                return str(page.get("script_clean") or page.get("script") or "")
    return ""


@dataclass
class PageSample:
    page: int
    chars: int
    pauses: int
    audio_seconds: float
    source: str
    chars_per_min_raw: float
    chars_per_min_effective: float


@dataclass
class SpeechRateReport:
    course: str
    pages: int = 0
    total_chars: int = 0
    total_audio_seconds: float = 0.0
    total_pause_seconds: float = 0.0
    raw_rate: float = 0.0
    effective_rate: float = 0.0
    declared_rate: float | None = None
    standard_rate: float = STANDARD_CHARS_PER_MIN
    verdict: str = "unknown"
    sources: dict[str, int] = field(default_factory=dict)
    samples: list[PageSample] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "course": self.course,
            "pages": self.pages,
            "totalChars": self.total_chars,
            "totalAudioSeconds": round(self.total_audio_seconds, 1),
            "totalPauseSeconds": round(self.total_pause_seconds, 1),
            "rawRate": round(self.raw_rate, 1),
            "effectiveRate": round(self.effective_rate, 1),
            "declaredRate": self.declared_rate,
            "standardRate": self.standard_rate,
            "declaredMatchesMeasured": (
                None
                if self.declared_rate is None or not self.effective_rate
                else abs(self.declared_rate - self.effective_rate) <= TOLERANCE * self.effective_rate
            ),
            "declaredIsStandard": (
                None if self.declared_rate is None else abs(self.declared_rate - self.standard_rate) < 0.5
            ),
            "verdict": self.verdict,
            "sources": self.sources,
            "samples": [vars(s) for s in self.samples],
            "notes": self.notes,
        }


def _iter_pages(directory: Path) -> Iterator[int]:
    audio = directory / "audio"
    if audio.is_dir():
        for file in sorted(audio.glob("page_*.mp3")):
            match = re.search(r"(\d+)", file.name)
            if match:
                yield int(match.group(1))
        return
    speech = directory / "讲稿"
    if speech.is_dir():
        for file in sorted(speech.glob("page_*.md")):
            match = re.search(r"(\d+)", file.name)
            if match:
                yield int(match.group(1))


def calibrate(course_dir: Path | str) -> SpeechRateReport:
    """量一门课的实测语速。没有音频就如实说"没得量"。"""
    directory = Path(course_dir)
    report = SpeechRateReport(course=directory.name)

    pacing_json = directory / "pacing.json"
    if pacing_json.exists():
        try:
            data = json.loads(pacing_json.read_text(encoding="utf-8"))
            if data.get("chars_per_min"):
                report.declared_rate = float(data["chars_per_min"])
        except json.JSONDecodeError:
            pass

    pages = list(_iter_pages(directory))
    if not pages:
        report.verdict = "no-audio"
        report.notes.append("没有 audio/page_*.mp3，也没有 讲稿/page_*.md —— 无从校准")
        return report

    has_audio = (directory / "audio").is_dir() and any((directory / "audio").glob("page_*.mp3"))
    if not has_audio:
        # 只有讲稿、没跑 --tts：量不了，但"声明值是不是现行口径"仍然能判断
        report.verdict = "no-audio"
        report.notes.append(
            f"只有讲稿、没有音频（没跑 --tts），无法量实测语速；"
            f"该产物声明 {report.declared_rate if report.declared_rate is not None else '（无）'} 字/分钟"
            + ("" if report.declared_rate is None or abs(report.declared_rate - report.standard_rate) < 0.5
               else f"，现行标准 {report.standard_rate:.0f}，属于旧口径")
        )
        return report

    for index in pages:
        seconds, source = _read_mp3_seconds(directory / "audio" / f"page_{index:03d}.mp3")
        report.sources[source] = report.sources.get(source, 0) + 1
        if seconds is None or seconds <= 0:
            continue
        text = _page_markdown(directory, index)
        chars = pacing.count_spoken_chars(text)
        pauses = pacing.count_pauses(text)
        if chars <= 0:
            continue
        pause_seconds = pauses * pacing.PAUSE_SECONDS
        raw = chars * 60.0 / seconds
        usable = max(1.0, seconds - pause_seconds)
        effective = chars * 60.0 / usable
        report.samples.append(
            PageSample(
                page=index,
                chars=chars,
                pauses=pauses,
                audio_seconds=round(seconds, 3),
                source=source,
                chars_per_min_raw=round(raw, 1),
                chars_per_min_effective=round(effective, 1),
            )
        )
        report.total_chars += chars
        report.total_audio_seconds += seconds
        report.total_pause_seconds += pause_seconds

    report.pages = len(report.samples)
    if not report.pages:
        report.verdict = "no-audio"
        report.notes.append("音频文件读不出时长（损坏？），或讲稿为空，没能得到样本")
        return report

    report.raw_rate = report.total_chars * 60.0 / report.total_audio_seconds
    usable_total = max(1.0, report.total_audio_seconds - report.total_pause_seconds)
    report.effective_rate = report.total_chars * 60.0 / usable_total

    if report.declared_rate is None:
        report.verdict = "no-declaration"
        report.notes.append("pacing.json 里没有 chars_per_min，无法判断声明口径")
    elif abs(report.declared_rate - report.effective_rate) <= TOLERANCE * report.effective_rate:
        report.verdict = "consistent"
    elif report.declared_rate < report.effective_rate:
        report.verdict = "declared-too-slow"
        report.notes.append(
            f"声明 {report.declared_rate:.0f} 比实测 {report.effective_rate:.1f} 慢 "
            f"{(1 - report.declared_rate / report.effective_rate) * 100:.1f}% —— "
            "按声明值做预算会把每页讲稿写得太长，成片超时"
        )
    else:
        report.verdict = "declared-too-fast"
        report.notes.append(
            f"声明 {report.declared_rate:.0f} 比实测 {report.effective_rate:.1f} 快 "
            f"{(report.declared_rate / report.effective_rate - 1) * 100:.1f}% —— "
            "按声明值做预算会把讲稿写得太短，成片装不满目标时长"
        )
    if abs(report.standard_rate - report.effective_rate) > TOLERANCE * report.effective_rate:
        report.notes.append(
            f"实测与现行标准值 {report.standard_rate:.0f} 不符，"
            "要么改标准值，要么说明这段音频不是用当前参数合成的"
        )
    return report


def calibrate_all(out_dir: Path | str) -> list[SpeechRateReport]:
    root = Path(out_dir)
    if not root.is_dir():
        return []
    return [calibrate(p) for p in sorted(root.iterdir()) if p.is_dir()]
