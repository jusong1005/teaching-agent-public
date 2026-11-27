"""填空题 / 简答题扩充、多工作表 Excel 与学习通导出前格式校验测试。"""

from __future__ import annotations

import io
import json
import sys
import unittest
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

_TESTS = Path(__file__).resolve().parent
_BACKEND = _TESTS.parent
_SRC = _BACKEND / "src"
for _p in (_SRC, _BACKEND, _TESTS):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from lectio import exercises as ex  # noqa: E402
import test_server as ts  # noqa: E402


class TestExtendedQuestionTypes(unittest.TestCase):
    def test_normalize_blank_accepts_list_and_semicolon_string(self):
        q1, err1 = ex.normalize_question(
            {
                "question": "数字音频采样需满足 ____ 定理，采样频率至少为最高频率的 ____ 倍。",
                "options": {},
                "answer": ["奈奎斯特", "2"],
                "explanation": "奈奎斯特采样定理规定采样频率不低于信号最高频率的两倍。",
                "knowledge_points": ["采样定理"],
                "page_number": "5",
            },
            "blank",
            {5},
        )
        self.assertEqual(err1, "")
        self.assertIsNotNone(q1)
        self.assertEqual(q1["type"], "blank")
        self.assertEqual(q1["options"], {})
        self.assertEqual(q1["answer"], ["奈奎斯特", "2"])

        q2, err2 = ex.normalize_question(
            {
                "question": "无损压缩和____压缩是常见的两类数据压缩方法。",
                "answer": "有损",
                "explanation": "数据压缩分为无损压缩与有损压缩。",
                "page_number": 3,
            },
            "blank",
            {3},
        )
        self.assertEqual(err2, "")
        self.assertEqual(q2["answer"], ["有损"])

    def test_normalize_blank_rejects_missing_marker_or_empty_answer(self):
        q, reason = ex.normalize_question(
            {"question": "这道题没有挖空位置", "answer": ["答案"]},
            "blank",
            {1},
        )
        self.assertIsNone(q)
        self.assertIn("空位", reason)

        q2, reason2 = ex.normalize_question(
            {"question": "这是填空题 ____", "answer": []},
            "blank",
            {1},
        )
        self.assertIsNone(q2)
        self.assertIn("答案为空", reason2)

    def test_normalize_short_question(self):
        q, err = ex.normalize_question(
            {
                "question": "简述有损压缩与无损压缩的核心区别及各自典型应用场景。",
                "options": {},
                "answer": "1. 无损压缩解压后可完全还原原始数据，适用于文本与程序文件；2. 有损压缩舍弃人耳人眼不敏感的冗余信息以换取更高压缩比，适用于音视频和图像。",
                "explanation": "按区别（4分）与应用场景（4分）分点给分。",
                "knowledge_points": ["有损压缩与无损压缩"],
                "page_number": 12,
            },
            "short",
            {12},
        )
        self.assertEqual(err, "")
        self.assertEqual(q["type"], "short")
        self.assertEqual(q["options"], {})
        self.assertIn("无损压缩", q["answer"])

        bad, reason = ex.normalize_question(
            {"question": "简述媒体的概念。", "answer": "太短"},
            "short",
            {1},
        )
        self.assertIsNone(bad)
        self.assertIn("过短", reason)

    def test_export_all_five_types_and_validate(self):
        qs = [
            {
                "id": "q1", "type": "single", "question": "数字媒体技术中媒体的核心含义是？",
                "options": {"a": "存储介质", "b": "承载信息的载体", "c": "物理线缆", "d": "显示器"},
                "answer": "b", "explanation": "媒体指承载信息的载体。", "knowledge_points": ["媒体定义"], "page": 4, "reviewed": True,
            },
            {
                "id": "q2", "type": "multiple", "question": "以下属于感觉媒体的有？",
                "options": {"a": "文本", "b": "声音", "c": "图像", "d": "磁盘"},
                "answer": ["a", "b", "c"], "explanation": "文本、声音、图像直接作用于人的感官。", "knowledge_points": ["媒体分类"], "page": 5, "reviewed": True,
            },
            {
                "id": "q3", "type": "judge", "question": "无损压缩可以完全恢复原始数据。",
                "options": {"a": "正确", "b": "错误"},
                "answer": "a", "explanation": "无损压缩不丢失任何原始信息。", "knowledge_points": ["无损压缩"], "page": 10, "reviewed": True,
            },
            {
                "id": "q4", "type": "blank", "question": "采样定理要求采样频率不低于信号最高频率的 ____ 倍。",
                "options": {}, "answer": ["2"], "explanation": "奈奎斯特采样定理。", "knowledge_points": ["采样定理"], "page": 11, "reviewed": True,
            },
            {
                "id": "q5", "type": "short", "question": "简述多媒体系统的关键特征。",
                "options": {}, "answer": "主要包括集成性、交互性、实时性与数字化四个核心特征，其中交互性是区别于传统媒体的重要标志。",
                "explanation": "答出四个特征各得2分。", "knowledge_points": ["多媒体特征"], "page": 6, "reviewed": True,
            },
        ]

        rows_xxt = ex.export_xuexitong_rows(qs, catalog_name="第1章")
        self.assertEqual(len(rows_xxt), 6)
        self.assertEqual(rows_xxt[4][0], "/第1章")
        self.assertEqual(rows_xxt[4][1], "填空题")
        self.assertEqual(rows_xxt[4][6], "")
        self.assertEqual(rows_xxt[4][11], "1")
        self.assertEqual(rows_xxt[4][12], "2")
        self.assertEqual(rows_xxt[5][1], "简答题")
        self.assertEqual(rows_xxt[5][6], "A")
        self.assertEqual(rows_xxt[5][11], "1")
        self.assertIn("集成性", rows_xxt[5][12])

        txt = ex.export_xuexitong_txt(qs)
        self.assertIn("4.【填空题】", txt)
        self.assertIn("5.【简答题】", txt)

        check = ex.validate_xuexitong_export(qs)
        self.assertTrue(check["ok"], check)
        self.assertEqual(check["total"], 5)
        self.assertEqual(check["errors"], [])

    def test_validate_catches_paren_mismatch_and_short_warning(self):
        bad_qs = [
            {
                "id": "q1", "type": "single", "question": "题干标注了错误答案（A）",
                "options": {"a": "一", "b": "二", "c": "三", "d": "四"},
                "answer": "b", "explanation": "解析", "page": 1,
            },
            {
                "id": "q2", "type": "short", "question": "简述媒体概念。",
                "options": {}, "answer": "只有十个字的简答", "explanation": "", "page": 2,
            },
        ]
        res = ex.validate_xuexitong_export(bad_qs)
        self.assertFalse(res["ok"])
        self.assertTrue(any("不一致" in e for e in res["errors"]))
        self.assertTrue(any("偏短" in w for w in res["warnings"]))

    def test_build_xlsx_sheets_creates_valid_multisheet_workbook(self):
        data = ex.build_xlsx_sheets(
            [
                ("概览/总表", [["项", "值"], ["课程", "数字媒体"]], (16, 30)),
                ("A卷双向细目表", [["章", "题数"], ["第1章", "10"]], (20, 10)),
                ("A卷双向细目表", [["重复名自动区分"], ["值"]], None),
            ],
            header_fill="D9EAD3",
        )
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            names = set(z.namelist())
            self.assertIn("xl/worksheets/sheet1.xml", names)
            self.assertIn("xl/worksheets/sheet2.xml", names)
            self.assertIn("xl/worksheets/sheet3.xml", names)
            wb = ET.fromstring(z.read("xl/workbook.xml"))
            sheet_els = wb.findall(".//{http://schemas.openxmlformats.org/spreadsheetml/2006/main}sheet")
            self.assertEqual(len(sheet_els), 3)
            titles = [el.attrib["name"] for el in sheet_els]
            self.assertEqual(len(set(titles)), 3)
            self.assertNotIn("/", titles[0])


class TestValidateEndpoint(ts.ServerTestCase):
    def test_validate_endpoint_returns_validation_summary(self):
        cdir = self.out_root / "第1章"
        cdir.mkdir(parents=True, exist_ok=True)
        (cdir / "notes").mkdir()
        (cdir / "notes" / "page_001.md").write_text("数字媒体概述", encoding="utf-8")
        ex.save(cdir, {
            "questions": [
                {
                    "id": "q1", "type": "blank", "question": "媒体的本质是 ____。",
                    "options": {}, "answer": ["信息载体"], "explanation": "基础概念。",
                    "knowledge_points": ["媒体"], "page": 1, "reviewed": True,
                }
            ],
            "summary": "",
        })
        code, payload = self.get_json("/api/courses/第1章/exercises/validate?scope=chapter")
        self.assertEqual(code, 200)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["total"], 1)


if __name__ == "__main__":
    unittest.main()
