"""四维知识图谱 v3（重点/难点/考点/思政、分类、教学目标、前置/关联、问题图谱、能力目标、Word/多Sheet Excel 导出）测试。"""

from __future__ import annotations

import io
import json
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

_BACKEND = Path(__file__).resolve().parent.parent
for _p in (_BACKEND / "src", _BACKEND, Path(__file__).resolve().parent):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from lectio import knowledge  # noqa: E402
from test_knowledge import FakeClient, GOOD_REPLY, PAGES, _notes, _write_report  # noqa: E402

try:
    from test_server import HAS_FLASK, ServerTestCase, server
except ImportError:  # pragma: no cover
    HAS_FLASK = False
    ServerTestCase = unittest.TestCase  # type: ignore[misc,assignment]


ENRICH_REPLY = json.dumps({
    "points": [
        {
            "title": "媒质与媒介",
            "tags": ["重点", "考点", "无效标签"],
            "classify": "理论",
            "goal": "能够辨析媒质与媒介的区别并结合实例说明",
            "ideology": "弘扬科学求真与严谨工程表达精神",
            "prerequisites": [],
            "related": ["媒体的五种类型"],
        },
        {
            "title": "输入设备",
            "tags": ["难点"],
            "classify": "实践",
            "goal": "能够根据采集任务合理选型输入设备",
            "ideology": "",
            "prerequisites": ["媒质与媒介"],
            "related": [],
        },
    ],
    "problemMap": [
        {
            "level": 1,
            "title": "什么是媒质与媒介？",
            "description": "引导学生区分物理载体与信息传播介质",
            "points": ["媒质与媒介"],
        },
        {
            "level": 3,
            "title": "如何针对多模态场景设计高效采集链路？",
            "description": "结合输入设备特性做综合工程权衡",
            "points": ["输入设备", "媒体的五种类型"],
        },
    ],
    "abilityTargets": [
        {
            "name": "会分析",
            "description": "能够拆解数字媒体系统的基本构成",
            "points": ["媒质与媒介", "输入设备"],
        },
    ],
}, ensure_ascii=False)


_XLSX_NS = {"s": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}


class TestKnowledgeV3(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)
        _write_report(self.dir)
        knowledge.generate(FakeClient(GOOD_REPLY), "qwen-plus", self.dir, _notes())

    def test_enrich_merges_4d_attributes_and_maps(self):
        res = knowledge.enrich(FakeClient(ENRICH_REPLY), "qwen-plus", self.dir, _notes())
        self.assertEqual(res["enrichedPoints"], 2)
        self.assertEqual(res["problems"], 2)
        self.assertEqual(res["abilities"], 1)

        loaded = knowledge.load(self.dir)
        pt0 = loaded["sections"][0]["points"][0]
        self.assertEqual(pt0["title"], "媒质与媒介")
        self.assertEqual(pt0["pages"], [4, 5])  # 原页码未丢
        self.assertEqual(pt0["tags"], ["重点", "考点"])
        self.assertEqual(pt0["classify"], "理论")
        self.assertIn("辨析", pt0["goal"])
        self.assertIn("科学求真", pt0["ideology"])
        self.assertEqual(pt0["related"], ["媒体的五种类型"])

        pt_in = loaded["sections"][1]["points"][0]
        self.assertEqual(pt_in["prerequisites"], ["媒质与媒介"])
        self.assertEqual(len(loaded["problemMap"]), 2)
        self.assertEqual(loaded["problemMap"][0]["level"], 1)
        self.assertEqual(loaded["abilityTargets"][0]["name"], "会分析")

    def test_save_persists_4d_and_preserves_maps_when_omitted(self):
        knowledge.enrich(FakeClient(ENRICH_REPLY), "qwen-plus", self.dir, _notes())
        cur = knowledge.load(self.dir)
        cur["sections"][0]["points"][0]["tags"] = ["重点", "思政"]
        saved = knowledge.save(self.dir, cur["sections"])
        self.assertEqual(saved["sections"][0]["points"][0]["tags"], ["重点", "思政"])
        self.assertEqual(len(saved["problemMap"]), 2)
        self.assertEqual(len(saved["abilityTargets"]), 1)

    def test_exports_include_4d_sheets_xmind_notes_and_docx(self):
        knowledge.enrich(FakeClient(ENRICH_REPLY), "qwen-plus", self.dir, _notes())
        ch = knowledge.chapter_payload(self.dir, "第1章 数字媒体技术基础")

        # 1. 多 Sheet Excel
        xlsx = knowledge.build_xlsx("数字媒体技术", [ch])
        with zipfile.ZipFile(io.BytesIO(xlsx)) as zf:
            wb = ET.fromstring(zf.read("xl/workbook.xml"))
            sheet_names = [s.attrib["name"] for s in wb.findall(".//s:sheet", _XLSX_NS)]
            self.assertEqual(sheet_names, ["知识图谱", "四维属性与思政", "问题图谱", "能力目标"])
            sheet1 = ET.fromstring(zf.read("xl/worksheets/sheet1.xml"))
            rows = [
                [c.findtext("s:is/s:t", default="", namespaces=_XLSX_NS) for c in r.findall("s:c", _XLSX_NS)]
                for r in sheet1.findall(".//s:sheetData/s:row", _XLSX_NS)
            ]
            # 第 1 行知识点带出关联知识点和标签
            self.assertEqual(rows[1][4], "媒体的五种类型")
            self.assertEqual(rows[1][5], "重点、考点")

        # 2. XMind notes 含四维属性
        xm = knowledge.build_xmind("数字媒体技术", [ch])
        with zipfile.ZipFile(io.BytesIO(xm)) as zf:
            text = zf.read("content.json").decode("utf-8")
            self.assertIn("分类：理论", text)
            self.assertIn("教学目标：", text)
            self.assertIn("课程思政：", text)

        # 3. Word 汇总文档
        docx = knowledge.build_docx("数字媒体技术", [ch])
        with zipfile.ZipFile(io.BytesIO(docx)) as zf:
            doc = zf.read("word/document.xml").decode("utf-8")
            self.assertIn("四维知识图谱汇总", doc)
            self.assertIn("三级问题图谱", doc)
            self.assertIn("能力目标矩阵", doc)
            self.assertIn("课程思政融入汇总", doc)


@unittest.skipUnless(HAS_FLASK, "没装 Flask")
class TestKnowledgeV3Api(ServerTestCase):
    def test_enrich_and_docx_export_endpoints(self):
        # 先生成基础知识点
        gen_reply = json.dumps({"sections": [{"section": "本章", "points": [
            {"name": "媒质与媒介", "pages": [1]},
            {"name": "输入设备", "pages": [2]},
        ]}]}, ensure_ascii=False)
        with mock.patch.object(server, "_task_client", return_value=(FakeClient(gen_reply), SimpleNamespace(text_model="m"))):
            r1 = self.client.post("/api/courses/测试课/knowledge/generate", json={})
            self.assertEqual(r1.status_code, 200, r1.data)

        with mock.patch.object(server, "_task_client", return_value=(FakeClient(ENRICH_REPLY), SimpleNamespace(text_model="m"))):
            r2 = self.client.post("/api/courses/测试课/knowledge/enrich", json={})
            self.assertEqual(r2.status_code, 200, r2.data)
            body = r2.get_json()
            self.assertEqual(body["enrichedPoints"], 2)
            self.assertEqual(len(body["knowledge"]["problemMap"]), 2)

        r3 = self.client.get("/api/courses/测试课/export/knowledge?format=docx&scope=chapter")
        self.assertEqual(r3.status_code, 200)
        self.assertTrue(r3.data[:2] == b"PK")

        # 只保存 problemMap / abilityTargets 也可正常更新
        r4 = self.client.post(
            "/api/courses/测试课/knowledge",
            json={"abilityTargets": [{"name": "会创新", "description": "能提出新方案", "points": ["媒质与媒介"]}]},
        )
        self.assertEqual(r4.status_code, 200)
        self.assertEqual(r4.get_json()["abilityTargets"][0]["name"], "会创新")


if __name__ == "__main__":
    unittest.main()
