"""通用 OpenAI 兼容语音合成（`POST <baseUrl>/audio/speech`）。

支持所有提供标准 `/audio/speech` 接口的服务商与中转网关，例如：
- **OpenAI**：`gpt-4o-mini-tts` / `tts-1` / `tts-1-hd`（音色 `alloy` / `nova` / `shimmer` / `coral` 等）
- **智谱 GLM-TTS**：`glm-tts`（音色 `tongtong` / `chuichui` / `xiaochen` 等，支持 `response_format="wav"`）
- **硅基流动 SiliconFlow**：`FunAudioLLM/CosyVoice2-0.5B` / `fishaudio/fish-speech-1.5` 等
- **自建 / One-API / New-API 等中转网关**：任意兼容 `/audio/speech` 的模型与音色名

音色 ID 统一带 `openai:` 前缀（例如 `openai:tongtong`、`openai:alloy`、`openai:FunAudioLLM/CosyVoice2-0.5B:anna`），
发请求前去掉前缀。音频默认请求 `wav`（OpenAI / 智谱 / 硅基流动均支持），若个别网关只支持 `mp3` 则自动回退 `mp3`，
返回字节经 ffmpeg 统一解成 24 kHz 单声道 PCM，再走 `tts_sentence.py` 整页/大块合并、PCM 静音谷底字幕对齐与 96 kbps MP3 编码。
"""

from __future__ import annotations

import json
import re
import threading
import urllib.error
import urllib.request
from typing import Any, Callable
from urllib.parse import urlparse

from .tts import SynthFn
from . import net
from .tts_sentence import (
    TtsHttpError,
    billed_chars,
    build_synth,
    call_record,
    find_encoder,
    make_request,
    to_pcm,
)

PREFIX = "openai:"
DEFAULT_MODEL = "tts-1"
DEFAULT_VOICE = "openai:alloy"
ZHIPU_DEFAULT_VOICE = "openai:tongtong"
SILICONFLOW_DEFAULT_VOICE = "openai:FunAudioLLM/CosyVoice2-0.5B:anna"

#: 合法的通用语音音色格式：`openai:` 后接 1~120 个安全字符（允许硅基流动 `model:speaker` 写法）
_VOICE_RE = re.compile(r"^openai:[A-Za-z0-9_.:/@-]{1,120}$")
_RATE_PCT_RE = re.compile(r"^([+-]?\d+(?:\.\d+)?)%$")
_SILICONFLOW_SPEAKERS = frozenset({"alex", "anna", "bella", "benjamin", "charles", "claire", "david", "diana"})

#: 常见预设音色展示名（其他自定义音色同样放行，直接显示去掉前缀后的名字）
VOICES: dict[str, str] = {
    # OpenAI 标准音色
    "openai:alloy": "Alloy · 中性均衡",
    "openai:nova": "Nova · 清亮女声",
    "openai:shimmer": "Shimmer · 柔和女声",
    "openai:coral": "Coral · 自然女声",
    "openai:sage": "Sage · 沉稳女声",
    "openai:echo": "Echo · 浑厚男声",
    "openai:onyx": "Onyx · 深沉男声",
    "openai:fable": "Fable · 叙事音色",
    "openai:ash": "Ash · 清晰男声",
    # 智谱 GLM-TTS 官方音色
    "openai:tongtong": "彤彤 · 智谱默认女声",
    "openai:chuichui": "锤锤 · 智谱女声",
    "openai:xiaochen": "小陈 · 智谱男声",
    "openai:jam": "Jam · 智谱男声",
    "openai:kazi": "Kazi · 智谱男声",
    "openai:douji": "Douji · 智谱男声",
    "openai:luodo": "Luodo · 智谱男声",
    # 硅基流动常用预设音色
    "openai:FunAudioLLM/CosyVoice2-0.5B:anna": "Anna · CosyVoice2 女声",
    "openai:FunAudioLLM/CosyVoice2-0.5B:alex": "Alex · CosyVoice2 男声",
    "openai:FunAudioLLM/CosyVoice2-0.5B:claire": "Claire · CosyVoice2 温柔女声",
    "openai:FunAudioLLM/CosyVoice2-0.5B:charles": "Charles · CosyVoice2 磁性男声",
}

MAX_SENTENCE_CHARS = 300
MAX_CHUNK_CHARS = 1500
REQUEST_TIMEOUT = 90
RETRIES = 2
SENTENCE_CONCURRENCY = 4


def is_openai_voice(voice: str) -> bool:
    return bool(_VOICE_RE.match((voice or "").strip()))


def strip_prefix(voice: str) -> str:
    v = (voice or "").strip()
    return v[len(PREFIX):] if v.startswith(PREFIX) else v


def voice_label(voice: str) -> str:
    v = (voice or "").strip()
    return VOICES.get(v) or strip_prefix(v)


def speech_url(base_url: str) -> str:
    """将服务商 Base URL 规范化为 `/audio/speech` 端点地址。"""
    base = str(base_url or "").strip().rstrip("/")
    if not base:
        return ""
    if base.lower().endswith("/audio/speech"):
        return base
    return f"{base}/audio/speech"


def default_voice_for(base_url: str = "", model: str = "") -> str:
    """按服务商地址/模型推荐一个开箱可用的默认音色。"""
    host = (urlparse(str(base_url or "").strip()).hostname or "").lower()
    m = (model or "").strip().lower()
    if "bigmodel.cn" in host or m.startswith("glm-tts"):
        return ZHIPU_DEFAULT_VOICE
    if "siliconflow" in host:
        if m:
            return f"{PREFIX}{model.strip()}:anna"
        return SILICONFLOW_DEFAULT_VOICE
    return DEFAULT_VOICE


def parse_rate(rate: str) -> float | None:
    """把 `+10%` / `-15%` 转成 OpenAI/智谱/硅基流动通用的 `speed` 倍率（0.5–2.0）；`+0%` 返回 None。"""
    raw = (rate or "").strip()
    if not raw or raw in ("+0%", "0%", "-0%"):
        return None
    m = _RATE_PCT_RE.match(raw)
    if not m:
        return None
    pct = float(m.group(1))
    if abs(pct) < 0.5:
        return None
    speed = round(max(0.5, min(2.0, 1.0 + pct / 100.0)), 2)
    return None if speed == 1.0 else speed


def _resolve_wire_voice(voice: str, url: str, model: str) -> str:
    raw = strip_prefix(voice) or strip_prefix(DEFAULT_VOICE)
    host = (urlparse(str(url or "")).hostname or "").lower()
    if "siliconflow" in host and ":" not in raw and raw.lower() in _SILICONFLOW_SPEAKERS and model:
        return f"{model}:{raw.lower()}"
    return raw


def _request_once(
    api_key: str,
    url: str,
    payload: dict[str, Any],
    timeout: float,
) -> bytes:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "User-Agent": "Lectio/0.2",
        },
    )
    try:
        with net.safe_urlopen(req, timeout=timeout) as resp:
            data = net.read_limited(resp, net.DEFAULT_MAX_AUDIO_BYTES, "通用语音合成响应")
            ctype = (resp.headers.get("Content-Type") or "").lower()
            if "application/json" in ctype and data.lstrip().startswith(b"{"):
                msg = net.redact_secrets(data[:300].decode("utf-8", "ignore"))
                raise TtsHttpError(400, f"通用语音合成返回了 JSON 而非音频：{msg}")
            return data
    except urllib.error.HTTPError as e:
        detail = net.redact_secrets(net.read_error_body(e)[:300].decode("utf-8", "ignore"))
        raise TtsHttpError(e.code, f"通用语音合成 HTTP {e.code}：{detail}".strip()) from None


def _post(
    api_key: str,
    url: str,
    text: str,
    voice: str,
    timeout: float,
    *,
    model: str = DEFAULT_MODEL,
    rate: str = "",
    response_format: str = "wav",
) -> bytes:
    """调用标准 `POST <baseUrl>/audio/speech`。默认请求 wav，若服务端拒绝 wav 则自动回退 mp3。"""
    chosen_model = (model or "").strip() or DEFAULT_MODEL
    wire_voice = _resolve_wire_voice(voice, url, chosen_model)
    payload: dict[str, Any] = {
        "model": chosen_model,
        "input": text,
        "voice": wire_voice,
        "response_format": response_format,
    }
    speed = parse_rate(rate)
    if speed is not None:
        payload["speed"] = speed
    try:
        return _request_once(api_key, url, payload, timeout)
    except TtsHttpError as e:
        # 少数代理网关只接受 mp3 而拒绝 wav：自动降级重试一次
        if response_format == "wav" and e.status in (400, 422):
            fallback = {**payload, "response_format": "mp3"}
            try:
                return _request_once(api_key, url, fallback, timeout)
            except TtsHttpError:
                pass
        raise


def make_synth(
    api_key: str,
    url: str,
    model: str = DEFAULT_MODEL,
    *,
    before: Callable[[], None] | None = None,
    after: Callable[[dict[str, Any]], None] | None = None,
    ffmpeg: str | None = None,
    concurrency: int = SENTENCE_CONCURRENCY,
    post: Callable[..., bytes] | None = None,
) -> SynthFn:
    """构造与 `tts.edge_synth` 同签名的通用 OpenAI 兼容语音合成函数。"""
    if not api_key:
        raise ValueError("通用语音合成需要配置对应服务商的 API Key")
    if not (url or "").strip():
        raise ValueError("通用语音合成需要有效的接口地址")
    chosen_model = (model or "").strip() or DEFAULT_MODEL
    sender = post or _post
    encoder = find_encoder(ffmpeg, "通用语音合成")
    tls = threading.local()

    def send(sentence: str, voice: str) -> tuple[bytes, int]:
        rate = getattr(tls, "rate", "")
        if post is not None:
            raw = sender(api_key, url, sentence, voice, REQUEST_TIMEOUT)
        else:
            raw = sender(api_key, url, sentence, voice, REQUEST_TIMEOUT, model=chosen_model, rate=rate)
        if not raw:
            raise RuntimeError("通用语音合成没有返回音频数据")
        return to_pcm(raw, encoder), billed_chars(sentence)

    def rec(sentence: str, ok: bool, seconds: float, error: str = "", billed: int = 0) -> dict[str, Any]:
        return _record(sentence, ok, seconds, error, billed, model=chosen_model)

    base_request = make_request(
        send, rec, label="通用语音合成", before=before, after=after,
        retries=RETRIES, backoff=2.0,
    )

    def request_with_rate(sentence: str, voice: str, rate: str = "") -> bytes:
        tls.rate = rate
        try:
            return base_request(sentence, voice)
        finally:
            tls.rate = ""

    return build_synth(
        request_with_rate, encoder, concurrency, MAX_SENTENCE_CHARS,
        max_chunk_chars=MAX_CHUNK_CHARS, pass_rate=True,
    )


def _record(
    sentence: str,
    ok: bool,
    seconds: float,
    error: str = "",
    billed: int = 0,
    model: str = DEFAULT_MODEL,
) -> dict[str, Any]:
    row = call_record(model or DEFAULT_MODEL, 0.0, sentence, ok, seconds, error, billed or billed_chars(sentence))
    row["price_known"] = False
    return row
