"""极简的 OpenAI 兼容客户端，只用标准库。

不引入 requests / openai / httpx 是刻意的：桌面端打包时每多一个依赖，
体积和兼容性风险都上一个台阶。这里只用到 JSON + HTTP POST，
标准库的 urllib 完全够用。
"""

from __future__ import annotations

import json
import math
import sys
import threading
import time
import urllib.error
import urllib.request
from typing import Any, Callable, Iterator

from . import cost as cost_mod, net
from .config import DEFAULT_BASE_URL, DEFAULT_MAX_RETRIES, DEFAULT_TIMEOUT
from .models import CallRecord


class ApiError(RuntimeError):
    """模型服务返回的错误。"""

    def __init__(self, message: str = "", *, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class BudgetExceeded(RuntimeError):
    """这次运行的花费到了上限。

    和 `ApiError` 分开是有意的：各阶段对单页失败是"记下来、继续下一页"，
    而预算到顶必须**整次运行停下**，不能被当成普通的单页失败吞掉。
    """


#: 空正文时把 max_tokens 翻倍重试的次数上限（推理模型专用）
MAX_EMPTY_RETRIES = 2

#: max_tokens 的上限，防止翻倍翻到天上去
MAX_TOKEN_CEILING = 32768

#: 支持的思考档位（DeepSeek-V4 系的 `effort` 参数）
REASONING_EFFORTS = ("low", "high", "max")

#: 思考开关的三种取值。`auto` = 不发这个字段，由服务端决定。
#:
#: 实测（2026-11-12，deepseek-flash）：`reasoning_effort=low` **关不掉思考**，
#: 一次 3 页的生成里输出 25,101 token，其中 21,894 是思考（87%），而思考 token 照价收费。
#: 真正关掉要发 `"thinking": {"type": "disabled"}`：同一问题输出从 96 token 降到 26，思考为 0。
THINKING_MODES = ("auto", "on", "off")

#: **重试没有意义**的 HTTP 状态码：都是配置问题，重试只会白等退避时间。
#: 实测踩到的坑：模型名写错时服务端回 400，28 页 × 3 次退避白等 6 秒/页；
#: 400/404 和 401/403 一样不会自愈。
#: 会重试的是：429（限流）、5xx（服务端抖动）、以及网络异常。
NO_RETRY_CODES = (400, 401, 402, 403, 404, 422)


def _reasoning_tokens(usage: dict[str, Any]) -> int | None:
    """从 usage 里抠出思考 token 数（各家字段名不一样，都试一遍）。"""
    details = usage.get("completion_tokens_details") or {}
    for key in ("reasoning_tokens", "reasoning"):
        if details.get(key) is not None:
            return int(details[key])
    if usage.get("reasoning_tokens") is not None:
        return int(usage["reasoning_tokens"])
    return None


def _cached_tokens(usage: dict[str, Any]) -> int | None:
    """命中服务商前缀缓存的输入 token 数（各家字段名不一样）。

    DeepSeek 是 `prompt_cache_hit_tokens`，OpenAI 兼容的多数是
    `prompt_tokens_details.cached_tokens`。没有这个字段返回 None（不等于 0）。
    """
    if usage.get("prompt_cache_hit_tokens") is not None:
        return int(usage["prompt_cache_hit_tokens"])
    details = usage.get("prompt_tokens_details") or {}
    if details.get("cached_tokens") is not None:
        return int(details["cached_tokens"])
    return None


def escalate_budget(budget: int) -> int:
    """空正文时下一次该给多少 max_tokens（翻倍，但有上限）。"""
    return min(max(1, int(budget)) * 2, MAX_TOKEN_CEILING)


class LLMClient:
    """OpenAI 兼容的 /chat/completions 客户端。

    任何兼容端点都能用：DashScope、DeepSeek、Moonshot、本地 Ollama / vLLM 等。

    两个为**推理模型**准备的开关（实测 deepseek-flash / v4-pro 需要）：

    - `max_tokens_floor`：所有请求的 max_tokens 至少给这么多。
      推理模型会先花一大笔 token 在思考上，给 200 的话正文会被挤成空字符串。
    - `reasoning_effort`：思考档位（low / high / max）。档位越低越省钱越快。

    再加一道兜底：**返回空正文时自动把 max_tokens 翻倍重试**
    （最多 `MAX_EMPTY_RETRIES` 次）。这样即使没设下限，也不会静默拿到空稿。
    """

    def __init__(
        self,
        api_key: str,
        base_url: str = DEFAULT_BASE_URL,
        timeout: int = DEFAULT_TIMEOUT,
        max_retries: int = DEFAULT_MAX_RETRIES,
        max_tokens_floor: int = 0,
        reasoning_effort: str = "",
        thinking: str = "auto",
        vision_api_key: str = "",
        vision_base_url: str = "",
        budget_cny: float | None = None,
        pricing: dict[str, dict[str, float]] | None = None,
        recorder: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        #: 读图走另一家服务商时才有值（`chat_with_image` 用）；空 = 和文本同一家
        self.vision_api_key = vision_api_key or ""
        self.vision_base_url = (vision_base_url or "").rstrip("/")
        #: 这次运行最多花多少（元，估算）。None = 不设上限（拒绝 NaN / Inf）
        if budget_cny is not None:
            if isinstance(budget_cny, bool) or not math.isfinite(float(budget_cny)):
                raise ValueError(f"budget_cny 必须是有限数值，收到 {budget_cny!r}")
            val = float(budget_cny)
            self.budget_cny = val if val > 0 else None
        else:
            self.budget_cny = None
        self.pricing = pricing or {}
        #: 每次调用完立刻回调（写账本）。回调出错不影响生成
        self.recorder = recorder
        #: 当前在跑哪个阶段，由流水线设置，记进账本
        self.stage = ""
        self.spent_cny = 0.0
        self._lock = threading.Lock()
        self.timeout = timeout
        self.max_retries = max_retries
        self.max_tokens_floor = max(0, int(max_tokens_floor))
        self.reasoning_effort = (reasoning_effort or "").strip().lower()
        self.thinking = (thinking or "auto").strip().lower()
        if self.thinking not in THINKING_MODES:
            raise ValueError(f"thinking 只能是 {' / '.join(THINKING_MODES)}，收到 {thinking!r}")
        self.calls: list[dict[str, Any]] = []

    # ------------------------------------------------------------ 主入口

    def _budget(self, max_tokens: int) -> int:
        """本阶段想要的 max_tokens 与下限取大。"""
        return max(int(max_tokens), self.max_tokens_floor)

    def _payload(
        self,
        model: str,
        messages: list[dict[str, Any]],
        temperature: float,
        max_tokens: int,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        if self.thinking == "off":
            payload["thinking"] = {"type": "disabled"}
        elif self.thinking == "on":
            payload["thinking"] = {"type": "enabled"}
        # 关了思考就别再发档位：档位是"思考多少"，两个一起发语义冲突
        if self.reasoning_effort and self.thinking != "off":
            payload["reasoning_effort"] = self.reasoning_effort
        return payload

    def _log(self, model: str, ok: bool, seconds: float = 0.0,
             usage: dict[str, Any] | None = None, error: str = "") -> None:
        """记一次调用：进内存清单、累计花费、立刻交给 recorder。

        **所有调用都从这里记**（成功、空正文、失败都算）。以前只在运行结束时把
        内存清单写进 `report.json`：进程中途被停，这次花的钱就没有任何记录。
        """
        usage = usage or {}
        record = CallRecord(
            model=model, ok=ok, seconds=round(seconds, 2),
            prompt_tokens=usage.get("prompt_tokens"),
            completion_tokens=usage.get("completion_tokens"),
            reasoning_tokens=_reasoning_tokens(usage),
            error=error[:200],
        ).__dict__
        cny, known = cost_mod.call_cost(
            model, record["prompt_tokens"], record["completion_tokens"], self.pricing)
        record["stage"] = self.stage
        record["cached_tokens"] = _cached_tokens(usage)
        record["cost_cny"] = round(cny, 6)
        record["price_known"] = known
        with self._lock:
            self.calls.append(record)
            self.spent_cny += cny
        if self.recorder is not None:
            try:
                self.recorder(record)
            except Exception as e:                      # 账本写不进去不该让生成失败
                print(f"    [账本] 记录失败：{str(e)[:120]}", file=sys.stderr)

    def charge(self, record: dict[str, Any]) -> None:
        """记一笔不走 `chat` 的花费（DeepSeek 语音合成）：进清单、累计、写账本。

        和模型调用记在一处，任务的「已花」和费用上限就把语音合成也算进去了。
        """
        cny = float(record.get("cost_cny") or 0)
        with self._lock:
            self.calls.append(record)
            self.spent_cny += cny
        if self.recorder is not None:
            try:
                self.recorder(record)
            except Exception as e:                      # 账本写不进去不该让合成失败
                print(f"    [账本] 记录失败：{str(e)[:120]}", file=sys.stderr)

    def check_budget(self) -> None:
        """花到上限就抛 `BudgetExceeded`。每次发请求前查一遍。

        并发下会多花一点：已经发出去的请求收不回来，实际花费最多超出
        「并发数 × 单次调用」的量。
        """
        if self.budget_cny is not None and self.spent_cny >= self.budget_cny:
            raise BudgetExceeded(
                f"已花约 ¥{self.spent_cny:.3f}，到了这次运行的上限 ¥{self.budget_cny:.2f}")

    def chat(
        self,
        model: str,
        messages: list[dict[str, Any]],
        temperature: float = 0.3,
        max_tokens: int = 4096,
        route: str = "text",
    ) -> str:
        """发一次对话请求，返回助手回复文本。`route="vision"` 走读图服务商。"""
        api_key, base_url = self.api_key, self.base_url
        if route == "vision" and self.vision_api_key and self.vision_base_url:
            api_key, base_url = self.vision_api_key, self.vision_base_url
        budget = self._budget(max_tokens)
        network_attempt = 0
        empty_retries = 0
        last_err: Exception | None = None

        while network_attempt < self.max_retries:
            self.check_budget()
            network_attempt += 1
            payload = self._payload(model, messages, temperature, budget)
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            url = f"{base_url}/chat/completions"

            req = urllib.request.Request(
                url,
                data=body,
                headers={
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {api_key}",
                },
                method="POST",
            )
            t0 = time.time()
            try:
                with net.safe_urlopen(req, timeout=self.timeout) as resp:
                    data = json.loads(net.read_limited(resp, net.DEFAULT_MAX_JSON_BYTES, "模型响应").decode("utf-8"))
                choice = (data.get("choices") or [{}])[0]
                text = ((choice.get("message") or {}).get("content") or "")
                usage = data.get("usage") or {}
                self._log(model, True, time.time() - t0, usage)

                if text.strip():
                    return text

                # 空正文：多半是推理模型把预算全花在 reasoning 上了。
                # 这不算网络失败，不占用重试次数，只把预算翻倍再来。
                if empty_retries < MAX_EMPTY_RETRIES and budget < MAX_TOKEN_CEILING:
                    empty_retries += 1
                    new_budget = escalate_budget(budget)
                    print(f"    [空正文] 疑似推理模型用光了 max_tokens（当前 {budget}），"
                          f"提到 {new_budget} 重试", file=sys.stderr)
                    budget = new_budget
                    network_attempt -= 1
                    continue

                raise ApiError(
                    f"模型返回了空正文（max_tokens={budget}，思考 token="
                    f"{_reasoning_tokens(usage)}）。若是推理模型，"
                    f"用 --max-tokens 调大下限，或用 --reasoning-effort low 降档。")

            except ApiError:
                raise
            except urllib.error.HTTPError as e:
                detail = net.redact_secrets(net.read_error_body(e).decode("utf-8", "ignore"))[:400]
                last_err = ApiError(f"HTTP {e.code}: {detail}", status=e.code)
                # 400/401/402/403/404/422 都是配置/鉴权/欠费问题，重试没意义，直接抛
                if e.code in NO_RETRY_CODES:
                    self._log(model, False, time.time() - t0, error=str(last_err))
                    raise last_err
                # 429 限流要退避
                wait = min(2 ** network_attempt, 20)

            except Exception as e:                      # 网络抖动、超时等
                last_err = e
                wait = min(2 ** network_attempt, 20)

            self._log(model, False, time.time() - t0, error=str(last_err))
            if network_attempt < self.max_retries:
                print(f"    [重试 {network_attempt}/{self.max_retries - 1}] "
                      f"{str(last_err)[:120]} → 等待 {wait}s", file=sys.stderr)
                time.sleep(wait)

        raise ApiError(f"调用失败（已重试 {self.max_retries} 次）：{last_err}")

    # ------------------------------------------------------------ 流式

    def chat_stream(
        self,
        model: str,
        messages: list[dict[str, Any]],
        temperature: float = 0.3,
        max_tokens: int = 4096,
    ) -> Iterator[str]:
        """流式对话：边收边吐正文片段（要首字快的场合用）。

        和 `chat` 的差别：不重试（已经吐出去的字收不回来），思考过程不吐。
        用量在最后一个数据块里，收完记账；服务商不给用量时按 0 记。
        """
        for kind, piece in self.chat_stream_parts(model, messages, temperature=temperature, max_tokens=max_tokens):
            if kind == "content":
                yield piece

    def chat_stream_parts(
        self,
        model: str,
        messages: list[dict[str, Any]],
        temperature: float = 0.3,
        max_tokens: int = 4096,
    ) -> Iterator[tuple[str, str]]:
        """流式对话：依次吐出 `("reasoning" | "content", 片段)`，支持前端展示思考过程。"""
        self.check_budget()
        payload = self._payload(model, messages, temperature, self._budget(max_tokens))
        payload["stream"] = True
        payload["stream_options"] = {"include_usage": True}
        t0 = time.time()
        usage: dict[str, Any] = {}
        got_text = False
        try:
            resp = self._open_stream(payload)
            stream_bytes = 0
            with resp:
                for raw in resp:
                    stream_bytes += len(raw)
                    if stream_bytes > net.DEFAULT_MAX_JSON_BYTES:
                        raise ApiError("流式响应体积超出上限")
                    line = raw.decode("utf-8", "ignore").strip()
                    if not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        break
                    try:
                        chunk = json.loads(data)
                    except ValueError:
                        continue
                    if chunk.get("usage"):
                        usage = chunk["usage"]
                    for choice in chunk.get("choices") or []:
                        delta = choice.get("delta") or {}
                        reasoning = delta.get("reasoning_content") or delta.get("reasoning") or ""
                        if reasoning:
                            yield ("reasoning", reasoning)
                        piece = delta.get("content") or ""
                        if piece:
                            got_text = True
                            yield ("content", piece)
        except urllib.error.HTTPError as e:
            detail = net.redact_secrets(net.read_error_body(e).decode("utf-8", "ignore"))[:400]
            err = ApiError(f"HTTP {e.code}: {detail}")
            self._log(model, False, time.time() - t0, error=str(err))
            raise err from None
        except ApiError:
            raise
        except Exception as e:                          # 断网、超时
            self._log(model, False, time.time() - t0, usage, error=str(e))
            raise ApiError(f"连接中断：{e}") from None
        self._log(model, got_text, time.time() - t0, usage, error="" if got_text else "空正文")
        if not got_text:
            raise ApiError("模型返回了空正文")

    def _open_stream(self, payload: dict[str, Any]):
        """发流式请求。个别服务商不认 `stream_options` 或思考开关（HTTP 400）时自动降级重试。"""
        def send(body: dict[str, Any]):
            req = urllib.request.Request(
                f"{self.base_url}/chat/completions",
                data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
                headers={"Content-Type": "application/json", "Accept": "text/event-stream",
                         "Authorization": f"Bearer {self.api_key}"},
                method="POST")
            return net.safe_urlopen(req, timeout=self.timeout)

        current = payload
        for drop_keys in ((), ("stream_options",), ("thinking", "enable_thinking", "reasoning_effort")):
            if drop_keys:
                stripped = {k: v for k, v in current.items() if k not in drop_keys}
                if len(stripped) == len(current):
                    continue
                current = stripped
            try:
                return send(current)
            except urllib.error.HTTPError as e:
                if e.code != 400:
                    raise
                last_err = e
        raise last_err

    # ------------------------------------------------------------ 便捷方法

    def chat_text(self, model: str, prompt: str, **kw) -> str:
        """单轮文本请求。"""
        return self.chat(model, [{"role": "user", "content": prompt}], **kw)

    def chat_with_image(
        self,
        model: str,
        prompt: str,
        image_bytes: bytes,
        mime: str = "image/jpeg",
        **kw,
    ) -> str:
        """带一张图片的多模态请求。"""
        import base64

        b64 = base64.b64encode(image_bytes).decode("ascii")
        messages = [{
            "role": "user",
            "content": [
                {"type": "text", "text": prompt},
                {"type": "image_url",
                 "image_url": {"url": f"data:{mime};base64,{b64}"}},
            ],
        }]
        return self.chat(model, messages, route="vision", **kw)

    # ------------------------------------------------------------ 统计

    @property
    def prompt_tokens(self) -> int:
        return sum(c.get("prompt_tokens") or 0 for c in self.calls)

    @property
    def completion_tokens(self) -> int:
        return sum(c.get("completion_tokens") or 0 for c in self.calls)

    @property
    def cached_tokens(self) -> int:
        return sum(c.get("cached_tokens") or 0 for c in self.calls)

    @property
    def reasoning_tokens(self) -> int:
        return sum(c.get("reasoning_tokens") or 0 for c in self.calls)
