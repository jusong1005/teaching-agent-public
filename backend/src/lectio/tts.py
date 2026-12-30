"""讲稿 → 音频（edge-tts）。

职责边界
--------
本模块只做一件事：**把每一页的讲稿合成成一个音频文件**，
并如实记下每页的真实时长。它不拼视频、不做字幕——那是后面链路的事。

产物
----
    output/<章名>/audio/
    ├── page_001.mp3      逐页音频（24 kHz / 48 kbps 单声道 MP3）
    ├── page_002.mp3
    ├── manifest.json     每页的时长 / 字数 / 内容哈希（给视频链路用）
    └── 音频清单.md        给人看的一张表

为什么用 mutagen 而不是 ffprobe
-------------------------------
本机没装 ffmpeg。`mutagen` 是纯 Python，能直接读 MP3 头拿到精确时长
（实测 7.75 s，与 24 kHz / 48 kbps CBR 的字节数推算完全一致）。
没装 mutagen 时退化为按字节数估算，误差在 CBR 下可忽略。

关于 `[停顿]`
-------------
实测 edge-tts 的**停顿上限约 0.5 秒**（句号 0.48 s、省略号 0.19 s、换行无额外效果），
做不出更长的静音。以前标记一律换成句号；讲稿提示词又让模型把停顿放在「关键数字之前」，
于是念成「分辨率是。一千九百二十」，一句话被劈成两半（老师说音频断句不对）。
现在看位置换（`prepare_speech_text`）：句号、逗号后面的停顿删掉（标点自己就停）；
数字、字母前面的删掉；句子中间别的位置换成逗号。提示词也改成只在一句话说完之后停顿。

发音替换表
----------
两张表：
- `assets/pronunciation.json`：全局的缩写读法，**可选**（`--pronounce` 打开）。
  中文音色念 `H.264`、`MMX` 这类缩写通常没问题，替换成 `H two six four` 反而会变成英文单词，
  效果必须靠人耳试听才能定，所以默认不用。
- 章目录里的 `读音.json`：老师在「读音」里确认过的词（`scan_readings` 把英文缩写、数字带符号的写法
  列出来给老师看，老师填读法、试听），**总是生效**，只影响念的文字，字幕仍显示原文。
符号类替换（`×`→`乘以`）明确有益，默认就做。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable, Sequence

from . import pacing
from .llm import BudgetExceeded

# ---------------------------------------------------------------- 默认值

#: edge-tts 的默认音色：晓晓，中文女声，edge-tts 里自然度实测最好。
EDGE_VOICE = "zh-CN-XiaoxiaoNeural"
#: 界面内置免费语音合成的固定标识（存于 `roles.tts`，不需要 API Key）
EDGE_PROVIDER_ID = "builtin:edge"
#: 界面提供的微软 edge-tts 精选普通话授课音色
EDGE_VOICES = {
    "zh-CN-XiaoxiaoNeural": "晓晓 · 自然女声",
    "zh-CN-YunxiNeural": "云希 · 阳光男声",
    "zh-CN-YunjianNeural": "云健 · 播音男声",
    "zh-CN-YunyangNeural": "云扬 · 专业播音男声",
    "zh-CN-XiaoyiNeural": "晓伊 · 温和女声",
}

#: 每种语音引擎的默认音色。没指定音色时用「模型分配 → 语音合成」那家的默认音色（`cli._tts_synth`、试听接口）。
ENGINE_DEFAULT_VOICE = {
    "qwen": "qwen:longshu_v3.1",
    "deepseek": "stella",
    "openai": "openai:alloy",
    "edge": EDGE_VOICE,
}

#: 默认音色：千问 3.1「龙书 · 播音男声」（`qwen-audio-3.1-tts-flash`，要阿里云百炼的 Key，计费）。
DEFAULT_VOICE = ENGINE_DEFAULT_VOICE["qwen"]

#: DeepSeek 官方语音合成的音色（见 `tts_deepseek.py`）。音色名决定走哪家：
#: 这两个走 DeepSeek，`qwen:` 开头的走千问（`tts_qwen.py`），`openai:` 开头的走通用 `/audio/speech`（`tts_openai.py`），其余走 edge-tts。
DEEPSEEK_VOICES = ("stella", "tide")
QWEN_PREFIX = "qwen:"
OPENAI_PREFIX = "openai:"
_EDGE_VOICE_RE = re.compile(r"^[a-z]{2,3}-[A-Z]{2}(-[A-Za-z]+)?-[A-Za-z]+Neural$")
_OPENAI_VOICE_RE = re.compile(r"^openai:[A-Za-z0-9_.:/@-]{1,120}$")

#: 音色试听默认文案与最大字数
DEFAULT_PREVIEW_TEXT = "大家好，欢迎来到本节课程，下面我们结合课件一起学习核心知识点。"
PREVIEW_MAX_CHARS = 120


def engine_of(voice: str) -> str:
    """`qwen`、`deepseek`、`openai` 或 `edge`。"""
    v = (voice or "").strip()
    if v.startswith(QWEN_PREFIX):
        return "qwen"
    if v.startswith(OPENAI_PREFIX):
        return "openai"
    return "deepseek" if v.lower() in DEEPSEEK_VOICES else "edge"


#: 语速 / 音量 / 音调，edge-tts 的写法（`+10%` / `-5%`）。
DEFAULT_RATE = "+0%"

#: 句子中间的 `[停顿]` 换成什么。句末的、数字前面的直接删掉，见 `prepare_speech_text`。
PAUSE_TEXT = "，"

#: 并发数。edge-tts 是免费公共服务，别打太狠。
DEFAULT_CONCURRENCY = 4

#: 失败页自动重试轮数，以及每轮之间等的秒数（递增）。
DEFAULT_RETRIES = 2
DEFAULT_RETRY_WAIT = 3.0

#: 语音合成连续多少页无一成功地连续失败即触发熔断，避免鉴权/欠费/断网时空跑 50 页 × 3 轮
FAST_FAIL_CONSECUTIVE = 5
_FATAL_TTS_STATUSES = (401, 402, 403, 404)
_FATAL_TTS_ERR_RE = re.compile(
    r"\bHTTP\s*(?:401|402|403|404)\b|InvalidApiKey|Arrearage|AccessDenied|InsufficientBalance|"
    r"非本机服务地址必须使用\s*https|目标地址不允许",
    re.IGNORECASE,
)


def is_fatal_tts_error(err: Exception) -> bool:
    """是否属于单次即可判定的配置/鉴权/欠费/费用上限错误（无需再试剩余页与重试轮）。"""
    if isinstance(err, (BudgetExceeded, ValueError)):
        return True
    if getattr(err, "status", None) in _FATAL_TTS_STATUSES:
        return True
    return bool(_FATAL_TTS_ERR_RE.search(str(err)))

#: 发音替换表的文件名（在 `paths.ASSETS_DIR` 里，源码运行时是 `代码/assets/`）
PRONUNCIATION_FILE = "pronunciation.json"

#: 每一章自己的读音表（在章产物目录里），老师在「读音」里确认过的词
COURSE_READINGS_FILE = "读音.json"

#: 24 kHz / 48 kbps 单声道 MP3 的字节率：每秒 6000 字节（无法识别帧头时的兜底默认值）。
MP3_BYTES_PER_SECOND = 6000.0


def _default_audio_meta(voice: str) -> tuple[int, str]:
    if engine_of(voice) in ("qwen", "deepseek", "openai"):
        return 96, "chunk"
    return 48, "sentence"


def _voice_supports_rate(voice: str) -> bool:
    eng = engine_of(voice)
    if eng == "deepseek":
        return False
    if eng == "qwen":
        from . import tts_qwen

        return not tts_qwen.is_legacy_voice(voice)
    return True


# ---------------------------------------------------------------- 数据结构

@dataclass
class PageAudio:
    """一页的音频账。"""

    page: int = 0
    path: str = ""
    seconds: float = 0.0
    chars: int = 0
    pauses: int = 0
    cached: bool = False
    error: str = ""
    hash: str = ""                  # 内容指纹，用于断点续跑
    #: 逐句时间（相对本页音频开头），字幕用
    cues: list[dict] = field(default_factory=list)
    bitrate: int = 0
    synth_mode: str = ""
    voice: str = ""
    rate: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "page": self.page,
            "path": self.path,
            "seconds": round(self.seconds, 2),
            "chars": self.chars,
            "pauses": self.pauses,
            "cached": self.cached,
            "error": self.error,
            "cues": len(self.cues),
        }


@dataclass
class AudioReport:
    """整章音频的汇总。"""

    voice: str = EDGE_VOICE
    rate: str = DEFAULT_RATE
    pages: list[PageAudio] = field(default_factory=list)
    seconds: float = 0.0            # 合成耗时（不是音频时长）
    #: 预算模型当时假设的语速，用来做校准对比（0 表示不比较）
    assumed_speech_rate: float = 0.0
    #: 若中途因致命错误或连续失败触发快速熔断，记录熔断原因
    aborted_reason: str = ""

    @property
    def total_chars(self) -> int:
        return sum(p.chars for p in self.pages)

    @property
    def spoken_chars(self) -> int:
        """只统计**真的合成了音频**的页。

        踩过的坑：失败页也带着字数（`chars` 在合成前就算好了），
        但 `seconds` 是 0。全算进去的话，28 页里 22 页失败时
        会算出「3490 字/分钟」这种荒唐的语速，还会给出离谱的校准建议。
        """
        return sum(p.chars for p in self.pages if p.seconds > 0)

    @property
    def measured_speech_rate(self) -> float:
        """从真实音频反推的语速（字/分钟）。"""
        return measured_rate(self.spoken_chars, self.total_seconds)

    @property
    def total_seconds(self) -> float:
        return sum(p.seconds for p in self.pages)

    @property
    def cached_pages(self) -> int:
        return sum(1 for p in self.pages if p.cached)

    @property
    def failed_pages(self) -> list[int]:
        return [p.page for p in self.pages if p.error]

    def timeline(self) -> list[dict[str, Any]]:
        """给视频链路用的时间轴：每页的起止秒数。

        逐页音频的时长**天然就是**图片该显示的时长，不需要估算，
        所以这里只做累加，不引入任何误差。
        """
        out: list[dict[str, Any]] = []
        cursor = 0.0
        for p in self.pages:
            out.append({
                "page": p.page,
                "start": round(cursor, 2),
                "end": round(cursor + p.seconds, 2),
                "seconds": round(p.seconds, 2),
                "audio": p.path,
            })
            cursor += p.seconds
        return out

    def to_dict(self) -> dict[str, Any]:
        return {
            "voice": self.voice,
            "rate": self.rate,
            "pages": len(self.pages),
            "cached_pages": self.cached_pages,
            "failed_pages": self.failed_pages,
            "total_seconds": round(self.total_seconds, 1),
            "total_time": pacing.format_time(self.total_seconds),
            "total_chars": self.total_chars,
            "measured_speech_rate": round(self.measured_speech_rate, 1),
            "assumed_speech_rate": self.assumed_speech_rate,
            "elapsed_seconds": round(self.seconds, 1),
            "items": [p.to_dict() for p in self.pages],
            "timeline": self.timeline(),
        }


# ---------------------------------------------------------------- 音色

#: 常用的中文音色（实测语速，`+0%` 档位）。换音色 = 换语速，要重新校准。
VOICE_NOTES = {
    "zh-CN-XiaoxiaoNeural": "晓晓·女声·通用",
    "zh-CN-XiaoyiNeural": "晓伊·女声·年轻",
    "zh-CN-YunxiNeural": "云希·男声·年轻",
    "zh-CN-YunjianNeural": "云健·男声·沉稳",
    "zh-CN-YunyangNeural": "云扬·男声·新闻播报",
    "zh-CN-YunxiaNeural": "云夏·男声·少年",
    "zh-CN-liaoning-XiaobeiNeural": "晓北·女声·东北官话",
    "zh-CN-shaanxi-XiaoniNeural": "晓妮·女声·中原官话",
    "zh-TW-HsiaoChenNeural": "曉臻·女声·台湾",
    "zh-TW-YunJheNeural": "雲哲·男声·台湾（slides-to-video 用的就是它）",
    "zh-HK-HiuMaanNeural": "曉曼·女声·粤语",
}


def format_voices(voices: Sequence[dict[str, Any]]) -> str:
    """把音色列表排成人看的表（纯函数，方便单测）。"""
    if not voices:
        return "（没有匹配的音色）"
    rows = sorted(voices, key=lambda v: (v.get("Locale", ""), v.get("ShortName", "")))
    width = max(len(v.get("ShortName", "")) for v in rows)
    lines = [f"{'音色':<{width}}  {'语言':<8}{'性别':<8}说明",
             "-" * (width + 30)]
    for v in rows:
        name = v.get("ShortName", "")
        lines.append(f"{name:<{width}}  {v.get('Locale', ''):<8}"
                     f"{v.get('Gender', ''):<8}{VOICE_NOTES.get(name, '')}")
    lines.append("")
    lines.append(f"共 {len(rows)} 个。换音色后**语速会变**，"
                 f"合成完会自动对账并告诉你新的实测语速。")
    return "\n".join(lines)


async def _list_voices_async(locale: str) -> list[dict[str, Any]]:
    import edge_tts

    voices = await edge_tts.list_voices()
    key = (locale or "").strip().lower()
    if key in ("", "all", "*"):
        return list(voices)
    return [v for v in voices if str(v.get("Locale", "")).lower().startswith(key)]


def list_voices(locale: str = "zh") -> list[dict[str, Any]]:
    """列出可用音色（需要联网）。`locale` 传 `all` 看全部。"""
    return asyncio.run(_list_voices_async(locale))


# ---------------------------------------------------------------- 文本准备

_PAUSE_RE = re.compile(r"\[\s*(?:停顿|pause)\s*\]", re.IGNORECASE)
_OTHER_MARK_RE = re.compile(r"\[[^\[\]]{0,12}\]")


#: 这些字符后面已经有停顿，再加标记就是重复
_PAUSE_AFTER_PUNCT = "。！？；，、：,.!?;:…—\n"


def _pause_for(match: "re.Match[str]") -> str:
    """一个停顿标记该换成什么：看它前后挨着的字。"""
    before = match.string[:match.start()].rstrip(" \t")
    after = match.string[match.end():].lstrip(" \t")
    if not before or not after:
        return ""                                   # 开头、结尾的停顿没意义
    if before[-1] in _PAUSE_AFTER_PUNCT or after[0] in _PAUSE_AFTER_PUNCT:
        return ""                                   # 标点自己就停
    if re.match(r"[0-9A-Za-z]", after[0]):
        return ""                                   # 「分辨率是。1920」：数字前面停会把一句话劈开
    return PAUSE_TEXT


def prepare_speech_text(text: str) -> str:
    """把讲稿正文变成「该念出来的字」。

    - `[停顿]`：标点后面、数字字母前面、开头结尾的删掉，句子中间别的位置换成逗号；
    - 其它方括号标记（`[重读]` 之类）直接删掉，不能念出来；
    - 收拾多余空行和重复标点。
    """
    t = re.sub(r"(?:\[\s*(?:停顿|pause)\s*\]\s*){2,}", "[停顿]", text or "", flags=re.IGNORECASE)
    t = _PAUSE_RE.sub(_pause_for, t)
    t = _OTHER_MARK_RE.sub("", t)
    t = re.sub(r"([。！？；])\1+", r"\1", t)          # 。。 → 。
    t = re.sub(r"[ \t]+\n", "\n", t)                 # 行尾空格
    t = re.sub(r"[ \t]{2,}", " ", t)
    t = re.sub(r"\n{2,}", "\n", t)
    return t.strip()


# ---------------------------------------------------------------- 发音替换

def load_pronunciation(path: Path | None = None) -> dict[str, str]:
    """读发音替换表。文件不存在或格式不对都返回空表，不抛异常。"""
    if path is None:
        from .paths import ASSETS_DIR
        path = ASSETS_DIR / PRONUNCIATION_FILE
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:
        return {}
    table = data.get("replacements")
    return {k: v for k, v in table.items() if isinstance(v, str)} if isinstance(table, dict) else {}


def apply_pronunciation(text: str, table: dict[str, str]) -> str:
    """按替换表改写读音。

    两条规则都是踩出来的：

    1. **按 key 长度降序**执行 —— 否则 `kHz` 会被 `Hz` 先匹配掉。
    2. 纯 ASCII 的 key 只要求**两侧不是英文字母**，**不排除数字** ——
       单位几乎总是跟在数字后面（`44.1kHz`、`2.26MB`），
       把数字也排除掉的话这些条目一个都命中不了。

    （`AIT` 里的 `AI` 仍会被挡住，`OpenAI` 里的 `AI` 也是。）
    """
    if not table:
        return text
    out = text
    for key in sorted(table, key=len, reverse=True):
        value = table[key]
        if key.isascii():
            out = re.sub(rf"(?<![A-Za-z]){re.escape(key)}(?![A-Za-z])", lambda _m: value, out)
        else:
            out = out.replace(key, value)
    return out


#: 默认只做「符号 → 中文读法」，这些是明确有益的。
#: 缩写类的替换（H.264 → H two six four）交给 `--pronounce`，必须人耳试听后再定。
SYMBOL_READINGS = {
    "×": "乘以", "÷": "除以", "≈": "约等于", "≤": "小于等于", "≥": "大于等于",
    "∑": "求和", "∫": "积分", "√": "根号",
}


def apply_symbol_readings(text: str) -> str:
    """把数学符号换成中文读法（不会被念成「乘号」「斜杠」）。"""
    out = text
    for sym, reading in SYMBOL_READINGS.items():
        out = out.replace(sym, reading)
    return out


# ---------------------------------------------------------------- 每章的读音表

def load_course_readings(out_dir: Path | str) -> dict[str, str]:
    """读章目录里的 `读音.json`：`{"items": [{"term": "H.264", "reading": "H 二六四"}]}`。没有就是空表。"""
    try:
        data = json.loads((Path(out_dir) / COURSE_READINGS_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    items = data.get("items") if isinstance(data, dict) else None
    out: dict[str, str] = {}
    for item in items if isinstance(items, list) else []:
        if isinstance(item, dict):
            term = str(item.get("term") or "").strip()
            reading = str(item.get("reading") or "").strip()
            if term and reading and term != reading:
                out[term] = reading
    return out


def save_course_readings(out_dir: Path | str, table: dict[str, str]) -> None:
    """写 `读音.json`（先写临时文件再换名）。空表就删掉文件。"""
    path = Path(out_dir) / COURSE_READINGS_FILE
    clean = {k.strip(): v.strip() for k, v in table.items()
             if k.strip() and v.strip() and k.strip() != v.strip()}
    if not clean:
        path.unlink(missing_ok=True)
        return
    body = {"version": 1, "items": [{"term": k, "reading": v} for k, v in sorted(clean.items())]}
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(json.dumps(body, ensure_ascii=False, indent=2).encode("utf-8"))
    tmp.replace(path)


def speech_text(slide: Any, course_table: dict[str, str] | None = None,
                global_table: dict[str, str] | None = None) -> str:
    """这一页最后送去合成的文字：朗读稿（没有就用讲稿）→ 去标记 → 本章读音 → 全局读音 → 符号读法。

    合成音频、判断音频是否过期、编辑器里的「朗读稿」都用它，三处对得上。
    """
    text = prepare_speech_text(getattr(slide, "script_tts", "") or slide.script_body)
    if course_table:
        text = apply_pronunciation(text, course_table)
    if global_table:
        text = apply_pronunciation(text, global_table)
    return apply_symbol_readings(text).strip()


#: 全大写后缀只有在属于合法计量单位时才算「数字和单位」，排除游程编码 `*6A*4RT*3SD*9E` 中的 `3S/4R/6A/9E/4RT/3SD` 等伪单位
_VALID_UPPER_UNITS = frozenset({
    "B", "KB", "MB", "GB", "TB", "PB",
    "K", "M", "G", "T", "P",
    "HZ", "KHZ", "MHZ", "GHZ", "THZ",
    "BPS", "KBPS", "MBPS", "GBPS",
    "FPS", "PPI", "DPI", "DB",
    "BIT", "BITS", "BYTE", "BYTES",
    "PX", "PT",
    "W", "KW", "MW", "GW", "V", "KV", "WH", "MAH", "AH",
})

#: 读音检查要列出来的写法。中文音色念英文缩写、数字带符号最容易出错，
#: 能不能念对只能靠听，所以程序只负责找出来，读法由老师定。
_READING_PATTERNS: tuple[tuple[str, "re.Pattern[str]"], ...] = (
    ("数字和符号", re.compile(
        r"(?<![A-Za-z0-9.*\-])\d+(?:\.\d+)?(?:[ \t]*(?:[:：/^~～×÷*]|(?<=\d)-(?=\d)|[xX](?=[ \t]*\d))[ \t]*\d+(?:\.\d+)?)+"
    )),
    ("数字和单位", re.compile(
        r"(?<![A-Za-z0-9.*])\d+(?:\.\d+)?[ \t]*([A-Za-z]{1,6})(?![A-Za-z0-9*])"
    )),
    ("英文缩写", re.compile(
        r"(?<![A-Za-z0-9.])[A-Za-z][A-Za-z0-9]*(?:[.\-+][A-Za-z0-9]+)*(?![A-Za-z0-9])"
    )),
)


_ABBREVIATION_RE = re.compile(r"[A-Z].*[A-Z]|\d|[.\-+]")


def scan_readings(pages: Sequence[tuple[int, str]]) -> list[dict[str, Any]]:
    """把要念的文字里容易读错的写法找出来：`[{term, kind, pages, count}]`，按第一次出现的页排。

    一个字母的（`x`、`A`）不列；普通英文单词（`Photoshop`、`Office`）中文音色一般读得对，也不列，
    只列缩写：两个以上大写字母、带数字或连接符的（`IBM`、`MP3`、`H.264`、`CD-I`）。
    数字带单位、带符号的整串列一次，里面的单位不再单独列。
    """
    found: dict[str, dict[str, Any]] = {}
    for page, text in pages:
        taken: list[tuple[int, int]] = []
        for kind, pattern in _READING_PATTERNS:
            for m in pattern.finditer(text or ""):
                if any(a < m.end() and m.start() < b for a, b in taken):
                    continue
                if kind == "数字和单位":
                    unit = m.group(1)
                    if unit.isupper() and unit not in _VALID_UPPER_UNITS:
                        continue
                term = m.group(0).strip()
                if kind == "英文缩写" and (len(term) < 2 or not _ABBREVIATION_RE.search(term)):
                    continue
                taken.append((m.start(), m.end()))
                row = found.setdefault(term, {"term": term, "kind": kind, "pages": [], "count": 0})
                row["count"] += 1
                if page not in row["pages"]:
                    row["pages"].append(page)
    return sorted(found.values(), key=lambda r: (r["pages"][0], r["term"]))


# ---------------------------------------------------------------- 时长

_MPEG_SAMPLE_RATES = {
    3: (44100, 48000, 32000),  # MPEG 1
    2: (22050, 24000, 16000),  # MPEG 2
    0: (11025, 12000, 8000),   # MPEG 2.5
}
_MPEG1_L3_BITRATES = (0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320, 0)
_MPEG2_L3_BITRATES = (0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160, 0)


def mpeg_bitrate_bps(data: bytes) -> tuple[int, int] | None:
    """从 MP3 字节流中解析首个合法 MPEG Layer III 帧头，返回 `(bitrate_bps, audio_offset)`。"""
    n = len(data)
    if n < 4:
        return None
    offset = 0
    if n >= 10 and data[:3] == b"ID3":
        flags = data[5]
        tag_size = (
            ((data[6] & 0x7F) << 21)
            | ((data[7] & 0x7F) << 14)
            | ((data[8] & 0x7F) << 7)
            | (data[9] & 0x7F)
        )
        id3_end = 10 + tag_size + (10 if (flags & 0x10) else 0)
        if id3_end < n:
            offset = id3_end

    scan_end = min(n - 4, offset + 16384)
    fallback: tuple[int, int] | None = None
    for pos in range(offset, scan_end + 1):
        if data[pos] != 0xFF or (data[pos + 1] & 0xE0) != 0xE0:
            continue
        b1, b2 = data[pos + 1], data[pos + 2]
        ver = (b1 >> 3) & 0x03
        layer = (b1 >> 1) & 0x03
        br_idx = (b2 >> 4) & 0x0F
        sr_idx = (b2 >> 2) & 0x03
        pad = (b2 >> 1) & 0x01
        if ver == 1 or layer != 1 or br_idx in (0, 15) or sr_idx == 3:
            continue
        sr_table = _MPEG_SAMPLE_RATES.get(ver)
        if not sr_table:
            continue
        sr = sr_table[sr_idx]
        kbps = (_MPEG1_L3_BITRATES if ver == 3 else _MPEG2_L3_BITRATES)[br_idx]
        if kbps <= 0:
            continue
        bps = kbps * 1000
        coeff = 144 if ver == 3 else 72
        frame_len = (coeff * bps) // sr + pad
        if frame_len < 4:
            continue
        if pos + frame_len + 2 <= n:
            nb0, nb1 = data[pos + frame_len], data[pos + frame_len + 1]
            if nb0 == 0xFF and (nb1 & 0xE0) == 0xE0 and ((nb1 >> 3) & 0x03) == ver and ((nb1 >> 1) & 0x03) == 1:
                return bps, pos
        elif pos + frame_len == n:
            return bps, pos
        elif fallback is None:
            fallback = (bps, pos)
    return fallback


def estimate_mp3_seconds(data: bytes) -> float:
    """无 mutagen 时的 MP3 时长估算：优先按帧头真实码率，识别不出再按默认字节率兜底。"""
    if not data:
        return 0.0
    parsed = mpeg_bitrate_bps(data)
    if parsed is not None:
        bps, audio_offset = parsed
        end = len(data) - 128 if len(data) >= audio_offset + 128 and data[-128:-125] == b"TAG" else len(data)
        audio_bytes = max(0, end - audio_offset)
        return audio_bytes / (bps / 8.0)
    return len(data) / MP3_BYTES_PER_SECOND


def mp3_seconds(data: bytes) -> float:
    """MP3 的时长（秒）。

    优先用 mutagen 读文件头（精确）；没装时按 MPEG 帧头码率估算，识别不出再兜底默认字节率。
    """
    try:
        import io

        from mutagen.mp3 import MP3
        return float(MP3(io.BytesIO(data)).info.length)
    except Exception:
        return estimate_mp3_seconds(data)


# ---------------------------------------------------------------- 合成

#: edge-tts **单次请求**的文本长度上限。
#:
#: 实测（zh-CN-XiaoxiaoNeural）：275 字成功、**330 字起必失败**
#: （报 `NoAudioReceived`，卡约 20 秒超时）。这是踩得最惨的一个坑 ——
#: 讲稿加长到平均 736 字/页之后，28 页里 22 页失败，
#: 而短文本（133 字）一直正常，很容易误判成「限流」。
#: 取 250 留余量；切点选在句末，不把一句话劈开。
MAX_SYNTH_CHARS = 250

#: 句末标点，切段用
_SENTENCE_END = "。！？；!?;…"

#: 单个片段内部的重试次数（比整页重试便宜得多）
CHUNK_RETRIES = 2
#: 单页内分段并发合成上限
CHUNK_CONCURRENCY = 3

#: 合成函数的签名：(文本, 音色, 语速) → (MP3 字节, 时长秒, 逐句时间)
#:
#: 逐句时间是 edge-tts 的 `SentenceBoundary` 事件，**相对本页音频开头**，
#: 形如 `[{"start": 0.1, "end": 4.9, "text": "……"}]`。字幕就靠它对齐。
SynthFn = Callable[[str, str, str], Awaitable[tuple[bytes, float, list[dict]]]]


def _cut_long_sentence(sentence: str, max_chars: int) -> list[str]:
    """一句话超过上限：先在逗号、顿号、冒号、空格处切，实在没有才按长度硬切。"""
    out: list[str] = []
    while len(sentence) > max_chars:
        window = sentence[:max_chars]
        cut = max(window.rfind(ch) for ch in "，、：,: ")
        cut = cut + 1 if cut >= max_chars // 3 else max_chars
        out.append(sentence[:cut])
        sentence = sentence[cut:]
    if sentence:
        out.append(sentence)
    return out


def split_for_synthesis(text: str, max_chars: int = MAX_SYNTH_CHARS) -> list[str]:
    """把长文本切成 edge-tts 能一次念完的片段。

    在**句末**切，不劈开句子；单句超长（没有句末标点）先在逗号处切，再没有才硬切。
    """
    t = (text or "").strip()
    if len(t) <= max_chars:
        return [t] if t else []

    chunks: list[str] = []
    cur = ""
    for sentence in _iter_sentences(t):
        if len(cur) + len(sentence) > max_chars and cur:
            chunks.append(cur)
            cur = ""
        if len(sentence) > max_chars:             # 单句本身超长 → 在逗号处切
            *head, sentence = _cut_long_sentence(sentence, max_chars)
            chunks.extend(head)
        cur += sentence
    if cur:
        chunks.append(cur)
    return [c for c in chunks if c]


def _iter_sentences(text: str) -> list[str]:
    """按句末标点切开，标点跟在前一句末尾。"""
    out: list[str] = []
    cur = ""
    for ch in text:
        cur += ch
        if ch in _SENTENCE_END:
            out.append(cur)
            cur = ""
    if cur:
        out.append(cur)
    return out


def _cue_key(text: str) -> str:
    return re.sub(r"[\W_]+", "", text or "")


def written_cues(cues: list[dict], spoken: str, written: str) -> list[dict]:
    """字幕显示讲稿的写法，时间仍用朗读稿的。

    有朗读稿（或发音表）时，念出来的是「一零二四」，讲稿里写的是「1024」。
    两份文本句数相同就逐句对上：每条字幕恰好盖住朗读稿的一句或几句，
    换成讲稿里对应的句子，念的原话留在 `spoken`。对不上就原样返回。
    """
    if not cues or spoken == written:
        return cues
    said, shown = _iter_sentences(spoken), _iter_sentences(written)
    if not said or len(said) != len(shown):
        return cues
    out: list[dict] = []
    i = 0
    for cue in cues:
        target = _cue_key(cue.get("text") or "")
        got, j = "", i
        while j < len(said) and len(got) < len(target):
            got += _cue_key(said[j])
            j += 1
        if got != target:
            return cues
        text = "".join(shown[i:j]).strip()
        if j == i or not text:
            out.append(cue)
        elif text == (cue.get("text") or "").strip():
            out.append(cue)
        else:
            out.append({**cue, "text": text, "spoken": cue.get("text") or ""})
        i = j
    return out


async def _synth_once(text: str, voice: str, rate: str) -> tuple[bytes, float, list[dict]]:
    """一次 edge-tts 请求（文本要短，见 `MAX_SYNTH_CHARS`）。"""
    import edge_tts

    communicate = edge_tts.Communicate(text, voice, rate=rate)
    audio = bytearray()
    cues: list[dict] = []
    async for chunk in communicate.stream():
        if chunk["type"] == "audio":
            audio.extend(chunk["data"])
        elif chunk["type"] == "SentenceBoundary":
            text_part = (chunk.get("text") or "").strip()
            if not text_part:
                continue
            start = float(chunk.get("offset") or 0) / 1e7
            duration = float(chunk.get("duration") or 0) / 1e7
            cues.append({"start": round(start, 3),
                         "end": round(start + duration, 3),
                         "text": text_part})
    data = bytes(audio)
    if not data:
        raise RuntimeError("edge-tts 没有返回音频数据（文本为空？网络被拦？")
    return data, mp3_seconds(data), cues


async def edge_synth(text: str, voice: str, rate: str) -> tuple[bytes, float, list[dict]]:
    """用 edge-tts 合成一段文本，返回 (MP3 字节, 时长, 逐句时间)。

    **长文本会自动切成多段分别合成再拼起来**（`MAX_SYNTH_CHARS`），
    因为 edge-tts 单次请求扛不住长文本。切段对结果是透明的：
    音频按字节拼接（同一编码器，能无缝接），逐句时间加上前面各段累计的时长。

    时长用 mutagen 从音频本身读，不靠词边界推算 —— 边界事件少算了尾部的静音，
    实测 7.69 s vs 真实 7.75 s。差得不多，但既然能拿准的就不估算。

    **逐句时间顺手就拿到了**：edge-tts 边合成边发 `SentenceBoundary` 事件
    （offset/duration，单位 100 纳秒），实测精度很高 —— 一页 681 字的讲稿
    发出 37 条边界，最后一条结束于 171.01 s，而音频总长 171.07 s，只差 0.06 s。
    所以字幕不需要「按字符数摊分」那种估算。
    """
    chunks = split_for_synthesis(text)
    if not chunks:
        raise RuntimeError("没有可合成的文本")

    sem = asyncio.Semaphore(CHUNK_CONCURRENCY)

    async def synth_chunk(chunk: str) -> tuple[bytes, float, list[dict]]:
        async with sem:
            last: Exception | None = None
            for attempt in range(CHUNK_RETRIES + 1):
                try:
                    return await _synth_once(chunk, voice, rate)
                except Exception as e:                  # 单段失败就地重试
                    last = e
                    if attempt < CHUNK_RETRIES:
                        await asyncio.sleep(1.0 * (attempt + 1))
            raise RuntimeError(f"分段合成失败（{len(chunk)} 字）：{last}")

    parts = await asyncio.gather(*(synth_chunk(chunk) for chunk in chunks))

    audio = bytearray()
    cues: list[dict] = []
    offset = 0.0
    for data, seconds, chunk_cues in parts:
        audio.extend(data)
        for c in chunk_cues:
            cues.append({"start": round(offset + c["start"], 3),
                         "end": round(offset + c["end"], 3),
                         "text": c["text"]})
        offset += seconds

    blob = bytes(audio)
    return blob, mp3_seconds(blob), cues


def preview_voice(voice: str = "", text: str = "", cache_dir: Path | None = None) -> bytes:
    """音色试听：校验音色与服务商、命中磁盘缓存直接返回 MP3，未命中则合成并原子写入缓存。"""
    from . import paths, providers, store

    chosen = (voice or "").strip()
    ep: dict[str, Any] = {}
    if not chosen:
        ep = providers.tts_endpoint()
        eng = str(ep.get("engine") or "")
        if eng == "openai":
            from . import tts_openai
            chosen = providers.default_voice(eng) or tts_openai.default_voice_for(str(ep.get("url") or ""), str(ep.get("model") or ""))
        else:
            chosen = providers.default_voice(eng) or ENGINE_DEFAULT_VOICE.get(eng, EDGE_VOICE)

    engine = engine_of(chosen)
    if engine == "qwen":
        from . import tts_qwen
        if not tts_qwen.is_supported_voice(chosen):
            raise ValueError(f"不支持的千问音色：{chosen}")
    elif engine == "openai":
        if not _OPENAI_VOICE_RE.match(chosen):
            raise ValueError(f"不支持的通用语音音色：{chosen}")
    elif engine == "deepseek":
        chosen = chosen.lower()
    elif not _EDGE_VOICE_RE.match(chosen):
        raise ValueError(f"不支持的音色：{chosen}")

    if engine in ("qwen", "deepseek", "openai"):
        if not ep:
            ep = providers.tts_endpoint()
        problem = providers.tts_problem(ep, engine)
        if problem:
            raise ValueError(problem)

    raw = (text or "").strip()
    clipped = raw[:PREVIEW_MAX_CHARS] if raw else DEFAULT_PREVIEW_TEXT
    spoken = apply_symbol_readings(prepare_speech_text(clipped)).strip()
    if not spoken:
        raise ValueError("没有要念的字")

    ep_url = (str(ep.get("url") or "") or "edge") if engine in ("qwen", "deepseek", "openai") else "edge"
    ep_model = str(ep.get("model") or "") if engine == "openai" else ""
    digest_src = f"{chosen}|{spoken}|{ep_url}|{ep_model}" if ep_model else f"{chosen}|{spoken}|{ep_url}"
    if engine in ("qwen", "deepseek", "openai"):
        digest_src += "|v2-96k"
    digest = hashlib.sha1(digest_src.encode("utf-8")).hexdigest()[:16]
    folder = Path(cache_dir) if cache_dir is not None else (paths.DEFAULT_WORK_DIR / "tts-preview")
    target = folder / f"{digest}.mp3"
    if target.is_file() and target.stat().st_size > 0:
        return target.read_bytes()

    if engine == "qwen":
        from . import tts_qwen
        synth: SynthFn = tts_qwen.make_synth(
            ep["key"], ep["url"],
            after=lambda call: store.record_call(call, run_id="tts-preview"),
        )
    elif engine == "deepseek":
        from . import tts_deepseek
        synth = tts_deepseek.make_synth(
            ep["key"], ep["url"],
            after=lambda call: store.record_call(call, run_id="tts-preview"),
        )
    elif engine == "openai":
        from . import tts_openai
        synth = tts_openai.make_synth(
            ep["key"], ep["url"],
            model=str(ep.get("model") or tts_openai.DEFAULT_MODEL),
            after=lambda call: store.record_call(call, run_id="tts-preview"),
        )
    else:
        synth = edge_synth

    audio, _seconds, _cues = asyncio.run(synth(spoken, chosen, DEFAULT_RATE))
    if not audio:
        raise RuntimeError("语音服务没有返回音频数据")
    folder.mkdir(parents=True, exist_ok=True)
    tmp = folder / f".{digest}.{threading.get_ident()}.{time.time_ns()}.tmp"
    try:
        tmp.write_bytes(audio)
        tmp.replace(target)
    finally:
        tmp.unlink(missing_ok=True)
    return audio


def content_hash(text: str, voice: str, rate: str) -> str:
    """这一页音频的内容指纹。讲稿或音色一变，指纹就变，缓存自动失效。"""
    h = hashlib.sha256()
    h.update(f"{voice}|{rate}|{text}".encode("utf-8"))
    return h.hexdigest()[:16]


# ---------------------------------------------------------------- 语速校准

#: 实测语速与预算假设相差超过这个比例就提醒校准。
RATE_ALERT_RATIO = 0.10


def measured_rate(chars: int, seconds: float) -> float:
    """从真实音频反推语速（字/分钟）。"""
    return chars / seconds * 60.0 if seconds > 0 else 0.0


def suggest_tts_rate(measured: float, assumed: float) -> float:
    """想让实测语速等于假设语速，`--tts-rate` 该给多少。

    实测 edge-tts 的 rate 是线性缩放：`+0%` 时 243 字/分钟，
    `-30%` 时 170，所以 `实测 ≈ 基准 × (1 + rate)`，反解即可。
    """
    if measured <= 0:
        return 0.0
    return max(-0.9, min(3.0, assumed / measured - 1.0))


def calibration_hint(report: "AudioReport", speech_rate: float) -> str:
    """把「实测语速」和「预算模型假设的语速」对一对，给出可执行的建议。

    这一步很关键：预算模型里的语速必须和真实音频一致，
    否则「预算 90 分钟」的讲稿实际时长会对不上。
    """
    chars = report.spoken_chars          # 只算真的合成出音频的页
    measured = measured_rate(chars, report.total_seconds)
    if not measured or not speech_rate:
        return ""

    ratio = measured / speech_rate - 1.0
    if abs(ratio) <= RATE_ALERT_RATIO:
        return (f"实测语速 {measured:.0f} 字/分钟，与预算假设的 {speech_rate:.0f} "
                f"一致 ✅（时长估算可信）")

    better = measured
    if not _voice_supports_rate(report.voice):
        return (
            f"⚠️ 实测语速 **{measured:.0f} 字/分钟**，预算模型假设的是 {speech_rate:.0f}"
            f"（差 {ratio:+.0%}）→ 讲稿的实际时长会与 `时长表.md` 的估算对不上。\n"
            f"     当前语音服务不支持调语速，建议让模型按真实语速写：`--speech-rate {better:.0f}` 重跑讲稿"
            f"（内容量要 {measured / speech_rate:.2f} 倍）\n"
            f"     （换音色后要重新校准：不同音色语速不一样）")
    suggested = suggest_tts_rate(measured, speech_rate)
    return (
        f"⚠️ 实测语速 **{measured:.0f} 字/分钟**，预算模型假设的是 {speech_rate:.0f}"
        f"（差 {ratio:+.0%}）→ 讲稿的实际时长会与 `时长表.md` 的估算对不上。\n"
        f"     两个改法，选一个：\n"
        f"     ① 让模型按真实语速写：`--speech-rate {better:.0f}` 重跑讲稿"
        f"（内容量要 {measured / speech_rate:.2f} 倍）\n"
        f"     ② 把语音放慢到与假设一致：`--tts-rate {suggested:+.0%}` 重新合成\n"
        f"     （换音色后要重新校准：不同音色语速不一样）")


async def _synthesize_all(
    jobs: Sequence[tuple[Any, str]],
    voice: str,
    rate: str,
    synth: SynthFn,
    concurrency: int,
    on_done: Callable[[int], None] | None = None,
    on_result: Callable[[int, Any], None] | None = None,
    abort_box: list[Exception] | None = None,
    max_consecutive_failures: int = FAST_FAIL_CONSECUTIVE,
) -> dict[int, tuple[bytes, float] | Exception]:
    """并发合成，返回 {页码: (字节, 时长) 或 异常}；命中致命错误或连续失败阈值时立刻熔断跳过剩余页。"""
    sem = asyncio.Semaphore(max(1, concurrency))
    out: dict[int, tuple[bytes, float] | Exception] = {}
    consecutive_failures = 0

    async def one(page: int, text: str) -> None:
        nonlocal consecutive_failures
        if abort_box:
            return
        async with sem:
            if abort_box:
                return
            try:
                outcome: Any = await synth(text, voice, rate)
            except Exception as e:                      # 单页失败不拖垮整章，但致命/连续错误触发熔断
                outcome = e
            out[page] = outcome
            if isinstance(outcome, Exception) or outcome is None:
                err_obj = outcome if isinstance(outcome, Exception) else RuntimeError("没有返回结果")
                consecutive_failures += 1
                if abort_box is not None and not abort_box and (
                    is_fatal_tts_error(err_obj)
                    or (max_consecutive_failures > 0 and consecutive_failures >= max_consecutive_failures)
                ):
                    abort_box.append(err_obj)
            else:
                consecutive_failures = 0
            if on_result is not None:
                on_result(page, outcome)
            if on_done is not None:
                on_done(page)

    await asyncio.gather(*(one(p, t) for p, t in jobs))
    return out


def run_tts(
    slides: Sequence[Any],
    out_dir: Path,
    voice: str = EDGE_VOICE,             # 不传 synth 时走 edge-tts，默认值也得是 edge-tts 的音色
    rate: str = DEFAULT_RATE,
    concurrency: int = DEFAULT_CONCURRENCY,
    pronounce: bool = False,
    pronunciation_path: Path | None = None,
    assumed_speech_rate: float = 0.0,
    retries: int = DEFAULT_RETRIES,
    retry_wait: float = DEFAULT_RETRY_WAIT,
    synth: SynthFn | None = None,
    verbose: bool = True,
    only_pages: set[int] | None = None,
    on_page_ready: Callable[[PageAudio], None] | None = None,
) -> AudioReport:
    """把每一页讲稿合成成音频，写进 `out_dir/audio/`。

    `only_pages`：只处理这几页。其余页**原样沿用清单里的记录**（不比对指纹、不重新合成），
    哪怕它们的讲稿也改过——老师点的是「重新合成本页」，别的页不该跟着动。

    断点续跑：`manifest.json` 里记着每页的**内容指纹**，
    讲稿没改的页直接复用已有 MP3，不再打一次网络请求。

    **失败的页会自动重试**（默认 2 轮，间隔递增）。实测 edge-tts 会瞬时抽风：
    一次跑 28 页时 22 页报 `NoAudioReceived`，但隔几分钟单发完全正常 ——
    属于限流/服务抖动，重试就能救回来，不必让教师自己再跑一遍。
    """
    t0 = time.time()
    audio_dir = Path(out_dir) / "audio"
    audio_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = audio_dir / "manifest.json"

    old = _load_manifest(manifest_path)
    table = load_pronunciation(pronunciation_path) if pronounce else {}
    course_table = load_course_readings(out_dir)

    report = AudioReport(voice=voice, rate=rate,
                         assumed_speech_rate=assumed_speech_rate)
    jobs: list[tuple[Any, str]] = []
    pending: dict[int, tuple[Any, str, str]] = {}       # 页码 → (slide, 文本, 指纹)

    for s in slides:
        # 有朗读稿（算式、符号已改成读法）就念朗读稿，否则念讲稿
        text = speech_text(s, course_table, table)
        if not text:
            continue

        page = int(getattr(s, "index", 0))
        path = audio_dir / f"page_{page:03d}.mp3"
        digest = content_hash(text, voice, rate)
        entry = old.get(str(page))

        if only_pages is not None and page not in only_pages:
            if entry and path.exists():
                report.pages.append(PageAudio(
                    page=page, path=str(path), seconds=float(entry.get("seconds") or 0.0),
                    chars=int(entry.get("chars") or 0), pauses=int(entry.get("pauses") or 0),
                    cached=True, hash=str(entry.get("hash") or ""),
                    cues=list(entry.get("cues") or []),
                    bitrate=int(entry.get("bitrate") or 0),
                    synth_mode=str(entry.get("synth_mode") or ""),
                    voice=str(entry.get("voice") or ""),
                    rate=str(entry.get("rate") or "")))
            continue

        if (entry and entry.get("hash") == digest and path.exists()
                and entry.get("voice") == voice and entry.get("rate") == rate
                and entry.get("cues") is not None):
            cached_audio = PageAudio(
                page=page, path=str(path), seconds=float(entry.get("seconds") or 0.0),
                # 口径必须和 pacing 一致：**数要念出来的字**，不数标点。
                # 用 len(text) 会把标点算进去，实测语速会虚高 13%。
                chars=pacing.count_spoken_chars(text),
                pauses=pacing.count_pauses(s.script_body),
                cached=True, hash=digest,
                cues=list(entry.get("cues") or []),
                bitrate=int(entry.get("bitrate") or 0),
                synth_mode=str(entry.get("synth_mode") or ""),
                voice=str(entry.get("voice") or voice),
                rate=str(entry.get("rate") or rate))
            report.pages.append(cached_audio)
            if on_page_ready is not None:
                on_page_ready(cached_audio)
            continue

        pending[page] = (s, text, digest)
        jobs.append((page, text))

    budget_hit: BudgetExceeded | None = None
    if jobs:
        # 失败的页自动重试：edge-tts 会瞬时抽风，重试就能救回来
        pending_jobs = dict(jobs)
        results: dict[int, tuple[bytes, float, list[dict]]] = {}
        flushed_pages: set[int] = set()
        last_errors: dict[int, Exception] = {}
        # 逐页即时落盘：每完成一页立刻原子写入 MP3 并刷新 manifest.json，
        # 避免整章合成中途被停止/重启时前序已付费页面白白丢失。
        live_items: dict[str, Any] = dict(old)
        flush_lock = threading.Lock()

        def flush_one(page: int, outcome: Any) -> None:
            if isinstance(outcome, Exception) or outcome is None:
                return
            s, text, digest = pending[page]
            data, seconds, cues = outcome
            path = audio_dir / f"page_{page:03d}.mp3"
            item_cues = written_cues(cues, text, prepare_speech_text(s.script_body))
            br, mode = _default_audio_meta(voice)
            rounded_sec = round(seconds, 2)
            spoken_chars = pacing.count_spoken_chars(text)
            pause_cnt = pacing.count_pauses(s.script_body)
            with flush_lock:
                _atomic_write_bytes(path, data)
                live_items[str(page)] = {
                    "seconds": rounded_sec,
                    "chars": spoken_chars,
                    "pauses": pause_cnt,
                    "voice": voice,
                    "rate": rate,
                    "hash": digest,
                    "file": path.name,
                    "bitrate": br,
                    "synth_mode": mode,
                    "cues": item_cues,
                }
                _write_manifest_items(manifest_path, voice, rate, live_items)
                flushed_pages.add(page)
            if on_page_ready is not None:
                on_page_ready(PageAudio(
                    page=page, path=str(path), seconds=rounded_sec,
                    chars=spoken_chars, pauses=pause_cnt, hash=digest,
                    cues=item_cues, bitrate=br, synth_mode=mode,
                    voice=voice, rate=rate))

        aborted_err: Exception | None = None
        for attempt in range(max(0, retries) + 1):
            if not pending_jobs:
                break
            if attempt and verbose:
                print(f"    重试 {len(pending_jobs)} 页（第 {attempt}/{retries} 轮，"
                      f"等 {retry_wait * attempt:.0f}s）", file=sys.stderr)
                time.sleep(retry_wait * attempt)
            def tick(_page: int) -> None:
                finished[0] += 1
                if verbose:             # 任务页靠这一行显示进度
                    print(f"    进度 {min(base + finished[0], total_pages)}/{total_pages}",
                          file=sys.stderr, flush=True)

            total_pages = len(report.pages) + len(pending)
            base, finished = total_pages - len(pending_jobs), [0]
            abort_box: list[Exception] = []
            got = asyncio.run(_synthesize_all(
                list(pending_jobs.items()), voice, rate, synth or edge_synth, concurrency,
                on_done=tick, on_result=flush_one, abort_box=abort_box))
            still: dict[int, str] = {}
            skipped_by_abort = 0
            for page, text in pending_jobs.items():
                if page not in got:
                    skipped_by_abort += 1
                    continue
                one = got.get(page)
                if isinstance(one, Exception) or one is None:
                    last_errors[page] = one if isinstance(one, Exception) \
                        else RuntimeError("没有返回结果")
                    if not isinstance(one, ValueError) and getattr(one, "status", None) not in (400, 401, 402, 403, 404, 413, 422):
                        still[page] = text
                else:
                    results[page] = one
                    last_errors.pop(page, None)
            pending_jobs = still
            # 花到费用上限（DeepSeek 语音合成计费）：不再重试，已合成的页照常写盘、记进清单，再往上抛
            budget_hit = next((e for e in last_errors.values() if isinstance(e, BudgetExceeded)), None)
            if budget_hit is not None:
                break
            if abort_box:
                aborted_err = abort_box[0]
                report.aborted_reason = str(aborted_err).strip()[:240] or type(aborted_err).__name__
                for page in pending:
                    if page not in results and page not in last_errors:
                        last_errors[page] = RuntimeError(f"已提前停止：{report.aborted_reason}")
                if verbose:
                    print(
                        f"    ⏹ 检测到致命或连续合成失败，已立即停止"
                        f"（跳过剩余 {skipped_by_abort} 页及后续重试）：{report.aborted_reason}",
                        file=sys.stderr,
                        flush=True,
                    )
                break

        for page, (s, text, digest) in sorted(pending.items()):
            path = audio_dir / f"page_{page:03d}.mp3"
            got = results.get(page)
            if got is None:
                err = last_errors.get(page)
                report.pages.append(PageAudio(
                    page=page, path="", chars=pacing.count_spoken_chars(text),
                    pauses=pacing.count_pauses(s.script_body),
                    error=str(err or "合成失败")[:200]))
                continue
            data, seconds, cues = got
            if page not in flushed_pages or not path.exists():
                _atomic_write_bytes(path, data)
            br, mode = _default_audio_meta(voice)
            report.pages.append(PageAudio(
                # 和清单里存的一样保留两位小数。分页视频的指纹里有时长：一键生成（--tts --video）
                # 以前用的是精确时长，之后的「生成视频 / 重新合成本页」读清单里的两位小数，
                # 指纹对不上，第一次就把全部分页视频重做一遍（39 页要好几分钟）。
                page=page, path=str(path), seconds=round(seconds, 2),
                chars=pacing.count_spoken_chars(text),
                pauses=pacing.count_pauses(s.script_body), hash=digest,
                cues=written_cues(cues, text, prepare_speech_text(s.script_body)),
                bitrate=br, synth_mode=mode, voice=voice, rate=rate))

    report.pages.sort(key=lambda p: p.page)
    report.seconds = time.time() - t0
    _save_manifest(manifest_path, report, old, keep_old=only_pages is not None)
    if budget_hit is not None:
        raise budget_hit
    return report


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    tmp = path.with_name(f".{path.name}.{threading.get_ident()}.{time.time_ns()}.tmp")
    try:
        tmp.write_bytes(data)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def _write_manifest_items(path: Path, voice: str, rate: str, items: dict[str, Any]) -> None:
    total = sum(float(v.get("seconds") or 0.0) for v in items.values() if isinstance(v, dict))
    payload = json.dumps(
        {"voice": voice, "rate": rate, "total_seconds": round(total, 1), "items": items},
        ensure_ascii=False, indent=1,
    ).encode("utf-8")
    _atomic_write_bytes(path, payload)


def _load_manifest(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        return data.get("items", {}) if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_manifest(path: Path, report: AudioReport, old: dict[str, Any], *, keep_old: bool = False) -> None:
    """写清单。局部重合成时保留其余历史页条目，失败的页不写进去。"""
    items: dict[str, Any] = {str(k): v for k, v in old.items() if isinstance(v, dict)} if keep_old else {}
    for p in report.pages:
        if p.error:
            items.pop(str(p.page), None)
            continue
        item: dict[str, Any] = {
            "seconds": round(p.seconds, 2),
            "chars": p.chars,
            "pauses": p.pauses,
            "voice": p.voice or report.voice,
            "rate": p.rate or report.rate,
            "hash": p.hash,
            "file": Path(p.path).name if p.path else "",
            # 逐句时间存进清单：这样 `--video-only` 不用重新合成就能做字幕
            "cues": p.cues,
        }
        if p.bitrate > 0:
            item["bitrate"] = p.bitrate
        if p.synth_mode:
            item["synth_mode"] = p.synth_mode
        items[str(p.page)] = item
    _write_manifest_items(path, report.voice, report.rate, items)


def render_markdown(report: AudioReport, title: str) -> str:
    """写出给人看的 `音频清单.md`。"""
    measured = report.measured_speech_rate
    lines = [
        f"# {title} · 音频清单",
        "",
        f"> 音色 `{report.voice}`，语速 `{report.rate}`；共 {len(report.pages)} 页，"
        f"合计 **{pacing.format_time(report.total_seconds)}**"
        f"（{report.spoken_chars} 字 → 实测 **{measured:.0f} 字/分钟**）。",
        f"> 合成耗时 {report.seconds:.1f}s（复用缓存 {report.cached_pages} 页）。",
        "",
        "| 页 | 音频 | 时长 | 累计 | 字数 | 停顿 | 状态 |",
        "| ---: | --- | ---: | ---: | ---: | ---: | --- |",
    ]
    cursor = 0.0
    for p in report.pages:
        cursor += p.seconds
        name = Path(p.path).name if p.path else "—"
        state = "❌ " + p.error if p.error else ("复用" if p.cached else "✅")
        lines.append(f"| {p.page} | `{name}` | {pacing.format_time(p.seconds)} | "
                     f"{pacing.format_time(cursor)} | {p.chars} | {p.pauses} | {state} |")
    lines.append(f"| **合计** | | **{pacing.format_time(report.total_seconds)}** | | "
                 f"**{sum(p.chars for p in report.pages)}** | "
                 f"**{sum(p.pauses for p in report.pages)}** | |")

    if report.failed_pages:
        pages = "、".join(str(p) for p in report.failed_pages)
        lines += ["", f"⚠️ 以下页面合成失败：第 {pages} 页。"
                      f"重跑同一条命令即可重试（成功的页会复用）。"]

    re_run_tip = (
        "3. 想换音色：改 `--voice` 重跑，内容指纹变了会自动重合成。"
        if not _voice_supports_rate(report.voice)
        else "3. 想换音色/语速：改 `--voice` / `--tts-rate` 重跑，内容指纹变了会自动重合成。"
    )
    lines += [
        "",
        "## 下一步怎么用",
        "",
        "1. 每页音频的时长**天然就是**该页幻灯片该显示的时长，不用估算：",
        "   `manifest.json` 的 `timeline` 字段已经给好每页的起止秒数。",
        "2. 拼视频时逐页「图片 + 音频 → 片段」，最后把片段首尾相连，音画不会漂。",
        re_run_tip,
        "",
    ]
    return "\n".join(lines)
