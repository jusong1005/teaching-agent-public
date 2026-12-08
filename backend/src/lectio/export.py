"""导出讲义 / 讲稿：Word（.docx）或 Markdown。

为什么自己拼 .docx
------------------
.docx 就是一个 zip 包里放几份 XML。讲义只有标题、段落、列表、引用四种块，
用标准库 `zipfile` 就能写出 Word / WPS 都能打开的文件，不必为此再加一个依赖
（核心流程一直只靠标准库）。

内容取自产物目录里的逐页文件（`notes/page_NNN.md`、`讲稿/page_NNN.md`）——
老师在界面上改过的就是这些文件，所以导出的永远是当前这一版。
"""

from __future__ import annotations

import io
import json
import re
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape

from . import pacing

KINDS = {"notes": ("讲义", "notes"), "script": ("讲稿", "讲稿")}
FORMATS = {"docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
           "md": "text/markdown"}             # Flask 会自己补 charset=utf-8


@dataclass
class Page:
    index: int
    topic: str = ""
    section: str = ""
    text: str = ""


@dataclass
class Block:
    kind: str           # heading / paragraph / bullet / quote
    text: str


def collect(directory: Path, kind: str = "notes") -> tuple[str, list[Page]]:
    """读一门课的逐页讲义（或讲稿）。返回（课程名, 各页）。没有内容的页不收。"""
    _, folder = KINDS[kind]
    try:
        report = json.loads((directory / "report.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        report = {}
    meta = {int(p.get("index") or 0): p for p in report.get("pages") or [] if isinstance(p, dict)}
    pages = []
    for path in sorted((directory / folder).glob("page_*.md")):
        match = re.search(r"page_(\d+)\.md$", path.name)
        if not match:
            continue
        text = path.read_text(encoding="utf-8", errors="ignore").strip()
        if kind == "script":
            text = pacing.strip_pause_marks(text).strip()
        if not text:
            continue
        index = int(match.group(1))
        info = meta.get(index, {})
        pages.append(Page(index=index, topic=str(info.get("topic") or "").strip(),
                          section=str(info.get("section") or "").strip(), text=text))
    return str(report.get("title") or directory.name), pages


def parse_blocks(text: str) -> list[Block]:
    """把一页的 Markdown 拆成块。只认讲义里实际会出现的四种写法。"""
    blocks: list[Block] = []
    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line or re.fullmatch(r"-{3,}|\*{3,}", line):
            continue
        heading = re.match(r"^#{1,6}\s+(.*)$", line)
        bullet = re.match(r"^(?:[-*+]|\d+[.、)])\s+(.*)$", line)
        quote = re.match(r"^>\s?(.*)$", line)
        if heading:
            blocks.append(Block("heading", _plain(heading.group(1))))
        elif bullet:
            blocks.append(Block("bullet", _plain(bullet.group(1))))
        elif quote:
            if quote.group(1).strip():
                blocks.append(Block("quote", _plain(quote.group(1))))
        else:
            blocks.append(Block("paragraph", _plain(line)))
    return blocks


def _plain(text: str) -> str:
    """去掉行内的 Markdown 记号（粗体、行内代码），Word 里不需要它们。"""
    t = re.sub(r"\*\*(.+?)\*\*", r"\1", text)
    t = re.sub(r"__(.+?)__", r"\1", t)
    t = re.sub(r"`([^`]+)`", r"\1", t)
    return t.strip()


def page_heading(page: Page) -> str:
    return f"第 {page.index} 页" + (f"　{page.topic}" if page.topic else "")


# ---------------------------------------------------------------- Markdown

def build_markdown(title: str, pages: list[Page], kind: str = "notes") -> str:
    label = KINDS[kind][0]
    out = [f"# {title} {label}", ""]
    for page in pages:
        out += [f"## {page_heading(page)}", "", page.text, ""]
    return "\n".join(out).rstrip() + "\n"


# ---------------------------------------------------------------- Word

_CONTENT_TYPES = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
    '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
    '<Default Extension="xml" ContentType="application/xml"/>'
    '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
    '<Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>'
    '</Types>')

_RELS = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
    '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>'
    '</Relationships>')

_DOC_RELS = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
    '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
    '</Relationships>')

_W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'


def _style(style_id: str, name: str, size: int, bold: bool = False, before: int = 0,
           after: int = 120, extra: str = "", based: bool = True) -> str:
    return (
        f'<w:style w:type="paragraph" w:styleId="{style_id}"'
        + (' w:default="1"' if style_id == "Normal" else "") + ">"
        f'<w:name w:val="{name}"/>'
        + ('<w:basedOn w:val="Normal"/>' if based and style_id != "Normal" else "")
        + f'<w:pPr><w:spacing w:before="{before}" w:after="{after}" w:line="400" w:lineRule="auto"/>{extra}</w:pPr>'
        '<w:rPr><w:rFonts w:ascii="Calibri" w:hAnsi="Calibri" w:eastAsia="微软雅黑"/>'
        + ("<w:b/>" if bold else "")
        + f'<w:sz w:val="{size}"/><w:szCs w:val="{size}"/></w:rPr></w:style>')


_STYLES = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    f'<w:styles {_W}>'
    + _style("Normal", "Normal", 22)
    + _style("Title", "Title", 40, bold=True, after=320, extra='<w:jc w:val="center"/>')
    + _style("Heading1", "heading 1", 28, bold=True, before=360, after=160,
             extra='<w:keepNext/><w:outlineLvl w:val="0"/>')
    + _style("Heading2", "heading 2", 24, bold=True, before=200, after=100,
             extra='<w:keepNext/><w:outlineLvl w:val="1"/>')
    + _style("Body", "Body", 22, extra='<w:ind w:firstLine="440"/>')
    + _style("Bullet", "Bullet", 22, after=60, extra='<w:ind w:left="440" w:hanging="220"/>')
    + _style("Quote", "Quote", 21, extra='<w:ind w:left="440"/><w:pBdr><w:left w:val="single" w:sz="12" w:space="8" w:color="BBBBBB"/></w:pBdr>')
    + '</w:styles>')

#: XML 不允许的控制字符（讲义是模型写的，偶尔会混进来；带着它 Word 直接打不开）
_BAD_XML = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


def _paragraph(text: str, style: str) -> str:
    safe = escape(_BAD_XML.sub("", text))
    return (f'<w:p><w:pPr><w:pStyle w:val="{style}"/></w:pPr>'
            f'<w:r><w:t xml:space="preserve">{safe}</w:t></w:r></w:p>')


def build_docx(title: str, pages: list[Page], kind: str = "notes") -> bytes:
    label = KINDS[kind][0]
    body = [_paragraph(f"{title} {label}", "Title")]
    for page in pages:
        body.append(_paragraph(page_heading(page), "Heading1"))
        for block in parse_blocks(page.text):
            if block.kind == "heading":
                body.append(_paragraph(block.text, "Heading2"))
            elif block.kind == "bullet":
                body.append(_paragraph("• " + block.text, "Bullet"))
            elif block.kind == "quote":
                body.append(_paragraph(block.text, "Quote"))
            else:
                body.append(_paragraph(block.text, "Body"))
    document = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<w:document {_W}><w:body>' + "".join(body)
        + '<w:sectPr><w:pgSz w:w="11906" w:h="16838"/>'
          '<w:pgMar w:top="1440" w:right="1440" w:bottom="1440" w:left="1440" w:header="720" w:footer="720" w:gutter="0"/>'
          '</w:sectPr></w:body></w:document>')

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", _CONTENT_TYPES)
        archive.writestr("_rels/.rels", _RELS)
        archive.writestr("word/_rels/document.xml.rels", _DOC_RELS)
        archive.writestr("word/styles.xml", _STYLES)
        archive.writestr("word/document.xml", document)
    return buffer.getvalue()


def export(directory: Path, kind: str = "notes", fmt: str = "docx") -> tuple[str, bytes, str]:
    """返回（文件名, 内容, MIME）。没有可导出的内容时抛 `LookupError`。"""
    if kind not in KINDS or fmt not in FORMATS:
        raise ValueError("kind 只能是 notes / script，format 只能是 docx / md")
    title, pages = collect(directory, kind)
    if not pages:
        raise LookupError(f"这门课还没有{KINDS[kind][0]}")
    safe = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', "_", title).strip(" .") or "课程"
    name = f"{safe} {KINDS[kind][0]}.{fmt}"
    data: Any = (build_docx(title, pages, kind) if fmt == "docx"
                 else build_markdown(title, pages, kind).encode("utf-8"))
    return name, data, FORMATS[fmt]
