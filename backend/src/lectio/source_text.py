"""课件原文的「读图识别」结果：老师在编辑器「课件原文」页签点「重新识别本页 → 读图模型识别」得到的页面文字。

课件原文平时是程序从课件文件的文字层直接抽的（`Slide.raw_text`），文字画在图片里的页
（截图、扫描件、图片公式）抽不到，原文就是空的，讲稿和质量检查没有依据可对。

读图识别的结果单独存在产物目录的 `原文识别.json`，不改抽取结果：

- 重新生成讲义不会把它盖回去：生成时 `apply` 把它填进 `Slide.recognized_text`，
  讲义、讲稿、质量检查的提示词用 `Slide.source_text`（有识别结果用识别结果，没有用文字层）；
- 一页要不要读图**仍按文字层判断**（`Slide.raw_text`）。不然图片页识别出字以后，反而不再看图了；
- 「重新识别本页 → 从课件文件提取」把这一页的识别结果删掉，就回到程序抽取的原文；
- 每条结果记着识别时这一页文字层的指纹（`layer`）。课件换过、这一页的文字层变了，
  这条结果就不再用（文字层本来就是空的页认不出换没换，这种页换了课件要重新识别）。

文件跟着这一章走（删除本章时一起进回收目录）。
"""

from __future__ import annotations

import hashlib
import json
import os
import time
from pathlib import Path
from typing import Any, Sequence

FILE_NAME = "原文识别.json"

#: 模型说这一页没有文字时的固定回答（见 prompt_files/source_recognize.md）
NO_TEXT = "无文字"

#: 一页转写最多要多少输出：一页课件的文字很少超过一千字，余量留给会思考的模型
MAX_TOKENS = 4096


def layer_mark(raw_text: str) -> str:
    """文字层的指纹：识别结果是对着哪一版文字层做的。"""
    return hashlib.sha1((raw_text or "").strip().encode("utf-8")).hexdigest()[:12]


def _current(item: dict[str, Any], raw_text: str | None) -> bool:
    """这条识别结果对现在的文字层还算不算数。老记录没有 `layer`、调用方没给文字层，都算数。"""
    layer = str(item.get("layer") or "")
    return raw_text is None or not layer or layer == layer_mark(raw_text)


def _path(directory: Path | str) -> Path:
    return Path(directory) / FILE_NAME


def load(directory: Path | str) -> dict[int, dict[str, Any]]:
    """页码 → `{text, model, at}`。文件不在或坏了就是空的。"""
    try:
        data = json.loads(_path(directory).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    pages = data.get("pages") if isinstance(data, dict) else None
    out: dict[int, dict[str, Any]] = {}
    for key, item in (pages or {}).items():
        try:
            index = int(key)
        except (TypeError, ValueError):
            continue
        if isinstance(item, dict) and str(item.get("text") or "").strip():
            out[index] = item
    return out


def text_of(directory: Path | str, index: int, raw_text: str | None = None) -> str:
    """这一页读图识别出的文字；没识别过、或者文字层已经变了（给了 `raw_text` 才比）是空串。"""
    item = load(directory).get(int(index))
    return str(item.get("text") or "") if item and _current(item, raw_text) else ""


def _write(directory: Path | str, pages: dict[int, dict[str, Any]]) -> None:
    target = _path(directory)
    if not pages:
        target.unlink(missing_ok=True)
        return
    payload = {"pages": {str(k): pages[k] for k in sorted(pages)}}
    tmp = target.with_name(target.name + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, target)


def save(directory: Path | str, index: int, text: str, model: str = "",
         raw_text: str = "") -> dict[str, Any]:
    """记下这一页的识别结果（覆盖上一次的）。`raw_text` 是识别时这一页的文字层。"""
    pages = load(directory)
    item = {"text": text.strip(), "model": model, "at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "layer": layer_mark(raw_text)}
    pages[int(index)] = item
    _write(directory, pages)
    return item


def clear(directory: Path | str, index: int) -> bool:
    """删掉这一页的识别结果。返回原来有没有。"""
    pages = load(directory)
    if int(index) not in pages:
        return False
    del pages[int(index)]
    _write(directory, pages)
    return True


def apply(slides: Sequence[Any], directory: Path | str) -> int:
    """生成前把识别结果填进 `Slide.recognized_text`。返回填了几页。

    `recognized_text` 以这份文件为准：没有结果、或者文字层变了的页一律清空
    （从 `report.json` 读回来的 Slide 可能还带着已经撤掉的旧结果）。
    """
    pages = load(directory)
    count = 0
    for slide in slides:
        item = pages.get(int(getattr(slide, "index", 0)))
        if item and _current(item, getattr(slide, "raw_text", "")):
            slide.recognized_text = str(item.get("text") or "")
            count += 1
        else:
            slide.recognized_text = ""
    return count


def clean(reply: str) -> str:
    """模型的回答 → 原文。说没有文字、或者只回了空白，都是空串。"""
    text = (reply or "").strip()
    if text.startswith("```"):
        text = text.strip("`").strip()
    lines = [line.rstrip() for line in text.splitlines()]
    text = "\n".join(lines).strip()
    return "" if text.replace("。", "").strip() in ("", NO_TEXT) else text


def recognize(client: Any, model: str, image_path: Path | str) -> str:
    """把这一页的渲染图交给读图模型转写。返回转写出的文字（没有文字是空串）。调用失败照常抛给上层。"""
    from . import prompts
    from .textutil import shrink_for_api

    image = shrink_for_api(Path(image_path))
    reply = client.chat_with_image(model, prompts.PROMPT_SOURCE_RECOGNIZE, image,
                                   temperature=0.0, max_tokens=MAX_TOKENS)
    return clean(reply)
