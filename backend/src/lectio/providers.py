"""服务商配置：界面填的地址、模型、Key，生成任务从这里取。

以前的断点
----------
设置页填的服务商和 Key 只活在浏览器里，后端从头到尾只读环境变量
`DASHSCOPE_API_KEY`。老师在界面上配好一切、点「生成」，得到的是「没有 API Key」。

现在
----
- 界面把服务商的**非机密信息**（地址、模型、谁负责文本、读图、语音合成）同步过来；
- Key 单独提交一次，DPAPI 加密后入库（`secretbox`），**之后任何接口都不再返回它**，
  只返回尾号与"有没有"；
- CLI 与任务子进程调 `resolve()` 拿到本次运行该用的地址、模型和 Key。

取值优先级：**命令行参数 > 界面保存的配置 > 环境变量 > 内置默认值**。
命令行最高是为了调试时能临时换模型；环境变量垫底是为了不破坏原有的命令行用法。
"""

from __future__ import annotations

import json
import os
import struct
import time
import urllib.error
import urllib.request
import zlib
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

from . import net, secretbox, store
from .config import (
    API_KEY_ENV,
    DEFAULT_BASE_URL,
    DEFAULT_TEXT_MODEL,
    DEFAULT_VISION_MODEL,
)
from .llm import THINKING_MODES, LLMClient

SETTING_KEY = "providers"

_FIELDS = ("name", "baseUrl", "textModel", "visionModel", "ttsModel", "thinking")


#: 出题的思考设置。`inherit` = 跟随文本任务服务商的设置。
#: 老版本还存着答疑（qa）那一项，读配置时按这张表过滤掉。
TASK_THINKING_INHERIT = "inherit"
TASK_THINKING_DEFAULTS = {"exercise": TASK_THINKING_INHERIT}

#: 讲稿授课风格预设：统一拼进口播讲稿提示词的公共前缀（不影响前缀缓存命中）。
SCRIPT_STYLE_DEFAULT_PRESET = "natural"
SCRIPT_STYLE_MAX_CHARS = 1500
SCRIPT_STYLE_PRESETS: dict[str, dict[str, str]] = {
    "natural": {
        "label": "自然授课",
        "instruction": "",
    },
    "concise": {
        "label": "精炼干货",
        "instruction": "授课节奏紧凑干练，直击定义、关键参数、对比差异与结论，少用铺垫和寒暄，每句话都承载明确知识点。",
    },
    "conversational": {
        "label": "启发互动",
        "instruction": "语气更亲切轻松，像面对面给学生讲课；可适度穿插简短设问引发思考，但保持干脆精简，不堆防御性铺垫，严禁编造课件外的例子或事实。",
    },
}

#: 出题风格预设：可作为全局默认，也可在单次出题或 AI 备课助手中按需覆盖。
EXERCISE_STYLE_DEFAULT_PRESET = "standard"
EXERCISE_STYLE_MAX_CHARS = 1500
EXERCISE_STYLE_PRESETS: dict[str, dict[str, str]] = {
    "standard": {
        "label": "标准均衡",
        "instruction": "",
    },
    "practical": {
        "label": "接地气 · 偏实用",
        "instruction": (
            "命题尽量贴近日常应用、真实业务或工程微场景，表达自然接地气；"
            "少考死记硬背的纯概念定义，多考具体情境下「怎么选、怎么用、会带来什么实际效果」。"
        ),
    },
    "graduate": {
        "label": "高阶拔高 · 研究生",
        "instruction": (
            "面向研究生或高阶课程提高题目深度与区分度：侧重核心原理机制、公式/算法推导、边界条件分析、"
            "方案权衡与开放性综合应用；允许在课件知识点基础上做适度的学术深度延伸，"
            "减少浅层记忆题，适当提高「难」题比例。"
        ),
    },
    "diagnostic": {
        "label": "易错排坑 · 案例诊断",
        "instruction": (
            "聚焦学习与实践中的高频误区、边界特例、异常原因定位与易混概念辨析；"
            "多构造贴近实操的诊断与排错情境。"
        ),
    },
}


#: 批量生成任务同时运行的章节数上限（可在「设置 → 批量生成」中调整）
BATCH_CONCURRENCY_DEFAULT = 2
BATCH_CONCURRENCY_MIN = 1
BATCH_CONCURRENCY_MAX = 4

#: 服务端默认开着推理、这条流水线又用不上的服务商：新建时推理默认关。
#: DeepSeek 实测生成讲义时九成以上的输出 token 是推理，关掉以后快 9~17 倍，
#: 讲义里抄进节号的毛病也没了（backend/README「换服务商」）。只认官方地址，走中转的老师自己选
_THINKING_OFF_HOSTS = ("deepseek.com",)

#: 一次性迁移的标记，记在配置的 `migrations` 里
_MIGRATION_DEEPSEEK_OFF = "deepseek-thinking-off"


def default_thinking(base_url: str) -> str:
    """这个地址新建时推理默认用哪一档。界面上的预设（`config/providers.ts`）按同样的规则。"""
    host = (urlparse(base_url or "").hostname or "").lower()
    return "off" if any(host == h or host.endswith("." + h) for h in _THINKING_OFF_HOSTS) else "auto"


def _normalize_base_url(base_url: str) -> str:
    """规范化服务商地址：去除首尾空白和末尾斜杠；对官方云端域名（阿里云百炼 / DeepSeek）误填的 `http://` 自动升级为 `https://`。"""
    raw = str(base_url or "").strip().rstrip("/")
    if not raw:
        return ""
    try:
        parsed = urlparse(raw)
        host = (parsed.hostname or "").lower()
        port = parsed.port
    except ValueError:
        return raw
    if (
        parsed.scheme.lower() == "http"
        and host
        and port in (None, 80)
        and (any(host == h or host.endswith("." + h) for h in _ALIYUN_HOSTS) or host == _DEEPSEEK_HOST)
    ):
        return "https://" + raw[len("http://"):]
    return raw


def _is_same_or_https_upgraded_origin(prev_url: str, next_url: str) -> bool:
    """允许保留旧 Key 的条件：源站完全一致，或同主机名从默认 HTTP(80) 纯升级到 HTTPS(443)。"""
    prev = net.origin_of(prev_url)
    curr = net.origin_of(next_url)
    if prev is None or curr is None:
        return False
    if prev == curr:
        return True
    return prev[0] == "http" and prev[2] == 80 and curr[0] == "https" and curr[2] == 443 and prev[1] == curr[1]


def _normalize_settings(raw: Any) -> dict[str, Any]:
    data = dict(raw) if isinstance(raw, dict) else {}
    raw_providers = data.get("providers")
    if isinstance(raw_providers, dict):
        normalized_providers: dict[str, Any] = {}
        for pid, item in raw_providers.items():
            if isinstance(item, dict) and item.get("baseUrl"):
                fixed_url = _normalize_base_url(str(item.get("baseUrl") or ""))
                normalized_providers[pid] = {**item, "baseUrl": fixed_url} if fixed_url != item.get("baseUrl") else item
            else:
                normalized_providers[pid] = item
        data["providers"] = normalized_providers
    else:
        data["providers"] = {}
    data.setdefault("roles", {"text": "", "vision": ""})
    data["roles"].setdefault("tts", "")         # 语音合成：2026-11-17 加的，老数据里没有
    saved = data.get("taskThinking") if isinstance(data.get("taskThinking"), dict) else {}
    data["taskThinking"] = {**TASK_THINKING_DEFAULTS,
                            **{k: v for k, v in saved.items() if k in TASK_THINKING_DEFAULTS}}
    return data


def _load() -> dict[str, Any]:
    data = _normalize_settings(store.get_setting(SETTING_KEY))
    _migrate_deepseek_thinking(data)
    return data


def _migrate_deepseek_thinking(data: dict[str, Any]) -> None:
    """老版本新建 DeepSeek 时推理一律是 auto，等于交给服务端，而服务端默认开着。升级后改成关闭。

    只做一次：之后老师在界面上明确选回「服务端默认」，不再动它（`sync` 写入时会带上标记）。
    没有要改的就不写库：读配置的地方很多，不该每次都写。
    """
    done = data.get("migrations") if isinstance(data.get("migrations"), list) else []
    if _MIGRATION_DEEPSEEK_OFF in done:
        return
    stale = [item for item in data["providers"].values()
             if (item.get("thinking") or "auto") == "auto" and default_thinking(item.get("baseUrl", "")) == "off"]
    if not stale:
        return
    for item in stale:
        item["thinking"] = "off"
    data["migrations"] = [*done, _MIGRATION_DEEPSEEK_OFF]
    store.set_setting(SETTING_KEY, data)


def set_task_thinking(values: dict[str, Any]) -> dict[str, Any]:
    """保存出题的思考设置。只改传进来的那几项。"""
    data = _load()
    for task, mode in values.items():
        mode = str(mode or "").strip().lower()
        if task not in TASK_THINKING_DEFAULTS:
            raise ValueError(f"没有这个任务：{task}")
        if mode != TASK_THINKING_INHERIT and mode not in THINKING_MODES:
            raise ValueError(f"thinking 只能是 {TASK_THINKING_INHERIT} / {' / '.join(THINKING_MODES)}")
        data["taskThinking"][task] = mode
    store.set_setting(SETTING_KEY, data)
    return public_view()


def task_thinking(task: str, provider_default: str) -> str:
    """这个任务实际用哪一档思考。"""
    mode = _load()["taskThinking"].get(task, TASK_THINKING_INHERIT)
    return provider_default if mode == TASK_THINKING_INHERIT else mode


def _valid_engine_voice(engine: str, voice: str) -> bool:
    """校验音色是否属于指定语音合成引擎。"""
    from . import tts, tts_openai, tts_qwen

    if engine == "qwen":
        return tts_qwen.is_qwen_voice(voice)
    if engine == "deepseek":
        return voice.lower() in tts.DEEPSEEK_VOICES
    if engine == "openai":
        return tts_openai.is_openai_voice(voice)
    if engine == "edge":
        return bool(tts._EDGE_VOICE_RE.match(voice))
    return False


def _openai_default_voice(data: dict[str, Any]) -> str:
    """未显式保存通用语音默认音色时，按当前生效的 OpenAI 兼容语音服务商推导开箱可用音色。"""
    from . import tts, tts_openai

    items = data.get("providers") if isinstance(data.get("providers"), dict) else {}
    roles = data.get("roles") if isinstance(data.get("roles"), dict) else {}
    pid = str(roles.get("tts") or "")
    target = items.get(pid) if pid and pid != EDGE_PROVIDER_ID else None
    if isinstance(target, dict):
        base = str(target.get("baseUrl") or "")
        tts_model = str(target.get("ttsModel") or "").strip()
        if tts_engine_of(base, tts_model) == "openai":
            return tts_openai.default_voice_for(base, tts_model)
    for other in items.values():
        if not isinstance(other, dict):
            continue
        base = str(other.get("baseUrl") or "")
        tts_model = str(other.get("ttsModel") or "").strip()
        if tts_engine_of(base, tts_model) == "openai" and _key_of(other):
            return tts_openai.default_voice_for(base, tts_model)
    return tts.ENGINE_DEFAULT_VOICE["openai"]


def _default_voices(data: dict[str, Any]) -> dict[str, str]:
    """按语音合成引擎返回默认音色；未保存或失效时回退内置默认值（通用兼容引擎按服务商自动推导）。"""
    from . import tts

    saved = data.get("defaultVoices") if isinstance(data.get("defaultVoices"), dict) else {}
    out = dict(tts.ENGINE_DEFAULT_VOICE)
    out["openai"] = _openai_default_voice(data)
    for engine in out:
        raw = str(saved.get(engine) or "").strip()
        if raw and _valid_engine_voice(engine, raw):
            out[engine] = raw.lower() if engine == "deepseek" else raw
    return out


def default_voice(engine: str) -> str:
    """返回指定语音合成引擎的默认音色。"""
    eng = str(engine or "").strip().lower()
    if not eng:
        return ""
    return _default_voices(_load()).get(eng, "")


def set_default_voice(voice: str) -> dict[str, Any]:
    """保存默认音色（按语音合成引擎分别保存，切回另一家时各自保留）。"""
    from . import tts, tts_openai, tts_qwen

    raw = str(voice or "").strip()
    if not raw:
        raise ValueError("音色不能为空")
    engine = tts.engine_of(raw)
    if engine == "qwen":
        if not tts_qwen.is_qwen_voice(raw):
            raise ValueError(f"不支持的千问音色：{raw}")
        normalized = raw
    elif engine == "deepseek":
        normalized = raw.lower()
    elif engine == "openai":
        if not tts_openai.is_openai_voice(raw):
            raise ValueError(f"不支持的通用语音音色：{raw}")
        normalized = raw
    elif engine == "edge" and tts._EDGE_VOICE_RE.match(raw):
        normalized = raw
    else:
        raise ValueError(f"不支持设为默认音色：{raw}")
    data = _load()
    saved = data.get("defaultVoices") if isinstance(data.get("defaultVoices"), dict) else {}
    voices = {k: str(v).strip() for k, v in saved.items() if isinstance(k, str) and str(v or "").strip()}
    voices[engine] = normalized
    data["defaultVoices"] = voices
    store.set_setting(SETTING_KEY, data)
    return public_view()


def _script_style(data: dict[str, Any]) -> dict[str, str]:
    """读取讲稿风格与统一自定义提示词设置。"""
    saved = data.get("scriptStyle") if isinstance(data.get("scriptStyle"), dict) else {}
    preset = str(saved.get("preset") or SCRIPT_STYLE_DEFAULT_PRESET).strip().lower()
    if preset not in SCRIPT_STYLE_PRESETS:
        preset = SCRIPT_STYLE_DEFAULT_PRESET
    custom = str(saved.get("customPrompt") or "").strip()[:SCRIPT_STYLE_MAX_CHARS]
    return {"preset": preset, "customPrompt": custom}


def script_style() -> dict[str, str]:
    """返回当前保存的讲稿风格配置：`{"preset", "customPrompt"}`。"""
    return _script_style(_load())


def script_style_block() -> str:
    """拼出供讲稿提示词使用的统一风格说明；默认风格且无自定义内容时返回空串。"""
    cfg = script_style()
    parts: list[str] = []
    preset_text = SCRIPT_STYLE_PRESETS.get(cfg["preset"], {}).get("instruction", "").strip()
    if preset_text:
        parts.append(preset_text)
    if cfg["customPrompt"]:
        parts.append(cfg["customPrompt"])
    return "\n".join(parts)


def set_script_style(preset: str = SCRIPT_STYLE_DEFAULT_PRESET, custom_prompt: str = "") -> dict[str, Any]:
    """保存讲稿风格预设与统一自定义提示词。"""
    p = str(preset or SCRIPT_STYLE_DEFAULT_PRESET).strip().lower()
    if p not in SCRIPT_STYLE_PRESETS:
        raise ValueError(f"preset 只能是 {' / '.join(SCRIPT_STYLE_PRESETS)}")
    custom = str(custom_prompt or "").strip()
    if len(custom) > SCRIPT_STYLE_MAX_CHARS:
        raise ValueError(f"自定义提示词最多 {SCRIPT_STYLE_MAX_CHARS} 字")
    data = _load()
    data["scriptStyle"] = {"preset": p, "customPrompt": custom}
    store.set_setting(SETTING_KEY, data)
    return public_view()


def _exercise_style(data: dict[str, Any]) -> dict[str, str]:
    """读取默认出题风格与教师自定义命题要求。"""
    saved = data.get("exerciseStyle") if isinstance(data.get("exerciseStyle"), dict) else {}
    preset = str(saved.get("preset") or EXERCISE_STYLE_DEFAULT_PRESET).strip().lower()
    if preset not in EXERCISE_STYLE_PRESETS:
        preset = EXERCISE_STYLE_DEFAULT_PRESET
    custom = str(saved.get("customPrompt") or "").strip()[:EXERCISE_STYLE_MAX_CHARS]
    return {"preset": preset, "customPrompt": custom}


def exercise_style() -> dict[str, str]:
    """返回当前保存的默认出题风格配置：`{"preset", "customPrompt"}`。"""
    return _exercise_style(_load())


def exercise_style_block(
    preset: str | None = None,
    custom_prompt: str | None = None,
) -> str:
    """拼出供出题提示词使用的风格与教师要求；未传参时回退到全局默认配置。"""
    saved = exercise_style()
    use_preset = saved["preset"] if preset is None else str(preset or EXERCISE_STYLE_DEFAULT_PRESET).strip().lower()
    if use_preset not in EXERCISE_STYLE_PRESETS:
        raise ValueError(f"stylePreset 只能是 {' / '.join(EXERCISE_STYLE_PRESETS)}")
    use_custom = saved["customPrompt"] if custom_prompt is None else str(custom_prompt or "").strip()
    if len(use_custom) > EXERCISE_STYLE_MAX_CHARS:
        raise ValueError(f"自定义命题要求最多 {EXERCISE_STYLE_MAX_CHARS} 字")
    parts: list[str] = []
    preset_text = EXERCISE_STYLE_PRESETS.get(use_preset, {}).get("instruction", "").strip()
    if preset_text:
        parts.append(preset_text)
    if use_custom:
        if not preset_text or (use_custom != preset_text and preset_text not in use_custom):
            parts.append(use_custom)
        elif preset_text and use_custom != preset_text:
            parts = [use_custom]
    return "\n".join(parts)


def set_exercise_style(
    preset: str = EXERCISE_STYLE_DEFAULT_PRESET,
    custom_prompt: str = "",
) -> dict[str, Any]:
    """保存默认出题风格预设与教师自定义命题要求。"""
    p = str(preset or EXERCISE_STYLE_DEFAULT_PRESET).strip().lower()
    if p not in EXERCISE_STYLE_PRESETS:
        raise ValueError(f"preset 只能是 {' / '.join(EXERCISE_STYLE_PRESETS)}")
    custom = str(custom_prompt or "").strip()
    if len(custom) > EXERCISE_STYLE_MAX_CHARS:
        raise ValueError(f"自定义命题要求最多 {EXERCISE_STYLE_MAX_CHARS} 字")
    data = _load()
    data["exerciseStyle"] = {"preset": p, "customPrompt": custom}
    store.set_setting(SETTING_KEY, data)
    return public_view()


def _batch_concurrency(data: dict[str, Any]) -> int:
    raw = data.get("batchConcurrency", BATCH_CONCURRENCY_DEFAULT)
    if isinstance(raw, bool):
        return BATCH_CONCURRENCY_DEFAULT
    try:
        val = int(raw)
    except (TypeError, ValueError):
        return BATCH_CONCURRENCY_DEFAULT
    return max(BATCH_CONCURRENCY_MIN, min(BATCH_CONCURRENCY_MAX, val))


def batch_concurrency() -> int:
    """返回当前保存的批量生成并发章数（1～4，默认 2）。"""
    return _batch_concurrency(_load())


def set_batch_concurrency(concurrency: int) -> dict[str, Any]:
    """保存批量生成并发章数（1～4）。"""
    if isinstance(concurrency, bool) or not isinstance(concurrency, int):
        raise ValueError(f"并发章数只能设为 {BATCH_CONCURRENCY_MIN}～{BATCH_CONCURRENCY_MAX} 的整数")
    if not (BATCH_CONCURRENCY_MIN <= concurrency <= BATCH_CONCURRENCY_MAX):
        raise ValueError(f"并发章数只能设为 {BATCH_CONCURRENCY_MIN}～{BATCH_CONCURRENCY_MAX}")
    data = _load()
    data["batchConcurrency"] = concurrency
    store.set_setting(SETTING_KEY, data)
    return public_view()


def set_setup_done(done: bool = True) -> dict[str, Any]:
    """记录当前数据目录是否已完成或跳过初始设置（随数据目录的 agent.db 走，不受 WebView2 缓存残留影响）。"""
    data = _load()
    data["setupDone"] = bool(done)
    store.set_setting(SETTING_KEY, data)
    return public_view()


def public_view() -> dict[str, Any]:
    """给界面看的版本：**没有 Key，也没有密文**，只有尾号和"有没有"。"""
    from . import voice_clone

    data = _load()
    return {
        "providers": [
            {
                "id": pid,
                **{f: item.get(f, "") for f in _FIELDS},
                "hasKey": bool(item.get("keyCipher")),
                "keyTail": item.get("keyTail", ""),
            }
            for pid, item in data["providers"].items()
        ],
        "roles": data["roles"],
        "taskThinking": data["taskThinking"],
        "defaultVoices": _default_voices(data),
        "clonedVoices": voice_clone.list_local(),
        "scriptStyle": _script_style(data),
        "exerciseStyle": _exercise_style(data),
        "batchConcurrency": _batch_concurrency(data),
        "setupDone": bool(data.get("setupDone")),
        "secretStore": secretbox.storage_backend() if secretbox.available() else "unavailable",
        "envKeyPresent": bool(os.environ.get(API_KEY_ENV)),
    }


def sync(providers: list[dict[str, Any]], roles: dict[str, str] | None = None) -> dict[str, Any]:
    """用界面上的服务商列表覆盖非机密字段。

    - 列表里没有的服务商会被删掉，**连同它的 Key**（老师在界面上删了就是删了）；
    - 已有服务商仅在 `baseUrl` 源站（scheme/host/port）未变化时保留原 Key；
      一旦修改了服务商源站，立即清空已保存的 `keyCipher`/`keyTail`，防止改址窃取密文 Key。
    """
    validated_items: list[tuple[str, str, str, dict[str, Any]]] = []
    for item in providers:
        pid = str(item.get("id") or "").strip()
        if not pid:
            continue
        base_url = _normalize_base_url(str(item.get("baseUrl") or ""))
        if base_url:
            net.validate_http_url(base_url)
        # 没传就按地址补默认值（DeepSeek 关）；传了 auto 是老师明确选的「服务端默认」，照存
        thinking = str(item.get("thinking") or default_thinking(base_url)).strip().lower()
        if thinking not in THINKING_MODES:
            raise ValueError(f"thinking 只能是 {' / '.join(THINKING_MODES)}")
        validated_items.append((pid, base_url, thinking, item))

    def _apply(raw_current: Any) -> dict[str, Any]:
        data = _normalize_settings(raw_current)
        old = data["providers"]
        new: dict[str, Any] = {}
        for pid, base_url, thinking, item in validated_items:
            prev = old.get(pid) or {}
            prev_url = str(prev.get("baseUrl") or "").strip().rstrip("/")
            same_origin = (not prev_url and not base_url) or (
                bool(prev_url) and bool(base_url) and _is_same_or_https_upgraded_origin(prev_url, base_url)
            )
            kept = (
                {k: v for k, v in prev.items() if k in ("keyCipher", "keyTail")}
                if same_origin
                else {}
            )
            new[pid] = {
                "name": str(item.get("name") or "").strip()[:80],
                "baseUrl": base_url,
                "textModel": str(item.get("textModel") or "").strip(),
                "visionModel": str(item.get("visionModel") or "").strip(),
                "ttsModel": str(item.get("ttsModel") or "").strip(),
                "thinking": thinking,
                **kept,
            }
        data["providers"] = new
        done = data.get("migrations") if isinstance(data.get("migrations"), list) else []
        if _MIGRATION_DEEPSEEK_OFF not in done:
            data["migrations"] = [*done, _MIGRATION_DEEPSEEK_OFF]
        if roles is not None:
            data["roles"] = {
                "text": str(roles.get("text") or ""),
                "vision": str(roles.get("vision") or ""),
                # 老界面不传 tts：沿用原来的，别清掉
                "tts": str((roles.get("tts") if "tts" in roles else data["roles"].get("tts")) or ""),
            }
        return data

    store.update_setting(SETTING_KEY, _apply)
    return public_view()


def set_key(provider_id: str, api_key: str) -> dict[str, Any]:
    """存（或清掉）一家服务商的 Key。空串 = 清掉。"""
    value = (api_key or "").strip()
    if value and secretbox.is_ciphertext(value):
        raise ValueError("收到的是密文，不是 Key")
    cipher = secretbox.protect(value) if value else ""
    key_tail = secretbox.tail(value) if value else ""

    def _apply(raw_current: Any) -> dict[str, Any]:
        data = _normalize_settings(raw_current)
        item = data["providers"].get(provider_id)
        if item is None:
            raise KeyError(provider_id)
        if not value:
            item.pop("keyCipher", None)
            item.pop("keyTail", None)
        else:
            item["keyCipher"] = cipher
            item["keyTail"] = key_tail
        return data

    store.update_setting(SETTING_KEY, _apply)
    return public_view()


def _key_of(item: dict[str, Any] | None) -> str:
    if not item or not item.get("keyCipher"):
        return ""
    try:
        return secretbox.unprotect(item["keyCipher"])
    except Exception:
        # 解不开（换了 Windows 用户 / 库是从别的电脑拷来的）当作没配，让上层给出"去填 Key"的提示
        return ""


#: 阿里云百炼的域名：公共地址、国际站，和工作空间专属地址（`ws-….cn-beijing.maas.aliyuncs.com`）。
#: 和前端 `lib/voices.ts` 的 `ALIYUN_HOSTS` 同步。
_ALIYUN_HOSTS = ("dashscope.aliyuncs.com", "dashscope-intl.aliyuncs.com", "maas.aliyuncs.com")
_DEEPSEEK_HOST = "api.deepseek.com"

#: 内置免费微软语音合成的角色 ID（存于 `roles.tts`，不需要 API Key）
EDGE_PROVIDER_ID = "builtin:edge"

#: 语音合成引擎 → 界面上的名字（报错里用）
TTS_ENGINE_NAMES = {
    "qwen": "千问语音合成",
    "deepseek": "DeepSeek 语音合成",
    "openai": "OpenAI 兼容语音合成",
    "edge": "微软免费语音（edge-tts）",
}


def tts_engine_of(base_url: str, tts_model: str = "") -> str:
    """这家服务商能做哪种语音合成：
    - 阿里云百炼 → `qwen`
    - DeepSeek → `deepseek`
    - 其他有效地址若配置了 `tts_model`（如智谱 `glm-tts`、OpenAI `tts-1`、硅基流动、自建中转网关）→ `openai`（`/audio/speech`）
    - 其余未配置语音模型时 → 空串。
    """
    parsed = urlparse(_normalize_base_url(base_url))
    host = (parsed.hostname or "").lower()
    if parsed.scheme not in ("http", "https") or not host:
        return ""
    if any(host == h or host.endswith("." + h) for h in _ALIYUN_HOSTS):
        return "qwen" if parsed.scheme == "https" else ""
    if host == _DEEPSEEK_HOST:
        return "deepseek" if parsed.scheme == "https" else ""
    if str(tts_model or "").strip():
        return "openai"
    return ""


def _tts_url(engine: str, base_url: str) -> str:
    """语音合成接口地址。千问：服务商填的是 OpenAI 兼容地址（`<域名>/compatible-mode/v1`），语音合成走同一个域名下的
    原生接口，只取域名（工作空间专属地址的 Key 只在自己的域名下能用，不能换成公共地址）。DeepSeek 地址固定。
    通用 OpenAI 兼容引擎走 `<baseUrl>/audio/speech`。"""
    if engine == "qwen":
        from .tts_qwen import QWEN_TTS_PATH
        parsed = urlparse(_normalize_base_url(base_url))
        return f"{parsed.scheme}://{parsed.netloc}{QWEN_TTS_PATH}"
    if engine == "deepseek":
        from .tts_deepseek import DEEPSEEK_TTS_URL
        return DEEPSEEK_TTS_URL
    if engine == "openai":
        from .tts_openai import speech_url
        return speech_url(base_url)
    return ""


def tts_endpoint() -> dict[str, Any]:
    """语音合成用哪家：`{engine, key, url, model, provider, name, assigned}`。

    以「模型分配」里的「语音合成」为准（`roles.tts`，老师在设置和初始设置里选的）：选了就只认它，
    哪怕它没填 Key 或者未配置语音模型，也如实返回，由 `tts_problem` 说清楚，不偷偷换成别家。
    没选过才按以前的规矩找：依次找填了 Key 的阿里云百炼、DeepSeek、已配语音模型的兼容服务商，
    再看环境变量 `DASHSCOPE_API_KEY` / `DEEPSEEK_API_KEY`。都没有时 `engine` 是空串。
    """
    data = _load()
    items = data["providers"]
    pid = str(data["roles"].get("tts") or "")
    if pid == EDGE_PROVIDER_ID:
        return {"engine": "edge", "key": "", "url": "", "model": "", "provider": EDGE_PROVIDER_ID,
                "name": TTS_ENGINE_NAMES["edge"], "assigned": True}
    item = items.get(pid) if pid else None
    if item is not None:
        base = str(item.get("baseUrl") or "")
        tts_model = str(item.get("ttsModel") or "").strip()
        engine = tts_engine_of(base, tts_model)
        return {"engine": engine, "key": _key_of(item) if engine else "", "url": _tts_url(engine, base),
                "model": tts_model if engine == "openai" else "",
                "provider": pid, "name": str(item.get("name") or pid), "assigned": True}
    for engine in ("qwen", "deepseek", "openai"):
        for other_id, other in items.items():
            base = str(other.get("baseUrl") or "")
            tts_model = str(other.get("ttsModel") or "").strip()
            key = _key_of(other) if tts_engine_of(base, tts_model) == engine else ""
            if key:
                return {"engine": engine, "key": key, "url": _tts_url(engine, base),
                        "model": tts_model if engine == "openai" else "",
                        "provider": other_id, "name": str(other.get("name") or other_id), "assigned": False}
    for engine, env, base in (("qwen", API_KEY_ENV, "https://dashscope.aliyuncs.com/compatible-mode/v1"),
                              ("deepseek", "DEEPSEEK_API_KEY", "https://api.deepseek.com/v1")):
        key = os.environ.get(env, "").strip()
        if key:
            return {"engine": engine, "key": key, "url": _tts_url(engine, base), "model": "", "provider": "",
                    "name": f"环境变量 {env}", "assigned": False}
    return {"engine": "", "key": "", "url": "", "model": "", "provider": "", "name": "", "assigned": False}


def tts_problem(endpoint: dict[str, Any], voice_engine: str) -> str:
    """要用 `voice_engine`（`qwen` / `deepseek` / `openai` / `edge`）的音色合成，`tts_endpoint()` 给的这家行不行。行返回空串，不行返回给老师看的原因。"""
    where = "「设置 → 模型服务 → 语音合成」"
    ep_engine = str(endpoint.get("engine") or "")
    if not ep_engine:
        if endpoint.get("assigned"):
            return (f"「{endpoint.get('name')}」做不了语音合成：可先在该服务商填写语音模型（兼容 /audio/speech），"
                    f"或在{where}里切换阿里云百炼、DeepSeek 或免费的 edge-tts")
        return f"语音合成还没配好：在{where}里选阿里云百炼、DeepSeek、已配语音模型的兼容服务商，或免 Key 的 edge-tts"
    if ep_engine == "edge":
        if voice_engine and voice_engine != "edge":
            voice_name = TTS_ENGINE_NAMES.get(voice_engine, voice_engine)
            return (f"选的音色属于{voice_name}，当前语音合成使用的是「{TTS_ENGINE_NAMES['edge']}」："
                    f"换一个 edge-tts 音色，或在{where}里改配对应服务商")
        return ""
    if not endpoint.get("key"):
        return f"语音合成分配的是「{endpoint.get('name')}」，它还没填 Key：在{where}里给它填上"
    if ep_engine == "openai" and not str(endpoint.get("model") or "").strip():
        return f"语音合成分配的是「{endpoint.get('name')}」，尚未填写语音模型名称：在{where}里填上后重试"
    if voice_engine and voice_engine != ep_engine:
        voice_name = TTS_ENGINE_NAMES.get(voice_engine, voice_engine)
        return (f"选的音色属于{voice_name}，语音合成分配的是「{endpoint.get('name')}」"
                f"（{TTS_ENGINE_NAMES[ep_engine]}）：换一个它的音色，或者在{where}里切换服务商")
    return ""


#: 连通测试让语音合成念的两个字
TTS_PROBE_TEXT = "收到"


def _make_probe_png(size: int = 64) -> bytes:
    """构造极小的纯白 RGB PNG（64×64 满足千问 VL 等接口对最小边长 ≥ 28px 的限制），用于真实探测视觉模型。"""
    def chunk(tag: bytes, payload: bytes) -> bytes:
        body = tag + payload
        return struct.pack(">I", len(payload)) + body + struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0)
    raw = b"".join(b"\x00" + (b"\xff\xff\xff" * size) for _ in range(size))
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"")


_VISION_PROBE_PNG = _make_probe_png(64)

_TEST_SCOPES = ("all", "llm", "text", "vision", "tts")


def test(provider_id: str, timeout: int = 30, scope: str = "all") -> dict[str, Any]:
    """用已存的 Key 对这家服务商**真发一次**最小请求。

    `scope` 控制测试范围：
    - `"all"`（默认）：按原有行为测文本 + 视觉 + 语音（如支持），`ok` 依据当前 `roles` 判定；
    - `"llm"`：仅测文本模型 + 视觉模型（如有填写），绝不测语音合成；
    - `"text"`：仅测文本模型；
    - `"vision"`：仅测视觉模型；
    - `"tts"`：仅测语音合成，绝不测文本/视觉模型。

    返回 `{ok, model, seconds, error, text, vision, tts, roles, scope}`。`text`、`vision`、`tts` 是各自的结果
    `{ok, seconds, error, reason}`（`reason` 是给界面用的短原因），没测的那一路是 `None`。
    不抛网络异常：通不通都是一个要显示给老师的结果。
    """
    scope = (scope or "all").strip().lower()
    if scope not in _TEST_SCOPES:
        raise ValueError(f"不支持的测试范围：{scope}")

    data = _load()
    item = data["providers"].get(provider_id)
    if item is None:
        raise KeyError(provider_id)
    key = _key_of(item)
    text_model = str(item.get("textModel") or "").strip()
    vision_model = str(item.get("visionModel") or "").strip()
    model = text_model or vision_model
    base = str(item.get("baseUrl") or "")
    tts_model = str(item.get("ttsModel") or "").strip()
    engine = tts_engine_of(base, tts_model)
    roles = [role for role in ("text", "vision", "tts") if data["roles"].get(role) == provider_id]

    def failed(error: str) -> dict[str, Any]:
        return {"ok": False, "model": model, "seconds": 0, "error": error,
                "text": None, "vision": None, "tts": None, "roles": roles, "scope": scope}

    if not key:
        return failed("还没有填 Key")

    if scope == "tts":
        if not base:
            return failed("地址还没填")
        if not engine:
            return failed("该服务商不支持语音合成，请先填写兼容 /audio/speech 的语音模型")
        speech = _test_tts(engine, key, base, timeout, model=tts_model)
        ok = bool(speech["ok"])
        return {
            "ok": ok,
            "model": tts_model or engine,
            "seconds": speech["seconds"],
            "error": "" if ok else speech["error"],
            "text": None,
            "vision": None,
            "tts": speech,
            "roles": roles,
            "scope": scope,
        }

    if scope == "text":
        if not base or not model:
            return failed("地址或模型名还没填")
        text = _test_text(item, key, model, timeout)
        ok = bool(text["ok"])
        return {
            "ok": ok,
            "model": model,
            "seconds": text["seconds"],
            "error": "" if ok else text["error"],
            "text": text,
            "vision": None,
            "tts": None,
            "roles": roles,
            "scope": scope,
        }

    if scope == "vision":
        if not base:
            return failed("地址还没填")
        if not vision_model:
            return failed("视觉模型名还没填")
        vision = _test_vision(item, key, vision_model, timeout)
        ok = bool(vision["ok"])
        return {
            "ok": ok,
            "model": vision_model,
            "seconds": vision["seconds"],
            "error": "" if ok else vision["error"],
            "text": None,
            "vision": vision,
            "tts": None,
            "roles": roles,
            "scope": scope,
        }

    if scope == "llm":
        if not base or not model:
            return failed("地址或模型名还没填")
        text = _test_text(item, key, model, timeout) if model else None
        vision = _test_vision(item, key, vision_model, timeout) if vision_model else None
        need_text = bool(text)
        need_vision = bool(vision)
        ok = (not need_text or bool(text and text["ok"])) and (not need_vision or bool(vision and vision["ok"]))
        named = (("文本模型", text, need_text), ("视觉模型", vision, need_vision))
        bad = [(name, part) for name, part, need in named if part and not part["ok"] and need]
        tested_count = sum(1 for part in (text, vision) if part is not None)
        if ok or not bad:
            error = ""
        elif tested_count <= 1:
            error = bad[0][1]["error"]
        else:
            error = "；".join(f"{name}：{part['error']}" for name, part in bad)
        lead = next((part for part in (text, vision) if part and part["ok"]), None) or text or vision
        return {
            "ok": ok,
            "model": model,
            "seconds": lead["seconds"] if lead else 0,
            "error": error,
            "text": text,
            "vision": vision,
            "tts": None,
            "roles": roles,
            "scope": scope,
        }

    need_text = "text" in roles or ("vision" in roles and not vision_model)
    need_vision = "vision" in roles and bool(vision_model)
    need_tts = "tts" in roles and bool(engine)
    if not base or not (model or engine) or ((need_text or need_vision) and not model):
        return failed("地址或模型名还没填")

    text = _test_text(item, key, model, timeout) if model else None
    vision = _test_vision(item, key, vision_model, timeout) if vision_model else None
    speech = _test_tts(engine, key, base, timeout, model=tts_model) if engine else None
    if need_text or need_vision or need_tts:
        ok = (
            (not need_text or bool(text and text["ok"]))
            and (not need_vision or bool(vision and vision["ok"]))
            and (not need_tts or bool(speech and speech["ok"]))
        )
    else:
        ok = any(part and part["ok"] for part in (text, vision, speech))

    named = (
        ("文本模型", text, need_text),
        ("视觉模型", vision, need_vision),
        ("语音合成", speech, need_tts),
    )
    bad = [(name, part) for name, part, need in named
           if part and not part["ok"] and (need or not (need_text or need_vision or need_tts))]
    tested_count = sum(1 for part in (text, vision, speech) if part is not None)
    if ok or not bad:
        error = ""
    elif tested_count <= 1:
        error = bad[0][1]["error"]
    else:
        error = "；".join(f"{name}：{part['error']}" for name, part in bad)
    lead = next((part for part in (text, vision, speech) if part and part["ok"]), None) or text or vision or speech
    return {"ok": ok, "model": model, "seconds": lead["seconds"] if lead else 0, "error": error,
            "text": text, "vision": vision, "tts": speech, "roles": roles, "scope": scope}


def _part(ok: bool, t0: float, message: str = "") -> dict[str, Any]:
    return {"ok": ok, "seconds": round(time.time() - t0, 2),
            "error": "" if ok else _plain_error(message), "reason": "" if ok else _short_reason(message)}


def _test_text(item: dict[str, Any], key: str, model: str, timeout: int) -> dict[str, Any]:
    def record(call: dict[str, Any]) -> None:
        store.record_call({**call, "stage": "provider_test"}, run_id="settings-test")

    client = LLMClient(key, item["baseUrl"], timeout=timeout, max_retries=1,
                       thinking=item.get("thinking") or "auto", recorder=record)
    t0 = time.time()
    try:
        client.chat_text(model, "只回复两个字：收到", temperature=0, max_tokens=64)
        return _part(True, t0)
    except Exception as e:
        return _part(False, t0, str(e))


def _test_vision(item: dict[str, Any], key: str, model: str, timeout: int) -> dict[str, Any]:
    """用 16×16 极小探针图真实探测视觉模型能否接收 image_url 并返回文本。"""
    def record(call: dict[str, Any]) -> None:
        store.record_call({**call, "stage": "provider_test"}, run_id="settings-test")

    client = LLMClient(key, item["baseUrl"], timeout=timeout, max_retries=1,
                       thinking=item.get("thinking") or "auto", recorder=record)
    t0 = time.time()
    try:
        client.chat_with_image(model, "只回复两个字：收到", _VISION_PROBE_PNG, temperature=0, max_tokens=64)
        return _part(True, t0)
    except Exception as e:
        return _part(False, t0, str(e))


def _test_tts(engine: str, key: str, base_url: str, timeout: int, model: str = "") -> dict[str, Any]:
    """合成两个字，只看接口给不给音频：不转码（不需要 ffmpeg）、不重试、不进试听缓存。"""
    from . import tts, tts_deepseek, tts_openai, tts_qwen

    url = _tts_url(engine, base_url)
    t0 = time.time()
    usage: Any = 0
    if engine == "openai":
        chosen_model = (model or "").strip() or tts_openai.DEFAULT_MODEL
        voice = tts_openai.default_voice_for(base_url, chosen_model)
        try:
            audio = tts_openai._post(key, url, TTS_PROBE_TEXT, voice, float(timeout), model=chosen_model)
            if not audio:
                raise RuntimeError("语音服务没有返回音频")
            result = _part(True, t0)
        except Exception as e:
            result = _part(False, t0, str(e))
        call = tts_openai._record(TTS_PROBE_TEXT, result["ok"], result["seconds"], result["error"], usage, model=chosen_model)
        store.record_call({**call, "stage": "provider_test"}, run_id="settings-test")
        return result

    module = tts_qwen if engine == "qwen" else tts_deepseek
    voice = tts.ENGINE_DEFAULT_VOICE[engine]
    try:
        got = module._post(key, url, TTS_PROBE_TEXT, voice, float(timeout))
        if isinstance(got, tuple):
            audio = got[0]
            usage = got[1] if len(got) > 1 else 0
        else:
            audio = got
        if not audio:
            raise RuntimeError("语音服务没有返回音频")
        result = _part(True, t0)
    except Exception as e:
        result = _part(False, t0, str(e))
    call = module._record(TTS_PROBE_TEXT, result["ok"], result["seconds"], result["error"], usage)
    store.record_call({**call, "stage": "provider_test"}, run_id="settings-test")
    return result


def list_models(provider_id: str, timeout: int = 15) -> dict[str, Any]:
    """用已存的 Key 向 OpenAI 兼容服务商 `GET <baseUrl>/models` 拉取该 Key 下全部可用模型。

    不抛网络异常：返回 `{ok, models, count, error}`。
    """
    data = _load()
    item = data["providers"].get(provider_id)
    if item is None:
        raise KeyError(provider_id)
    key = _key_of(item)
    base = str(item.get("baseUrl") or "").strip().rstrip("/")

    def failed(error: str) -> dict[str, Any]:
        return {"ok": False, "models": [], "count": 0, "error": error}

    if not key:
        return failed("还没有填 API Key")
    if not base:
        return failed("Base URL 还没填")
    parsed = urlparse(base)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return failed("Base URL 格式不正确")

    url = f"{base}/models"
    req = urllib.request.Request(
        url,
        method="GET",
        headers={
            "Authorization": f"Bearer {key}",
            "Accept": "application/json",
            "User-Agent": "Lectio/0.2",
        },
    )
    try:
        with net.safe_urlopen(req, timeout=timeout) as resp:
            raw = net.read_limited(resp, net.DEFAULT_MAX_JSON_BYTES, "模型列表响应").decode("utf-8", "replace")
        payload = json.loads(raw)
    except urllib.error.HTTPError as e:
        detail = net.read_error_body(e)[:240].decode("utf-8", "ignore").strip()
        return failed(_plain_error(f"HTTP {e.code} {detail}".strip()))
    except Exception as e:
        return failed(_plain_error(str(e)))

    entries: Any = None
    if isinstance(payload, dict):
        entries = payload.get("data") if isinstance(payload.get("data"), list) else payload.get("models")
    elif isinstance(payload, list):
        entries = payload
    if not isinstance(entries, list):
        return failed("服务商返回的模型列表格式无法识别")

    seen: set[str] = set()
    models: list[str] = []
    for entry in entries:
        mid = ""
        if isinstance(entry, str):
            mid = entry.strip()
        elif isinstance(entry, dict):
            mid = str(entry.get("id") or entry.get("model") or entry.get("name") or "").strip()
        if mid and mid not in seen:
            seen.add(mid)
            models.append(mid)
    models.sort(key=lambda s: s.lower())
    return {"ok": True, "models": models, "count": len(models), "error": ""}


_ERROR_HINTS = (("image_url", "该模型不支持读图，请换视觉模型"),
                ("does not support image", "该模型不支持读图，请换视觉模型"),
                ("not support image", "该模型不支持读图，请换视觉模型"),
                ("multimodal", "该模型不支持读图，请换视觉模型"),
                ("HTTP 401", "Key 不对或已失效"), ("HTTP 403", "这把 Key 没有权限"),
                ("HTTP 404", "地址或模型名不对"), ("HTTP 400", "请求被拒，多半是模型名不对"),
                ("HTTP 402", "账户余额不足"), ("HTTP 429", "被限流或额度用完"),
                ("timed out", "连接超时，检查地址和网络"), ("getaddrinfo", "地址解析不了，检查服务地址"))


def _plain_error(message: str) -> str:
    """把上游的报错翻成老师看得懂的一句话，原文脱敏后附在后面。"""
    clean = net.redact_secrets(message)
    for needle, hint in _ERROR_HINTS:
        if needle in clean:
            return f"{hint}（{clean[:160]}）"
    return clean[:200]


def _short_reason(message: str) -> str:
    """只要那句看得懂的话，不带上游原文：两路结果并排显示时用。"""
    for needle, hint in _ERROR_HINTS:
        if needle in message:
            return hint
    return message[:60]


@dataclass
class Resolved:
    """一次运行该用的服务商参数，以及每一项是从哪来的（排错时一眼看清）。"""

    api_key: str = ""
    base_url: str = DEFAULT_BASE_URL
    text_model: str = DEFAULT_TEXT_MODEL
    vision_model: str = DEFAULT_VISION_MODEL
    thinking: str = "auto"
    #: 读图走另一家服务商时才有值；空 = 和文本用同一家
    vision_api_key: str = ""
    vision_base_url: str = ""
    source: str = "default"

    def describe(self) -> str:
        """打印用：**不含 Key**。"""
        where = {"saved": "界面保存的配置", "env": "环境变量", "args": "命令行参数",
                 "default": "内置默认值"}.get(self.source, self.source)
        vision = f"；读图另走 {self.vision_base_url}" if self.vision_base_url else ""
        return (f"服务商配置来自{where}：{self.base_url}｜文本 {self.text_model}"
                f"｜读图 {self.vision_model}｜思考 {self.thinking}{vision}")


def resolve(
    api_key: str | None = None,
    base_url: str | None = None,
    text_model: str | None = None,
    vision_model: str | None = None,
    thinking: str | None = None,
) -> Resolved:
    """算出这次运行用什么。参数是命令行给的值，None 表示没给。"""
    data = _load()
    providers = data["providers"]
    roles = data["roles"]
    text_id = roles.get("text") or ""
    tts_id = roles.get("tts") or ""
    text_item = providers.get(text_id)
    vision_item = providers.get(roles.get("vision") or "")
    # 没指定分工、或者指到的那家没填 Key：退到第一家填了 Key 的非纯语音服务商。
    # 若某服务商显式担任 tts 且文本分工未指给它，不得静默挪用语音 Key 跑文本计费。
    if text_item is None or not text_item.get("keyCipher"):
        text_item = next(
            (
                p for pid, p in providers.items()
                if p.get("keyCipher") and not (tts_id and pid == tts_id and text_id != tts_id)
            ),
            None,
        )
    if vision_item is None:
        vision_item = text_item

    out = Resolved()
    saved_key = _key_of(text_item)
    if text_item and saved_key:
        out.source = "saved"
        out.api_key = saved_key
        out.base_url = text_item.get("baseUrl") or out.base_url
        out.text_model = text_item.get("textModel") or out.text_model
        out.thinking = text_item.get("thinking") or "auto"
        # 读图：同一家就用它的读图模型；另一家且那家有 Key，才分流过去
        if vision_item is text_item or vision_item is None:
            out.vision_model = text_item.get("visionModel") or out.text_model
        else:
            vision_key = _key_of(vision_item)
            if vision_key and vision_item.get("visionModel"):
                out.vision_model = vision_item["visionModel"]
                out.vision_api_key = vision_key
                out.vision_base_url = vision_item.get("baseUrl") or ""
            else:
                out.vision_model = text_item.get("visionModel") or out.text_model
    elif os.environ.get(API_KEY_ENV):
        out.source = "env"
        out.api_key = os.environ[API_KEY_ENV]

    # 命令行参数压过一切（给了哪项压哪项）
    overrides = {"api_key": api_key, "base_url": base_url, "text_model": text_model,
                 "vision_model": vision_model, "thinking": thinking}
    if any(v is not None for v in overrides.values()):
        for name, value in overrides.items():
            if value is not None:
                setattr(out, name, value)
        if api_key is not None or base_url is not None:
            # 换了地址或 Key，另一家读图服务商的分流就不再成立
            out.vision_api_key = ""
            out.vision_base_url = ""
        if out.source == "default" or api_key is not None:
            out.source = "args"
    return out


def resolve_override(provider_id: str = "", model: str = "") -> Resolved:
    """按界面临时选中的服务商与模型解析调用配置；留空项回退到默认文本配置。"""
    pid = str(provider_id or "").strip()
    mdl = str(model or "").strip()
    if not pid:
        out = resolve()
        if mdl:
            out.text_model = mdl
        return out
    data = _load()
    item = data["providers"].get(pid)
    if item is None:
        raise ValueError("所选服务商不存在，请刷新模型列表后重试")
    key = _key_of(item)
    if not key:
        name = item.get("name") or pid
        raise ValueError(f"服务商「{name}」尚未配置有效 API Key")
    out = resolve()
    out.source = "saved"
    out.api_key = key
    out.base_url = item.get("baseUrl") or out.base_url
    out.text_model = mdl or item.get("textModel") or out.text_model
    out.thinking = item.get("thinking") or "auto"
    return out


_EMBEDDING_HOST_MODELS: tuple[tuple[str, str], ...] = (
    ("dashscope.aliyuncs.com", "text-embedding-v3"),
    ("open.bigmodel.cn", "embedding-3"),
    ("api.siliconflow.cn", "BAAI/bge-m3"),
    ("api.openai.com", "text-embedding-3-small"),
)


def resolve_embedding() -> tuple[str, str, str] | None:
    """从已配置的服务商中自动匹配支持 `/embeddings` 的接口，返回 `(api_key, base_url, model)`；无可用时返回 `None`。"""
    data = _load()
    providers = data.get("providers") or {}
    roles = data.get("roles") or {}
    ordered_ids: list[str] = []
    text_pid = str(roles.get("text") or "").strip()
    if text_pid and text_pid in providers:
        ordered_ids.append(text_pid)
    for pid in providers:
        if pid not in ordered_ids:
            ordered_ids.append(pid)

    for pid in ordered_ids:
        item = providers.get(pid)
        if not isinstance(item, dict) or item.get("enabled") is False:
            continue
        base_url = str(item.get("baseUrl") or "").strip().rstrip("/")
        host = (urlparse(base_url).hostname or "").lower()
        model = next(
            (m for h, m in _EMBEDDING_HOST_MODELS if host == h or host.endswith("." + h)),
            "",
        )
        if not model:
            continue
        key = _key_of(item)
        if key:
            return key, base_url, model
    return None
