"""课程级组卷（单卷 / A·B 卷）、换题调序与全套导出测试。"""

from __future__ import annotations

import io
import json
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from unittest import mock

_TESTS = Path(__file__).resolve().parent
_BACKEND = _TESTS.parent
_SRC = _BACKEND / "src"
for _p in (_SRC, _BACKEND, _TESTS):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from lectio import exams, exercises as ex, knowledge, paths  # noqa: E402
import catalog  # noqa: E402
import test_server as ts  # noqa: E402


def _make_sample_course(out_dir: Path, chapters: int = 2, per_type: int = 6) -> list[tuple[str, Path]]:
    result: list[tuple[str, Path]] = []
    for ch in range(1, chapters + 1):
        cid = f"第{ch}章 测试章节{ch}"
        cdir = out_dir / cid
        (cdir / "notes").mkdir(parents=True, exist_ok=True)
        (cdir / "notes" / "page_001.md").write_text(f"第{ch}章讲义内容，包含核心概念与方法。", encoding="utf-8")
        (cdir / "notes" / "page_002.md").write_text(f"第{ch}章第二页讲义，包含应用与压缩原理。", encoding="utf-8")
        (cdir / "知识点.json").write_text(
            json.dumps({
                "version": 2, "source": "model",
                "sections": [{
                    "number": f"{ch}.1", "title": f"核心节{ch}", "pages": [1, 2],
                    "points": [
                        {"number": "", "title": f"概念{ch}A", "pages": [1], "brief": "基础概念"},
                        {"number": "", "title": f"原理{ch}B", "pages": [2], "brief": "核心原理"},
                    ],
                }],
            }, ensure_ascii=False),
            encoding="utf-8",
        )
        qs = []
        for i in range(per_type):
            kp = f"概念{ch}A" if i % 2 == 0 else f"原理{ch}B"
            pg = 1 if i % 2 == 0 else 2
            qs.append({
                "id": f"c{ch}s{i}", "type": "single",
                "question": f"第{ch}章单选题{i}：关于{kp}的正确描述是？",
                "options": {"a": f"选项A{i}", "b": f"选项B{i}", "c": f"选项C{i}", "d": f"选项D{i}"},
                "answer": "a", "explanation": f"解析{ch}-{i}", "knowledge_points": [kp], "page": pg, "reviewed": True,
            })
            qs.append({
                "id": f"c{ch}m{i}", "type": "multiple",
                "question": f"第{ch}章多选题{i}：以下符合{kp}的有？",
                "options": {"a": f"多A{i}", "b": f"多B{i}", "c": f"多C{i}", "d": f"多D{i}"},
                "answer": ["a", "b"], "explanation": f"多选解析{ch}-{i}", "knowledge_points": [kp], "page": pg, "reviewed": True,
            })
            qs.append({
                "id": f"c{ch}j{i}", "type": "judge",
                "question": f"第{ch}章判断题{i}：{kp}属于核心基础。",
                "options": {"a": "正确", "b": "错误"},
                "answer": "a" if i % 2 == 0 else "b", "explanation": f"判断解析{ch}-{i}", "knowledge_points": [kp], "page": pg, "reviewed": True,
            })
            qs.append({
                "id": f"c{ch}b{i}", "type": "blank",
                "question": f"第{ch}章填空题{i}：{kp}的关键参数是 ____。",
                "options": {}, "answer": [f"参数{ch}_{i}"], "explanation": f"填空解析{ch}-{i}", "knowledge_points": [kp], "page": pg, "reviewed": True,
            })
            qs.append({
                "id": f"c{ch}h{i}", "type": "short",
                "question": f"第{ch}章简答题{i}：请简述{kp}的原理与典型应用场景。",
                "options": {}, "answer": f"1. {kp}的基本原理说明要点；2. 在实际数字媒体系统中的两类典型应用与注意事项。",
                "explanation": "按原理与应用场景分点给分。", "knowledge_points": [kp], "page": pg, "reviewed": True,
            })
        ex.save(cdir, {"questions": qs, "summary": ""})
        result.append((cid, cdir))
    return result


class TestExamsCore(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.out = self.root / "output"
        self.work = self.root / ".work"
        self.chapter_dirs = _make_sample_course(self.out, chapters=2, per_type=6)
        self.pool, self.inv = exams.load_course_pool(self.chapter_dirs)
        self.ch_ids = [cid for cid, _ in self.chapter_dirs]

    def test_ab_exam_zero_overlap_and_balanced_scores(self):
        sections = [
            {"type": "single", "count": 4, "scoreEach": 5},
            {"type": "multiple", "count": 2, "scoreEach": 10},
            {"type": "judge", "count": 4, "scoreEach": 5},
            {"type": "blank", "count": 2, "scoreEach": 10},
            {"type": "short", "count": 2, "scoreEach": 10},
        ]
        exam = exams.generate_exam(
            self.pool,
            title="数字媒体技术 期末考试",
            subtitle="2026-2027 学年第一学期",
            chapters=self.ch_ids,
            sections=sections,
            total_score=100,
            ab_mode=True,
            max_overlap_rate=0.0,
            total_course_kps=self.inv["knowledgePoints"],
            seed=42,
        )
        self.assertEqual(exam["totalScore"], 100)
        self.assertEqual(exam["variants"]["A"]["totalScore"], 100)
        self.assertEqual(exam["variants"]["B"]["totalScore"], 100)
        self.assertEqual(exam["stats"]["overlapCount"], 0)
        self.assertEqual(exam["stats"]["overlapRate"], 0.0)
        self.assertEqual(len(exam["variants"]["A"]["questions"]), 14)
        self.assertEqual(len(exam["variants"]["B"]["questions"]), 14)
        # 两章都覆盖且对称
        self.assertEqual(set(exam["stats"]["variantA"]["byChapter"].keys()), set(self.ch_ids))
        self.assertEqual(set(exam["stats"]["variantB"]["byChapter"].keys()), set(self.ch_ids))

    def test_ab_exam_rejects_shortage_and_score_mismatch(self):
        with self.assertRaises(ValueError) as ctx:
            exams.generate_exam(
                self.pool, title="错分卷", chapters=self.ch_ids,
                sections=[{"type": "single", "count": 5, "scoreEach": 10}],
                total_score=100,
            )
        self.assertIn("不一致", str(ctx.exception))

        with self.assertRaises(ValueError) as ctx2:
            exams.generate_exam(
                self.pool, title="缺题卷", chapters=self.ch_ids,
                sections=[{"type": "single", "count": 10, "scoreEach": 10}],
                total_score=100, ab_mode=True, max_overlap_rate=0.0,
            )
        self.assertIn("题库数量不足", str(ctx2.exception))

    def test_replace_move_score_and_exports(self):
        sections = [
            {"type": "single", "count": 4, "scoreEach": 10},
            {"type": "blank", "count": 2, "scoreEach": 10},
            {"type": "short", "count": 2, "scoreEach": 20},
        ]
        exam = exams.generate_exam(
            self.pool, title="期中考试", chapters=self.ch_ids,
            sections=sections, total_score=100, ab_mode=True, seed=7,
        )
        first_q = exam["variants"]["A"]["questions"][0]
        cands = exams.replacement_candidates(exam, "A", first_q["uid"], self.pool)
        self.assertTrue(cands)
        # 优先排未在 B 卷出现的候选题
        non_other = [c for c in cands if not c["usedInOtherVariant"]]
        self.assertTrue(non_other)
        picked = non_other[0]

        exams.apply_exam_patch(
            exam,
            {"action": "replace", "variant": "A", "uid": first_q["uid"], "candidateId": picked["id"], "candidateChapter": picked["chapter"]},
            self.pool,
        )
        self.assertEqual(exam["variants"]["A"]["questions"][0]["sourceId"], picked["id"])
        self.assertEqual(exam["stats"]["overlapCount"], 0)

        # 下移第一道题
        uid0 = exam["variants"]["A"]["questions"][0]["uid"]
        uid1 = exam["variants"]["A"]["questions"][1]["uid"]
        exams.apply_exam_patch(exam, {"action": "move", "variant": "A", "uid": uid0, "direction": "down"}, self.pool)
        self.assertEqual(exam["variants"]["A"]["questions"][0]["uid"], uid1)

        # 导出学生卷 .docx（含得分表、不含标准答案泄题）
        stu_docx = exams.export_docx_student(exam, "A")
        with zipfile.ZipFile(io.BytesIO(stu_docx)) as z:
            doc_xml = z.read("word/document.xml").decode("utf-8")
            self.assertIn("期中考试（A卷）", doc_xml)
            self.assertIn("<w:tbl>", doc_xml)
            self.assertNotIn("参考答案：", doc_xml)

        # 导出教师答案解析卷 .docx
        tea_docx = exams.export_docx_teacher(exam, "A")
        with zipfile.ZipFile(io.BytesIO(tea_docx)) as z:
            doc_xml = z.read("word/document.xml").decode("utf-8")
            self.assertIn("参考答案与解析", doc_xml)
            self.assertIn("参考答案：", doc_xml)

        # 导出多表双向细目表 .xlsx
        bp_xlsx = exams.export_blueprint_xlsx(exam)
        with zipfile.ZipFile(io.BytesIO(bp_xlsx)) as z:
            wb = ET.fromstring(z.read("xl/workbook.xml"))
            sheets = [el.attrib["name"] for el in wb.findall(".//{http://schemas.openxmlformats.org/spreadsheetml/2006/main}sheet")]
            self.assertEqual(sheets, ["试卷概览", "A卷双向细目表", "B卷双向细目表"])

        # 导出整套归档包 .zip
        bundle = exams.export_archive_zip(exam)
        with zipfile.ZipFile(io.BytesIO(bundle)) as z:
            names = z.namelist()
            self.assertEqual(len(names), 11)
            self.assertTrue(any("A卷-学生卷.docx" in n for n in names))
            self.assertTrue(any("A卷-学习通Word导入.docx" in n for n in names))
            self.assertTrue(any("B卷-学习通导入.xlsx" in n for n in names))
            self.assertTrue(any("命题双向细目表.xlsx" in n for n in names))


class TestExamsServerApi(ts.ServerTestCase):
    def setUp(self):
        super().setUp()
        self.chapter_dirs = _make_sample_course(self.out_root, chapters=2, per_type=4)
        self.ch_ids = [cid for cid, _ in self.chapter_dirs]
        self.course = catalog.create("数字媒体技术", self.ch_ids)
        self.gid = self.course["id"]

    def post(self, url, body):
        resp = self.client.post(url, json=body)
        return resp.status_code, json.loads(resp.data.decode("utf-8"))

    def test_full_exam_api_lifecycle_and_exports(self):
        code, data = self.get_json(f"/api/catalog/courses/{self.gid}/exams")
        self.assertEqual(code, 200)
        self.assertEqual(data["courseName"], "数字媒体技术")
        self.assertEqual(data["inventory"]["reviewed"]["single"], 8)

        sections = [
            {"type": "single", "count": 3, "scoreEach": 10},
            {"type": "judge", "count": 2, "scoreEach": 10},
            {"type": "blank", "count": 2, "scoreEach": 15},
            {"type": "short", "count": 1, "scoreEach": 20},
        ]
        # 测算缺口（倍增 2 倍应提示缺口）
        code, gap = self.post(f"/api/catalog/courses/{self.gid}/exams/gaps", {
            "chapters": self.ch_ids, "sections": sections, "abMode": True, "multiplier": 2,
        })
        self.assertEqual(code, 200)
        self.assertFalse(gap["ok"])
        self.assertGreater(gap["totalShortage"], 0)

        # 生成 A/B 卷
        code, created = self.post(f"/api/catalog/courses/{self.gid}/exams/generate", {
            "title": "期末考核", "chapters": self.ch_ids, "sections": sections,
            "totalScore": 100, "abMode": True, "maxOverlapRate": 0.0,
        })
        self.assertEqual(code, 200, created)
        exam_id = created["exam"]["id"]
        self.assertEqual(created["exam"]["stats"]["overlapCount"], 0)

        # 取候选题并改卷头
        uid = created["exam"]["variants"]["A"]["questions"][0]["uid"]
        code, cands = self.get_json(f"/api/catalog/courses/{self.gid}/exams/{exam_id}/candidates?variant=A&uid={uid}")
        self.assertEqual(code, 200)
        self.assertTrue(len(cands["candidates"]) >= 1)

        code, patched = self.post(f"/api/catalog/courses/{self.gid}/exams/{exam_id}", {"title": "期末考核定稿"})
        self.assertEqual(code, 200)
        self.assertEqual(patched["exam"]["title"], "期末考核定稿")

        # 导出全部 7 种格式均返回 200 且非空
        for kind in ("student", "teacher", "blueprint", "xuexitong-xlsx", "xuexitong-docx", "xuexitong-txt", "bundle"):
            resp = self.client.get(f"/api/catalog/courses/{self.gid}/exams/{exam_id}/export?kind={kind}&variant=A")
            self.assertEqual(resp.status_code, 200, kind)
            self.assertGreater(len(resp.data), 20, kind)

        # 删除试卷
        code, deleted = self.post(f"/api/catalog/courses/{self.gid}/exams/{exam_id}", {"delete": True})
        self.assertEqual(code, 200)
        self.assertTrue(deleted["deleted"])
        self.assertEqual(deleted["exams"], [])


if __name__ == "__main__":
    unittest.main()
