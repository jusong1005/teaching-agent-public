"""TTS 块级合成、静音谷底字幕对齐与 96 kbps MP3 编码（千问 / DeepSeek / OpenAI 兼容共用）。

这几家都只回音频、不给时间戳（edge-tts 边合成边发 `SentenceBoundary`，字幕直接用）：
- 当 `max_chunk_chars` 未启用时，保留**逐句一请求**兼容既有调用方；
- 当启用 `max_chunk_chars` 时，在单次长度上限内把整页多句合并成 **1 块（或均衡切块）** 一次合成，
  保留语调连贯性，再用 `align_cues_to_pcm()` 结合字数权重与 PCM 静音谷底吸附生成逐句时间轴。

音频统一成 16 位单声道 24 kHz PCM，经 ffmpeg 编码为 24 kHz / 96 kbps 单声道 MP3。
"""

from __future__ import annotations

import asyncio
import math
import re
import subprocess
import sys
import threading
import time
from array import array
from collections import OrderedDict
from typing import Any, Callable, Sequence

from . import pacing
from .tts import SynthFn, _cut_long_sentence, _iter_sentences, mp3_seconds

SAMPLE_RATE = 24000
MP3_BITRATE = "96k"

#: 逐句模式静音（秒）。保留供老调用方与兼容测试使用。
SENTENCE_GAP = 0.35
PARAGRAPH_GAP = 0.6
LEAD_IN = 0.15
TAIL = 0.3

#: 整页/大块模式静音（秒）。超长页拆块时块间仅补轻量换气停顿。
CHUNK_LEAD_IN = 0.08
CHUNK_TAIL = 0.15
CHUNK_SENT_GAP = 0.25
CHUNK_PARA_GAP = 0.45

#: 切首尾静音：16 位样本绝对值低于这个算静音；切完两头各留一点，免得吃掉字头字尾。
SILENCE_LEVEL = 400
KEEP_MARGIN = 0.04

#: 方案二字幕对齐与自动二分防截断参数
MIN_VALLEY_SECONDS = 0.18
MIN_CUE_SPAN = 0.12
TRUNCATION_MIN_CHARS = 60
TRUNCATION_MAX_CPS = 8.0
MAX_BISECT_DEPTH = 3
MAX_DP_SENTENCES = 400

REQUEST_TIMEOUT = 45
#: 这些 HTTP 状态重试（限流、服务端出错）；400（内容审核、没字）、401、402、403 重试也没用
RETRY_STATUSES = (429, 500, 502, 503, 504)
#: 遇到 429 限流时的平滑退避秒数
RATE_LIMIT_BACKOFF: tuple[float, ...] = (1.5, 3.0, 5.0)
#: 块级/单句级 PCM 内存缓存上限（条数上限 + 字节上限双限 LRU，防大块缓存常驻爆内存）
SENTENCE_CACHE_SIZE = 1024
CACHE_MAX_BYTES = 64 * 1024 * 1024

_HAN_RE = re.compile(r"[㐀-鿿豈-﫿]")
_SPEAKABLE_RE = re.compile(r"\w")
_RATE_PCT_RE = re.compile(r"^([+-]?\d+(?:\.\d+)?)%$")
_RATE_NUM_RE = re.compile(r"^(\d+(?:\.\d+)?)$")

#: 一次请求：(句子, 音色) → (16 位 24 kHz 单声道 PCM, 服务端报的计费字符数；没报给 0)
SendFn = Callable[[str, str], "tuple[bytes, int]"]
#: 记一笔账：(句子, 成功没有, 秒数, 出错说明, 计费字符数) → 账本里的一行
RecordFn = Callable[[str, bool, float, str, int], "dict[str, Any]"]


class TtsHttpError(RuntimeError):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


def billed_chars(text: str) -> int:
    """计费字符数：汉字 2 个，其他（字母、数字、标点、空格）1 个。"""
    han = len(_HAN_RE.findall(text or ""))
    return han * 2 + (len(text or "") - han)


def _samples(pcm: bytes) -> array:
    data = array("h")
    data.frombytes(pcm[: len(pcm) // 2 * 2])
    if sys.byteorder != "little":
        data.byteswap()
    return data


def trim_silence(pcm: bytes) -> bytes:
    """切掉一句音频首尾的静音（每块 10 毫秒地找第一处、最后一处有声的地方）。"""
    data = _samples(pcm)
    n, block = len(data), SAMPLE_RATE // 100
    if not n:
        return b""

    def loud(i: int) -> bool:
        chunk = data[i:i + block]
        return bool(chunk) and max(max(chunk), -min(chunk)) > SILENCE_LEVEL

    first = next((i for i in range(0, n, block) if loud(i)), None)
    if first is None:
        return b""
    last = next(i for i in range(n - n % block if n % block else n - block, -1, -block) if loud(i))
    margin = int(KEEP_MARGIN * SAMPLE_RATE)
    start, end = max(0, first - margin), min(n, last + block + margin)
    return pcm[start * 2:end * 2]


def silence(seconds: float) -> bytes:
    return b"\x00\x00" * int(round(seconds * SAMPLE_RATE))


def encode_mp3(pcm: bytes, ffmpeg: str, bitrate: str = MP3_BITRATE) -> bytes:
    """16 位单声道 24 kHz PCM → 24 kHz 单声道 MP3（默认 96 kbps）。"""
    proc = subprocess.run(
        [ffmpeg, "-nostdin", "-v", "error", "-f", "s16le", "-ar", str(SAMPLE_RATE), "-ac", "1",
         "-i", "pipe:0", "-c:a", "libmp3lame", "-b:a", bitrate, "-ar", str(SAMPLE_RATE), "-f", "mp3", "pipe:1"],
        input=pcm, capture_output=True, check=False, timeout=60,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if proc.returncode != 0 or not proc.stdout:
        raise RuntimeError("ffmpeg 编 MP3 失败：" + proc.stderr.decode("utf-8", "ignore")[-200:])
    return proc.stdout


def to_pcm(audio: bytes, ffmpeg: str) -> bytes:
    """任意格式的音频（wav、mp3……）→ 16 位单声道 24 kHz PCM。"""
    proc = subprocess.run(
        [ffmpeg, "-nostdin", "-v", "error", "-i", "pipe:0",
         "-f", "s16le", "-ar", str(SAMPLE_RATE), "-ac", "1", "pipe:1"],
        input=audio, capture_output=True, check=False, timeout=60,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if proc.returncode != 0:
        raise RuntimeError("ffmpeg 解码音频失败：" + proc.stderr.decode("utf-8", "ignore")[-200:])
    return proc.stdout


def find_encoder(ffmpeg: str | None, label: str) -> str:
    encoder = ffmpeg
    if encoder is None:
        from .video import find_ffmpeg
        encoder = find_ffmpeg()
    if not encoder:
        raise RuntimeError(f"{label}要用 ffmpeg 把音频编成 MP3，没找到 ffmpeg")
    return encoder


def split_sentences(text: str, max_chars: int) -> list[tuple[str, bool]]:
    """切成要逐句合成的句子：[(句子, 前面是不是换段)]。没有字的碎片（只有标点）丢掉。

    一句超过 `max_chars` 字就在逗号处再切（为了字幕好读，也为了不超单次请求的上限）。
    """
    out: list[tuple[str, bool]] = []
    for raw in _iter_sentences(text or ""):
        lead = raw[: len(raw) - len(raw.lstrip())]
        paragraph = "\n" in lead
        sentence = raw.strip()
        if not _SPEAKABLE_RE.search(sentence):
            continue
        pieces = _cut_long_sentence(sentence, max_chars)
        for i, piece in enumerate(pieces):
            piece = piece.strip()
            if piece:
                out.append((piece, paragraph and i == 0))
    return out


def _join_chunk(parts: Sequence[tuple[str, bool]]) -> str:
    """把块内句子拼成一次请求文本，保留换段换行并在 ASCII 词间补空格。"""
    out: list[str] = []
    prev_end = ""
    for i, (sentence, is_para) in enumerate(parts):
        s = (sentence or "").strip()
        if not s:
            continue
        if out:
            if is_para:
                out.append("\n")
            elif prev_end.isascii() and not prev_end.isspace() and s[0].isascii() and s[0].isalnum():
                out.append(" ")
        out.append(s)
        prev_end = s[-1]
    return "".join(out)


def _greedy_chunks(
    parts: Sequence[tuple[str, bool]],
    max_chunk_chars: int,
) -> list[tuple[str, list[tuple[str, bool]], bool]]:
    out: list[tuple[str, list[tuple[str, bool]], bool]] = []
    cur: list[tuple[str, bool]] = []
    cur_len = 0
    prev_end = ""
    for s, para in parts:
        s_clean = (s or "").strip()
        sep = 0
        if cur and s_clean:
            if para:
                sep = 1
            elif prev_end.isascii() and not prev_end.isspace() and s_clean[0].isascii() and s_clean[0].isalnum():
                sep = 1
        next_len = cur_len + sep + len(s_clean)
        if cur and next_len > max_chunk_chars:
            out.append((_join_chunk(cur), cur, bool(cur[0][1])))
            cur = [(s, para)]
            cur_len = len(s_clean)
        else:
            cur.append((s, para))
            cur_len = next_len
        if s_clean:
            prev_end = s_clean[-1]
    if cur:
        out.append((_join_chunk(cur), cur, bool(cur[0][1])))
    return out


def group_chunks(
    parts: Sequence[tuple[str, bool]],
    max_chunk_chars: int,
) -> list[tuple[str, list[tuple[str, bool]], bool]]:
    """按段落/句末均衡合并成大块：[(块文本, 块内原始句清单, 块首是否换段)]。

    每块内严格保留 `split_sentences()` 产出的原始单句顺序，确保下游 `written_cues()` 100% 对齐。
    """
    if not parts:
        return []
    if max_chunk_chars <= 0:
        return [(s, [(s, para)], para) for s, para in parts]

    full_text = _join_chunk(parts)
    if len(full_text) <= max_chunk_chars or len(parts) == 1:
        return [(full_text, list(parts), bool(parts[0][1]))]

    n = len(parts)
    if n > MAX_DP_SENTENCES:
        return _greedy_chunks(parts, max_chunk_chars)

    span_len: list[list[int]] = [[0] * (n + 1) for _ in range(n)]
    for i in range(n):
        cur_len = 0
        prev_end = ""
        for j in range(i + 1, n + 1):
            s, para = parts[j - 1]
            s_clean = (s or "").strip()
            if s_clean:
                if cur_len > 0:
                    if para:
                        cur_len += 1
                    elif prev_end.isascii() and not prev_end.isspace() and s_clean[0].isascii() and s_clean[0].isalnum():
                        cur_len += 1
                cur_len += len(s_clean)
                prev_end = s_clean[-1]
            span_len[i][j] = cur_len

    # 先求满足长度约束（单句自身超长除外）的最小块数
    k_min = 0
    idx = 0
    while idx < n:
        k_min += 1
        end = idx + 1
        while end < n and span_len[idx][end + 1] <= max_chunk_chars:
            end += 1
        idx = end

    if k_min <= 1:
        return [(full_text, list(parts), bool(parts[0][1]))]

    target = len(full_text) / k_min
    non_para_penalty = (0.25 * target) ** 2
    inf = float("inf")
    dp: list[list[float]] = [[inf] * (n + 1) for _ in range(k_min + 1)]
    parent: list[list[int]] = [[-1] * (n + 1) for _ in range(k_min + 1)]
    dp[0][0] = 0.0

    for c in range(1, k_min + 1):
        max_j = n if c == k_min else n - (k_min - c)
        for j in range(c, max_j + 1):
            best = inf
            best_i = -1
            for i in range(c - 1, j):
                if dp[c - 1][i] == inf:
                    continue
                if j - i > 1 and span_len[i][j] > max_chunk_chars:
                    continue
                cut_penalty = non_para_penalty if (j < n and not parts[j][1]) else 0.0
                cost = dp[c - 1][i] + (span_len[i][j] - target) ** 2 + cut_penalty
                if cost < best:
                    best = cost
                    best_i = i
            dp[c][j] = best
            parent[c][j] = best_i

    if dp[k_min][n] == inf:
        return _greedy_chunks(parts, max_chunk_chars)

    ranges: list[tuple[int, int]] = []
    cur = n
    for c in range(k_min, 0, -1):
        prev = parent[c][cur]
        ranges.append((prev, cur))
        cur = prev
    ranges.reverse()
    return [(_join_chunk(parts[a:b]), list(parts[a:b]), bool(parts[a][1])) for a, b in ranges]


def _sentence_weight(sentence: str, next_is_para: bool) -> float:
    spoken_w = max(1, pacing.count_spoken_chars(sentence))
    tail_ch = sentence[-1] if sentence else ""
    if tail_ch in "。！？!?…":
        end_pw = 1.5
    elif tail_ch in "；;":
        end_pw = 1.0
    else:
        end_pw = 0.5
    body = sentence[:-1] if sentence else ""
    internal_pauses = sum(body.count(ch) for ch in "，、；：,;:")
    return max(1.0, float(spoken_w) + end_pw + 0.5 * internal_pauses + (2.5 if next_is_para else 0.0))


def align_cues_to_pcm(
    sentences: Sequence[tuple[str, bool]],
    pcm: bytes,
    base_offset: float = 0.0,
) -> list[dict]:
    """方案二字幕对齐：字数/标点权重估算保底时间轴，再在安全走廊内吸附到 PCM 静音谷底。

    若音频无明显静音停顿，平滑退化为纯权重比例时间轴，数学上保证严格递增、零重叠。
    """
    if not sentences:
        return []
    n = len(sentences)
    data = _samples(pcm)
    n_samples = len(data)
    total_s = n_samples / SAMPLE_RATE
    if total_s <= 0.0:
        cues: list[dict] = []
        cursor = round(max(0.0, base_offset), 3)
        for sent, _ in sentences:
            end_t = round(cursor + 0.001, 3)
            cues.append({"start": cursor, "end": end_t, "text": sent})
            cursor = end_t
        return cues

    frame = max(1, SAMPLE_RATE // 100)
    peaks: list[int] = []
    for start_idx in range(0, n_samples, frame):
        seg = data[start_idx:start_idx + frame]
        if seg:
            peaks.append(max(max(seg), -min(seg)))

    n_frames = len(peaks)
    sorted_peaks = sorted(peaks)
    noise_floor = sorted_peaks[min(n_frames - 1, max(0, int((n_frames - 1) * 0.10)))]
    loud_ref = sorted_peaks[min(n_frames - 1, max(0, int((n_frames - 1) * 0.90)))]

    speech_start = 0.0
    speech_end = total_s
    f0, f1 = 0, -1
    thresh = SILENCE_LEVEL
    if loud_ref > 0:
        base_thresh = min(SILENCE_LEVEL, max(1, int(loud_ref * 0.25)))
        thresh = max(base_thresh, min(int(noise_floor * 2.5), int(loud_ref * 0.18)))
        first_loud = next((idx for idx, p in enumerate(peaks) if p > thresh), None)
        if first_loud is not None:
            last_loud = next(idx for idx in range(n_frames - 1, -1, -1) if peaks[idx] > thresh)
            s0 = max(0.0, first_loud * frame / SAMPLE_RATE)
            s1 = min(total_s, (last_loud + 1) * frame / SAMPLE_RATE)
            if s1 - s0 > 0.01:
                speech_start, speech_end = s0, s1
                f0, f1 = first_loud, last_loud

    if n == 1:
        s_t = round(max(0.0, base_offset + speech_start), 3)
        e_t = round(base_offset + min(total_s, max(speech_start + 0.001, speech_end)), 3)
        if e_t <= s_t:
            e_t = round(s_t + 0.001, 3)
        return [{"start": s_t, "end": e_t, "text": sentences[0][0]}]

    span = max(0.001 * n, speech_end - speech_start)
    next_is_para = [(i + 1 < n) and bool(sentences[i + 1][1]) for i in range(n)]
    weights = [_sentence_weight(sentences[i][0], next_is_para[i]) for i in range(n)]
    total_w = sum(weights)

    est_cuts: list[float] = []
    acc = 0.0
    for w in weights[:-1]:
        acc += w
        est_cuts.append(speech_start + span * acc / total_w)

    valleys: list[tuple[float, float]] = []
    if f1 > f0:
        run_start: int | None = None
        for idx in range(f0, f1 + 1):
            if peaks[idx] <= thresh:
                if run_start is None:
                    run_start = idx
            else:
                if run_start is not None:
                    dur = (idx - run_start) * frame / SAMPLE_RATE
                    if dur >= MIN_VALLEY_SECONDS:
                        mid = ((run_start + idx) / 2.0) * frame / SAMPLE_RATE
                        valleys.append((mid, dur))
                    run_start = None
        if run_start is not None:
            dur = (f1 + 1 - run_start) * frame / SAMPLE_RATE
            if dur >= MIN_VALLEY_SECONDS:
                mid = ((run_start + f1 + 1) / 2.0) * frame / SAMPLE_RATE
                valleys.append((mid, dur))

    min_span = min(MIN_CUE_SPAN, span / (n * 2.0))
    cuts: list[float] = []
    used_valleys: set[int] = set()
    prev_cut = speech_start
    for i, e in enumerate(est_cuts):
        left_est_dur = e - (speech_start if i == 0 else est_cuts[i - 1])
        next_bound = est_cuts[i + 1] if i + 1 < len(est_cuts) else speech_end
        right_est_dur = next_bound - e
        window = min(1.5, 0.45 * min(left_est_dur, right_est_dur))
        lo = max(prev_cut + min_span, e - window)
        hi = min(next_bound - min_span, e + window, speech_end - (n - 1 - i) * min_span)
        chosen = min(max(e, prev_cut + min_span), speech_end - (n - 1 - i) * min_span)
        if lo <= hi and valleys:
            para_bonus = 0.45 if next_is_para[i] else 0.25
            best_idx: int | None = None
            best_score = float("inf")
            for v_idx, (mid, dur) in enumerate(valleys):
                if v_idx in used_valleys or not (lo <= mid <= hi):
                    continue
                score = abs(mid - e) / max(window, 1e-6) - min(dur, 1.0) * para_bonus
                if score < best_score:
                    best_score = score
                    best_idx = v_idx
            if best_idx is not None:
                used_valleys.add(best_idx)
                chosen = valleys[best_idx][0]
        cuts.append(chosen)
        prev_cut = chosen

    points = [speech_start, *cuts, speech_end]
    cues = []
    cursor = round(max(0.0, base_offset + points[0]), 3)
    for i, (sent, _) in enumerate(sentences):
        raw_end = round(base_offset + points[i + 1], 3)
        end_t = raw_end if raw_end > cursor else round(cursor + 0.001, 3)
        cues.append({"start": cursor, "end": end_t, "text": sent})
        cursor = end_t
    return cues


def _rate_multiplier(rate: str) -> float:
    raw = (rate or "").strip()
    if not raw:
        return 1.0
    m = _RATE_PCT_RE.match(raw)
    if m:
        val = 1.0 + float(m.group(1)) / 100.0
    else:
        m2 = _RATE_NUM_RE.match(raw)
        if not m2:
            return 1.0
        val = float(m2.group(1))
    return max(0.5, min(2.0, val))


_NON_LENGTH_400_RE = re.compile(
    r"content exists risk|datainspection|sensitive|moderation|"
    r"invalidapikey|unauthorized|forbidden|max_tokens|"
    r"非法字符|不支持的字符|invalid\s+char|illegal\s+char|"
    r"\b(?:rate|speed|pitch|volume|sample_rate|response_format|voice)\b",
    re.IGNORECASE,
)
_LENGTH_400_RE = re.compile(
    r"too[\s_-]*long|string_too_long|payload too large|"
    r"(?:input|text|content|string|request|prompt)\s*(?:is\s*)?(?:too\s*long|length)|"
    r"(?:max(?:imum)?|exceed(?:s|ed)?|at\s+most|over|limit)[^.\n]{0,30}(?:length|char(?:acter)?s?)|"
    r"(?:length|char(?:acter)?s?)[^.\n]{0,30}(?:limit|exceed(?:s|ed)?|max(?:imum)?|range|too\s*long)|"
    r"超长|过长|长度超|超出.*(?:长度|字符)|超过.*(?:长度|字符)|字符数.*(?:超|上限|限制)",
    re.IGNORECASE,
)


def is_likely_truncated(chunk_text: str, pcm: bytes, rate: str = "") -> bool:
    """检查大块合成结果是否被服务端静默截断（有效发声时长显著低于口播字数合理下限）。"""
    spoken = pacing.count_spoken_chars(chunk_text)
    if spoken < TRUNCATION_MIN_CHARS:
        return False
    active = trim_silence(pcm) or pcm
    active_s = len(active) / 2 / SAMPLE_RATE
    max_cps = TRUNCATION_MAX_CPS * _rate_multiplier(rate)
    return active_s < spoken / max_cps


def _is_length_http_400(err: TtsHttpError) -> bool:
    if err.status == 413:
        return True
    if err.status != 400:
        return False
    msg = str(err)
    if _NON_LENGTH_400_RE.search(msg):
        return False
    return bool(_LENGTH_400_RE.search(msg))


def _split_chunk_bisect(
    chunk_parts: Sequence[tuple[str, bool]],
) -> tuple[list[tuple[str, bool]], list[tuple[str, bool]]]:
    mid = len(chunk_parts) // 2
    lo = max(1, mid - 2)
    hi = min(len(chunk_parts) - 1, mid + 2)
    split_at = next((k for k in range(lo, hi + 1) if chunk_parts[k][1]), mid)
    return list(chunk_parts[:split_at]), list(chunk_parts[split_at:])


class Pacer:
    """限每分钟请求数：各线程的请求起点之间至少隔 60/每分钟次数 秒；空闲超过 `idle_reset` 秒允许 `burst` 个小突发。"""

    def __init__(self, per_minute: float, burst: int = 1, idle_reset: float = 1.5) -> None:
        self.gap = 60.0 / per_minute
        self.burst = max(1, int(burst))
        self.idle_reset = idle_reset
        self._lock = threading.Lock()
        self._next = 0.0
        self._last_fire: float | None = None
        self._extra = self.burst - 1

    def __call__(self) -> None:
        with self._lock:
            now = time.monotonic()
            if self._last_fire is None or (now >= self._next and now - self._last_fire >= self.idle_reset):
                self._extra = self.burst - 1
            fire = max(now, self._next)
            wait = fire - now
            if self._extra > 0:
                self._extra -= 1
                self._next = fire
            else:
                self._next = fire + self.gap
            self._last_fire = fire
        if wait > 0:
            time.sleep(wait)


def _retry_delay(
    attempt: int,
    err: Exception | None,
    backoff: float | Sequence[float],
    rate_limit_backoff: Sequence[float],
) -> float:
    if isinstance(err, TtsHttpError) and err.status == 429 and rate_limit_backoff:
        return float(rate_limit_backoff[min(attempt, len(rate_limit_backoff) - 1)])
    if isinstance(backoff, (int, float)):
        return float(backoff) * (attempt + 1)
    return float(backoff[min(attempt, len(backoff) - 1)])


def make_request(
    send: SendFn,
    record: RecordFn,
    *,
    label: str,
    before: Callable[[], None] | None = None,
    after: Callable[[dict[str, Any]], None] | None = None,
    retries: int = 2,
    backoff: float | Sequence[float] = 2.0,
    rate_limit_backoff: Sequence[float] = RATE_LIMIT_BACKOFF,
    pace: Callable[[], None] | None = None,
) -> Callable[[str, str], bytes]:
    """一句话的请求：失败按 `RETRY_STATUSES` 重试（429 走平滑退避，其余按 backoff），每次都记账。"""

    def request(sentence: str, voice: str) -> bytes:
        last: Exception | None = None
        for attempt in range(retries + 1):
            if before is not None:
                before()                          # 到费用上限就在这里抛 BudgetExceeded
            if pace is not None:
                pace()
            t0 = time.time()
            try:
                pcm, billed = send(sentence, voice)
                if len(pcm) < SAMPLE_RATE // 10:  # 不到 0.05 秒：当作中途断了
                    raise RuntimeError(f"{label}返回的音频太短，多半是中途断了")
            except TtsHttpError as e:
                last = e
                if after is not None:
                    after(record(sentence, False, time.time() - t0, str(e), 0))
                if e.status not in RETRY_STATUSES:
                    raise
            except ValueError as e:
                if after is not None:
                    after(record(sentence, False, time.time() - t0, str(e), 0))
                raise
            except Exception as e:                # 超时、断网、半截音频
                last = e
                if after is not None:
                    after(record(sentence, False, time.time() - t0, str(e), 0))
            else:
                if after is not None:
                    after(record(sentence, True, time.time() - t0, "", billed or billed_chars(sentence)))
                return pcm
            if attempt < retries:
                time.sleep(_retry_delay(attempt, last, backoff, rate_limit_backoff))
        if isinstance(last, TtsHttpError):
            raise TtsHttpError(last.status, f"这一句合成失败（{sentence[:20]}…）：{last}")
        raise RuntimeError(f"这一句合成失败（{sentence[:20]}…）：{last}")

    return request


async def _gather_chunks(
    coros: Sequence[Any],
) -> list[list[tuple[list[tuple[str, bool]], bytes]]]:
    outcomes = await asyncio.gather(*coros, return_exceptions=True)
    first_err: BaseException | None = None
    groups: list[list[tuple[list[tuple[str, bool]], bytes]]] = []
    for outcome in outcomes:
        if isinstance(outcome, BaseException):
            if first_err is None or type(outcome).__name__ == "BudgetExceeded":
                first_err = outcome
        else:
            groups.append(outcome)
    if first_err is not None:
        raise first_err
    return groups


def build_synth(
    request: Callable[..., bytes],
    encoder: str,
    concurrency: int,
    max_chars: int,
    *,
    max_chunk_chars: int | None = None,
    cache_sentences: bool = True,
    max_cache_entries: int = SENTENCE_CACHE_SIZE,
    max_cache_bytes: int = CACHE_MAX_BYTES,
    pass_rate: bool = False,
) -> SynthFn:
    """拼成和 `tts.edge_synth` 同签名的合成函数：(文本, 音色, 语速) → (MP3, 时长, 逐句时间)。

    - `max_chunk_chars` 未指定或 `<= 0` 时保留逐句请求模式，兼容老调用方；
    - `max_chunk_chars > 0` 时按段落/句末合并大块合成，配合方案二静音谷底对齐与截断二分降级；
    - `pass_rate=True` 时把 `rate` 透传给 `request(text, voice, rate)` 并计入缓存键。
    """
    cache: OrderedDict[tuple[str, str, str], bytes] = OrderedDict()
    cache_lock = threading.Lock()
    limit = max(0, int(max_cache_entries))
    byte_limit = max(0, int(max_cache_bytes))
    cached_bytes = 0

    def get_cached(key: tuple[str, str, str]) -> bytes | None:
        if not cache_sentences or limit <= 0 or byte_limit <= 0:
            return None
        with cache_lock:
            val = cache.get(key)
            if val is not None:
                cache.move_to_end(key)
            return val

    def put_cached(key: tuple[str, str, str], pcm: bytes) -> None:
        nonlocal cached_bytes
        if not cache_sentences or limit <= 0 or byte_limit <= 0 or not pcm or len(pcm) > byte_limit:
            return
        with cache_lock:
            old = cache.pop(key, None)
            if old is not None:
                cached_bytes -= len(old)
            cache[key] = pcm
            cached_bytes += len(pcm)
            while len(cache) > limit or cached_bytes > byte_limit:
                _, evicted = cache.popitem(last=False)
                cached_bytes -= len(evicted)

    async def synth(text: str, voice: str, rate: str) -> tuple[bytes, float, list[dict]]:
        rate_key = (rate or "").strip() if pass_rate else ""
        parts = split_sentences(text, max_chars)
        if not parts:
            raise RuntimeError("没有可合成的文本")
        sem = asyncio.Semaphore(max(1, concurrency))

        def call_request(chunk_text: str) -> bytes:
            return request(chunk_text, voice, rate_key) if pass_rate else request(chunk_text, voice)

        if max_chunk_chars is None or max_chunk_chars <= 0:
            def request_with_cache(sentence: str) -> bytes:
                key = (voice, rate_key, sentence)
                hit = get_cached(key)
                if hit is not None:
                    return hit
                pcm = call_request(sentence)
                put_cached(key, pcm)
                return pcm

            async def one(sentence: str) -> bytes:
                hit = get_cached((voice, rate_key, sentence))
                if hit is not None:
                    return hit
                async with sem:
                    hit = get_cached((voice, rate_key, sentence))
                    if hit is not None:
                        return hit
                    return await asyncio.to_thread(request_with_cache, sentence)

            pcms = await asyncio.gather(*(one(s) for s, _ in parts))
            audio = bytearray(silence(LEAD_IN))
            cues: list[dict] = []
            for i, ((sentence, paragraph), pcm) in enumerate(zip(parts, pcms)):
                if i:
                    audio.extend(silence(PARAGRAPH_GAP if paragraph else SENTENCE_GAP))
                speech = trim_silence(pcm)
                start = len(audio) / 2 / SAMPLE_RATE
                audio.extend(speech)
                cues.append({"start": round(start, 3), "end": round(len(audio) / 2 / SAMPLE_RATE, 3),
                             "text": sentence})
            audio.extend(silence(TAIL))
            mp3 = await asyncio.to_thread(encode_mp3, bytes(audio), encoder)
            return mp3, mp3_seconds(mp3), cues

        chunks = group_chunks(parts, max_chunk_chars)

        async def resolve_chunk(
            chunk_parts: Sequence[tuple[str, bool]],
            depth: int = 0,
        ) -> list[tuple[list[tuple[str, bool]], bytes]]:
            chunk_text = _join_chunk(chunk_parts)
            key = (voice, rate_key, chunk_text)
            hit = get_cached(key)
            if hit is not None:
                return [(list(chunk_parts), hit)]

            can_bisect = len(chunk_parts) >= 2 and depth < MAX_BISECT_DEPTH
            pcm: bytes | None = None
            http_err: TtsHttpError | None = None
            from_cache = False

            def fetch_in_thread() -> tuple[bytes, bool]:
                res = call_request(chunk_text)
                truncated = is_likely_truncated(chunk_text, res, rate_key)
                if not truncated or not can_bisect:
                    if truncated:
                        print(
                            f"⚠️ 语音合成结果疑似截断但已达最小拆分粒度，仍保留该片段（{len(chunk_text)} 字）",
                            file=sys.stderr,
                        )
                    put_cached(key, res)
                return res, truncated

            async with sem:
                hit = get_cached(key)
                if hit is not None:
                    pcm = hit
                    from_cache = True
                    truncated = False
                else:
                    try:
                        pcm, truncated = await asyncio.to_thread(fetch_in_thread)
                    except TtsHttpError as exc:
                        http_err = exc
                        truncated = False

            if http_err is not None:
                if _is_length_http_400(http_err) and can_bisect:
                    left, right = _split_chunk_bisect(chunk_parts)
                    sub_groups = await _gather_chunks((
                        resolve_chunk(left, depth + 1),
                        resolve_chunk(right, depth + 1),
                    ))
                    return [item for g in sub_groups for item in g]
                raise http_err

            assert pcm is not None
            if not from_cache and truncated and can_bisect:
                left, right = _split_chunk_bisect(chunk_parts)
                sub_groups = await _gather_chunks((
                    resolve_chunk(left, depth + 1),
                    resolve_chunk(right, depth + 1),
                ))
                return [item for g in sub_groups for item in g]

            return [(list(chunk_parts), pcm)]

        groups = await _gather_chunks([resolve_chunk(c_parts) for _, c_parts, _ in chunks])
        resolved = [item for group in groups for item in group]
        audio = bytearray(silence(CHUNK_LEAD_IN))
        cues = []
        for i, (c_parts, pcm) in enumerate(resolved):
            if i:
                starts_para = bool(c_parts[0][1])
                audio.extend(silence(CHUNK_PARA_GAP if starts_para else CHUNK_SENT_GAP))
            speech = trim_silence(pcm) or pcm
            base_offset = len(audio) / 2 / SAMPLE_RATE
            cues.extend(align_cues_to_pcm(c_parts, speech, base_offset=base_offset))
            audio.extend(speech)
        audio.extend(silence(CHUNK_TAIL))
        mp3 = await asyncio.to_thread(encode_mp3, bytes(audio), encoder)
        return mp3, mp3_seconds(mp3), cues

    return synth


def call_record(model: str, cny_per_10k: float, sentence: str, ok: bool, seconds: float,
                error: str = "", billed: int = 0) -> dict[str, Any]:
    """一次请求记一笔账（和模型调用记在同一张表里，任务的花费和费用上限都算它）。失败的不计费。"""
    chars = billed if ok else 0
    return {"stage": "tts", "model": model, "ok": ok, "seconds": round(seconds, 2),
            "prompt_tokens": 0, "completion_tokens": 0, "reasoning_tokens": 0, "cached_tokens": 0,
            "cost_cny": round(chars / 10000.0 * cny_per_10k, 6), "price_known": True,
            "error": error[:200], "billed_chars": chars}
