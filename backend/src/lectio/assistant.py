"""AI 备课共创助手：支持 `@知识点 / @课件页 / @章节 / @已有习题` 精准引用上下文。

核心能力：
1. `build_mention_catalog()`：聚合当前课程下可 `@` 引用的知识点、幻灯片页、章节与已有习题；
2. `assemble_context()`：按老师 `@` 的对象精准加载对应讲义页、知识图谱信息与已有题目参考，透明返回引用来源；
3. `build_chat_messages()`：构造高自由度的教学备课流式对话消息（支持追问、拓展、案例设计、深度解析）；
4. `generate_exercise_drafts()`：把老师的自然语言要求（如「@某知识点 生成一些面向研究生的更难题目」）
   结合 `@` 上下文直接交给现有 `exercises.generate()` 质检护栏链路，生成结构化草稿题，供一键入库。
"""

from __future__ import annotations

import copy
import json
import re
import time
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Sequence

from . import exercises as _exercises
from . import export as _export
from . import knowledge as _knowledge
from . import providers as _providers
from . import store as _store
from .llm import BudgetExceeded, LLMClient

MAX_MENTIONS = 200
MAX_CONTEXT_CHARS = 24000
MAX_EXISTING_PER_POINT = 6
MAX_QUESTIONS_IN_CATALOG = 80
MAX_ASSISTANT_EXERCISE_TOTAL = 20
MAX_REWRITE_PAGES = 8
TEMPLATES_SETTING_KEY = "assistant_prompt_templates"
MAX_CUSTOM_TEMPLATES = 60

_CN_NUM = {
    "一": 1, "二": 2, "两": 2, "三": 3, "四": 4,
    "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10,
}

_GRADUATE_HINT_RE = re.compile(
    r"研究生|硕士|博士|硕博|考研|高阶|拔高|更难|难题|深度|原理推导|公式推导|理论推导|压轴|开放|综合分析|前沿|论文|竞赛"
)
_PRACTICAL_HINT_RE = re.compile(
    r"接地气|实用|实际应用|生活|职场|工程|实操|场景|实战|业务|案例"
)
_EXERCISE_INTENT_RE = re.compile(
    r"(?:出|生成|设计|拟|命制|来|给(?:我)?(?:来|出|做)?|整理|编写)\s*(?:一些|几道|若干|\d+|[一二两三四五六七八九十]+)?\s*"
    r"(?:道|个|套|份)?[^，。！？\n]{0,16}(?:题目?|习题|考题|试题|练习|测试题|考研题|思考题|选择题|单选题|多选题|判断题|填空题|简答题)"
    r"|(?:单选题|多选题|判断题|填空题|简答题)\s*(?:各)?\s*(?:\d+|[一二两三四五六七八九十]+)"
)


def _clean_chapter_label(name: str) -> str:
    return re.sub(r"\.(pptx?|pdf)$", "", str(name or "").strip(), flags=re.IGNORECASE)


def _short(text: str, limit: int) -> str:
    s = re.sub(r"\s+", " ", str(text or "")).strip()
    return s if len(s) <= limit else s[: limit - 1] + "…"


def _format_pages_brief(pages: Sequence[int]) -> str:
    nums = sorted({int(p) for p in pages if int(p) > 0})
    if not nums:
        return ""
    ranges: list[str] = []
    start = prev = nums[0]
    for n in nums[1:]:
        if n == prev + 1:
            prev = n
        else:
            ranges.append(f"{start}" if start == prev else f"{start}-{prev}")
            start = prev = n
    ranges.append(f"{start}" if start == prev else f"{start}-{prev}")
    return f"第 {','.join(ranges)} 页"


def _read_report_pages(directory: Path) -> dict[int, dict[str, Any]]:
    """读取章节 report.json 或 pages.json 的逐页基础信息（topic、section、raw_text）。"""
    out: dict[int, dict[str, Any]] = {}
    for fname in ("report.json", "pages.json"):
        p = directory / fname
        if not p.is_file():
            continue
        try:
            raw = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        rows = raw.get("pages") if isinstance(raw, dict) else None
        if not isinstance(rows, list):
            continue
        for row in rows:
            if not isinstance(row, dict):
                continue
            try:
                idx = int(row.get("index") or row.get("page") or 0)
            except (TypeError, ValueError):
                continue
            if idx <= 0:
                continue
            cur = out.setdefault(idx, {"index": idx, "topic": "", "section": "", "raw_text": ""})
            if not cur["topic"]:
                cur["topic"] = str(row.get("topic") or "").strip()
            if not cur["section"]:
                cur["section"] = str(row.get("section") or "").strip()
            if not cur["raw_text"]:
                cur["raw_text"] = str(row.get("raw_text") or "").strip()
        if out:
            break
    return out


def _chapter_note_map(directory: Path) -> dict[int, str]:
    """返回 `{page_index: text}`，优先读口播讲稿 `讲稿/page_NNN.md`，缺失页回退讲义与课件文字层。"""
    out = _chapter_script_map(directory)
    _, note_pages = _export.collect(directory, "notes")
    for p in note_pages:
        idx = int(p.index)
        txt = (getattr(p, "text", "") or "").strip()
        if idx not in out and txt:
            out[idx] = txt
    report_pages = _read_report_pages(directory)
    for idx, info in report_pages.items():
        if idx not in out and info.get("raw_text"):
            out[idx] = info["raw_text"]
    return out


def _chapter_script_map(directory: Path) -> dict[int, str]:
    _, script_pages = _export.collect(directory, "script")
    out: dict[int, str] = {}
    for p in script_pages:
        txt = (getattr(p, "text", "") or "").strip()
        if txt:
            out[int(p.index)] = txt
    return out


# ---------------------------------------------------------------- @ 引用索引


def build_mention_catalog(
    chapter_dirs: Sequence[tuple[str, Path]],
    active_chapter_id: str = "",
) -> dict[str, Any]:
    """汇总当前课程（及当前章节优先）所有可 `@` 的实体索引。"""
    ordered = list(chapter_dirs)
    if active_chapter_id:
        ordered.sort(key=lambda pair: (0 if pair[0] == active_chapter_id else 1))

    points: list[dict[str, Any]] = []
    pages: list[dict[str, Any]] = []
    chapters: list[dict[str, Any]] = []
    questions: list[dict[str, Any]] = []

    focus_chapter_id = active_chapter_id or (ordered[0][0] if ordered else "")

    for cid, cdir in ordered:
        ch_label = _clean_chapter_label(cid)
        kdata = _knowledge.load(cdir)
        ex_data = _exercises.load(cdir)
        ex_qs = ex_data.get("questions") or []
        catalog = _exercises.point_catalog(kdata)
        resolved_qs = _exercises.with_graph_points(ex_qs, catalog) if ex_qs else []

        # 统计每个知识点的已有题量
        kp_q_counts: dict[str, int] = {}
        for q in resolved_qs:
            gp = q.get("graph_points") or []
            titles = {str(p.get("title") or "").strip() for p in gp if isinstance(p, dict)}
            if not titles:
                titles = {str(t).strip() for t in (q.get("knowledge_points") or []) if str(t).strip()}
            for t in titles:
                if t:
                    kp_q_counts[t] = kp_q_counts.get(t, 0) + 1

        kp_count = 0
        for si, sec in enumerate(kdata.get("sections") or []):
            sec_num = str(sec.get("number") or "").strip()
            sec_title = str(sec.get("title") or "").strip()
            sec_label = f"{sec_num} {sec_title}".strip() if sec_num and sec_num not in sec_title else (sec_title or sec_num)
            for pi, pt in enumerate(sec.get("points") or []):
                title = str(pt.get("title") or "").strip()
                if not title:
                    continue
                kp_count += 1
                pt_pages = sorted({int(p) for p in (pt.get("pages") or []) if int(p) > 0})
                qcnt = kp_q_counts.get(title, 0)
                sub_parts = [ch_label]
                if sec_label and sec_label != _knowledge.WHOLE_CHAPTER:
                    sub_parts.append(sec_label)
                p_str = _format_pages_brief(pt_pages)
                if p_str:
                    sub_parts.append(p_str)
                if qcnt:
                    sub_parts.append(f"{qcnt} 题")
                points.append({
                    "id": f"point:{cid}:{si}:{pi}",
                    "kind": "point",
                    "label": title,
                    "sub": " · ".join(sub_parts),
                    "chapterId": cid,
                    "chapterTitle": ch_label,
                    "section": sec_label,
                    "title": title,
                    "brief": str(pt.get("brief") or "").strip(),
                    "tags": list(pt.get("tags") or []),
                    "pages": pt_pages,
                    "questionCount": qcnt,
                })

        note_map = _chapter_note_map(cdir)
        report_pages = _read_report_pages(cdir)
        all_pnos = sorted(set(note_map.keys()) | set(report_pages.keys()))

        chapters.append({
            "id": f"chapter:{cid}",
            "kind": "chapter",
            "label": ch_label,
            "sub": f"{len(all_pnos)} 页 · {kp_count} 个知识点 · {len(ex_qs)} 题",
            "chapterId": cid,
            "chapterTitle": ch_label,
            "pageCount": len(all_pnos),
            "pointCount": kp_count,
            "questionCount": len(ex_qs),
        })

        # 幻灯片页仅列出当前焦点章节，避免多章课程上千页刷屏；跨章优先通过 @知识点 / @章节 引用
        if cid == focus_chapter_id:
            for pno in all_pnos:
                info = report_pages.get(pno) or {}
                topic = info.get("topic") or _short(note_map.get(pno, ""), 28)
                sec_name = info.get("section") or ""
                lbl = f"第 {pno} 页" + (f" · {_short(topic, 26)}" if topic else "")
                sub = " · ".join(x for x in (ch_label, sec_name if sec_name != "未编号" else "") if x)
                pages.append({
                    "id": f"page:{cid}:{pno}",
                    "kind": "page",
                    "label": lbl,
                    "sub": sub,
                    "chapterId": cid,
                    "chapterTitle": ch_label,
                    "page": pno,
                    "topic": topic,
                })

        # 已有习题：当前章最多 60 题，其余章补充至上限 80 题
        cap = 60 if cid == focus_chapter_id else max(0, MAX_QUESTIONS_IN_CATALOG - len(questions))
        for q in resolved_qs[:cap]:
            qid = str(q.get("id") or "").strip()
            stem = str(q.get("question") or "").strip()
            if not qid or not stem:
                continue
            qtype = str(q.get("type") or "single")
            tlabel = _exercises.TYPE_LABELS.get(qtype, qtype)
            qpage = int(q.get("page") or 0)
            sub_parts = [ch_label, tlabel]
            if qpage:
                sub_parts.append(f"第 {qpage} 页")
            if q.get("difficulty"):
                sub_parts.append(f"难度:{q['difficulty']}")
            questions.append({
                "id": f"question:{cid}:{qid}",
                "kind": "question",
                "label": _short(f"[{tlabel}] {stem}", 44),
                "sub": " · ".join(sub_parts),
                "chapterId": cid,
                "chapterTitle": ch_label,
                "qid": qid,
                "qtype": qtype,
                "page": qpage,
            })

    return {
        "activeChapterId": focus_chapter_id,
        "points": points,
        "pages": pages,
        "chapters": chapters,
        "questions": questions[:MAX_QUESTIONS_IN_CATALOG],
    }


# ---------------------------------------------------------------- 精准上下文拼装


def _match_point_in_knowledge(kdata: dict[str, Any], title: str, section: str = "") -> dict[str, Any] | None:
    target_key = _exercises._kp_norm_key(title)
    sec_norm = (section or "").strip()
    best: dict[str, Any] | None = None
    for sec in kdata.get("sections") or []:
        sec_num = str(sec.get("number") or "").strip()
        sec_title = str(sec.get("title") or "").strip()
        sec_label = f"{sec_num} {sec_title}".strip() if sec_num and sec_num not in sec_title else (sec_title or sec_num)
        for pt in sec.get("points") or []:
            pt_title = str(pt.get("title") or "").strip()
            if not pt_title:
                continue
            if pt_title == title or (target_key and _exercises._kp_norm_key(pt_title) == target_key):
                cand = {
                    "title": pt_title,
                    "section": sec_label,
                    "brief": str(pt.get("brief") or "").strip(),
                    "tags": list(pt.get("tags") or []),
                    "goal": str(pt.get("goal") or "").strip(),
                    "pages": sorted({int(p) for p in (pt.get("pages") or []) if int(p) > 0}),
                }
                if sec_norm and sec_norm in sec_label:
                    return cand
                best = best or cand
    return best


def assemble_context(
    mentions: Sequence[dict[str, Any]],
    chapter_map: dict[str, Path],
    *,
    active_chapter_id: str = "",
    max_chars: int = MAX_CONTEXT_CHARS,
) -> dict[str, Any]:
    """将用户 `@` 的对象解析为精准、去重且预算可控的模型上下文。"""
    cleaned_mentions: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for raw in (mentions or ())[:MAX_MENTIONS]:
        if not isinstance(raw, dict):
            continue
        kind = str(raw.get("kind") or "").strip().lower()
        if kind not in ("point", "page", "chapter", "question"):
            continue
        mid = str(raw.get("id") or f"{kind}:{raw.get('chapterId','')}:{raw.get('title') or raw.get('page') or raw.get('qid','')}")
        if mid in seen_ids:
            continue
        seen_ids.add(mid)
        cleaned_mentions.append(raw)

    k_cache: dict[str, dict[str, Any]] = {}
    note_cache: dict[str, dict[int, str]] = {}
    script_cache: dict[str, dict[int, str]] = {}
    ex_cache: dict[str, list[dict[str, Any]]] = {}

    def get_k(cid: str) -> dict[str, Any]:
        if cid not in k_cache:
            k_cache[cid] = _knowledge.load(chapter_map[cid])
        return k_cache[cid]

    def get_notes(cid: str) -> dict[int, str]:
        if cid not in note_cache:
            note_cache[cid] = _chapter_note_map(chapter_map[cid])
        return note_cache[cid]

    def get_scripts(cid: str) -> dict[int, str]:
        if cid not in script_cache:
            script_cache[cid] = _chapter_script_map(chapter_map[cid])
        return script_cache[cid]

    def get_ex(cid: str) -> list[dict[str, Any]]:
        if cid not in ex_cache:
            qs = _exercises.load(chapter_map[cid]).get("questions") or []
            cat = _exercises.point_catalog(get_k(cid))
            ex_cache[cid] = _exercises.with_graph_points(qs, cat) if qs else []
        return ex_cache[cid]

    sources: list[dict[str, Any]] = []
    point_blocks: list[str] = []
    chapter_blocks: list[str] = []
    question_blocks: list[str] = []
    existing_ref_lines: list[str] = []
    existing_seen: set[str] = set()

    # 按章节收集需要注入讲义全文的页码
    wanted_pages: dict[str, list[int]] = {}
    # 按章节记录目标知识点名（供出题模式自动挂标与聚焦）
    chapter_focus_points: dict[str, list[str]] = {}
    primary_chapter_id = ""

    def add_pages(cid: str, pnos: Sequence[int]) -> None:
        bucket = wanted_pages.setdefault(cid, [])
        for n in pnos:
            if n > 0 and n not in bucket:
                bucket.append(n)

    for m in cleaned_mentions:
        kind = str(m.get("kind") or "").lower()
        cid = str(m.get("chapterId") or active_chapter_id or "").strip()
        if cid not in chapter_map:
            continue
        if not primary_chapter_id:
            primary_chapter_id = cid
        ch_label = _clean_chapter_label(cid)

        if kind == "point":
            raw_title = str(m.get("title") or m.get("label") or "").strip()
            raw_sec = str(m.get("section") or "").strip()
            if not raw_title:
                continue
            matched = _match_point_in_knowledge(get_k(cid), raw_title, raw_sec)
            title = matched["title"] if matched else raw_title
            sec = matched["section"] if matched else raw_sec
            brief = matched["brief"] if matched else str(m.get("brief") or "").strip()
            tags = matched["tags"] if matched else []
            goal = matched["goal"] if matched else ""
            pnos = matched["pages"] if matched else [int(x) for x in (m.get("pages") or []) if int(x) > 0]

            chapter_focus_points.setdefault(cid, [])
            if title not in chapter_focus_points[cid]:
                chapter_focus_points[cid].append(title)
            add_pages(cid, pnos)

            meta_bits = [f"所属章节：{ch_label}"]
            if sec:
                meta_bits.append(f"所属节：{sec}")
            if tags:
                meta_bits.append(f"标签：{'/'.join(tags)}")
            if pnos:
                meta_bits.append(f"对应页码：{_format_pages_brief(pnos)}")
            lines = [f"- 知识点「{title}」（{'；'.join(meta_bits)}）"]
            if brief:
                lines.append(f"  简介：{brief}")
            if goal:
                lines.append(f"  教学目标：{goal}")
            point_blocks.append("\n".join(lines))

            # 附带该知识点已有题库题干，帮模型避免重复并把握难度基线
            added_ref = 0
            for q in get_ex(cid):
                gp_titles = {str(x.get("title") or "") for x in (q.get("graph_points") or []) if isinstance(x, dict)}
                kp_titles = {str(x) for x in (q.get("knowledge_points") or [])}
                if title in gp_titles or title in kp_titles or (pnos and int(q.get("page") or 0) in pnos):
                    stem = str(q.get("question") or "").strip()
                    if stem and stem not in existing_seen:
                        existing_seen.add(stem)
                        tlabel = _exercises.TYPE_LABELS.get(str(q.get("type") or ""), "题")
                        diff = f"/{q['difficulty']}" if q.get("difficulty") else ""
                        existing_ref_lines.append(f"- [{tlabel}{diff}｜{title}] {_short(stem, 90)}")
                        added_ref += 1
                        if added_ref >= MAX_EXISTING_PER_POINT:
                            break

            sources.append({
                "kind": "point",
                "label": title,
                "chapterId": cid,
                "pages": pnos,
            })

        elif kind == "page":
            try:
                pno = int(m.get("page") or 0)
            except (TypeError, ValueError):
                continue
            if pno <= 0:
                continue
            add_pages(cid, [pno])
            sources.append({
                "kind": "page",
                "label": f"{ch_label} · 第 {pno} 页",
                "chapterId": cid,
                "pages": [pno],
            })

        elif kind == "chapter":
            kdata = get_k(cid)
            outline_lines = [f"### 章节：{ch_label}"]
            sec_list = kdata.get("sections") or []
            if sec_list:
                for sec in sec_list:
                    sname = " ".join(x for x in (str(sec.get("number") or "").strip(), str(sec.get("title") or "").strip()) if x)
                    pts = [str(p.get("title") or "").strip() for p in (sec.get("points") or []) if str(p.get("title") or "").strip()]
                    if pts:
                        outline_lines.append(f"- {sname or '本章'}：{'、'.join(pts)}")
                    elif sname:
                        outline_lines.append(f"- {sname}")
            else:
                notes = get_notes(cid)
                for pno in sorted(notes.keys())[:25]:
                    outline_lines.append(f"- 第 {pno} 页：{_short(notes[pno], 60)}")
            chapter_blocks.append("\n".join(outline_lines))
            # 如果只 @ 了整章（供出题兜底），取全部内容页作为候选
            if not wanted_pages.get(cid):
                add_pages(cid, sorted(get_notes(cid).keys()))
            sources.append({
                "kind": "chapter",
                "label": ch_label,
                "chapterId": cid,
                "pages": [],
            })

        elif kind == "question":
            qid = str(m.get("qid") or "").strip()
            q = next((x for x in get_ex(cid) if str(x.get("id") or "") == qid), None)
            if not q:
                continue
            qtype = str(q.get("type") or "single")
            tlabel = _exercises.TYPE_LABELS.get(qtype, qtype)
            q_lines = [
                f"- 原题（{ch_label} · {tlabel} · 难度：{q.get('difficulty') or '未标注'}）：{q.get('question') or ''}",
            ]
            opts = q.get("options") if isinstance(q.get("options"), dict) else {}
            if opts:
                q_lines.append("  选项：" + " | ".join(f"{k.upper()}.{v}" for k, v in opts.items() if v))
            q_lines.append(f"  答案：{_exercises.answer_text(q)}")
            if q.get("explanation"):
                q_lines.append(f"  解析：{q['explanation']}")
            question_blocks.append("\n".join(q_lines))
            qpage = int(q.get("page") or 0)
            if qpage > 0:
                add_pages(cid, [qpage])
            for pt_name in (q.get("knowledge_points") or []):
                pt_s = str(pt_name or "").strip()
                if pt_s:
                    chapter_focus_points.setdefault(cid, [])
                    if pt_s not in chapter_focus_points[cid]:
                        chapter_focus_points[cid].append(pt_s)
            sources.append({
                "kind": "question",
                "label": _short(f"[{tlabel}] {q.get('question') or ''}", 28),
                "chapterId": cid,
                "pages": [qpage] if qpage > 0 else [],
            })

    # 若用户未 @ 任何对象但处于某章上下文，自动补入当前章的知识结构概览作为温和背景
    if not cleaned_mentions and active_chapter_id and active_chapter_id in chapter_map:
        primary_chapter_id = active_chapter_id
        ch_label = _clean_chapter_label(active_chapter_id)
        kdata = get_k(active_chapter_id)
        bg_lines = [f"### 当前所在章节概览：{ch_label}"]
        for sec in (kdata.get("sections") or [])[:15]:
            sname = " ".join(x for x in (str(sec.get("number") or "").strip(), str(sec.get("title") or "").strip()) if x)
            pts = [str(p.get("title") or "").strip() for p in (sec.get("points") or []) if str(p.get("title") or "").strip()]
            if pts:
                bg_lines.append(f"- {sname or '本章'}：{'、'.join(pts)}")
        if len(bg_lines) > 1:
            chapter_blocks.append("\n".join(bg_lines))
            sources.append({
                "kind": "chapter",
                "label": f"{ch_label}（当前章背景）",
                "chapterId": active_chapter_id,
                "pages": [],
            })

    # 拼装讲义页正文（按总预算控制长度，单页被截断时均匀压缩）
    sections_out: list[str] = []
    if point_blocks:
        sections_out.append("【引用的知识点】\n" + "\n".join(point_blocks))
    if question_blocks:
        sections_out.append("【引用的已有习题】\n" + "\n".join(question_blocks))
    if chapter_blocks:
        sections_out.append("【引用的章节知识结构】\n" + "\n".join(chapter_blocks))

    used_chars = sum(len(s) for s in sections_out)
    notes_budget = max(4000, max_chars - used_chars - 2000)

    # 仅针对明确 @ 了知识点 / 页码 / 习题的章节注入逐页讲义全文；纯 @章节 时避免整章 100 页塞爆对话上下文
    explicit_page_chapters = {
        str(m.get("chapterId") or active_chapter_id or "").strip()
        for m in cleaned_mentions
        if str(m.get("kind") or "").lower() in ("point", "page", "question")
    }
    note_entries: list[tuple[str, int, str]] = []
    for cid, pnos in wanted_pages.items():
        if cid not in chapter_map:
            continue
        if cid not in explicit_page_chapters:
            continue
        nmap = get_notes(cid)
        smap = get_scripts(cid)
        for pno in sorted(pnos):
            txt = nmap.get(pno, "")
            if not txt:
                continue
            # 若明确 @ 某单页且有讲稿，简附讲稿以方便老师针对口播提问
            extra = ""
            if any(
                str(m.get("kind") or "").lower() == "page"
                and str(m.get("chapterId") or active_chapter_id) == cid
                and int(m.get("page") or 0) == pno
                for m in cleaned_mentions
            ):
                sc = smap.get(pno, "")
                if sc:
                    extra = f"\n[本页口播讲稿] {_short(sc, 600)}"
            note_entries.append((cid, pno, txt + extra))

    if note_entries:
        per_page_limit = max(450, notes_budget // len(note_entries))
        page_lines: list[str] = []
        for cid, pno, txt in note_entries:
            ch_label = _clean_chapter_label(cid)
            snippet = txt if len(txt) <= per_page_limit else txt[: per_page_limit - 1] + "…"
            page_lines.append(f"【{ch_label} · 第 {pno} 页】\n{snippet}")
        sections_out.append("【引用的课件与讲义内容】\n" + "\n\n".join(page_lines))

    if existing_ref_lines:
        sections_out.append(
            "【该知识点下题库已有题目（请避免重复；若老师要求出更难的题，请明显高于以下基线）】\n"
            + "\n".join(existing_ref_lines[:15])
        )

    # 供出题模式使用的结构化作用域
    if not primary_chapter_id:
        primary_chapter_id = active_chapter_id if active_chapter_id in chapter_map else next(iter(chapter_map.keys()), "")

    exercise_pages: list[Any] = []
    seen_ex_page_key: set[tuple[str, int]] = set()
    # 合并主章及跨章讲义页（确保 page.index 唯一且保留主章真实页码）
    if primary_chapter_id and primary_chapter_id in chapter_map:
        primary_notes = get_notes(primary_chapter_id)
        pnos = sorted(wanted_pages.get(primary_chapter_id) or [])
        if not pnos:
            pnos = sorted(primary_notes.keys())
        for pno in pnos:
            txt = primary_notes.get(pno, "")
            if txt:
                seen_ex_page_key.add((primary_chapter_id, pno))
                exercise_pages.append(SimpleNamespace(index=pno, text=txt))

    # 跨章 @ 知识点时，把外章参考讲义附加到主章首页上下文中（不破坏主章页码映射）
    cross_chapter_notes: list[str] = []
    for cid, pnos in wanted_pages.items():
        if cid == primary_chapter_id or cid not in chapter_map:
            continue
        nmap = get_notes(cid)
        ch_label = _clean_chapter_label(cid)
        for pno in sorted(pnos):
            if (cid, pno) in seen_ex_page_key:
                continue
            txt = nmap.get(pno, "")
            if txt:
                cross_chapter_notes.append(f"（跨章参考：{ch_label} 第 {pno} 页）\n{txt[:1200]}")

    if cross_chapter_notes:
        extra_block = "\n\n".join(cross_chapter_notes[:6])
        if exercise_pages:
            first = exercise_pages[0]
            exercise_pages[0] = SimpleNamespace(
                index=first.index,
                text=(first.text or "") + "\n\n【跨章联动参考讲义】\n" + extra_block,
            )
        else:
            exercise_pages.append(SimpleNamespace(index=1, text=extra_block))

    return {
        "contextText": "\n\n".join(sections_out),
        "sources": sources,
        "primaryChapterId": primary_chapter_id,
        "focusPoints": chapter_focus_points.get(primary_chapter_id, []),
        "allFocusPoints": [
            pt for pts in chapter_focus_points.values() for pt in pts
        ],
        "exercisePages": exercise_pages,
        "existingRefLines": existing_ref_lines,
        "questionBlocks": question_blocks,
    }


# ---------------------------------------------------------------- 意图与题量解析


def looks_like_exercise_request(prompt: str) -> bool:
    return bool(_EXERCISE_INTENT_RE.search(prompt or ""))


def _parse_cn_or_int(raw: str) -> int:
    s = (raw or "").strip()
    if s.isdigit():
        return int(s)
    return _CN_NUM.get(s, 0)


def parse_requested_exercise_counts(
    prompt: str,
    explicit_counts: dict[str, Any] | None = None,
) -> dict[str, int]:
    """从显式配额或老师自然语言指令中推断各题型题量（总上限 20 道）。"""
    counts = {k: 0 for k in _exercises.TYPE_LABELS}
    if isinstance(explicit_counts, dict):
        for k in counts:
            try:
                counts[k] = max(0, min(10, int(explicit_counts.get(k) or 0)))
            except (TypeError, ValueError):
                counts[k] = 0
        if sum(counts.values()) > 0:
            return _cap_counts(counts)

    text = str(prompt or "")
    is_hard = bool(_GRADUATE_HINT_RE.search(text))

    type_patterns = {
        "single": r"单选(?:题)?",
        "multiple": r"多选(?:题)?",
        "judge": r"判断(?:题)?",
        "blank": r"填空(?:题)?",
        "short": r"(?:简答|论述|分析|计算|证明|综合|开放)(?:题)?",
    }
    num_pat = r"(\d+|[一二两三四五六七八九十])"
    for kind, tpat in type_patterns.items():
        # 如「3道简答」「两道多选题」
        for m in re.finditer(rf"{num_pat}\s*(?:道|个|题)?\s*{tpat}", text):
            n = _parse_cn_or_int(m.group(1))
            if n > 0:
                counts[kind] = max(counts[kind], min(10, n))
        # 如「简答题 3 道」「多选2」
        for m in re.finditer(rf"{tpat}\s*(?:各)?\s*{num_pat}\s*(?:道|个|题)?", text):
            n = _parse_cn_or_int(m.group(1))
            if n > 0:
                counts[kind] = max(counts[kind], min(10, n))

    if sum(counts.values()) > 0:
        return _cap_counts(counts)

    # 识别提到题型但未写数字（如「出几道简答题和多选题」）
    mentioned_types = [k for k, tpat in type_patterns.items() if re.search(tpat, text)]

    # 识别总题数（如「帮我生成 5 道更难的题目」）
    total = 0
    m_total = re.search(rf"{num_pat}\s*(?:道|个)[^，。！？\n]{{0,12}}题", text)
    if m_total:
        total = max(1, min(MAX_ASSISTANT_EXERCISE_TOTAL, _parse_cn_or_int(m_total.group(1))))

    if mentioned_types:
        target = total or min(6, len(mentioned_types) * 2)
        base, rem = divmod(target, len(mentioned_types))
        for idx, k in enumerate(mentioned_types):
            counts[k] = max(1, base + (1 if idx < rem else 0)) if target >= len(mentioned_types) else (1 if idx < target else 0)
        return _cap_counts(counts)

    if total > 0:
        if is_hard:
            # 研究生/难题默认偏重多选与简答推导
            short_n = max(1, round(total * 0.4))
            mult_n = max(1, round(total * 0.3)) if total >= 3 else 0
            single_n = max(0, total - short_n - mult_n)
            return _cap_counts({"single": single_n, "multiple": mult_n, "judge": 0, "blank": 0, "short": short_n})
        single_n = max(1, round(total * 0.4))
        mult_n = round(total * 0.2) if total >= 4 else 0
        short_n = max(1, round(total * 0.2)) if total >= 3 else 0
        judge_n = max(0, total - single_n - mult_n - short_n)
        return _cap_counts({"single": single_n, "multiple": mult_n, "judge": judge_n, "blank": 0, "short": short_n})

    # 未指定数字与题型（例如「生成一些跟这个知识点相关的更难的题目，主要面向研究生」）
    if is_hard:
        return {"single": 2, "multiple": 2, "judge": 0, "blank": 0, "short": 2}
    return {"single": 2, "multiple": 1, "judge": 1, "blank": 0, "short": 1}


def _cap_counts(counts: dict[str, int]) -> dict[str, int]:
    out = {k: max(0, int(counts.get(k) or 0)) for k in _exercises.TYPE_LABELS}
    total = sum(out.values())
    if total <= MAX_ASSISTANT_EXERCISE_TOTAL:
        return out
    scale = MAX_ASSISTANT_EXERCISE_TOTAL / total
    scaled = {k: int(v * scale) for k, v in out.items()}
    rem = MAX_ASSISTANT_EXERCISE_TOTAL - sum(scaled.values())
    for k in sorted(out.keys(), key=lambda key: out[key], reverse=True):
        if rem <= 0:
            break
        if out[k] > 0:
            scaled[k] += 1
            rem -= 1
    return scaled


# ---------------------------------------------------------------- 对话 & 结构化出题


CHAT_SYSTEM_PROMPT = """你是一位资深的高校课程教学共创助手（内置于 Lectio 备课工作台），协助教师围绕课程知识图谱、课件讲义与题库进行高自由度备课。

工作原则：
1. **严格基于并充分利用老师 `@` 引用的上下文**：优先围绕老师引用的知识点、课件讲义与已有题目展开回答；当老师明确要求面向更高层次（如研究生、科研前沿、工程实战）做延伸或拔高时，以课件核心概念为锚点做严谨、有深度的学术或工程拓展。
2. **表达精简干脆、正面直述**：杜绝 AI 套话、防御性打补丁（「并不是说…而是…」「这里有一点要特别说清楚」「说白了/换句话说」）和空泛总结升华；分点清晰，直接给老师能上讲台或进教案的干货。
3. **透明诚实**：若老师追问的内容在当前引用的讲义页里未展开，坦诚说明是基于学科专业知识进行的拓展建议。
4. 输出规范的 Markdown，数学公式使用清晰可读的表达。"""


def build_chat_messages(
    prompt: str,
    context_text: str,
    *,
    history: Sequence[dict[str, Any]] = (),
    course_name: str = "",
) -> list[dict[str, Any]]:
    sys_content = CHAT_SYSTEM_PROMPT
    if course_name:
        sys_content += f"\n\n当前课程：{course_name}"
    messages: list[dict[str, Any]] = [{"role": "system", "content": sys_content}]

    # 带入最近最多 6 条纯对话历史，保持上下文连贯且不撑爆 Token
    for item in list(history or [])[-6:]:
        role = str(item.get("role") or "")
        text = str(item.get("content") or "").strip()
        if role in ("user", "assistant") and text:
            messages.append({"role": role, "content": text[:1800]})

    user_parts: list[str] = []
    if (context_text or "").strip():
        user_parts.append(f"以下是本次通过 `@` 引用的课程参考上下文：\n\n{context_text.strip()}")
    user_parts.append(f"【教师指令】\n{str(prompt or '').strip()}")
    messages.append({"role": "user", "content": "\n\n---\n\n".join(user_parts)})
    return messages


def generate_exercise_drafts(
    client: LLMClient,
    model: str,
    prompt: str,
    assembled: dict[str, Any],
    chapter_map: dict[str, Path],
    *,
    style_preset: str | None = None,
    custom_prompt: str | None = None,
    explicit_counts: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """按 `@` 上下文 + 教师自然语言要求生成结构化草稿题（复用全部题库质检护栏，暂不写盘）。"""
    primary_cid = str(assembled.get("primaryChapterId") or "")
    if not primary_cid or primary_cid not in chapter_map:
        raise RuntimeError("请先在当前课程中至少完成一章讲义生成，或通过 @ 指定知识点/章节")

    ex_pages = list(assembled.get("exercisePages") or [])
    if not ex_pages:
        raise RuntimeError("所引用的知识点或章节还没有可用讲义内容")

    primary_dir = chapter_map[primary_cid]
    kdata = _knowledge.load(primary_dir)
    existing_data = _exercises.load(primary_dir)
    existing_qs = existing_data.get("questions") or []

    counts = parse_requested_exercise_counts(prompt, explicit_counts)
    if sum(counts.values()) <= 0:
        raise RuntimeError("请至少请求生成 1 道题")

    # 若未显式指定预设，根据老师自然语言里的关键词智能补强预设，同时尊重已保存默认风格
    inferred_preset = style_preset
    if inferred_preset is None:
        if _GRADUATE_HINT_RE.search(prompt or ""):
            inferred_preset = "graduate"
        elif _PRACTICAL_HINT_RE.search(prompt or ""):
            inferred_preset = "practical"

    style_block = _providers.exercise_style_block(preset=inferred_preset, custom_prompt=custom_prompt)
    req_parts: list[str] = []
    if style_block:
        req_parts.append(style_block)
    req_parts.append(f"老师本次具体要求：{str(prompt or '').strip()}")

    focus_points = list(assembled.get("allFocusPoints") or [])
    if focus_points:
        req_parts.append(
            f"本次命题必须紧密围绕老师 @ 指定的知识点展开：{'、'.join(focus_points)}。"
        )
    if assembled.get("questionBlocks"):
        req_parts.append(
            "老师同时引用了以下参考原题，请据此按指令改编、拔高或衍生新题（禁止照抄原题）：\n"
            + "\n".join(assembled["questionBlocks"])
        )
    if assembled.get("existingRefLines") and _GRADUATE_HINT_RE.search(prompt or ""):
        req_parts.append(
            "该知识点题库中已有常规难度题目，请确保本次新题在思维深度、综合度或理论推导上明显高于常规基础题。"
        )

    # 若主章有知识点过滤，聚焦到对应知识点清单，同时保留完整知识点以备跨点挂标
    target_kdata = kdata
    primary_focus = list(assembled.get("focusPoints") or [])
    if primary_focus and kdata.get("sections"):
        wanted_set = set(primary_focus)
        filtered_secs: list[dict[str, Any]] = []
        for sec in kdata.get("sections") or []:
            pts = [p for p in (sec.get("points") or []) if str(p.get("title") or "").strip() in wanted_set]
            if pts:
                filtered_secs.append({**sec, "points": pts})
        if filtered_secs:
            target_kdata = {**kdata, "sections": filtered_secs}

    result = _exercises.generate(
        client,
        model,
        ex_pages,
        counts,
        existing=existing_qs,
        knowledge=target_kdata,
        custom_prompt="\n".join(req_parts),
    )

    ch_label = _clean_chapter_label(primary_cid)
    drafts: list[dict[str, Any]] = []
    for q in result.get("questions") or []:
        # 确保 @ 指定的知识点一定挂在题目标签上
        kps = list(q.get("knowledge_points") or [])
        if primary_focus and not any(kp in primary_focus for kp in kps):
            kps = [*primary_focus[:2], *kps][: _exercises.MAX_LINKED_POINTS]
        drafts.append({
            **q,
            "knowledge_points": kps,
            "draftId": uuid.uuid4().hex[:10],
            "chapterId": primary_cid,
            "chapterTitle": ch_label,
            "imported": False,
        })

    return {
        "questions": drafts,
        "notes": result.get("notes") or [],
        "counts": counts,
        "targetChapterId": primary_cid,
        "targetChapterTitle": ch_label,
        "sources": assembled.get("sources") or [],
    }


# ---------------------------------------------------------------- 改写讲稿 / 讲义（逐页预览与落盘）

_FENCE_RE = re.compile(r"^```[a-zA-Z0-9_-]*\s*|\s*```$")
_PAUSE_TAG_RE = re.compile(r"\[停顿\]")

REWRITE_SCRIPT_SYSTEM_PROMPT = """你是一位资深的高校课程口播讲稿精修编辑。老师会提供若干页课件的当前讲义、现有口播讲稿以及具体的修改要求，请你逐页改写为**可直接上讲台朗读或 TTS 配音的完整口播讲稿正文**。

必须严格遵守：
1. **写给耳朵听的纯粹口播正文**：自然顺口、直接正面展开讲解。严禁输出教学建议大纲（「本页建议先讲…」「可以追问学生…」）、Markdown 标题/粗体/项目符号（`#`、`**`、`- `、`1. `、`>`）、舞台提示或 `[停顿]` 标签。
2. **杜绝防御性词与水话套话**：禁用「并不是说…而是…」「这里有一点要特别说清楚」「这里容易弄混」「说白了」「换句话说」「由此可见」「综上所述」等拖沓表达，改写后做到干脆、具体、有信息增量。
3. **忠于课件事实并严格落实老师指令**：扩写时可以自然补充贴切的类比、因果机制或课堂例子；精简时删去重复与过渡废话，保留关键概念与逻辑链。
4. **仅输出严格合法 JSON**，不要附带任何额外解释文字或 Markdown 代码块以外的说明，格式为：
{"pages": [{"slot": 1, "page": 4, "text": "完整改写后的本页口播讲稿正文"}]}"""

REWRITE_NOTES_SYSTEM_PROMPT = """你是一位资深的高校课程讲义精修编辑。老师会提供若干页课件的当前讲义内容以及具体的修改要求，请你逐页改写为结构清晰、严谨准确的**课件讲义正文**（用于保存到 `notes/page_NNN.md`）。

必须严格遵守：
1. **直接输出讲义正文**：忠于课件事实并完整落实老师的扩写、精简、补案例或调整深度要求，不要写「修改说明：」「建议如下：」等元话语。
2. **表达精炼正面**：杜绝防御性补丁句与空泛套话，可用清晰的自然段或简明要点组织。
3. **仅输出严格合法 JSON**，不要附带任何额外解释文字，格式为：
{"pages": [{"slot": 1, "page": 4, "text": "完整改写后的本页讲义正文"}]}"""


def _strip_code_fence(text: str) -> str:
    s = str(text or "").strip()
    if s.startswith("```"):
        s = _FENCE_RE.sub("", s).strip()
    return s


def _clean_rewritten_text(text: str, target: str) -> str:
    cleaned = _strip_code_fence(text).replace("\r\n", "\n").strip()
    if target == "script":
        cleaned = _PAUSE_TAG_RE.sub("", cleaned)
        # 去掉偶发 Markdown 粗体/标题符号，保留自然分段
        cleaned = re.sub(r"(?m)^\s*#{1,6}\s+", "", cleaned)
        cleaned = re.sub(r"\*\*([^*\n]+)\*\*", r"\1", cleaned)
        cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
    return cleaned


def _resolve_rewrite_targets(
    assembled: dict[str, Any],
    chapter_map: dict[str, Path],
    *,
    active_chapter_id: str = "",
    active_page: int = 0,
) -> tuple[list[tuple[str, int]], bool]:
    """从 `@` 引用源解析待改写的 `(chapter_id, page_no)` 列表（去重保序，最多 8 页）。"""
    ordered: list[tuple[str, int]] = []
    seen: set[tuple[str, int]] = set()
    has_point_without_pages = False

    for src in assembled.get("sources") or []:
        kind = str(src.get("kind") or "")
        cid = str(src.get("chapterId") or "").strip()
        if cid not in chapter_map:
            continue
        pnos = [int(p) for p in (src.get("pages") or []) if int(p) > 0]
        if kind == "point" and not pnos:
            has_point_without_pages = True
        for pno in sorted(set(pnos)):
            key = (cid, pno)
            if key not in seen:
                seen.add(key)
                ordered.append(key)

    if not ordered and active_page > 0:
        fallback_cid = active_chapter_id if active_chapter_id in chapter_map else str(assembled.get("primaryChapterId") or "")
        if fallback_cid and fallback_cid in chapter_map:
            ordered.append((fallback_cid, int(active_page)))

    if not ordered:
        if has_point_without_pages:
            raise RuntimeError("所选知识点尚未关联具体课件页码，请改用 @具体页码 或在知识图谱中先绑定页码")
        raise RuntimeError("请先通过 @知识点 / @第N页 指定要改写的页面（或在左侧课件编辑器打开目标页面）")

    truncated = len(ordered) > MAX_REWRITE_PAGES
    return ordered[:MAX_REWRITE_PAGES], truncated


def generate_script_rewrites(
    client: LLMClient,
    model: str,
    prompt: str,
    assembled: dict[str, Any],
    chapter_map: dict[str, Path],
    *,
    target: str = "script",
    active_chapter_id: str = "",
    active_page: int = 0,
) -> dict[str, Any]:
    """按 `@` 上下文和教师指令生成逐页改写草稿（支持 `script` 口播讲稿 / `notes` 讲义），暂不写盘。"""
    tgt = str(target or "script").strip().lower()
    if tgt not in ("script", "notes"):
        raise ValueError("target 只能是 script 或 notes")
    inst = str(prompt or "").strip()
    if not inst:
        raise ValueError("请写下具体的改写要求（如「讲得更详细并补一个生活例子」或「精简压缩 25%」）")

    pairs, truncated = _resolve_rewrite_targets(
        assembled,
        chapter_map,
        active_chapter_id=active_chapter_id,
        active_page=active_page,
    )

    note_cache: dict[str, dict[int, str]] = {}
    script_cache: dict[str, dict[int, str]] = {}
    report_cache: dict[str, dict[int, dict[str, Any]]] = {}

    slots: list[dict[str, Any]] = []
    for idx, (cid, pno) in enumerate(pairs, 1):
        cdir = chapter_map[cid]
        if cid not in note_cache:
            note_cache[cid] = _chapter_note_map(cdir)
            script_cache[cid] = _chapter_script_map(cdir)
            report_cache[cid] = _read_report_pages(cdir)

        if tgt == "script" and not (cdir / "report.json").is_file():
            raise RuntimeError(f"《{_clean_chapter_label(cid)}》尚未生成讲稿（缺少 report.json），请先生成讲稿或切换为改写「讲义」")

        rinfo = report_cache[cid].get(pno) or {}
        cur_note = note_cache[cid].get(pno, "")
        cur_script = script_cache[cid].get(pno, "")
        raw_text = str(rinfo.get("raw_text") or "").strip()
        topic = str(rinfo.get("topic") or "").strip() or _short(cur_note or cur_script or raw_text, 28)
        before = cur_script if tgt == "script" else cur_note
        if not before and not cur_note and not raw_text:
            continue
        slots.append({
            "slot": idx,
            "chapterId": cid,
            "chapterTitle": _clean_chapter_label(cid),
            "page": pno,
            "topic": topic,
            "note": cur_note,
            "script": cur_script,
            "rawText": raw_text,
            "before": before,
        })

    if not slots:
        raise RuntimeError("所选页面暂无可改写的讲义或讲稿内容")

    style_hint = _providers.script_style_block() if tgt == "script" else ""
    page_blocks: list[str] = []
    for s in slots:
        lines = [f"### slot={s['slot']}｜《{s['chapterTitle']}》第 {s['page']} 页" + (f"（{s['topic']}）" if s["topic"] else "")]
        if s["rawText"]:
            lines.append(f"[课件原文]\n{s['rawText'][:1200]}")
        if s["note"]:
            lines.append(f"[当前讲义]\n{s['note'][:2200]}")
        if tgt == "script":
            lines.append(f"[当前口播讲稿（共 {len(s['before'])} 字）]\n{s['before'][:2400] or '（本页当前暂无口播讲稿，请根据讲义直接撰写）'}")
        page_blocks.append("\n".join(lines))

    user_parts: list[str] = []
    focus_pts = list(assembled.get("allFocusPoints") or [])
    if focus_pts:
        user_parts.append(f"【关联知识点】{'、'.join(focus_pts)}")
    if style_hint:
        user_parts.append(f"【课程默认讲稿风格参考】\n{style_hint}")
    user_parts.append("【待改写页面内容】\n\n" + "\n\n".join(page_blocks))
    user_parts.append(
        f"【教师改写要求】\n{inst}\n\n"
        f"请逐页改写以上全部 {len(slots)} 个 slot，仅返回合法 JSON："
        '{"pages": [{"slot": 1, "page": ..., "text": "..."}]}'
    )

    sys_prompt = REWRITE_SCRIPT_SYSTEM_PROMPT if tgt == "script" else REWRITE_NOTES_SYSTEM_PROMPT
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": sys_prompt},
        {"role": "user", "content": "\n\n---\n\n".join(user_parts)},
    ]

    parsed_map: dict[int, str] = {}
    last_reply = ""
    last_err = ""
    for attempt in range(2):
        try:
            last_reply = client.chat(model, messages, temperature=0.35, max_tokens=6000)
        except BudgetExceeded:
            raise
        except Exception as exc:
            raise RuntimeError(str(exc)) from exc

        try:
            obj = _knowledge._extract_json(last_reply)
            rows = obj.get("pages") if isinstance(obj, dict) else (obj if isinstance(obj, list) else None)
            if not isinstance(rows, list):
                raise ValueError("缺少 pages 列表")
            parsed_map.clear()
            for row in rows:
                if not isinstance(row, dict):
                    continue
                txt = _clean_rewritten_text(str(row.get("text") or row.get("content") or row.get("script") or ""), tgt)
                if not txt:
                    continue
                slot_no = 0
                try:
                    slot_no = int(row.get("slot") or 0)
                except (TypeError, ValueError):
                    slot_no = 0
                if slot_no <= 0:
                    try:
                        pg = int(row.get("page") or 0)
                    except (TypeError, ValueError):
                        pg = 0
                    matched_slots = [s["slot"] for s in slots if s["page"] == pg]
                    if len(matched_slots) == 1:
                        slot_no = matched_slots[0]
                if slot_no > 0:
                    parsed_map[slot_no] = txt
            if parsed_map:
                break
            raise ValueError("未解析出有效的改写正文")
        except ValueError as exc:
            last_err = str(exc)
            # 单页改写且模型直接返回了纯文本正文时做兜底
            if attempt == 1 and len(slots) == 1:
                plain = _clean_rewritten_text(last_reply, tgt)
                if plain and not plain.startswith("{"):
                    parsed_map[slots[0]["slot"]] = plain
                    break
            messages = messages[:2] + [
                {"role": "assistant", "content": (last_reply or "")[:2000] or "（无效输出）"},
                {"role": "user", "content": '上一次输出无法解析。请严格仅输出 JSON：{"pages": [{"slot": 1, "page": 页码, "text": "改写后的完整正文"}]}'},
            ]

    if not parsed_map:
        raise RuntimeError(f"模型未能返回可解析的改写结果：{last_err or '输出为空'}")

    items: list[dict[str, Any]] = []
    for s in slots:
        after = parsed_map.get(s["slot"], "").strip()
        if not after:
            continue
        items.append({
            "draftId": uuid.uuid4().hex[:10],
            "chapterId": s["chapterId"],
            "chapterTitle": s["chapterTitle"],
            "page": s["page"],
            "target": tgt,
            "topic": s["topic"],
            "before": s["before"],
            "after": after,
            "beforeChars": len(s["before"]),
            "afterChars": len(after),
            "applied": False,
        })

    if not items:
        raise RuntimeError("模型未能生成有效改写内容，请调整指令后重试")

    sources = list(assembled.get("sources") or [])
    if not sources:
        sources = [
            {
                "kind": "page",
                "label": f"{s['chapterTitle']} · 第 {s['page']} 页",
                "chapterId": s["chapterId"],
                "pages": [s["page"]],
            }
            for s in slots
        ]

    return {
        "items": items,
        "target": tgt,
        "truncated": truncated,
        "sources": sources,
    }


# ---------------------------------------------------------------- 划词局部 AI 精修（编辑器内联）

INLINE_EDIT_SCRIPT_SYSTEM = """你是一位高校课程口播讲稿局部润色编辑。老师选中了本页口播讲稿中的一段文字并给出了修改要求。
请**只输出替换选中片段的新文字**，做到：
1. 与前后文语流自然衔接，无痕替换；
2. 保持纯粹口语朗读体：禁止 Markdown 标记（`**`、`#`、`- `）、禁止 `[停顿]`、禁止防御性词与空话套话；
3. 严禁输出任何解释、引号包裹、前后缀或「修改后：」字样，只返回可直接替换原文的文字本身。"""

INLINE_EDIT_NOTES_SYSTEM = """你是一位高校课程讲义局部精修编辑。老师选中了本页讲义中的一段文字并给出了修改要求。
请**只输出替换选中片段的新文字**，做到：
1. 与前后文语气、格式无缝衔接；
2. 忠于课件原意并准确落实老师的扩写、精简、补例或改写指令，表达精炼直接；
3. 严禁输出任何解释、引号包裹、前后缀或「修改后：」字样，只返回可直接替换原文的文字本身。"""


def inline_edit_text(
    client: LLMClient,
    model: str,
    *,
    target: str = "notes",
    selected_text: str = "",
    full_text: str = "",
    instruction: str = "",
    chapter_title: str = "",
    page: int = 0,
) -> str:
    """对编辑器中老师划选的一段文本进行局部 AI 改写，只返回替换片段。"""
    tgt = str(target or "notes").strip().lower()
    if tgt not in ("notes", "script"):
        raise ValueError("target 只能是 notes 或 script")
    sel = str(selected_text or "").strip()
    if not sel:
        raise ValueError("请先选中一段要修改的文字")
    if len(sel) > 3000:
        raise ValueError("单次划词精修最多选中 3000 字")
    inst = str(instruction or "").strip()
    if not inst:
        raise ValueError("请输入修改指令")
    if len(inst) > 800:
        raise ValueError("修改指令最多 800 字")

    ctx = str(full_text or "").strip()
    if len(ctx) > 3500:
        pos = ctx.find(sel)
        if pos >= 0:
            start = max(0, pos - 1200)
            end = min(len(ctx), pos + len(sel) + 1200)
            ctx = ("…" if start > 0 else "") + ctx[start:end] + ("…" if end < len(ctx) else "")
        else:
            ctx = ctx[:3500] + "…"

    kind_label = "口播讲稿" if tgt == "script" else "课件讲义"
    head = f"所在位置：《{_clean_chapter_label(chapter_title)}》第 {page} 页（{kind_label}）" if chapter_title else f"类型：{kind_label}"
    user_content = (
        f"{head}\n\n"
        f"【本页上下文】\n{ctx or sel}\n\n"
        f"【老师选中的待修改片段】\n{sel}\n\n"
        f"【修改要求】\n{inst}\n\n"
        "请只输出用于替换上述「待修改片段」的最终文字："
    )
    sys_prompt = INLINE_EDIT_SCRIPT_SYSTEM if tgt == "script" else INLINE_EDIT_NOTES_SYSTEM
    messages = [
        {"role": "system", "content": sys_prompt},
        {"role": "user", "content": user_content},
    ]
    try:
        reply = client.chat(model, messages, temperature=0.35, max_tokens=2048)
    except BudgetExceeded:
        raise
    except Exception as exc:
        raise RuntimeError(str(exc)) from exc

    cleaned = _clean_rewritten_text(reply, tgt)
    # 去掉模型偶发加在整段外层的成对引号
    if len(cleaned) >= 2 and ((cleaned[0] == "「" and cleaned[-1] == "」") or (cleaned[0] == '"' and cleaned[-1] == '"')):
        cleaned = cleaned[1:-1].strip()
    if not cleaned:
        raise RuntimeError("模型未返回有效修改内容")
    return cleaned


# ---------------------------------------------------------------- 知识图谱节点 AI 修改 / 拓展

GRAPH_EDIT_POINT_SYSTEM = """你是一位高校课程知识图谱设计专家。老师在知识图谱中选中了一个【知识点节点】并给出了自然语言修改/拆分/拓展指令。
请严格依据课件讲义与老师要求，返回修改后的知识点列表（用于替换当前选中的这 1 个知识点位置）：
- 若是「优化名称/简介/目标/标签」：返回 1 个优化后的知识点对象，`action` 填 `"update"`；
- 若是「拆分为更细子知识点」：返回 2~5 个细化后的子知识点，`action` 填 `"split"`；
- 若是「在当前节点旁补充/拓展相关进阶或工程知识点」：先保留原知识点（可同步微调），再附带 1~4 个新拓展的知识点（拓展节点若无对应页码可留空数组 `[]`），`action` 填 `"expand"`。

约束：
1. `title` 不超过 40 字，不要带章节序号前缀（如 `1.1 `、`一、`）；
2. `brief` 不超过 80 字，正面简练；`goal` 不超过 80 字；
3. `tags` 仅可从 `["重点", "难点", "考点", "思政"]` 中选择；`classify` 仅可为 `"事实" | "理论" | "实践" | "素养" | ""`；
4. `pages` 仅填本章有效正整数页码；拓展类空知识点可填 `[]`。
5. **仅输出严格合法 JSON**，格式：
{"action": "update|split|expand", "summary": "一句话概括改动（<=40字）", "points": [{"title": "...", "pages": [4, 5], "brief": "...", "tags": ["重点"], "classify": "理论", "goal": "...", "prerequisites": [], "related": []}]}"""

GRAPH_EDIT_SECTION_SYSTEM = """你是一位高校课程知识图谱设计专家。老师在知识图谱中选中了一个【节（Section）节点】并给出了修改、整理或拓展指令。
请严格依据本节已有知识点、课件讲义与老师要求，输出修改后**该节完整的知识点列表**：
- 若是「补充/拓展若干新知识点」：完整保留该节原有的知识点（除非指令要求删改），并新增老师要求的拓展知识点，`action` 填 `"expand"`；
- 若是「重组/合并/精简本节知识点」：输出调整后的完整列表，`action` 填 `"replace_points"`；
- 若仅优化节标题或微调各点描述：`action` 填 `"update"`。

约束：
1. `title` 不超过 40 字，不带章节序号前缀；`brief` 不超过 80 字；`goal` 不超过 80 字；
2. `tags` 仅从 `["重点", "难点", "考点", "思政"]` 选；`classify` 仅取 `"事实" | "理论" | "实践" | "素养" | ""`；
3. `pages` 仅填本章有效页码，拓展知识点可为 `[]`；
4. **仅输出严格合法 JSON**，格式：
{"action": "update|expand|replace_points", "summary": "一句话概括改动（<=40字）", "sectionTitle": "节标题（不改则原样保留）", "points": [{"title": "...", "pages": [4], "brief": "...", "tags": [], "classify": "", "goal": "", "prerequisites": [], "related": []}]}"""


def ai_edit_knowledge_node(
    client: LLMClient,
    model: str,
    *,
    directory: Path,
    node_kind: str,
    section_index: int,
    point_index: int | None = None,
    instruction: str = "",
) -> dict[str, Any]:
    """根据教师自然语言指令生成知识图谱节点修改/拆分/拓展预览（不直接落盘）。"""
    kind = str(node_kind or "").strip().lower()
    if kind not in ("point", "section"):
        raise ValueError("nodeKind 只能是 point 或 section")
    inst = str(instruction or "").strip()
    if not inst:
        raise ValueError("请输入修改或拓展要求")
    if len(inst) > 1200:
        raise ValueError("修改要求最多 1200 字")

    kdata = _knowledge.load(directory)
    sections = copy.deepcopy(kdata.get("sections") or [])
    total_pages = int(kdata.get("pages") or 0)
    if section_index < 0 or section_index >= len(sections):
        raise ValueError("指定的节索引不存在")
    sec = sections[section_index]
    sec_points = list(sec.get("points") or [])
    sec_num = str(sec.get("number") or "").strip()
    sec_title = str(sec.get("title") or "").strip()
    sec_label = f"{sec_num} {sec_title}".strip() if sec_num and sec_num not in sec_title else (sec_title or sec_num or _knowledge.WHOLE_CHAPTER)

    note_map = _chapter_note_map(directory)
    ch_label = _clean_chapter_label(directory.name)

    def _notes_snippet(pnos: Sequence[int], budget: int) -> str:
        picked = [int(p) for p in sorted(set(pnos)) if int(p) in note_map]
        if not picked:
            return "（无对应讲义页）"
        per = max(350, budget // len(picked))
        blocks = []
        for pno in picked[:12]:
            txt = note_map[pno]
            blocks.append(f"【第 {pno} 页】\n{txt[:per]}")
        return "\n\n".join(blocks)

    if kind == "point":
        if point_index is None or point_index < 0 or point_index >= len(sec_points):
            raise ValueError("指定的知识点索引不存在")
        orig_pt = sec_points[point_index]
        before_points = [copy.deepcopy(orig_pt)]
        ref_pages = list(orig_pt.get("pages") or []) or list(sec.get("pages") or [])
        sibling_titles = [str(p.get("title") or "") for i, p in enumerate(sec_points) if i != point_index and p.get("title")]
        user_content = (
            f"章节：《{ch_label}》（总页数：{total_pages or '未知'}）\n"
            f"所属节：{sec_label}（页码：{sec.get('pages') or []}）\n"
            f"同节其他知识点：{'、'.join(sibling_titles) or '无'}\n\n"
            f"【当前选中的知识点】\n{json.dumps(orig_pt, ensure_ascii=False, indent=2)}\n\n"
            f"【相关课件讲义参考】\n{_notes_snippet(ref_pages, 7500)}\n\n"
            f"【教师修改 / 拓展要求】\n{inst}"
        )
        sys_prompt = GRAPH_EDIT_POINT_SYSTEM
    else:
        before_points = copy.deepcopy(sec_points)
        ref_pages = list(sec.get("pages") or [])
        if not ref_pages:
            ref_pages = sorted({int(p) for pt in sec_points for p in (pt.get("pages") or []) if int(p) > 0})
        user_content = (
            f"章节：《{ch_label}》（总页数：{total_pages or '未知'}）\n"
            f"当前节：{sec_label}（编号：{sec_num or '无'}，标题：{sec_title}，页码：{sec.get('pages') or []}）\n\n"
            f"【本节当前全部知识点（共 {len(sec_points)} 个）】\n{json.dumps(sec_points, ensure_ascii=False, indent=2)}\n\n"
            f"【本节相关课件讲义参考】\n{_notes_snippet(ref_pages, 9000)}\n\n"
            f"【教师修改 / 拓展要求】\n{inst}"
        )
        sys_prompt = GRAPH_EDIT_SECTION_SYSTEM

    messages: list[dict[str, Any]] = [
        {"role": "system", "content": sys_prompt},
        {"role": "user", "content": user_content},
    ]

    parsed: dict[str, Any] | None = None
    last_reply = ""
    last_err = ""
    for _ in range(2):
        try:
            last_reply = client.chat(model, messages, temperature=0.25, max_tokens=4096)
        except BudgetExceeded:
            raise
        except Exception as exc:
            raise RuntimeError(str(exc)) from exc
        try:
            data = _knowledge._extract_json(last_reply)
            if not isinstance(data, dict) or not isinstance(data.get("points"), list):
                raise ValueError("缺少 points 列表")
            parsed = data
            break
        except ValueError as exc:
            last_err = str(exc)
            messages = messages[:2] + [
                {"role": "assistant", "content": (last_reply or "")[:1800] or "（无效输出）"},
                {"role": "user", "content": "上一次输出无法解析。请仅输出严格合法的 JSON 对象，不要附加任何多余文字。"},
            ]

    if parsed is None:
        raise RuntimeError(f"模型未能返回合法的知识点结构：{last_err or '输出为空'}")

    # 清洗并保留原有未提及的四维属性（如思政）
    orig_by_title = {str(p.get("title") or "").strip(): p for p in before_points}
    cleaned_points: list[dict[str, Any]] = []
    for raw_pt in parsed.get("points") or []:
        if not isinstance(raw_pt, dict):
            continue
        merged = dict(raw_pt)
        t_key = str(merged.get("title") or merged.get("name") or "").strip()
        if t_key in orig_by_title:
            prev = orig_by_title[t_key]
            for keep_key in ("ideology", "tags", "classify", "goal", "prerequisites", "related"):
                if keep_key not in merged and keep_key in prev:
                    merged[keep_key] = prev[keep_key]
        cp = _knowledge._clean_point(merged, total_pages)
        if cp:
            cleaned_points.append(cp)

    if not cleaned_points:
        raise RuntimeError("模型返回的知识点列表为空，请换个说法重试")

    next_sections = copy.deepcopy(sections)
    new_sec_title = sec_title
    if kind == "point":
        assert point_index is not None
        updated_pts = [*sec_points[:point_index], *cleaned_points, *sec_points[point_index + 1 :]]
        next_sections[section_index]["points"] = updated_pts
    else:
        raw_st = str(parsed.get("sectionTitle") or "").strip()
        if raw_st:
            new_sec_title = _knowledge._clean_title(raw_st) or sec_title
            next_sections[section_index]["title"] = new_sec_title
        next_sections[section_index]["points"] = cleaned_points

    next_sections = _knowledge.normalize(next_sections, total_pages)
    action = str(parsed.get("action") or "update").strip().lower()
    if action not in ("update", "split", "expand", "replace_points"):
        action = "split" if (kind == "point" and len(cleaned_points) > 1) else "update"
    summary = _short(str(parsed.get("summary") or "").strip(), 60)
    if not summary:
        if kind == "point":
            summary = f"更新为 {len(cleaned_points)} 个知识点" if len(cleaned_points) > 1 else f"已优化知识点「{cleaned_points[0]['title']}」"
        else:
            summary = f"本节调整为 {len(cleaned_points)} 个知识点"

    return {
        "nodeKind": kind,
        "sectionIndex": section_index,
        "pointIndex": point_index,
        "sectionLabel": sec_label,
        "beforeSectionTitle": sec_title,
        "afterSectionTitle": new_sec_title,
        "action": action,
        "summary": summary,
        "beforePoints": before_points,
        "afterPoints": cleaned_points,
        "nextSections": next_sections,
    }


# ---------------------------------------------------------------- 个人提示词模板库（可导入导出共享）

DEFAULT_PROMPT_TEMPLATES: tuple[dict[str, Any], ...] = (
    {
        "id": "builtin-graduate-ex",
        "name": "面向研究生拔高出题",
        "category": "出题",
        "mode": "exercise",
        "target": "",
        "stylePreset": "graduate",
        "prompt": "请围绕引用的知识点生成 5 道面向研究生的拔高题，重点考察底层机制、边界条件与综合推导，避免简单定义复述。",
        "builtin": True,
    },
    {
        "id": "builtin-practical-ex",
        "name": "接地气·实战场景出题",
        "category": "出题",
        "mode": "exercise",
        "target": "",
        "stylePreset": "practical",
        "prompt": "请结合贴近生活或工程实战的真实情境生成 5 道题目，题干接地气、重在考察迁移应用能力，不死记硬背概念。",
        "builtin": True,
    },
    {
        "id": "builtin-rewrite-expand",
        "name": "口播讲稿扩写深化",
        "category": "改稿",
        "mode": "rewrite",
        "target": "script",
        "stylePreset": "",
        "prompt": "把这几页口播讲稿讲得更透彻细致一些，补充一个直观的生活或工程类比，保持自然口语，不要空话和防御性铺垫。",
        "builtin": True,
    },
    {
        "id": "builtin-rewrite-trim",
        "name": "口播讲稿精简瘦身",
        "category": "改稿",
        "mode": "rewrite",
        "target": "script",
        "stylePreset": "",
        "prompt": "精简这几页口播讲稿，删去重复解释和过渡废话，压缩约 25% 字数，保留核心概念与因果逻辑。",
        "builtin": True,
    },
    {
        "id": "builtin-ask-teaching",
        "name": "剖析重难点与课堂提问",
        "category": "备课",
        "mode": "ask",
        "target": "",
        "stylePreset": "",
        "prompt": "梳理这部分内容的学生常见误区和教学重难点，并给 2 个能直接抛给学生的课堂启发式提问。",
        "builtin": True,
    },
)


def _normalize_template(raw: Any, *, builtin: bool = False) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    name = _short(str(raw.get("name") or "").strip(), 40)
    prompt = str(raw.get("prompt") or "").strip()[:2000]
    if not name or not prompt:
        return None
    mode = str(raw.get("mode") or "ask").strip().lower()
    if mode not in ("ask", "rewrite", "exercise"):
        mode = "ask"
    target = str(raw.get("target") or "").strip().lower()
    if mode == "rewrite":
        target = target if target in ("script", "notes") else "script"
    else:
        target = ""
    style_preset = str(raw.get("stylePreset") or "").strip() if mode == "exercise" else ""
    if style_preset and style_preset not in _providers.EXERCISE_STYLE_PRESETS:
        style_preset = ""
    category = _short(str(raw.get("category") or "").strip(), 12) or (
        "出题" if mode == "exercise" else ("改稿" if mode == "rewrite" else "备课")
    )
    tid = str(raw.get("id") or "").strip()[:40]
    if not tid or (not builtin and tid.startswith("builtin-")):
        tid = "tpl-" + uuid.uuid4().hex[:10]
    return {
        "id": tid,
        "name": name,
        "category": category,
        "mode": mode,
        "target": target,
        "stylePreset": style_preset,
        "prompt": prompt,
        "builtin": builtin,
        "updatedAt": str(raw.get("updatedAt") or time.strftime("%Y-%m-%d %H:%M:%S")),
    }


def _load_custom_templates() -> list[dict[str, Any]]:
    raw = _store.get_setting(TEMPLATES_SETTING_KEY, [])
    if not isinstance(raw, list):
        return []
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in raw:
        norm = _normalize_template(item, builtin=False)
        if norm and norm["id"] not in seen:
            seen.add(norm["id"])
            out.append(norm)
    return out[:MAX_CUSTOM_TEMPLATES]


def list_prompt_templates() -> list[dict[str, Any]]:
    """返回自定义模板（置顶）+ 系统内置模板。"""
    custom = _load_custom_templates()
    builtins = [dict(t) for t in DEFAULT_PROMPT_TEMPLATES]
    return [*custom, *builtins]


def save_prompt_template(data: dict[str, Any]) -> dict[str, Any]:
    """新建或更新一条自定义提示词模板，返回 `{template, templates}`。"""
    if not isinstance(data, dict):
        raise ValueError("模板参数格式不对")
    norm = _normalize_template({**data, "updatedAt": time.strftime("%Y-%m-%d %H:%M:%S")}, builtin=False)
    if norm is None:
        raise ValueError("模板名称和提示词内容都不能为空")
    custom = _load_custom_templates()
    idx = next((i for i, item in enumerate(custom) if item["id"] == norm["id"]), -1)
    if idx >= 0:
        custom[idx] = norm
    else:
        if len(custom) >= MAX_CUSTOM_TEMPLATES:
            raise ValueError(f"自定义模板最多保存 {MAX_CUSTOM_TEMPLATES} 条，请先清理不常用的模板")
        custom.insert(0, norm)
    _store.set_setting(TEMPLATES_SETTING_KEY, custom)
    return {"template": norm, "templates": list_prompt_templates()}


def delete_prompt_template(tid: str) -> dict[str, Any]:
    """删除一条自定义提示词模板。"""
    key = str(tid or "").strip()
    if not key:
        raise ValueError("缺少模板 ID")
    if key.startswith("builtin-"):
        raise ValueError("内置模板不支持删除")
    custom = _load_custom_templates()
    kept = [item for item in custom if item["id"] != key]
    deleted = len(kept) != len(custom)
    if deleted:
        _store.set_setting(TEMPLATES_SETTING_KEY, kept)
    return {"deleted": deleted, "templates": list_prompt_templates()}


def import_prompt_templates(items: Any) -> dict[str, Any]:
    """批量导入 JSON 模板列表（用于同课老师之间共享提示词库，自动去重）。"""
    if isinstance(items, dict) and isinstance(items.get("templates"), list):
        items = items["templates"]
    if not isinstance(items, list) or not items:
        raise ValueError("请提供包含至少 1 条模板的列表")

    custom = _load_custom_templates()
    existing_keys = {(t["name"], t["prompt"]) for t in [*custom, *DEFAULT_PROMPT_TEMPLATES]}
    imported = 0
    skipped = 0

    for raw in items[:50]:
        if len(custom) >= MAX_CUSTOM_TEMPLATES:
            skipped += 1
            continue
        norm = _normalize_template(
            {**(raw if isinstance(raw, dict) else {}), "id": "", "updatedAt": time.strftime("%Y-%m-%d %H:%M:%S")},
            builtin=False,
        )
        if norm is None:
            skipped += 1
            continue
        sig = (norm["name"], norm["prompt"])
        if sig in existing_keys:
            skipped += 1
            continue
        existing_keys.add(sig)
        custom.insert(0, norm)
        imported += 1

    if imported:
        _store.set_setting(TEMPLATES_SETTING_KEY, custom)
    return {"imported": imported, "skipped": skipped, "templates": list_prompt_templates()}
