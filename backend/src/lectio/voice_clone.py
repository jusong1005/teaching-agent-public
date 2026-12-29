"""专属声音复刻（阿里云百炼 `voice-enrollment` → `qwen-audio-3.1-tts-flash`）。

工作流（2026-11-27 实测验证）：
1. 老师通过界面麦克风录音或上传本地音频（WAV / MP3 / M4A / WebM / OGG / FLAC / MP4 等）；
2. 本机用内置 `ffmpeg` 将任意容器格式统一转码为 24 kHz / 16 位 / 单声道 WAV，并校验有效人声与时长（3–60 秒）；
3. 通过 `POST <百炼域名>/api/v1/services/audio/tts/customization`（`model="voice-enrollment"`, `action="create_voice"`,
   `target_model="qwen-audio-3.1-tts-flash"`, `audio="data:audio/wav;base64,..."`）直接创建复刻音色，免公网 URL 托管；
4. 轮询 `action="query_voice"` 等待状态变为 `OK`（实测约 5 秒）；
5. 将返回音色以 `qwen:<voice_id>` 形式登记在本地 `store`（`cloned_voices`），支持中文命名、试听、设为默认、同步云端已有音色与删除；
   合成音频时直接走 `tts_qwen.py` 的 `SpeechSynthesizer`，天然复用语速控制、静音谷底字幕对齐与 MP3/视频全链路。
"""

from __future__ import annotations

import base64
import io
import json
import re
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import uuid
import wave
from array import array
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

from . import net, providers, store, tts_qwen
from .tts_sentence import SAMPLE_RATE, TtsHttpError, find_encoder

SETTING_KEY = "cloned_voices"
CUSTOMIZATION_PATH = "/api/v1/services/audio/tts/customization"
ENROLLMENT_MODEL = "voice-enrollment"
TARGET_MODEL = tts_qwen.MODEL_NAME

#: 参考音频最短 / 最长时长（秒）及原始上传字节上限
MIN_AUDIO_SECONDS = 3.0
MAX_AUDIO_SECONDS = 60.0
MAX_UPLOAD_BYTES = 20 * 1024 * 1024
MAX_NAME_CHARS = 24
#: 静音判定阈值（16 位 PCM 峰值低于此值视为无有效人声）
SILENCE_PEAK_THRESHOLD = 300

REQUEST_TIMEOUT = 60.0
POLL_TIMEOUT_SECONDS = 60.0
POLL_INTERVAL_SECONDS = 1.5

_SAFE_EXT_RE = re.compile(r"^\.[a-z0-9]{1,6}$")
_ALLOWED_EXTS = frozenset({".wav", ".mp3", ".m4a", ".aac", ".ogg", ".opus", ".flac", ".webm", ".mp4", ".mov"})


def customization_url(base_url: str) -> str:
    """从百炼服务商地址派生声音复刻接口地址（官方域名误填 http:// 自动升 https://，非本机仅允许 HTTPS）。"""
    clean = net.validate_http_url(providers._normalize_base_url(base_url), require_https_non_loopback=True)
    parsed = urlparse(clean)
    return f"{parsed.scheme}://{parsed.netloc}{CUSTOMIZATION_PATH}"


def _clean_name(name: str, fallback: str = "我的声音") -> str:
    cleaned = re.sub(r"[\r\n\t]+", " ", str(name or "")).strip()
    if not cleaned:
        cleaned = fallback
    return cleaned[:MAX_NAME_CHARS]


def make_prefix(seed: str = "") -> str:
    """生成符合百炼要求（仅 ASCII 小写字母与数字，≤10 字符）的音色前缀。"""
    ascii_part = re.sub(r"[^a-z0-9]", "", (seed or "").lower())[:4]
    suffix = uuid.uuid4().hex[: (8 - len(ascii_part))]
    return f"lc{ascii_part}{suffix}"[:10]


def _short_remote_tag(remote_id: str) -> str:
    """从 `qwen-audio-3.1-tts-flash-t1vf5609-002d...` 提取简短标签供默认命名。"""
    raw = str(remote_id or "").strip()
    if raw.startswith(tts_qwen.PREFIX):
        raw = raw[len(tts_qwen.PREFIX):]
    prefix = f"{TARGET_MODEL}-"
    if raw.startswith(prefix):
        rest = raw[len(prefix):]
        part = rest.split("-", 1)[0]
        if part:
            return part[:12]
    return raw[-8:] if len(raw) > 8 else (raw or "voice")


def _voice_id_to_remote(voice_id: str) -> str:
    v = str(voice_id or "").strip()
    return v[len(tts_qwen.PREFIX):] if v.startswith(tts_qwen.PREFIX) else v


def _remote_to_voice_id(remote_id: str) -> str:
    r = str(remote_id or "").strip()
    return r if r.startswith(tts_qwen.PREFIX) else f"{tts_qwen.PREFIX}{r}"


def _http_post_json(
    api_key: str,
    url: str,
    payload: dict[str, Any],
    timeout: float = REQUEST_TIMEOUT,
) -> dict[str, Any]:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "User-Agent": "Lectio/0.3",
        },
    )
    try:
        with net.safe_urlopen(req, timeout=timeout) as resp:
            raw = net.read_limited(resp, net.DEFAULT_MAX_JSON_BYTES, "声音复刻响应").decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        err_raw = net.redact_secrets(net.read_error_body(e)[:500].decode("utf-8", "ignore"))
        try:
            err_data = json.loads(err_raw)
            code = str(err_data.get("code") or "").strip()
            msg = str(err_data.get("message") or "").strip()
            detail = f"{code} {msg}".strip()
        except ValueError:
            detail = err_raw.strip()
        raise TtsHttpError(e.code, _friendly_error(e.code, detail)) from None
    except Exception as e:
        raise RuntimeError(f"连接声音复刻服务失败：{e}") from None

    try:
        data = json.loads(raw)
    except ValueError as e:
        raise RuntimeError(f"声音复刻服务返回了无法解析的响应：{e}") from None
    if isinstance(data, dict) and data.get("code"):
        status = int(data.get("status_code") or 400)
        detail = f"{data.get('code')} {data.get('message') or ''}".strip()
        raise TtsHttpError(status, _friendly_error(status, detail))
    return data if isinstance(data, dict) else {}


def _friendly_error(status: int, detail: str) -> str:
    low = (detail or "").lower()
    if status == 401 or "invalidapikey" in low or "unauthorized" in low:
        return f"阿里云百炼 API Key 无效或已过期（{detail}）"
    if status == 403 or "accessdenied" in low or "forbidden" in low:
        return f"当前百炼账号或 Key 没有声音复刻权限（{detail}）"
    if "audio.decodererror" in low or "detect audio failed" in low:
        return "无法识别上传的音频内容，请换一段清晰的 WAV / MP3 / M4A 录音重试"
    if "quota" in low or "limit" in low or "throttl" in low:
        return f"声音复刻额度受限或请求过于频繁，请稍后重试（{detail}）"
    if status == 429:
        return f"声音复刻请求过于频繁，请稍后重试（{detail}）"
    return f"声音复刻失败（HTTP {status}）：{detail}".strip("：")


# ---------------------------------------------------------------- 音频转码与质检

def _peak_amplitude(pcm: bytes) -> int:
    if len(pcm) < 2:
        return 0
    samples = array("h")
    samples.frombytes(pcm[: len(pcm) // 2 * 2])
    if sys.byteorder != "little":
        samples.byteswap()
    if not samples:
        return 0
    return max(max(samples), -min(samples))


def normalize_sample_audio(
    raw_bytes: bytes,
    filename: str = "",
    *,
    ffmpeg: str | None = None,
) -> tuple[bytes, float]:
    """将浏览器录音或上传的任意音视频转为标准 24 kHz 16 位单声道 WAV，并校验时长与有效音量。"""
    if not raw_bytes:
        raise ValueError("音频文件为空，请先录音或选择有效的音频文件")
    if len(raw_bytes) > MAX_UPLOAD_BYTES:
        mb = MAX_UPLOAD_BYTES // (1024 * 1024)
        raise ValueError(f"音频文件过大（超过 {mb} MB），请上传 10～20 秒左右的清晰语音片段")

    ext = Path(str(filename or "")).suffix.lower()
    if ext and (not _SAFE_EXT_RE.match(ext) or ext not in _ALLOWED_EXTS):
        raise ValueError(f"不支持的音频格式（{ext}），请使用 WAV、MP3、M4A、WebM、OGG、FLAC 或 MP4")
    safe_ext = ext if ext in _ALLOWED_EXTS else ".bin"

    encoder = find_encoder(ffmpeg, "声音复刻")
    with tempfile.TemporaryDirectory(prefix="lectio-vc-") as tmpdir:
        in_path = Path(tmpdir) / f"sample{safe_ext}"
        out_path = Path(tmpdir) / "sample_24k.wav"
        in_path.write_bytes(raw_bytes)
        try:
            proc = subprocess.run(
                [
                    encoder, "-nostdin", "-y", "-v", "error",
                    "-protocol_whitelist", "file",
                    "-i", str(in_path),
                    "-t", str(int(MAX_AUDIO_SECONDS) + 5),
                    "-vn", "-ac", "1", "-ar", str(SAMPLE_RATE),
                    "-c:a", "pcm_s16le", "-f", "wav",
                    str(out_path),
                ],
                capture_output=True,
                check=False,
                timeout=30,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except subprocess.TimeoutExpired:
            raise ValueError("音频转码超时，请上传较短的 10～20 秒清晰人声片段") from None
        if proc.returncode != 0 or not out_path.is_file() or out_path.stat().st_size <= 44:
            raise ValueError("音频解码失败，请确认文件未损坏且包含人声轨道")
        wav_bytes = out_path.read_bytes()

    try:
        with wave.open(io.BytesIO(wav_bytes), "rb") as w:
            frames = w.getnframes()
            rate = w.getframerate() or SAMPLE_RATE
            duration = frames / float(rate)
            pcm = w.readframes(frames)
    except Exception as e:
        raise ValueError(f"无法解析转码后的 WAV 音频：{e}") from None

    if duration < MIN_AUDIO_SECONDS:
        raise ValueError(f"音频时长仅 {duration:.1f} 秒，太短了，建议录制或上传 10～20 秒清晰人声（至少 {int(MIN_AUDIO_SECONDS)} 秒）")
    if duration > MAX_AUDIO_SECONDS:
        raise ValueError(f"音频时长 {duration:.1f} 秒超过上限（最长 {int(MAX_AUDIO_SECONDS)} 秒），请截取 10～20 秒清晰人声片段")
    if _peak_amplitude(pcm) < SILENCE_PEAK_THRESHOLD:
        raise ValueError("音频中几乎没有检测到人声（音量过低或纯静音），请检查麦克风后重录")

    return wav_bytes, round(duration, 1)


# ---------------------------------------------------------------- 远端百炼接口

def create_remote_voice(
    api_key: str,
    base_url: str,
    wav_bytes: bytes,
    *,
    prefix: str,
    target_model: str = TARGET_MODEL,
    timeout: float = REQUEST_TIMEOUT,
    poll_timeout: float = POLL_TIMEOUT_SECONDS,
    poll_interval: float = POLL_INTERVAL_SECONDS,
    post_json: Callable[[str, str, dict[str, Any], float], dict[str, Any]] | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """向百炼 `voice-enrollment` 提交参考音频并轮询至音色就绪（`status == "OK"`）。"""
    sender = post_json or _http_post_json
    url = customization_url(base_url)
    data_uri = "data:audio/wav;base64," + base64.b64encode(wav_bytes).decode("ascii")
    payload: dict[str, Any] = {
        "model": ENROLLMENT_MODEL,
        "input": {
            "action": "create_voice",
            "target_model": target_model,
            "prefix": prefix,
            "audio": data_uri,
        },
        "parameters": {
            "language_hints": ["zh"],
        },
    }
    res = sender(api_key, url, payload, timeout)
    output = res.get("output") if isinstance(res.get("output"), dict) else {}
    voice_id = str(output.get("voice_id") or output.get("voice") or "").strip()
    if not voice_id:
        raise RuntimeError("声音复刻服务没有返回音色 ID")

    deadline = time.monotonic() + max(1.0, float(poll_timeout))
    last_info: dict[str, Any] = {
        "voice_id": voice_id,
        "target_model": target_model,
        "status": str(output.get("status") or "DEPLOYING"),
        "gmt_create": str(output.get("gmt_create") or ""),
        "gmt_modified": str(output.get("gmt_modified") or ""),
    }
    while True:
        info = query_remote_voice(api_key, base_url, voice_id, timeout=timeout, post_json=sender)
        if info:
            last_info = info
        status = str(last_info.get("status") or "").upper()
        if status == "OK":
            return last_info
        if status in ("UNDEPLOYED", "FAILED", "ERROR"):
            raise RuntimeError("声音复刻未通过质量审核，请换一段清晰、无背景噪音、10～20 秒的纯人声录音重试")
        if time.monotonic() >= deadline:
            raise RuntimeError("声音复刻处理超时，请稍后在「我的声音」点击「同步云端音色」查看是否已就绪")
        sleep_fn(poll_interval)


def query_remote_voice(
    api_key: str,
    base_url: str,
    voice_id: str,
    *,
    timeout: float = 20.0,
    post_json: Callable[[str, str, dict[str, Any], float], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    sender = post_json or _http_post_json
    url = customization_url(base_url)
    payload = {
        "model": ENROLLMENT_MODEL,
        "input": {
            "action": "query_voice",
            "voice_id": _voice_id_to_remote(voice_id),
        },
    }
    res = sender(api_key, url, payload, timeout)
    output = res.get("output") if isinstance(res.get("output"), dict) else {}
    return {
        "voice_id": str(output.get("voice_id") or _voice_id_to_remote(voice_id)),
        "target_model": str(output.get("target_model") or TARGET_MODEL),
        "status": str(output.get("status") or ""),
        "gmt_create": str(output.get("gmt_create") or ""),
        "gmt_modified": str(output.get("gmt_modified") or ""),
    }


def list_remote_voices(
    api_key: str,
    base_url: str,
    *,
    target_model: str = TARGET_MODEL,
    page_size: int = 50,
    timeout: float = 20.0,
    post_json: Callable[[str, str, dict[str, Any], float], dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    sender = post_json or _http_post_json
    url = customization_url(base_url)
    out: list[dict[str, Any]] = []
    page_index = 0
    for _ in range(10):
        payload = {
            "model": ENROLLMENT_MODEL,
            "input": {
                "action": "list_voice",
                "page_index": page_index,
                "page_size": page_size,
            },
        }
        res = sender(api_key, url, payload, timeout)
        output = res.get("output") if isinstance(res.get("output"), dict) else {}
        items = output.get("voice_list") if isinstance(output.get("voice_list"), list) else []
        for item in items:
            if not isinstance(item, dict):
                continue
            vid = str(item.get("voice_id") or "").strip()
            tmodel = str(item.get("target_model") or "").strip()
            if not vid:
                continue
            if target_model and tmodel and tmodel != target_model:
                continue
            out.append({
                "voice_id": vid,
                "target_model": tmodel or target_model,
                "status": str(item.get("status") or "OK"),
                "gmt_create": str(item.get("gmt_create") or ""),
                "gmt_modified": str(item.get("gmt_modified") or ""),
            })
        total = int(output.get("total_count") or len(out))
        if len(items) < page_size or (page_index + 1) * page_size >= total:
            break
        page_index += 1
    return out


def delete_remote_voice(
    api_key: str,
    base_url: str,
    voice_id: str,
    *,
    timeout: float = 20.0,
    post_json: Callable[[str, str, dict[str, Any], float], dict[str, Any]] | None = None,
) -> None:
    sender = post_json or _http_post_json
    url = customization_url(base_url)
    payload = {
        "model": ENROLLMENT_MODEL,
        "input": {
            "action": "delete_voice",
            "voice_id": _voice_id_to_remote(voice_id),
        },
    }
    try:
        sender(api_key, url, payload, timeout)
    except TtsHttpError as e:
        msg = str(e).lower()
        if e.status == 404 or "not found" in msg or "not exist" in msg or "invalid" in msg:
            return
        raise


# ---------------------------------------------------------------- 本地音色目录管理

def _load_registry() -> list[dict[str, Any]]:
    raw = store.get_setting(SETTING_KEY)
    if not isinstance(raw, list):
        return []
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, dict):
            continue
        vid = str(item.get("id") or "").strip()
        if not vid or vid in seen:
            continue
        if not tts_qwen.is_cloned_voice(vid):
            continue
        seen.add(vid)
        remote_id = str(item.get("remoteId") or _voice_id_to_remote(vid)).strip()
        out.append({
            "id": vid,
            "remoteId": remote_id,
            "name": _clean_name(str(item.get("name") or ""), fallback=f"我的声音 ({_short_remote_tag(remote_id)})"),
            "engine": "qwen",
            "providerId": str(item.get("providerId") or ""),
            "targetModel": str(item.get("targetModel") or TARGET_MODEL),
            "status": str(item.get("status") or "OK"),
            "durationSec": float(item["durationSec"]) if item.get("durationSec") is not None else None,
            "createdAt": str(item.get("createdAt") or ""),
        })
    return out


def _save_registry(items: list[dict[str, Any]]) -> None:
    store.set_setting(SETTING_KEY, items)


def list_local(provider_id: str | None = None) -> list[dict[str, Any]]:
    """返回本地已登记的复刻音色列表（按最新创建倒序）。"""
    items = _load_registry()
    if provider_id:
        items = [x for x in items if not x.get("providerId") or x.get("providerId") == provider_id]
    return items


def voice_display_name(voice_id: str) -> str:
    """根据完整音色 ID 查老师起的中文展示名；没登记时给简短标签。"""
    target = str(voice_id or "").strip()
    for item in _load_registry():
        if item["id"] == target:
            return item["name"]
    if tts_qwen.is_cloned_voice(target):
        return f"我的声音 ({_short_remote_tag(target)})"
    return target


def _require_aliyun_tts_endpoint() -> dict[str, Any]:
    ep = providers.tts_endpoint()
    if ep.get("engine") != "qwen" or not ep.get("key") or not ep.get("url"):
        raise ValueError(
            "声音复刻目前基于阿里云百炼（千问语音 3.1），请先在「设置 → 模型服务 → 语音合成」中选择阿里云百炼并填写 API Key"
        )
    return ep


def create_cloned_voice(
    raw_bytes: bytes,
    filename: str = "",
    name: str = "",
    *,
    set_default: bool = True,
    ffmpeg: str | None = None,
    post_json: Callable[[str, str, dict[str, Any], float], dict[str, Any]] | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """一站式复刻：转码质检 → 百炼注册并等待就绪 → 写入本地目录 → 可选设为默认音色。"""
    ep = _require_aliyun_tts_endpoint()
    wav_bytes, duration = normalize_sample_audio(raw_bytes, filename, ffmpeg=ffmpeg)
    display_name = _clean_name(name, fallback="我的声音")
    prefix = make_prefix(display_name)
    remote = create_remote_voice(
        ep["key"],
        ep["url"],
        wav_bytes,
        prefix=prefix,
        target_model=TARGET_MODEL,
        post_json=post_json,
        sleep_fn=sleep_fn,
    )
    remote_id = str(remote["voice_id"])
    voice_id = _remote_to_voice_id(remote_id)
    if not tts_qwen.is_cloned_voice(voice_id):
        raise RuntimeError(f"百炼返回的音色 ID 格式异常：{remote_id}")

    entry: dict[str, Any] = {
        "id": voice_id,
        "remoteId": remote_id,
        "name": display_name,
        "engine": "qwen",
        "providerId": str(ep.get("provider") or ""),
        "targetModel": str(remote.get("target_model") or TARGET_MODEL),
        "status": str(remote.get("status") or "OK"),
        "durationSec": duration,
        "createdAt": str(remote.get("gmt_create") or time.strftime("%Y-%m-%d %H:%M:%S")),
    }
    items = [x for x in _load_registry() if x["id"] != voice_id]
    items.insert(0, entry)
    _save_registry(items)

    if set_default:
        providers.set_default_voice(voice_id)

    return {
        "voice": entry,
        "voices": items,
        "providers": providers.public_view(),
    }


def sync_remote_voices(
    *,
    post_json: Callable[[str, str, dict[str, Any], float], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """同步当前阿里云百炼工作空间中已存在的 `qwen-audio-3.1-tts-flash` 复刻音色到本地目录。"""
    ep = _require_aliyun_tts_endpoint()
    remote_list = list_remote_voices(ep["key"], ep["url"], target_model=TARGET_MODEL, post_json=post_json)
    existing = _load_registry()
    by_id = {x["id"]: x for x in existing}
    provider_id = str(ep.get("provider") or "")

    merged: list[dict[str, Any]] = []
    remote_ids: set[str] = set()
    added = 0
    for r in remote_list:
        status = str(r.get("status") or "").upper()
        if status not in ("OK", "DEPLOYING"):
            continue
        vid = _remote_to_voice_id(r["voice_id"])
        if not tts_qwen.is_cloned_voice(vid):
            continue
        remote_ids.add(vid)
        prev = by_id.get(vid)
        if prev is None:
            added += 1
        merged.append({
            "id": vid,
            "remoteId": r["voice_id"],
            "name": prev["name"] if prev else f"我的声音 ({_short_remote_tag(r['voice_id'])})",
            "engine": "qwen",
            "providerId": provider_id or (prev["providerId"] if prev else ""),
            "targetModel": str(r.get("target_model") or TARGET_MODEL),
            "status": status,
            "durationSec": prev.get("durationSec") if prev else None,
            "createdAt": str(r.get("gmt_create") or (prev["createdAt"] if prev else "")),
        })

    # 保留属于其他服务商的本地登记项；当前服务商已在云端删除的项随同步移除
    for old in existing:
        if old["id"] in remote_ids:
            continue
        if provider_id and old.get("providerId") and old["providerId"] != provider_id:
            merged.append(old)

    merged.sort(key=lambda x: str(x.get("createdAt") or ""), reverse=True)
    _save_registry(merged)

    # 若当前默认千问音色在云端已被删，自动回退到内置默认音色，避免生成音频时报音色不存在
    cur_default = providers.default_voice("qwen")
    if cur_default and tts_qwen.is_cloned_voice(cur_default) and not any(x["id"] == cur_default for x in merged):
        providers.set_default_voice(tts_qwen.DEFAULT_VOICE)

    return {
        "voices": merged,
        "added": added,
        "providers": providers.public_view(),
    }


def rename_cloned_voice(voice_id: str, name: str) -> dict[str, Any]:
    target = str(voice_id or "").strip()
    cleaned = _clean_name(name, fallback="")
    if not cleaned:
        raise ValueError("音色名称不能为空")
    items = _load_registry()
    found: dict[str, Any] | None = None
    for item in items:
        if item["id"] == target:
            item["name"] = cleaned
            found = item
            break
    if found is None:
        raise KeyError(target)
    _save_registry(items)
    return {
        "voice": found,
        "voices": items,
        "providers": providers.public_view(),
    }


def delete_cloned_voice(
    voice_id: str,
    *,
    post_json: Callable[[str, str, dict[str, Any], float], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    target = str(voice_id or "").strip()
    items = _load_registry()
    entry = next((x for x in items if x["id"] == target), None)
    if entry is None:
        raise KeyError(target)

    ep = providers.tts_endpoint()
    if ep.get("engine") == "qwen" and ep.get("key") and ep.get("url"):
        delete_remote_voice(ep["key"], ep["url"], entry["remoteId"], post_json=post_json)

    remaining = [x for x in items if x["id"] != target]
    _save_registry(remaining)

    if providers.default_voice("qwen") == target:
        providers.set_default_voice(tts_qwen.DEFAULT_VOICE)

    return {
        "deleted": True,
        "id": target,
        "voices": remaining,
        "providers": providers.public_view(),
    }
