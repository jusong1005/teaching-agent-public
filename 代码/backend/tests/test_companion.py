"""教学配套（`lectio.companion`：讨论话题 + 章节导学）与接口测试。"""

from __future__ import annotations

import io
import json
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

_BACKEND = Path(__file__).resolve().parent.parent
for _p in (_BACKEND / "src", _BACKEND, Path(__file__).resolve().parent):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from lectio import companion  # noqa: E402
from test_knowledge import FakeClient, _notes, _write_report  # noqa: E402

try:
    from test_server import HAS_FLASK, ServerTestCase, server
except ImportError:  # pragma: no cover
    HAS_FLASK = False
    ServerTestCase = unittest.TestCase  # type: ignore[misc,assignment]


TOPICS_REPLY = json.dumps({
    "topics": [
        {
            "title": "数字媒体如何改变信息传播方式？",
            "prompt": "结合日常生活中常见的短视频与互动媒体案例，谈谈媒质与媒介的融合带来了哪些机遇与挑战（不少于150字）。",
            "points": ["媒质与媒介"],
            "criteria": "1. 概念准确；2. 结合具体案例；3. 逻辑清晰。",
        },
        {
            "title": "多模态输入设备的工程选型权衡",
            "prompt": "如果你负责设计一套课堂互动采集系统，会优先选择哪些输入设备？请说明理由。",
            "points": ["输入设备"],
            "criteria": "1. 选型合理；2. 兼顾成本与精度。",
        },
    ]
}, ensure_ascii=False)

GUIDE_REPLY = json.dumps({
    "objectives": ["理解媒质与媒介的核心区别", "掌握数字媒体系统的硬件组成"],
    "keyPoints": ["国际电信联盟五类媒体划分", "常见输入与输出设备原理"],
    "hardPoints": ["表示媒体与显示媒体的概念边界"],
    "summary": "本章先从数字媒体的基本概念与五类媒体分类切入，再过渡到数字媒体计算机系统的软硬件体系结构，为后续音视频处理打下基础。",
    "reflectionQuestions": ["为什么说计算机既改变了信息载体也改变了传播方式？", "不同输入设备如何影响采样质量？"],
}, ensure_ascii=False)


class TestCompanionCore(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)
        _write_report(self.dir)

    def test_empty_load(self):
        data = companion.load(self.dir)
        self.assertFalse(data["hasTopics"])
        self.assertFalse(data["hasGuide"])
        self.assertEqual(data["topics"], [])

    def test_generate_and_save_topics_and_guide(self):
        r1 = companion.generate_topics(FakeClient(TOPICS_REPLY), "m", self.dir, "第1章", _notes(), count=2)
        self.assertEqual(r1["added"], 2)
        self.assertTrue(r1["companion"]["hasTopics"])
        self.assertEqual(len(r1["companion"]["topics"]), 2)

        r2 = companion.generate_guide(FakeClient(GUIDE_REPLY), "m", self.dir, "第1章", _notes())
        self.assertTrue(r2["companion"]["hasGuide"])
        self.assertEqual(len(r2["companion"]["guide"]["objectives"]), 2)

        # 保存编辑：只改 topics 不丢 guide
        edited = companion.save(self.dir, topics=[{
            "title": "自定义话题",
            "prompt": "请举例说明。",
            "points": ["媒质与媒介"],
            "criteria": "言之有理即可",
        }])
        self.assertEqual(len(edited["topics"]), 1)
        self.assertEqual(edited["topics"][0]["title"], "自定义话题")
        self.assertTrue(edited["hasGuide"])

    def test_exports_md_html_docx(self):
        companion.generate_topics(FakeClient(TOPICS_REPLY), "m", self.dir, "第1章", _notes(), count=2)
        companion.generate_guide(FakeClient(GUIDE_REPLY), "m", self.dir, "第1章", _notes())
        loaded = companion.load(self.dir)
        chapters = [("第1章 数字媒体基础", loaded)]

        t_md = companion.export_topics_md(chapters)
        self.assertIn("数字媒体如何改变信息传播方式", t_md)

        g_md = companion.export_guide_md(chapters)
        self.assertIn("## 一、学习目标", g_md)

        g_html = companion.export_guide_html(chapters)
        self.assertIn("<h3>第1章 数字媒体基础 · 章节导学</h3>", g_html)
        self.assertIn("<ul><li>理解媒质与媒介的核心区别</li>", g_html)
        self.assertNotIn("<script", g_html.lower())

        t_docx = companion.export_topics_docx("数字媒体", chapters)
        with zipfile.ZipFile(io.BytesIO(t_docx)) as zf:
            self.assertIn("数字媒体如何改变信息传播方式", zf.read("word/document.xml").decode("utf-8"))

        g_docx = companion.export_guide_docx("数字媒体", chapters)
        with zipfile.ZipFile(io.BytesIO(g_docx)) as zf:
            self.assertIn("一、学习目标", zf.read("word/document.xml").decode("utf-8"))


@unittest.skipUnless(HAS_FLASK, "没装 Flask")
class TestCompanionApi(ServerTestCase):
    def test_companion_endpoints(self):
        _, init = self.get_json("/api/courses/测试课/companion")
        self.assertFalse(init["hasTopics"])
        self.assertTrue(init["hasNotes"])

        with mock.patch.object(server, "_task_client", return_value=(FakeClient(TOPICS_REPLY), SimpleNamespace(text_model="m"))):
            r1 = self.client.post("/api/courses/测试课/companion/topics/generate", json={"count": 2})
            self.assertEqual(r1.status_code, 200, r1.data)
            self.assertEqual(r1.get_json()["added"], 2)

        with mock.patch.object(server, "_task_client", return_value=(FakeClient(GUIDE_REPLY), SimpleNamespace(text_model="m"))):
            r2 = self.client.post("/api/courses/测试课/companion/guide/generate", json={})
            self.assertEqual(r2.status_code, 200, r2.data)
            self.assertTrue(r2.get_json()["hasGuide"])

        r_html = self.client.get("/api/courses/测试课/companion/export?kind=guide&format=html")
        self.assertEqual(r_html.status_code, 200)
        self.assertIn("<h3>", r_html.data.decode("utf-8"))

        r_docx = self.client.get("/api/courses/测试课/companion/export?kind=topics&format=docx")
        self.assertEqual(r_docx.status_code, 200)
        self.assertEqual(r_docx.data[:2], b"PK")


if __name__ == "__main__":
    unittest.main()
