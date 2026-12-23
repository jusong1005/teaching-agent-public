"""课程级组卷：从已审核题库按蓝图抽取单卷或 A/B 卷，支持换题调序与全套本地导出。

存储约定
--------
试卷是**课程级（跨章）**产物，落盘在 `.work/exams/<course_group_id>.json`
（未归类课程使用 `_unassigned.json`）。每份试卷保存定稿题目快照与源题引用，
调整卷面不改动原题库 `习题.json`，且随数据目录搬家自动生效。

导出全部基于标准库（`zipfile` + OOXML），不引入任何第三方文档库：
- 学生空白卷（`.docx`）：A4 规范卷头、考生信息栏、大题得分表、题干与答题留白；
- 答案与解析卷（`.docx`）：标准答案、采分要点/解析、知识点与出处页码；
- 命题双向细目表（`.xlsx`）：多工作表（试卷概览 + A/B 卷章节×知识点×题型分值矩阵）；
- 试卷专用学习通导入包（19 列 `.xlsx` + 智能导入 `.txt`，A/B 卷独立输出）；
- 整套试卷归档包（`.zip`）：一键汇总上述全部文件。
"""

from __future__ import annotations

import io
import json
import math
import random
import re
import time
import uuid
import zipfile
from collections import defaultdict
from pathlib import Path
from typing import Any, Sequence
from xml.sax.saxutils import escape

from . import exercises as _exercises
from . import knowledge as _knowledge
from . import paths

TYPE_ORDER = tuple(_exercises.TYPE_ORDER if hasattr(_exercises, "TYPE_ORDER") else _exercises.TYPE_LABELS.keys())
CN_SECTION_NUMS = ("一", "二", "三", "四", "五", "六", "七", "八", "九", "十")
_BAD_XML = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
_SAFE_FILENAME = re.compile(r'[\\/:*?"<>|\x00-\x1f]+')


# ---------------------------------------------------------------- 存储路径与读写

def exams_dir() -> Path:
    """每次现算：测试会替换 `paths.DEFAULT_WORK_DIR`。"""
    return paths.DEFAULT_WORK_DIR / "exams"


def _safe_group_key(group_id: str) -> str:
    raw = str(group_id or "").strip()
    if not raw or raw in ("__unassigned", "unassigned", "未归类"):
        return "_unassigned"
    return _SAFE_FILENAME.sub("_", raw)[:64] or "_unassigned"


def course_exam_file(group_id: str) -> Path:
    return exams_dir() / f"{_safe_group_key(group_id)}.json"


def load_exams(group_id: str) -> list[dict[str, Any]]:
    path = course_exam_file(group_id)
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    items = data.get("exams") if isinstance(data, dict) else None
    return [x for x in (items or []) if isinstance(x, dict) and x.get("id")]


def save_exams(group_id: str, exams: Sequence[dict[str, Any]]) -> None:
    path = course_exam_file(group_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    payload = {"courseId": str(group_id or ""), "exams": list(exams)}
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


# ---------------------------------------------------------------- 题库盘点与缺口测算

def _point_titles(q: dict[str, Any]) -> list[str]:
    if q.get("graph_points"):
        return [str(p["title"]) for p in q["graph_points"] if isinstance(p, dict) and p.get("title")]
    return [str(p).strip() for p in (q.get("knowledge_points") or []) if str(p).strip()]


def load_course_pool(chapter_dirs: Sequence[tuple[str, Path]]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """读取课程下全部章节的习题与知识点清单，返回 `(扁平题池, 库存统计)`。"""
    pool: list[dict[str, Any]] = []
    chapters_meta: list[dict[str, Any]] = []
    total_reviewed = {k: 0 for k in TYPE_ORDER}
    total_all = {k: 0 for k in TYPE_ORDER}
    all_kp_keys: set[tuple[str, str]] = set()

    for cid, cdir in chapter_dirs:
        kdata = _knowledge.load(cdir)
        catalog = _exercises.point_catalog(kdata)
        for kp in catalog:
            all_kp_keys.add((cid, kp["title"]))
        raw_qs = _exercises.load(cdir)["questions"]
        resolved_qs = _exercises.with_graph_points(raw_qs, catalog)
        ch_reviewed = {k: 0 for k in TYPE_ORDER}
        ch_all = {k: 0 for k in TYPE_ORDER}

        for q in resolved_qs:
            qtype = str(q.get("type") or "")
            if qtype not in _exercises.TYPE_LABELS:
                continue
            ch_all[qtype] += 1
            total_all[qtype] += 1
            reviewed = bool(q.get("reviewed"))
            if reviewed:
                ch_reviewed[qtype] += 1
                total_reviewed[qtype] += 1
            pool.append({
                **q,
                "chapter": cid,
                "point_titles": _point_titles(q),
            })

        chapters_meta.append({
            "id": cid,
            "reviewed": ch_reviewed,
            "total": ch_all,
            "reviewedSum": sum(ch_reviewed.values()),
            "totalSum": sum(ch_all.values()),
            "knowledgePoints": len(catalog),
        })

    inventory = {
        "chapters": chapters_meta,
        "reviewed": total_reviewed,
        "total": total_all,
        "reviewedSum": sum(total_reviewed.values()),
        "totalSum": sum(total_all.values()),
        "knowledgePoints": len(all_kp_keys),
    }
    return pool, inventory


def normalize_sections(raw_sections: Any) -> list[dict[str, Any]]:
    """规整组卷蓝图的题型配置列表：`[{type, count, scoreEach}]`。"""
    by_type: dict[str, dict[str, Any]] = {}
    for item in raw_sections if isinstance(raw_sections, list) else []:
        if not isinstance(item, dict):
            continue
        qtype = str(item.get("type") or "").strip()
        if qtype not in _exercises.TYPE_LABELS:
            continue
        try:
            count = int(item.get("count") or 0)
            score_each = float(item.get("scoreEach") or 0)
        except (TypeError, ValueError):
            raise ValueError("题量与单题分值必须是数字")
        if count < 0 or count > 200:
            raise ValueError(f"{_exercises.TYPE_LABELS[qtype]}题量应在 0 到 200 之间")
        if count > 0 and (score_each <= 0 or score_each > 100):
            raise ValueError(f"{_exercises.TYPE_LABELS[qtype]}每题分值应大于 0 且不超过 100")
        score_clean = int(score_each) if abs(score_each - round(score_each)) < 1e-6 else round(score_each, 1)
        by_type[qtype] = {"type": qtype, "count": count, "scoreEach": score_clean}
    return [by_type[k] for k in TYPE_ORDER if k in by_type and by_type[k]["count"] > 0]


def _required_pool_count(count: int, ab_mode: bool, max_overlap_rate: float) -> int:
    if not ab_mode:
        return count
    overlap_cap = min(count, int(math.floor(count * max(0.0, min(1.0, max_overlap_rate)) + 1e-9)))
    return count + max(0, count - overlap_cap)


def blueprint_gaps(
    pool: Sequence[dict[str, Any]],
    sections: Sequence[dict[str, Any]],
    chapters: Sequence[str],
    *,
    ab_mode: bool = False,
    max_overlap_rate: float = 0.0,
    include_unreviewed: bool = False,
    multiplier: int = 1,
) -> dict[str, Any]:
    """按给定蓝图测算各题型所需题量、当前可用库存与缺口（支持 A/B 卷与 N 倍题库备考）。"""
    ch_set = set(chapters)
    avail_by_type: dict[str, int] = {k: 0 for k in TYPE_ORDER}
    seen_stems: set[str] = set()
    for q in pool:
        if ch_set and q.get("chapter") not in ch_set:
            continue
        if not include_unreviewed and not q.get("reviewed"):
            continue
        qtype = str(q.get("type") or "")
        if qtype not in avail_by_type:
            continue
        sk = _exercises.stem_key(str(q.get("question") or ""))
        if sk and sk in seen_stems:
            continue
        if sk:
            seen_stems.add(sk)
        avail_by_type[qtype] += 1

    mult = max(1, int(multiplier))
    rows: list[dict[str, Any]] = []
    for sec in sections:
        qtype = sec["type"]
        cnt = int(sec["count"])
        need = _required_pool_count(cnt, ab_mode, max_overlap_rate) * mult
        have = avail_by_type.get(qtype, 0)
        shortage = max(0, need - have)
        rows.append({
            "type": qtype,
            "label": _exercises.TYPE_LABELS[qtype],
            "count": cnt,
            "needed": need,
            "available": have,
            "shortage": shortage,
        })
    return {
        "ok": all(r["shortage"] == 0 for r in rows),
        "totalShortage": sum(r["shortage"] for r in rows),
        "byType": rows,
    }


# ---------------------------------------------------------------- 分层均衡抽卷

def _allocate_quotas(
    total: int,
    chapters: Sequence[str],
    avail_per_chapter: dict[str, int],
    weights: dict[str, float],
) -> dict[str, int]:
    """按权重 + 库存上限做最大余数分配，确保章节配额之和 == total 且不超各章可用量。"""
    alloc = {c: 0 for c in chapters}
    remaining = int(total)
    active = [c for c in chapters if avail_per_chapter.get(c, 0) > 0]

    while remaining > 0 and active:
        w_sum = sum(max(0.01, float(weights.get(c, 1.0))) for c in active)
        raw = {c: remaining * (max(0.01, float(weights.get(c, 1.0))) / w_sum) for c in active}
        progressed = False
        # 先取整分配
        for c in active:
            cap = avail_per_chapter[c] - alloc[c]
            add = min(cap, int(math.floor(raw[c])))
            if add > 0:
                alloc[c] += add
                remaining -= add
                progressed = True
        # 余数从大到小补足
        if remaining > 0:
            order = sorted(active, key=lambda c: (-(raw[c] - math.floor(raw[c])), -avail_per_chapter[c], c))
            for c in order:
                if remaining <= 0:
                    break
                if alloc[c] < avail_per_chapter[c]:
                    alloc[c] += 1
                    remaining -= 1
                    progressed = True
        active = [c for c in active if alloc[c] < avail_per_chapter[c]]
        if not progressed:
            break
    return alloc


def _pick_spread_by_kp(
    candidates: Sequence[dict[str, Any]],
    count: int,
    rng: random.Random,
) -> list[dict[str, Any]]:
    """在同一章内按知识点轮询抽题，优先铺开不同知识点。"""
    if count <= 0 or not candidates:
        return []
    buckets: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for q in candidates:
        pts = q.get("point_titles") or _point_titles(q)
        key = pts[0] if pts else f"__page_{q.get('page') or 0}"
        buckets[key].append(q)
    for items in buckets.values():
        rng.shuffle(items)
    keys = list(buckets.keys())
    rng.shuffle(keys)

    picked: list[dict[str, Any]] = []
    while len(picked) < count:
        added_any = False
        for k in keys:
            if len(picked) >= count:
                break
            if buckets[k]:
                picked.append(buckets[k].pop())
                added_any = True
        if not added_any:
            break
    return picked


def _snapshot_question(q: dict[str, Any], score: int | float) -> dict[str, Any]:
    return {
        "uid": uuid.uuid4().hex[:10],
        "sourceId": str(q.get("id") or ""),
        "chapter": str(q.get("chapter") or ""),
        "type": str(q.get("type") or "single"),
        "score": score,
        "question": str(q.get("question") or ""),
        "options": dict(q.get("options") or {}),
        "answer": list(q["answer"]) if isinstance(q.get("answer"), list) else q.get("answer", ""),
        "explanation": str(q.get("explanation") or ""),
        "knowledge_points": list(q.get("point_titles") or _point_titles(q)),
        "page": int(q.get("page") or 0),
    }


def _round_score(val: float) -> int | float:
    return int(round(val)) if abs(val - round(val)) < 1e-6 else round(val, 1)


def compute_exam_stats(exam: dict[str, Any], total_course_kps: int = 0) -> dict[str, Any]:
    """计算试卷统计：各卷总分、题型分布、章节分布、知识点覆盖与 A/B 卷重复率。"""
    variants = exam.get("variants") or {}
    va_qs = (variants.get("A") or {}).get("questions") or []
    vb_qs = (variants.get("B") or {}).get("questions") or []

    def _variant_summary(qs: Sequence[dict[str, Any]]) -> dict[str, Any]:
        by_type: dict[str, dict[str, Any]] = {}
        by_chapter: dict[str, dict[str, Any]] = {}
        kps: set[str] = set()
        score_sum = 0.0
        for q in qs:
            qtype = str(q.get("type") or "")
            ch = str(q.get("chapter") or "未归类")
            sc = float(q.get("score") or 0)
            score_sum += sc
            t_rec = by_type.setdefault(qtype, {"count": 0, "score": 0.0})
            t_rec["count"] += 1
            t_rec["score"] = _round_score(float(t_rec["score"]) + sc)
            c_rec = by_chapter.setdefault(ch, {"count": 0, "score": 0.0})
            c_rec["count"] += 1
            c_rec["score"] = _round_score(float(c_rec["score"]) + sc)
            for kp in q.get("knowledge_points") or []:
                if str(kp).strip():
                    kps.add(f"{ch}::{str(kp).strip()}")
        return {
            "count": len(qs),
            "totalScore": _round_score(score_sum),
            "byType": by_type,
            "byChapter": by_chapter,
            "coveredPoints": len(kps),
        }

    sum_a = _variant_summary(va_qs)
    if "A" in variants:
        variants["A"]["totalScore"] = sum_a["totalScore"]

    overlap_count = 0
    overlap_rate = 0.0
    sum_b = None
    if "B" in variants:
        sum_b = _variant_summary(vb_qs)
        variants["B"]["totalScore"] = sum_b["totalScore"]
        keys_a = {q.get("sourceId") or _exercises.stem_key(q.get("question", "")) for q in va_qs}
        keys_b = {q.get("sourceId") or _exercises.stem_key(q.get("question", "")) for q in vb_qs}
        keys_a.discard("")
        keys_b.discard("")
        overlap_count = len(keys_a & keys_b)
        denom = max(len(va_qs), len(vb_qs), 1)
        overlap_rate = round(overlap_count / denom, 4)

    all_kps = set()
    for qs in (va_qs, vb_qs):
        for q in qs:
            ch = str(q.get("chapter") or "")
            for kp in q.get("knowledge_points") or []:
                if str(kp).strip():
                    all_kps.add(f"{ch}::{str(kp).strip()}")

    return {
        "overlapCount": overlap_count,
        "overlapRate": overlap_rate,
        "variantA": sum_a,
        "variantB": sum_b,
        "knowledgeCoverage": {
            "covered": len(all_kps),
            "total": max(int(total_course_kps), len(all_kps)),
        },
    }


def generate_exam(
    pool: Sequence[dict[str, Any]],
    *,
    title: str,
    chapters: Sequence[str],
    sections: Sequence[dict[str, Any]],
    subtitle: str = "",
    exam_mode: str = "闭卷",
    duration_minutes: int = 90,
    total_score: int | float = 100,
    ab_mode: bool = False,
    max_overlap_rate: float = 0.0,
    include_unreviewed: bool = False,
    chapter_weights: dict[str, float] | None = None,
    total_course_kps: int = 0,
    seed: int | None = None,
) -> dict[str, Any]:
    """按蓝图从题池分层抽题，返回完整试卷对象（单卷或 A/B 卷）。库存不足抛 ValueError。"""
    clean_title = re.sub(r"\s+", " ", str(title or "")).strip()[:80]
    if not clean_title:
        raise ValueError("试卷标题不能为空")
    norm_sections = normalize_sections(sections)
    if not norm_sections:
        raise ValueError("请至少配置一种题型且题量大于 0")
    selected_chapters = [str(c).strip() for c in chapters if str(c).strip()]
    if not selected_chapters:
        raise ValueError("请至少选择一个章节")

    max_ov = max(0.0, min(0.5, float(max_overlap_rate or 0.0)))
    computed_total = _round_score(sum(s["count"] * float(s["scoreEach"]) for s in norm_sections))
    target_total = _round_score(float(total_score or computed_total))
    if abs(float(computed_total) - float(target_total)) > 0.05:
        raise ValueError(f"各题型分值合计为 {computed_total} 分，与目标满分 {target_total} 分不一致")

    gaps = blueprint_gaps(
        pool, norm_sections, selected_chapters,
        ab_mode=ab_mode, max_overlap_rate=max_ov, include_unreviewed=include_unreviewed,
    )
    if not gaps["ok"]:
        short_desc = "、".join(
            f"{r['label']}缺 {r['shortage']} 道（需 {r['needed']} / 可用 {r['available']}）"
            for r in gaps["byType"] if r["shortage"] > 0
        )
        raise ValueError(f"题库数量不足：{short_desc}")

    rng = random.Random(seed)
    weights = {c: max(0.1, float((chapter_weights or {}).get(c, 1.0))) for c in selected_chapters}

    # 按题型和章节分组并去重
    by_type_ch: dict[str, dict[str, list[dict[str, Any]]]] = {
        k: {c: [] for c in selected_chapters} for k in TYPE_ORDER
    }
    seen_stems: set[str] = set()
    ch_set = set(selected_chapters)
    for q in pool:
        ch = str(q.get("chapter") or "")
        if ch not in ch_set:
            continue
        if not include_unreviewed and not q.get("reviewed"):
            continue
        qtype = str(q.get("type") or "")
        if qtype not in by_type_ch:
            continue
        sk = _exercises.stem_key(str(q.get("question") or ""))
        if sk and sk in seen_stems:
            continue
        if sk:
            seen_stems.add(sk)
        by_type_ch[qtype][ch].append(q)

    list_a: list[dict[str, Any]] = []
    list_b: list[dict[str, Any]] = []

    for sec in norm_sections:
        qtype = sec["type"]
        cnt = int(sec["count"])
        sc = sec["scoreEach"]
        ch_map = by_type_ch[qtype]
        avail_map = {c: len(ch_map[c]) for c in selected_chapters}

        if not ab_mode:
            quotas = _allocate_quotas(cnt, selected_chapters, avail_map, weights)
            picked: list[dict[str, Any]] = []
            for c in selected_chapters:
                picked.extend(_pick_spread_by_kp(ch_map[c], quotas[c], rng))
            list_a.extend(_snapshot_question(q, sc) for q in picked)
        else:
            # A/B 卷成对抽取：尽量互斥且每章题量对称
            need_unique = _required_pool_count(cnt, True, max_ov)
            total_avail = sum(avail_map.values())
            disjoint_total = min(2 * cnt, total_avail)
            quotas_pair = _allocate_quotas(disjoint_total, selected_chapters, avail_map, weights)
            a_raw: list[dict[str, Any]] = []
            b_raw: list[dict[str, Any]] = []
            # 交替分给 A/B，保证同一章、同一知识点对称
            flip = False
            for c in selected_chapters:
                batch = _pick_spread_by_kp(ch_map[c], quotas_pair[c], rng)
                for q in batch:
                    if len(a_raw) < cnt and (not flip or len(b_raw) >= cnt):
                        a_raw.append(q)
                    elif len(b_raw) < cnt:
                        b_raw.append(q)
                    flip = not flip
            # 若仍差少量题（仅在允许一定重复率时发生），优先互从对方补足 A/B
            if need_unique < 2 * cnt:
                if len(a_raw) < cnt:
                    a_ids = {q.get("id") for q in a_raw}
                    reusable = [q for q in b_raw if q.get("id") not in a_ids]
                    rng.shuffle(reusable)
                    a_raw.extend(reusable[: cnt - len(a_raw)])
                if len(b_raw) < cnt:
                    b_ids = {q.get("id") for q in b_raw}
                    reusable = [q for q in a_raw if q.get("id") not in b_ids]
                    rng.shuffle(reusable)
                    b_raw.extend(reusable[: cnt - len(b_raw)])
            list_a.extend(_snapshot_question(q, sc) for q in a_raw)
            list_b.extend(_snapshot_question(q, sc) for q in b_raw)

    now = time.strftime("%Y-%m-%d %H:%M:%S")
    variants: dict[str, Any] = {
        "A": {"label": "A卷" if ab_mode else "正式卷", "totalScore": computed_total, "questions": list_a},
    }
    if ab_mode:
        variants["B"] = {"label": "B卷", "totalScore": computed_total, "questions": list_b}

    exam: dict[str, Any] = {
        "id": uuid.uuid4().hex[:10],
        "title": clean_title,
        "subtitle": str(subtitle or "").strip()[:80],
        "examMode": str(exam_mode or "闭卷").strip()[:20] or "闭卷",
        "durationMinutes": max(15, min(300, int(duration_minutes or 90))),
        "totalScore": computed_total,
        "abMode": bool(ab_mode),
        "maxOverlapRate": max_ov,
        "includeUnreviewed": bool(include_unreviewed),
        "chapters": selected_chapters,
        "chapterWeights": weights,
        "sections": norm_sections,
        "variants": variants,
        "createdAt": now,
        "updatedAt": now,
    }
    exam["stats"] = compute_exam_stats(exam, total_course_kps=total_course_kps)
    return exam


def replacement_candidates(
    exam: dict[str, Any],
    variant: str,
    uid: str,
    pool: Sequence[dict[str, Any]],
) -> list[dict[str, Any]]:
    """返回某道题的候替换题列表：同题型，优先同知识点 → 同章节 → 其他章。"""
    v_obj = (exam.get("variants") or {}).get(variant)
    if not v_obj:
        raise ValueError(f"没有 {variant} 卷")
    cur_list = v_obj.get("questions") or []
    target = next((q for q in cur_list if q.get("uid") == uid), None)
    if target is None:
        raise ValueError("未找到指定题目")

    used_here = {q.get("sourceId") or _exercises.stem_key(q.get("question", "")) for q in cur_list}
    other_var = "B" if variant == "A" else "A"
    other_qs = ((exam.get("variants") or {}).get(other_var) or {}).get("questions") or []
    used_other = {q.get("sourceId") or _exercises.stem_key(q.get("question", "")) for q in other_qs}

    include_unreviewed = bool(exam.get("includeUnreviewed"))
    ch_set = set(exam.get("chapters") or [])
    target_type = str(target.get("type") or "")
    target_ch = str(target.get("chapter") or "")
    target_kps = set(target.get("knowledge_points") or [])

    scored: list[tuple[int, int, int, dict[str, Any]]] = []
    seen_stems: set[str] = set()
    for q in pool:
        if str(q.get("type") or "") != target_type:
            continue
        if not include_unreviewed and not q.get("reviewed"):
            continue
        ch = str(q.get("chapter") or "")
        if ch_set and ch not in ch_set:
            continue
        qid = str(q.get("id") or "")
        sk = _exercises.stem_key(str(q.get("question") or ""))
        if qid in used_here or sk in used_here or (sk and sk in seen_stems):
            continue
        if sk:
            seen_stems.add(sk)
        pts = list(q.get("point_titles") or _point_titles(q))
        in_other = 1 if (qid in used_other or sk in used_other) else 0
        same_kp = 0 if (target_kps & set(pts)) else 1
        same_ch = 0 if ch == target_ch else 1
        scored.append((
            in_other,
            same_kp,
            same_ch,
            {
                "id": qid,
                "chapter": ch,
                "type": target_type,
                "question": str(q.get("question") or ""),
                "options": dict(q.get("options") or {}),
                "answer": q.get("answer"),
                "explanation": str(q.get("explanation") or ""),
                "knowledge_points": pts,
                "page": int(q.get("page") or 0),
                "usedInOtherVariant": bool(in_other),
            },
        ))
    scored.sort(key=lambda r: (r[0], r[1], r[2], r[3]["chapter"], r[3]["page"]))
    return [row[3] for row in scored[:40]]


def addition_candidates(
    exam: dict[str, Any],
    variant: str,
    pool: Sequence[dict[str, Any]],
    qtype: str = "",
) -> list[dict[str, Any]]:
    """返回可新加入当前试卷的题库候选题（自动排除本卷已用题目，优先未在另一卷出现的题目）。"""
    v_obj = (exam.get("variants") or {}).get(variant)
    if not v_obj:
        raise ValueError(f"没有 {variant} 卷")
    cur_list = v_obj.get("questions") or []
    used_here = {q.get("sourceId") or _exercises.stem_key(q.get("question", "")) for q in cur_list}
    other_var = "B" if variant == "A" else "A"
    other_qs = ((exam.get("variants") or {}).get(other_var) or {}).get("questions") or []
    used_other = {q.get("sourceId") or _exercises.stem_key(q.get("question", "")) for q in other_qs}

    include_unreviewed = bool(exam.get("includeUnreviewed"))
    ch_set = set(exam.get("chapters") or [])
    want_type = str(qtype or "").strip().lower()

    scored: list[tuple[int, int, dict[str, Any]]] = []
    seen_stems: set[str] = set()
    for q in pool:
        qt = str(q.get("type") or "")
        if want_type and qt != want_type:
            continue
        if not include_unreviewed and not q.get("reviewed"):
            continue
        ch = str(q.get("chapter") or "")
        if ch_set and ch not in ch_set:
            continue
        qid = str(q.get("id") or "")
        sk = _exercises.stem_key(str(q.get("question") or ""))
        if qid in used_here or sk in used_here or (sk and sk in seen_stems):
            continue
        if sk:
            seen_stems.add(sk)
        pts = list(q.get("point_titles") or _point_titles(q))
        in_other = 1 if (qid in used_other or sk in used_other) else 0
        type_rank = TYPE_ORDER.index(qt) if qt in TYPE_ORDER else 99
        scored.append((
            in_other,
            type_rank,
            {
                "id": qid,
                "chapter": ch,
                "type": qt,
                "question": str(q.get("question") or ""),
                "options": dict(q.get("options") or {}),
                "answer": q.get("answer"),
                "explanation": str(q.get("explanation") or ""),
                "knowledge_points": pts,
                "page": int(q.get("page") or 0),
                "usedInOtherVariant": bool(in_other),
            },
        ))
    scored.sort(key=lambda r: (r[0], r[1], r[2]["chapter"], r[2]["page"]))
    return [row[2] for row in scored[:80]]


def apply_exam_patch(
    exam: dict[str, Any],
    patch: dict[str, Any],
    pool: Sequence[dict[str, Any]],
    total_course_kps: int = 0,
) -> dict[str, Any]:
    """应用卷面修改（卷头信息、单题替换、调整顺序、修改分值、删除/新增题目）。"""
    if "title" in patch:
        t = re.sub(r"\s+", " ", str(patch.get("title") or "")).strip()[:80]
        if not t:
            raise ValueError("试卷标题不能为空")
        exam["title"] = t
    if "subtitle" in patch:
        exam["subtitle"] = str(patch.get("subtitle") or "").strip()[:80]
    if "examMode" in patch:
        exam["examMode"] = str(patch.get("examMode") or "闭卷").strip()[:20] or "闭卷"
    if "durationMinutes" in patch:
        try:
            exam["durationMinutes"] = max(15, min(300, int(patch["durationMinutes"])))
        except (TypeError, ValueError):
            raise ValueError("考试时长要是整数")

    action = str(patch.get("action") or "").strip()
    variant = str(patch.get("variant") or "A").strip().upper()
    v_obj = (exam.get("variants") or {}).get(variant)

    if action:
        if v_obj is None:
            raise ValueError(f"没有 {variant} 卷")
        qs: list[dict[str, Any]] = v_obj.get("questions") or []
        uid = str(patch.get("uid") or "").strip()

        if action == "replace":
            idx = next((i for i, q in enumerate(qs) if q.get("uid") == uid), -1)
            if idx < 0:
                raise ValueError("未找到要替换的题目")
            cand_id = str(patch.get("candidateId") or "").strip()
            cand_ch = str(patch.get("candidateChapter") or "").strip()
            hit = next(
                (q for q in pool if str(q.get("id") or "") == cand_id and (not cand_ch or q.get("chapter") == cand_ch)),
                None,
            )
            if hit is None:
                raise ValueError("未找到所选候选题")
            if str(hit.get("type") or "") != str(qs[idx].get("type") or ""):
                raise ValueError("只能替换为相同题型的题目")
            qs[idx] = _snapshot_question(hit, qs[idx].get("score", 2))
        elif action == "move":
            direction = str(patch.get("direction") or "").strip().lower()
            idx = next((i for i, q in enumerate(qs) if q.get("uid") == uid), -1)
            if idx < 0:
                raise ValueError("未找到要移动的题目")
            qtype = qs[idx].get("type")
            same_indices = [i for i, q in enumerate(qs) if q.get("type") == qtype]
            pos = same_indices.index(idx)
            if direction == "up" and pos > 0:
                swap_i = same_indices[pos - 1]
                qs[idx], qs[swap_i] = qs[swap_i], qs[idx]
            elif direction == "down" and pos + 1 < len(same_indices):
                swap_i = same_indices[pos + 1]
                qs[idx], qs[swap_i] = qs[swap_i], qs[idx]
        elif action == "score":
            idx = next((i for i, q in enumerate(qs) if q.get("uid") == uid), -1)
            if idx < 0:
                raise ValueError("未找到题目")
            try:
                sc = float(patch.get("score"))
            except (TypeError, ValueError):
                raise ValueError("分值必须是数字")
            if sc <= 0 or sc > 100:
                raise ValueError("单题分值应大于 0 且不超过 100")
            qs[idx]["score"] = _round_score(sc)
        elif action == "remove":
            before = len(qs)
            qs[:] = [q for q in qs if q.get("uid") != uid]
            if len(qs) == before:
                raise ValueError("未找到要移除的题目")
        elif action == "add":
            cand_id = str(patch.get("candidateId") or "").strip()
            cand_ch = str(patch.get("candidateChapter") or "").strip()
            hit = next(
                (q for q in pool if str(q.get("id") or "") == cand_id and (not cand_ch or q.get("chapter") == cand_ch)),
                None,
            )
            if hit is None:
                raise ValueError("未找到要加入的题目")
            try:
                sc = float(patch.get("score") or 2)
            except (TypeError, ValueError):
                sc = 2.0
            qs.append(_snapshot_question(hit, _round_score(max(0.5, min(100.0, sc)))))
        else:
            raise ValueError(f"不支持的操作：{action}")
        v_obj["questions"] = qs

    exam["updatedAt"] = time.strftime("%Y-%m-%d %H:%M:%S")
    exam["stats"] = compute_exam_stats(exam, total_course_kps=total_course_kps)
    if "A" in (exam.get("variants") or {}):
        exam["totalScore"] = exam["variants"]["A"]["totalScore"]
    return exam


# ---------------------------------------------------------------- 导出：Word 试卷 (.docx)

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


def _doc_style(style_id: str, name: str, size: int, bold: bool = False, before: int = 0,
               after: int = 80, extra: str = "", color: str = "") -> str:
    return (
        f'<w:style w:type="paragraph" w:styleId="{style_id}"'
        + (' w:default="1"' if style_id == "Normal" else "") + ">"
        f'<w:name w:val="{name}"/>'
        + ('<w:basedOn w:val="Normal"/>' if style_id != "Normal" else "")
        + f'<w:pPr><w:spacing w:before="{before}" w:after="{after}" w:line="360" w:lineRule="auto"/>{extra}</w:pPr>'
        '<w:rPr><w:rFonts w:ascii="Calibri" w:hAnsi="Calibri" w:eastAsia="宋体"/>'
        + ("<w:b/>" if bold else "")
        + (f'<w:color w:val="{color}"/>' if color else "")
        + f'<w:sz w:val="{size}"/><w:szCs w:val="{size}"/></w:rPr></w:style>')


_EXAM_STYLES = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    f'<w:styles {_W}>'
    + _doc_style("Normal", "Normal", 21)
    + _doc_style("ExamTitle", "ExamTitle", 34, bold=True, after=120, extra='<w:jc w:val="center"/>')
    + _doc_style("ExamSub", "ExamSub", 22, after=100, extra='<w:jc w:val="center"/>', color="444444")
    + _doc_style("Candidate", "Candidate", 21, before=60, after=180, extra='<w:jc w:val="center"/>')
    + _doc_style("SectionHead", "SectionHead", 24, bold=True, before=240, after=100, extra='<w:keepNext/>')
    + _doc_style("Stem", "Stem", 21, before=100, after=40, extra='<w:keepNext/>')
    + _doc_style("Option", "Option", 21, before=0, after=30, extra='<w:ind w:left="420"/>')
    + _doc_style("AnswerLine", "AnswerLine", 21, bold=True, before=40, after=40, extra='<w:ind w:left="360"/>', color="0B5D3B")
    + _doc_style("ExplainLine", "ExplainLine", 20, before=0, after=80, extra='<w:ind w:left="360"/>', color="4A5568")
    + _doc_style("MetaHint", "MetaHint", 18, before=0, after=100, extra='<w:ind w:left="360"/>', color="718096")
    + '</w:styles>')


def _p(text: str, style: str = "Normal") -> str:
    cleaned = _BAD_XML.sub("", str(text or "")).replace("\r\n", "\n")
    runs = "<w:br/>".join(f'<w:t xml:space="preserve">{escape(part)}</w:t>' for part in cleaned.split("\n"))
    return f'<w:p><w:pPr><w:pStyle w:val="{style}"/></w:pPr><w:r>{runs}</w:r></w:p>'


def _score_table_xml(groups: Sequence[tuple[str, Sequence[dict[str, Any]]]], total_score: int | float) -> str:
    """生成试卷卷头的「题号 / 满分 / 得分」汇总表。"""
    headers = ["题号"] + [f"{CN_SECTION_NUMS[i] if i < len(CN_SECTION_NUMS) else i + 1}" for i in range(len(groups))] + ["总分"]
    fulls = ["满分"] + [str(_round_score(sum(float(q.get("score") or 0) for q in qs))) for _, qs in groups] + [str(_round_score(float(total_score)))]
    blanks = ["得分"] + ["" for _ in groups] + [""]

    def _row(cells: Sequence[str], bold: bool = False) -> str:
        tcs = []
        for cell in cells:
            safe = escape(_BAD_XML.sub("", str(cell)))
            rpr = '<w:rPr><w:rFonts w:eastAsia="宋体"/><w:b/><w:sz w:val="20"/></w:rPr>' if bold else '<w:rPr><w:rFonts w:eastAsia="宋体"/><w:sz w:val="20"/></w:rPr>'
            tcs.append(
                '<w:tc><w:tcPr><w:vAlign w:val="center"/></w:tcPr>'
                '<w:p><w:pPr><w:jc w:val="center"/><w:spacing w:before="40" w:after="40"/></w:pPr>'
                f'<w:r>{rpr}<w:t xml:space="preserve">{safe}</w:t></w:r></w:p></w:tc>'
            )
        return f'<w:tr>{"".join(tcs)}</w:tr>'

    borders = (
        '<w:tblBorders>'
        '<w:top w:val="single" w:sz="6" w:space="0" w:color="333333"/>'
        '<w:bottom w:val="single" w:sz="6" w:space="0" w:color="333333"/>'
        '<w:left w:val="single" w:sz="6" w:space="0" w:color="333333"/>'
        '<w:right w:val="single" w:sz="6" w:space="0" w:color="333333"/>'
        '<w:insideH w:val="single" w:sz="4" w:space="0" w:color="666666"/>'
        '<w:insideV w:val="single" w:sz="4" w:space="0" w:color="666666"/>'
        '</w:tblBorders>'
    )
    return (
        '<w:tbl>'
        f'<w:tblPr><w:tblW w:w="9000" w:type="dxa"/><w:jc w:val="center"/>{borders}</w:tblPr>'
        + _row(headers, bold=True)
        + _row(fulls)
        + _row(blanks)
        + '</w:tbl>'
    )


def _group_variant_questions(qs: Sequence[dict[str, Any]]) -> list[tuple[str, list[dict[str, Any]]]]:
    buckets: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for q in qs:
        qtype = str(q.get("type") or "single")
        buckets[qtype].append(q)
    return [(k, buckets[k]) for k in TYPE_ORDER if buckets.get(k)]


def _pack_docx(body_parts: Sequence[str]) -> bytes:
    document = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<w:document {_W}><w:body>' + "".join(body_parts)
        + '<w:sectPr><w:pgSz w:w="11906" w:h="16838"/>'
          '<w:pgMar w:top="1300" w:right="1300" w:bottom="1300" w:left="1300" w:header="720" w:footer="720" w:gutter="0"/>'
          '</w:sectPr></w:body></w:document>')
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", _CONTENT_TYPES)
        z.writestr("_rels/.rels", _RELS)
        z.writestr("word/_rels/document.xml.rels", _DOC_RELS)
        z.writestr("word/styles.xml", _EXAM_STYLES)
        z.writestr("word/document.xml", document)
    return buf.getvalue()


def _variant_or_raise(exam: dict[str, Any], variant: str) -> tuple[str, dict[str, Any]]:
    key = str(variant or "A").strip().upper()
    v_obj = (exam.get("variants") or {}).get(key)
    if not v_obj or not (v_obj.get("questions") or []):
        raise LookupError(f"没有可导出的 {key} 卷内容")
    return key, v_obj


def export_docx_student(exam: dict[str, Any], variant: str = "A") -> bytes:
    """导出规范 Word 学生空白卷（`.docx`）。"""
    key, v_obj = _variant_or_raise(exam, variant)
    qs = v_obj["questions"]
    groups = _group_variant_questions(qs)
    suffix = f"（{v_obj.get('label') or f'{key}卷'}）" if exam.get("abMode") else ""
    total_score = v_obj.get("totalScore") or exam.get("totalScore") or 100

    body: list[str] = [_p(f"{exam.get('title', '课程考试')}{suffix}", "ExamTitle")]
    if exam.get("subtitle"):
        body.append(_p(exam["subtitle"], "ExamSub"))
    body.append(_p(
        f"考试形式：{exam.get('examMode') or '闭卷'}　　考试时长：{exam.get('durationMinutes') or 90} 分钟　　满分：{total_score} 分",
        "ExamSub",
    ))
    body.append(_p("学院：____________　专业班级：____________　姓名：____________　学号：____________", "Candidate"))
    body.append(_score_table_xml(groups, total_score))

    for sec_idx, (qtype, items) in enumerate(groups):
        cn = CN_SECTION_NUMS[sec_idx] if sec_idx < len(CN_SECTION_NUMS) else str(sec_idx + 1)
        sec_sum = _round_score(sum(float(q.get("score") or 0) for q in items))
        scores = {q.get("score") for q in items}
        per_hint = f"，每小题 {next(iter(scores))} 分" if len(scores) == 1 else ""
        label = _exercises.TYPE_LABELS.get(qtype, qtype)
        body.append(_p(f"{cn}、{label}（共 {len(items)} 小题{per_hint}，共 {sec_sum} 分）", "SectionHead"))

        for q_no, q in enumerate(items, 1):
            stem = str(q.get("question") or "").strip()
            sc = q.get("score")
            sc_tag = f"（{sc} 分）" if len(scores) > 1 or qtype == "short" else ""
            if qtype == "judge":
                body.append(_p(f"{q_no}. [    ] {stem}{sc_tag}", "Stem"))
            else:
                body.append(_p(f"{q_no}. {stem}{sc_tag}", "Stem"))
            if qtype in ("single", "multiple"):
                opts = q.get("options") or {}
                for k in "abcd":
                    val = str(opts.get(k) or "").strip()
                    if val:
                        body.append(_p(f"{k.upper()}. {val}", "Option"))
            elif qtype == "short":
                # 简答题留出清晰作答空间
                for _ in range(5):
                    body.append(_p("", "Normal"))

    return _pack_docx(body)


def export_docx_teacher(exam: dict[str, Any], variant: str = "A") -> bytes:
    """导出 Word 教师答案与评分标准卷（`.docx`）。"""
    key, v_obj = _variant_or_raise(exam, variant)
    qs = v_obj["questions"]
    groups = _group_variant_questions(qs)
    suffix = f"（{v_obj.get('label') or f'{key}卷'}）" if exam.get("abMode") else ""
    total_score = v_obj.get("totalScore") or exam.get("totalScore") or 100

    body: list[str] = [
        _p(f"{exam.get('title', '课程考试')}{suffix} — 参考答案与解析", "ExamTitle"),
        _p(f"满分：{total_score} 分　　共 {len(qs)} 题", "ExamSub"),
    ]
    for sec_idx, (qtype, items) in enumerate(groups):
        cn = CN_SECTION_NUMS[sec_idx] if sec_idx < len(CN_SECTION_NUMS) else str(sec_idx + 1)
        sec_sum = _round_score(sum(float(q.get("score") or 0) for q in items))
        label = _exercises.TYPE_LABELS.get(qtype, qtype)
        body.append(_p(f"{cn}、{label}（共 {len(items)} 小题，共 {sec_sum} 分）", "SectionHead"))
        for q_no, q in enumerate(items, 1):
            stem = str(q.get("question") or "").strip()
            body.append(_p(f"{q_no}. {stem}（{q.get('score')} 分）", "Stem"))
            if qtype in ("single", "multiple"):
                opts = q.get("options") or {}
                for k in "abcd":
                    val = str(opts.get(k) or "").strip()
                    if val:
                        body.append(_p(f"{k.upper()}. {val}", "Option"))
            body.append(_p(f"参考答案：{_exercises.answer_text(q)}", "AnswerLine"))
            exp = str(q.get("explanation") or "").strip()
            if exp:
                body.append(_p(f"解析 / 评分要点：{exp}", "ExplainLine"))
            meta_parts: list[str] = []
            if q.get("chapter"):
                meta_parts.append(str(q["chapter"]))
            if q.get("page"):
                meta_parts.append(f"第 {q['page']} 页")
            kps = [str(p) for p in (q.get("knowledge_points") or []) if str(p).strip()]
            if kps:
                meta_parts.append("知识点：" + "、".join(kps))
            if meta_parts:
                body.append(_p(" · ".join(meta_parts), "MetaHint"))

    return _pack_docx(body)


# ---------------------------------------------------------------- 导出：双向细目表 (.xlsx) & 学习通导入包

def _blueprint_matrix_rows(qs: Sequence[dict[str, Any]], total_score: int | float) -> list[list[str]]:
    header = [
        "章节", "知识点",
        "单选(题/分)", "多选(题/分)", "判断(题/分)", "填空(题/分)", "简答(题/分)",
        "小计题数", "小计分值", "分值占比",
    ]
    rows: list[list[str]] = [header]
    grouped: dict[tuple[str, str], dict[str, list[float]]] = defaultdict(lambda: {k: [0, 0.0] for k in TYPE_ORDER})
    for q in qs:
        ch = str(q.get("chapter") or "未归类")
        pts = [str(p).strip() for p in (q.get("knowledge_points") or []) if str(p).strip()]
        kp = pts[0] if pts else "（未标知识点）"
        qtype = str(q.get("type") or "single")
        if qtype not in grouped[(ch, kp)]:
            continue
        grouped[(ch, kp)][qtype][0] += 1
        grouped[(ch, kp)][qtype][1] += float(q.get("score") or 0)

    denom = max(float(total_score or 0), 0.001)
    totals = {k: [0, 0.0] for k in TYPE_ORDER}
    grand_cnt = 0
    grand_score = 0.0

    for (ch, kp), stats in sorted(grouped.items(), key=lambda x: (x[0][0], x[0][1])):
        sub_cnt = sum(int(stats[k][0]) for k in TYPE_ORDER)
        sub_score = sum(float(stats[k][1]) for k in TYPE_ORDER)
        grand_cnt += sub_cnt
        grand_score += sub_score
        for k in TYPE_ORDER:
            totals[k][0] += int(stats[k][0])
            totals[k][1] += float(stats[k][1])
        cells = [
            f"{int(stats[k][0])} / {_round_score(stats[k][1])}" if stats[k][0] else "—"
            for k in TYPE_ORDER
        ]
        rows.append([
            ch, kp, *cells,
            str(sub_cnt), str(_round_score(sub_score)), f"{sub_score / denom * 100:.1f}%",
        ])

    rows.append([
        "合计", f"共 {len(grouped)} 个知识点项",
        *[f"{int(totals[k][0])} / {_round_score(totals[k][1])}" if totals[k][0] else "—" for k in TYPE_ORDER],
        str(grand_cnt), str(_round_score(grand_score)), "100.0%",
    ])
    return rows


def export_blueprint_xlsx(exam: dict[str, Any]) -> bytes:
    """导出命题双向细目表（多工作表 `.xlsx`：概览 + A卷细目 + 可选 B卷细目）。"""
    stats = exam.get("stats") or compute_exam_stats(exam)
    overview = [
        ["项目", "内容"],
        ["试卷标题", str(exam.get("title") or "")],
        ["副标题", str(exam.get("subtitle") or "")],
        ["考试形式", str(exam.get("examMode") or "闭卷")],
        ["考试时长（分钟）", str(exam.get("durationMinutes") or 90)],
        ["试卷满分", str(exam.get("totalScore") or 100)],
        ["出卷模式", "A/B 卷" if exam.get("abMode") else "单卷"],
        ["覆盖章节", "、".join(exam.get("chapters") or [])],
    ]
    if exam.get("abMode"):
        overview.append(["A/B 卷重复题数", str(stats.get("overlapCount", 0))])
        overview.append(["A/B 卷重复率", f"{float(stats.get('overlapRate', 0)) * 100:.1f}%"])
    cov = stats.get("knowledgeCoverage") or {}
    overview.append(["覆盖知识点数", f"{cov.get('covered', 0)} / {cov.get('total', 0)}"])

    sheets: list[tuple[str, Sequence[Sequence[str]], Sequence[int] | None]] = [
        ("试卷概览", overview, (22, 60)),
    ]
    matrix_widths = (24, 28, 13, 13, 13, 13, 13, 10, 10, 10)
    variants = exam.get("variants") or {}
    for key in ("A", "B"):
        if key in variants and variants[key].get("questions"):
            label = variants[key].get("label") or f"{key}卷"
            sheets.append((
                f"{label}双向细目表",
                _blueprint_matrix_rows(variants[key]["questions"], variants[key].get("totalScore") or exam.get("totalScore") or 100),
                matrix_widths,
            ))
    return _exercises.build_xlsx_sheets(sheets, header_fill="D9EAD3")


def export_xuexitong_paper_xlsx(exam: dict[str, Any], variant: str = "A") -> bytes:
    """导出本套定稿试卷专用的学习通 20 列导入 Excel（保留试卷题序）。"""
    key, v_obj = _variant_or_raise(exam, variant)
    suffix = f"-{v_obj.get('label') or f'{key}卷'}" if exam.get("abMode") else ""
    catalog_name = f"{exam.get('title', '试卷')}{suffix}"
    return _exercises.export_xuexitong_xlsx(v_obj["questions"], catalog_name=catalog_name, preserve_order=True)


def export_xuexitong_paper_txt(exam: dict[str, Any], variant: str = "A") -> str:
    """导出本套定稿试卷专用的学习通智能导入纯文本（保留试卷题序，不附加会残留题干的分值文字）。"""
    _, v_obj = _variant_or_raise(exam, variant)
    return _exercises.export_xuexitong_txt(v_obj["questions"], preserve_order=True)


def export_xuexitong_paper_docx(exam: dict[str, Any], variant: str = "A") -> bytes:
    """导出本套定稿试卷专用的学习通 Word 智能导入 `.docx`（保留题序、解析、难度与知识点）。"""
    _, v_obj = _variant_or_raise(exam, variant)
    return _exercises.export_xuexitong_docx(v_obj["questions"], preserve_order=True)


def safe_exam_filename(title: str) -> str:
    return _SAFE_FILENAME.sub("_", str(title or "")).strip(" .") or "试卷"


def export_archive_zip(exam: dict[str, Any]) -> bytes:
    """一键打包整套试卷归档包：A/B 卷 Word 学生卷 + 答案卷 + 学习通导入文件 + 双向细目表。"""
    base = safe_exam_filename(str(exam.get("title") or "试卷"))
    variants = exam.get("variants") or {}
    keys = [k for k in ("A", "B") if k in variants and variants[k].get("questions")]
    if not keys:
        raise LookupError("试卷中没有题目")

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for key in keys:
            tag = f"-{variants[key].get('label') or f'{key}卷'}" if exam.get("abMode") else ""
            z.writestr(f"{base}{tag}-学生卷.docx", export_docx_student(exam, key))
            z.writestr(f"{base}{tag}-答案解析卷.docx", export_docx_teacher(exam, key))
            z.writestr(f"{base}{tag}-学习通导入.xlsx", export_xuexitong_paper_xlsx(exam, key))
            z.writestr(f"{base}{tag}-学习通Word导入.docx", export_xuexitong_paper_docx(exam, key))
            z.writestr(f"{base}{tag}-学习通智能导入.txt", export_xuexitong_paper_txt(exam, key).encode("utf-8"))
        z.writestr(f"{base}-命题双向细目表.xlsx", export_blueprint_xlsx(exam))
    return buf.getvalue()
