"""习题：按讲义出单选 / 多选 / 判断题，落成一门课一个 `习题.json`，导出 Excel。

链路（计划书 8.5）::

    选范围（页区间）+ 各题型题量
      ↓ 取这些页的讲义拼成上下文
      ↓ 每个题型调一次模型（P5 提示词，要求只输出 JSON）
      ↓ 严格解析；解析不出来重试一次并追加「仅输出 JSON」
      ↓ 逐题校验（选项、答案、页码），和已有题目去重
      ↓ 写进 习题.json，默认未审核
      ↓ 老师逐题审核 / 改 / 删 → 导出已审核的题

模型给的题一律当草稿：`reviewed` 默认 False，导出只带老师确认过的。

知识点（`knowledge.py`，知识图谱里节下面那一级）：
- 出题时这一章已经有知识点，就把清单（按节列名字和页码）交给模型，`knowledge_points` 只许从里面选 1～3 个；
  回来再校验一遍：不在清单里的名字丢掉，全丢光就按出处页落在哪些知识点的页码里补上（`link_by_pages`）。
  还没生成知识点时照旧，由模型自由写。
- 已经出好的题用 `link_knowledge` 补一次关联：全部题目和清单一次交给模型，只改 `knowledge_points`。
- 显示和导出时再用 `resolve_points` 把每道题的名字对到图谱上（接口里是 `graph_points`），不调模型：
  知识图谱之前出的题、知识点重新生成过的题，标签也和图谱一致，点了能翻到那个知识点的页。
"""
from __future__ import annotations

import ast
import concurrent.futures as futures
from difflib import SequenceMatcher
import io
import json
import math
import os
import re
import subprocess
import sys
import time
import uuid
import zipfile
from pathlib import Path
from typing import Any, Sequence
from xml.sax.saxutils import escape

from . import knowledge as _knowledge
from . import net as _net
from . import pacing as _pacing
from . import prompts
from . import providers as _providers
from . import store as _store
from .llm import BudgetExceeded, LLMClient
from .pacing import _valid_section

EXERCISE_FILE = "习题.json"

#: 题型 → 界面与 Excel 里的叫法
TYPE_LABELS = {
    "single": "单选题",
    "multiple": "多选题",
    "judge": "判断题",
    "blank": "填空题",
    "short": "简答题",
}
_BLANK_MARKER_RE = re.compile(r"_{2,}|[（(]\s*[)）]|【\s*】")
#: 一次最多出多少道（每个题型）
MAX_PER_TYPE = 30
#: 按知识点定量出题时，单知识点单题型上限与单次总上限
MAX_PER_POINT_TYPE = 20
MAX_QUOTA_TOTAL = 120
QUOTA_BATCH_MAX_POINTS = 6
QUOTA_BATCH_MAX_QUESTIONS = 18
QUOTA_MAX_WORKERS = 4
#: 上下文最多放多少字的讲义；超了按页均匀抽，保证范围内每一段都出得到题
MAX_CONTEXT_CHARS = 24000
#: 有知识点清单时，每道题最多挂几个知识点
MAX_LINKED_POINTS = 3
AVOID_PROMPT_LIMIT = 60
EXPLANATION_BATCH_SIZE = 12
SAME_KIND_DUP_RATIO = 0.84
CROSS_KIND_DUP_RATIO = 0.90
SAME_KIND_BIGRAM_RATIO = 0.62
CROSS_KIND_BIGRAM_RATIO = 0.78
EMBED_SAME_KIND_RATIO = 0.86
EMBED_CROSS_KIND_RATIO = 0.90
_DEDUP_MIN_LEN = 10
_CROSS_KIND_MIN_LEN = 14
_STEM_BOILERPLATE_RE = re.compile(
    r"下列关于|以下关于|关于|说法正确的是|说法错误的是|描述正确的是|描述错误的是|"
    r"叙述正确的是|叙述错误的是|正确的是|错误的是|下列哪项|以下哪项|哪一项|"
    r"下列说法中|以下说法中|下列说法|以下说法|叙述中|属于|的是"
)

_FENCE = re.compile(r"^```[a-zA-Z]*\s*|\s*```$")
_PAGE_WORDS = re.compile(
    r"第\s*[0-9一二三四五六七八九十百]+\s*页|(?:讲义|课件|幻灯片)\s*[0-9一二三四五六七八九十百]+|本页|上一页|下一页|该页"
)
_VISUAL_REF_RE = re.compile(
    r"如图所示|如下图所示|如上图所示|见下图|见上图|见图|下图|上图|图中所示|根据图示|看图|此图|该图"
    r"|如表所示|见下表|见上表|见表|下表|上表|如下表|以下表格|上述表格|右侧图|左侧图"
)
_SNIPPET_REF_RE = re.compile(
    r"(?:执行|运行|阅读|分析|观察|根据|按照|给定|已知|对于)\s*(?:如下|以下|下面|上述|上面|这段|该段|某段)?\s*(?:的)?\s*(?:Python\s*)?(?:代码|程序|语句|指令序列|指令|代码段|代码片段|函数代码|算法步骤|伪代码)"
    r"|(?:如下|以下|下面|上述|上面)\s*(?:的)?\s*(?:Python\s*)?(?:代码段|代码片段|指令序列|程序片段|伪代码)"
)
_CONCRETE_SNIPPET_RE = re.compile(
    r"`[^`]{2,}`"
    r"|==|!=|<=|>=|\+=|-=|\*=|/=|->|→"
    r"|[A-Za-z_][A-Za-z0-9_]*\s*=\s*\S"
    r"|[A-Za-z_][A-Za-z0-9_]*\s*\([^)]*\)"
    r"|\[[^\]\n]{1,}\]"
    r"|\{[^\}\n]{1,}\}"
    r"|\b(?:def|for|while|if|elif|else|return|import|class|try|except|lambda|print|input|range|len|MOV|ADD|SUB|LOAD|STORE|PUSH|POP|JMP|CMP)\b"
    r"|①.*②"
)
_TRIVIAL_EXPLANATION_RE = re.compile(r"^(?:选?\s*[A-Da-d]+|正确|错误|对|错|略|无|如题(?:所述)?)[。.!！]?$")
_MONOLOGUE_EXPLANATION_RE = re.compile(
    r"我(?:选择|改|设置|仔细看|决定|重新|可以自由|来重新|将(?:题目|选项|答案))"
    r"|让我(?:重新|仔细|再)"
    r"|等等[，,：:。？?!！]"
    r"|重新计算|重新设计|算了[，,。！!]"
    r"|题目(?:有误|设计有误|无效)|需要(?:修正|修改)|说明题目"
    r"|选项中(?:没有|未提供)|选项未提供"
    r"|为了(?:有错误题|符合已写|符合选项|生成有效)"
    r"|改题目为|修改选项|保留原题|所以最终题目"
    r"|设置\s*answer|答案应为|实际上[，,]?正确答案应为"
    r"|改为\s*[a-dA-D](?:[^a-zA-Z0-9_]|$)"
    r"|答案\s*[a-dA-D]\s*[。，,；;]?\s*解析[：:]"
    r"|(?:但|而)材料(?:写|中|给)|材料中(?:例子|写)"
    r"|为什么[？?]\s*因为|但实际输出是[^。！？?\n]{0,20}[？?]"
)
_EXPLANATION_MD_BOLD_RE = re.compile(r"(?<![A-Za-z0-9_])\*\*(?!\s)([^*\n]{1,60}?)(?<!\s)\*\*(?![A-Za-z0-9_])")
_EXPLANATION_MD_HEADING_RE = re.compile(r"(?m)^[ \t]*#{1,4}[ \t]+")
_EXPLANATION_MD_FENCE_RE = re.compile(r"(?m)^[ \t]*`{3,}[A-Za-z0-9_-]*[ \t]*\n?")
_EXPLANATION_INLINE_CODE_RE = re.compile(r"`([^`\n]{1,80})`")
_CONCLUDE_TRUE_RE = re.compile(
    r"(?:因此|所以|故|综上)\s*(?:该说法|原说法|原题|本题|说法|表述|判断|结论|输出[^\s，。]{0,12})?(?<!不)(?<!非)(?<!未)正确$"
)
_CONCLUDE_FALSE_RE = re.compile(
    r"(?:因此|所以|故|综上)\s*(?:该说法|原说法|原题|本题|说法|表述|判断|结论|题目)?(?:是|为)?(?<!无)(?<!不)(?<!没有)(?<!非)错误$"
)
_CODE_TOKEN_RE = re.compile(
    r"//|\*\*|==|!=|<=|>=|\+=|-=|\*=|/=|\d+(?:\.\d+)?|[+\-*/%<>=#]|[a-zA-Z_][a-zA-Z0-9_]*"
)
_GENERIC_EN_TOKENS = frozenset({"python", "true", "false", "a", "b", "c", "d"})
_NEGATION_RE = re.compile(r"不包括|不属于|不正确|错误的是|不是|不能|不可以|不会|无需|不符合|不合法|不具有")
_FORBIDDEN_EVAL_CALLS = frozenset({
    "input", "open", "eval", "exec", "compile", "__import__", "breakpoint",
    "help", "dir", "globals", "locals", "vars", "getattr", "setattr", "delattr",
    "id", "hash", "memoryview",
})
_ERROR_QUESTION_RE = re.compile(r"报错|异常|错误类型|语法错误|无法运行|出错|抛出|Error|Exception")
_OUTPUT_QUESTION_RE = re.compile(r"输出结果|运行结果|打印结果|显示结果|输出(?:为|是)|的值(?:为|是|等于)|计算结果(?:为|是|等于)")
_TRUE_FALSE_CLAIM_RE = re.compile(
    r"(?:输出结果|运行结果|打印结果|显示结果|的值|的结果)\s*(?<!不)(?:是|为|等于)\s*([^\s，,。？?\n]+(?:\s+[^\s，,。？?\n]+){0,3}?)\s*[。？?]?$"
)
_EXPR_STATEMENT_RE = re.compile(
    r"表达式\s*`?([A-Za-z0-9_+\-*/%()\[\]{}'\".,:<>=!~&|^\s]{2,80}?)`?\s*的(?:计算结果|结果|值|返回值|输出)"
)
_INLINE_ASSIGN_RE = re.compile(
    r"(?:已知|设|若|当)?(?:整数|浮点数|字符串|列表|变量|元组|字典|集合)?\s*([A-Za-z_][A-Za-z0-9_]*\s*=\s*(?:'[^']*'|\"[^\"]*\"|\[[^\]]*\]|\([^)]*\)|\{[^}]*\}|-?\d+(?:\.\d+)?|True|False|None))"
)
_PROSE_OPTION_RE = re.compile(r"[\u4e00-\u9fff]{5,}")
_MAX_SNIPPET_VERIFY_SECONDS = 0.8
_TEMPLATE_LITERAL_RE = re.compile(
    r"`[^`]*`|'[^']*'|\"[^\"]*\"|<[^>]+>|\b-?\d+(?:\.\d+)?\b|[A-Za-z_][A-Za-z0-9_]*\([^)]*\)"
)
_EXPLANATION_META_RE = re.compile(
    r"(?:根据|按照|依据|结合|如|由)?"
    r"(?:"
    r"【?\s*(?:讲义|课件|幻灯片|教材)\s*第?\s*\d+\s*[页】]?\s*(?:内容)?(?:指出|提到|所述|可知|说明|显示|介绍|记载|写到|中指出|中提到)"
    r"|【?\s*(?:讲义|课件|幻灯片)\s*第?\s*[一二三四五六七八九十百]+\s*[页】]?\s*(?:内容)?(?:指出|提到|所述|可知|说明|显示)"
    r"|【\s*(?:讲义|课件|幻灯片)\s*\d+\s*】\s*(?:指出|提到|所述|可知|说明|显示)?"
    r"|(?:讲义|课件|幻灯片)\s*(?:内容)?(?:指出|提到|所述|可知|说明|显示|中指出|中提到)"
    r"|(?:根据|如)(?:讲义|课件|幻灯片)(?:第?\s*\d+\s*页?)?(?:内容)?"
    r"|第\s*[0-9一二三四五六七八九十百]+\s*页(?:讲义|课件|幻灯片)?(?:内容)?(?:指出|提到|所述|可知|说明|显示)"
    r")"
    r"[，,：:\s]*"
)
_SQUEEZE = re.compile(r"[\s，,。.；;：:、！!？?（）()《》“”\"'‘’\-—·]+")
_JUDGE_OPTIONS = {"a": "正确", "b": "错误"}
_TRUE_WORDS = {"正确", "对", "true", "t", "√", "是"}
_FALSE_WORDS = {"错误", "错", "false", "f", "×", "否"}

_TOC_TITLE_RE = re.compile(r"^\s*(?:本[章节课]|课程|章节)?目\s*录\s*$", re.MULTILINE)
_CHAPTER_ENUM_RE = re.compile(r"第[一二三四五六七八九十百\d]+章")
_SECTION_ENUM_RE = re.compile(r"(?<!\d)\d{1,2}\.\d{1,2}(?:\.\d{1,2})?(?!\d)")
_COVER_HINT_RE = re.compile(
    r"特色教材|参考教材|普通高等教育|高等学校.*教材|主讲人?|授课教师|出版社|谢谢观看|感谢聆听"
)


def clean_explanation(text: Any) -> str:
    """剥除解析中泄露的内部讲义/页码引用与 Markdown 标记，并折叠空行以兼容学习通导出。"""
    raw = str(text or "").replace("\r\n", "\n").strip()
    if not raw:
        return ""
    cleaned = _EXPLANATION_META_RE.sub("", raw)
    cleaned = _EXPLANATION_MD_FENCE_RE.sub("", cleaned)
    cleaned = _EXPLANATION_MD_HEADING_RE.sub("", cleaned)
    cleaned = _EXPLANATION_MD_BOLD_RE.sub(r"\1", cleaned)
    cleaned = _EXPLANATION_INLINE_CODE_RE.sub(r"\1", cleaned)
    cleaned = re.sub(r"^[，,。；;：:\s]+", "", cleaned)
    cleaned = re.sub(r"([，,；;。！？!?])[，,；;：:]+", r"\1", cleaned)
    cleaned = re.sub(r"\n[ \t]*\n+", "\n", cleaned)
    return cleaned.strip()


def _stem_has_concrete_snippet(stem: str) -> bool:
    if _CONCRETE_SNIPPET_RE.search(stem):
        return True
    lines = [line.strip() for line in stem.splitlines() if line.strip()]
    if len(lines) >= 2:
        return True
    if re.search(r"(?:1|①)\s*[.、:：)].*(?:2|②)\s*[.、:：)]", stem):
        return True
    return False


def check_stem_self_contained(stem: str) -> str | None:
    """拦截引用了未附带图表或悬空代码/指令序列的残缺题干。"""
    text = (stem or "").strip()
    if not text:
        return "题干为空"
    if _VISUAL_REF_RE.search(text):
        return "题干引用了未附带的图表"
    if _SNIPPET_REF_RE.search(text) and not _stem_has_concrete_snippet(text):
        return "题干引用了代码或指令序列但未给出完整内容"
    return None


def check_explanation_clean(
    explanation: str,
    *,
    kind: str = "",
    answer: Any = None,
    allow_short_note: bool = False,
) -> str | None:
    """拦截泄露模型草稿独白、过度反问或与判断题答案自相矛盾的解析。"""
    text = (explanation or "").strip()
    if not text:
        return None
    if not allow_short_note and _TRIVIAL_EXPLANATION_RE.match(text):
        return "答案解析过于简略"
    if _MONOLOGUE_EXPLANATION_RE.search(text):
        return "答案解析包含模型草稿或改题自言自语"
    if len(re.findall(r"[？?]", text)) >= 3:
        return "答案解析包含过多反问自辩，不像面向学生的正式解析"
    if kind == "judge" and answer in {"a", "b"}:
        main_body = re.split(r"\n+\s*(?:易错提醒|常见误区|注意(?:事项)?)[：:]", text, maxsplit=1)[0].strip() or text
        parts = [seg.strip() for seg in re.split(r"[。！？!?\n]+", main_body) if seg.strip()]
        tail = parts[-1] if parts else ""
        if answer == "b" and _CONCLUDE_TRUE_RE.search(tail):
            return "判断题答案与解析结论自相矛盾"
        if answer == "a" and _CONCLUDE_FALSE_RE.search(tail):
            return "判断题答案与解析结论自相矛盾"
    return None


_SAFE_AST_NODES = (
    ast.Module, ast.Assign, ast.AugAssign, ast.Expr, ast.If, ast.For, ast.While,
    ast.Break, ast.Continue, ast.Pass, ast.FunctionDef, ast.Return, ast.arguments, ast.arg,
    ast.Constant, ast.Name, ast.Load, ast.Store,
    ast.BinOp, ast.UnaryOp, ast.BoolOp, ast.Compare, ast.IfExp,
    ast.Add, ast.Sub, ast.Mult, ast.Div, ast.FloorDiv, ast.Mod, ast.Pow,
    ast.BitAnd, ast.BitOr, ast.BitXor, ast.LShift, ast.RShift,
    ast.UAdd, ast.USub, ast.Not, ast.Invert, ast.And, ast.Or,
    ast.Eq, ast.NotEq, ast.Lt, ast.LtE, ast.Gt, ast.GtE, ast.In, ast.NotIn, ast.Is, ast.IsNot,
    ast.List, ast.Tuple, ast.Set, ast.Dict, ast.Subscript, ast.Slice,
    ast.Call, ast.keyword, ast.Attribute, ast.JoinedStr, ast.FormattedValue,
    ast.ListComp, ast.SetComp, ast.DictComp, ast.comprehension,
)
_SAFE_BUILTIN_NAMES = frozenset({
    "print", "abs", "all", "any", "bin", "bool", "chr", "dict", "divmod",
    "enumerate", "float", "frozenset", "hex", "int", "len", "list",
    "max", "min", "oct", "ord", "pow", "range", "reversed", "round",
    "set", "sorted", "str", "sum", "tuple", "zip",
})
_SAFE_STR_METHODS = frozenset({
    "lower", "upper", "title", "capitalize", "swapcase", "strip", "lstrip", "rstrip",
    "split", "rsplit", "splitlines", "join", "replace", "find", "rfind", "index",
    "rindex", "count", "startswith", "endswith", "isdigit", "isalpha", "isalnum",
    "isspace", "islower", "isupper", "zfill", "center", "ljust", "rjust",
})
_SAFE_LIST_METHODS = frozenset({
    "append", "extend", "insert", "pop", "remove", "reverse", "sort", "clear", "copy", "count", "index",
})
_SAFE_DICT_METHODS = frozenset({
    "get", "keys", "values", "items", "pop", "update", "setdefault", "clear", "copy",
})
_SAFE_SET_METHODS = frozenset({
    "add", "remove", "discard", "pop", "clear", "copy", "union", "intersection",
    "difference", "symmetric_difference", "issubset", "issuperset",
})
_SAFE_TUPLE_METHODS = frozenset({"count", "index"})
_ALL_SAFE_METHODS = (
    _SAFE_STR_METHODS | _SAFE_LIST_METHODS | _SAFE_DICT_METHODS | _SAFE_SET_METHODS | _SAFE_TUPLE_METHODS
)

_MAX_AST_NODES = 250
_MAX_EVAL_STEPS = 2000
_MAX_EVAL_DEPTH = 16
_MAX_EVAL_CONTAINER = 2048
_MAX_EVAL_OUTPUT = 1024
_MAX_EVAL_INT_BITS = 4096


class _EvalAbort(Exception):
    pass


class _EvalBreak(Exception):
    pass


class _EvalContinue(Exception):
    pass


class _EvalReturn(Exception):
    def __init__(self, value: Any) -> None:
        super().__init__()
        self.value = value


def _is_safe_pure_python(code: str) -> tuple[bool, bool]:
    """严格 AST 节点与符号白名单校验：禁止导入、双下划线属性、危险内建与动态调用。"""
    if not code or len(code) > 4000:
        return False, False
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return False, False
    if not tree.body:
        return False, False
    has_print = False
    nodes = list(ast.walk(tree))
    if len(nodes) > _MAX_AST_NODES:
        return False, False
    for node in nodes:
        if not isinstance(node, _SAFE_AST_NODES):
            return False, False
        if isinstance(node, ast.Name) and node.id.startswith("__"):
            return False, False
        if isinstance(node, ast.Name) and node.id in _FORBIDDEN_EVAL_CALLS:
            return False, False
        if isinstance(node, ast.Attribute):
            if node.attr.startswith("_") or node.attr not in _ALL_SAFE_METHODS:
                return False, False
        if isinstance(node, ast.FunctionDef):
            if node.decorator_list or node.name.startswith("_"):
                return False, False
        if isinstance(node, ast.Call):
            fn = node.func
            if isinstance(fn, ast.Name):
                if fn.id in _FORBIDDEN_EVAL_CALLS or fn.id.startswith("__"):
                    return False, False
                if fn.id == "print":
                    has_print = True
            elif isinstance(fn, ast.Attribute):
                if fn.attr.startswith("_") or fn.attr not in _ALL_SAFE_METHODS:
                    return False, False
            else:
                return False, False
    return True, has_print


def _extract_verifiable_python(stem: str) -> str | None:
    if not stem or _ERROR_QUESTION_RE.search(stem) or "random" in stem.lower():
        return None
    if not _OUTPUT_QUESTION_RE.search(stem):
        return None

    fenced = re.search(r"```(?:python|py)?\s*\n(.*?)```", stem, re.S | re.I)
    if fenced:
        candidate = fenced.group(1).strip()
        safe, has_print = _is_safe_pure_python(candidate)
        if safe and has_print:
            return candidate

    lines = [line.rstrip() for line in stem.splitlines()]
    if len(lines) >= 2:
        for start in range(1, min(len(lines), 40)):
            tail = "\n".join(lines[start:]).strip()
            if tail:
                safe, has_print = _is_safe_pure_python(tail)
                if safe and has_print:
                    return tail
            for end in range(len(lines) - 1, start, -1):
                mid = "\n".join(lines[start:end]).strip()
                if mid:
                    safe, has_print = _is_safe_pure_python(mid)
                    if safe and has_print:
                        return mid

    expr_m = _EXPR_STATEMENT_RE.search(stem)
    if expr_m:
        expr = expr_m.group(1).strip()
        if expr and not re.search(r"[\u4e00-\u9fff]", expr):
            prefix = stem[: expr_m.start()]
            assigns = [m.group(1).strip() for m in _INLINE_ASSIGN_RE.finditer(prefix)]
            script = "\n".join([*assigns, f"print({expr})"])
            safe, has_print = _is_safe_pure_python(script)
            if safe and has_print:
                return script
    return None


class _SafeAstEvaluator:
    """纯内存受限 Python 教学代码求值器：不派生子进程、不访问操作系统、强制步数与体积上限。"""

    def __init__(self) -> None:
        self.steps = 0
        self.depth = 0
        self.output: list[str] = []
        self.output_len = 0
        self.functions: dict[str, ast.FunctionDef] = {}

    def _tick(self) -> None:
        self.steps += 1
        if self.steps > _MAX_EVAL_STEPS:
            raise _EvalAbort("steps")

    def _check_val(self, val: Any) -> Any:
        if isinstance(val, int) and not isinstance(val, bool):
            if val.bit_length() > _MAX_EVAL_INT_BITS:
                raise _EvalAbort("int_overflow")
        elif isinstance(val, (str, bytes)):
            if len(val) > _MAX_EVAL_CONTAINER:
                raise _EvalAbort("str_too_long")
        elif isinstance(val, (list, tuple, set, frozenset, dict)):
            if len(val) > _MAX_EVAL_CONTAINER:
                raise _EvalAbort("container_too_large")
        return val

    def _safe_range(self, *args: Any) -> range:
        if not 1 <= len(args) <= 3 or not all(isinstance(a, int) and not isinstance(a, bool) for a in args):
            raise _EvalAbort("bad_range")
        r = range(*args)
        if len(r) > _MAX_EVAL_CONTAINER:
            raise _EvalAbort("range_too_large")
        return r

    def _safe_pow(self, a: Any, b: Any, mod: Any = None) -> Any:
        if isinstance(b, (int, float)) and abs(b) > 512:
            raise _EvalAbort("pow_exp")
        if isinstance(a, int) and isinstance(b, int) and b >= 0 and mod is None:
            if a.bit_length() * b > _MAX_EVAL_INT_BITS:
                raise _EvalAbort("pow_bits")
        res = pow(a, b) if mod is None else pow(a, b, mod)
        return self._check_val(res)

    def _safe_print(self, *args: Any, sep: str = " ", end: str = "\n") -> None:
        if not isinstance(sep, str) or not isinstance(end, str):
            raise _EvalAbort("bad_print")
        piece = sep.join(str(a) for a in args) + end
        self.output_len += len(piece)
        if self.output_len > _MAX_EVAL_OUTPUT:
            raise _EvalAbort("output_limit")
        self.output.append(piece)

    def _call_builtin(self, name: str, args: list[Any], kwargs: dict[str, Any]) -> Any:
        if name == "print":
            if set(kwargs) - {"sep", "end"}:
                raise _EvalAbort("print_kw")
            self._safe_print(*args, **kwargs)
            return None
        if name == "range":
            if kwargs:
                raise _EvalAbort("range_kw")
            return self._safe_range(*args)
        if name == "pow":
            if kwargs:
                raise _EvalAbort("pow_kw")
            return self._safe_pow(*args)
        if name == "sorted":
            if set(kwargs) - {"reverse"}:
                raise _EvalAbort("sorted_kw")
            if len(args) != 1:
                raise _EvalAbort("sorted_args")
            return self._check_val(sorted(args[0], reverse=bool(kwargs.get("reverse", False))))
        if kwargs:
            raise _EvalAbort("builtin_kw")
        builtin_map: dict[str, Any] = {
            "abs": abs, "all": all, "any": any, "bin": bin, "bool": bool, "chr": chr,
            "dict": dict, "divmod": divmod, "enumerate": lambda it, start=0: list(enumerate(it, start)),
            "float": float, "frozenset": frozenset, "hex": hex, "int": int, "len": len,
            "list": list, "max": max, "min": min, "oct": oct, "ord": ord,
            "reversed": lambda it: list(reversed(it)), "round": round, "set": set,
            "str": str, "sum": sum, "tuple": tuple, "zip": lambda *its: list(zip(*its)),
        }
        fn = builtin_map.get(name)
        if fn is None:
            raise _EvalAbort(f"disallowed_builtin:{name}")
        return self._check_val(fn(*args))

    def _call_method(self, receiver: Any, method: str, args: list[Any], kwargs: dict[str, Any]) -> Any:
        if isinstance(receiver, str) and method in _SAFE_STR_METHODS:
            if kwargs:
                raise _EvalAbort("str_kw")
            if method == "join" and args:
                items = list(args[0])
                if len(items) > _MAX_EVAL_CONTAINER:
                    raise _EvalAbort("join_limit")
                args = [items]
            return self._check_val(getattr(str, method)(receiver, *args))
        if isinstance(receiver, list) and method in _SAFE_LIST_METHODS:
            if method == "sort":
                if set(kwargs) - {"reverse"} or args:
                    raise _EvalAbort("sort_kw")
                receiver.sort(reverse=bool(kwargs.get("reverse", False)))
                return None
            if kwargs:
                raise _EvalAbort("list_kw")
            res = getattr(list, method)(receiver, *args)
            self._check_val(receiver)
            return self._check_val(res)
        if isinstance(receiver, dict) and method in _SAFE_DICT_METHODS:
            if kwargs:
                raise _EvalAbort("dict_kw")
            res = getattr(dict, method)(receiver, *args)
            self._check_val(receiver)
            return self._check_val(res)
        if isinstance(receiver, set) and method in _SAFE_SET_METHODS:
            if kwargs:
                raise _EvalAbort("set_kw")
            res = getattr(set, method)(receiver, *args)
            self._check_val(receiver)
            return self._check_val(res)
        if isinstance(receiver, tuple) and method in _SAFE_TUPLE_METHODS:
            if kwargs:
                raise _EvalAbort("tuple_kw")
            return self._check_val(getattr(tuple, method)(receiver, *args))
        raise _EvalAbort(f"disallowed_method:{type(receiver).__name__}.{method}")

    def _assign_target(self, target: ast.AST, value: Any, env: dict[str, Any]) -> None:
        if isinstance(target, ast.Name):
            if target.id.startswith("__") or target.id in _FORBIDDEN_EVAL_CALLS:
                raise _EvalAbort("bad_target")
            env[target.id] = self._check_val(value)
            return
        if isinstance(target, (ast.Tuple, ast.List)):
            seq = list(value)
            if len(seq) != len(target.elts):
                raise _EvalAbort("unpack_mismatch")
            for sub_t, sub_v in zip(target.elts, seq):
                self._assign_target(sub_t, sub_v, env)
            return
        if isinstance(target, ast.Subscript):
            container = self.eval_expr(target.value, env)
            key = self.eval_slice(target.slice, env)
            if isinstance(container, (list, dict)):
                container[key] = self._check_val(value)
                self._check_val(container)
                return
        raise _EvalAbort("unsupported_target")

    def _apply_binop(self, op: ast.operator, left: Any, right: Any) -> Any:
        if isinstance(op, ast.Add):
            if isinstance(left, (str, list, tuple)) and isinstance(right, (str, list, tuple)):
                if len(left) + len(right) > _MAX_EVAL_CONTAINER:
                    raise _EvalAbort("concat_limit")
            return self._check_val(left + right)
        if isinstance(op, ast.Sub):
            return self._check_val(left - right)
        if isinstance(op, ast.Mult):
            if isinstance(left, (str, list, tuple)) and isinstance(right, int):
                if len(left) * max(0, right) > _MAX_EVAL_CONTAINER:
                    raise _EvalAbort("repeat_limit")
            elif isinstance(right, (str, list, tuple)) and isinstance(left, int):
                if len(right) * max(0, left) > _MAX_EVAL_CONTAINER:
                    raise _EvalAbort("repeat_limit")
            return self._check_val(left * right)
        if isinstance(op, ast.Div):
            return self._check_val(left / right)
        if isinstance(op, ast.FloorDiv):
            return self._check_val(left // right)
        if isinstance(op, ast.Mod):
            if isinstance(left, str):
                raise _EvalAbort("str_mod_disallowed")
            return self._check_val(left % right)
        if isinstance(op, ast.Pow):
            return self._safe_pow(left, right)
        if isinstance(op, ast.BitAnd):
            return self._check_val(left & right)
        if isinstance(op, ast.BitOr):
            return self._check_val(left | right)
        if isinstance(op, ast.BitXor):
            return self._check_val(left ^ right)
        if isinstance(op, ast.LShift):
            if isinstance(right, int) and (right < 0 or right > 512):
                raise _EvalAbort("lshift_limit")
            return self._check_val(left << right)
        if isinstance(op, ast.RShift):
            return self._check_val(left >> right)
        raise _EvalAbort("unsupported_binop")

    def eval_slice(self, node: ast.AST, env: dict[str, Any]) -> Any:
        if isinstance(node, ast.Slice):
            lower = None if node.lower is None else self.eval_expr(node.lower, env)
            upper = None if node.upper is None else self.eval_expr(node.upper, env)
            step = None if node.step is None else self.eval_expr(node.step, env)
            return slice(lower, upper, step)
        return self.eval_expr(node, env)

    def _iter_comp(self, gens: list[ast.comprehension], idx: int, env: dict[str, Any]):
        if idx >= len(gens):
            yield env
            return
        gen = gens[idx]
        if gen.is_async:
            raise _EvalAbort("async_comp")
        iterable = self.eval_expr(gen.iter, env)
        count = 0
        for item in iterable:
            self._tick()
            count += 1
            if count > _MAX_EVAL_CONTAINER:
                raise _EvalAbort("comp_limit")
            child = dict(env)
            self._assign_target(gen.target, item, child)
            if all(bool(self.eval_expr(cond, child)) for cond in gen.ifs):
                yield from self._iter_comp(gens, idx + 1, child)

    def eval_expr(self, node: ast.AST, env: dict[str, Any]) -> Any:
        self._tick()
        if isinstance(node, ast.Constant):
            if isinstance(node.value, (int, float, str, bool, type(None))):
                return self._check_val(node.value)
            raise _EvalAbort("const_type")
        if isinstance(node, ast.Name):
            if node.id in env:
                return env[node.id]
            raise _EvalAbort(f"undef:{node.id}")
        if isinstance(node, ast.List):
            return self._check_val([self.eval_expr(e, env) for e in node.elts])
        if isinstance(node, ast.Tuple):
            return self._check_val(tuple(self.eval_expr(e, env) for e in node.elts))
        if isinstance(node, ast.Set):
            return self._check_val({self.eval_expr(e, env) for e in node.elts})
        if isinstance(node, ast.Dict):
            if any(k is None for k in node.keys):
                raise _EvalAbort("dict_unpack")
            return self._check_val({self.eval_expr(k, env): self.eval_expr(v, env) for k, v in zip(node.keys, node.values)})
        if isinstance(node, ast.UnaryOp):
            operand = self.eval_expr(node.operand, env)
            if isinstance(node.op, ast.UAdd):
                return self._check_val(+operand)
            if isinstance(node.op, ast.USub):
                return self._check_val(-operand)
            if isinstance(node.op, ast.Not):
                return not operand
            if isinstance(node.op, ast.Invert):
                return self._check_val(~operand)
            raise _EvalAbort("unary")
        if isinstance(node, ast.BinOp):
            left = self.eval_expr(node.left, env)
            right = self.eval_expr(node.right, env)
            return self._apply_binop(node.op, left, right)
        if isinstance(node, ast.BoolOp):
            if isinstance(node.op, ast.And):
                val: Any = True
                for v in node.values:
                    val = self.eval_expr(v, env)
                    if not val:
                        return val
                return val
            if isinstance(node.op, ast.Or):
                val = False
                for v in node.values:
                    val = self.eval_expr(v, env)
                    if val:
                        return val
                return val
            raise _EvalAbort("boolop")
        if isinstance(node, ast.Compare):
            left = self.eval_expr(node.left, env)
            for op, comp in zip(node.ops, node.comparators):
                right = self.eval_expr(comp, env)
                if isinstance(op, ast.Eq):
                    ok = left == right
                elif isinstance(op, ast.NotEq):
                    ok = left != right
                elif isinstance(op, ast.Lt):
                    ok = left < right
                elif isinstance(op, ast.LtE):
                    ok = left <= right
                elif isinstance(op, ast.Gt):
                    ok = left > right
                elif isinstance(op, ast.GtE):
                    ok = left >= right
                elif isinstance(op, ast.In):
                    ok = left in right
                elif isinstance(op, ast.NotIn):
                    ok = left not in right
                elif isinstance(op, ast.Is):
                    ok = left is right
                elif isinstance(op, ast.IsNot):
                    ok = left is not right
                else:
                    raise _EvalAbort("cmp")
                if not ok:
                    return False
                left = right
            return True
        if isinstance(node, ast.IfExp):
            return self.eval_expr(node.body if self.eval_expr(node.test, env) else node.orelse, env)
        if isinstance(node, ast.Subscript):
            container = self.eval_expr(node.value, env)
            if not isinstance(container, (str, list, tuple, dict, range)):
                raise _EvalAbort("subscript_type")
            key = self.eval_slice(node.slice, env)
            return self._check_val(container[key])
        if isinstance(node, ast.JoinedStr):
            parts = [str(self.eval_expr(v, env)) for v in node.values]
            return self._check_val("".join(parts))
        if isinstance(node, ast.FormattedValue):
            val = self.eval_expr(node.value, env)
            if not isinstance(val, (int, float, str, bool, type(None), list, tuple, dict, set)):
                raise _EvalAbort("fmt_type")
            if node.conversion == 114:
                val = repr(val)
            elif node.conversion == 115:
                val = str(val)
            elif node.conversion == 97:
                val = ascii(val)
            if node.format_spec is not None:
                spec = str(self.eval_expr(node.format_spec, env))
                if len(spec) > 24 or not re.fullmatch(r"[<>^=+-]?[0-9,#_.]*[bcdeEfFgGnosxX%]?", spec):
                    raise _EvalAbort("fmt_spec")
                return self._check_val(format(val, spec))
            return self._check_val(str(val))
        if isinstance(node, ast.ListComp):
            return self._check_val([self.eval_expr(node.elt, sub) for sub in self._iter_comp(node.generators, 0, env)])
        if isinstance(node, ast.SetComp):
            return self._check_val({self.eval_expr(node.elt, sub) for sub in self._iter_comp(node.generators, 0, env)})
        if isinstance(node, ast.DictComp):
            return self._check_val({
                self.eval_expr(node.key, sub): self.eval_expr(node.value, sub)
                for sub in self._iter_comp(node.generators, 0, env)
            })
        if isinstance(node, ast.Call):
            args = [self.eval_expr(a, env) for a in node.args]
            kwargs: dict[str, Any] = {}
            for kw in node.keywords:
                if kw.arg is None:
                    raise _EvalAbort("kw_unpack")
                kwargs[kw.arg] = self.eval_expr(kw.value, env)
            fn = node.func
            if isinstance(fn, ast.Name):
                if fn.id in self.functions:
                    return self._call_user_fn(self.functions[fn.id], args, kwargs, env)
                if fn.id in _SAFE_BUILTIN_NAMES:
                    return self._call_builtin(fn.id, args, kwargs)
                raise _EvalAbort(f"unknown_fn:{fn.id}")
            if isinstance(fn, ast.Attribute):
                receiver = self.eval_expr(fn.value, env)
                return self._call_method(receiver, fn.attr, args, kwargs)
            raise _EvalAbort("dynamic_call")
        raise _EvalAbort(f"unsupported_expr:{type(node).__name__}")

    def _call_user_fn(self, fn_def: ast.FunctionDef, args: list[Any], kwargs: dict[str, Any], parent_env: dict[str, Any]) -> Any:
        self.depth += 1
        if self.depth > _MAX_EVAL_DEPTH:
            raise _EvalAbort("recursion_depth")
        try:
            a = fn_def.args
            if a.posonlyargs or a.kwonlyargs or a.vararg or a.kwarg:
                raise _EvalAbort("complex_sig")
            param_names = [p.arg for p in a.args]
            defaults = [self.eval_expr(d, parent_env) for d in a.defaults]
            local_env: dict[str, Any] = {}
            offset = len(param_names) - len(defaults)
            for idx, val in enumerate(defaults):
                local_env[param_names[offset + idx]] = val
            if len(args) > len(param_names):
                raise _EvalAbort("too_many_args")
            for idx, val in enumerate(args):
                local_env[param_names[idx]] = val
            for k, v in kwargs.items():
                if k not in param_names:
                    raise _EvalAbort("bad_kwarg")
                local_env[k] = v
            if any(p not in local_env for p in param_names):
                raise _EvalAbort("missing_arg")
            try:
                self.exec_body(fn_def.body, local_env)
            except _EvalReturn as ret:
                return ret.value
            return None
        finally:
            self.depth -= 1

    def exec_stmt(self, stmt: ast.AST, env: dict[str, Any]) -> None:
        self._tick()
        if isinstance(stmt, ast.Pass):
            return
        if isinstance(stmt, ast.Expr):
            self.eval_expr(stmt.value, env)
            return
        if isinstance(stmt, ast.Assign):
            val = self.eval_expr(stmt.value, env)
            for tgt in stmt.targets:
                self._assign_target(tgt, val, env)
            return
        if isinstance(stmt, ast.AugAssign):
            if isinstance(stmt.target, ast.Name):
                cur = self.eval_expr(ast.Name(id=stmt.target.id, ctx=ast.Load()), env)
                rhs = self.eval_expr(stmt.value, env)
                env[stmt.target.id] = self._apply_binop(stmt.op, cur, rhs)
                return
            if isinstance(stmt.target, ast.Subscript):
                container = self.eval_expr(stmt.target.value, env)
                key = self.eval_slice(stmt.target.slice, env)
                rhs = self.eval_expr(stmt.value, env)
                if isinstance(container, (list, dict)):
                    container[key] = self._apply_binop(stmt.op, container[key], rhs)
                    return
            raise _EvalAbort("augassign")
        if isinstance(stmt, ast.If):
            branch = stmt.body if self.eval_expr(stmt.test, env) else stmt.orelse
            self.exec_body(branch, env)
            return
        if isinstance(stmt, ast.For):
            iterable = self.eval_expr(stmt.iter, env)
            broke = False
            for item in iterable:
                self._tick()
                self._assign_target(stmt.target, item, env)
                try:
                    self.exec_body(stmt.body, env)
                except _EvalContinue:
                    continue
                except _EvalBreak:
                    broke = True
                    break
            if not broke and stmt.orelse:
                self.exec_body(stmt.orelse, env)
            return
        if isinstance(stmt, ast.While):
            broke = False
            while self.eval_expr(stmt.test, env):
                self._tick()
                try:
                    self.exec_body(stmt.body, env)
                except _EvalContinue:
                    continue
                except _EvalBreak:
                    broke = True
                    break
            if not broke and stmt.orelse:
                self.exec_body(stmt.orelse, env)
            return
        if isinstance(stmt, ast.Break):
            raise _EvalBreak()
        if isinstance(stmt, ast.Continue):
            raise _EvalContinue()
        if isinstance(stmt, ast.FunctionDef):
            if self.depth > 0:
                raise _EvalAbort("nested_fn")
            self.functions[stmt.name] = stmt
            return
        if isinstance(stmt, ast.Return):
            val = None if stmt.value is None else self.eval_expr(stmt.value, env)
            raise _EvalReturn(val)
        raise _EvalAbort(f"unsupported_stmt:{type(stmt).__name__}")

    def exec_body(self, body: list[ast.stmt], env: dict[str, Any]) -> None:
        for stmt in body:
            self.exec_stmt(stmt, env)


def _run_pure_python(code: str) -> tuple[bool, str]:
    """在严格白名单 AST 求值器内运行纯教学 Python 片段，严禁派生子进程或访问系统资源。"""
    safe, has_print = _is_safe_pure_python(code)
    if not safe or not has_print:
        return False, ""
    try:
        tree = ast.parse(code)
        evaluator = _SafeAstEvaluator()
        evaluator.exec_body(tree.body, {})
    except Exception:
        return False, ""
    return True, "".join(evaluator.output).replace("\r\n", "\n").strip()


def _strip_outer_quotes(text: str) -> str:
    s = (text or "").strip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in {"'", '"', "`"}:
        return s[1:-1].strip()
    return s


def _options_test_quotes(options: dict[str, str]) -> bool:
    """若选项中同时存在同内容的带引号项与不带引号项（如 `'abc'` 与 `abc`），视为专门考查引号输出，禁止剥引号。"""
    quoted_inner: set[str] = set()
    unquoted: set[str] = set()
    for val in options.values():
        s = (val or "").strip()
        if len(s) >= 2 and s[0] == s[-1] and s[0] in {"'", '"'}:
            quoted_inner.add(s[1:-1].strip())
        else:
            unquoted.add(s)
    return bool(quoted_inner & unquoted)


def _outputs_equivalent(actual: str, candidate: str, *, preserve_quotes: bool = False) -> bool:
    a = (actual or "").strip() if preserve_quotes else _strip_outer_quotes(actual)
    b = (candidate or "").strip() if preserve_quotes else _strip_outer_quotes(candidate)
    if a == b:
        return True
    try:
        if float(a) == float(b) and ("." in a) == ("." in b):
            return True
    except ValueError:
        pass
    return False


def verify_python_objective_question(
    stem: str,
    kind: str,
    options: dict[str, str],
    answer: Any,
) -> str | None:
    """对含确定性纯 Python 代码/表达式的客观题，在隔离进程中实测运行并核对标准答案。"""
    if kind not in {"single", "judge", "blank"}:
        return None
    code = _extract_verifiable_python(stem)
    if not code:
        return None
    ok, actual = _run_pure_python(code)
    if not ok or not actual or "\n" in actual:
        return None

    if kind == "single":
        marked = str(options.get(str(answer or "").strip().lower(), "")).strip()
        if not marked or _PROSE_OPTION_RE.search(marked):
            return None
        preserve_q = _options_test_quotes(options)
        if _outputs_equivalent(actual, marked, preserve_quotes=preserve_q):
            return None
        if all(not _PROSE_OPTION_RE.search(v) for v in options.values()):
            return f"代码实际运行结果为 {actual!r}，与标注答案 {marked!r} 不一致"
        return None

    if kind == "judge":
        non_empty_lines = [ln.strip() for ln in stem.splitlines() if ln.strip()]
        probe_lines = [non_empty_lines[-1], non_empty_lines[0]] if len(non_empty_lines) >= 2 else non_empty_lines
        for line in probe_lines:
            if re.search(r"不是|不为|不等于|不会输出|不能输出", line):
                return None
            m = _TRUE_FALSE_CLAIM_RE.search(line)
            if not m:
                continue
            claimed = m.group(1).strip()
            if not claimed or _PROSE_OPTION_RE.search(claimed):
                return None
            expected_letter = "a" if _outputs_equivalent(actual, claimed) else "b"
            if str(answer) != expected_letter:
                return f"代码实际运行结果为 {actual!r}，与判断题标注答案不一致"
            return None
        return None

    if kind == "blank" and len(_BLANK_MARKER_RE.findall(stem)) == 1:
        ans_items = answer if isinstance(answer, list) else [answer]
        if ans_items and all(not _PROSE_OPTION_RE.search(str(a)) for a in ans_items):
            if not any(_outputs_equivalent(actual, str(a)) for a in ans_items):
                return f"代码实际运行结果为 {actual!r}，与填空题标注答案不一致"
    return None


def opening_template_key(stem: str) -> str:
    """提取多行题干首行引子或代码/表达式求值题的句式骨架，用于拦截机械重复模板。"""
    lines = [line.strip() for line in (stem or "").splitlines() if line.strip()]
    if not lines:
        return ""
    first = lines[0]
    if len(lines) < 2 and not (_OUTPUT_QUESTION_RE.search(first) or _SNIPPET_REF_RE.search(first)):
        return ""
    skeleton = _TEMPLATE_LITERAL_RE.sub("", first)
    key = _SQUEEZE.sub("", skeleton).lower()
    return key if len(key) >= 8 else ""


def prune_monotonous_questions(
    questions: Sequence[dict[str, Any]],
    *,
    target_count: int,
    template_counts: dict[str, int] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """将单批题目拆分为句式多样的保留列表与超出三分之一上限的同模板溢出列表。"""
    if target_count < 4:
        return list(questions), []
    cap = max(2, math.ceil(target_count / 3))
    counts = dict(template_counts or {})
    kept: list[dict[str, Any]] = []
    overflow: list[dict[str, Any]] = []
    for q in questions:
        tpl = opening_template_key(str(q.get("question") or ""))
        if tpl and counts.get(tpl, 0) >= cap:
            overflow.append(q)
            continue
        if tpl:
            counts[tpl] = counts.get(tpl, 0) + 1
        kept.append(q)
    return kept, overflow


def _code_signature(stem: str) -> tuple[str, ...]:
    stripped = _BLANK_MARKER_RE.sub(" ", stem or "")
    return tuple(
        tok.lower()
        for tok in _CODE_TOKEN_RE.findall(stripped)
        if tok.lower() not in _GENERIC_EN_TOKENS
    )


def _has_negation(stem: str) -> bool:
    return bool(_NEGATION_RE.search(stem or ""))


def _dedup_text(stem: str) -> str:
    return _SQUEEZE.sub("", _BLANK_MARKER_RE.sub("", stem or "")).lower()


_DEDUP_PARTICLES_RE = re.compile(r"[的和与及在中对将把被了]")


def _dedup_bigrams(text: str) -> set[str]:
    """去掉常见出题套话与虚词后的 2-gram + 英文词元集合，对调换语序不敏感。"""
    stripped = _DEDUP_PARTICLES_RE.sub("", _STEM_BOILERPLATE_RE.sub("", _dedup_text(text)))
    grams: set[str] = set()
    for tok in re.findall(r"[a-z0-9_]{2,}", stripped):
        grams.add(tok)
    cjk = "".join(re.findall(r"[\u4e00-\u9fff]", stripped))
    for i in range(max(0, len(cjk) - 1)):
        grams.add(cjk[i : i + 2])
    return grams


def _jaccard(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    inter = len(a & b)
    if not inter:
        return 0.0
    return inter / len(a | b)


def _distinctive_answer(q: dict[str, Any]) -> str:
    """提取可用于联合判重的答案正文（判断题仅对/错无区分度，返回空串）。"""
    qtype = str(q.get("type") or "").strip().lower()
    if qtype == "judge":
        return ""
    if qtype in ("single", "multiple"):
        opts = q.get("options") if isinstance(q.get("options"), dict) else {}
        ans = q.get("answer")
        letters = ans if isinstance(ans, list) else ([ans] if isinstance(ans, str) else [])
        texts = [str(opts.get(a) or "").strip() for a in letters if isinstance(a, str) and opts.get(a)]
        return " ".join(texts).strip()
    ans = q.get("answer")
    if isinstance(ans, list):
        return " ".join(str(x).strip() for x in ans if str(x).strip())
    return str(ans or "").strip()


def is_near_duplicate_stem(
    candidate_stem: str,
    existing_stem: str,
    *,
    same_kind: bool = True,
    candidate_answer: str = "",
    existing_answer: str = "",
) -> bool:
    """检测精确或改写雷同题干（含 2-gram、答案联合与跨题型拦截），保护极性相反与不同代码/数值题。"""
    k1 = stem_key(candidate_stem)
    k2 = stem_key(existing_stem)
    if not k1 or not k2:
        return False
    if k1 == k2:
        return True

    d1 = _dedup_text(candidate_stem)
    d2 = _dedup_text(existing_stem)
    if not d1 or not d2:
        return False
    if d1 == d2:
        return True

    min_len = min(len(d1), len(d2))
    if min_len < (_DEDUP_MIN_LEN if same_kind else _CROSS_KIND_MIN_LEN):
        return False
    if _has_negation(candidate_stem) != _has_negation(existing_stem):
        return False
    sig1, sig2 = _code_signature(candidate_stem), _code_signature(existing_stem)
    if (sig1 or sig2) and sig1 != sig2:
        return False

    if not same_kind and candidate_answer and existing_answer:
        if _jaccard(_dedup_bigrams(candidate_answer), _dedup_bigrams(existing_answer)) < 0.5:
            return False

    max_len = max(len(d1), len(d2))
    seq_thresh = SAME_KIND_DUP_RATIO if same_kind else CROSS_KIND_DUP_RATIO
    if min_len / max_len >= seq_thresh and SequenceMatcher(None, d1, d2).ratio() >= seq_thresh:
        return True

    g1, g2 = _dedup_bigrams(candidate_stem), _dedup_bigrams(existing_stem)
    bg_thresh = SAME_KIND_BIGRAM_RATIO if same_kind else CROSS_KIND_BIGRAM_RATIO
    stem_jac = _jaccard(g1, g2)
    if min(len(g1), len(g2)) >= 6 and stem_jac >= bg_thresh:
        return True

    if same_kind and candidate_answer and existing_answer and stem_jac >= 0.45:
        ag1 = _dedup_bigrams(candidate_stem + " " + candidate_answer)
        ag2 = _dedup_bigrams(existing_stem + " " + existing_answer)
        if min(len(ag1), len(ag2)) >= 6 and _jaccard(ag1, ag2) >= 0.76:
            return True

    return False


def _is_duplicate_in_pool(
    stem: str,
    kind: str,
    pool: Sequence[tuple[str, ...]],
    *,
    answer: str = "",
) -> bool:
    for entry in pool:
        existing_stem = entry[0]
        existing_kind = entry[1] if len(entry) > 1 else ""
        existing_ans = entry[2] if len(entry) > 2 else ""
        same_kind = bool(kind and existing_kind and kind == existing_kind) or not existing_kind
        if is_near_duplicate_stem(
            stem,
            existing_stem,
            same_kind=same_kind,
            candidate_answer=answer,
            existing_answer=existing_ans,
        ):
            return True
    return False


def _cosine_similarity(a: Sequence[float], b: Sequence[float]) -> float:
    if not a or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na > 0 and nb > 0 else 0.0


def _fetch_embeddings(
    texts: Sequence[str],
    api_key: str,
    base_url: str,
    model: str,
    timeout: float = 12.0,
) -> list[list[float]]:
    """调用 OpenAI 兼容 `/embeddings` 接口批量向量化；失败由上层捕获并静默降级。"""
    import urllib.request

    url = f"{base_url.rstrip('/')}/embeddings"
    payload = json.dumps({"model": model, "input": list(texts)}, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=payload,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
            "User-Agent": "lectio/0.3",
        },
        method="POST",
    )
    with _net.safe_urlopen(req, timeout=timeout) as resp:
        raw = _net.read_limited(resp, label="向量服务响应")
    data = json.loads(raw.decode("utf-8"))
    items = sorted(data.get("data") or [], key=lambda x: int(x.get("index", 0)))
    return [[float(v) for v in (it.get("embedding") or [])] for it in items]


class _SemanticDedupPool:
    """自动复用已配置云端 Embedding 的语义查重池；无可用服务商或请求失败时自动降级为无操作。"""

    def __init__(self, existing: Sequence[dict[str, Any]], *, enabled: bool = True) -> None:
        self._cfg = _providers.resolve_embedding() if enabled else None
        self._entries: list[tuple[str, str, tuple[str, ...], bool, list[float]]] = []
        if self._cfg and existing:
            self._embed_and_add(existing)

    @property
    def active(self) -> bool:
        return self._cfg is not None

    @staticmethod
    def _embed_text(q: dict[str, Any]) -> tuple[str, str]:
        stem = str(q.get("question") or "").strip()
        ans = _distinctive_answer(q)
        text = f"{stem}\n答案：{ans}" if ans else stem
        key = stem_key(text) or stem_key(stem)
        return key, text[:800]

    def _resolve_vectors(self, questions: Sequence[dict[str, Any]]) -> dict[str, list[float]]:
        if not self._cfg or not questions:
            return {}
        api_key, base_url, model = self._cfg
        key_to_text: dict[str, str] = {}
        for q in questions:
            k, txt = self._embed_text(q)
            if k and txt:
                key_to_text[k] = txt
        if not key_to_text:
            return {}
        try:
            cached = _store.get_embeddings(list(key_to_text), model)
        except Exception:
            cached = {}
        missing = [(k, txt) for k, txt in key_to_text.items() if k not in cached]
        fresh: dict[str, list[float]] = {}
        for start in range(0, len(missing), 20):
            batch = missing[start : start + 20]
            try:
                vecs = _fetch_embeddings([t for _, t in batch], api_key, base_url, model)
                if len(vecs) != len(batch):
                    self._cfg = None
                    break
                for (k, _), vec in zip(batch, vecs):
                    if vec:
                        fresh[k] = vec
            except Exception:
                self._cfg = None
                break
        if fresh:
            try:
                _store.put_embeddings(fresh, model)
            except Exception:
                pass
            cached.update(fresh)
        return cached

    def _embed_and_add(self, questions: Sequence[dict[str, Any]]) -> None:
        vecs = self._resolve_vectors(questions)
        for q in questions:
            k, _ = self._embed_text(q)
            vec = vecs.get(k)
            if vec:
                stem = str(q.get("question") or "")
                self._entries.append((stem, str(q.get("type") or ""), _code_signature(stem), _has_negation(stem), vec))

    def filter_unique(self, candidates: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
        if not self._cfg or not candidates:
            return list(candidates)
        vecs = self._resolve_vectors(candidates)
        if not vecs:
            return list(candidates)
        kept: list[dict[str, Any]] = []
        for q in candidates:
            k, _ = self._embed_text(q)
            vec = vecs.get(k)
            if not vec:
                kept.append(q)
                continue
            stem = str(q.get("question") or "")
            kind = str(q.get("type") or "")
            sig = _code_signature(stem)
            neg = _has_negation(stem)
            dup = False
            for _, e_kind, e_sig, e_neg, e_vec in self._entries:
                if neg != e_neg:
                    continue
                if (sig or e_sig) and sig != e_sig:
                    continue
                same_kind = bool(kind and e_kind and kind == e_kind) or not e_kind
                thresh = EMBED_SAME_KIND_RATIO if same_kind else EMBED_CROSS_KIND_RATIO
                if _cosine_similarity(vec, e_vec) >= thresh:
                    dup = True
                    break
            if not dup:
                self._entries.append((stem, kind, sig, neg, vec))
                kept.append(q)
        return kept


def _select_avoid_stems(
    existing: Sequence[dict[str, Any]],
    *,
    kind: str,
    batch_points: Sequence[str] = (),
    limit: int = AVOID_PROMPT_LIMIT,
) -> list[str]:
    """按「同知识点+同题型 → 同知识点 → 同题型 → 其余新题」优先级挑选防重参考题干。"""
    target_keys = {stem_key(p) for p in batch_points if stem_key(p)}
    buckets: tuple[list[str], list[str], list[str], list[str]] = ([], [], [], [])
    for entry in reversed(list(existing)):
        if not isinstance(entry, dict):
            continue
        stem = str(entry.get("question") or entry.get("stem") or "").strip()
        if not stem:
            continue
        e_kind = str(entry.get("type") or entry.get("kind") or "").strip()
        raw_pts = entry.get("knowledge_points") or entry.get("points") or []
        e_pts = {stem_key(str(p)) for p in raw_pts if stem_key(str(p))}
        hit_kp = bool(target_keys and (e_pts & target_keys))
        hit_kind = bool(kind and e_kind == kind)
        if hit_kp and hit_kind:
            buckets[0].append(stem)
        elif hit_kp:
            buckets[1].append(stem)
        elif hit_kind:
            buckets[2].append(stem)
        else:
            buckets[3].append(stem)
    out: list[str] = []
    seen_keys: set[str] = set()
    for bucket in buckets:
        for stem in bucket:
            k = stem_key(stem)
            if not k or k in seen_keys:
                continue
            seen_keys.add(k)
            out.append(stem)
            if len(out) >= limit:
                return out
    return out


def _is_cover_or_toc_page(page: Any, loose_pages: set[int] = frozenset()) -> bool:
    idx = int(getattr(page, "index", 0) or 0)
    raw = (getattr(page, "text", "") or "").strip()
    compact = re.sub(r"\s+", "", raw)
    if len(compact) < 35:
        return True
    if _TOC_TITLE_RE.search(raw):
        return True
    if len(set(_CHAPTER_ENUM_RE.findall(raw))) >= 3:
        return True
    sec_nums = {m for m in _SECTION_ENUM_RE.findall(raw) if _valid_section(m)}
    if len(sec_nums) >= 3:
        return True
    if idx == 1:
        if idx in loose_pages or _COVER_HINT_RE.search(raw):
            return True
        if _CHAPTER_ENUM_RE.search(raw) and len(compact) < 120:
            return True
    if idx in loose_pages and len(compact) < 120:
        return True
    return False


def filter_content_pages(pages: Sequence[Any], knowledge: dict[str, Any] | None = None) -> list[Any]:
    """在存在充足正文页时自动跳过明显的封面页、纯目录导航页与过短过渡页。

    若传入页数 <= 2（如单测模拟短讲义）或过滤后不足 2 页正文，则原样保留不过滤。
    """
    non_empty = [p for p in pages if (getattr(p, "text", "") or "").strip()]
    if len(non_empty) <= 2:
        return non_empty
    kp_pages: set[int] = set()
    loose_pages: set[int] = set()
    if isinstance(knowledge, dict):
        for s in knowledge.get("sections") or []:
            if not isinstance(s, dict):
                continue
            for pt in s.get("points") or []:
                if isinstance(pt, dict):
                    for v in pt.get("pages") or []:
                        try:
                            kp_pages.add(int(v))
                        except (TypeError, ValueError):
                            pass
        for v in knowledge.get("loose") or []:
            try:
                loose_pages.add(int(v))
            except (TypeError, ValueError):
                pass
        loose_pages -= kp_pages
    total_pages = max((int(getattr(p, "index", 0) or 0) for p in non_empty), default=len(non_empty))
    filtered = [
        p for p in non_empty
        if not _is_cover_or_toc_page(p, loose_pages)
        and _pacing.classify_slide(
            int(getattr(p, "index", 0) or 0),
            total_pages,
            str(getattr(p, "raw_text", "") or getattr(p, "text", "") or ""),
        ) not in _pacing.NON_CONTENT_KINDS
    ]
    return filtered if len(filtered) >= 2 else non_empty


# ---------------------------------------------------------------- 上下文

def build_context(pages: Sequence[Any], max_chars: int = MAX_CONTEXT_CHARS, *, skip_filter: bool = False) -> str:
    """把各页讲义拼成 `【讲义 n】` 开头的块。太长时每页按比例截，页都留着。"""
    usable = [p for p in pages if (getattr(p, "text", "") or "").strip()] if skip_filter else filter_content_pages(pages)
    texts = [(int(p.index), (p.text or "").strip()) for p in usable if (p.text or "").strip()]
    total = sum(len(t) for _, t in texts)
    ratio = 1.0 if total <= max_chars else max_chars / total
    parts = []
    for index, text in texts:
        if ratio < 1.0:
            text = text[: max(80, int(len(text) * ratio))]
        parts.append(f"【讲义 {index}】（page_number = {index}）\n{text}")
    return "\n\n".join(parts)


def build_blocks(kind: str, count: int, avoid: Sequence[str] = ()) -> str:
    """提示词里「出什么题」那一段。"""
    lines = [
        f'题型：{TYPE_LABELS[kind]}（type 填 "{kind}"），共 {count} 道。',
        "题目要分散在不同的知识点上，不要集中在同一页；以中等难度为主，兼顾基础巩固与综合辨析，避免只出照抄定义的送分题。",
        "提问方式必须多样化：在概念辨析、误区诊断、易混对比、场景选型、边界特例与推导追踪间均衡轮换，严禁多道题重复同一开头模板；若考查代码、公式或指令推导，必须把完整内容直接写进题干。",
        "page_number 填题目依据的那一块讲义的编号（只填数字）。",
    ]
    if kind == "multiple":
        lines.append("多选题的正确选项至少两个，answer 用数组。")
    if kind == "judge":
        lines.append('判断题的 options 固定为 {"a": "正确", "b": "错误"}，正确与错误的题各占一半左右。')
    if kind == "blank":
        lines.append("填空题的题干用连续下划线 ____ 标出空位（每题 1～3 个空），options 填 {}，answer 用按空位顺序排列的字符串数组（空位数与数组长度严格一致）。")
    if kind == "short":
        lines.append("简答题的 options 填 {}，answer 写分点清晰的参考答案（含采分要点，不少于 25 字），explanation 写评分标准或考点提示。")
    if avoid:
        lines.append("下面这些题已经有了，不要出重复、只改措辞或换题型考同一句话的题：")
        lines.extend(f"- {q}" for q in avoid[:AVOID_PROMPT_LIMIT])
    return "\n".join(lines)


def build_quota_blocks(
    kind: str,
    batch_items: Sequence[tuple[dict[str, Any], int]],
    avoid: Sequence[str] = (),
) -> str:
    """按知识点配额命题时提示词里「出什么题」那一段。"""
    batch_total = sum(int(n) for _, n in batch_items)
    label = TYPE_LABELS[kind]
    lines = [
        f'题型：{label}（type 填 "{kind}"），共 {batch_total} 道。',
        "以中等难度为主，兼顾基础巩固与综合辨析；提问角度必须在概念辨析、误区诊断、易混对比、场景选型、边界特例与推导追踪间均衡轮换，严禁多道题重复同一开头模板。",
        "题干必须 100% 自包含：若考查代码、公式或指令推导，必须把完整内容直接写进题干，严禁出现未附内容的图表或上下文引用。",
        "page_number 填题目依据的那一块讲义的编号（只填数字）。",
    ]
    if kind == "multiple":
        lines.append("多选题的正确选项至少两个，answer 用数组。")
    if kind == "judge":
        lines.append('判断题的 options 固定为 {"a": "正确", "b": "错误"}，正确与错误的题各占一半左右。')
    if kind == "blank":
        lines.append("填空题的题干用连续下划线 ____ 标出空位（每题 1～3 个空），options 填 {}，answer 用按空位顺序排列的字符串数组（空位数与数组长度严格一致）。")
    if kind == "short":
        lines.append("简答题的 options 填 {}，answer 写分点清晰的参考答案（含采分要点，不少于 25 字），explanation 写评分标准或考点提示。")
    lines.append(
        "请严格按照以下每个知识点的指定题量命题（每道题的 knowledge_points 数组必须包含对应的知识点原名，page_number 填该知识点对应的讲义编号）："
    )
    for kp, n in batch_items:
        pages_str = "、".join(str(p) for p in (kp.get("pages") or []))
        lines.append(f"- 知识点「{kp['title']}」（对应讲义编号：{pages_str}）：必须出 {n} 道{label}")
    lines.append(
        f"本批合计共 {batch_total} 道{label}，各知识点题量必须严格对齐，不得漏出或集中在单一知识点。"
    )
    if avoid:
        lines.append("下面这些题已经有了，不要出重复、只改措辞或换题型考同一句话的题：")
        lines.extend(f"- {q}" for q in avoid[:AVOID_PROMPT_LIMIT])
    return "\n".join(lines)


# ---------------------------------------------------------------- 解析与校验

def _extract_json(text: str) -> Any:
    body = _FENCE.sub("", (text or "").strip()).strip()
    try:
        return json.loads(body)
    except ValueError:
        pass
    start, end = body.find("{"), body.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("回复里没有 JSON")
    return json.loads(body[start: end + 1])


def _letters(raw: Any) -> list[str]:
    if isinstance(raw, (list, tuple)):
        items = [str(x) for x in raw]
    else:
        items = re.findall(r"[A-Da-d]", str(raw or ""))
    out = []
    for item in items:
        letter = item.strip().lower()[:1]
        if letter in "abcd" and letter and letter not in out:
            out.append(letter)
    return sorted(out)


def normalize_question(
    raw: Any,
    kind: str,
    valid_pages: set[int],
    *,
    strict_explanation: bool = True,
) -> tuple[dict[str, Any] | None, str]:
    """一道题 → 规整后的字典。不合格返回 (None, 原因)。"""
    if not isinstance(raw, dict):
        return None, "不是对象"
    stem = str(raw.get("question") or "").strip()
    if len(stem) < 4:
        return None, "题干为空"
    if _PAGE_WORDS.search(stem):
        return None, "题干提到了页码"
    stem_issue = check_stem_self_contained(stem)
    if stem_issue:
        return None, stem_issue

    options_raw = raw.get("options") if isinstance(raw.get("options"), dict) else {}
    options = {str(k).strip().lower()[:1]: str(v).strip() for k, v in options_raw.items() if str(v).strip()}

    if kind == "judge":
        answer_raw = raw.get("answer")
        word = str(answer_raw[0] if isinstance(answer_raw, list) and answer_raw else answer_raw or "").strip().lower()
        if word in _TRUE_WORDS:
            answer: Any = "a"
        elif word in _FALSE_WORDS:
            answer = "b"
        elif word[:1] in ("a", "b"):
            # 模型可能把 a/b 的含义对调，以它自己给的选项文字为准
            text = options.get(word[:1], _JUDGE_OPTIONS[word[:1]])
            answer = "b" if text in _FALSE_WORDS else "a"
        else:
            return None, "判断题答案看不懂"
        options = dict(_JUDGE_OPTIONS)
    elif kind == "blank":
        markers = _BLANK_MARKER_RE.findall(stem)
        if not markers:
            return None, "填空题题干缺少空位"
        answer_raw = raw.get("answer")
        if isinstance(answer_raw, (list, tuple)):
            blanks = [str(x).strip() for x in answer_raw if str(x).strip()]
        else:
            blanks = [s.strip() for s in re.split(r"[;；\n]+", str(answer_raw or "")) if s.strip()]
        if not blanks:
            return None, "填空题答案为空"
        blanks = blanks[:8]
        if (len(markers) > 1 or len(blanks) > 1) and len(markers) != len(blanks):
            return None, "填空题空位数与答案数量不一致"
        answer = blanks
        options = {}
    elif kind == "short":
        answer_raw = raw.get("answer")
        if isinstance(answer_raw, (list, tuple)):
            ans_text = "\n".join(str(x).strip() for x in answer_raw if str(x).strip())
        else:
            ans_text = str(answer_raw or "").strip()
        if len(ans_text) < 8:
            return None, "简答题参考答案过短"
        answer = ans_text
        options = {}
    else:
        options = {k: options[k] for k in "abcd" if k in options}
        if len(options) != 4:
            return None, "选项不是四个"
        if len({re.sub(r"\s+", "", v).rstrip("。；;") for v in options.values()}) != 4:
            return None, "选项有重复"
        letters = _letters(raw.get("answer"))
        if kind == "single":
            if len(letters) != 1:
                return None, "单选题答案不是一个"
            answer = letters[0]
        else:
            if len(letters) < 2:
                return None, "多选题答案少于两个"
            answer = letters

    match = re.search(r"\d+", str(raw.get("page_number") or ""))
    page = int(match.group()) if match else 0
    if page not in valid_pages:
        page = 0

    points = raw.get("knowledge_points")
    if isinstance(points, str):
        points = re.split(r"[、,，;；]", points)
    points = [str(p).strip() for p in (points or []) if str(p).strip()][:6]

    explanation = clean_explanation(raw.get("explanation"))
    exp_issue = check_explanation_clean(
        explanation,
        kind=kind,
        answer=answer,
        allow_short_note=not strict_explanation,
    )
    if exp_issue:
        return None, exp_issue
    py_issue = verify_python_objective_question(stem, kind, options, answer)
    if py_issue:
        return None, py_issue

    out_item: dict[str, Any] = {
        "type": kind,
        "question": stem,
        "options": options,
        "answer": answer,
        "explanation": explanation,
        "knowledge_points": points,
        "page": page,
    }
    norm_diff = _xuexitong_difficulty(raw.get("difficulty"))
    if norm_diff:
        out_item["difficulty"] = norm_diff
    return out_item, ""


def parse_questions(text: str, kind: str, valid_pages: set[int]) -> tuple[list[dict[str, Any]], str, list[str]]:
    """模型回复 → （合格的题, 本章小结, 被丢掉的原因）。JSON 本身坏了抛 ValueError。"""
    data = _extract_json(text)
    if isinstance(data, list):
        data = {"questions": data}
    if not isinstance(data, dict) or not isinstance(data.get("questions"), list):
        raise ValueError("JSON 里没有 questions 列表")
    good, rejected = [], []
    for raw in data["questions"]:
        question, reason = normalize_question(raw, kind, valid_pages)
        if question:
            good.append(question)
        else:
            rejected.append(reason)
    return good, str(data.get("summary") or "").strip(), rejected


def stem_key(stem: str) -> str:
    return _SQUEEZE.sub("", stem or "").lower()


# ---------------------------------------------------------------- 知识点清单

def point_catalog(knowledge: dict[str, Any] | None) -> list[dict[str, Any]]:
    """`knowledge.load()` 的结果 → 平铺的知识点清单 `[{section, title, pages}]`，按讲课顺序。

    还没生成知识点（`source == "auto"`），或者一个有名字的知识点都没有，返回空列表。
    """
    if not knowledge or knowledge.get("source") == "auto":
        return []
    out: list[dict[str, Any]] = []
    for s in knowledge.get("sections") or []:
        head = " ".join(x for x in (s.get("number"), s.get("title")) if x) or _knowledge.WHOLE_CHAPTER
        for p in s.get("points") or []:
            title = str(p.get("title") or "").strip()
            if title:
                out.append({"section": head, "title": title, "pages": list(p.get("pages") or [])})
    return out


def build_point_list(catalog: Sequence[dict[str, Any]]) -> str:
    """提示词里的知识点清单：按节分组，一个知识点一行，讲到它的页码写在括号里。"""
    lines: list[str] = []
    current = None
    for p in catalog:
        if p["section"] != current:
            current = p["section"]
            lines.append(f"- {current}")
        pages = f"（第 {_knowledge._ranges(p['pages'])} 页）" if p["pages"] else ""
        lines.append(f"  - {p['title']}{pages}")
    return "\n".join(lines)


def knowledge_block(catalog: Sequence[dict[str, Any]]) -> str:
    """出题提示词里的 `{knowledge}`：有清单时是清单加选择要求（末尾带换行），没有时为空串，这一段整个不出现。"""
    if not catalog:
        return ""
    return prompts.EXERCISE_KNOWLEDGE_BLOCK.format(points=build_point_list(catalog)).rstrip("\n") + "\n"


_PARTICLES = re.compile(r"[的之]")
_KP_SPLIT_RE = re.compile(r"[与和及、/｜|\s，,。.；;：:（）()\-—·]+")
_GENERIC_KP_WORDS = frozenset({
    "概念", "定义", "概述", "简介", "基础", "基本", "特点", "特性", "方法", "技术",
    "应用", "系统", "操作", "使用", "制作", "实例", "原理", "分类", "类型", "结构",
    "流程", "工具", "软件", "作用", "功能", "区别", "比较", "内容", "过程", "数字",
    "定理", "定律", "法则", "标准", "模式", "模型",
})


def _loose_key(text: str) -> str:
    """比对知识点名字用：`stem_key` 再去掉「的」「之」，「数字媒体技术的特点」和「数字媒体技术特点」算同一个。"""
    return _PARTICLES.sub("", stem_key(text))


_KP_CONJ_PARTICLES = re.compile(r"[的之与和及]")


def _kp_norm_key(text: str) -> str:
    """配额归位用键：在 `stem_key` 基础上忽略「的/之/与/和/及」，使「媒质和媒介」与「媒质与媒介」等价。"""
    return _KP_CONJ_PARTICLES.sub("", stem_key(text))


def _section_matches(cat_section: str, req_section: str) -> bool:
    """判断传入节标识（如 `1.1` 或 `1.1 标题`）是否匹配清单中的 `section`。"""
    req = (req_section or "").strip()
    cat = (cat_section or "").strip()
    if not req or not cat:
        return False
    if req == cat:
        return True
    return req.split()[0] == cat.split()[0]


def match_catalog_point(
    catalog: Sequence[dict[str, Any]],
    title: str,
    section: str = "",
) -> dict[str, Any] | None:
    """将 `(section, title)` 匹配到 `point_catalog` 中的知识点（优先 `(sec_num, title)`，回退 `title`）。"""
    t = (title or "").strip()
    if not t or not catalog:
        return None
    sec = (section or "").strip()
    t_stem = stem_key(t)
    t_loose = _loose_key(t)

    if sec:
        for c in catalog:
            if _section_matches(c["section"], sec) and c["title"] == t:
                return c
        for c in catalog:
            if _section_matches(c["section"], sec) and (
                (t_stem and stem_key(c["title"]) == t_stem)
                or (t_loose and _loose_key(c["title"]) == t_loose)
            ):
                return c

    exact_hits = [c for c in catalog if c["title"] == t]
    if exact_hits:
        return next((c for c in exact_hits if c.get("pages")), exact_hits[0])

    fuzzy_hits = [
        c for c in catalog
        if (t_stem and stem_key(c["title"]) == t_stem)
        or (t_loose and _loose_key(c["title"]) == t_loose)
    ]
    if fuzzy_hits:
        return next((c for c in fuzzy_hits if c.get("pages")), fuzzy_hits[0])
    return None


def _question_blob(question: Any, include_points: bool = True) -> str:
    """汇总题目可用于词面匹配的文本（stem + options + explanation/analysis + raw knowledge_points）。"""
    if question is None:
        return ""
    if isinstance(question, str):
        return question
    if not isinstance(question, dict):
        return str(question)
    parts: list[str] = []
    for k in ("question", "stem", "explanation", "analysis"):
        if question.get(k):
            parts.append(str(question[k]))
    opts = question.get("options")
    if isinstance(opts, dict):
        parts.extend(str(v) for v in opts.values() if v)
    elif isinstance(opts, (list, tuple)):
        parts.extend(str(v) for v in opts if v)
    if include_points:
        raw_pts = question.get("knowledge_points")
        if isinstance(raw_pts, str):
            parts.append(raw_pts)
        elif isinstance(raw_pts, (list, tuple)):
            parts.extend(str(p) for p in raw_pts if p)
    return " ".join(parts)


def _kp_roots(title: str) -> list[str]:
    """从知识点标题提取有区分度的英文词与 >=2 字中文词根（剔除通用虚词）。"""
    roots: list[str] = []
    for seg in _KP_SPLIT_RE.split(title or ""):
        if not seg:
            continue
        for en in re.findall(r"[A-Za-z][A-Za-z0-9+#.-]*", seg):
            low = en.lower().strip(".-")
            if len(low) >= 2 and low not in roots:
                roots.append(low)
        for cn in re.findall(r"[\u3400-\u4dbf\u4e00-\u9fff]+", seg):
            cn_clean = _PARTICLES.sub("", cn)
            if len(cn_clean) < 2:
                continue
            if cn_clean not in _GENERIC_KP_WORDS and cn_clean not in roots:
                roots.append(cn_clean)
            # 剥除首尾泛化后缀得到核心词根（如「数字媒体概念」→「媒体」不单独放，保留「媒质」「奈奎斯特」等专名）
            trimmed = cn_clean
            for g in sorted(_GENERIC_KP_WORDS, key=len, reverse=True):
                if len(trimmed) > len(g) + 1 and trimmed.endswith(g):
                    trimmed = trimmed[:-len(g)]
                if len(trimmed) > len(g) + 1 and trimmed.startswith(g):
                    trimmed = trimmed[len(g):]
            if len(trimmed) >= 2 and trimmed not in _GENERIC_KP_WORDS and trimmed not in roots:
                roots.append(trimmed)
            # 2 字以上专名子词（排除通用词）
            if len(trimmed) >= 3:
                for step in (3, 2):
                    for pos in range(len(trimmed) - step + 1):
                        sub = trimmed[pos:pos + step]
                        if sub not in _GENERIC_KP_WORDS and sub not in roots:
                            roots.append(sub)
    return roots


def _kp_match_score(title: str, blob: str) -> int:
    """计算知识点标题与题目文本的词面重合分（0 表示完全无重合）。"""
    if not title or not blob:
        return 0
    blob_norm = _loose_key(blob)
    if not blob_norm:
        return 0
    title_norm = _loose_key(title)
    score = 0
    if len(title_norm) >= 2 and title_norm in blob_norm:
        score += 100 + len(title_norm) * 2
    blob_lower = blob.lower()
    for root in _kp_roots(title):
        if re.match(r"^[a-z0-9+#.-]+$", root):
            # 短英文缩写避免命中其它英文单词内部
            if len(root) <= 3:
                if re.search(rf"(?<![a-z]){re.escape(root)}(?![a-z])", blob_lower):
                    score += 15 + len(root) * 3
            elif root in blob_lower or _loose_key(root) in blob_norm:
                score += 15 + len(root) * 3
        else:
            if root in blob_norm:
                score += 10 + len(root) * 4
    return score


def link_by_pages(
    page: int,
    catalog: Sequence[dict[str, Any]],
    limit: int = MAX_LINKED_POINTS,
    question: Any = None,
) -> list[str]:
    """不调模型：按出处页把题对到知识点。

    - 未传 `question` 时保持原契约：页数少（讲得集中）的排前面，最多 `limit` 个；
    - 传入 `question`（题目字典或文本）且同页有多个知识点时：优先返回与题目词面有重合的知识点；
      若完全无词面重合，只挂排第一的主知识点（1 个），绝不把同页无关知识点一并塞入。
    """
    if not page:
        return []
    hits = sorted((len(p["pages"]), i) for i, p in enumerate(catalog) if page in p["pages"])
    candidates: list[tuple[int, int, str]] = []
    seen_titles: set[str] = set()
    for span_len, i in hits:
        title = catalog[i]["title"]
        if title not in seen_titles:
            seen_titles.add(title)
            candidates.append((span_len, i, title))
    if not candidates:
        return []
    if question is None:
        return [t for _, _, t in candidates[:limit]]
    if len(candidates) == 1:
        return [candidates[0][2]][:limit]

    blob = _question_blob(question, include_points=True)
    scored = [(_kp_match_score(title, blob), span_len, i, title) for span_len, i, title in candidates]
    matched = [row for row in scored if row[0] > 0]
    if matched:
        matched.sort(key=lambda r: (-r[0], r[1], r[2]))
        return [r[3] for r in matched[:limit]]
    # 同页多知识点且完全无词面重合：只挂排第一的主知识点
    return [candidates[0][2]][:limit]


def pick_points(names: Any, catalog: Sequence[dict[str, Any]], limit: int = MAX_LINKED_POINTS) -> list[str]:
    """只留清单里有的名字（换成清单里的写法），去重，最多 `limit` 个。比对时不管空白、标点和大小写。"""
    if isinstance(names, str):
        names = re.split(r"[、,，;；]", names)
    by_key: dict[str, str] = {}
    for p in catalog:
        by_key.setdefault(stem_key(p["title"]), p["title"])
    out: list[str] = []
    for name in names if isinstance(names, (list, tuple)) else []:
        title = by_key.get(stem_key(str(name)))
        if title and title not in out:
            out.append(title)
    return out[:limit]


def check_points(
    names: Any,
    page: int,
    catalog: Sequence[dict[str, Any]],
    question: Any = None,
) -> tuple[list[str], bool]:
    """出题后的校验：不在清单里的名字丢掉；全丢光就按出处页补。返回（名字, 是否用了页码兜底）。"""
    kept = pick_points(names, catalog)
    if kept:
        return kept, False
    return link_by_pages(page, catalog, question=question), True


def resolve_points(
    names: Any,
    page: int,
    catalog: Sequence[dict[str, Any]],
    limit: int = MAX_LINKED_POINTS,
    question: Any = None,
) -> list[dict[str, Any]]:
    """把一道题的知识点名字对到知识图谱上，返回图谱里的知识点 `[{section, title, pages}]`。不调模型，不改文件。

    每个名字按顺序认一个：
    1. 和图谱里的名字一样（不管空白、标点、「的」）；
    2. 名字里含图谱知识点的全名，取最长的那个（「媒质与媒介的区别」→「媒质与媒介」）；
    3. 名字是图谱知识点名字的一段，并且那个知识点讲到了出处页（「有损压缩」→ 第 13 页的「有损压缩与无损压缩」）；
    4. 名字与出处页上知识点的专名词根重合。
    一个都没认出来就按出处页智能匹配（同页多知识点时优先词面重合，无重合只挂主知识点）。
    """
    if isinstance(names, str):
        names = re.split(r"[、,，;；]", names)
    names = [str(n) for n in names] if isinstance(names, (list, tuple)) else []
    keyed = [(_loose_key(p["title"]), p) for p in catalog]
    page_points = [p for p in catalog if page and page in p["pages"]]
    out: list[dict[str, Any]] = []
    for name in names:
        key = _loose_key(name)
        if not key:
            continue
        hit = next((p for k, p in keyed if k == key), None)
        if hit is None and len(key) >= 2:
            inside = [(len(k), p) for k, p in keyed if len(k) >= 2 and k in key]
            hit = max(inside, key=lambda x: x[0])[1] if inside else None
        if hit is None and page and len(key) >= 2:
            hit = next((p for k, p in keyed if key in k and page in p["pages"]), None)
        if hit is None and page_points:
            scored_page = [(_kp_match_score(p["title"], name), len(p["pages"]), idx, p)
                           for idx, p in enumerate(page_points)]
            scored_page = [row for row in scored_page if row[0] > 0]
            if scored_page:
                scored_page.sort(key=lambda r: (-r[0], r[1], r[2]))
                hit = scored_page[0][3]
        if hit is not None and all(hit is not p for p in out):
            out.append(hit)

    # 若原题被旧兜底塞入了同页全部知识点，结合题干正文剔除同页完全无词面重合的无关知识点
    if len(out) > 1 and page and isinstance(question, dict):
        body_blob = _question_blob(question, include_points=False)
        if body_blob.strip() and all(page in p["pages"] for p in out):
            matched_out = [p for p in out if _kp_match_score(p["title"], body_blob) > 0]
            if matched_out:
                out = matched_out

    if not out:
        by_title: dict[str, dict[str, Any]] = {}
        for p in catalog:
            by_title.setdefault(p["title"], p)
        probe = question if question is not None else {"knowledge_points": names}
        out = [by_title[t] for t in link_by_pages(page, catalog, limit, question=probe) if t in by_title]
    return [{"section": p["section"], "title": p["title"], "pages": list(p["pages"])} for p in out[:limit]]


def with_graph_points(questions: Sequence[dict[str, Any]], catalog: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """给每道题加上 `graph_points`（`resolve_points` 的结果），返回新列表。没有知识图谱时原样返回，不加这个字段。"""
    if not catalog:
        return list(questions)
    out = []
    for q in questions:
        try:
            page = int(q.get("page") or 0)
        except (TypeError, ValueError):
            page = 0
        out.append({**q, "graph_points": resolve_points(q.get("knowledge_points") or [], page, catalog, question=q)})
    return out


# ---------------------------------------------------------------- 生成

def _generate_kind(client: LLMClient, model: str, context: str, kind: str, count: int,
                   valid_pages: set[int], avoid: Sequence[str],
                   knowledge: str = "", custom_prompt: str = "") -> tuple[list[dict[str, Any]], str, str]:
    """出一个题型。`knowledge` 是 `knowledge_block()` 的结果。返回（题, 小结, 出错说明）。"""
    user = prompts.build_exercise_user_prompt(
        blocks=build_blocks(kind, count, avoid),
        knowledge=knowledge,
        notes=context,
        custom_prompt=custom_prompt,
    )
    messages = [{"role": "system", "content": prompts.PROMPT_EXERCISE_SYSTEM},
                {"role": "user", "content": user}]
    last = ""
    reply = ""
    collected: list[dict[str, Any]] = []
    monotonous_overflow: list[dict[str, Any]] = []
    seen_pool: list[tuple[str, str]] = [(s, kind) for s in avoid if str(s or "").strip()]
    template_counts: dict[str, int] = {}
    all_rejected: list[str] = []
    summary = ""
    max_tokens = min(12000, max(4500, count * 650))

    for attempt in range(4):
        try:
            reply = client.chat(model, messages, temperature=0.4, max_tokens=max_tokens)
            questions, kind_summary, rejected = parse_questions(reply, kind, valid_pages)
        except BudgetExceeded:
            raise
        except ValueError as e:
            last = f"{TYPE_LABELS[kind]}：模型回复不是合法 JSON（{e}）"
            messages = messages[:2] + [
                {"role": "assistant", "content": (reply or "")[:2000] or "（无效输出）"},
                {"role": "user", "content": "上一次的回复无法解析。仅输出 JSON，不要任何其它文字。"},
            ]
            continue
        except Exception as e:                      # 网络、鉴权等
            if collected:
                break
            return [], "", f"{TYPE_LABELS[kind]}：{e}"

        summary = summary or kind_summary
        questions, overflow = prune_monotonous_questions(
            questions,
            target_count=count,
            template_counts=template_counts,
        )
        if overflow:
            monotonous_overflow.extend(overflow)
            rejected.extend(["题干句式雷同（同一提问模板过多）"] * len(overflow))
        all_rejected.extend(rejected)

        before_n = len(collected)
        for q in questions:
            ans = _distinctive_answer(q)
            if _is_duplicate_in_pool(q["question"], kind, seen_pool, answer=ans):
                continue
            seen_pool.append((q["question"], kind, ans))
            tpl = opening_template_key(q["question"])
            if tpl:
                template_counts[tpl] = template_counts.get(tpl, 0) + 1
            collected.append(q)

        need = count - len(collected)
        if need <= 0:
            break
        if attempt >= 1 and len(collected) == before_n:
            break
        if attempt < 3:
            reason_line = (
                f"上一轮有题目未通过质检（原因：{'、'.join(sorted(set(rejected)))}）。"
                if rejected
                else "上一轮有效新题数量不足（存在少出题或与已有题库重复）。"
            )
            existing_hint = ""
            if collected:
                existing_hint = "\n以下题目已采用，请勿重复：\n" + "\n".join(f"- {q['question']}" for q in collected)
            custom_reminder = (
                f"\n并继续严格遵循教师自定义命题要求：{custom_prompt.strip()}"
                if (custom_prompt or "").strip() else ""
            )
            messages = messages[:2] + [
                {"role": "assistant", "content": (reply or "")[:3000] or "{}"},
                {
                    "role": "user",
                    "content": (
                        f"{reason_line}"
                        f"请补充生成 {need} 道新的{TYPE_LABELS[kind]}，务必改用概念辨析、误区诊断、易混对比、场景应用或边界特例等不同角度，"
                        f"禁止重复同一开头模板，确保题干自包含且先在 reasoning 验算无误后再输出正式解析。仅输出 JSON。{custom_reminder}{existing_hint}"
                    ),
                },
            ]

    if len(collected) < count and monotonous_overflow:
        for q in monotonous_overflow:
            if len(collected) >= count:
                break
            ans = _distinctive_answer(q)
            if not _is_duplicate_in_pool(q["question"], kind, seen_pool, answer=ans):
                seen_pool.append((q["question"], kind, ans))
                collected.append(q)

    if collected or not last:
        shortfall = count - len(collected)
        if shortfall > 0:
            why = f"（{'、'.join(sorted(set(all_rejected)))}）" if all_rejected else ""
            note = f"{TYPE_LABELS[kind]}：自动续补后仍缺 {shortfall} 道{why}"
        else:
            note = ""
        return collected[:count], summary, note
    return [], "", last


def generate(client: LLMClient, model: str, pages: Sequence[Any], counts: dict[str, int],
             existing: Sequence[dict[str, Any]] = (), knowledge: dict[str, Any] | None = None,
             custom_prompt: str = "", on_progress: Any = None) -> dict[str, Any]:
    """按各题型题量出题。返回 `{"questions": [...], "summary": str, "notes": [...]}`。

    各题型并行调用；和 `existing` 以及彼此之间按精确与近似题干去重。
    `knowledge` 是 `knowledge.load()` 的结果：已经有知识点时把清单交给模型，回来逐题 `check_points`；
    没传或 `source == "auto"` 时和以前一样。
    """
    def _emit(percent: int, stage: str, done: int = 0, total: int = 0, completed_batches: int = 0, total_batches: int = 0) -> None:
        if callable(on_progress):
            try:
                on_progress({
                    "percent": max(0, min(100, int(percent))),
                    "stage": stage,
                    "done": int(done),
                    "total": int(total),
                    "completedBatches": int(completed_batches),
                    "totalBatches": int(total_batches),
                })
            except Exception:
                pass

    catalog = point_catalog(knowledge)
    block = knowledge_block(catalog)
    usable_pages = filter_content_pages(pages, knowledge)
    context = build_context(usable_pages)
    valid_pages = {int(p.index) for p in usable_pages}
    wanted = [(k, max(0, min(MAX_PER_TYPE, int(counts.get(k) or 0)))) for k in TYPE_LABELS]
    wanted = [(k, n) for k, n in wanted if n]
    if not context or not wanted:
        return {"questions": [], "summary": "", "notes": ["没有可用的讲义或题量为 0"]}

    total_target = sum(n for _, n in wanted)
    total_batches = len(wanted)
    kind_names = "、".join(TYPE_LABELS[k] for k, _ in wanted)
    _emit(8, f"正在并发生成{kind_names}（目标 {total_target} 道）…", 0, total_target, 0, total_batches)

    results: dict[str, tuple[list[dict[str, Any]], str, str]] = {}
    completed_batches = 0
    done_raw = 0
    with futures.ThreadPoolExecutor(max_workers=len(wanted)) as pool:
        tasks = {
            pool.submit(
                _generate_kind,
                client,
                model,
                context,
                k,
                n,
                valid_pages,
                _select_avoid_stems(existing, kind=k),
                block,
                custom_prompt,
            ): k
            for k, n in wanted
        }
        for task in futures.as_completed(tasks):
            kind = tasks[task]
            try:
                results[kind] = task.result()
            except BudgetExceeded as e:
                results[kind] = ([], "", f"{TYPE_LABELS[kind]}：{e}")
            completed_batches += 1
            done_raw += len(results[kind][0])
            pct = 10 + int(76 * completed_batches / max(1, total_batches))
            _emit(
                pct,
                f"已完成{TYPE_LABELS[kind]}（+{len(results[kind][0])} 道），进度 {completed_batches}/{total_batches}",
                min(done_raw, total_target),
                total_target,
                completed_batches,
                total_batches,
            )

    _emit(90, "正在去重、校验解析并关联知识点…", min(done_raw, total_target), total_target, total_batches, total_batches)

    seen_pool: list[tuple[str, str, str]] = [
        (str(q.get("question") or ""), str(q.get("type") or ""), _distinctive_answer(q))
        for q in existing
        if isinstance(q, dict) and str(q.get("question") or "").strip()
    ]
    out, notes, summary = [], [], ""
    fell_back = 0
    now = time.strftime("%Y-%m-%d %H:%M:%S")
    for kind, _ in wanted:
        questions, kind_summary, note = results.get(kind, ([], "", ""))
        summary = summary or kind_summary
        if note:
            notes.append(note)
        for q in questions:
            ans = _distinctive_answer(q)
            if not stem_key(q["question"]) or _is_duplicate_in_pool(q["question"], kind, seen_pool, answer=ans):
                continue
            seen_pool.append((q["question"], kind, ans))
            if catalog:
                q["knowledge_points"], used_pages = check_points(q["knowledge_points"], q["page"], catalog)
                fell_back += used_pages
            out.append({"id": uuid.uuid4().hex[:10], "difficulty": "中", **q, "reviewed": False, "created_at": now})
    sem_pool = _SemanticDedupPool(existing, enabled=isinstance(client, LLMClient) and bool(getattr(client, "api_key", "")))
    if sem_pool.active and out:
        out = sem_pool.filter_unique(out)
    if fell_back:
        notes.append(f"{fell_back} 道题给的知识点不在清单里，已按出处页对应")
    return {"questions": out, "summary": summary, "notes": notes}


def _split_quota_batches(
    items: Sequence[tuple[dict[str, Any], int]],
    max_points: int = QUOTA_BATCH_MAX_POINTS,
    max_questions: int = QUOTA_BATCH_MAX_QUESTIONS,
) -> list[list[tuple[dict[str, Any], int]]]:
    """将同一题型的知识点按「每批最多 6 个知识点且每批总题数最多 18 道」切分为若干 batch。"""
    batches: list[list[tuple[dict[str, Any], int]]] = []
    cur: list[tuple[dict[str, Any], int]] = []
    cur_total = 0
    for kp, n in items:
        if cur and (len(cur) >= max_points or cur_total + n > max_questions):
            batches.append(cur)
            cur = []
            cur_total = 0
        cur.append((kp, n))
        cur_total += n
    if cur:
        batches.append(cur)
    return batches


def _generate_quota_batch(
    client: LLMClient,
    model: str,
    context: str,
    kind: str,
    batch_items: Sequence[tuple[dict[str, Any], int]],
    valid_pages: set[int],
    avoid: Sequence[str],
    knowledge_str: str = "",
    custom_prompt: str = "",
) -> tuple[list[dict[str, Any]], str, str]:
    """按单个题型批次调用模型精准命题。返回（合格题列表, 小结, 出错或丢弃说明）。"""
    batch_total = sum(int(n) for _, n in batch_items)
    user = prompts.build_exercise_user_prompt(
        blocks=build_quota_blocks(kind, batch_items, avoid),
        knowledge=knowledge_str,
        notes=context,
        custom_prompt=custom_prompt,
    )
    messages = [
        {"role": "system", "content": prompts.PROMPT_EXERCISE_SYSTEM},
        {"role": "user", "content": user},
    ]
    last = ""
    reply = ""
    collected: list[dict[str, Any]] = []
    batch_overflow: list[dict[str, Any]] = []
    seen_pool: list[tuple[str, str]] = [(s, kind) for s in avoid if str(s or "").strip()]
    template_counts: dict[str, int] = {}
    all_rejected: list[str] = []
    summary = ""
    max_tokens = min(12000, max(4500, batch_total * 650))

    for attempt in range(4):
        try:
            reply = client.chat(model, messages, temperature=0.4, max_tokens=max_tokens)
            questions, batch_sum, rejected = parse_questions(reply, kind, valid_pages)
        except BudgetExceeded:
            raise
        except ValueError as e:
            last = f"{TYPE_LABELS[kind]}：模型回复不是合法 JSON（{e}）"
            messages = messages[:2] + [
                {"role": "assistant", "content": (reply or "")[:2000] or "（无效输出）"},
                {"role": "user", "content": "上一次的回复无法解析。仅输出 JSON，不要任何其它文字。"},
            ]
            continue
        except Exception as e:
            if collected:
                break
            return [], "", f"{TYPE_LABELS[kind]}：{e}"

        summary = summary or batch_sum
        questions, overflow = prune_monotonous_questions(
            questions,
            target_count=batch_total,
            template_counts=template_counts,
        )
        if overflow:
            batch_overflow.extend(overflow)
            rejected.extend(["题干句式雷同（同一提问模板过多）"] * len(overflow))
        all_rejected.extend(rejected)

        before_n = len(collected)
        for q in questions:
            ans = _distinctive_answer(q)
            if _is_duplicate_in_pool(q["question"], kind, seen_pool, answer=ans):
                continue
            seen_pool.append((q["question"], kind, ans))
            tpl = opening_template_key(q["question"])
            if tpl:
                template_counts[tpl] = template_counts.get(tpl, 0) + 1
            collected.append(q)

        need = batch_total - len(collected)
        if need <= 0:
            break
        if attempt >= 1 and len(collected) == before_n:
            break
        if attempt < 3:
            reason_line = (
                f"上一轮有题目未通过质检（原因：{'、'.join(sorted(set(rejected)))}）。"
                if rejected
                else "上一轮有效新题数量不足（存在少出题或与已有题库重复）。"
            )
            existing_hint = ""
            if collected:
                existing_hint = "\n以下题目已采用，请勿重复：\n" + "\n".join(f"- {q['question']}" for q in collected)
            kp_hint = "、".join(f"「{kp['title']}」" for kp, _ in batch_items)
            custom_reminder = (
                f"\n并继续严格遵循教师自定义命题要求：{custom_prompt.strip()}"
                if (custom_prompt or "").strip() else ""
            )
            messages = messages[:2] + [
                {"role": "assistant", "content": (reply or "")[:3000] or "{}"},
                {
                    "role": "user",
                    "content": (
                        f"{reason_line}"
                        f"请围绕本批目标知识点（{kp_hint}）再补充生成 {need} 道新的{TYPE_LABELS[kind]}，"
                        f"务必改用概念辨析、误区诊断、易混对比、场景应用或边界特例等不同角度，禁止重复同一开头模板，"
                        f"确保题干自包含且先在 reasoning 验算无误后再输出正式解析。仅输出 JSON。{custom_reminder}{existing_hint}"
                    ),
                },
            ]

    if len(collected) < batch_total and batch_overflow:
        for q in batch_overflow:
            if len(collected) >= batch_total:
                break
            ans = _distinctive_answer(q)
            if not _is_duplicate_in_pool(q["question"], kind, seen_pool, answer=ans):
                seen_pool.append((q["question"], kind, ans))
                collected.append(q)

    if collected or not last:
        shortfall = batch_total - len(collected)
        if shortfall > 0:
            why = f"（{'、'.join(sorted(set(all_rejected)))}）" if all_rejected else ""
            note = f"{TYPE_LABELS[kind]}：自动续补后仍缺 {shortfall} 道{why}"
        else:
            note = ""
        return collected, summary, note
    return [], "", last


def _assign_batch_questions(
    questions: Sequence[dict[str, Any]],
    batch_items: Sequence[tuple[dict[str, Any], int]],
    seen: set[str],
    valid_catalog: Sequence[dict[str, Any]],
    seen_pool: list[tuple[str, ...]] | None = None,
) -> list[list[dict[str, Any]]]:
    """将模型返回的合格题目去重后匹配归位到本批目标知识点，并按目标题量精确截断。"""
    candidates: list[dict[str, Any]] = []
    local_seen: set[str] = set()
    local_pool: list[tuple[str, ...]] = list(seen_pool or [])
    for q in questions:
        key = stem_key(q["question"])
        q_kind = str(q.get("type") or "")
        ans = _distinctive_answer(q)
        if not key or key in seen or key in local_seen or _is_duplicate_in_pool(q["question"], q_kind, local_pool, answer=ans):
            continue
        local_seen.add(key)
        local_pool.append((q["question"], q_kind, ans))
        candidates.append(dict(q))

    buckets: list[list[dict[str, Any]]] = [[] for _ in batch_items]
    assigned = [False] * len(candidates)
    kp_loose_keys = [_kp_norm_key(kp["title"]) for kp, _ in batch_items]

    def needy_indices() -> list[int]:
        return [i for i, (_, n) in enumerate(batch_items) if len(buckets[i]) < n]

    # 1a. 优先按题目 knowledge_points 与目标 title 精确匹配
    for q_idx, q in enumerate(candidates):
        needy = needy_indices()
        if not needy:
            break
        raw_pts = q.get("knowledge_points") or []
        page = int(q.get("page") or 0)
        for raw_pt in raw_pts:
            rk = _kp_norm_key(str(raw_pt))
            if not rk:
                continue
            hits = [i for i in needy if kp_loose_keys[i] == rk]
            if hits:
                best_i = next((i for i in hits if page and page in batch_items[i][0]["pages"]), hits[0])
                buckets[best_i].append(q)
                assigned[q_idx] = True
                break

    # 1b. 包含关系匹配（跳过已精确指向本批满额知识点的多余题）
    for q_idx, q in enumerate(candidates):
        if assigned[q_idx]:
            continue
        needy = needy_indices()
        if not needy:
            break
        raw_pts = [str(p) for p in (q.get("knowledge_points") or [])]
        raw_keys = [_kp_norm_key(p) for p in raw_pts if len(_kp_norm_key(p)) >= 2]
        if any(rk in kp_loose_keys for rk in raw_keys):
            continue
        page = int(q.get("page") or 0)
        for rk in raw_keys:
            hits = [
                i for i in needy
                if len(kp_loose_keys[i]) >= 2 and (kp_loose_keys[i] in rk or rk in kp_loose_keys[i])
            ]
            if hits:
                best_i = next((i for i in hits if page and page in batch_items[i][0]["pages"]), hits[0])
                buckets[best_i].append(q)
                assigned[q_idx] = True
                break

    # 2. 次选按 q["page"] 匹配到本批仍缺题的目标知识点
    for q_idx, q in enumerate(candidates):
        if assigned[q_idx]:
            continue
        needy = needy_indices()
        if not needy:
            break
        page = int(q.get("page") or 0)
        if page <= 0:
            continue
        page_hits = [i for i in needy if page in batch_items[i][0]["pages"]]
        if page_hits:
            if len(page_hits) == 1:
                best_i = page_hits[0]
            else:
                blob = _question_blob(q, include_points=True)
                best_i = max(page_hits, key=lambda i: (_kp_match_score(batch_items[i][0]["title"], blob), -i))
            buckets[best_i].append(q)
            assigned[q_idx] = True

    # 3. 兜底分配给本批仍缺额的知识点
    for q_idx, q in enumerate(candidates):
        if assigned[q_idx]:
            continue
        needy = needy_indices()
        if not needy:
            break
        blob = _question_blob(q, include_points=True)
        best_i = max(needy, key=lambda i: (_kp_match_score(batch_items[i][0]["title"], blob), -i))
        buckets[best_i].append(q)
        assigned[q_idx] = True

    for (kp, target_n), bucket in zip(batch_items, buckets):
        del bucket[target_n:]
        target_title = kp["title"]
        for q in bucket:
            seen.add(stem_key(q["question"]))
            if seen_pool is not None:
                seen_pool.append((q["question"], str(q.get("type") or ""), _distinctive_answer(q)))
            others = [
                t for t in pick_points(q.get("knowledge_points") or [], valid_catalog, limit=MAX_LINKED_POINTS + 1)
                if t != target_title
            ]
            q["knowledge_points"] = [target_title, *others][:MAX_LINKED_POINTS]
            if not q.get("page") and kp.get("pages"):
                q["page"] = kp["pages"][0]

    return buckets


def generate_by_point_quotas(
    client: LLMClient,
    model: str,
    pages: Sequence[Any],
    quotas: Sequence[dict[str, Any]],
    existing: Sequence[dict[str, Any]] = (),
    knowledge: dict[str, Any] | None = None,
    custom_prompt: str = "",
    on_progress: Any = None,
) -> dict[str, Any]:
    """按每个知识点的指定题型配额精确出题。

    返回格式与 `generate()` 完全一致：`{"questions": out, "summary": summary, "notes": notes}`。
    """
    catalog = point_catalog(knowledge)
    non_empty_by_index: dict[int, Any] = {}
    for p in pages:
        text = (getattr(p, "text", "") or "").strip()
        if text:
            non_empty_by_index[int(p.index)] = p

    notes: list[str] = []
    merged_kps: dict[tuple[str, str], dict[str, Any]] = {}

    for raw in quotas or ():
        if not isinstance(raw, dict):
            continue
        raw_title = str(raw.get("title") or "").strip()
        if not raw_title:
            continue
        raw_section = str(raw.get("section") or "").strip()

        counts: dict[str, int] = {}
        for k in TYPE_LABELS:
            try:
                val = int(raw.get(k) or 0)
            except (TypeError, ValueError):
                val = 0
            counts[k] = max(0, min(MAX_PER_POINT_TYPE, val))

        if sum(counts.values()) <= 0:
            continue

        matched_cat = match_catalog_point(catalog, raw_title, raw_section)
        title = matched_cat["title"] if matched_cat else raw_title
        section = matched_cat["section"] if matched_cat else (raw_section or _knowledge.WHOLE_CHAPTER)

        if "pages" in raw and raw.get("pages") is not None:
            raw_pages = raw.get("pages")
        elif matched_cat is not None:
            raw_pages = matched_cat.get("pages") or []
        else:
            raw_pages = []

        kp_pages: list[int] = []
        for v in (raw_pages if isinstance(raw_pages, (list, tuple, set)) else []):
            try:
                pno = int(v)
            except (TypeError, ValueError):
                continue
            if pno > 0 and pno in non_empty_by_index and pno not in kp_pages:
                kp_pages.append(pno)
        kp_pages.sort()

        if not kp_pages:
            notes.append(f"知识点「{title}」未关联有效讲义页码，已跳过")
            continue

        key = (section, title)
        if key in merged_kps:
            prev = merged_kps[key]
            prev["pages"] = sorted(set(prev["pages"]) | set(kp_pages))
            for k in TYPE_LABELS:
                prev[k] = min(MAX_PER_POINT_TYPE, prev[k] + counts[k])
        else:
            merged_kps[key] = {
                "title": title,
                "section": section,
                "pages": kp_pages,
                **counts,
            }

    valid_kps = list(merged_kps.values())
    if not valid_kps:
        if not notes:
            notes.append("没有可用的讲义或题量为 0")
        return {"questions": [], "summary": "", "notes": notes}

    valid_catalog: list[dict[str, Any]] = list(catalog)
    known_stems = {stem_key(c["title"]) for c in valid_catalog}
    for kp in valid_kps:
        sk = stem_key(kp["title"])
        if sk and sk not in known_stems:
            known_stems.add(sk)
            valid_catalog.append({"section": kp["section"], "title": kp["title"], "pages": list(kp["pages"])})

    kind_batches: dict[str, list[list[tuple[dict[str, Any], int]]]] = {}
    work_units: list[tuple[str, int, list[tuple[dict[str, Any], int]]]] = []
    for kind in TYPE_LABELS:
        items = [(kp, int(kp[kind])) for kp in valid_kps if int(kp[kind]) > 0]
        if not items:
            continue
        batches = _split_quota_batches(items)
        kind_batches[kind] = batches
        for b_idx, b_items in enumerate(batches):
            work_units.append((kind, b_idx, b_items))

    if not work_units:
        if not notes:
            notes.append("没有可用的讲义或题量为 0")
        return {"questions": [], "summary": "", "notes": notes}

    batch_results: dict[tuple[str, int], tuple[list[dict[str, Any]], str, str]] = {}
    total_target = sum(n for _, _, b_items in work_units for _, n in b_items)
    total_batches = len(work_units)

    def _emit_kp(percent: int, stage: str, done: int = 0, completed_batches: int = 0) -> None:
        if callable(on_progress):
            try:
                on_progress({
                    "percent": max(0, min(100, int(percent))),
                    "stage": stage,
                    "done": int(done),
                    "total": int(total_target),
                    "completedBatches": int(completed_batches),
                    "totalBatches": int(total_batches),
                })
            except Exception:
                pass

    _emit_kp(8, f"正在按知识点分 {total_batches} 批并发命题（目标 {total_target} 道）…", 0, 0)
    completed_batches = 0
    done_raw = 0

    with futures.ThreadPoolExecutor(max_workers=QUOTA_MAX_WORKERS) as pool:
        future_map = {}
        for kind, b_idx, b_items in work_units:
            batch_page_nums = sorted({pno for kp, _ in b_items for pno in kp["pages"]})
            batch_pages = [non_empty_by_index[pno] for pno in batch_page_nums if pno in non_empty_by_index]
            context = build_context(batch_pages, skip_filter=True)
            valid_pages = {int(p.index) for p in batch_pages}
            batch_cat = [
                {"section": kp["section"], "title": kp["title"], "pages": list(kp["pages"])}
                for kp, _ in b_items
            ]
            k_block = knowledge_block(batch_cat)
            batch_avoid = _select_avoid_stems(
                existing,
                kind=kind,
                batch_points=[kp["title"] for kp, _ in b_items],
            )
            fut = pool.submit(
                _generate_quota_batch,
                client,
                model,
                context,
                kind,
                b_items,
                valid_pages,
                batch_avoid,
                k_block,
                custom_prompt,
            )
            future_map[fut] = (kind, b_idx)

        for fut in futures.as_completed(future_map):
            key = future_map[fut]
            try:
                batch_results[key] = fut.result()
            except BudgetExceeded as e:
                batch_results[key] = ([], "", f"{TYPE_LABELS[key[0]]}：{e}")
            completed_batches += 1
            batch_qs = batch_results[key][0]
            done_raw += len(batch_qs)
            pct = 10 + int(76 * completed_batches / max(1, total_batches))
            _emit_kp(
                pct,
                f"已完成第 {completed_batches}/{total_batches} 批（{TYPE_LABELS[key[0]]}，+{len(batch_qs)} 道）",
                min(done_raw, total_target),
                completed_batches,
            )

    _emit_kp(90, "正在语义去重并归类到对应知识点…", min(done_raw, total_target), total_batches)

    seen = {stem_key(str(q.get("question") or "")) for q in existing if isinstance(q, dict) and stem_key(str(q.get("question") or ""))}
    seen_pool: list[tuple[str, str, str]] = [
        (str(q.get("question") or ""), str(q.get("type") or ""), _distinctive_answer(q))
        for q in existing
        if isinstance(q, dict) and str(q.get("question") or "").strip()
    ]
    sem_pool = _SemanticDedupPool(existing, enabled=isinstance(client, LLMClient) and bool(getattr(client, "api_key", "")))
    out: list[dict[str, Any]] = []
    summary = ""
    now = time.strftime("%Y-%m-%d %H:%M:%S")

    for kind in TYPE_LABELS:
        for b_idx, b_items in enumerate(kind_batches.get(kind, [])):
            questions, batch_summary, batch_note = batch_results.get((kind, b_idx), ([], "", ""))
            summary = summary or batch_summary
            if batch_note:
                notes.append(batch_note)
            if sem_pool.active and questions:
                questions = sem_pool.filter_unique(questions)
            buckets = _assign_batch_questions(questions, b_items, seen, valid_catalog, seen_pool=seen_pool)
            for (kp, target_n), bucket in zip(b_items, buckets):
                for q in bucket:
                    out.append({"id": uuid.uuid4().hex[:10], "difficulty": "中", **q, "reviewed": False, "created_at": now})
                if len(bucket) < target_n:
                    notes.append(
                        f"知识点「{kp['title']}」的{TYPE_LABELS[kind]}请求 {target_n} 道，实际生成 {len(bucket)} 道"
                    )

    return {"questions": out, "summary": summary, "notes": notes}


# ---------------------------------------------------------------- 已有习题补知识点关联

def build_question_list(questions: Sequence[dict[str, Any]]) -> str:
    """补关联提示词里的习题：`【题 n】（出处：第 p 页）题干`，选择题下一行带正确答案的文字。"""
    lines: list[str] = []
    for no, q in enumerate(questions, 1):
        try:
            page = int(q.get("page") or 0)
        except (TypeError, ValueError):
            page = 0
        where = f"出处：第 {page} 页" if page else "出处页不明"
        lines.append(f"【题 {no}】（{where}）{str(q.get('question') or '').strip()}")
        qtype = str(q.get("type") or "")
        if qtype == "judge":
            continue
        if qtype in ("blank", "short"):
            ans = answer_text(q)
            if ans:
                lines.append(f"  答案：{ans[:120]}")
            continue
        options = q.get("options") if isinstance(q.get("options"), dict) else {}
        answer = q.get("answer")
        texts = [str(options[a]) for a in (answer if isinstance(answer, list) else [answer])
                 if isinstance(a, str) and options.get(a)]
        if texts:
            lines.append(f"  答案：{'；'.join(texts)}")
    return "\n".join(lines)


def parse_links(text: str, count: int, catalog: Sequence[dict[str, Any]]) -> dict[int, list[str]]:
    """补关联的模型回复 → `{题号: 清单里的名字}`。没给出任何清单里名字的题不在结果里。

    JSON 本身坏了抛 ValueError。
    """
    data = _extract_json(text)
    if isinstance(data, dict):
        data = data.get("links")
    if isinstance(data, dict):                      # {"1": [...], "2": [...]} 这种写法也认
        data = [{"no": k, "knowledge_points": v} for k, v in data.items()]
    if not isinstance(data, list):
        raise ValueError("JSON 里没有 links 列表")
    out: dict[int, list[str]] = {}
    for item in data:
        if not isinstance(item, dict):
            continue
        match = re.search(r"\d+", str(item.get("no") or ""))
        no = int(match.group()) if match else 0
        if not 1 <= no <= count or no in out:
            continue
        names = item.get("knowledge_points", item.get("points"))
        picked = pick_points(names, catalog)
        if picked:
            out[no] = picked
    return out


def link_knowledge(client: LLMClient, model: str, directory: Path) -> dict[str, Any]:
    """让模型给本章已有的习题挑知识点（只能从知识点清单里选），写回 `习题.json`。

    一次调用把全部习题（题干、出处页、选择题的正确答案）和清单交给模型。每道题只改 `knowledge_points`，
    别的字段原样不动；模型没给出清单里名字的题保持原样，不拿页码兜底去盖。
    返回 `{"questions": [...], "linked": 改了几道, "notes": [...]}`。

    没有知识点、没有习题抛 ValueError；网络、鉴权出错，两次都不是合法 JSON，或者一道也没对上，
    抛 RuntimeError，文件不动；超预算抛 BudgetExceeded。
    """
    directory = Path(directory)
    catalog = point_catalog(_knowledge.load(directory))
    if not catalog:
        raise ValueError("先生成知识点")
    questions = load(directory)["questions"]
    if not questions:
        raise ValueError("这一章还没有习题")

    user = prompts.PROMPT_EXERCISE_LINK_USER.format(points=build_point_list(catalog),
                                                    questions=build_question_list(questions))
    messages = [{"role": "system", "content": prompts.PROMPT_EXERCISE_LINK_SYSTEM},
                {"role": "user", "content": user}]
    links: dict[int, list[str]] | None = None
    problem = ""
    reply = ""
    for _ in range(2):
        try:
            reply = client.chat(model, messages, temperature=0.2,
                                max_tokens=min(8000, 1000 + 60 * len(questions)))
            links = parse_links(reply, len(questions), catalog)
            break
        except BudgetExceeded:
            raise
        except ValueError as e:
            problem = f"模型回复不是合法 JSON（{e}）"
            messages = messages[:2] + [
                {"role": "assistant", "content": (reply or "")[:2000] or "（无效输出）"},
                {"role": "user", "content": "上一次的回复无法解析。仅输出 JSON，不要任何其它文字。"},
            ]
        except Exception as e:                      # 网络、鉴权等
            raise RuntimeError(str(e)) from e
    if links is None:
        raise RuntimeError(problem or "模型没有返回关联")
    if not links:
        raise RuntimeError("模型给的知识点都不在清单里")

    picked = {questions[no - 1]["id"]: names for no, names in links.items()}
    # 模型调用要一阵子，期间老师可能改过别的题：写之前重新读一遍文件，只换这几道题的 knowledge_points
    path = directory / EXERCISE_FILE
    doc = json.loads(path.read_text(encoding="utf-8"))
    linked = 0
    for q in doc.get("questions") or []:
        if isinstance(q, dict) and q.get("id") in picked:
            q["knowledge_points"] = picked[q["id"]]
            linked += 1
    _atomic_write(path, doc)
    missed = len(questions) - len(links)
    notes = [f"{missed} 道题模型没有给出清单里的知识点，保持原样"] if missed else []
    return {"questions": load(directory)["questions"], "linked": linked, "notes": notes}


# ---------------------------------------------------------------- 存取

def load(directory: Path) -> dict[str, Any]:
    try:
        data = json.loads((Path(directory) / EXERCISE_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    questions = []
    for q in data.get("questions") or []:
        if isinstance(q, dict) and q.get("id"):
            if "explanation" in q:
                q = {**q, "explanation": clean_explanation(q.get("explanation"))}
            questions.append(q)
    return {"questions": questions, "summary": str(data.get("summary") or "")}


def _atomic_write(path: Path, doc: Any) -> None:
    """先写临时文件再整个换上去，写到一半断电也不会留下半截 JSON。"""
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def save(directory: Path, data: dict[str, Any]) -> None:
    cleaned = [
        {**q, "explanation": clean_explanation(q.get("explanation"))}
        if isinstance(q, dict) and "explanation" in q else q
        for q in (data.get("questions") or [])
    ]
    _atomic_write(Path(directory) / EXERCISE_FILE,
                  {"questions": cleaned, "summary": data.get("summary") or ""})


def apply_edit(question: dict[str, Any], patch: dict[str, Any], valid_pages: set[int]) -> str:
    """老师改一道题。改完重新校验；不合格返回原因且不改动。"""
    if set(patch) <= {"reviewed"}:
        question["reviewed"] = bool(patch.get("reviewed"))
        return ""
    merged = {
        "question": patch.get("question", question.get("question")),
        "options": patch.get("options", question.get("options")),
        "answer": patch.get("answer", question.get("answer")),
        "explanation": patch.get("explanation", question.get("explanation")),
        "knowledge_points": patch.get("knowledge_points", question.get("knowledge_points")),
        "page_number": patch.get("page", question.get("page")),
        "difficulty": patch.get("difficulty", question.get("difficulty")),
    }
    fixed, reason = normalize_question(
        merged,
        str(question.get("type") or "single"),
        valid_pages,
        strict_explanation=False,
    )
    if not fixed:
        return reason
    question.update(fixed)
    if "difficulty" not in fixed and "difficulty" in question:
        del question["difficulty"]
    if "reviewed" in patch:
        question["reviewed"] = bool(patch["reviewed"])
    return ""


# ---------------------------------------------------------------- 导出 Excel

EXPORT_COLUMNS = ("题型", "题干", "选项A", "选项B", "选项C", "选项D", "正确答案", "答案解析", "知识点", "讲义页码")
_EXPORT_WIDTHS = (10, 60, 24, 24, 24, 24, 10, 50, 24, 10)

#: 超星学习通官方题库导入模板（20 列，按学习通导出模板对齐）
XUEXITONG_COLUMNS = (
    "目录", "题目类型", "自定义题型", "大题题干", "小题题型", "小题题干",
    "正确答案", "答案解析", "难易度", "知识点", "标签", "选项数",
    "选项A", "选项B", "选项C", "选项D", "选项E", "选项F", "选项G", "选项H",
)
XUEXITONG_WIDTHS = (24, 10, 12, 56, 10, 14, 12, 48, 8, 24, 16, 8, 22, 22, 22, 22, 16, 16, 16, 16)
_INVALID_XML_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
_DIFFICULTY_MAP = {
    "易": "易", "容易": "易", "简单": "易",
    "中": "中", "中等": "中", "一般": "中",
    "难": "难", "困难": "难", "较难": "难",
}


def _sorted_questions(questions: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """按题型顺序与讲义页码排序。"""
    order = {k: i for i, k in enumerate(TYPE_LABELS)}
    return sorted(questions, key=lambda q: (order.get(str(q.get("type")), 9), int(q.get("page") or 0)))


def _point_titles(question: dict[str, Any]) -> list[str]:
    """优先取对齐到知识图谱后的知识点名称，否则取题目自带名称。"""
    if question.get("graph_points"):
        return [str(p["title"]) for p in question["graph_points"]]
    return [str(p) for p in (question.get("knowledge_points") or [])]


def answer_text(question: dict[str, Any]) -> str:
    """Excel 与展示里的答案写法：单选 `A`，多选 `AC`，判断 `正确` / `错误`，填空 `答案一；答案二`，简答为全文。"""
    qtype = str(question.get("type") or "")
    answer = question.get("answer")
    if qtype == "judge":
        return _JUDGE_OPTIONS.get(str(answer), "")
    if qtype == "blank":
        if isinstance(answer, (list, tuple)):
            return "；".join(str(a).strip() for a in answer if str(a).strip())
        return str(answer or "").strip()
    if qtype == "short":
        if isinstance(answer, (list, tuple)):
            return "\n".join(str(a).strip() for a in answer if str(a).strip())
        return str(answer or "").strip()
    if isinstance(answer, list):
        return "".join(str(a).upper() for a in answer)
    return str(answer or "").upper()


def export_rows(questions: Sequence[dict[str, Any]]) -> list[list[str]]:
    rows = [list(EXPORT_COLUMNS)]
    for q in _sorted_questions(questions):
        qtype = str(q.get("type") or "")
        options = q.get("options") or {}
        judge = qtype == "judge"
        no_opts = qtype in ("blank", "short")
        rows.append([
            TYPE_LABELS.get(qtype, ""),
            str(q.get("question") or ""),
            *["" if no_opts or (judge and k in "cd") else str(options.get(k) or "") for k in "abcd"],
            answer_text(q),
            str(q.get("explanation") or ""),
            "；".join(_point_titles(q)),
            str(q.get("page") or ""),
        ])
    return rows


def _blank_answers(question: dict[str, Any]) -> list[str]:
    """填空题逐空答案列表（最多 8 空，对应学习通模板 选项A～选项H）。"""
    answer = question.get("answer")
    if isinstance(answer, (list, tuple)):
        return [str(x).strip() for x in answer if str(x).strip()][:8]
    raw = str(answer or "").strip()
    if not raw:
        return []
    return [s.strip() for s in re.split(r"[；;\r\n]+", raw) if s.strip()][:8]


def _short_answer(question: dict[str, Any]) -> str:
    """简答题参考答案正文。"""
    answer = question.get("answer")
    if isinstance(answer, (list, tuple)):
        return "\n".join(str(x).strip() for x in answer if str(x).strip())
    return str(answer or "").strip()


def _xuexitong_catalog_path(catalog_name: str) -> str:
    """学习通目录列格式：留空进根目录；非空以 `/` 开头（如 `/计算机`、`/子文件夹/子文件夹`）。"""
    parts = [p.strip() for p in re.split(r"[/\\]+", str(catalog_name or "").strip()) if p.strip()]
    return "/" + "/".join(parts) if parts else ""


def _xuexitong_difficulty(raw: Any) -> str:
    text = str(raw or "").strip()
    return _DIFFICULTY_MAP.get(text, text if text in ("易", "中", "难") else "")


def xuexitong_answer(question: dict[str, Any]) -> str:
    """学习通 20 列模板里的「正确答案」列：

    - 单选：大写 `A`～`D`；
    - 多选：大写连续字母 `BCD`（无逗号空格）；
    - 判断：大写 `A`（正确）/ `B`（错误）；
    - 填空：留空（各空答案填在 选项A～选项H，选项数 = 空数）；
    - 简答：`A`（参考答案正文填在 选项A，选项数 = 1）。
    """
    qtype = str(question.get("type") or "")
    answer = question.get("answer")
    if qtype == "judge":
        val = str(answer[0] if isinstance(answer, (list, tuple)) and answer else answer or "").strip().lower()
        if val == "a" or val in _TRUE_WORDS:
            return "A"
        if val == "b" or val in _FALSE_WORDS:
            return "B"
        return ""
    if qtype == "multiple":
        return "".join(a.upper() for a in _letters(answer))
    if qtype == "blank":
        return ""
    if qtype == "short":
        return "A" if _short_answer(question) else ""
    letters = _letters(answer)
    return letters[0].upper() if letters else ""


def export_xuexitong_rows(
    questions: Sequence[dict[str, Any]],
    catalog_name: str = "",
    *,
    preserve_order: bool = False,
) -> list[list[str]]:
    """按超星学习通官方 20 列模板导出题目行（含表头）。"""
    rows = [list(XUEXITONG_COLUMNS)]
    catalog = _xuexitong_catalog_path(catalog_name)
    ordered = list(questions) if preserve_order else _sorted_questions(questions)
    for q in ordered:
        qtype = str(q.get("type") or "")
        options = q.get("options") if isinstance(q.get("options"), dict) else {}
        opt_cells = [""] * 8
        if qtype == "blank":
            blanks = _blank_answers(q)
            for idx, val in enumerate(blanks[:8]):
                opt_cells[idx] = val
            opt_count = str(len(blanks)) if blanks else ""
        elif qtype == "short":
            ref = _short_answer(q)
            if ref:
                opt_cells[0] = ref
                opt_count = "1"
            else:
                opt_count = ""
        elif qtype == "judge":
            opt_cells[0] = "正确"
            opt_cells[1] = "错误"
            opt_count = "2"
        else:
            for idx, k in enumerate("abcdefgh"):
                opt_cells[idx] = str(options.get(k) or "").strip()
            count = sum(1 for v in opt_cells if v)
            opt_count = str(count) if count else ""
        raw_tags = q.get("tags")
        if isinstance(raw_tags, (list, tuple)):
            tags_str = "；".join(str(t).strip() for t in raw_tags if str(t).strip())
        else:
            tags_str = str(raw_tags or "").strip()
        rows.append([
            catalog,
            TYPE_LABELS.get(qtype, ""),
            "",
            str(q.get("question") or ""),
            "",
            "",
            xuexitong_answer(q),
            str(q.get("explanation") or ""),
            _xuexitong_difficulty(q.get("difficulty")),
            "；".join(_point_titles(q)),
            tags_str,
            opt_count,
            *opt_cells,
        ])
    return rows


def _column(index: int) -> str:
    name = ""
    index += 1
    while index:
        index, rem = divmod(index - 1, 26)
        name = chr(65 + rem) + name
    return name


def _xml_text(value: Any, entities: dict[str, str] | None = None) -> str:
    """剔除 XML 1.0 非法控制字符后再转义文本。"""
    cleaned = _INVALID_XML_CHARS.sub("", str(value))
    return escape(cleaned, entities or {})


def _resolve_widths(rows: Sequence[Sequence[str]], widths: Sequence[int] | None) -> list[int]:
    """确定每列列宽：优先用显式列宽并按最大列数对齐，否则按模板自动匹配。"""
    max_cols = max((len(r) for r in rows), default=len(EXPORT_COLUMNS))
    if widths is not None:
        return (list(widths) + [18] * max_cols)[:max_cols]
    if max_cols == len(EXPORT_COLUMNS) and (not rows or tuple(rows[0]) == EXPORT_COLUMNS):
        return list(_EXPORT_WIDTHS)
    if max_cols == len(XUEXITONG_WIDTHS):
        return list(XUEXITONG_WIDTHS)
    return [18] * max_cols


def _styles_xml(header_fill: str = "") -> str:
    """生成最小 `xl/styles.xml`；若指定 `header_fill`，为表头样式 `s="1"` 加上纯色填充。"""
    color = re.sub(r"[^0-9A-Fa-f]", "", (header_fill or "").lstrip("#")).upper()
    fills = ['<fill><patternFill patternType="none"/></fill>',
             '<fill><patternFill patternType="gray125"/></fill>']
    header_xf = '<xf numFmtId="0" fontId="1" fillId="0" borderId="0" xfId="0" applyFont="1"/>'
    if len(color) in (6, 8):
        rgb = color if len(color) == 8 else f"FF{color}"
        fills.append(f'<fill><patternFill patternType="solid"><fgColor rgb="{rgb}"/></patternFill></fill>')
        header_xf = '<xf numFmtId="0" fontId="1" fillId="2" borderId="0" xfId="0" applyFont="1" applyFill="1"/>'
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        '<fonts count="2"><font><sz val="11"/><name val="微软雅黑"/></font>'
        '<font><b/><sz val="11"/><name val="微软雅黑"/></font></fonts>'
        f'<fills count="{len(fills)}">{"".join(fills)}</fills>'
        '<borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>'
        '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
        f'<cellXfs count="2"><xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>{header_xf}</cellXfs>'
        '</styleSheet>'
    )


def _build_worksheet_xml(rows: Sequence[Sequence[str]], widths: Sequence[int] | None = None) -> str:
    col_widths = _resolve_widths(rows, widths)
    cols = "".join(f'<col min="{i}" max="{i}" width="{w}" customWidth="1"/>' for i, w in enumerate(col_widths, 1))
    cols_xml = f"<cols>{cols}</cols>" if cols else ""
    body = []
    for r, row in enumerate(rows, 1):
        style = ' s="1"' if r == 1 else ""
        cells = "".join(
            f'<c r="{_column(c)}{r}" t="inlineStr"{style}>'
            f'<is><t xml:space="preserve">{_xml_text(value)}</t></is></c>'
            for c, value in enumerate(row))
        body.append(f'<row r="{r}">{cells}</row>')
    return ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            f'{cols_xml}<sheetData>{"".join(body)}</sheetData></worksheet>')


def _safe_sheet_name(name: str, used: set[str], fallback: str) -> str:
    """Excel 工作表名上限 31 字且禁含 : \\ / ? * [ ]，重名自动加序号。"""
    cleaned = re.sub(r'[:\\/?*\[\]]+', "_", _INVALID_XML_CHARS.sub("", str(name or ""))).strip()[:31] or fallback
    cand = cleaned
    n = 2
    while cand in used:
        suffix = f"_{n}"
        cand = cleaned[: max(1, 31 - len(suffix))] + suffix
        n += 1
    used.add(cand)
    return cand


def build_xlsx_sheets(
    sheets: Sequence[tuple[str, Sequence[Sequence[str]], Sequence[int] | None]],
    header_fill: str = "",
) -> bytes:
    """手写多工作表 `.xlsx`（全文本单元格），纯标准库零第三方依赖。"""
    if not sheets:
        return build_xlsx([[]], header_fill=header_fill)
    used_names: set[str] = set()
    sheet_entries: list[tuple[int, str, str]] = []
    for idx, (raw_name, rows, widths) in enumerate(sheets, 1):
        sname = _safe_sheet_name(raw_name, used_names, f"Sheet{idx}")
        sheet_entries.append((idx, sname, _build_worksheet_xml(rows, widths)))

    overrides = "".join(
        f'<Override PartName="/xl/worksheets/sheet{idx}.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        for idx, _, _ in sheet_entries
    )
    sheet_tags = "".join(
        f'<sheet name="{_xml_text(sname, {chr(34): "&quot;"})}" sheetId="{idx}" r:id="rId{idx}"/>'
        for idx, sname, _ in sheet_entries
    )
    style_rid = len(sheet_entries) + 1
    wb_rels = "".join(
        f'<Relationship Id="rId{idx}" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
        f'Target="worksheets/sheet{idx}.xml"/>'
        for idx, _, _ in sheet_entries
    ) + (
        f'<Relationship Id="rId{style_rid}" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
    )

    files: dict[str, str] = {
        "[Content_Types].xml": (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
            f'{overrides}'
            '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
            '</Types>'),
        "_rels/.rels": (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
            '</Relationships>'),
        "xl/workbook.xml": (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            f'<sheets>{sheet_tags}</sheets></workbook>'),
        "xl/_rels/workbook.xml.rels": (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            f'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">{wb_rels}</Relationships>'),
        "xl/styles.xml": _styles_xml(header_fill),
    }
    for idx, _, xml in sheet_entries:
        files[f"xl/worksheets/sheet{idx}.xml"] = xml

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, content in files.items():
            z.writestr(name, content)
    return buf.getvalue()


def build_xlsx(rows: Sequence[Sequence[str]], sheet_name: str = "习题",
               widths: Sequence[int] | None = None, header_fill: str = "") -> bytes:
    """手写一个最小的 xlsx（只有一张表、全是文本单元格），不依赖第三方库。"""
    return build_xlsx_sheets([(sheet_name, rows, widths)], header_fill=header_fill)


def export_xuexitong_xlsx(
    questions: Sequence[dict[str, Any]],
    catalog_name: str = "",
    *,
    preserve_order: bool = False,
) -> bytes:
    """导出为超星学习通官方 20 列模板格式的 xlsx 字节流。"""
    return build_xlsx(
        export_xuexitong_rows(questions, catalog_name=catalog_name, preserve_order=preserve_order),
        sheet_name="课程题库",
        widths=XUEXITONG_WIDTHS,
        header_fill="D9EAD3",
    )


def _fold_blank_lines(text: str) -> str:
    """折叠题干/答案/解析内的空行，避免学习通智能导入按 `\\n\\n` 拆块时误拆分。"""
    return re.sub(r"\r?\n(?:\s*\r?\n)+", "\n", text).strip()


def _safe_smart_import_text(text: str) -> str:
    """避开超星智能导入正则把正文里的「答：」「要点：」误判为字段切分点。"""
    s = _fold_blank_lines(text)
    s = s.replace("请回答：", "请说明：").replace("请回答:", "请说明:")
    s = s.replace("常见漏答：", "常见遗漏：").replace("常见漏答:", "常见遗漏:")
    s = s.replace("评分要点：", "评分标准：").replace("评分要点:", "评分标准:")
    s = re.sub(r"(?<=[\u4e00-\u9fff])答([：:])", r"说明\1", s)
    s = re.sub(r"要点([：:])", r"标准\1", s)
    return s


def _score_tag(raw: Any) -> str:
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return ""
    if val <= 0:
        return ""
    text = str(int(val)) if val == int(val) else f"{val:g}"
    return f"（{text}分）"


def export_xuexitong_txt(
    questions: Sequence[dict[str, Any]],
    *,
    preserve_order: bool = False,
    include_score: bool = False,
) -> str:
    """导出为超星学习通「智能导入」官方规范纯文本（支持分值、难度、解析与知识点）。"""
    ordered = list(questions) if preserve_order else _sorted_questions(questions)
    blocks: list[str] = []
    for idx, q in enumerate(ordered, 1):
        qtype = str(q.get("type") or "")
        stem = _safe_smart_import_text(str(q.get("question") or ""))
        exp = _safe_smart_import_text(str(q.get("explanation") or ""))
        score = _score_tag(q.get("score")) if include_score else ""
        if qtype == "judge":
            ans_word = "对" if xuexitong_answer(q) == "A" else "错"
            head = f"{idx}.【判断题】{stem}{score}" if score else f"{idx}.【判断题】{stem}（{ans_word}）"
            lines = [head, f"答案：{ans_word}"]
        elif qtype == "blank":
            lines = [f"{idx}.【填空题】{stem}{score}", f"答案：{'；'.join(_blank_answers(q))}"]
        elif qtype == "short":
            lines = [f"{idx}.【简答题】{stem}{score}", f"答案：{_safe_smart_import_text(_short_answer(q))}"]
        else:
            label = TYPE_LABELS.get(qtype, "单选题")
            options = q.get("options") if isinstance(q.get("options"), dict) else {}
            lines = [f"{idx}.【{label}】{stem}{score}"]
            for k in "abcd":
                val = _safe_smart_import_text(str(options.get(k) or ""))
                if val:
                    lines.append(f"{k.upper()}. {val}")
            ans_letters = "".join(a.upper() for a in _letters(q.get("answer")))
            lines.append(f"答案：{ans_letters}")
        if exp:
            lines.append(f"解析：{exp}")
        diff = _xuexitong_difficulty(q.get("difficulty"))
        if diff:
            lines.append(f"难易程度：{diff}")
        pts = [p.strip() for p in _point_titles(q) if p.strip()]
        if pts:
            lines.append(f"知识点：{'；'.join(pts)}")
        blocks.append("\n".join(lines))
    return ("\n\n".join(blocks) + "\n") if blocks else ""


def export_xuexitong_docx(
    questions: Sequence[dict[str, Any]],
    *,
    preserve_order: bool = False,
    include_score: bool = False,
) -> bytes:
    """导出为超星学习通「Word 智能导入」专用 `.docx`（每行一段、题间空行，纯标准库生成）。"""
    from xml.sax.saxutils import escape as xml_escape

    txt = export_xuexitong_txt(questions, preserve_order=preserve_order, include_score=include_score)
    paras = []
    for line in txt.rstrip("\n").split("\n"):
        cleaned = _INVALID_XML_CHARS.sub("", line)
        if cleaned:
            paras.append(f'<w:p><w:r><w:t xml:space="preserve">{xml_escape(cleaned)}</w:t></w:r></w:p>')
        else:
            paras.append("<w:p/>")
    doc_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        f'<w:body>{"".join(paras)}<w:sectPr/></w:body></w:document>'
    )
    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/word/document.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
        '</Types>'
    )
    rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
        'Target="word/document.xml"/></Relationships>'
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", content_types)
        z.writestr("_rels/.rels", rels)
        z.writestr("word/document.xml", doc_xml)
    return buf.getvalue()


def validate_xuexitong_export(questions: Sequence[dict[str, Any]], *, preserve_order: bool = False) -> dict[str, Any]:
    """导出学习通前做一次确定性格式校验（题号连续、选项齐全、答案合法、简答要点字数达标）。"""
    ordered = list(questions) if preserve_order else _sorted_questions(questions)
    errors: list[str] = []
    warnings: list[str] = []
    for idx, q in enumerate(ordered, 1):
        qtype = str(q.get("type") or "")
        stem = str(q.get("question") or "").strip()
        if qtype not in TYPE_LABELS:
            errors.append(f"第 {idx} 题题型不支持（{qtype}）")
            continue
        if len(stem) < 4:
            errors.append(f"第 {idx} 题题干过短")
        else:
            stem_issue = check_stem_self_contained(stem)
            if stem_issue:
                warnings.append(f"第 {idx} 题可能不完整：{stem_issue}")
        if qtype in ("single", "multiple"):
            options = q.get("options") if isinstance(q.get("options"), dict) else {}
            present = [k for k in "abcd" if str(options.get(k) or "").strip()]
            if present != ["a", "b", "c", "d"]:
                errors.append(f"第 {idx} 题缺少选项（仅有 {','.join(k.upper() for k in present) or '无'}）")
            letters = _letters(q.get("answer"))
            if qtype == "single" and len(letters) != 1:
                errors.append(f"第 {idx} 题单选题答案不合法")
            if qtype == "multiple" and len(letters) < 2:
                errors.append(f"第 {idx} 题多选题答案少于两个")
            if not set(letters) <= set(present):
                errors.append(f"第 {idx} 题答案超出已有选项范围")
            # 检查题干括号中是否意外夹带了与答案不一致的字母标注
            m_paren = re.search(r"[（(]\s*([A-D]{1,4})\s*[)）]", stem)
            if m_paren:
                marked = "".join(sorted(set(m_paren.group(1))))
                actual = "".join(a.upper() for a in letters)
                if marked != actual:
                    errors.append(f"第 {idx} 题题干标注「{marked}」与答案「{actual}」不一致")
        elif qtype == "judge":
            if xuexitong_answer(q) not in ("A", "B"):
                errors.append(f"第 {idx} 题判断题答案必须为正确或错误")
        elif qtype == "blank":
            if not _BLANK_MARKER_RE.search(stem):
                warnings.append(f"第 {idx} 题填空题题干建议包含下划线空位 ____")
            blanks = _blank_answers(q)
            if not blanks:
                errors.append(f"第 {idx} 题填空题答案为空")
        elif qtype == "short":
            ans = _short_answer(q)
            if not ans:
                errors.append(f"第 {idx} 题简答题参考答案为空")
            elif len(ans) < 20:
                warnings.append(f"第 {idx} 题简答题参考答案偏短（{len(ans)} 字，建议至少 20 字）")
        if qtype != "short":
            exp_text = clean_explanation(q.get("explanation"))
            if not exp_text:
                warnings.append(f"第 {idx} 题缺少答案解析")
            else:
                ans_norm = xuexitong_answer(q).lower() if qtype == "judge" else q.get("answer")
                exp_issue = check_explanation_clean(exp_text, kind=qtype, answer=ans_norm, allow_short_note=True)
                if exp_issue:
                    warnings.append(f"第 {idx} 题解析异常：{exp_issue}")
            opts_dict = q.get("options") if isinstance(q.get("options"), dict) else {}
            ans_for_py = xuexitong_answer(q).lower() if qtype == "judge" else q.get("answer")
            py_issue = verify_python_objective_question(stem, qtype, opts_dict, ans_for_py)
            if py_issue:
                warnings.append(f"第 {idx} 题答案疑有误：{py_issue}")

    txt = export_xuexitong_txt(ordered, preserve_order=True)
    blocks = [b.strip() for b in txt.split("\n\n") if b.strip()]
    nums: list[int] = []
    for b in blocks:
        m = re.match(r"^(\d+)\.【(单选题|多选题|判断题|填空题|简答题)】", b)
        if not m:
            errors.append(f"导出文本格式异常：{b[:40]}")
            continue
        nums.append(int(m.group(1)))
        if not re.search(r"^答案：.+$", b, re.M):
            errors.append(f"导出文本第 {m.group(1)} 题缺少「答案：」行")
    if nums != list(range(1, len(ordered) + 1)):
        errors.append("导出文本题号不连续")

    return {"ok": not errors, "total": len(ordered), "errors": errors, "warnings": warnings}


# ---------------------------------------------------------------- 锁定答案的独立解析重写

def _format_question_for_explanation(no: int, q: dict[str, Any]) -> str:
    qtype = str(q.get("type") or "").strip()
    label = TYPE_LABELS.get(qtype, qtype or "试题")
    lines = [f"【第 {no} 题 · {label}】"]
    stem = str(q.get("question") or "").strip()
    lines.append(f"题干：\n{stem}")
    options = q.get("options")
    if isinstance(options, dict) and options and qtype in ("single", "multiple", "judge"):
        opt_lines = [f"{k.upper()}. {options[k]}" for k in "abcd" if str(options.get(k) or "").strip()]
        if opt_lines:
            lines.append("选项：\n" + "\n".join(opt_lines))
    locked_answer = answer_text(q) if qtype in TYPE_LABELS else ""
    if locked_answer:
        lines.append(f"已核验标准答案：{locked_answer}")
    kps = [str(p).strip() for p in (q.get("knowledge_points") or []) if str(p).strip()]
    if kps:
        lines.append("关联知识点：" + "、".join(kps[:3]))
    return "\n".join(lines)


def generate_question_explanations(
    client: LLMClient,
    model: str,
    questions: Sequence[dict[str, Any]],
    *,
    note_pages: Sequence[Any] = (),
) -> dict[str, Any]:
    """为已定稿题目按批生成或重写纯净学生版解析，自动隔离题干与答案冲突的题目。"""
    if not questions:
        return {"explanations": {}, "flags": {}, "rejected": []}
    notes = (
        build_context(note_pages, max_chars=8000)
        if note_pages
        else "（无附加参考讲义，请仅依据题干与已核验标准答案编写）"
    )
    explanations: dict[int, str] = {}
    flags: dict[int, str] = {}
    rejected: list[str] = []

    for offset in range(0, len(questions), EXPLANATION_BATCH_SIZE):
        chunk = questions[offset : offset + EXPLANATION_BATCH_SIZE]
        formatted = "\n\n".join(
            _format_question_for_explanation(idx, q)
            for idx, q in enumerate(chunk, start=offset + 1)
        )
        user_prompt = prompts.PROMPT_EXERCISE_EXPLANATION_USER.format(questions=formatted, notes=notes)
        messages = [
            {"role": "system", "content": prompts.PROMPT_EXERCISE_EXPLANATION_SYSTEM},
            {"role": "user", "content": user_prompt},
        ]
        reply = ""
        items: list[Any] | None = None
        for _ in range(2):
            reply = client.chat(model, messages, temperature=0.2, max_tokens=min(8000, 1200 + 350 * len(chunk)))
            try:
                data = _extract_json(reply)
                cand = data.get("explanations") if isinstance(data, dict) else data
                if not isinstance(cand, list):
                    raise ValueError("缺少 explanations 数组")
                items = cand
                break
            except ValueError:
                messages = messages[:2] + [
                    {"role": "assistant", "content": (reply or "")[:2000] or "（无效输出）"},
                    {"role": "user", "content": "上一次回复无法解析。请仅输出包含 explanations 数组的合法 JSON 对象。"},
                ]
        if items is None:
            raise RuntimeError("解析生成结果不是合法 JSON")

        for entry in items:
            if not isinstance(entry, dict):
                continue
            m_no = re.search(r"\d+", str(entry.get("no") or ""))
            no = int(m_no.group()) if m_no else 0
            if not (offset + 1 <= no <= offset + len(chunk)):
                continue
            flag = str(entry.get("flag") or "ok").strip().lower()
            if flag == "mismatch":
                reason = str(entry.get("flag_reason") or "题干与标准答案存在矛盾").strip()[:200]
                flags[no] = reason
                continue
            q = questions[no - 1]
            qtype = str(q.get("type") or "")
            ans_norm = xuexitong_answer(q).lower() if qtype == "judge" else q.get("answer")
            cleaned = clean_explanation(entry.get("explanation"))
            if not cleaned:
                rejected.append(f"第 {no} 题解析为空")
                continue
            issue = check_explanation_clean(cleaned, kind=qtype, answer=ans_norm)
            if issue:
                rejected.append(f"第 {no} 题：{issue}")
                continue
            explanations[no] = cleaned[:2000]

    return {"explanations": explanations, "flags": flags, "rejected": rejected}
