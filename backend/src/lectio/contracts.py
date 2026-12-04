"""输出规则：模型写完之后程序再查一遍，违规就带着原因让它重写一次。

为什么需要
----------
提示词里的「禁止出现『这一页』」只是**请求**。实测 deepseek-flash 跑第 1 章，
衔接阶段照样写出「前一页讲了…」「这一页我们来看…」——这些话会原样进讲稿、被念出来。
清洗函数（`textutil.clean_note`）只能删固定的符号，删不了一句话里的措辞。

做法（借自 wenflow 的「字段契约 + 违规回灌」）：

1. 每个阶段有一组**能用程序判定**的规则（禁用说法、长度范围、单行）；
2. 违规时把「哪条不合格」写在原提示词**后面**再问一次（写在后面是为了不破坏前缀缓存）；
3. 只重试一次。重试后违规更少才采用，否则留用第一版——重写本身也会翻车；
4. 仍然违规的条目记在这一页上（`Slide.contract_issues`），进报告，由人复核。

这里**不判断内容对不对**（编造、遗漏归质量自检 P7 管），只管形式上查得出来的东西。
"""

from __future__ import annotations

import json
import re

from .pacing import PAUSE_MARK, count_spoken_chars
from .textutil import speech_symbols

#: 指着幻灯片说话的词：念出来听众不知道「这一页」是哪一页
POSITION_WORDS = ("前一页", "上一页", "后一页", "下一页", "这一页", "本页", "这页",
                  "上一节课", "下一节课", "前面的幻灯片", "如图所示")

#: 讲稿里的元话语：直接讲内容就好，不要提素材本身
META_WORDS = ("讲义", "PPT", "幻灯片", "文字层")

#: 课堂套话
GREETINGS = ("大家好", "同学们好", "这节课", "下节课再见")

#: 防御性打补丁与空泛升华套话（除非原文自带，否则触发精简重写）
DEFENSIVE_PHRASES = (
    "这里有一点要特别说清楚",
    "这里有一点容易弄混",
    "并不是凭空冒出",
    "不是凭空冒出",
    "把这一点想明白",
    "放一块儿看就很清楚",
    "放在一起看就很清楚",
)

#: 同义复述垫词：单页出现 2 次及以上（且原文未出现）时触发精简
REPHRASE_FILLERS = ("说白了", "换句话说", "也就是说", "说到底")

#: 衔接阶段只写过渡句（开头、结尾各最多一句），一句超过这么多字就不要它。
#: 提示词里写的是 40 字，这里放宽一点，免得为几个字丢掉一句好的过渡。
TRANSITION_MAX_CHARS = 60

#: 成稿检查一次最多删掉多少比例的句子；超过就带着问题整页重写一次
SCRIPT_CHECK_MAX_DROP = 0.4
SCRIPT_CHECK_KINDS = ("编造", "扯远", "凑字数")

TOPIC_MAX_CHARS = 60

#: 朗读稿相对讲稿的字数范围：算式念出来会变长，但整段不该差太多
SPEECH_MIN_RATIO = 0.85
SPEECH_MAX_RATIO = 1.6


def _found(text: str, words: tuple[str, ...]) -> list[str]:
    return [w for w in words if w in text]


def check_note(text: str) -> list[str]:
    """阶段① 讲义初稿。"""
    issues = []
    hit = _found(text, POSITION_WORDS)
    if hit:
        issues.append(f"出现了指着页面说话的词：{'、'.join(hit)}。请直接讲内容")
    hit = _found(text, GREETINGS)
    if hit:
        issues.append(f"出现了课堂套话：{'、'.join(hit)}")
    return issues


def check_topic(text: str) -> list[str]:
    """阶段② 主题：一句话。"""
    t = (text or "").strip()
    issues = []
    if "\n" in t:
        issues.append("主题只能有一行")
    if len(t) > TOPIC_MAX_CHARS:
        issues.append(f"主题太长（{len(t)} 字），请压到 {TOPIC_MAX_CHARS} 字以内的一句话")
    return issues


_TRANSITION_RE = re.compile(r"^\s*(开头|结尾)\s*[：:]\s*(.*?)\s*$", re.MULTILINE)


def parse_transitions(text: str) -> tuple[str, str] | None:
    """读出阶段③ 的两行「开头：……」「结尾：……」。写「无」的那一行返回空串；格式不对返回 None。

    以前让模型把整段讲义改写一遍、再查长度比例，正文还是会被换说法、补内容。
    现在模型只写过渡句，正文由程序原样拼回去（`compose_transitions`），一个字都动不了。
    """
    found: dict[str, str] = {}
    for m in _TRANSITION_RE.finditer(text or ""):
        found.setdefault(m.group(1), m.group(2).strip().strip("「」“”\"'"))
    if not found:
        return None

    def clean(sentence: str) -> str:
        return "" if sentence.strip("（）()。.！!　 ") in ("", "无", "不需要", "无需") else sentence

    return clean(found.get("开头", "")), clean(found.get("结尾", ""))


def _transition_issues(label: str, sentence: str) -> list[str]:
    issues = []
    if len(sentence) > TRANSITION_MAX_CHARS:
        issues.append(f"{label}的过渡句太长（{len(sentence)} 字），一句话、40 字以内")
    if re.search(r"[。！？!?；;].", sentence):
        issues.append(f"{label}只能写一句话")
    hit = _found(sentence, POSITION_WORDS)
    if hit:
        issues.append(f"{label}出现了指着页码说话的词：{'、'.join(hit)}。"
                      f"请改成直接说出前面讲过或接下来要讲的那件事")
    hit = _found(sentence, GREETINGS)
    if hit:
        issues.append(f"{label}出现了课堂套话：{'、'.join(hit)}")
    return issues


def check_transitions(text: str) -> list[str]:
    """阶段③ 衔接：只写开头、结尾两句过渡，不用位置词。"""
    parsed = parse_transitions(text)
    if parsed is None:
        return ["没有按格式输出。只输出两行：「开头：……」「结尾：……」，不需要过渡就写「无」"]
    issues: list[str] = []
    for label, sentence in zip(("开头", "结尾"), parsed):
        if sentence:
            issues += _transition_issues(label, sentence)
    return issues


def usable_transitions(text: str) -> tuple[str, str]:
    """能用的过渡句：格式不对就都不要，哪一句不合规就丢掉那一句。"""
    parsed = parse_transitions(text)
    if parsed is None:
        return "", ""
    head, tail = parsed
    return (head if head and not _transition_issues("开头", head) else "",
            tail if tail and not _transition_issues("结尾", tail) else "")


def compose_transitions(note: str, head: str, tail: str) -> str:
    """把过渡句接在讲义前后，各占一段；讲义正文原样不动。"""
    return "\n\n".join(part for part in (head.strip(), (note or "").strip(), tail.strip()) if part)


def split_sentences(text: str) -> list[str]:
    """按句末标点切句，句末后面的停顿标记跟着前一句。`"".join(结果)` 就是原文。"""
    out: list[str] = []
    for piece in re.findall(r"[^。！？!?；;\n]*(?:[。！？!?；;]+|\n|$)", text or ""):
        if not piece:
            continue
        lead = re.match(r"\s*(?:\[\s*停顿\s*\]\s*)+", piece)
        if lead and out:
            out[-1] += lead.group(0)
            piece = piece[lead.end():]
        if not piece:
            continue
        if not piece.strip() and out:
            out[-1] += piece
            continue
        out.append(piece)
    return out


def parse_script_check(text: str, count: int) -> dict[int, str]:
    """读成稿检查的回答：`{"delete": [{"no": 3, "why": "扯远"}]}` → `{3: "扯远"}`（编号从 1 开始）。

    回答不是 JSON、编号越界都当没查出问题：检查本身出错时不能乱删讲稿。
    """
    m = re.search(r"\{.*\}", text or "", flags=re.DOTALL)
    if not m:
        return {}
    try:
        data = json.loads(m.group(0))
    except ValueError:
        return {}
    items = data.get("delete") if isinstance(data, dict) else None
    out: dict[int, str] = {}
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict):
            continue
        try:
            no = int(item.get("no"))
        except (TypeError, ValueError):
            continue
        why = str(item.get("why") or "").strip()
        if 1 <= no <= count:
            out[no] = why if why in SCRIPT_CHECK_KINDS else "扯远"
    return out


def cap_pauses(text: str, max_pauses: int = 2) -> str:
    """将讲稿中的 `[停顿]` 收敛到不超过 `max_pauses` 个（保留前 `max_pauses` 个，其余去除）。"""
    if not text or max_pauses < 0 or text.count(PAUSE_MARK) <= max_pauses:
        return text
    kept = 0

    def _replace(match: re.Match[str]) -> str:
        nonlocal kept
        kept += 1
        return match.group(0) if kept <= max_pauses else ""

    return re.sub(re.escape(PAUSE_MARK), _replace, text)


def check_script(text: str, max_pauses: int = 2, source: str = "") -> list[str]:
    """阶段④ 口播讲稿：是念出来的话。

    `source` 是这一页的素材（讲义 + 文字层原文）。元话语的词如果素材里本来就有
    （比如一门讲多媒体的课，正文就在讲「PPT 演示文稿」），那是内容，不算违规。
    """
    issues = []
    hit = _found(text, POSITION_WORDS)
    if hit:
        issues.append(f"出现了指着页面说话的词：{'、'.join(hit)}。念出来听众不知道指哪里，请直接讲内容")
    hit = [w for w in _found(text, META_WORDS) if w not in source]
    if hit:
        issues.append(f"出现了元话语：{'、'.join(hit)}。不要提素材本身，直接把内容讲出来")
    hit = _found(text, GREETINGS)
    if hit:
        issues.append(f"出现了课堂套话：{'、'.join(hit)}")
    pauses = text.count(PAUSE_MARK)
    if pauses > max_pauses:
        issues.append(f"停顿标记有 {pauses} 个，最多 {max_pauses} 个")
    if re.search(r"^\s*(#{1,6}\s|[-*+]\s)", text, flags=re.MULTILINE):
        issues.append("出现了 Markdown 符号，讲稿是念出来的，不要标题和列表")
    def_hit = [w for w in _found(text, DEFENSIVE_PHRASES) if w not in source]
    if def_hit:
        issues.append(f"出现了防御性打补丁或空泛总结套话：{'、'.join(def_hit)}。请删除铺垫，正面直述")
    filler_hits = [w for w in REPHRASE_FILLERS if w not in source and text.count(w) > 0]
    filler_total = sum(text.count(w) for w in filler_hits)
    if filler_total >= 2:
        issues.append(f"单页反复使用同义复述垫词（{'、'.join(filler_hits)}，共 {filler_total} 次）。一句话讲清即止，不要换措辞重说")
    return issues


def _written_len(text: str) -> int:
    """写出来有多少个字符（不算空白和停顿标记）。

    这里**不能用口播字数**：`count_spoken_chars` 把 `1024` 整串算 1 个字，
    改成「一零二四」就成了 4 个字，一段带两条算式的讲稿会被算成「长了 88%」（实测）。
    按字符数比，`1024*768` 和「一零二四乘以七六八」是同一个量级。
    """
    return len(re.sub(r"\s", "", (text or "").replace(PAUSE_MARK, "")))


def speech_ratio(text: str, original: str) -> float:
    return _written_len(text) / max(1, _written_len(original))


def speech_length_ok(text: str, original: str) -> bool:
    """朗读稿的篇幅是否还在讲稿的合理范围内（超出多半是丢了内容或在扩写）。"""
    if not _written_len(original):
        return True
    return SPEECH_MIN_RATIO <= speech_ratio(text, original) <= SPEECH_MAX_RATIO


def check_speech(text: str, original: str) -> list[str]:
    """阶段⑤ 朗读稿：符号都改成了读法，其余不动。"""
    issues = []
    left = sorted(set(speech_symbols(text)))
    if left:
        issues.append(f"还有念不出来的符号：{' '.join(left)}。请用文字把意思说出来")
    if not speech_length_ok(text, original):
        issues.append(f"字数变成了原来的 {speech_ratio(text, original):.0%}，只改符号和算式的读法，其余内容不要增删")
    if re.search(r"^\s*(#{1,6}\s|[-*+]\s)", text, flags=re.MULTILINE):
        issues.append("出现了 Markdown 符号")
    return issues


def within_budget(text: str, char_budget: int, low: float, high: float) -> bool:
    """讲稿字数是否落在预算的允许区间里（没有预算时算通过）。"""
    if not char_budget:
        return True
    chars = count_spoken_chars(text)
    return char_budget * low <= chars <= char_budget * high


def feedback(issues: list[str], previous: str) -> str:
    """接在原提示词后面的重写要求。"""
    lines = "\n".join(f"- {item}" for item in issues)
    return ("\n\n【上一次的输出不合格，请改正后重新输出完整内容】\n"
            f"{lines}\n"
            "其余要求不变；只输出改正后的正文，不要解释改了什么。\n\n"
            f"【上一次的输出】\n{previous}")
