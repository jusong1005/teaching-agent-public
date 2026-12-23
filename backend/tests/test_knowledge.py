"""知识点（`lectio.knowledge`）与 `/api/courses/<章>/knowledge*` 的测试。

知识图谱的层级是 课程 → 章 → 节 → 知识点。节从课件的标题编号读（不调模型），
知识点由模型按节从讲义里抽，每个知识点写出对应的页码，可以有空知识点。
页面文字照着样例课件「第1章 数字媒体技术基础」的文字层写（节标题竖排、小节标题和名字连在一行）。
模型一律用假的，不联网、不花钱。
"""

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
from lectio.llm import BudgetExceeded  # noqa: E402

PAGES = [
    (1, "数字媒体应用技术\n高等学校计算机类特色教材"),
    (2, "数字媒体应用技术\n第一章：数字媒体技术基础\n第二章：数字音频处理技术"),
    (3, "本章内容\n1.1\n数字媒体技术\n概述\n数字媒体技术始于20世纪80年代，它融合了计算机技术和通信技术。"),
    (4, "1.1.1数字媒体的概念\n媒质与媒介"),
    (5, "国际电信联盟按承载方式分类\n采样率 44.1kHz，数据量 2.26MB"),
    (6, "1.1.2数字媒体与多媒体\n区别"),
    (7, "1.2\n数字媒体计算\n机系统\n由硬件系统和软件系统组成，实现信息的获取、编辑和存储。"),
    (8, "1.2.1 硬件系统\n1.2.2 软件系统"),
    (9, "1.2.1硬件系统\n输入设备"),
    (10, "1.2.1.1 输入设备\n键盘、扫描仪"),
    (11, "数字媒体应用技术\n第一章：数字媒体技术基础"),
]


class FakeClient:
    """按顺序吐回复的假模型；`spent_cny` 与真的客户端同名。"""

    def __init__(self, *replies):
        self.replies = list(replies)
        self.calls = []
        self.spent_cny = 0.012

    def chat(self, model, messages, **kwargs):
        self.calls.append(messages)
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


GOOD_REPLY = json.dumps({"sections": [
    {"section": "1.1", "points": [
        {"name": "媒质与媒介", "pages": [4], "brief": "存储实体与信息载体的区别"},
        {"name": "媒体的五种类型", "pages": [5, 99], "brief": "感觉、表示、显示、存储、传输"},
        {"name": "媒质与媒介", "pages": [5]},                   # 同名：合并页码
        {"name": "数字媒体技术趋势", "pages": [], "brief": "只在目录里提到"},
    ]},
    {"section": "1.2", "points": [{"name": "输入设备", "pages": [9, 10]}]},
    {"section": "9.9", "points": [{"name": "不存在的节", "pages": [1]}]},
]}, ensure_ascii=False)


def _write_report(directory: Path, pages=PAGES) -> None:
    report = {"pages": [{"index": i, "raw_text": t} for i, t in pages]}
    (directory / "report.json").write_text(json.dumps(report, ensure_ascii=False), encoding="utf-8")


def _notes(pages=PAGES):
    return [SimpleNamespace(index=i, text=f"第 {i} 页讲义：{t}") for i, t in pages]


class TestHeadings(unittest.TestCase):
    def test_title_on_same_line(self):
        self.assertEqual(knowledge.headings("1.1.1数字媒体的概念\n正文"), [("1.1.1", "数字媒体的概念")])

    def test_stacked_title_joined(self):
        """节标题竖排：编号单独一行，名字拆在下面两行。"""
        self.assertEqual(knowledge.headings(PAGES[2][1]), [("1.1", "数字媒体技术概述")])
        self.assertEqual(knowledge.headings(PAGES[6][1]), [("1.2", "数字媒体计算机系统")])

    def test_decimals_are_not_headings(self):
        self.assertEqual(knowledge.headings(PAGES[4][1]), [])

    def test_fourth_level_truncated(self):
        self.assertEqual(knowledge.headings("1.2.1.1 输入设备"), [("1.2.1", "")])

    def test_chinese_separator_and_bullet_headings(self):
        raw = "• 2.1、程序设计语言发展历史\n▪ 2.2：编译与解释\n2.3 - 面向过程\n2.4. Python 概述"
        self.assertEqual(
            knowledge.headings(raw),
            [
                ("2.1", "程序设计语言发展历史"),
                ("2.2", "编译与解释"),
                ("2.3", "面向过程"),
                ("2.4", "Python 概述"),
            ],
        )


class TestOutline(unittest.TestCase):
    def setUp(self):
        self.sections = knowledge.outline(PAGES)

    def test_sections_are_two_level(self):
        self.assertEqual([(s["number"], s["title"]) for s in self.sections],
                         [("1.1", "数字媒体技术概述"), ("1.2", "数字媒体计算机系统")])

    def test_section_pages_cover_subsections(self):
        self.assertEqual(self.sections[0]["pages"], [3, 4, 5, 6])
        self.assertEqual(self.sections[1]["pages"], [7, 8, 9, 10])

    def test_subsections_kept_as_hints(self):
        subs = {p["number"]: p for p in self.sections[1]["subs"]}
        self.assertEqual(subs["1.2.1"]["pages"], [9, 10])
        self.assertEqual(subs["1.2.2"]["pages"], [])

    def test_no_headings_whole_chapter(self):
        self.assertEqual(knowledge.outline([(1, "封面"), (2, "正文")]), [])
        base = knowledge._base_sections([(1, "封面"), (2, "正文")])
        self.assertEqual(base[0]["title"], knowledge.WHOLE_CHAPTER)
        self.assertEqual(base[0]["pages"], [1, 2])

    def test_chinese_numeral_sections_fallback(self):
        """无 1.1 数字编号时，自动按「一、/二、/...」划分大节并跳过封面与多节目录页。"""
        cn_pages = [
            (1, "时事报告"),
            (2, "第四讲"),
            (3, "目录\n一、绿色转型意义重大\n二、绿色中国成绩亮眼\n三、绿色发展任重道远"),
            (4, "一、绿色转型意义重大\n核心要义"),
            (5, "生态文明建设成效显著"),
            (6, "二、绿色中国成绩亮眼\n能源转型加快"),
            (7, "三、绿色发展任重道远\n把握历史机遇"),
        ]
        secs = knowledge.outline(cn_pages)
        self.assertEqual(
            [(s["number"], s["title"], s["pages"]) for s in secs],
            [
                ("一", "绿色转型意义重大", [4, 5]),
                ("二", "绿色中国成绩亮眼", [6]),
                ("三", "绿色发展任重道远", [7]),
            ],
        )

    def test_chinese_di_sections_with_stacked_title(self):
        di_pages = [
            (1, "第一节\n导论"),
            (2, "课程定位与学习目标"),
            (3, "第2部分：实践路径"),
        ]
        secs = knowledge.outline(di_pages)
        self.assertEqual(
            [(s["number"], s["title"], s["pages"]) for s in secs],
            [
                ("第一节", "导论", [1, 2]),
                ("第2部分", "实践路径", [3]),
            ],
        )

    def test_arabic_sections_take_precedence_over_chinese_bullets(self):
        mixed = [
            (1, "1.1 概述\n正文"),
            (2, "一、技术特点\n二、发展趋势"),
            (3, "1.2 原理\n细节"),
        ]
        secs = knowledge.outline(mixed)
        self.assertEqual([(s["number"], s["title"]) for s in secs], [("1.1", "概述"), ("1.2", "原理")])

    def test_bulleted_decimal_literal_not_treated_as_section(self):
        """正文列表中的孤立小数例子 `• 1.1` 不应误认成 `1.1` 节标题。"""
        bullet_slide = "• 浮点数（小数）float\n• 1.1\n• 复数 complex"
        self.assertEqual(knowledge.headings(bullet_slide), [])
        secs = knowledge.outline([
            (1, "2.5、语言基本要素"),
            (2, bullet_slide),
        ])
        self.assertEqual([(s["number"], s["title"], s["pages"]) for s in secs],
                         [("2.5", "语言基本要素", [1, 2])])


class TestParsePoints(unittest.TestCase):
    def setUp(self):
        self.sections = knowledge.outline(PAGES)

    def test_points_cleaned_merged_and_unknown_sections_dropped(self):
        result = knowledge.parse_points("```json\n" + GOOD_REPLY + "\n```", self.sections, 11)
        first = result[0]["points"]
        self.assertEqual([p["title"] for p in first], ["媒质与媒介", "媒体的五种类型", "数字媒体技术趋势"])
        self.assertEqual(first[0]["pages"], [4, 5])               # 合并
        self.assertEqual(first[1]["pages"], [5])                  # 99 超出页数
        self.assertEqual(first[2]["pages"], [])                   # 空知识点留着
        self.assertEqual(result[1]["points"][0]["title"], "输入设备")
        self.assertEqual(len(result), 2)                          # 9.9 丢掉

    def test_parse_points_matches_chinese_section_variants(self):
        cn_secs = [
            {"number": "一", "title": "绿色转型意义重大", "pages": [4, 5], "points": []},
            {"number": "二", "title": "绿色中国成绩亮眼", "pages": [6], "points": []},
            {"number": "三", "title": "绿色发展任重道远", "pages": [7], "points": []},
        ]
        reply = json.dumps({"sections": [
            {"section": "一", "points": [{"name": "绿色转型定位", "pages": [4]}]},
            {"section": "二、", "points": [{"name": "能源绿色转型", "pages": [6]}]},
            {"section": "三、绿色发展任重道远", "points": [{"name": "碳达峰碳中和目标", "pages": [7]}]},
        ]}, ensure_ascii=False)
        res = knowledge.parse_points(reply, cn_secs, 7)
        self.assertEqual([len(s["points"]) for s in res], [1, 1, 1])

    def test_bad_json_raises(self):
        with self.assertRaises(ValueError):
            knowledge.parse_points("不是 JSON", self.sections, 11)


class TestStorageAndGenerate(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)
        _write_report(self.dir)

    def test_load_before_generation_has_sections_only(self):
        data = knowledge.load(self.dir)
        self.assertEqual(data["source"], "auto")
        self.assertEqual(data["pages"], 11)
        self.assertEqual([s["points"] for s in data["sections"]], [[], []])
        self.assertEqual(data["loose"], [1, 2, 11])

    def test_generate_writes_file(self):
        client = FakeClient("先说两句再给 JSON " + GOOD_REPLY)
        result = knowledge.generate(client, "qwen-plus", self.dir, _notes())
        self.assertEqual(result["points"], 4)
        data = result["knowledge"]
        self.assertEqual(data["source"], "model")
        self.assertEqual(data["model"], "qwen-plus")
        self.assertTrue((self.dir / knowledge.FILE_NAME).exists())
        prompt = client.calls[0][1]["content"]
        self.assertIn("节 1.1：1.1 数字媒体技术概述（第 3–6 页）", prompt)
        self.assertIn("小节标题：1.2.1 硬件系统（第 9–10 页）；1.2.2 软件系统", prompt)
        self.assertIn("不属于任何节的页：第 1–2、11 页", prompt)
        self.assertIn("【第 4 页】", prompt)

    def test_generate_retries_once_on_bad_json(self):
        client = FakeClient("坏的", GOOD_REPLY)
        knowledge.generate(client, "m", self.dir, _notes())
        self.assertEqual(len(client.calls), 2)
        self.assertIn("仅输出 JSON", client.calls[1][-1]["content"])

    def test_generate_failure_keeps_old_file(self):
        knowledge.save(self.dir, [{"number": "1.1", "title": "概述", "pages": [3], "points": [{"title": "老的", "pages": []}]}])
        with self.assertRaises(RuntimeError):
            knowledge.generate(FakeClient("坏的", "还是坏的"), "m", self.dir, _notes())
        self.assertEqual(knowledge.load(self.dir)["sections"][0]["points"][0]["title"], "老的")
        with self.assertRaises(BudgetExceeded):
            knowledge.generate(FakeClient(BudgetExceeded("超了")), "m", self.dir, _notes())

    def test_save_marks_edited_and_reset(self):
        knowledge.generate(FakeClient(GOOD_REPLY), "qwen-plus", self.dir, _notes())
        data = knowledge.save(self.dir, [
            {"number": "1.1", "title": "概述", "pages": [3, 4], "points": [
                {"title": "数据压缩", "pages": [], "brief": "老师加的空知识点"},
                {"title": "", "pages": [4]},                         # 没名字：丢掉
            ]},
        ])
        self.assertEqual(data["source"], "edited")
        self.assertEqual(data["model"], "qwen-plus")                 # 生成信息留着
        self.assertEqual(data["sections"][0]["points"], [
            {"number": "", "title": "数据压缩", "pages": [], "brief": "老师加的空知识点"}])
        self.assertEqual(knowledge.reset(self.dir)["source"], "auto")

    def test_text_layer_when_only_preflighted(self):
        (self.dir / "report.json").unlink()
        layer = "# 测试（文字层抽取结果）\n\n" + "".join(
            f"\n---\n\n## 第 {i} 页 \n\n- 字符数：{len(t)}\n- 图片：`Slide{i:03d}.png`\n\n{t}\n" for i, t in PAGES
        )
        (self.dir / "文字层.md").write_text(layer, encoding="utf-8")
        data = knowledge.load(self.dir)
        self.assertEqual(data["pages"], 11)
        self.assertEqual(data["sections"][0]["pages"], [3, 4, 5, 6])


_XMIND_NS = {"x": "urn:xmind:xmap:xmlns:content:2.0"}
_MANIFEST_NS = {"m": "urn:xmind:xul:manifest:xmlns"}
_XLSX_NS = {"s": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}


def _sample_chapters():
    return [
        {
            "title": "第1章 数字媒体技术基础",
            "sections": [
                {
                    "number": "1.1",
                    "title": "数字媒体技术概述",
                    "pages": [3, 4, 5, 6],
                    "points": [
                        {"number": "", "title": "媒质与媒介", "pages": [4, 5], "brief": "存储实体与信息载体的区别"},
                        {"number": "", "title": "数字媒体技术趋势", "pages": [], "brief": "只在目录里提到"},
                    ],
                },
                {
                    "number": "1.2",
                    "title": "数字媒体计算机系统",
                    "pages": [7, 8, 9, 10],
                    "points": [
                        {"number": "", "title": "输入设备", "pages": [9, 10], "brief": ""},
                        {"number": "", "title": "核心概念", "pages": [], "brief": ""},
                    ],
                },
            ],
            "loose": [1, 2, 11],
        },
        {
            "title": "第2章 数字音频处理技术",
            "sections": [
                {"number": "", "title": "音频基础", "pages": [1, 2], "points": []},
                {"number": "", "title": "", "pages": [3], "points": [{"title": "采样定理", "pages": [3], "brief": "奈奎斯特"}]},
            ],
            "loose": [],
        },
    ]


class TestChapterPayloadAndFormats(unittest.TestCase):
    def test_export_constants(self):
        self.assertEqual(knowledge.XMIND_MIME, "application/vnd.xmind.workbook")
        self.assertEqual(knowledge.EXPORT_FORMATS, {
            "xmind": "application/octet-stream",
            "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        })

    def test_chapter_payload_loads_outline_and_saved_points(self):
        with tempfile.TemporaryDirectory() as tmp:
            ch_dir = Path(tmp) / "ch01"
            ch_dir.mkdir()
            _write_report(ch_dir)

            auto = knowledge.chapter_payload(ch_dir)
            self.assertEqual(auto["title"], "ch01")
            self.assertEqual(len(auto["sections"]), 2)
            self.assertEqual(auto["sections"][0]["points"], [])
            self.assertEqual(auto["loose"], [1, 2, 11])

            knowledge.generate(FakeClient(GOOD_REPLY), "qwen-plus", ch_dir, _notes())
            named = knowledge.chapter_payload(ch_dir, title="第1章 概论")
            self.assertEqual(named["title"], "第1章 概论")
            self.assertEqual(named["sections"][0]["points"][0]["title"], "媒质与媒介")

    def test_preserve_point_extras_survives_rename_via_orig_title(self):
        prev = [
            {
                "number": "1.1",
                "title": "统计学习框架",
                "pages": [2],
                "points": [
                    {
                        "number": "1.1.1",
                        "title": "旧知识点名称",
                        "brief": "原说明",
                        "pages": [2],
                        "tags": ["重点", "考点"],
                        "goal": "掌握泛化界推导",
                        "ideology": "严谨治学",
                        "prerequisites": ["概率论基础"],
                        "related": ["正则化"],
                    }
                ],
            }
        ]
        edited = [
            {
                "number": "1.1",
                "title": "统计学习框架",
                "pages": [2],
                "points": [
                    {
                        "number": "1.1.1",
                        "title": "经验风险与结构风险",
                        "origTitle": "旧知识点名称",
                        "brief": "新说明",
                        "pages": [2],
                    }
                ],
            }
        ]
        merged = knowledge._preserve_point_extras(edited, prev)
        pt = merged[0]["points"][0]
        self.assertEqual(pt["title"], "经验风险与结构风险")
        self.assertNotIn("origTitle", pt)
        self.assertEqual(pt["tags"], ["重点", "考点"])
        self.assertEqual(pt["goal"], "掌握泛化界推导")
        self.assertEqual(pt["ideology"], "严谨治学")
        self.assertEqual(pt["prerequisites"], ["概率论基础"])
        self.assertEqual(pt["related"], ["正则化"])


class TestExportXMind(unittest.TestCase):
    def _unpack(self, raw: bytes):
        with zipfile.ZipFile(io.BytesIO(raw)) as zf:
            names = set(zf.namelist())
            xml_root = ET.fromstring(zf.read("content.xml"))
            manifest_xml = ET.fromstring(zf.read("META-INF/manifest.xml"))
            content_json = json.loads(zf.read("content.json").decode("utf-8"))
            metadata_json = json.loads(zf.read("metadata.json").decode("utf-8"))
            manifest_json = json.loads(zf.read("manifest.json").decode("utf-8"))
        return names, xml_root, manifest_xml, content_json, metadata_json, manifest_json

    def test_single_chapter_dual_format_structure(self):
        ch1 = _sample_chapters()[0]
        raw = knowledge.build_xmind("整门课", [ch1])
        names, xml_root, manifest_xml, content_json, metadata_json, manifest_json = self._unpack(raw)

        self.assertEqual(names, {"content.xml", "META-INF/manifest.xml", "content.json", "metadata.json", "manifest.json"})
        self.assertEqual(metadata_json, {"creator": {"name": "Lectio", "version": "0.1"}})
        self.assertEqual(manifest_json, {"file-entries": {"content.json": {}, "metadata.json": {}}})

        entries = {
            e.attrib["full-path"]: e.attrib["media-type"]
            for e in manifest_xml.findall("m:file-entry", _MANIFEST_NS)
        }
        self.assertEqual(entries, {"content.xml": "text/xml", "META-INF/": ""})

        # XML 层级与标题
        self.assertEqual(xml_root.attrib.get("version"), "2.0")
        sheet = xml_root.find("x:sheet", _XMIND_NS)
        self.assertIsNotNone(sheet)
        self.assertEqual(sheet.attrib.get("theme"), "default")
        self.assertEqual(sheet.findtext("x:title", namespaces=_XMIND_NS), "第1章 数字媒体技术基础")

        root_topic = sheet.find("x:topic", _XMIND_NS)
        self.assertEqual(root_topic.findtext("x:title", namespaces=_XMIND_NS), "第1章 数字媒体技术基础")
        sec_topics = root_topic.findall("x:children/x:topics[@type='attached']/x:topic", _XMIND_NS)
        self.assertEqual([t.findtext("x:title", namespaces=_XMIND_NS) for t in sec_topics],
                         ["1.1 数字媒体技术概述", "1.2 数字媒体计算机系统"])

        sec1_pts = sec_topics[0].findall("x:children/x:topics[@type='attached']/x:topic", _XMIND_NS)
        self.assertEqual([t.findtext("x:title", namespaces=_XMIND_NS) for t in sec1_pts],
                         ["媒质与媒介", "数字媒体技术趋势"])
        self.assertEqual(sec1_pts[0].findtext("x:notes/x:plain", namespaces=_XMIND_NS),
                         "讲义第 4–5 页\n存储实体与信息载体的区别")
        self.assertEqual(sec1_pts[1].findtext("x:notes/x:plain", namespaces=_XMIND_NS), "只在目录里提到")

        sec2_pts = sec_topics[1].findall("x:children/x:topics[@type='attached']/x:topic", _XMIND_NS)
        self.assertEqual(sec2_pts[0].findtext("x:notes/x:plain", namespaces=_XMIND_NS), "讲义第 9–10 页")
        self.assertIsNone(sec2_pts[1].find("x:notes", _XMIND_NS))

        # JSON 层级、精确标题与备注一致性
        self.assertEqual(len(content_json), 1)
        j_sheet = content_json[0]
        self.assertEqual((j_sheet["class"], j_sheet["title"]), ("sheet", "第1章 数字媒体技术基础"))
        j_root = j_sheet["rootTopic"]
        self.assertEqual((j_root["class"], j_root["title"]), ("topic", "第1章 数字媒体技术基础"))
        j_secs = j_root["children"]["attached"]
        self.assertEqual([s["title"] for s in j_secs], ["1.1 数字媒体技术概述", "1.2 数字媒体计算机系统"])
        j_pts = j_secs[0]["children"]["attached"]
        self.assertEqual([p["title"] for p in j_pts], ["媒质与媒介", "数字媒体技术趋势"])
        self.assertEqual(j_pts[0]["notes"], {"plain": {"content": "讲义第 4–5 页\n存储实体与信息载体的区别"}})
        self.assertEqual(j_pts[1]["notes"], {"plain": {"content": "只在目录里提到"}})
        self.assertNotIn("notes", j_secs[1]["children"]["attached"][1])

    def test_single_chapter_falls_back_to_root_title(self):
        ch = {**_sample_chapters()[0], "title": ""}
        _, xml_root, _, content_json, _, _ = self._unpack(knowledge.build_xmind("数字媒体技术", [ch]))
        self.assertEqual(xml_root.findtext("x:sheet/x:topic/x:title", namespaces=_XMIND_NS), "数字媒体技术")
        self.assertEqual(content_json[0]["rootTopic"]["title"], "数字媒体技术")

    def test_multi_chapter_hierarchy(self):
        chapters = _sample_chapters()
        _, xml_root, _, content_json, _, _ = self._unpack(knowledge.build_xmind("数字媒体应用技术", chapters))

        j_root = content_json[0]["rootTopic"]
        self.assertEqual(j_root["title"], "数字媒体应用技术")
        j_chapters = j_root["children"]["attached"]
        self.assertEqual([c["title"] for c in j_chapters], ["第1章 数字媒体技术基础", "第2章 数字音频处理技术"])
        j_ch2_secs = j_chapters[1]["children"]["attached"]
        self.assertEqual([s["title"] for s in j_ch2_secs], ["音频基础", knowledge.WHOLE_CHAPTER])
        self.assertNotIn("children", j_ch2_secs[0])
        self.assertEqual(j_ch2_secs[1]["children"]["attached"][0]["title"], "采样定理")

        xml_ch_titles = [
            t.findtext("x:title", namespaces=_XMIND_NS)
            for t in xml_root.findall("x:sheet/x:topic/x:children/x:topics/x:topic", _XMIND_NS)
        ]
        self.assertEqual(xml_ch_titles, ["第1章 数字媒体技术基础", "第2章 数字音频处理技术"])

    def test_xml_special_and_control_chars_sanitized(self):
        ch = {
            "title": "第1章 <基础>\x00&\x07测试",
            "sections": [{
                "number": "1.1",
                "title": "概念 & \"原理\"",
                "pages": [1],
                "points": [{
                    "title": "A < B & C > D\x0b\x1f",
                    "pages": [1],
                    "brief": "说明\x00：a < b & 'c'\n第二行\x08",
                }],
            }],
        }
        _, xml_root, _, content_json, _, _ = self._unpack(knowledge.build_xmind("课程", [ch]))
        pt_xml = xml_root.find(".//x:children/x:topics/x:topic/x:children/x:topics/x:topic", _XMIND_NS)
        self.assertEqual(pt_xml.findtext("x:title", namespaces=_XMIND_NS), "A < B & C > D")
        self.assertEqual(pt_xml.findtext("x:notes/x:plain", namespaces=_XMIND_NS), "讲义第 1 页\n说明：a < b & 'c'\n第二行")
        self.assertEqual(content_json[0]["rootTopic"]["title"], "第1章 <基础>&测试")
        self.assertEqual(content_json[0]["rootTopic"]["children"]["attached"][0]["title"], '1.1 概念 & "原理"')

    def test_empty_raises_value_error(self):
        with self.assertRaises(ValueError):
            knowledge.build_xmind("课程", [])
        with self.assertRaises(ValueError):
            knowledge.build_xmind("课程", [{"title": "第1章", "sections": []}])


class TestExportXlsx(unittest.TestCase):
    def test_export_rows_headers_multi_chapter_and_section_only_fallback(self):
        rows = knowledge.export_rows(_sample_chapters())
        self.assertEqual(rows[0], ["章节", "一级分类（节）", "知识点名称", "前置知识点", "关联知识点", "标签", "知识点简介", "对应PPT页码"])
        self.assertEqual(rows[1], ["第1章 数字媒体技术基础", "1.1 数字媒体技术概述", "媒质与媒介", "", "", "", "存储实体与信息载体的区别", "4–5"])
        self.assertEqual(rows[2], ["第1章 数字媒体技术基础", "1.1 数字媒体技术概述", "数字媒体技术趋势", "", "", "", "只在目录里提到", ""])
        self.assertEqual(rows[3], ["第1章 数字媒体技术基础", "1.2 数字媒体计算机系统", "输入设备", "", "", "", "", "9–10"])
        self.assertEqual(rows[4], ["第1章 数字媒体技术基础", "1.2 数字媒体计算机系统", "核心概念", "", "", "", "", ""])
        # 第2章：只有节没有知识点时输出占位行；节号与标题都空时退回 WHOLE_CHAPTER
        self.assertEqual(rows[5], ["第2章 数字音频处理技术", "音频基础", "", "", "", "", "", "1–2"])
        self.assertEqual(rows[6], ["第2章 数字音频处理技术", knowledge.WHOLE_CHAPTER, "采样定理", "", "", "", "奈奎斯特", "3"])
        self.assertEqual(len(rows), 7)

    def test_build_xlsx_valid_archive_and_cells(self):
        chapters = _sample_chapters()
        chapters[0]["sections"][0]["points"][0]["brief"] = "A & B < C\x00"
        raw = knowledge.build_xlsx("课程", chapters)

        with zipfile.ZipFile(io.BytesIO(raw)) as zf:
            names = set(zf.namelist())
            self.assertIn("xl/workbook.xml", names)
            self.assertIn("xl/worksheets/sheet1.xml", names)
            wb = ET.fromstring(zf.read("xl/workbook.xml"))
            sheet_xml = ET.fromstring(zf.read("xl/worksheets/sheet1.xml"))

        sheet_el = wb.find(".//s:sheet", _XLSX_NS)
        self.assertIsNotNone(sheet_el)
        self.assertEqual(sheet_el.attrib.get("name"), "知识图谱")

        parsed_rows = [
            [cell.findtext("s:is/s:t", default="", namespaces=_XLSX_NS) for cell in row.findall("s:c", _XLSX_NS)]
            for row in sheet_xml.findall(".//s:sheetData/s:row", _XLSX_NS)
        ]
        self.assertEqual(parsed_rows, knowledge.export_rows(chapters))
        self.assertEqual(parsed_rows[1][6], "A & B < C")


try:
    from test_server import HAS_FLASK, ServerTestCase, server
except ImportError:  # pragma: no cover
    HAS_FLASK = False
    ServerTestCase = unittest.TestCase  # type: ignore[misc,assignment]


@unittest.skipUnless(HAS_FLASK, "没装 Flask")
class TestKnowledgeApi(ServerTestCase):
    def test_detail_carries_knowledge(self):
        _, data = self.get_json("/api/courses/测试课")
        self.assertEqual(data["knowledge"]["pages"], 3)
        self.assertEqual(data["knowledge"]["source"], "auto")

    def test_save_and_reset(self):
        response = self.client.post(
            "/api/courses/测试课/knowledge",
            json={"sections": [{"number": "1.1", "title": "概述", "pages": [2], "points": [
                {"title": "空的", "pages": []}]}]},
        )
        self.assertEqual(response.status_code, 200)
        data = response.get_json()
        self.assertEqual(data["source"], "edited")
        self.assertEqual(data["loose"], [1, 3])
        _, data = self.get_json("/api/courses/测试课/knowledge")
        self.assertEqual(data["sections"][0]["points"][0]["title"], "空的")
        data = self.client.post("/api/courses/测试课/knowledge", json={"reset": True}).get_json()
        self.assertEqual(data["source"], "auto")

    def test_generate_uses_task_client(self):
        reply = json.dumps({"sections": [{"section": "本章", "points": [{"name": "某概念", "pages": [1]}]}]},
                           ensure_ascii=False)
        fake = FakeClient(reply)
        with mock.patch.object(server, "_task_client", return_value=(fake, SimpleNamespace(text_model="m"))):
            response = self.client.post("/api/courses/测试课/knowledge/generate", json={})
        self.assertEqual(response.status_code, 200, response.data)
        data = response.get_json()
        self.assertEqual(data["points"], 1)
        self.assertEqual(data["costCny"], 0.012)
        self.assertEqual(data["knowledge"]["sections"][0]["points"][0]["title"], "某概念")

    def test_generate_without_provider(self):
        with mock.patch.object(server, "_task_client", return_value=(None, None)):
            response = self.client.post("/api/courses/测试课/knowledge/generate", json={})
        self.assertEqual(response.status_code, 409)

    def test_rejects_bad_body_and_escape(self):
        self.assertEqual(self.client.post("/api/courses/测试课/knowledge", json={}).status_code, 400)
        self.assertEqual(self.client.get("/api/courses/../x/knowledge").status_code, 404)


if __name__ == "__main__":
    unittest.main()
