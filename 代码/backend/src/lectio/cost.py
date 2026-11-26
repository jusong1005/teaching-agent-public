"""成本估算：把 `report.json` 里的 token 用量折算成钱。

**单价表只有这一份**（以前 `server.py` 里有一份、界面上还写死过一个 ¥4.57 的假数）。
真实计费以各家控制台为准，所以：

* 单价表是**估算参数**，不是账本；界面上必须标"估算"；
* 返回结构里带 `estimated: True` 与按模型拆分的明细，方便对账时逐项核；
* 换服务商/换模型时改这里一处即可。
"""

from __future__ import annotations

from typing import Any

#: 元 / 百万 token
PRICING: dict[str, dict[str, float]] = {
    "qwen3-vl-plus": {"in": 1.6, "out": 6.4},
    "qwen3-next-80b-a3b-instruct": {"in": 0.6, "out": 2.4},
    "deepseek-chat": {"in": 0.7, "out": 2.1},
    "default": {"in": 1.0, "out": 4.0},
}


def price_of(model: str) -> dict[str, float]:
    return PRICING.get(model, PRICING["default"])


def call_cost(
    model: str,
    prompt_tokens: int | None,
    completion_tokens: int | None,
    overrides: dict[str, dict[str, float]] | None = None,
) -> tuple[float, bool]:
    """一次调用折多少钱。返回 (元, 这个模型的单价是否已知)。

    `overrides` 是设置页里老师自己填的单价（模型名 → {in, out}），压过内置表。
    单价未知时按 `default` 估：预算上限照样生效，账本里会标出"这笔是按默认价估的"。
    """
    price = (overrides or {}).get(model) or PRICING.get(model)
    known = price is not None
    if price is None:
        price = PRICING["default"]
    cny = (float(prompt_tokens or 0) * price["in"]
           + float(completion_tokens or 0) * price["out"]) / 1e6
    return cny, known


def estimate_cost(report: dict[str, Any]) -> dict[str, Any]:
    """按 `calls[]` 里的模型分别估算；没有 calls 就退回总 token 按 default 单价。"""
    calls = report.get("calls") or []
    total = 0.0
    by_model: dict[str, dict[str, float]] = {}

    if calls:
        for call in calls:
            model = str(call.get("model") or "default")
            price = price_of(model)
            prompt = float(call.get("prompt_tokens") or 0)
            completion = float(call.get("completion_tokens") or 0)
            cost = prompt / 1e6 * price["in"] + completion / 1e6 * price["out"]
            total += cost
            slot = by_model.setdefault(model, {"calls": 0, "promptTokens": 0, "completionTokens": 0, "cny": 0.0})
            slot["calls"] += 1
            slot["promptTokens"] += prompt
            slot["completionTokens"] += completion
            slot["cny"] += cost
    else:
        prompt = float(report.get("prompt_tokens") or 0)
        completion = float(report.get("completion_tokens") or 0)
        price = PRICING["default"]
        total = prompt / 1e6 * price["in"] + completion / 1e6 * price["out"]

    # 「没记录用量」和「花了 0 元」是两件事：旧格式的 report.json 里
    # prompt_tokens / completion_tokens 都是 0、calls 也是空的（那份产物跑在统计之前）。
    # 界面以前把这种情况显示成 ¥0.000 / 0 in 0 out，等于告诉老师"这次是免费的"。
    recorded = bool(calls) or bool(report.get("prompt_tokens")) or bool(report.get("completion_tokens"))

    return {
        "cny": round(total, 4),
        "estimated": True,
        "recorded": recorded,
        "byModel": {k: {**v, "cny": round(v["cny"], 4)} for k, v in by_model.items()},
        "promptTokens": int(report.get("prompt_tokens") or 0),
        "completionTokens": int(report.get("completion_tokens") or 0),
        "pricing": PRICING,
    }
