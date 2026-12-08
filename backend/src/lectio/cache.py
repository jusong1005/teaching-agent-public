"""逐页缓存与断点续跑。

为什么需要
----------
一章 50 页要调 150 次模型（三阶段各一次）。中途断网、关窗口、
或者教师只想改第 12 页——如果每次都从头跑，时间和钱都白花。

缓存放在中间产物目录里：

    .work/ch1/
    ├── ppt/                源课件
    ├── pptx/               转换结果
    ├── png/                渲染图
    └── state.json          ★ 逐页的中间产物

设计要点
--------
1. **每个阶段完成就落盘**，不要攒到最后统一写。断在哪一步就保住哪一步的成果。
2. **原子写**：先写 `.tmp` 再 `os.replace`，避免中途断电留下半个 JSON。
3. **源文件变了就整体失效**：记录课件的 mtime + size，不一致则丢弃全部缓存，
   否则会拿旧讲义配新课件的页码。
4. **只缓存中间产物，不缓存最终结论**。`notes.md` 每次重新生成，
   保证输出永远反映当前 state。
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

from . import paths
from .models import Slide

STATE_FILE = "state.json"

#: 缓存结构版本。改了 Slide 的字段含义就 +1，让旧缓存自动失效。
STATE_VERSION = 4


# ---------------------------------------------------------------- 源文件指纹

def source_fingerprint(ppt_path: Path) -> dict[str, Any]:
    """课件指纹：路径 + 大小 + 修改时间。

    不做内容哈希 —— 课件动辄几十 MB，每次跑都算一遍哈希不值得。
    大小 + mtime 足够识别「换了个文件」和「改过内容」。
    """
    p = Path(ppt_path)
    st = p.stat()
    return {
        "path": str(p.resolve()),
        "size": st.st_size,
        "mtime": round(st.st_mtime, 3),
    }


def fingerprint_changed(cached: dict[str, Any] | None, current: dict[str, Any]) -> bool:
    """缓存里的指纹和当前文件是否不一致。

    路径按「同一个文件」比（`paths.same_file`）：数据目录搬过家以后，记下的是老位置，
    逐字比会把整章缓存判成失效，重新生成讲义就要把一百多次模型调用再花一遍钱。
    """
    if not cached:
        return True
    if not paths.same_file(cached.get("path"), current.get("path") or ""):
        return True
    for key in ("size", "mtime"):
        if cached.get(key) != current.get(key):
            return True
    return False


# ---------------------------------------------------------------- 读写

class Cache:
    """一章的逐页缓存。"""

    def __init__(self, work_dir: Path, title: str = "") -> None:
        self.work_dir = Path(work_dir)
        self.path = self.work_dir / STATE_FILE
        self.title = title
        self.data: dict[str, Any] = {
            "version": STATE_VERSION,
            "title": title,
            "source": None,
            "saved_at": None,
            "stages": {},          # {"stage1_notes": {"done": True, "seconds": 1.2}, ...}
            "pages": {},           # {"1": {note, topic, note_final, used_vision, ...}}
        }

    # ------------------------------------------------------------ 载入

    def load(self, source_fingerprint: dict[str, Any] | None = None) -> bool:
        """载入缓存。返回是否成功复用了已有缓存。

        source_fingerprint 为 None 表示不做源文件校验（比如从图片目录跑）。
        """
        if not self.path.exists():
            return False
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except Exception:
            return False

        if raw.get("version") != STATE_VERSION:
            return False

        if source_fingerprint is not None and fingerprint_changed(
                raw.get("source"), source_fingerprint):
            return False

        self.data = raw
        self.data.setdefault("stages", {})
        self.data.setdefault("pages", {})
        return True

    # ------------------------------------------------------------ 保存

    def save(self) -> None:
        """原子写盘（唯一临时文件名，避免并发冲突）。"""
        import uuid

        self.work_dir.mkdir(parents=True, exist_ok=True)
        self.data["saved_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        tmp = self.path.with_name(f"{self.path.name}.{uuid.uuid4().hex[:8]}.tmp")
        try:
            tmp.write_text(
                json.dumps(self.data, ensure_ascii=False, indent=1), encoding="utf-8")
            os.replace(tmp, self.path)
        except Exception:
            tmp.unlink(missing_ok=True)
            raise

    # ------------------------------------------------------------ 页面读写

    def get_page(self, index: int) -> dict[str, Any]:
        return self.data["pages"].get(str(index), {})

    def put_page(self, slide: Slide) -> None:
        """把一页的中间产物写进缓存（内存，需调用 save() 落盘）。

        **合并而不是替换**。踩过的坑：早先这里直接 `pages[key] = {...}`，
        结果把 `attempted` / `failed_stages` 一起覆盖掉了 ——
        因为三个阶段的 finish_one 都会调 put_page，
        最后一个阶段一写，前面阶段记录的失败就全没了，
        于是每次重跑都在重试失败页。
        """
        page = self.data["pages"].setdefault(str(slide.index), {})
        page.update({
            "note": slide.note,
            "topic": slide.topic,
            "note_final": slide.note_final,
            "script": slide.script,
            "script_clean": slide.script_clean,
            "script_tts": slide.script_tts,
            "script_tts_src": slide.script_tts_src,
            "section": slide.section,
            "char_budget": slide.char_budget,
            "compressed": slide.compressed,
            "expanded": slide.expanded,
            "used_vision": slide.used_vision,
            "seconds": slide.seconds,
            "error": slide.error,
            "text_len": slide.text_len,
            "contract_issues": dict(slide.contract_issues),
        })

    def set_prompt_version(self, index: int, stage: str, version: str) -> None:
        """记下这一页的这个阶段是用哪一版提示词生成的。"""
        if not version:
            return
        page = self.data["pages"].setdefault(str(index), {})
        page.setdefault("prompt_versions", {})[stage] = version

    def stale_prompt_pages(self, current: dict[str, str]) -> dict[str, list[int]]:
        """哪些页是用**旧版提示词**生成的：阶段名 → 页码。

        只报告，不自动重做：提示词改一个字就让整章重新花钱，这个决定该由人来做。
        没有版本记录的页（提示词版本功能上线之前生成的）不算，免得第一次升级就全标成过期。
        """
        out: dict[str, list[int]] = {}
        for key, page in self.data.get("pages", {}).items():
            for stage, version in (page.get("prompt_versions") or {}).items():
                if current.get(stage) and version != current[stage]:
                    out.setdefault(stage, []).append(int(key))
        return {stage: sorted(pages) for stage, pages in out.items()}

    def mark_attempted(self, index: int, stage: str, ok: bool) -> None:
        """记录「这一页的这个阶段已经试过了」，无论成功失败。

        为什么必须记失败：失败的页产物是空的，如果只靠「产物非空」判断是否跳过，
        下次运行会把它当成没跑过而**重试一遍**。配上 401 这种不会自愈的错误，
        就是每次重跑都白烧一轮 API。

        所以「跑过但失败」要记成 attempted + ok=False，默认跳过；
        教师想重试时用 --retry-failed 显式要求。
        """
        key = str(index)
        page = self.data["pages"].setdefault(key, {})
        attempts = page.setdefault("attempted", {})
        attempts[stage] = {"ok": bool(ok), "at": time.strftime("%Y-%m-%d %H:%M:%S")}
        if not ok:
            page.setdefault("failed_stages", [])
            if stage not in page["failed_stages"]:
                page["failed_stages"].append(stage)

    def was_attempted(self, index: int, stage: str) -> bool:
        return stage in self.get_page(index).get("attempted", {})

    def failed_stages(self, index: int) -> list[str]:
        return list(self.get_page(index).get("failed_stages") or [])

    def should_skip_attempt(self, index: int, stage: str) -> bool:
        """「这个阶段的这一页已经试过且失败了」→ 跳过。

        与 `apply_to_slide` 的区别：那个看的是「有没有产物」，
        这个看的是「试过没有」。质量自检没有产物可缓存（它只是给结论），
        所以只能靠这个判断。
        """
        attempt = self.get_page(index).get("attempted", {}).get(stage)
        return bool(attempt) and not attempt.get("ok")

    def clear_failures(self) -> int:
        """清掉「跑过但失败」的记录，让这些页下次重新尝试。

        只清失败标记，不动已成功的产物 —— 这样重试失败页不会把
        其他页的成果一起丢掉。
        """
        n = 0
        for page in self.data["pages"].values():
            attempts = page.get("attempted") or {}
            bad = [k for k, v in attempts.items() if not v.get("ok")]
            for k in bad:
                attempts.pop(k, None)
            failed = page.pop("failed_stages", None)
            if failed is not None:
                n += 1
                if "stage1_notes" in failed:
                    # 初稿没做出来，后面几步都是拿 PPT 原文凑的（旧版缓存里 note 干脆就是原文）。
                    # 这些"产物非空"会让各阶段跳过这一页，所以要一起清掉，整页重做。
                    for key in ("note", "topic", "note_final", "script", "script_clean"):
                        page[key] = ""
                    page["attempted"] = {}
        return n

    def apply_to_slide(self, slide: Slide, fields: tuple[str, ...]) -> bool:
        """把缓存里的字段填回 Slide。返回是否真的填了内容。

        `fields` 决定「哪些阶段的产物算数」：
        - 跑阶段① 时用 ("note",)：已有初稿就跳过
        - 跑阶段③ 时用 ("note_final",)：已有终稿就跳过
        这样单页重跑某个阶段时，不会把后面的产物一起清掉。
        """
        cached = self.get_page(slide.index)
        if not cached:
            return False
        hit = False
        for f in fields:
            v = cached.get(f)
            if v:
                setattr(slide, f, v)
                hit = True
        if hit:
            slide.contract_issues = {k: list(v) for k, v in (cached.get("contract_issues") or {}).items()}
            slide.used_vision = bool(cached.get("used_vision", False))
            slide.seconds = float(cached.get("seconds") or 0.0)
        return hit

    # ------------------------------------------------------------ 阶段标记

    def mark_stage(self, name: str, seconds: float) -> None:
        self.data["stages"][name] = {
            "done": True,
            "seconds": round(seconds, 2),
            "at": time.strftime("%Y-%m-%d %H:%M:%S"),
        }

    def stage_done(self, name: str) -> bool:
        return bool(self.data["stages"].get(name, {}).get("done"))

    def stage_seconds(self, name: str) -> float:
        return float(self.data["stages"].get(name, {}).get("seconds") or 0.0)

    # ------------------------------------------------------------ 清理

    def clear_pages(self, indexes: set[int]) -> int:
        """丢弃指定页的全部缓存（用于 --regen-pages）。返回清掉的页数。"""
        n = 0
        for i in indexes:
            if self.data["pages"].pop(str(i), None) is not None:
                n += 1
        # 页面产物被清掉，相关阶段标记也要失效，否则会被误判为「已跑完」
        if n:
            self.data["stages"] = {}
        return n

    def summary(self) -> dict[str, Any]:
        """给 CLI 打印用。"""
        pages = self.data.get("pages", {})
        failed = [int(k) for k, p in pages.items() if p.get("failed_stages")]
        return {
            "cached_pages": len(pages),
            "with_note": sum(1 for p in pages.values() if p.get("note")),
            "with_topic": sum(1 for p in pages.values() if p.get("topic")),
            "with_final": sum(1 for p in pages.values() if p.get("note_final")),
            "with_script": sum(1 for p in pages.values() if p.get("script")),
            "failed_pages": sorted(failed),
            "stages": sorted(k for k, v in self.data.get("stages", {}).items()
                             if v.get("done")),
            "saved_at": self.data.get("saved_at"),
        }
