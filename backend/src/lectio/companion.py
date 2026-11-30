"""教学配套：章节讨论话题 + 章节导学（按章存在 `教学配套.json`）。

支持导出 Word（.docx）、Markdown（.md）以及适合直接粘贴到超星学习通富文本编辑器的干净 HTML 片段。
全部使用 Python 标准库，不新增任何外部依赖。
"""

from __future__ import annotations

import html
import io
import json
import os
import re
import time
import uuid
import zipfile
from pathlib import Path
from typing import Any, Sequence

from . import export as _export
from . import knowledge as _knowledge
from . import prompts
from .llm import BudgetExceeded, LLMClient

FILE_NAME = "教学配套.json"
VERSION = 1

MAX_TOPICS = 20
MAX_TITLE = 80
MAX_PROMPT = 1000
MAX_CRITERIA = 400
MAX_LIST_ITEM = 200
MAX_SUMMARY = 1200

_FENCE = re.compile(r"^```[a-zA-Z]*\s*|\s*```$")


def _clean_text(val: Any, limit: int) -> str:
    text = re.sub(r"[ \t]+", " ", str(val or "")).strip()
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text[:limit]


def _clean_line(val: Any, limit: int) -> str:
    return re.sub(r"\s+", " ", str(val or "")).strip()[:limit]


def _clean_str_list(raw: Any, limit: int = MAX_LIST_ITEM, max_items: int = 12) -> list[str]:
    if isinstance(raw, str):
        items = [x.strip() for x in re.split(r"[\r\n]+", raw) if x.strip()]
    elif isinstance(raw, (list, tuple)):
        items = [str(x or "").strip() for x in raw]
    else:
        items = []
    out: list[str] = []
    for item in items:
        c = _clean_line(item, limit)
        if c and c not in out:
            out.append(c)
        if len(out) >= max_items:
            break
    return out


def clean_topic(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    title = _clean_line(raw.get("title"), MAX_TITLE)
    prompt = _clean_text(raw.get("prompt"), MAX_PROMPT)
    if not title and not prompt:
        return None
    tid = _clean_line(raw.get("id"), 24) or uuid.uuid4().hex[:8]
    points = _clean_str_list(raw.get("points"), limit=40, max_items=6)
    criteria = _clean_text(raw.get("criteria"), MAX_CRITERIA)
    return {
        "id": tid,
        "title": title or "课程讨论话题",
        "prompt": prompt,
        "points": points,
        "criteria": criteria,
    }


def clean_guide(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raw = {}
    return {
        "objectives": _clean_str_list(raw.get("objectives"), MAX_LIST_ITEM, 10),
        "keyPoints": _clean_str_list(raw.get("keyPoints"), MAX_LIST_ITEM, 10),
        "hardPoints": _clean_str_list(raw.get("hardPoints"), MAX_LIST_ITEM, 10),
        "summary": _clean_text(raw.get("summary"), MAX_SUMMARY),
        "reflectionQuestions": _clean_str_list(raw.get("reflectionQuestions"), MAX_LIST_ITEM, 10),
    }


def _guide_nonempty(guide: dict[str, Any]) -> bool:
    return bool(
        guide.get("summary")
        or guide.get("objectives")
        or guide.get("keyPoints")
        or guide.get("hardPoints")
        or guide.get("reflectionQuestions")
    )


def _read_raw(directory: Path) -> dict[str, Any]:
    try:
        data = json.loads((directory / FILE_NAME).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def load(directory: Path) -> dict[str, Any]:
    """读取本章教学配套：`{topics, guide, updatedAt, hasTopics, hasGuide}`。"""
    raw = _read_raw(directory)
    topics = [t for t in (clean_topic(x) for x in (raw.get("topics") or [])[:MAX_TOPICS]) if t]
    guide = clean_guide(raw.get("guide"))
    return {
        "topics": topics,
        "guide": guide,
        "updatedAt": str(raw.get("updatedAt") or ""),
        "hasTopics": bool(topics),
        "hasGuide": _guide_nonempty(guide),
    }


def _write(directory: Path, payload: dict[str, Any]) -> None:
    target = directory / FILE_NAME
    tmp = target.with_name(target.name + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, target)


def save(directory: Path, *, topics: Any = None, guide: Any = None) -> dict[str, Any]:
    """保存讨论话题和/或章节导学（未传入的部分保持原样）。"""
    cur = load(directory)
    next_topics = (
        [t for t in (clean_topic(x) for x in (topics if isinstance(topics, list) else [])[:MAX_TOPICS]) if t]
        if topics is not None
        else cur["topics"]
    )
    next_guide = clean_guide(guide) if guide is not None else cur["guide"]
    _write(
        directory,
        {
            "version": VERSION,
            "updatedAt": time.strftime("%Y-%m-%d %H:%M:%S"),
            "topics": next_topics,
            "guide": next_guide,
        },
    )
    return load(directory)


def _extract_json(text: str) -> Any:
    cleaned = _FENCE.sub("", (text or "").strip())
    try:
        return json.loads(cleaned)
    except ValueError:
        start, end = cleaned.find("{"), cleaned.rfind("}")
        if start >= 0 and end > start:
            return json.loads(cleaned[start:end + 1])
        raise


def _points_summary(directory: Path) -> str:
    k = _knowledge.load(directory)
    lines: list[str] = []
    for s in k.get("sections") or []:
        for p in s.get("points") or []:
            t = str(p.get("title") or "").strip()
            if not t:
                continue
            tags = p.get("tags") or []
            tag_str = f"[{'/'.join(tags)}] " if tags else ""
            brief = str(p.get("brief") or "").strip()
            lines.append(f"- {tag_str}{t}" + (f"：{brief}" if brief else ""))
    return "\n".join(lines) or "（本章尚未单独抽取知识点，请直接依据讲义提炼核心主题）"


def generate_topics(
    client: LLMClient,
    model: str,
    directory: Path,
    title: str,
    note_pages: Sequence[Any],
    *,
    count: int = 3,
    replace: bool = False,
) -> dict[str, Any]:
    """调用模型生成本章讨论话题并写入 `教学配套.json`。"""
    if not note_pages:
        raise RuntimeError("这一章还没有讲义")
    cnt = max(1, min(8, int(count or 3)))
    user = prompts.PROMPT_COMPANION_TOPICS_USER.format(
        title=_clean_line(title, 60) or directory.name,
        count=cnt,
        points=_points_summary(directory),
        notes=_knowledge.build_notes(note_pages),
    )
    messages = [
        {"role": "system", "content": prompts.PROMPT_COMPANION_TOPICS_SYSTEM},
        {"role": "user", "content": user},
    ]
    parsed: list[dict[str, Any]] | None = None
    problem = ""
    reply = ""
    for _ in range(2):
        try:
            reply = client.chat(model, messages, temperature=0.4, max_tokens=4000)
            data = _extract_json(reply)
            raw_list = data.get("topics") if isinstance(data, dict) else data
            if not isinstance(raw_list, list):
                raise ValueError("缺少 topics 数组")
            cleaned = [t for t in (clean_topic(x) for x in raw_list) if t]
            if not cleaned:
                raise ValueError("没有解析出有效的讨论话题")
            parsed = cleaned
            break
        except BudgetExceeded:
            raise
        except ValueError as e:
            problem = f"模型回复不是合法 JSON（{e}）"
            messages = messages[:2] + [
                {"role": "assistant", "content": (reply or "")[:2000] or "（无效输出）"},
                {"role": "user", "content": "上一次回复无法解析。请仅输出合法 JSON 对象。"},
            ]
        except Exception as e:
            raise RuntimeError(str(e)) from e
    if parsed is None:
        raise RuntimeError(problem or "模型未返回讨论话题")

    cur = load(directory)
    merged = parsed if replace else (cur["topics"] + parsed)[:MAX_TOPICS]
    saved = save(directory, topics=merged)
    return {"companion": saved, "added": len(parsed)}


def generate_guide(
    client: LLMClient,
    model: str,
    directory: Path,
    title: str,
    note_pages: Sequence[Any],
) -> dict[str, Any]:
    """调用模型生成本章导学并写入 `教学配套.json`。"""
    if not note_pages:
        raise RuntimeError("这一章还没有讲义")
    user = prompts.PROMPT_COMPANION_GUIDE_USER.format(
        title=_clean_line(title, 60) or directory.name,
        points=_points_summary(directory),
        notes=_knowledge.build_notes(note_pages),
    )
    messages = [
        {"role": "system", "content": prompts.PROMPT_COMPANION_GUIDE_SYSTEM},
        {"role": "user", "content": user},
    ]
    parsed: dict[str, Any] | None = None
    problem = ""
    reply = ""
    for _ in range(2):
        try:
            reply = client.chat(model, messages, temperature=0.3, max_tokens=4000)
            data = _extract_json(reply)
            if not isinstance(data, dict):
                raise ValueError("根对象不是 JSON 字典")
            guide = clean_guide(data)
            if not _guide_nonempty(guide):
                raise ValueError("章节导学内容为空")
            parsed = guide
            break
        except BudgetExceeded:
            raise
        except ValueError as e:
            problem = f"模型回复不是合法 JSON（{e}）"
            messages = messages[:2] + [
                {"role": "assistant", "content": (reply or "")[:2000] or "（无效输出）"},
                {"role": "user", "content": "上一次回复无法解析。请仅输出合法 JSON 对象。"},
            ]
        except Exception as e:
            raise RuntimeError(str(e)) from e
    if parsed is None:
        raise RuntimeError(problem or "模型未返回章节导学")

    saved = save(directory, guide=parsed)
    return {"companion": saved}


# ---------------------------------------------------------------- 导出

def export_topics_md(chapters: Sequence[tuple[str, dict[str, Any]]]) -> str:
    lines: list[str] = []
    for ch_title, data in chapters:
        topics = data.get("topics") or []
        if not topics:
            continue
        lines.append(f"# {ch_title} · 课程讨论话题")
        lines.append("")
        for idx, t in enumerate(topics, 1):
            lines.append(f"## 话题 {idx}：{t['title']}")
            lines.append("")
            if t.get("points"):
                lines.append(f"- **关联知识点**：{'、'.join(t['points'])}")
            if t.get("prompt"):
                lines.append("")
                lines.append(t["prompt"])
            if t.get("criteria"):
                lines.append("")
                lines.append(f"> **评分参考要点**：{t['criteria']}")
            lines.append("")
    if not lines:
        raise ValueError("暂无可导出的讨论话题")
    return "\n".join(lines).rstrip() + "\n"


def export_guide_md(chapters: Sequence[tuple[str, dict[str, Any]]]) -> str:
    lines: list[str] = []
    for ch_title, data in chapters:
        g = clean_guide(data.get("guide"))
        if not _guide_nonempty(g):
            continue
        lines.append(f"# {ch_title} · 章节导学")
        lines.append("")
        if g["objectives"]:
            lines.append("## 一、学习目标")
            for x in g["objectives"]:
                lines.append(f"- {x}")
            lines.append("")
        if g["keyPoints"]:
            lines.append("## 二、本章重点")
            for x in g["keyPoints"]:
                lines.append(f"- {x}")
            lines.append("")
        if g["hardPoints"]:
            lines.append("## 三、本章难点")
            for x in g["hardPoints"]:
                lines.append(f"- {x}")
            lines.append("")
        if g["summary"]:
            lines.append("## 四、知识脉络")
            lines.append(g["summary"])
            lines.append("")
        if g["reflectionQuestions"]:
            lines.append("## 五、预习与思考")
            for idx, x in enumerate(g["reflectionQuestions"], 1):
                lines.append(f"{idx}. {x}")
            lines.append("")
    if not lines:
        raise ValueError("暂无可导出的章节导学")
    return "\n".join(lines).rstrip() + "\n"


def export_guide_html(chapters: Sequence[tuple[str, dict[str, Any]]]) -> str:
    """生成干净的学习通富文本 HTML 片段（仅保留安全语义标签，不含 script/style）。"""
    blocks: list[str] = []
    for ch_title, data in chapters:
        g = clean_guide(data.get("guide"))
        if not _guide_nonempty(g):
            continue
        sec: list[str] = [f"<h3>{html.escape(ch_title)} · 章节导学</h3>"]
        if g["objectives"]:
            sec.append("<h4>一、学习目标</h4>")
            sec.append("<ul>" + "".join(f"<li>{html.escape(x)}</li>" for x in g["objectives"]) + "</ul>")
        if g["keyPoints"]:
            sec.append("<h4>二、本章重点</h4>")
            sec.append("<ul>" + "".join(f"<li>{html.escape(x)}</li>" for x in g["keyPoints"]) + "</ul>")
        if g["hardPoints"]:
            sec.append("<h4>三、本章难点</h4>")
            sec.append("<ul>" + "".join(f"<li>{html.escape(x)}</li>" for x in g["hardPoints"]) + "</ul>")
        if g["summary"]:
            sec.append("<h4>四、知识脉络</h4>")
            for para in g["summary"].splitlines():
                if para.strip():
                    sec.append(f"<p>{html.escape(para.strip())}</p>")
        if g["reflectionQuestions"]:
            sec.append("<h4>五、预习与思考</h4>")
            sec.append("<ol>" + "".join(f"<li>{html.escape(x)}</li>" for x in g["reflectionQuestions"]) + "</ol>")
        blocks.append("\n".join(sec))
    if not blocks:
        raise ValueError("暂无可导出的章节导学")
    return "\n<hr/>\n".join(blocks) + "\n"


def _pack_docx(paragraphs: Sequence[str]) -> bytes:
    doc_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<w:document {_export._W}><w:body>' + "".join(paragraphs)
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


def export_topics_docx(root_title: str, chapters: Sequence[tuple[str, dict[str, Any]]]) -> bytes:
    paras: list[str] = [_export._paragraph(f"{_clean_line(root_title, 60) or '课程'} 课程讨论话题", "Title")]
    count = 0
    for ch_title, data in chapters:
        topics = data.get("topics") or []
        if not topics:
            continue
        paras.append(_export._paragraph(ch_title, "Heading1"))
        for idx, t in enumerate(topics, 1):
            count += 1
            paras.append(_export._paragraph(f"话题 {idx}：{t['title']}", "Heading2"))
            if t.get("points"):
                paras.append(_export._paragraph(f"关联知识点：{'、'.join(t['points'])}", "Bullet"))
            if t.get("prompt"):
                for line in str(t["prompt"]).splitlines():
                    if line.strip():
                        paras.append(_export._paragraph(line.strip(), "Body"))
            if t.get("criteria"):
                paras.append(_export._paragraph(f"评分参考要点：{t['criteria']}", "Quote"))
    if count == 0:
        raise ValueError("暂无可导出的讨论话题")
    return _pack_docx(paras)


def export_guide_docx(root_title: str, chapters: Sequence[tuple[str, dict[str, Any]]]) -> bytes:
    paras: list[str] = [_export._paragraph(f"{_clean_line(root_title, 60) or '课程'} 章节导学", "Title")]
    count = 0
    for ch_title, data in chapters:
        g = clean_guide(data.get("guide"))
        if not _guide_nonempty(g):
            continue
        count += 1
        paras.append(_export._paragraph(ch_title, "Heading1"))
        if g["objectives"]:
            paras.append(_export._paragraph("一、学习目标", "Heading2"))
            for x in g["objectives"]:
                paras.append(_export._paragraph(f"• {x}", "Bullet"))
        if g["keyPoints"]:
            paras.append(_export._paragraph("二、本章重点", "Heading2"))
            for x in g["keyPoints"]:
                paras.append(_export._paragraph(f"• {x}", "Bullet"))
        if g["hardPoints"]:
            paras.append(_export._paragraph("三、本章难点", "Heading2"))
            for x in g["hardPoints"]:
                paras.append(_export._paragraph(f"• {x}", "Bullet"))
        if g["summary"]:
            paras.append(_export._paragraph("四、知识脉络", "Heading2"))
            for line in g["summary"].splitlines():
                if line.strip():
                    paras.append(_export._paragraph(line.strip(), "Body"))
        if g["reflectionQuestions"]:
            paras.append(_export._paragraph("五、预习与思考", "Heading2"))
            for idx, x in enumerate(g["reflectionQuestions"], 1):
                paras.append(_export._paragraph(f"{idx}. {x}", "Bullet"))
    if count == 0:
        raise ValueError("暂无可导出的章节导学")
    return _pack_docx(paras)
