"""千问语音合成（阿里云百炼 `qwen-audio-3.1-tts-flash`，兼容旧版 `qwen3-tts-flash` 音色）。

整页/大块合并合成、PCM 静音谷底字幕对齐、记账、编 96 kbps MP3 与 DeepSeek 共用 `tts_sentence.py`。

阿里云百炼 Qwen-Audio-3.1 规范（实测验证 2026-11-20）：
- **接口**：`POST <域名>/api/v1/services/audio/tts/SpeechSynthesizer`，Bearer Key。
  域名跟随「设置 → 模型服务 → 模型分配 → 语音合成」选中的百炼服务商
  （公共 `dashscope.aliyuncs.com` 或工作空间专属 `ws-….cn-beijing.maas.aliyuncs.com`）。
- **请求体**：`{"model": "qwen-audio-3.1-tts-flash", "input": {"text", "voice", "format": "wav", "sample_rate": 24000}}`；
  支持 `rate`（0.5–2.0 语速倍率）与可选 `instruction`（自然语言风格指令）。
- **返回**：`output.audio.url`（24 kHz 16 位单声道流式 WAV，下载后直接提取 PCM）；
  `usage` 包含 `input_tokens`、`output_tokens`、`total_tokens`、`characters`。
- **计费**（华北2北京标准原价）：
  - `qwen-audio-3.1-tts-flash` 按 Token 计费：输入 ¥1.5 / 百万 Token，输出 ¥12.0 / 百万 Token；
  - 兼容的旧版 `qwen3-tts-flash` 音色（如 `qwen:Elias`）自动路由至
    `/api/v1/services/aigc/multimodal-generation/generation`，按 ¥0.8 / 万计费字符记账。
- **限流**：同进程共享节拍器（每分钟最多 165 次，支持小突发），遇 429 自动退避重试。
"""

from __future__ import annotations

import base64
import http.client
import inspect
import io
import json
import re
import threading
import time
import urllib.error
import urllib.request
import wave
from typing import Any, Callable
from urllib.parse import urljoin, urlsplit

from .tts import SynthFn
from . import net
from .tts_sentence import (
    SAMPLE_RATE,
    Pacer,
    TtsHttpError,
    billed_chars,
    build_synth,
    call_record,
    find_encoder,
    make_request,
    to_pcm,
)

PREFIX = "qwen:"
MODEL_NAME = "qwen-audio-3.1-tts-flash"
QWEN_TTS_PATH = "/api/v1/services/audio/tts/SpeechSynthesizer"
DEFAULT_URL = "https://dashscope.aliyuncs.com" + QWEN_TTS_PATH

#: 旧版 qwen3-tts-flash 兼容配置（若历史章节参数或命令行显式指定旧音色，自动路由至旧接口）
LEGACY_MODEL_NAME = "qwen3-tts-flash"
LEGACY_TTS_PATH = "/api/v1/services/aigc/multimodal-generation/generation"
LEGACY_CNY_PER_10K = 0.8
LANGUAGE = "Chinese"

#: 实测验证可用的 Qwen-Audio-3.1 旗舰普通话授课音色（ID → 界面展示名称）
VOICES = {
    "qwen:longshu_v3.1": "龙书 · 播音男声",
    "qwen:longxiaochun_v3.1": "龙小淳 · 知性女声",
    "qwen:xunanchuan_v3.1": "许南川 · 磁性男声",
    "qwen:longanhuan_v3.1": "龙安欢 · 自然女声",
    "qwen:longanlingxin_v3.1": "龙安灵心 · 温柔女声",
    "qwen:longcheng_v3.1": "龙橙 · 温润男声",
    "qwen:longwan_v3.1": "龙婉 · 标准女声",
    "qwen:longanyang_v3.1": "龙安洋 · 阳光男声",
}
DEFAULT_VOICE = "qwen:longshu_v3.1"

#: 上一代 qwen3-tts-flash 音色名称（用于老产物展示与向后兼容调用）
LEGACY_VOICES = {
    "qwen:Elias": "墨讲师",
    "qwen:Maia": "四月",
    "qwen:Cherry": "芊悦",
    "qwen:Serena": "苏瑶",
    "qwen:Neil": "阿闻",
    "qwen:Ethan": "晨煦",
    "qwen:Kai": "凯",
}
ALL_VOICES = {**VOICES, **LEGACY_VOICES}

#: qwen-audio-3.1-tts-flash 华北2（北京）官方 Token 单价（元 / 百万 Token）
INPUT_CNY_PER_1M = 1.5
OUTPUT_CNY_PER_1M = 12.0
#: 无服务端 Token 统计时的估算单价（元 / 万计费字符，约合 3.1 flash 实测均价 ¥0.16/万字符）
CNY_PER_10K = 0.16

#: 单句切分上限（供字幕断句使用）与单次请求合并块上限（留足千问 600 字余量）
MAX_SENTENCE_CHARS = 250
MAX_CHUNK_CHARS = 550

REQUEST_TIMEOUT = 90
RETRIES = 3
RETRY_BACKOFF = (1.5, 3.0, 5.0)
DOWNLOAD_RETRIES = 2
DOWNLOAD_RETRY_WAIT = 0.4
#: 一页内句级并发上限；全局限速由 `_PACE` 统一控制
SENTENCE_CONCURRENCY = 4
PER_MINUTE = 165
BURST = 2

_PACE = Pacer(PER_MINUTE, burst=BURST)
_RATE_PCT_RE = re.compile(r"^([+-]?\d+(?:\.\d+)?)%$")
_RATE_NUM_RE = re.compile(r"^(\d+(?:\.\d+)?)$")
#: 阿里云百炼复刻音色白名单格式（严格限定目标模型前缀与安全字符集，防注入与拼写错误）
_CLONED_VOICE_RE = re.compile(
    r"^qwen:(?:qwen-audio-3\.1-tts-[a-z0-9_-]+|cosyvoice-[a-z0-9_-]+)-[A-Za-z0-9_-]{4,96}$"
)

#: 模块加载时记下真实的 urlopen；单测用 mock.patch.object(qw.urllib.request, "urlopen", ...) 时走 urlopen，
#: 真实运行走线程本地 HTTPS Keep-Alive 连接池，省掉整章几百次重复 TLS 握手。
_ORIG_URLOPEN = urllib.request.urlopen
_LOCAL = threading.local()


class TokenUsage(int):
    """兼容 `int`（计费字符数）的用量对象，同时携带 `input_tokens` / `output_tokens` 与模型名。"""

    input_tokens: int
    output_tokens: int
    model: str

    def __new__(
        cls,
        characters: int = 0,
        *,
        input_tokens: int = 0,
        output_tokens: int = 0,
        model: str = MODEL_NAME,
    ) -> "TokenUsage":
        obj = super().__new__(cls, int(characters or 0))
        obj.input_tokens = max(0, int(input_tokens or 0))
        obj.output_tokens = max(0, int(output_tokens or 0))
        obj.model = model or MODEL_NAME
        return obj


def _conn_pool() -> dict[tuple[str, str], http.client.HTTPConnection]:
    conns = getattr(_LOCAL, "conns", None)
    if conns is None:
        conns = {}
        _LOCAL.conns = conns
    return conns


def close_connections() -> None:
    """关闭当前线程缓存的 Keep-Alive 连接。"""
    conns = getattr(_LOCAL, "conns", None)
    if not conns:
        return
    for conn in list(conns.values()):
        try:
            conn.close()
        except Exception:
            pass
    conns.clear()


def is_cloned_voice(voice: str) -> bool:
    """是否为阿里云百炼声音复刻生成的专属千问音色。"""
    return bool(_CLONED_VOICE_RE.match((voice or "").strip()))


def is_qwen_voice(voice: str) -> bool:
    """是否为当前 Qwen-Audio-3.1 主力音色（含内置音色与声音复刻专属音色）。"""
    v = (voice or "").strip()
    return v in VOICES or is_cloned_voice(v)


def is_legacy_voice(voice: str) -> bool:
    """是否为上一代 qwen3-tts-flash 兼容音色。"""
    return (voice or "").strip() in LEGACY_VOICES


def is_supported_voice(voice: str) -> bool:
    """是否为受支持的千问音色（含 3.1 主力音色、复刻音色与 3.0 兼容音色）。"""
    v = (voice or "").strip()
    return v in VOICES or is_cloned_voice(v) or v in LEGACY_VOICES


def voice_label(voice: str) -> str:
    """音色的界面展示名。"""
    v = (voice or "").strip()
    if v in ALL_VOICES:
        return ALL_VOICES[v]
    if is_cloned_voice(v):
        try:
            from . import voice_clone

            return voice_clone.voice_display_name(v)
        except Exception:
            return v
    return v


def voice_param(voice: str) -> str:
    """`qwen:longshu_v3.1` → `longshu_v3.1`（发给接口的音色名）。"""
    v = (voice or "").strip()
    return v[len(PREFIX):] if v.startswith(PREFIX) else v


def parse_rate(rate: str | float | None) -> float | None:
    """将 `+15%` / `-10%` / `1.2` 解析为 3.1 接口的语速倍率（0.5–2.0）；接近 1.0 时返回 None。"""
    if rate is None:
        return None
    if isinstance(rate, (int, float)):
        val = float(rate)
    else:
        raw = str(rate).strip()
        if not raw:
            return None
        m = _RATE_PCT_RE.match(raw)
        if m:
            val = 1.0 + float(m.group(1)) / 100.0
        else:
            m2 = _RATE_NUM_RE.match(raw)
            if not m2:
                return None
            val = float(m2.group(1))
    val = round(max(0.5, min(2.0, val)), 2)
    return None if abs(val - 1.0) < 0.01 else val


def token_cost_cny(input_tokens: int, output_tokens: int) -> float:
    """按 qwen-audio-3.1-tts-flash 华北2（北京）官方 Token 单价计算人民币费用。"""
    return (
        max(0, int(input_tokens)) / 1_000_000.0 * INPUT_CNY_PER_1M
        + max(0, int(output_tokens)) / 1_000_000.0 * OUTPUT_CNY_PER_1M
    )


def cost_cny(text: str, *, legacy: bool = False) -> float:
    """无服务端 Token 统计时的估算费用。"""
    unit = LEGACY_CNY_PER_10K if legacy else CNY_PER_10K
    return billed_chars(text) / 10000.0 * unit


def _http_error(e: urllib.error.HTTPError) -> TtsHttpError:
    try:
        raw = e.read()[:500].decode("utf-8", "ignore")
    except Exception:
        raw = ""
    try:
        data = json.loads(raw)
        detail = " ".join(str(data.get(k) or "") for k in ("code", "message")).strip()
    except ValueError:
        detail = raw.strip()
    return TtsHttpError(e.code, f"千问语音合成 HTTP {e.code}：{detail}".strip())


def wav_to_pcm(audio: bytes, ffmpeg: str) -> bytes:
    """wav → 16 位单声道 24 kHz PCM。

    Qwen-Audio-3.1 返回的 WAV 为流式头（chunk size 可能标记为 0x7FFFFFFF / 0xFFFFFFFF），
    因此必须按实际字节数上限读取帧数，避免 `w.readframes(w.getnframes())` 申请超大缓冲区。
    """
    try:
        with wave.open(io.BytesIO(audio)) as w:
            if (w.getframerate(), w.getnchannels(), w.getsampwidth()) == (SAMPLE_RATE, 1, 2):
                max_frames = max(1, len(audio) // 2)
                declared = w.getnframes()
                to_read = min(declared, max_frames) if declared > 0 else max_frames
                frames = w.readframes(to_read)
                if frames:
                    return frames
    except (wave.Error, EOFError, OverflowError, MemoryError):
        pass
    return to_pcm(audio, ffmpeg)


def _keepalive_request(
    url: str,
    *,
    method: str = "GET",
    body: bytes | None = None,
    headers: dict[str, str] | None = None,
    timeout: float = REQUEST_TIMEOUT,
    max_bytes: int = net.DEFAULT_MAX_AUDIO_BYTES,
    require_https_public: bool = False,
    block_private_ips: bool | None = None,
) -> bytes:
    """按线程复用 `(scheme, netloc)` 的 HTTP(S) Keep-Alive 连接；旧连接断开时自动重建重试一次。"""
    block_private = require_https_public if block_private_ips is None else block_private_ips
    for _redirect in range(4):
        net.validate_http_url(
            url,
            require_https_non_loopback=require_https_public,
            block_private_ips=block_private,
        )
        parts = urlsplit(url)
        scheme = parts.scheme.lower()
        netloc = parts.netloc
        key = (scheme, netloc)
        target = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
        conns = _conn_pool()
        for attempt in range(2):
            conn = conns.get(key)
            if conn is None:
                cls = http.client.HTTPSConnection if scheme == "https" else http.client.HTTPConnection
                conn = cls(netloc, timeout=timeout)
                conns[key] = conn
            else:
                conn.timeout = timeout
                sock = getattr(conn, "sock", None)
                if sock is not None:
                    try:
                        sock.settimeout(timeout)
                    except OSError:
                        pass
            try:
                req_headers = {"Connection": "keep-alive", **(headers or {})}
                conn.request(method, target, body=body, headers=req_headers)
                resp = conn.getresponse()
                raw = net.read_limited(resp, max_bytes, "千问语音响应")
            except (
                http.client.RemoteDisconnected,
                http.client.CannotSendRequest,
                http.client.ImproperConnectionState,
                http.client.BadStatusLine,
                ConnectionError,
            ):
                conns.pop(key, None)
                try:
                    conn.close()
                except Exception:
                    pass
                if attempt == 0:
                    continue
                raise
            except Exception:
                conns.pop(key, None)
                try:
                    conn.close()
                except Exception:
                    pass
                raise
            if getattr(resp, "will_close", False):
                conns.pop(key, None)
                try:
                    conn.close()
                except Exception:
                    pass
            if resp.status in (301, 302, 303, 307, 308) and method == "GET":
                loc = resp.getheader("Location")
                if loc:
                    next_url = urljoin(url, loc)
                    if net.origin_of(next_url) != net.origin_of(url) and headers:
                        headers = {k: v for k, v in headers.items() if k.lower() not in ("authorization", "cookie")}
                    url = next_url
                    break
            if resp.status >= 400:
                raise urllib.error.HTTPError(
                    url, resp.status, resp.reason, resp.headers, io.BytesIO(raw)
                )
            return raw
        else:
            raise RuntimeError("Keep-Alive 连接重建失败")
    raise RuntimeError("音频下载重定向次数过多")


def _request_bytes(
    url: str,
    *,
    method: str = "GET",
    body: bytes | None = None,
    headers: dict[str, str] | None = None,
    timeout: float = REQUEST_TIMEOUT,
    max_bytes: int = net.DEFAULT_MAX_AUDIO_BYTES,
    require_https_public: bool = False,
    block_private_ips: bool | None = None,
) -> bytes:
    block_private = (
        (require_https_public if block_private_ips is None else block_private_ips)
        and urllib.request.urlopen is _ORIG_URLOPEN
    )
    net.validate_http_url(
        url,
        require_https_non_loopback=require_https_public,
        block_private_ips=block_private,
    )
    if urllib.request.urlopen is not _ORIG_URLOPEN:
        req = (
            urllib.request.Request(url, data=body, method=method, headers=headers or {})
            if (body is not None or headers or method != "GET")
            else urllib.request.Request(url)
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return net.read_limited(resp, max_bytes, "千问语音响应")
    return _keepalive_request(
        url,
        method=method,
        body=body,
        headers=headers,
        timeout=timeout,
        max_bytes=max_bytes,
        require_https_public=require_https_public,
        block_private_ips=block_private,
    )


def _download_candidates(url: str, *, strict_public: bool) -> list[tuple[str, bool]]:
    """构造音频下载候选链 `[(url, require_https)]`：
    - 公网模式下始终拦截非 HTTP(S) 与本机/内网地址（防 SSRF）；
    - 阿里云百炼千问 TTS 返回的临时 OSS 音频链接常为 `http://dashscope-result-*.oss-*.aliyuncs.com/...`，
      公网模式下优先自动升级为 `https://` 加密传输，若对端不支持再回退原始公网 `http://`（不携带任何密钥头）。
    """
    block_private = strict_public and urllib.request.urlopen is _ORIG_URLOPEN
    clean = net.validate_http_url(
        url,
        require_https_non_loopback=False,
        block_private_ips=block_private,
    )
    parts = urlsplit(clean)
    if strict_public and parts.scheme.lower() == "http":
        upgraded = "https://" + clean[len("http://"):]
        return [(upgraded, True), (clean, False)]
    return [(clean, strict_public)]


def _download(url: str, timeout: float, *, strict_public: bool = True) -> bytes:
    """下载 OSS 上的音频字节；公网调用拦截内网 SSRF，对 `http://` 链接先试 HTTPS 升级再回退原始公网 HTTP。"""
    candidates = _download_candidates(url, strict_public=strict_public)
    last: Exception | None = None
    for idx, (cand_url, req_https) in enumerate(candidates):
        has_fallback = idx + 1 < len(candidates)
        max_tries = 1 if has_fallback else (DOWNLOAD_RETRIES + 1)
        for attempt in range(max_tries):
            try:
                data = _request_bytes(
                    cand_url,
                    timeout=timeout,
                    require_https_public=req_https,
                    block_private_ips=strict_public,
                )
                if not data:
                    raise RuntimeError("千问语音合成下载的音频为空")
                return data
            except ValueError:
                raise
            except urllib.error.HTTPError as e:
                last = e
                if has_fallback:
                    break
                if e.code < 500 and e.code not in (408, 429):
                    raise
            except Exception as e:
                last = e
                if has_fallback:
                    break
            if attempt + 1 < max_tries:
                time.sleep(DOWNLOAD_RETRY_WAIT)
    assert last is not None
    raise last


def _resolve_target_url(url: str, legacy: bool) -> str:
    """若使用旧版 qwen3-tts-flash 音色且传入的是 3.1 接口地址，自动切回同域名下的旧路径。"""
    if legacy and QWEN_TTS_PATH in url:
        return url.replace(QWEN_TTS_PATH, LEGACY_TTS_PATH, 1)
    if not legacy and LEGACY_TTS_PATH in url:
        return url.replace(LEGACY_TTS_PATH, QWEN_TTS_PATH, 1)
    return url


def _post(
    api_key: str,
    url: str,
    text: str,
    voice: str,
    timeout: float,
    *,
    rate: str | float | None = None,
    instruction: str = "",
) -> tuple[bytes, TokenUsage]:
    """合成一句：返回（音频字节，TokenUsage 用量对象）。"""
    legacy = is_legacy_voice(voice)
    target_url = _resolve_target_url(url, legacy)
    v = voice_param(voice)
    if legacy:
        model = LEGACY_MODEL_NAME
        payload: dict[str, Any] = {
            "model": model,
            "input": {"text": text, "voice": v, "language_type": LANGUAGE},
        }
    else:
        model = MODEL_NAME
        inp: dict[str, Any] = {
            "text": text,
            "voice": v,
            "format": "wav",
            "sample_rate": SAMPLE_RATE,
        }
        rate_val = parse_rate(rate)
        if rate_val is not None:
            inp["rate"] = rate_val
        if (instruction or "").strip():
            inp["instruction"] = instruction.strip()
        payload = {"model": model, "input": inp}

    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    try:
        raw = _request_bytes(target_url, method="POST", body=body, headers=headers, timeout=timeout)
        data = json.loads(raw.decode("utf-8"))
    except urllib.error.HTTPError as e:
        raise _http_error(e) from None
    if data.get("code"):
        status = int(data.get("status_code") or 400)
        raise TtsHttpError(status, f"千问语音合成出错：{data.get('code')} {data.get('message') or ''}".strip())
    output = data.get("output") or {}
    audio = output.get("audio") or {}
    usage_obj = data.get("usage") or {}
    chars = int(usage_obj.get("characters") or 0)
    in_tok = int(usage_obj.get("input_tokens") or 0)
    out_tok = int(usage_obj.get("output_tokens") or 0)
    usage = TokenUsage(chars, input_tokens=in_tok, output_tokens=out_tok, model=model)
    if audio.get("data"):
        b64 = str(audio["data"])
        if len(b64) > net.DEFAULT_MAX_AUDIO_BYTES * 2:
            raise RuntimeError("千问语音合成返回的音频数据过大")
        return base64.b64decode(b64), usage
    audio_url = audio.get("url") or output.get("audio_url")
    if audio_url:
        api_host = (urlsplit(target_url).hostname or "").lower()
        strict_public = not net.is_loopback_host(api_host)
        return _download(str(audio_url), timeout, strict_public=strict_public), usage
    raise RuntimeError("千问语音合成没有返回音频")


def _accepts_rate_kw(fn: Callable[..., Any]) -> bool:
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return False
    return "rate" in sig.parameters or any(
        p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
    )


def make_synth(
    api_key: str,
    url: str = DEFAULT_URL,
    before: Callable[[], None] | None = None,
    after: Callable[[dict[str, Any]], None] | None = None,
    ffmpeg: str | None = None,
    concurrency: int = SENTENCE_CONCURRENCY,
    post: Callable[..., tuple[bytes, int]] | None = None,
    pace: Callable[[], None] | None = None,
) -> SynthFn:
    """造一个和 `tts.edge_synth` 同签名的合成函数：(文本, 音色, 语速) → (MP3, 时长, 逐句时间)。

    `post`、`pace` 只给测试换掉网络请求和限速用。
    """
    if not api_key:
        raise ValueError("千问语音合成要用阿里云百炼的 Key")
    sender = post or _post
    supports_rate = _accepts_rate_kw(sender)
    encoder = find_encoder(ffmpeg, "千问语音合成")

    def request_with_rate(sentence: str, voice: str, rate: str = "") -> bytes:
        def send(s: str, v: str) -> tuple[bytes, int]:
            if supports_rate:
                audio, usage = sender(api_key, url, s, v, REQUEST_TIMEOUT, rate=rate)
            else:
                audio, usage = sender(api_key, url, s, v, REQUEST_TIMEOUT)
            return wav_to_pcm(audio, encoder), usage

        req = make_request(
            send, _record, label="千问语音合成", before=before, after=after,
            retries=RETRIES, backoff=RETRY_BACKOFF, rate_limit_backoff=RETRY_BACKOFF,
            pace=pace or _PACE,
        )
        return req(sentence, voice)

    return build_synth(
        request_with_rate, encoder, concurrency, MAX_SENTENCE_CHARS,
        max_chunk_chars=MAX_CHUNK_CHARS, pass_rate=True,
    )


def _record(sentence: str, ok: bool, seconds: float, error: str = "", billed: int = 0) -> dict[str, Any]:
    in_tok = getattr(billed, "input_tokens", 0) if ok else 0
    out_tok = getattr(billed, "output_tokens", 0) if ok else 0
    model = getattr(billed, "model", MODEL_NAME) or MODEL_NAME
    if ok and (in_tok > 0 or out_tok > 0):
        chars = int(billed) or billed_chars(sentence)
        return {
            "stage": "tts",
            "model": model,
            "ok": True,
            "seconds": round(seconds, 2),
            "prompt_tokens": in_tok,
            "completion_tokens": out_tok,
            "reasoning_tokens": 0,
            "cached_tokens": 0,
            "cost_cny": round(token_cost_cny(in_tok, out_tok), 6),
            "price_known": True,
            "error": "",
            "billed_chars": chars,
        }
    unit = LEGACY_CNY_PER_10K if model == LEGACY_MODEL_NAME else CNY_PER_10K
    return call_record(model, unit, sentence, ok, seconds, error, int(billed) or billed_chars(sentence))
