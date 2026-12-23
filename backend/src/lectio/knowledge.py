"""知识点：知识图谱里的知识点，以及每个知识点对应 PPT 的第几页。

知识图谱的层级是 课程 → 章（一个 PPT）→ 节（`1.1`、`4.2` 这一级）→ 知识点。老师的要求：
按知识点把 PPT 划分一下，写出每个知识点对应的页码，可以有空知识点。

- **节**直接从课件读，不调模型：两级编号的标题就是节（`1.1 数字媒体技术概述`，竖排的标题往下接几行短字拼起来），
  三级、四级编号的页都算进它所在的节；页上没有标题的续页沿用上一页。
  封面、目录、写着「第X章」的结束页不归任何节（`loose`）。
- **知识点**由模型按节从讲义里抽（`generate`）：学生要掌握的概念、原理、方法，每个写出在哪几页讲到；
  只在目录、小结里提到、没有展开讲的知识点页码留空，就是空知识点。三级标题只当提示交给模型，不当知识点。
- 结果存在产物目录的 `知识点.json`，跟着这一章走（删除本章时一起进回收目录），重新生成讲义不会覆盖；
  老师在界面上改过（`save`）就记 `source = edited`。

习题也挂在知识点上：出题时模型给每道题写了 `knowledge_points` 和出处页，界面按页码和名字把题对到知识点。
"""

from __future__ import annotations

import io
import json
import os
import re
import time
import uuid
import zipfile
from pathlib import Path
from typing import Any, Iterable, Sequence
from xml.sax.saxutils import escape

from . import exercises as _exercises
from . import pacing as _pacing
from . import prompts
from .llm import BudgetExceeded, LLMClient
from .pacing import (
    _CN_SECTION_RE,
    _HEADING_LEAD_RE,
    _HEADING_SEP_RE,
    _HEADING_TAIL_RE,
    _valid_cn_heading,
    _valid_section,
    normalize_cjk_radicals,
    parse_cn_ordinal,
)

#: 知识点存在这里（产物目录里）
FILE_NAME = "知识点.json"
VERSION = 3

MAX_TITLE = 40
MAX_NUMBER = 12
MAX_BRIEF = 80
MAX_GOAL = 80
MAX_IDEOLOGY = 120
MAX_DESC = 160
MAX_SECTIONS = 60
MAX_POINTS = 40            # 每节
#: 交给模型的讲义最多多少字；超了每页按比例截，页都留着
MAX_CONTEXT_CHARS = 36000

#: 超星四维知识图谱标准属性枚举
VALID_TAGS = ("重点", "难点", "考点", "思政")
VALID_CLASSIFY = ("事实", "理论", "实践", "素养")
PROBLEM_LEVEL_LABELS = {1: "一级·基础理解", 2: "二级·综合应用", 3: "三级·高阶探究"}

#: 「五会能力」预设模板（供界面一键套用）
FIVE_ABILITIES_PRESET: tuple[dict[str, Any], ...] = (
    {"name": "会分析", "description": "能够运用本章核心概念与原理分析典型问题与案例", "points": []},
    {"name": "会设计", "description": "能够围绕实际任务设计合理的技术方案或工作流程", "points": []},
    {"name": "会实现", "description": "能够熟练运用工具与方法完成核心环节的实现与调试", "points": []},
    {"name": "会应用", "description": "能够将所学知识迁移应用于跨场景综合实践任务", "points": []},
    {"name": "会创新", "description": "能够结合前沿趋势提出优化思路或创造性解决方案", "points": []},
)

#: 没认出任何节号时，整章当一节
WHOLE_CHAPTER = "本章"

#: 标题编号与同一行后面的字。放行行首项目符号（•/·/▪）与编号后常见分隔符（、/：/:/-/—/. ），排除计量单位
_HEADING_RE = re.compile(
    rf"{_HEADING_LEAD_RE}(\d{{1,2}}(?:\.\d{{1,2}}){{1,3}}){_HEADING_TAIL_RE}[ \t]*{_HEADING_SEP_RE}[ \t]*(.*)$",
    re.MULTILINE,
)

#: 章的封面、结束页：没有标题，只写着「第一章：数字媒体技术基础」「第四讲」这类字
_CHAPTER_LINE_RE = re.compile(r"^[ \t]*第[一二三四五六七八九十百\d]+[章讲]", re.MULTILINE)
_CHAPTER_PAGE_MAX_CHARS = 120

#: 竖排标题往下接的行：短、没有句读（放宽至 24 字以容纳 `音频处理软件Audition`、`After Effects` 等中英混排标题）
_TITLE_LINE_MAX = 24
_STACKED_TITLE_MAX = 32
_SENTENCE_PUNCT = re.compile(r"[，。；：！？,;:!?、（）()]")
_BULLET_LINE_RE = re.compile(r"^(?:[•·▪●◆■□▸▹►]|[\-\*][ \t]+)")
_SQUEEZE = re.compile(r"[\s，,。.；;：:、！!？?（）()《》“”\"'‘’\-—·]+")
_FENCE = re.compile(r"^```[a-zA-Z]*\s*|\s*```$")
_POINT_PREFIX_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"^\s*第\s*[一二三四五六七八九十百零〇两\d]+\s*[章节讲单元篇部分]\s*[、.．:：\-—–·•]?\s*"),
    re.compile(r"^\s*(?:chapter|section|unit|part|lesson)\s+\d+(?:\.\d+)*\s*[.:：\-—–·]?\s*", re.IGNORECASE),
    re.compile(r"^\s*\d+(?:\.\d+){1,3}\s*[、.．:：\-—–·•]?\s*"),
    re.compile(r"^\s*[一二三四五六七八九十百]+[、.．:：]\s*"),
    re.compile(r"^\s*[（(][一二三四五六七八九十百\d]+[）)]\s*[、.．:：]?\s*"),
    re.compile(r"^\s*\d+\s*(?:[、．:：]|\.(?!\d))\s*"),
)


def _strip_point_prefix(title: str) -> str:
    """剥除模型偶发带进知识点名称的章节序号前缀（如 `1.1 `、`一、`、`（1）`）。"""
    current = title.strip()
    if not current:
        return ""
    for _ in range(2):
        changed = False
        for pat in _POINT_PREFIX_PATTERNS:
            nxt = pat.sub("", current, count=1).strip()
            if nxt and nxt != current:
                current = nxt
                changed = True
        if not changed:
            break
    return current or title


def _clean_title(text: Any, limit: int = MAX_TITLE) -> str:
    text = re.sub(r"\s+", " ", str(text or "")).strip()
    text = text.strip(" ·•▪-—–:：、．.")
    return text[:limit]


def _stacked_title(lines: list[str], start: int) -> str:
    """编号单独占一行时，往下接最多三行短字拼成名字（`数字媒体技术` + `概述`、`视频特效软件` + `After Effects`）。"""
    parts: list[str] = []
    total_len = 0
    for raw_line in lines[start:start + 3]:
        line = raw_line.strip()
        if not line or len(line) > _TITLE_LINE_MAX or _SENTENCE_PUNCT.search(line):
            break
        if _HEADING_RE.match(line) or _CHAPTER_LINE_RE.match(line) or _BULLET_LINE_RE.match(line):
            break
        need_space = bool(
            parts
            and re.search(r"[A-Za-z0-9]$", parts[-1])
            and re.match(r"^[A-Za-z0-9]", line)
        )
        added = (1 if need_space else 0) + len(line)
        if parts and total_len + added > _STACKED_TITLE_MAX:
            break
        if need_space:
            parts.append(" ")
        parts.append(line)
        total_len += added
        if total_len >= _STACKED_TITLE_MAX:
            break
    return _clean_title("".join(parts))


def headings(raw_text: str) -> list[tuple[str, str]]:
    """一页文字层里的标题：`[(编号, 名字), ...]`，按出现顺序。四级编号截成三级。"""
    lines = normalize_cjk_radicals(raw_text or "").splitlines()
    out: list[tuple[str, str]] = []
    for i, line in enumerate(lines):
        m = _HEADING_RE.match(line)
        if not m or not _valid_section(m.group(1)):
            continue
        depth = len(m.group(1).split("."))
        number = ".".join(m.group(1).split(".")[:3])
        title = ""
        if depth <= 3:
            same_line = _clean_title(m.group(2))
            title = same_line or _stacked_title(lines, i + 1)
            # 孤立一行的小数（如表格/打分里的 `2.8`）既无同行标题又无竖排标题行，不当作节号
            if not same_line and not title:
                continue
        out.append((number, title))
    return out


def _section_of(number: str) -> str:
    return ".".join(number.split(".")[:2])


def _number_key(number: str) -> tuple[int, ...]:
    try:
        return (0, *(int(p) for p in number.split(".")))
    except ValueError:
        cn = parse_cn_ordinal(number)
        if cn is not None:
            return (1, cn)
        return (999,)


def _cn_headings(raw_text: str) -> list[tuple[str, str]]:
    """兜底识别一页里的中文大节标题（`一、...`、`第一节 ...`）；「第X节」无同行标题时支持竖排拼接。"""
    lines = normalize_cjk_radicals(raw_text or "").splitlines()
    out: list[tuple[str, str]] = []
    for i, line in enumerate(lines):
        m = _CN_SECTION_RE.match(line)
        if not m:
            continue
        if m.group(1):
            num = m.group(1)
            title = _clean_title(m.group(2))
        else:
            num = m.group(3)
            title = _clean_title(m.group(4)) or _stacked_title(lines, i + 1)
        if _valid_cn_heading(num, title):
            out.append((num, title))
    return out


def _outline_cn(pages: Sequence[tuple[int, str]]) -> list[dict[str, Any]]:
    """无数字节号时，识别中文大节（`一、/二、/...` 或 `第一节/...`）划分章节骨架。"""
    sections: dict[str, dict[str, Any]] = {}
    current: str | None = None
    for index, raw in pages:
        found = _cn_headings(raw)
        if _is_chapter_page(raw, found):
            continue
        for num, title in found:
            s = sections.get(num)
            if s is None:
                s = sections[num] = {"number": num, "title": "", "pages": [], "subs": []}
            if title and not s["title"]:
                s["title"] = title
        uniq = list(dict.fromkeys(num for num, _ in found))
        if len(uniq) >= 2:
            current = None
            continue
        if len(uniq) == 1:
            current = uniq[0]
        if current is None:
            continue
        sections[current]["pages"].append(index)

    ordered = sorted(sections.values(), key=lambda s: _number_key(s["number"]))
    if len(ordered) >= 2 or (len(ordered) == 1 and ordered[0]["number"].startswith("第")):
        return ordered
    return []


_TOP_PART_RE = re.compile(r"^第[一二三四五六七八九十\d]{1,3}(?:部分|模块|单元|篇)$")


def _is_chapter_page(raw: str, found: list[tuple[str, str]]) -> bool:
    norm = normalize_cjk_radicals(raw or "")
    return (not found and bool(_CHAPTER_LINE_RE.search(norm))
            and len(re.sub(r"\s", "", norm)) <= _CHAPTER_PAGE_MAX_CHARS)


def outline(pages: Sequence[tuple[int, str]]) -> list[dict[str, Any]]:
    """`[(页码, 文字层), ...]` → 节：`[{number, title, pages, subs: [{number, title, pages}]}]`。

    `pages` 是这一节的全部页（导入页 + 各小节的页）；`subs` 是三级标题，只给模型当提示。
    一页上列了两个以上节标题（本章目录）的不归任何节，后面的续页也不归。
    当课件同时包含顶层「第X部分/模块/单元/篇」与 `X.Y` 数字节号时，若某一部分在进入 `X.Y`
    之前自带多页正文（如「第一部分：入门」或「第三部分：降维」），也会保留为独立节，避免正文页落入空白。
    """
    sections: dict[str, dict[str, Any]] = {}
    subs: dict[str, dict[str, Any]] = {}
    parts: dict[str, dict[str, Any]] = {}

    def section(number: str, title: str = "") -> dict[str, Any]:
        s = sections.get(number)
        if s is None:
            s = sections[number] = {"number": number, "title": "", "pages": [], "subs": []}
        if title and not s["title"]:
            s["title"] = title
        return s

    def sub(number: str, title: str = "") -> dict[str, Any]:
        p = subs.get(number)
        if p is None:
            p = subs[number] = {"number": number, "title": "", "pages": []}
            section(_section_of(number))["subs"].append(p)
        if title and not p["title"]:
            p["title"] = title
        return p

    def part_sec(number: str, title: str = "") -> dict[str, Any]:
        s = parts.get(number)
        if s is None:
            s = parts[number] = {"number": number, "title": "", "pages": [], "subs": []}
        if title and not s["title"]:
            s["title"] = title
        return s

    current: tuple[str, str] | None = None        # (节号, 小节号或空)
    current_part: str | None = None               # 尚未进入 X.Y 小节的顶层「第X部分」
    for index, raw in pages:
        found = headings(raw)
        if _is_chapter_page(raw, found):
            continue
        level3 = list(dict.fromkeys(n for n, _ in found if n.count(".") == 2))
        level2 = list(dict.fromkeys(n for n, _ in found if n.count(".") == 1))
        for number, title in found:
            if number.count(".") == 1:
                section(number, title)
            else:
                sub(number, title)
        if len(level3) >= 2:
            current = (_section_of(level3[0]), "")      # 小节目录页：算节的页
            current_part = None
        elif len(level3) == 1:
            current = (_section_of(level3[0]), level3[0])
            current_part = None
        elif len(level2) >= 2:
            current = None                               # 本章目录
            current_part = None
            continue
        elif len(level2) == 1:
            current = (level2[0], "")
            current_part = None
        else:
            # 本页无数字节号：检查是否开启了新的顶层「第X部分/篇/模块/单元」
            cn_parts = [(num, title) for num, title in _cn_headings(raw) if _TOP_PART_RE.match(num)]
            uniq_parts = list(dict.fromkeys(num for num, _ in cn_parts))
            if len(uniq_parts) >= 2:
                current = None
                current_part = None
                continue
            if len(uniq_parts) == 1:
                for num, title in cn_parts:
                    part_sec(num, title)
                current = None
                current_part = uniq_parts[0]
        if current is not None:
            s_number, sub_number = current
            sections[s_number]["pages"].append(index)
            if sub_number:
                subs[sub_number]["pages"].append(index)
        elif current_part is not None:
            parts[current_part]["pages"].append(index)

    ordered = sorted(sections.values(), key=lambda s: _number_key(s["number"]))
    for s in ordered:
        s["subs"].sort(key=lambda p: _number_key(p["number"]))
    if ordered:
        real_parts = [p for p in parts.values() if len(p["pages"]) >= 2]
        if real_parts:
            combined = ordered + real_parts
            combined.sort(key=lambda s: (min(s["pages"]) if s["pages"] else 10**9, _number_key(s["number"])))
            return combined
        return ordered
    return _outline_cn(pages)


# ---------------------------------------------------------------- 读页面

def _pages_from_report(directory: Path) -> list[tuple[int, str]]:
    try:
        report = json.loads((directory / "report.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    rows = report.get("pages") if isinstance(report, dict) else None
    out: list[tuple[int, str]] = []
    for row in rows if isinstance(rows, list) else []:
        try:
            out.append((int(row.get("index") or 0), str(row.get("raw_text") or "")))
        except (AttributeError, TypeError, ValueError):
            continue
    return [p for p in out if p[0] > 0]


_LAYER_PAGE_RE = re.compile(r"^## 第 (\d+) 页.*$", re.MULTILINE)


def _pages_from_text_layer(directory: Path) -> list[tuple[int, str]]:
    """只预检过的章没有 report.json，文字在 `文字层.md` 里（`io.write_text_only` 写的格式）。"""
    try:
        text = (directory / "文字层.md").read_text(encoding="utf-8")
    except OSError:
        return []
    marks = list(_LAYER_PAGE_RE.finditer(text))
    out: list[tuple[int, str]] = []
    for i, m in enumerate(marks):
        end = marks[i + 1].start() if i + 1 < len(marks) else len(text)
        body = [
            line for line in text[m.end():end].splitlines()
            if not line.startswith("- 字符数：") and not line.startswith("- 图片：") and line.strip() != "---"
        ]
        raw = "\n".join(body).strip()
        out.append((int(m.group(1)), "" if raw == "（文字层为空）" else raw))
    return out


def page_texts(directory: Path) -> list[tuple[int, str]]:
    return _pages_from_report(directory) or _pages_from_text_layer(directory)


def _base_sections(texts: Sequence[tuple[int, str]]) -> list[dict[str, Any]]:
    """自动认出来的节（不带知识点）；一个节号都没有时整章当一节。"""
    found = outline(texts)
    if not found and texts:
        found = [{"number": "", "title": WHOLE_CHAPTER, "pages": sorted(n for n, _ in texts), "subs": []}]
    return found


# ---------------------------------------------------------------- 规整

def _clean_pages(values: Any, total: int) -> list[int]:
    out: set[int] = set()
    for v in values if isinstance(values, (list, tuple)) else []:
        try:
            n = int(v)
        except (TypeError, ValueError):
            continue
        if 1 <= n <= total:
            out.add(n)
    return sorted(out)


def _clean_tags(raw: Any) -> list[str]:
    if isinstance(raw, str):
        items = [x.strip() for x in re.split(r"[,，、;；/\s]+", raw) if x.strip()]
    elif isinstance(raw, (list, tuple)):
        items = [str(x or "").strip() for x in raw]
    else:
        items = []
    out: list[str] = []
    for t in items:
        if t in VALID_TAGS and t not in out:
            out.append(t)
    return out


def _clean_classify(raw: Any) -> str:
    val = str(raw or "").strip()
    return val if val in VALID_CLASSIFY else ""


def _clean_name_list(raw: Any, max_items: int = 6) -> list[str]:
    if isinstance(raw, str):
        items = [x.strip() for x in re.split(r"[,，、;；\r\n]+", raw) if x.strip()]
    elif isinstance(raw, (list, tuple)):
        items = [str(x or "").strip() for x in raw]
    else:
        items = []
    out: list[str] = []
    for item in items:
        cleaned = _clean_title(item, MAX_TITLE)
        if cleaned and cleaned not in out:
            out.append(cleaned)
        if len(out) >= max_items:
            break
    return out


def _clean_point(p: Any, total: int) -> dict[str, Any] | None:
    if not isinstance(p, dict):
        return None
    title = _strip_point_prefix(_clean_title(p.get("title") or p.get("name") or ""))
    number = str(p.get("number") or "").strip()[:MAX_NUMBER]
    if not title and not number:
        return None
    out: dict[str, Any] = {
        "number": number,
        "title": title,
        "pages": _clean_pages(p.get("pages"), total),
        "brief": _clean_title(p.get("brief") or "", MAX_BRIEF),
    }
    tags = _clean_tags(p.get("tags"))
    classify = _clean_classify(p.get("classify"))
    goal = _clean_title(p.get("goal") or "", MAX_GOAL)
    ideology = _clean_title(p.get("ideology") or "", MAX_IDEOLOGY)
    prereqs = _clean_name_list(p.get("prerequisites"), max_items=5)
    related = _clean_name_list(p.get("related"), max_items=5)
    if tags:
        out["tags"] = tags
    if classify:
        out["classify"] = classify
    if goal:
        out["goal"] = goal
    if ideology:
        out["ideology"] = ideology
    if prereqs:
        out["prerequisites"] = prereqs
    if related:
        out["related"] = related
    return out


def _clean_problem_map(raw: Any) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for item in (raw if isinstance(raw, list) else [])[:24]:
        if not isinstance(item, dict):
            continue
        title = _clean_title(item.get("title") or "", 60)
        if not title:
            continue
        try:
            level = int(item.get("level") or 1)
        except (TypeError, ValueError):
            level = 1
        level = max(1, min(3, level))
        out.append({
            "level": level,
            "title": title,
            "description": _clean_title(item.get("description") or "", MAX_DESC),
            "points": _clean_name_list(item.get("points"), max_items=8),
        })
    out.sort(key=lambda r: r["level"])
    return out


def _clean_ability_targets(raw: Any) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for item in (raw if isinstance(raw, list) else [])[:16]:
        if not isinstance(item, dict):
            continue
        name = _clean_title(item.get("name") or item.get("title") or "", 30)
        if not name:
            continue
        out.append({
            "name": name,
            "description": _clean_title(item.get("description") or "", MAX_DESC),
            "points": _clean_name_list(item.get("points"), max_items=10),
        })
    return out


def normalize(sections: Any, total: int) -> list[dict[str, Any]]:
    """交上来的（或文件里读出来的）划分：去掉超出页数的页码、没名字的知识点，数量封顶。"""
    out: list[dict[str, Any]] = []
    for s in (sections if isinstance(sections, list) else [])[:MAX_SECTIONS]:
        if not isinstance(s, dict):
            continue
        pts = [p for p in (_clean_point(x, total) for x in (s.get("points") or [])[:MAX_POINTS]) if p]
        number = str(s.get("number") or "").strip()[:MAX_NUMBER]
        title = _clean_title(s.get("title") or "")
        if not number and not title and not pts:
            continue
        out.append({"number": number, "title": title, "pages": _clean_pages(s.get("pages"), total), "points": pts})
    return out


def _loose(sections: Iterable[dict[str, Any]], numbers: Sequence[int]) -> list[int]:
    used: set[int] = set()
    for s in sections:
        used.update(s["pages"])
        for p in s["points"]:
            used.update(p["pages"])
    return [n for n in numbers if n not in used]


# ---------------------------------------------------------------- 存取

def _read_saved(directory: Path) -> dict[str, Any] | None:
    try:
        saved = json.loads((directory / FILE_NAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return saved if isinstance(saved, dict) and isinstance(saved.get("sections"), list) else None


def load(directory: Path) -> dict[str, Any]:
    """一章的知识点：`{pages, source, model, generatedAt, sections, loose, problemMap, abilityTargets}`。

    `source`：`auto` = 还没生成知识点，只有自动认出来的节；`model` = 模型抽的；`edited` = 老师改过。
    `loose` 是没归进任何节或知识点的页（封面、本章目录这类）。
    """
    texts = page_texts(directory)
    numbers = sorted(n for n, _ in texts)
    total = max(numbers) if numbers else 0
    saved = _read_saved(directory)
    if saved is not None:
        sections = normalize(saved["sections"], total)
        source = "edited" if saved.get("source") == "edited" else "model"
        meta = {"model": str(saved.get("model") or ""), "generatedAt": str(saved.get("generatedAt") or "")}
        problem_map = _clean_problem_map(saved.get("problemMap"))
        ability_targets = _clean_ability_targets(saved.get("abilityTargets"))
    else:
        sections = [{"number": s["number"], "title": s["title"], "pages": s["pages"], "points": []}
                    for s in _base_sections(texts)]
        source = "auto"
        meta = {"model": "", "generatedAt": ""}
        problem_map = []
        ability_targets = []
    return {
        "pages": total,
        "source": source,
        **meta,
        "sections": sections,
        "loose": _loose(sections, numbers),
        "problemMap": problem_map,
        "abilityTargets": ability_targets,
    }


def _write(directory: Path, payload: dict[str, Any]) -> None:
    target = directory / FILE_NAME
    tmp = target.with_name(target.name + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, target)


_POINT_EXTRA_KEYS = ("tags", "classify", "goal", "ideology", "prerequisites", "related")


def _preserve_point_extras(sections: Any, prev_sections: Any) -> Any:
    """普通编辑只改名称/简介/页码时，保留既有知识点的四维属性、思政与前置/关联关系。

    前端改名时会带回原名 `origTitle`，优先按 `origTitle` 匹配旧知识点再回退到当前 `title`，
    确保老师修改知识点名称时不会丢失四维标签、教学目标与前后置关系；落盘前移除临时 `origTitle`。
    """
    if not isinstance(sections, list) or not isinstance(prev_sections, list):
        return sections
    by_sec_title: dict[tuple[str, str], dict[str, Any]] = {}
    by_title: dict[str, dict[str, Any]] = {}
    for sec in prev_sections:
        if not isinstance(sec, dict):
            continue
        st = str(sec.get("title") or "").strip()
        for pt in sec.get("points") or []:
            if not isinstance(pt, dict):
                continue
            tt = str(pt.get("title") or "").strip()
            if tt:
                by_sec_title[(st, tt)] = pt
                by_title.setdefault(tt, pt)
    out = []
    for sec in sections:
        if not isinstance(sec, dict):
            out.append(sec)
            continue
        st = str(sec.get("title") or "").strip()
        pts = []
        for pt in sec.get("points") or []:
            if not isinstance(pt, dict):
                pts.append(pt)
                continue
            tt = str(pt.get("title") or "").strip()
            orig_tt = str(pt.get("origTitle") or "").strip()
            old = (
                (by_sec_title.get((st, orig_tt)) or by_title.get(orig_tt)) if orig_tt else None
            ) or by_sec_title.get((st, tt)) or by_title.get(tt)
            merged = {k: v for k, v in pt.items() if k != "origTitle"}
            if old:
                for k in _POINT_EXTRA_KEYS:
                    if k not in merged and k in old:
                        merged[k] = old[k]
            pts.append(merged)
        out.append({**sec, "points": pts})
    return out


def save(
    directory: Path,
    sections: Any,
    problem_map: Any = None,
    ability_targets: Any = None,
) -> dict[str, Any]:
    """老师改过的知识点（界面「编辑知识点」）。生成时的模型与时间留着。"""
    total = max((n for n, _ in page_texts(directory)), default=0)
    previous = _read_saved(directory) or {}
    pm = _clean_problem_map(previous.get("problemMap") if problem_map is None else problem_map)
    at = _clean_ability_targets(previous.get("abilityTargets") if ability_targets is None else ability_targets)
    payload: dict[str, Any] = {
        "version": VERSION,
        "source": "edited",
        "model": previous.get("model", ""),
        "generatedAt": previous.get("generatedAt", ""),
        "sections": normalize(_preserve_point_extras(sections, previous.get("sections")), total),
    }
    if pm:
        payload["problemMap"] = pm
    if at:
        payload["abilityTargets"] = at
    _write(directory, payload)
    return load(directory)


def reset(directory: Path) -> dict[str, Any]:
    """删掉知识点，回到只有节的样子。"""
    (directory / FILE_NAME).unlink(missing_ok=True)
    return load(directory)


# ---------------------------------------------------------------- 模型抽知识点

def _ranges(pages: Sequence[int]) -> str:
    nums = sorted(set(pages))
    out: list[str] = []
    i = 0
    while i < len(nums):
        j = i
        while j + 1 < len(nums) and nums[j + 1] == nums[j] + 1:
            j += 1
        out.append(str(nums[i]) if i == j else f"{nums[i]}–{nums[j]}")
        i = j + 1
    return "、".join(out)


def _section_key(section: dict[str, Any]) -> str:
    return section["number"] or section["title"] or WHOLE_CHAPTER


def build_outline(
    sections: Sequence[dict[str, Any]],
    loose: Sequence[int],
    *,
    loose_content: Sequence[int] = (),
) -> str:
    """提示词里「本章结构」那一段。"""
    lines: list[str] = []
    for s in sections:
        head = " ".join(x for x in (s["number"], s["title"]) if x) or WHOLE_CHAPTER
        lines.append(f"- 节 {_section_key(s)}：{head}（第 {_ranges(s['pages'])} 页）" if s["pages"]
                     else f"- 节 {_section_key(s)}：{head}（没有自己的页）")
        subs = [f"{p['number']} {p['title']}".strip() + (f"（第 {_ranges(p['pages'])} 页）" if p["pages"] else "")
                for p in s.get("subs") or []]
        if subs:
            lines.append("  小节标题：" + "；".join(subs))
    content_set = set(loose_content)
    non_content_loose = [n for n in loose if n not in content_set]
    if loose_content:
        lines.append(f"- 未标节号的正文页：第 {_ranges(loose_content)} 页（请归入最相近的节并提炼知识点，勿遗漏）")
    if non_content_loose:
        lines.append(f"- 不属于任何节的页：第 {_ranges(non_content_loose)} 页（封面、目录、小结等）")
    return "\n".join(lines)


def build_notes(pages: Sequence[Any], max_chars: int = MAX_CONTEXT_CHARS) -> str:
    """逐页讲义拼成 `【第 n 页】` 开头的块；太长时每页按比例截，页都留着。"""
    texts = [(int(p.index), (p.text or "").strip()) for p in pages if (p.text or "").strip()]
    total = sum(len(t) for _, t in texts)
    ratio = 1.0 if total <= max_chars else max_chars / total
    parts = []
    for index, text in texts:
        if ratio < 1.0:
            text = text[: max(80, int(len(text) * ratio))]
        parts.append(f"【第 {index} 页】\n{text}")
    return "\n\n".join(parts)


def _extract_json(text: str) -> Any:
    text = _FENCE.sub("", (text or "").strip())
    try:
        return json.loads(text)
    except ValueError:
        start, end = text.find("{"), text.rfind("}")
        if start >= 0 and end > start:
            return json.loads(text[start:end + 1])
        raise


def parse_points(
    text: str,
    sections: Sequence[dict[str, Any]],
    total: int,
    *,
    allow_model_sections: bool = False,
) -> list[dict[str, Any]]:
    """模型回复 → 节（带知识点）。

    - 有显式节号时（`allow_model_sections=False`）：节以自动认出来的为准，模型给的陌生节号丢掉；
    - 课件无显式节号退化成单节「本章」时（`allow_model_sections=True`）：采纳模型按讲义脉络划出的 2~6 个逻辑主题节，
      避免整章几十页全部堆进同一个同名节里。
    JSON 本身坏了抛 ValueError。
    """
    data = _extract_json(text)
    if isinstance(data, dict):
        data = data.get("sections")
    if not isinstance(data, list):
        raise ValueError("没有 sections 数组")

    if allow_model_sections:
        model_sections: list[dict[str, Any]] = []
        seen_global: set[str] = set()
        by_norm_title: dict[str, dict[str, Any]] = {}
        for item in data[:MAX_SECTIONS]:
            if not isinstance(item, dict):
                continue
            raw_sec = str(item.get("title") or item.get("section") or item.get("number") or "").strip()
            sec_title = _clean_title(_strip_point_prefix(raw_sec)) or _clean_title(raw_sec) or WHOLE_CHAPTER
            pts: list[dict[str, Any]] = []
            for raw in (item.get("points") or [])[:MAX_POINTS]:
                point = _clean_point(raw, total)
                if not point or not point["title"]:
                    continue
                key = _SQUEEZE.sub("", point["title"])
                if key in seen_global:
                    continue
                seen_global.add(key)
                point["number"] = ""
                pts.append(point)
            if not pts:
                continue
            sec_key = _SQUEEZE.sub("", sec_title)
            existing = by_norm_title.get(sec_key)
            if existing is not None:
                existing["points"].extend(pts)
                existing["pages"] = sorted(set(existing["pages"]) | {pg for p in pts for pg in p["pages"]})
            else:
                sec_pages = sorted({pg for p in pts for pg in p["pages"]})
                entry = {"number": "", "title": sec_title, "pages": sec_pages, "points": pts}
                by_norm_title[sec_key] = entry
                model_sections.append(entry)
        if model_sections:
            return model_sections

    by_key: dict[str, dict[str, Any]] = {}
    for s in sections:
        by_key[_section_key(s)] = s
        num = (s.get("number") or "").strip()
        title = (s.get("title") or "").strip()
        if num:
            by_key[f"{num}、"] = s
            if title:
                by_key[f"{num} {title}"] = s
                by_key[f"{num}、{title}"] = s
                by_key[f"{num}：{title}"] = s
                by_key[f"{num}:{title}"] = s
    by_title = {s["title"]: s for s in sections if s["title"]}
    found: dict[str, list[dict[str, Any]]] = {_section_key(s): [] for s in sections}
    for item in data:
        if not isinstance(item, dict):
            continue
        raw_key = str(item.get("section") or item.get("number") or "").strip()
        trimmed_key = raw_key.rstrip("、：:．. ")
        section = (
            by_key.get(raw_key)
            or by_key.get(trimmed_key)
            or by_title.get(raw_key)
            or by_title.get(trimmed_key)
        )
        if section is None and len(sections) == 1:
            section = sections[0]
        if section is None:
            continue
        bucket = found[_section_key(section)]
        seen = {_SQUEEZE.sub("", p["title"]) for p in bucket}
        for raw in (item.get("points") or [])[:MAX_POINTS]:
            point = _clean_point(raw, total)
            if not point or not point["title"]:
                continue
            key = _SQUEEZE.sub("", point["title"])
            if key in seen:
                old = next(p for p in bucket if _SQUEEZE.sub("", p["title"]) == key)
                old["pages"] = sorted(set(old["pages"]) | set(point["pages"]))
                continue
            seen.add(key)
            point["number"] = ""
            bucket.append(point)
    return [{"number": s["number"], "title": s["title"], "pages": s["pages"], "points": found[_section_key(s)]}
            for s in sections]


def generate(client: LLMClient, model: str, directory: Path, note_pages: Sequence[Any]) -> dict[str, Any]:
    """让模型按节抽知识点并写进 `知识点.json`。返回 `{knowledge, points, notes}`。

    出错（网络、鉴权、两次都不是合法 JSON）抛 RuntimeError，文件不动；超预算抛 BudgetExceeded。
    """
    texts = page_texts(directory)
    numbers = sorted(n for n, _ in texts)
    total = max(numbers) if numbers else 0
    found_outline = outline(texts)
    if not found_outline and note_pages:
        note_texts = [(int(p.index), str(getattr(p, "text", "") or "")) for p in note_pages]
        found_outline = outline(note_texts)
    sections = found_outline or (
        [{"number": "", "title": WHOLE_CHAPTER, "pages": numbers, "subs": []}] if texts else []
    )
    if not sections or not note_pages:
        raise RuntimeError("这一章还没有讲义")
    base = [{"number": s["number"], "title": s["title"], "pages": s["pages"], "points": []} for s in sections]
    loose = _loose(base, numbers)

    raw_by_page = dict(texts)
    kind_overrides = _pacing.load_page_kind_overrides(directory)
    page_kind_map: dict[int, str] = {}
    for p in note_pages:
        idx = int(p.index)
        note_txt = str(getattr(p, "text", "") or "")
        page_kind_map[idx] = kind_overrides.get(idx) or _pacing.classify_slide(
            idx, total, raw_by_page.get(idx, ""), note_text=note_txt
        )
    content_note_pages = [
        p for p in note_pages
        if page_kind_map.get(int(p.index), "content") not in _pacing.NON_CONTENT_KINDS
    ]
    used_notes = content_note_pages if len(content_note_pages) >= 2 else note_pages
    used_indices = {int(p.index) for p in used_notes}
    loose_content = [n for n in loose if n in used_indices]

    allow_model_sections = not found_outline and len(used_notes) >= 6
    if allow_model_sections:
        outline_text = (
            f"- 本章共 {total} 页，课件未标注显式数字节号。\n"
            "- 请先根据讲义内容的自然逻辑脉络，将本章划分为 2～6 个清晰具体的主题节（不要把全章所有知识点堆在同一个「本章」里）。\n"
            "- 返回 JSON 中每项的 `section` 字段直接填写该节简洁具体的主题名（3～14 字，不带序号，不要直接照抄章名），再在该节的 `points` 中列出对应知识点。"
        )
    else:
        outline_text = build_outline(sections, loose, loose_content=loose_content)

    user = prompts.PROMPT_KNOWLEDGE_USER.format(outline=outline_text, notes=build_notes(used_notes))
    messages = [{"role": "system", "content": prompts.PROMPT_KNOWLEDGE_SYSTEM},
                {"role": "user", "content": user}]
    result: list[dict[str, Any]] | None = None
    problem = ""
    reply = ""
    for _ in range(2):
        try:
            reply = client.chat(model, messages, temperature=0.2, max_tokens=8000)
            result = parse_points(reply, sections, total, allow_model_sections=allow_model_sections)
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
    if result is None:
        raise RuntimeError(problem or "模型没有返回知识点")
    count = sum(len(s["points"]) for s in result)
    if not count:
        raise RuntimeError("模型没有给出任何知识点")

    _write(directory, {"version": VERSION, "source": "model", "model": model,
                       "generatedAt": time.strftime("%Y-%m-%d %H:%M:%S"), "sections": result})
    empty = [s for s in result if not s["points"]]
    notes = [f"{len(empty)} 节没有抽出知识点：{'、'.join(_section_key(s) for s in empty)}"] if empty else []
    return {"knowledge": load(directory), "points": count, "notes": notes}


def _points_outline_text(sections: Sequence[dict[str, Any]]) -> str:
    lines: list[str] = []
    for s in sections:
        sec_head = _section_label(s)
        for p in s.get("points") or []:
            title = str(p.get("title") or "").strip()
            if not title:
                continue
            pg = _page_text(p.get("pages"))
            brief = str(p.get("brief") or "").strip()
            meta = "；".join(x for x in (f"第 {pg} 页" if pg else "", brief) if x)
            lines.append(f"- [{sec_head}] {title}" + (f"（{meta}）" if meta else ""))
    return "\n".join(lines)


def enrich(client: LLMClient, model: str, directory: Path, note_pages: Sequence[Any]) -> dict[str, Any]:
    """为本章已有知识点补充四维属性（重点/难点/考点/思政、分类、教学目标、先修/关联）及问题图谱、能力目标。"""
    current = load(directory)
    sections = current["sections"]
    point_total = sum(len(s.get("points") or []) for s in sections)
    if point_total == 0:
        raise ValueError("请先生成或添加知识点，再补充四维属性")
    if not note_pages:
        raise RuntimeError("这一章还没有讲义")

    user = prompts.PROMPT_KNOWLEDGE_ENRICH_USER.format(
        points=_points_outline_text(sections),
        notes=build_notes(note_pages),
    )
    messages = [
        {"role": "system", "content": prompts.PROMPT_KNOWLEDGE_ENRICH_SYSTEM},
        {"role": "user", "content": user},
    ]
    parsed: dict[str, Any] | None = None
    problem = ""
    reply = ""
    for _ in range(2):
        try:
            reply = client.chat(model, messages, temperature=0.2, max_tokens=8000)
            data = _extract_json(reply)
            if not isinstance(data, dict):
                raise ValueError("根对象不是 JSON 字典")
            parsed = data
            break
        except BudgetExceeded:
            raise
        except ValueError as e:
            problem = f"模型回复不是合法 JSON（{e}）"
            messages = messages[:2] + [
                {"role": "assistant", "content": (reply or "")[:2000] or "（无效输出）"},
                {"role": "user", "content": "上一次回复无法解析。请仅输出合法 JSON 对象，不要附加任何说明。"},
            ]
        except Exception as e:
            raise RuntimeError(str(e)) from e
    if parsed is None:
        raise RuntimeError(problem or "模型没有返回四维图谱属性")

    attr_by_key: dict[str, dict[str, Any]] = {}
    for item in parsed.get("points") if isinstance(parsed.get("points"), list) else []:
        if not isinstance(item, dict):
            continue
        t = _clean_title(item.get("title") or item.get("name") or "")
        if not t:
            continue
        attr_by_key[_SQUEEZE.sub("", t)] = item

    enriched_count = 0
    total_pages = current["pages"]
    merged_sections: list[dict[str, Any]] = []
    for s in sections:
        new_pts: list[dict[str, Any]] = []
        for p in s.get("points") or []:
            key = _SQUEEZE.sub("", str(p.get("title") or ""))
            extra = attr_by_key.get(key)
            merged = dict(p)
            if extra:
                for field in ("tags", "classify", "goal", "ideology", "prerequisites", "related"):
                    if field in extra:
                        merged[field] = extra[field]
                enriched_count += 1
            cleaned = _clean_point(merged, total_pages)
            if cleaned:
                new_pts.append(cleaned)
        merged_sections.append({
            "number": s["number"],
            "title": s["title"],
            "pages": s["pages"],
            "points": new_pts,
        })

    previous = _read_saved(directory) or {}
    problem_map = _clean_problem_map(parsed.get("problemMap")) or _clean_problem_map(previous.get("problemMap"))
    ability_targets = _clean_ability_targets(parsed.get("abilityTargets")) or _clean_ability_targets(previous.get("abilityTargets"))
    payload: dict[str, Any] = {
        "version": VERSION,
        "source": previous.get("source") or "model",
        "model": previous.get("model") or model,
        "generatedAt": previous.get("generatedAt") or time.strftime("%Y-%m-%d %H:%M:%S"),
        "sections": merged_sections,
    }
    if problem_map:
        payload["problemMap"] = problem_map
    if ability_targets:
        payload["abilityTargets"] = ability_targets
    _write(directory, payload)
    return {
        "knowledge": load(directory),
        "enrichedPoints": enriched_count,
        "problems": len(problem_map),
        "abilities": len(ability_targets),
    }


# ---------------------------------------------------------------- 导出（学习通知识图谱）

#: 导出格式与 MIME（XMind / Excel）
XMIND_MIME = "application/vnd.xmind.workbook"
DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
EXPORT_FORMATS = {
    "xmind": "application/octet-stream",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
}

#: 学习通知识图谱 Excel 导入表头
EXPORT_COLUMNS = ("章节", "一级分类（节）", "知识点名称", "前置知识点", "关联知识点", "标签", "知识点简介", "对应PPT页码")

#: XML 1.0 不允许的控制字符（保留制表符、换行、回车）
_BAD_XML = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")

_XMIND_MANIFEST_XML = (
    '<?xml version="1.0" encoding="UTF-8" standalone="no"?>'
    '<manifest xmlns="urn:xmind:xul:manifest:xmlns">'
    '<file-entry full-path="content.xml" media-type="text/xml"/>'
    '<file-entry full-path="META-INF/" media-type=""/>'
    "</manifest>"
)


def _clean_xml(text: Any) -> str:
    """去掉 XML 不允许的控制字符。"""
    return _BAD_XML.sub("", str(text or ""))


def _clean_label(text: Any) -> str:
    """单行标题/分类文字：去控制字符并折叠空白。"""
    return re.sub(r"\s+", " ", _clean_xml(text)).strip()


def _page_text(pages: Any) -> str:
    """任意页码集合规整后格式化为范围串（如 `3–6、9`）。"""
    nums: list[int] = []
    for value in pages if isinstance(pages, (list, tuple)) else ():
        try:
            num = int(value)
        except (TypeError, ValueError):
            continue
        if num > 0:
            nums.append(num)
    return _ranges(nums)


def _section_label(section: dict[str, Any]) -> str:
    """节节点名字：`1.1 数字媒体技术概述`；没有节号时退回节标题或 `WHOLE_CHAPTER`。"""
    number = _clean_label(section.get("number"))
    title = _clean_label(section.get("title"))
    if number:
        return f"{number} {title}".strip()
    return title or WHOLE_CHAPTER


def _point_notes(point: dict[str, Any]) -> str:
    """知识点备注：页码、简介与四维属性放在节点 notes 中，避免污染标题导致无法与习题对名。"""
    parts: list[str] = []
    page_range = _page_text(point.get("pages"))
    if page_range:
        parts.append(f"讲义第 {page_range} 页")
    brief = _clean_xml(point.get("brief")).strip()
    if brief:
        parts.append(brief)
    classify = _clean_classify(point.get("classify"))
    tags = _clean_tags(point.get("tags"))
    meta_bits: list[str] = []
    if classify:
        meta_bits.append(f"分类：{classify}")
    if tags:
        meta_bits.append(f"标签：{'、'.join(tags)}")
    if meta_bits:
        parts.append(" | ".join(meta_bits))
    goal = _clean_xml(point.get("goal")).strip()
    if goal:
        parts.append(f"教学目标：{goal}")
    prereqs = _clean_name_list(point.get("prerequisites"))
    if prereqs:
        parts.append(f"前置知识点：{'、'.join(prereqs)}")
    related = _clean_name_list(point.get("related"))
    if related:
        parts.append(f"关联知识点：{'、'.join(related)}")
    ideology = _clean_xml(point.get("ideology")).strip()
    if ideology:
        parts.append(f"课程思政：{ideology}")
    return "\n".join(parts)


def chapter_payload(directory: Path, title: str = "") -> dict[str, Any]:
    """加载一章知识点并整理为导出使用的 `{title, sections, loose, problemMap, abilityTargets}`。"""
    directory = Path(directory)
    data = load(directory)
    return {
        "title": _clean_label(title) or directory.name,
        "sections": data["sections"],
        "loose": data["loose"],
        "problemMap": data.get("problemMap") or [],
        "abilityTargets": data.get("abilityTargets") or [],
    }


def _make_topic(title: str, notes: str = "", children: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    return {"id": uuid.uuid4().hex, "title": title, "notes": notes, "children": children or []}


def _section_topic(section: dict[str, Any]) -> dict[str, Any]:
    points: list[dict[str, Any]] = []
    for point in section.get("points") or []:
        if not isinstance(point, dict):
            continue
        title = _clean_label(point.get("title") or point.get("name"))
        if not title:
            continue
        points.append(_make_topic(title, notes=_point_notes(point)))
    return _make_topic(_section_label(section), children=points)


def _build_xmind_tree(root_title: str, chapters: Sequence[dict[str, Any]]) -> tuple[str, dict[str, Any]]:
    has_sections = any(
        isinstance(sec, dict)
        for ch in chapters if isinstance(ch, dict)
        for sec in (ch.get("sections") or [])
    )
    if not chapters or not has_sections:
        raise ValueError("没有可导出的章节或知识点")

    clean_root = _clean_label(root_title)
    if len(chapters) == 1:
        ch = chapters[0] if isinstance(chapters[0], dict) else {}
        title = _clean_label(ch.get("title")) or clean_root or "知识图谱"
        children = [_section_topic(s) for s in (ch.get("sections") or []) if isinstance(s, dict)]
        return title, _make_topic(title, children=children)

    title = clean_root or "知识图谱"
    chapter_topics: list[dict[str, Any]] = []
    for idx, ch in enumerate(chapters, 1):
        if not isinstance(ch, dict):
            continue
        ch_title = _clean_label(ch.get("title")) or f"第 {idx} 章"
        sec_topics = [_section_topic(s) for s in (ch.get("sections") or []) if isinstance(s, dict)]
        chapter_topics.append(_make_topic(ch_title, children=sec_topics))
    return title, _make_topic(title, children=chapter_topics)


def _topic_to_xml(topic: dict[str, Any]) -> str:
    parts = [f'<topic id="{topic["id"]}">', f"<title>{escape(topic['title'])}</title>"]
    if topic["notes"]:
        parts.append(f"<notes><plain>{escape(topic['notes'])}</plain></notes>")
    if topic["children"]:
        attached = "".join(_topic_to_xml(child) for child in topic["children"])
        parts.append(f'<children><topics type="attached">{attached}</topics></children>')
    parts.append("</topic>")
    return "".join(parts)


def _topic_to_json(topic: dict[str, Any]) -> dict[str, Any]:
    node: dict[str, Any] = {"id": topic["id"], "class": "topic", "title": topic["title"]}
    if topic["notes"]:
        node["notes"] = {"plain": {"content": topic["notes"]}}
    if topic["children"]:
        node["children"] = {"attached": [_topic_to_json(child) for child in topic["children"]]}
    return node


def build_xmind(root_title: str, chapters: Sequence[dict[str, Any]]) -> bytes:
    """导出双格式兼容的 `.xmind`（同时含 XMind 8 XML 与 XMind Zen JSON），匹配学习通导入规则。"""
    sheet_title, root_topic = _build_xmind_tree(root_title, chapters)
    sheet_id = uuid.uuid4().hex

    content_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="no"?>'
        '<xmap-content xmlns="urn:xmind:xmap:xmlns:content:2.0" version="2.0">'
        f'<sheet id="{sheet_id}" theme="default">'
        f"<title>{escape(sheet_title)}</title>"
        f"{_topic_to_xml(root_topic)}"
        "</sheet>"
        "</xmap-content>"
    )
    content_json = json.dumps(
        [{"id": sheet_id, "class": "sheet", "title": sheet_title, "rootTopic": _topic_to_json(root_topic)}],
        ensure_ascii=False,
    )
    metadata_json = json.dumps({"creator": {"name": "Lectio", "version": "0.1"}}, ensure_ascii=False)
    manifest_json = json.dumps({"file-entries": {"content.json": {}, "metadata.json": {}}}, ensure_ascii=False)

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("content.xml", content_xml)
        archive.writestr("META-INF/manifest.xml", _XMIND_MANIFEST_XML)
        archive.writestr("content.json", content_json)
        archive.writestr("metadata.json", metadata_json)
        archive.writestr("manifest.json", manifest_json)
    return buf.getvalue()


def export_rows(chapters: Sequence[dict[str, Any]]) -> list[list[str]]:
    """把章节知识点展平成学习通知识图谱 Excel 行（首行为表头）。"""
    rows: list[list[str]] = [list(EXPORT_COLUMNS)]
    for ch in chapters:
        if not isinstance(ch, dict):
            continue
        ch_title = _clean_label(ch.get("title"))
        for sec in ch.get("sections") or []:
            if not isinstance(sec, dict):
                continue
            sec_label = _section_label(sec)
            points = [
                p for p in (sec.get("points") or [])
                if isinstance(p, dict) and _clean_label(p.get("title") or p.get("name"))
            ]
            if not points:
                rows.append([ch_title, sec_label, "", "", "", "", "", _page_text(sec.get("pages"))])
                continue
            for point in points:
                rows.append([
                    ch_title,
                    sec_label,
                    _clean_label(point.get("title") or point.get("name")),
                    "、".join(_clean_name_list(point.get("prerequisites"))),
                    "、".join(_clean_name_list(point.get("related"))),
                    "、".join(_clean_tags(point.get("tags"))),
                    _clean_xml(point.get("brief")).strip(),
                    _page_text(point.get("pages")),
                ])
    return rows


def build_xlsx(root_title: str, chapters: Sequence[dict[str, Any]]) -> bytes:
    """导出学习通知识图谱 Excel（`.xlsx`）：
    - Sheet 1「知识图谱」保持 8 列官方标准表头（含前置、关联、标签）；
    - 当包含四维属性、问题图谱或能力目标时，自动附带「四维属性与思政」「问题图谱」「能力目标」工作表。
    """
    del root_title
    main_rows = export_rows(chapters)
    attr_rows: list[list[str]] = [["章节", "一级分类（节）", "知识点名称", "知识分类", "标签", "教学目标", "课程思政融入"]]
    prob_rows: list[list[str]] = [["章节", "问题层级", "问题标题", "教学引导思路", "关联知识点"]]
    abil_rows: list[list[str]] = [["章节", "能力目标名称", "能力达成说明", "支撑知识点"]]

    for ch in chapters:
        if not isinstance(ch, dict):
            continue
        ch_title = _clean_label(ch.get("title"))
        for sec in ch.get("sections") or []:
            if not isinstance(sec, dict):
                continue
            sec_label = _section_label(sec)
            for p in sec.get("points") or []:
                if not isinstance(p, dict):
                    continue
                pname = _clean_label(p.get("title") or p.get("name"))
                if not pname:
                    continue
                classify = _clean_classify(p.get("classify"))
                tags = _clean_tags(p.get("tags"))
                goal = _clean_xml(p.get("goal")).strip()
                ideology = _clean_xml(p.get("ideology")).strip()
                if classify or tags or goal or ideology:
                    attr_rows.append([ch_title, sec_label, pname, classify, "、".join(tags), goal, ideology])
        for pm in _clean_problem_map(ch.get("problemMap")):
            prob_rows.append([
                ch_title,
                PROBLEM_LEVEL_LABELS.get(pm["level"], f"L{pm['level']}"),
                pm["title"],
                pm["description"],
                "、".join(pm["points"]),
            ])
        for ab in _clean_ability_targets(ch.get("abilityTargets")):
            abil_rows.append([
                ch_title,
                ab["name"],
                ab["description"],
                "、".join(ab["points"]),
            ])

    sheets: list[tuple[str, Sequence[Sequence[str]], Sequence[int]]] = [
        ("知识图谱", main_rows, (24, 24, 28, 18, 18, 14, 42, 18)),
    ]
    if len(attr_rows) > 1:
        sheets.append(("四维属性与思政", attr_rows, (22, 22, 24, 12, 16, 38, 42)))
    if len(prob_rows) > 1:
        sheets.append(("问题图谱", prob_rows, (22, 16, 34, 44, 28)))
    if len(abil_rows) > 1:
        sheets.append(("能力目标", abil_rows, (22, 20, 44, 30)))

    if len(sheets) == 1:
        return _exercises.build_xlsx(
            main_rows,
            sheet_name="知识图谱",
            widths=(24, 24, 28, 18, 18, 14, 42, 18),
            header_fill="D9EAD3",
        )
    return _exercises.build_xlsx_sheets(sheets, header_fill="D9EAD3")


def build_chaoxing_tree_txt(chapters: Sequence[dict[str, Any]]) -> bytes:
    """导出超星学习通「编辑章节 → 导入章节目录 → 模板导入」专用 UTF-8 Tab 缩进目录（最多 3 级，去重编号）。"""
    lines: list[str] = []
    for idx, ch in enumerate(chapters, 1):
        if not isinstance(ch, dict):
            continue
        ch_title = _clean_label(ch.get("title")) or f"第 {idx} 章"
        lines.append(ch_title)
        for sec in ch.get("sections") or []:
            if not isinstance(sec, dict):
                continue
            # 去掉二级标题自带的 1.1 / 2.3 等数字编号，避免超星自动加层级号时叠号
            raw_sec = _clean_label(sec.get("title")) or _section_label(sec)
            sec_title = re.sub(r"^\d+(?:\.\d+)*\s+", "", raw_sec).strip() or raw_sec
            if not sec_title:
                continue
            lines.append(f"\t{sec_title}")
            for pt in sec.get("points") or []:
                if not isinstance(pt, dict):
                    continue
                pt_title = _clean_label(pt.get("title") or pt.get("name"))
                if pt_title:
                    lines.append(f"\t\t{pt_title}")
    if not lines:
        raise ValueError("没有可导出的章节目录")
    return ("\n".join(lines) + "\n").encode("utf-8")


def build_docx(root_title: str, chapters: Sequence[dict[str, Any]]) -> bytes:
    """导出「智慧课程四维知识图谱汇总」Word 文档（`.docx`，纯标准库）。"""
    from . import export as _export

    has_sections = any(
        isinstance(sec, dict)
        for ch in chapters if isinstance(ch, dict)
        for sec in (ch.get("sections") or [])
    )
    if not chapters or not has_sections:
        raise ValueError("没有可导出的章节或知识点")

    title = _clean_label(root_title) or "知识图谱"
    paras: list[str] = [_export._paragraph(f"{title} 四维知识图谱汇总", "Title")]

    all_ideology: list[tuple[str, str, str]] = []
    for ch in chapters:
        if not isinstance(ch, dict):
            continue
        ch_title = _clean_label(ch.get("title")) or "未命名章节"
        paras.append(_export._paragraph(ch_title, "Heading1"))
        paras.append(_export._paragraph("一、知识点结构与四维属性", "Heading2"))
        for sec in ch.get("sections") or []:
            if not isinstance(sec, dict):
                continue
            paras.append(_export._paragraph(_section_label(sec), "Heading2"))
            pts = [p for p in (sec.get("points") or []) if isinstance(p, dict) and _clean_label(p.get("title") or p.get("name"))]
            if not pts:
                paras.append(_export._paragraph("（本节暂无知识点）", "Normal"))
                continue
            for p in pts:
                pname = _clean_label(p.get("title") or p.get("name"))
                tags = _clean_tags(p.get("tags"))
                classify = _clean_classify(p.get("classify"))
                pg = _page_text(p.get("pages"))
                head_bits = [pname]
                if classify:
                    head_bits.append(f"[{classify}]")
                if tags:
                    head_bits.append(f"（{' / '.join(tags)}）")
                if pg:
                    head_bits.append(f"第 {pg} 页")
                paras.append(_export._paragraph("• " + " ".join(head_bits), "Bullet"))
                brief = _clean_xml(p.get("brief")).strip()
                goal = _clean_xml(p.get("goal")).strip()
                prereqs = _clean_name_list(p.get("prerequisites"))
                related = _clean_name_list(p.get("related"))
                ideology = _clean_xml(p.get("ideology")).strip()
                if brief:
                    paras.append(_export._paragraph(f"简介：{brief}", "Quote"))
                if goal:
                    paras.append(_export._paragraph(f"教学目标：{goal}", "Quote"))
                if prereqs:
                    paras.append(_export._paragraph(f"前置知识点：{'、'.join(prereqs)}", "Quote"))
                if related:
                    paras.append(_export._paragraph(f"关联知识点：{'、'.join(related)}", "Quote"))
                if ideology:
                    paras.append(_export._paragraph(f"课程思政：{ideology}", "Quote"))
                if ideology or "思政" in tags:
                    all_ideology.append((ch_title, pname, ideology or "已标注课程思政要点"))

        pm = _clean_problem_map(ch.get("problemMap"))
        if pm:
            paras.append(_export._paragraph("二、三级问题图谱", "Heading2"))
            for item in pm:
                lvl = PROBLEM_LEVEL_LABELS.get(item["level"], f"L{item['level']}")
                paras.append(_export._paragraph(f"• [{lvl}] {item['title']}", "Bullet"))
                if item["description"]:
                    paras.append(_export._paragraph(f"引导思路：{item['description']}", "Quote"))
                if item["points"]:
                    paras.append(_export._paragraph(f"关联知识点：{'、'.join(item['points'])}", "Quote"))

        ab = _clean_ability_targets(ch.get("abilityTargets"))
        if ab:
            paras.append(_export._paragraph("三、能力目标矩阵", "Heading2"))
            for item in ab:
                paras.append(_export._paragraph(
                    f"• {item['name']}：{item['description']}" if item["description"] else f"• {item['name']}",
                    "Bullet",
                ))
                if item["points"]:
                    paras.append(_export._paragraph(f"支撑知识点：{'、'.join(item['points'])}", "Quote"))

    if all_ideology:
        paras.append(_export._paragraph("附录：课程思政融入汇总", "Heading1"))
        for ch_t, pname, desc in all_ideology:
            paras.append(_export._paragraph(f"• [{ch_t}] {pname} —— {desc}", "Bullet"))

    doc_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<w:document {_export._W}><w:body>' + "".join(paras)
        + '<w:sectPr><w:pgSz w:w="11906" w:h="16838"/>'
          '<w:pgMar w:top="1440" w:right="1440" w:bottom="1440" w:left="1440" w:header="720" w:footer="720" w:gutter="0"/>'
          '</w:sectPr></w:body></w:document>'
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", _export._CONTENT_TYPES)
        zf.writestr("_rels/.rels", _export._RELS)
        zf.writestr("word/_rels/document.xml.rels", _export._DOC_RELS)
        zf.writestr("word/styles.xml", _export._STYLES)
        zf.writestr("word/document.xml", doc_xml)
    return buf.getvalue()
