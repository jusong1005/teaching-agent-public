"""课程清单：一门课程装几章课件。

一章 = 一个独立课件身份 = `output/` 下的一个产物目录（还没生成的章就是 `data/imported/` 里的那份文件，
文件名去掉扩展名就是将来的产物目录名，见 `jobs.course_of_file`）。同一源文件导入不同课程时，
服务会在导入目录创建副本并分配新的文件名，避免两个课程共享同一个章节身份。以前界面上「课程」就是一章，
老师要的是「数字媒体技术」这样的大课程，里面按章放课件，讲义和习题都挂在课程下面。

这里只记分组（`.work/courses.json`），不搬动任何产物：章的 id 还是产物目录名，
旧数据不用迁移，没分过组的章在界面上归到「未归类」。
"""

from __future__ import annotations

import json
import re
import threading
import time
import uuid
from typing import Any, Iterable

from lectio import paths

NAME_LIMIT = 60

_LOCK = threading.Lock()


def catalog_file():
    """每次现取：测试会把 `paths.DEFAULT_WORK_DIR` 换成临时目录。"""
    return paths.DEFAULT_WORK_DIR / "courses.json"

_CN_DIGITS = {"零": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}


def _cn_number(text: str) -> int | None:
    """一 ~ 九十九 的中文数字。"""
    if not text:
        return None
    if text.isdigit():
        return int(text)
    if "十" in text:
        tens, _, ones = text.partition("十")
        high = _CN_DIGITS.get(tens, 0) if tens else 1
        low = _CN_DIGITS.get(ones, 0) if ones else 0
        return high * 10 + low
    if len(text) == 1 and text in _CN_DIGITS:
        return _CN_DIGITS[text]
    return None


def chapter_number(chapter_id: str) -> int | None:
    """「第5章 数字视频技术」→ 5，「第十二章」→ 12，「05 大数据……」→ 5；看不出来返回 None。"""
    hit = re.search(r"第\s*([0-9]+|[零一二两三四五六七八九十]+)\s*[章讲课单]", chapter_id)
    if hit:
        return _cn_number(hit.group(1))
    lead = re.match(r"\s*0*([0-9]{1,3})(?![0-9])", chapter_id)
    return int(lead.group(1)) if lead else None


def chapter_sort_key(chapter_id: str) -> tuple[int, tuple[int, ...], str]:
    number = chapter_number(chapter_id)
    if number is None:
        return (1, (), chapter_id)
    # 识别 1.2 / 1.10 这类多段节号，避免 1.10 排在 1.2 前面
    lead_multi = re.match(r"\s*([0-9]+(?:\.[0-9]+)+)(?![0-9])", chapter_id)
    parts = tuple(int(p) for p in lead_multi.group(1).split(".")) if lead_multi else (number,)
    return (0, parts, chapter_id)


def _load() -> dict[str, Any]:
    target = catalog_file()
    if not target.exists():
        return {"courses": []}
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {"courses": []}
    courses = data.get("courses") if isinstance(data, dict) else None
    clean = []
    for item in courses if isinstance(courses, list) else []:
        if not isinstance(item, dict) or not item.get("id"):
            continue
        chapters = [str(c) for c in item.get("chapters") or [] if str(c).strip()]
        clean.append({
            "id": str(item["id"]),
            "name": str(item.get("name") or "未命名课程"),
            "createdAt": str(item.get("createdAt") or ""),
            "chapters": list(dict.fromkeys(chapters)),
        })
    return {"courses": clean}


def _save(data: dict[str, Any]) -> None:
    target = catalog_file()
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(target)


def clean_name(name: Any) -> str:
    text = re.sub(r"\s+", " ", str(name or "")).strip()
    if not text:
        raise ValueError("课程名不能为空")
    if len(text) > NAME_LIMIT:
        raise ValueError(f"课程名最多 {NAME_LIMIT} 个字")
    return text


def _detach(data: dict[str, Any], chapter_ids: Iterable[str]) -> None:
    drop = set(chapter_ids)
    for course in data["courses"]:
        course["chapters"] = [c for c in course["chapters"] if c not in drop]


def _find(data: dict[str, Any], course_id: str) -> dict[str, Any]:
    for course in data["courses"]:
        if course["id"] == course_id:
            return course
    raise KeyError(course_id)


def create(name: Any, chapters: Iterable[str] = ()) -> dict[str, Any]:
    """新建一门课程；带上的章从原来的课程里移过来（一章只属于一门课）。"""
    title = clean_name(name)
    chapter_ids = [c for c in dict.fromkeys(str(c) for c in chapters) if c.strip()]
    with _LOCK:
        data = _load()
        _detach(data, chapter_ids)
        course = {
            "id": uuid.uuid4().hex[:10],
            "name": title,
            "createdAt": time.strftime("%Y-%m-%d %H:%M:%S"),
            "chapters": chapter_ids,
        }
        data["courses"].append(course)
        _save(data)
    return course


def rename(course_id: str, name: Any) -> dict[str, Any]:
    title = clean_name(name)
    with _LOCK:
        data = _load()
        course = _find(data, course_id)
        course["name"] = title
        _save(data)
    return course


def remove(course_id: str) -> None:
    """只删分组：里面的章回到「未归类」，产物一个不动。"""
    with _LOCK:
        data = _load()
        _find(data, course_id)
        data["courses"] = [c for c in data["courses"] if c["id"] != course_id]
        _save(data)


def assign(chapter_ids: Iterable[str], course_id: str | None) -> None:
    """把章放进某门课（`course_id` 为空 = 移到未归类）。"""
    ids = [c for c in dict.fromkeys(str(c) for c in chapter_ids) if c.strip()]
    with _LOCK:
        data = _load()
        target = _find(data, course_id) if course_id else None
        _detach(data, ids)
        if target is not None:
            target["chapters"].extend(ids)
        _save(data)


def forget_chapter(chapter_id: str) -> None:
    """章彻底没了（产物和导入的源文件都移走了）：从分组里拿掉，免得以后同名的新课件自动掉进旧课程。"""
    with _LOCK:
        data = _load()
        if any(chapter_id in c["chapters"] for c in data["courses"]):
            _detach(data, [chapter_id])
            _save(data)


def course_of_chapter(chapter_id: str) -> str | None:
    for course in _load()["courses"]:
        if chapter_id in course["chapters"]:
            return course["id"]
    return None


def listing(existing: Iterable[str]) -> dict[str, Any]:
    """按现有的章整理清单：分组里已经不存在的章不列，章按章号排序，没分组的放进 unassigned。"""
    alive = set(existing)
    seen: set[str] = set()
    courses = []
    for course in _load()["courses"]:
        chapters = sorted((c for c in course["chapters"] if c in alive and c not in seen), key=chapter_sort_key)
        seen.update(chapters)
        courses.append({**course, "chapters": chapters})
    unassigned = sorted((c for c in alive if c not in seen), key=chapter_sort_key)
    return {"courses": courses, "unassigned": unassigned}
