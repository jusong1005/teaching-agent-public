"""DeepSeek 官方语音合成（2026-11-13 开放，`POST /v1/tools/tts`）。

整页/大块合并合成、PCM 静音谷底字幕对齐、记账、编 96 kbps MP3 的做法和千问共用，见 `tts_sentence.py`。这里只有 DeepSeek 自己的部分：
- **不能调语速**：`rate` 参数收下但不用；实测语速照样写进音频清单，时长表靠它校准。
- **计费**：按字符，汉字算 2 个、其他字符算 1 个；每万字符原价 ¥3，限时五折 ¥1.5（2026-11-17 查官方中文文档）。
- **输出**：要 `pcm`（16 位单声道 24 kHz），直接拼。

音色只有两个：`stella`（女声）、`tide`（男声）。音色名本身决定走哪家（`tts.engine_of`）。
"""

from __future__ import annotations

import json
import time  # noqa: F401  测试里换掉 sleep 用（重试的等待在 tts_sentence 里）
import urllib.error
import urllib.request
from typing import Any, Callable

from .tts import SynthFn
from . import net
from .tts_sentence import (  # noqa: F401  老测试和调用方从这里取
    KEEP_MARGIN,
    LEAD_IN,
    PARAGRAPH_GAP,
    SAMPLE_RATE,
    SENTENCE_GAP,
    TAIL,
    TtsHttpError,
    billed_chars,
    build_synth,
    call_record,
    encode_mp3,
    find_encoder,
    make_request,
    trim_silence,
)
from .tts_sentence import split_sentences as _split

DEEPSEEK_TTS_URL = "https://api.deepseek.com/v1/tools/tts"

#: 音色 → 界面上的名字
VOICES = {"stella": "DeepSeek 女声", "tide": "DeepSeek 男声"}
DEFAULT_VOICE = "stella"

#: 每万计费字符的价格（元）。限时五折价；原价 `LIST_CNY_PER_10K`。
CNY_PER_10K = 1.5
LIST_CNY_PER_10K = 3.0
MODEL_NAME = "deepseek-tts"

#: 单句切分上限（字幕断句用）与整页合并请求上限（常规整页一次合成）
MAX_SENTENCE_CHARS = 300
MAX_CHUNK_CHARS = 2000

REQUEST_TIMEOUT = 90
RETRIES = 2
#: 一页里同时发几句。账户上限是 50 个进行中的请求；页级还有 4 路并发，合起来最多 16 个。
SENTENCE_CONCURRENCY = 4


def cost_cny(text: str) -> float:
    return billed_chars(text) / 10000.0 * CNY_PER_10K


def split_sentences(text: str) -> list[tuple[str, bool]]:
    """切成要逐句合成的句子：[(句子, 前面是不是换段)]。"""
    return _split(text, MAX_SENTENCE_CHARS)


def _post(api_key: str, url: str, text: str, voice: str, timeout: float) -> bytes:
    body = json.dumps({"text": text, "voice_id": voice, "format": "pcm",
                       "filter_markdown": False}, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=body, method="POST", headers={
        "Authorization": f"Bearer {api_key}", "Content-Type": "application/json"})
    try:
        with net.safe_urlopen(req, timeout=timeout) as resp:
            return net.read_limited(resp, net.DEFAULT_MAX_AUDIO_BYTES, "DeepSeek 语音合成响应")
    except urllib.error.HTTPError as e:
        detail = net.redact_secrets(net.read_error_body(e)[:300].decode("utf-8", "ignore"))
        raise TtsHttpError(e.code, f"DeepSeek 语音合成 HTTP {e.code}：{detail}".strip()) from None


def make_synth(
    api_key: str,
    url: str = DEEPSEEK_TTS_URL,
    before: Callable[[], None] | None = None,
    after: Callable[[dict[str, Any]], None] | None = None,
    ffmpeg: str | None = None,
    concurrency: int = SENTENCE_CONCURRENCY,
    post: Callable[[str, str, str, str, float], bytes] | None = None,
) -> SynthFn:
    """造一个和 `tts.edge_synth` 同签名的合成函数：(文本, 音色, 语速) → (MP3, 时长, 逐句时间)。

    `post` 只给测试换掉网络请求用。
    """
    if not api_key:
        raise ValueError("DeepSeek 语音合成要用 DeepSeek 的 Key")
    sender = post or _post
    encoder = find_encoder(ffmpeg, "DeepSeek 语音合成")

    def send(sentence: str, voice: str) -> tuple[bytes, int]:
        return sender(api_key, url, sentence, voice, REQUEST_TIMEOUT), 0

    request = make_request(send, _record, label="DeepSeek 语音合成", before=before, after=after,
                           retries=RETRIES, backoff=2.0)
    return build_synth(request, encoder, concurrency, MAX_SENTENCE_CHARS, max_chunk_chars=MAX_CHUNK_CHARS)


def _record(sentence: str, ok: bool, seconds: float, error: str = "", billed: int = 0) -> dict[str, Any]:
    return call_record(MODEL_NAME, CNY_PER_10K, sentence, ok, seconds, error, billed or billed_chars(sentence))
