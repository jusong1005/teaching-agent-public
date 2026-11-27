"""评测：给一次生成的产物打一张记分卡，并和基线比较。

为什么需要
----------
改提示词、换模型之后「感觉好了一点」不算数。这里把能用程序量出来的东西固定成指标，
每次改动跑一遍、和上一次的基线对比，退步了就让命令以非零退出码结束。

    python -m backend.evals "第1章 数字媒体技术基础"                 # 只算指标
    python -m backend.evals "第1章 …" --save-baseline               # 存成基线
    python -m backend.evals "第1章 …" --baseline auto               # 和基线比
    python -m backend.evals "第1章 …" --baseline auto --judge 8     # 再抽 8 页让模型打分

指标分两层：

1. **规则指标**（零成本）：直接读 `report.json` / `quality.json`，
   数位置词、字数是否落在预算里、长句占比、数字有没有出处等；
2. **模型裁判**（`--judge N`，要花钱）：抽 N 页，让文本模型对照页面原文
   给「忠实度」「口语化」打 1~5 分。每页打 3 次取中位数，压掉单次打分的抖动。

记分卡写在 `.work/evals/<课程>/` 下（评测用的课件含第三方素材，产物不进版本库）。
"""

from __future__ import annotations

import argparse
import json
import re
import statistics
import sys
import time
from pathlib import Path
from typing import Any, Callable

from . import contracts, pacing, paths, prompts
from .textutil import speech_symbols

#: 每个指标：键 → (显示名, 方向, 容差)。方向 "low" = 越小越好，"high" = 越大越好，
#: None = 只展示不比较。容差是「变差多少以内不算退步」（模型输出本身有抖动）。
METRICS: dict[str, tuple[str, str | None, float]] = {
    "pages": ("页数", None, 0),
    "script_pages": ("有讲稿的页数", "high", 0),
    "failed_pages": ("生成失败的页数", "low", 0),
    "position_note_pages": ("讲义含位置词的页数", "low", 1),
    "position_script_pages": ("讲稿含位置词的页数", "low", 1),
    "meta_script_pages": ("讲稿含元话语的页数", "low", 1),
    "greeting_pages": ("含课堂套话的页数", "low", 1),
    "contract_pages": ("重写后仍违规的页数", "low", 1),
    "budget_hit_rate": ("字数落在预算内的比例", "high", 0.08),
    "severe_over_pages": ("超出预算 10% 以上的页数", "low", 2),
    "under_pages": ("明显讲不够的页数", "low", 2),
    "long_sentence_rate": ("超过 25 字的句子占比", "low", 0.05),
    "number_coverage": ("页面原文数字在讲义中的保留率", "high", 0.05),
    "unsourced_number_pages": ("讲稿出现无出处数字的页数", "low", 1),
    "speech_symbol_pages": ("朗读文本仍含符号的页数", "low", 0),
    "quality_issues": ("质量自检条数", "low", 4),
    "quality_pages": ("质量自检涉及页数", "low", 2),
    "total_minutes": ("预计口播时长（分钟）", None, 0),
    "calls": ("模型调用次数", None, 0),
    "prompt_tokens": ("输入 token", None, 0),
    "completion_tokens": ("输出 token", None, 0),
    "cache_hit_rate": ("前缀缓存命中率", None, 0),
    "cost_cny": ("估算花费（元）", None, 0),
    "judge_faithful": ("裁判：忠实度（1~5）", "high", 0.3),
    "judge_spoken": ("裁判：口语化（1~5）", "high", 0.3),
}

SENTENCE_MAX_CHARS = 25
_SENTENCE_SPLIT = re.compile(r"[。！？；!?;\n]+")
#: 两位以上的整数，或者带小数点的数。个位数太常见（「3 个特点」），不当证据用
_NUMBER = re.compile(r"\d+\.\d+|\d{2,}")

JUDGE_RUNS = 3
JUDGE_STAGE = "eval_judge"


# ---------------------------------------------------------------- 规则指标

#: 节号（`1.1.4`、行首的 `1.2 `）不是内容里的数字，讲义不写它不算丢信息
_SECTION_NO = re.compile(r"\d+(?:\.\d+){2,}|^\s*\d+(?:\.\d+)+(?=[^\d.%]|$)", re.MULTILINE)


def _numbers(text: str) -> set[str]:
    return set(_NUMBER.findall(_SECTION_NO.sub(" ", text or "")))


_CN_DIGITS = "零一二三四五六七八九"


def _cn_section(n: int) -> str:
    """0~9999 的中文读法（不含「万」）。"""
    out, zero = "", False
    for unit, name in ((1000, "千"), (100, "百"), (10, "十"), (1, "")):
        d, n = divmod(n, unit)
        if d:
            out += ("零" if zero and out else "") + _CN_DIGITS[d] + name
            zero = False
        else:
            zero = bool(out)
    return out


def cn_readings(number: str) -> set[str]:
    """一个阿拉伯数字可能的中文写法：`1024` → {一千零二十四, 一零二四}，`2.26` → {二点二六}。

    提示词要求「公式用文字描述」，模型有时连数字也写成汉字（实测同一份课件两次运行，
    一次写 1024，一次写「一千零二十四」）。只认阿拉伯数字的话，保留率会从 70% 掉到 13%，
    而内容其实一个数都没丢。
    """
    whole, _, frac = number.partition(".")
    if not whole.isdigit() or len(whole) > 8:
        return set()
    value = int(whole)
    high, low = divmod(value, 10000)
    standard = (_cn_section(high) + "万" if high else "") + (
        ("零" if high and 0 < low < 1000 else "") + _cn_section(low) if low else "")
    standard = standard or "零"
    forms = {standard, "".join(_CN_DIGITS[int(d)] for d in whole)}
    if standard.startswith("一十"):
        forms.add(standard[1:])                       # 一十六 → 十六
    forms |= {f.replace("二千", "两千").replace("二百", "两百").replace("二万", "两万") for f in forms}
    if frac:
        tail = "点" + "".join(_CN_DIGITS[int(d)] for d in frac if d.isdigit())
        forms = {f + tail for f in forms}
    return forms


def mentions(text: str, number: str) -> bool:
    """`text` 里有没有提到这个数（阿拉伯数字或中文读法都算）。"""
    return number in text or any(form in text for form in cn_readings(number))


def _sentences(text: str) -> list[str]:
    clean = pacing.strip_pause_marks(text or "")
    return [s for s in (part.strip() for part in _SENTENCE_SPLIT.split(clean)) if s]


def _has(text: str, words: tuple[str, ...]) -> bool:
    return any(w in (text or "") for w in words)


def page_metrics(page: dict[str, Any]) -> dict[str, Any]:
    """一页的原始观测（记分卡的逐页明细，也用来排查是哪一页拖了后腿）。"""
    raw = str(page.get("raw_text") or "")
    note = str(page.get("note_final") or page.get("note") or "")
    script = str(page.get("script") or "")
    speech = str(page.get("script_tts") or "") or script
    budget = int(page.get("char_budget") or 0)
    chars = pacing.count_spoken_chars(script)
    source = raw + "\n" + note

    sentences = _sentences(script)
    long_sentences = [s for s in sentences if pacing.count_spoken_chars(s) > SENTENCE_MAX_CHARS]
    raw_numbers = _numbers(raw)
    kept = {n for n in raw_numbers if mentions(note, n)}
    unsourced = sorted(n for n in _numbers(script) if not mentions(source, n))

    return {
        "page": int(page.get("index") or 0),
        "has_script": bool(script.strip()),
        "failed": bool(page.get("error")) and not script.strip(),
        "position_note": _has(note, contracts.POSITION_WORDS),
        "position_script": _has(script, contracts.POSITION_WORDS),
        "meta_script": any(w in script and w not in source for w in contracts.META_WORDS),
        "greeting": _has(note, contracts.GREETINGS) or _has(script, contracts.GREETINGS),
        "contract": bool(page.get("contract_issues")),
        "chars": chars,
        "budget": budget,
        "in_budget": bool(budget) and budget * pacing.MIN_FILL_RATIO <= chars
                     <= budget * pacing.OVERRUN_TOLERANCE,
        "severe_over": bool(budget) and chars > budget * pacing.OVERRUN_TOLERANCE,
        "under": bool(budget) and bool(script.strip()) and chars < budget * pacing.MIN_FILL_RATIO,
        "sentences": len(sentences),
        "long_sentences": len(long_sentences),
        "raw_numbers": len(raw_numbers),
        "kept_numbers": len(kept),
        "unsourced_numbers": unsourced,
        "speech_symbols": sorted(set(speech_symbols(speech))),
    }


def _ratio(part: float, whole: float) -> float | None:
    return round(part / whole, 4) if whole else None


def score(report: dict[str, Any], quality: dict[str, Any] | None = None) -> dict[str, Any]:
    """`report.json`（加可选的 `quality.json`）→ 记分卡。"""
    pages_raw = report.get("pages") if isinstance(report.get("pages"), list) else []
    rows = [page_metrics(p) for p in pages_raw]
    scripted = [r for r in rows if r["has_script"]]
    budgeted = [r for r in scripted if r["budget"]]
    calls = report.get("calls") if isinstance(report.get("calls"), list) else []
    prompt_tokens = sum(int(c.get("prompt_tokens") or 0) for c in calls)
    cached = sum(int(c.get("cached_tokens") or 0) for c in calls)
    quality = quality if isinstance(quality, dict) else (report.get("quality") or {})
    pacing_info = report.get("pacing") or {}

    metrics: dict[str, Any] = {
        "pages": len(rows),
        "script_pages": len(scripted),
        "failed_pages": sum(1 for r in rows if r["failed"]),
        "position_note_pages": sum(1 for r in rows if r["position_note"]),
        "position_script_pages": sum(1 for r in rows if r["position_script"]),
        "meta_script_pages": sum(1 for r in rows if r["meta_script"]),
        "greeting_pages": sum(1 for r in rows if r["greeting"]),
        "contract_pages": sum(1 for r in rows if r["contract"]),
        "budget_hit_rate": _ratio(sum(1 for r in budgeted if r["in_budget"]), len(budgeted)),
        "severe_over_pages": sum(1 for r in rows if r["severe_over"]),
        "under_pages": sum(1 for r in rows if r["under"]),
        "long_sentence_rate": _ratio(sum(r["long_sentences"] for r in rows),
                                     sum(r["sentences"] for r in rows)),
        "number_coverage": _ratio(sum(r["kept_numbers"] for r in rows),
                                  sum(r["raw_numbers"] for r in rows)),
        "unsourced_number_pages": sum(1 for r in rows if r["unsourced_numbers"]),
        "speech_symbol_pages": sum(1 for r in scripted if r["speech_symbols"]),
        "quality_issues": int(quality.get("issue_count") or 0) if quality else None,
        "quality_pages": int(quality.get("pages_with_issues") or 0) if quality else None,
        "total_minutes": round(float(pacing_info.get("total_seconds") or 0) / 60, 1) or None,
        "calls": len(calls) or None,
        "prompt_tokens": prompt_tokens or None,
        "completion_tokens": sum(int(c.get("completion_tokens") or 0) for c in calls) or None,
        "cache_hit_rate": _ratio(cached, prompt_tokens),
        "cost_cny": round(sum(float(c.get("cost_cny") or 0) for c in calls), 4) or None,
    }
    return {
        "title": report.get("title") or "",
        "at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "prompt_versions": {stage: prompts.stage_version(stage) for stage in prompts.STAGE_PROMPTS},
        "metrics": metrics,
        "pages": rows,
    }


# ---------------------------------------------------------------- 基线对比

def compare(current: dict[str, Any], baseline: dict[str, Any]) -> list[dict[str, Any]]:
    """逐项对比。返回 [{key, name, before, after, delta, verdict}]，verdict ∈ better/worse/same/info。"""
    out = []
    now, before = current.get("metrics") or {}, baseline.get("metrics") or {}
    for key, (name, direction, tolerance) in METRICS.items():
        a, b = now.get(key), before.get(key)
        if a is None and b is None:
            continue
        row = {"key": key, "name": name, "before": b, "after": a, "delta": None, "verdict": "info"}
        if isinstance(a, (int, float)) and isinstance(b, (int, float)):
            delta = round(a - b, 4)
            row["delta"] = delta
            if direction is not None:
                worse = delta > tolerance if direction == "low" else delta < -tolerance
                better = delta < 0 if direction == "low" else delta > 0
                row["verdict"] = "worse" if worse else ("better" if better else "same")
        out.append(row)
    return out


def regressions(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [r for r in rows if r["verdict"] == "worse"]


# ---------------------------------------------------------------- 模型裁判

def sample_pages(pages: list[dict[str, Any]], count: int) -> list[dict[str, Any]]:
    """等距抽样：同一份产物每次抽到的是同样的页，分数才能和基线比。"""
    usable = [p for p in pages if str(p.get("script") or "").strip()]
    if count <= 0 or not usable:
        return []
    if count >= len(usable):
        return usable
    step = len(usable) / count
    return [usable[int(i * step + step / 2)] for i in range(count)]


def parse_judgement(text: str) -> dict[str, int] | None:
    """从裁判的回复里取出两个分数。回复不合格返回 None（这一次不计分）。"""
    match = re.search(r"\{.*\}", text or "", flags=re.DOTALL)
    if not match:
        return None
    try:
        data = json.loads(match.group(0))
    except ValueError:
        return None
    out = {}
    for key in ("faithful", "spoken"):
        try:
            value = int(round(float(data.get(key))))
        except (TypeError, ValueError):
            return None
        if not 1 <= value <= 5:
            return None
        out[key] = value
    return out


def judge(pages: list[dict[str, Any]], ask: Callable[[str], str],
          runs: int = JUDGE_RUNS) -> dict[str, Any]:
    """让模型给抽样页打分。`ask(prompt)` 发一次请求并返回回复文本。

    每页问 `runs` 次取中位数。预算到顶等异常照常往外抛，由调用方决定怎么收场。
    """
    rows = []
    for page in pages:
        prompt = prompts.PROMPT_EVAL_JUDGE.format(
            raw_text=str(page.get("raw_text") or "（这一页没有可提取的文字）"),
            note=str(page.get("note_final") or page.get("note") or ""),
            script=pacing.strip_pause_marks(str(page.get("script") or "")))
        votes = [v for v in (parse_judgement(ask(prompt)) for _ in range(runs)) if v]
        if not votes:
            rows.append({"page": int(page.get("index") or 0), "votes": 0})
            continue
        rows.append({
            "page": int(page.get("index") or 0),
            "votes": len(votes),
            "faithful": statistics.median(v["faithful"] for v in votes),
            "spoken": statistics.median(v["spoken"] for v in votes),
        })
    scored = [r for r in rows if r["votes"]]
    return {
        "runs": runs,
        "pages": rows,
        "faithful": round(statistics.mean(r["faithful"] for r in scored), 2) if scored else None,
        "spoken": round(statistics.mean(r["spoken"] for r in scored), 2) if scored else None,
    }


# ---------------------------------------------------------------- 输出

def _fmt(value: Any) -> str:
    if value is None:
        return "—"
    if isinstance(value, float):
        return f"{value:.1%}" if 0 <= value <= 1 and value != int(value) else f"{value:g}"
    return str(value)


def _fmt_metric(key: str, value: Any) -> str:
    if value is None:
        return "—"
    if key.endswith("_rate") or key == "number_coverage":
        return f"{float(value):.1%}"
    return f"{value:g}" if isinstance(value, float) else str(value)


def render_markdown(card: dict[str, Any], rows: list[dict[str, Any]] | None = None) -> str:
    lines = [f"# 记分卡：{card.get('title') or ''}", "", f"生成时间：{card.get('at')}", ""]
    metrics = card.get("metrics") or {}
    if rows:
        mark = {"better": "变好", "worse": "**退步**", "same": "持平", "info": ""}
        lines += ["| 指标 | 基线 | 本次 | 变化 | 结论 |", "| --- | ---: | ---: | ---: | --- |"]
        for r in rows:
            delta = "" if r["delta"] is None else (
                f"{r['delta']:+.1%}" if r["key"].endswith("_rate") or r["key"] == "number_coverage"
                else f"{r['delta']:+g}")
            lines.append(f"| {r['name']} | {_fmt_metric(r['key'], r['before'])} | "
                         f"{_fmt_metric(r['key'], r['after'])} | {delta} | {mark[r['verdict']]} |")
    else:
        lines += ["| 指标 | 数值 |", "| --- | ---: |"]
        for key, (name, _, _) in METRICS.items():
            if metrics.get(key) is not None:
                lines.append(f"| {name} | {_fmt_metric(key, metrics[key])} |")

    detail = []
    for p in card.get("pages") or []:
        notes = []
        if p["position_script"] or p["position_note"]:
            notes.append("位置词")
        if p["meta_script"]:
            notes.append("元话语")
        if p["severe_over"]:
            notes.append(f"超预算 {p['chars']}/{p['budget']}")
        if p["under"]:
            notes.append(f"讲不够 {p['chars']}/{p['budget']}")
        if p["unsourced_numbers"]:
            notes.append("无出处数字 " + "、".join(p["unsourced_numbers"][:5]))
        if p["speech_symbols"]:
            notes.append("符号 " + " ".join(p["speech_symbols"]))
        if notes:
            detail.append(f"| {p['page']} | {'；'.join(notes)} |")
    if detail:
        lines += ["", "## 逐页", "", "| 页 | 情况 |", "| ---: | --- |", *detail]

    verdicts = (card.get("judge") or {}).get("pages") or []
    if verdicts:
        lines += ["", "## 模型裁判", "", "| 页 | 忠实度 | 口语化 | 有效打分次数 |", "| ---: | ---: | ---: | ---: |"]
        for v in verdicts:
            lines.append(f"| {v['page']} | {_fmt(v.get('faithful'))} | {_fmt(v.get('spoken'))} | {v['votes']} |")
    return "\n".join(lines) + "\n"


def eval_dir(title: str) -> Path:
    return paths.DEFAULT_WORK_DIR / "evals" / (re.sub(r'[\\/:*?"<>|]', "_", title) or "untitled")


def load_card(path: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) and isinstance(data.get("metrics"), dict) else None


# ---------------------------------------------------------------- 命令行

EXIT_REGRESSION = 1
EXIT_USAGE = 2


def _judge_client(budget_cny: float, title: str):
    """按界面保存的服务商配置起一个文本模型客户端；调用照常记进成本账本。"""
    from . import providers, store
    from .llm import LLMClient

    resolved = providers.resolve()
    if not resolved.api_key:
        return None, None
    run_id = "eval-" + time.strftime("%Y%m%d-%H%M%S")
    client = LLMClient(resolved.api_key, resolved.base_url, thinking=resolved.thinking,
                       budget_cny=budget_cny,
                       recorder=lambda call: store.record_call(call, run_id=run_id, course=title))
    client.stage = JUDGE_STAGE
    return client, resolved.text_model


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m backend.evals",
                                 description="给一次生成的产物打记分卡，并和基线比较")
    ap.add_argument("output", help="产物目录（课程名，或 output/ 下的路径）")
    ap.add_argument("--baseline", default="",
                    help="基线记分卡的路径；写 auto 用这门课上次存的基线")
    ap.add_argument("--save-baseline", action="store_true", help="把这次的记分卡存成基线")
    ap.add_argument("--judge", type=int, default=0, metavar="N",
                    help="抽 N 页让文本模型打分（要花钱，默认不做）")
    ap.add_argument("--budget-cny", type=float, default=0.5, help="模型裁判的花费上限（元）")
    ap.add_argument("--out", default="", help="记分卡写到哪个目录（默认 .work/evals/<课程>/）")
    ap.add_argument("--quiet", action="store_true")
    args = ap.parse_args(argv)

    directory = paths.resolve_output(args.output)
    if not directory.is_dir() and (paths.DEFAULT_OUT_DIR / args.output).is_dir():
        directory = paths.DEFAULT_OUT_DIR / args.output      # 只写课程名也行
    report_path = directory / "report.json"
    try:
        report = json.loads(report_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        print(f"读不到 {report_path}：{e}", file=sys.stderr)
        return EXIT_USAGE
    try:
        quality = json.loads((directory / "quality.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        quality = None

    card = score(report, quality)
    title = card["title"] or directory.name
    card["title"] = title
    out_dir = Path(args.out) if args.out else eval_dir(title)

    if args.judge > 0:
        from .llm import BudgetExceeded

        client, model = _judge_client(args.budget_cny, title)
        if client is None:
            print("模型裁判需要先在设置页配置服务商。", file=sys.stderr)
            return EXIT_USAGE
        sample = sample_pages(report.get("pages") or [], args.judge)
        try:
            result = judge(sample, lambda p: client.chat_text(
                model, p, temperature=0.3, max_tokens=200))
        except BudgetExceeded as e:
            print(f"模型裁判花到上限已停：{e}", file=sys.stderr)
            result = None
        if result:
            card["judge"] = result
            card["metrics"]["judge_faithful"] = result["faithful"]
            card["metrics"]["judge_spoken"] = result["spoken"]
            card["judge"]["cost_cny"] = round(client.spent_cny, 4)

    rows = None
    if args.baseline:
        base_path = out_dir / "baseline.json" if args.baseline == "auto" else Path(args.baseline)
        baseline = load_card(base_path)
        if baseline is None:
            print(f"没有可用的基线：{base_path}", file=sys.stderr)
            return EXIT_USAGE
        rows = compare(card, baseline)
        card["baseline"] = {"path": str(base_path), "at": baseline.get("at")}
        card["comparison"] = rows

    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    markdown = render_markdown(card, rows)
    (out_dir / f"{stamp}.json").write_text(
        json.dumps(card, ensure_ascii=False, indent=2), encoding="utf-8")
    (out_dir / f"{stamp}.md").write_text(markdown, encoding="utf-8")
    if args.save_baseline:
        (out_dir / "baseline.json").write_text(
            json.dumps(card, ensure_ascii=False, indent=2), encoding="utf-8")

    if not args.quiet:
        print(markdown)
        print(f"记分卡：{out_dir / (stamp + '.md')}")
        if args.save_baseline:
            print(f"已存为基线：{out_dir / 'baseline.json'}")

    bad = regressions(rows or [])
    if bad:
        print("退步的指标：" + "、".join(r["name"] for r in bad), file=sys.stderr)
        return EXIT_REGRESSION
    return 0
