"""习题（解析、校验、去重、导出、挂知识点）与流式对话。不联网、不花钱。"""
import io
import json
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from lectio import exercises as ex  # noqa: E402
from lectio import knowledge as kn  # noqa: E402
from lectio.llm import BudgetExceeded  # noqa: E402


@dataclass
class P:
    index: int
    text: str
    topic: str = ""


class FakeClient:
    """按顺序吐出预先写好的回复，记下收到的消息。"""

    def __init__(self, replies):
        self.replies = list(replies)
        self.seen = []
        self.spent_cny = 0.0

    def chat(self, model, messages, **kw):
        self.seen.append(messages)
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


def single(stem="位图由什么组成？", answer="a", page="2"):
    return {"type": "single", "question": stem, "page_number": page,
            "options": {"a": "像素", "b": "矢量", "c": "曲线", "d": "路径"},
            "answer": answer, "explanation": "位图由像素点阵组成。", "knowledge_points": ["位图"]}


class TestNormalize(unittest.TestCase):
    def test_single_ok(self):
        q, reason = ex.normalize_question(single(), "single", {1, 2, 3})
        self.assertEqual(reason, "")
        self.assertEqual((q["answer"], q["page"]), ("a", 2))

    def test_stem_must_not_mention_page(self):
        self.assertIsNone(ex.normalize_question(single("根据第 3 页，位图由什么组成？"), "single", {3})[0])

    def test_single_needs_four_distinct_options(self):
        raw = single()
        raw["options"]["d"] = "像素"
        self.assertEqual(ex.normalize_question(raw, "single", {2})[1], "选项有重复")
        del raw["options"]["d"]
        self.assertEqual(ex.normalize_question(raw, "single", {2})[1], "选项不是四个")

    def test_multiple_answer_forms(self):
        raw = {**single(), "answer": "C, A"}
        self.assertEqual(ex.normalize_question(raw, "multiple", {2})[0]["answer"], ["a", "c"])
        raw["answer"] = ["b"]
        self.assertIsNone(ex.normalize_question(raw, "multiple", {2})[0])

    def test_judge_answer_forms(self):
        base = {"question": "位图放大后会失真。", "page_number": 2}
        for answer, want in (("a", "a"), ("正确", "a"), ("错误", "b"), ("b", "b"), (["b"], "b")):
            q, _ = ex.normalize_question({**base, "answer": answer}, "judge", {2})
            self.assertEqual(q["answer"], want)
            self.assertEqual(q["options"], {"a": "正确", "b": "错误"})

    def test_judge_swapped_options(self):
        raw = {"question": "位图放大后会失真。", "options": {"a": "错误", "b": "正确"}, "answer": "a"}
        self.assertEqual(ex.normalize_question(raw, "judge", set())[0]["answer"], "b")

    def test_unknown_page_becomes_zero(self):
        self.assertEqual(ex.normalize_question(single(page="99"), "single", {1, 2})[0]["page"], 0)


class TestParseAndGenerate(unittest.TestCase):
    pages = [P(1, "数字媒体的概念。"), P(2, "位图由像素组成，矢量图由数学公式描述。")]

    def test_parse_fenced_json(self):
        text = "```json\n" + json.dumps({"questions": [single(), {"question": ""}], "summary": "要点"}) + "\n```"
        good, summary, rejected = ex.parse_questions(text, "single", {1, 2})
        self.assertEqual((len(good), summary, rejected), (1, "要点", ["题干为空"]))

    def test_parse_garbage_raises(self):
        with self.assertRaises(ValueError):
            ex.parse_questions("好的，下面是题目", "single", {1})

    def test_generate_retries_bad_json_and_dedupes(self):
        reply = json.dumps({"questions": [single(), single("矢量图用什么描述？"), single("位图由什么组成?")]})
        client = FakeClient(["不是 JSON", reply])
        result = ex.generate(client, "m", self.pages, {"single": 1},
                             existing=[{"question": "矢量图用什么描述？"}])
        self.assertEqual([q["question"] for q in result["questions"]], ["位图由什么组成？"])
        self.assertEqual(len(client.seen), 2)
        self.assertIn("仅输出 JSON", client.seen[1][-1]["content"])
        self.assertFalse(result["questions"][0]["reviewed"])
        self.assertIn("【讲义 2】", client.seen[0][1]["content"])

    def test_generate_refills_across_multiple_rejected_rounds(self):
        # 需出 2 道：第 1 轮 1 合格 + 1 不合格；第 2 轮仍不合格；第 3 轮补齐第 2 道 → 最终满额且不弹丢弃警告
        bad = {**single("如图表所示，位图由什么组成？")}  # 引用未附带图表会被质检拦截
        r1 = json.dumps({"questions": [single("位图由什么组成？"), bad]}, ensure_ascii=False)
        r2 = json.dumps({"questions": [bad]}, ensure_ascii=False)
        r3 = json.dumps({"questions": [single("矢量图由什么描述？")]}, ensure_ascii=False)
        client = FakeClient([r1, r2, r3])
        result = ex.generate(client, "m", self.pages, {"single": 2})
        self.assertEqual(len(result["questions"]), 2)
        self.assertEqual(result["notes"], [])

    def test_generate_reports_network_error(self):
        result = ex.generate(FakeClient([RuntimeError("HTTP 401")]), "m", self.pages, {"judge": 2})
        self.assertEqual(result["questions"], [])
        self.assertIn("401", result["notes"][0])

    def test_context_keeps_every_page_when_too_long(self):
        text = ex.build_context([P(i, "字" * 5000) for i in range(1, 11)], max_chars=10000)
        self.assertEqual(text.count("【讲义"), 10)
        self.assertLess(len(text), 12000)


class TestStoreAndExport(unittest.TestCase):
    def test_roundtrip_and_edit(self):
        with tempfile.TemporaryDirectory() as tmp:
            q = {"id": "q1", **ex.normalize_question(single(), "single", {2})[0], "reviewed": False}
            ex.save(Path(tmp), {"questions": [q], "summary": "s"})
            data = ex.load(Path(tmp))
            self.assertEqual(data["questions"][0]["id"], "q1")
            self.assertEqual(ex.apply_edit(data["questions"][0], {"reviewed": True}, {2}), "")
            self.assertTrue(data["questions"][0]["reviewed"])
            self.assertEqual(ex.apply_edit(data["questions"][0], {"answer": "ab"}, {2}), "单选题答案不是一个")
            self.assertEqual(data["questions"][0]["answer"], "a")
            self.assertEqual(ex.apply_edit(data["questions"][0], {"answer": "d", "question": "改过的题干是什么？"}, {2}), "")
            self.assertEqual(data["questions"][0]["answer"], "d")

    def test_xlsx_rows(self):
        judge = {"type": "judge", "question": "位图放大会失真。", "options": {"a": "正确", "b": "错误"},
                 "answer": "b", "page": 2, "knowledge_points": ["位图", "失真"]}
        multi = {**ex.normalize_question({**single(), "answer": ["a", "c"]}, "multiple", {2})[0]}
        rows = ex.export_rows([judge, multi])
        self.assertEqual(rows[0][0], "题型")
        self.assertEqual(rows[1][0], "多选题")
        self.assertEqual(rows[1][6], "AC")
        self.assertEqual((rows[2][4], rows[2][6], rows[2][8]), ("", "错误", "位图；失真"))
        blob = ex.build_xlsx(rows)
        with zipfile.ZipFile(io.BytesIO(blob)) as z:
            sheet = z.read("xl/worksheets/sheet1.xml").decode("utf-8")
            self.assertIn("位图放大会失真。", sheet)
            self.assertIn("[Content_Types].xml", z.namelist())


class TestXuexitongExport(unittest.TestCase):
    """超星学习通 20 列官方模板导出与 xlsx 构造增强测试。"""

    NS = {"s": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}

    def test_constants_and_empty_rows(self):
        self.assertEqual(len(ex.XUEXITONG_COLUMNS), 20)
        self.assertEqual(len(ex.XUEXITONG_WIDTHS), 20)
        self.assertEqual(
            ex.XUEXITONG_COLUMNS,
            ("目录", "题目类型", "自定义题型", "大题题干", "小题题型", "小题题干",
             "正确答案", "答案解析", "难易度", "知识点", "标签", "选项数",
             "选项A", "选项B", "选项C", "选项D", "选项E", "选项F", "选项G", "选项H"),
        )
        self.assertEqual(ex.export_xuexitong_rows([]), [list(ex.XUEXITONG_COLUMNS)])

    def test_xuexitong_answer_formats(self):
        self.assertEqual(ex.xuexitong_answer({"type": "single", "answer": "a"}), "A")
        self.assertEqual(ex.xuexitong_answer({"type": "single", "answer": "C"}), "C")
        self.assertEqual(ex.xuexitong_answer({"type": "multiple", "answer": ["d", "a", "b", "a"]}), "ABD")
        self.assertEqual(ex.xuexitong_answer({"type": "multiple", "answer": "C, A"}), "AC")
        self.assertEqual(ex.xuexitong_answer({"type": "judge", "answer": "a"}), "A")
        self.assertEqual(ex.xuexitong_answer({"type": "judge", "answer": "b"}), "B")
        self.assertEqual(ex.xuexitong_answer({"type": "judge", "answer": "正确"}), "A")
        self.assertEqual(ex.xuexitong_answer({"type": "judge", "answer": "错误"}), "B")
        self.assertEqual(ex.xuexitong_answer({"type": "judge", "answer": ""}), "")
        self.assertEqual(ex.xuexitong_answer({"type": "blank", "answer": ["赋", "比", "兴"]}), "")
        self.assertEqual(ex.xuexitong_answer({"type": "short", "answer": "参考答案正文"}), "A")

    def test_export_xuexitong_rows_single_multiple_judge(self):
        q_judge = {
            "type": "judge", "question": "位图放大后会失真。",
            "options": {"a": "正确", "b": "错误"}, "answer": "b",
            "explanation": "矢量图不会失真。", "page": 1, "knowledge_points": ["位图"],
        }
        q_multi = {
            "type": "multiple", "question": "下列属于三原色的有？",
            "options": {"a": "红", "b": "绿", "c": "蓝", "d": ""},
            "answer": ["c", "a", "a"], "explanation": "RGB。",
            "difficulty": "中等", "page": 3, "knowledge_points": ["RGB", "色彩"],
        }
        q_single = {
            "type": "single", "question": "位图由什么组成？",
            "options": {"a": "像素", "b": "矢量", "c": "曲线", "d": "路径"},
            "answer": "A", "explanation": "像素点阵。", "page": 5, "knowledge_points": ["位图"],
        }
        rows = ex.export_xuexitong_rows([q_judge, q_multi, q_single], catalog_name="第1章 图像基础")
        self.assertEqual(len(rows), 4)
        self.assertEqual(rows[0], list(ex.XUEXITONG_COLUMNS))
        # 按题型顺序：单选 -> 多选 -> 判断
        self.assertEqual([r[1] for r in rows[1:]], ["单选题", "多选题", "判断题"])
        self.assertEqual(rows[1], [
            "/第1章 图像基础", "单选题", "", "位图由什么组成？", "", "",
            "A", "像素点阵。", "", "位图", "", "4",
            "像素", "矢量", "曲线", "路径", "", "", "", "",
        ])
        self.assertEqual(rows[2], [
            "/第1章 图像基础", "多选题", "", "下列属于三原色的有？", "", "",
            "AC", "RGB。", "中", "RGB；色彩", "", "3",
            "红", "绿", "蓝", "", "", "", "", "",
        ])
        self.assertEqual(rows[3], [
            "/第1章 图像基础", "判断题", "", "位图放大后会失真。", "", "",
            "B", "矢量图不会失真。", "", "位图", "", "2",
            "正确", "错误", "", "", "", "", "", "",
        ])

    def test_graph_points_comma_join(self):
        q = {
            **ex.normalize_question(single(page="4"), "single", {4})[0],
            "knowledge_points": ["旧名字1", "旧名字2"],
            "graph_points": [{"title": "媒质与媒介"}, {"title": "媒体五种类型"}],
        }
        rows = ex.export_xuexitong_rows([q])
        self.assertEqual(rows[1][9], "媒质与媒介；媒体五种类型")
        q_no_graph = {**q, "graph_points": []}
        self.assertEqual(ex.export_xuexitong_rows([q_no_graph])[1][9], "旧名字1；旧名字2")

    def test_xml_control_chars_sanitized_and_widths(self):
        dirty_rows = [
            ["col\x001", "col\x0b2", "col\x1f3", "col4"],
            ["a\x01b\tc\nd\re", "x<y&z", "ok\x08", "end\x0c"],
        ]
        blob = ex.build_xlsx(dirty_rows, sheet_name='表\x00"1"', widths=(30, 40))
        with zipfile.ZipFile(io.BytesIO(blob)) as z:
            raw_sheet = z.read("xl/worksheets/sheet1.xml").decode("utf-8")
            sheet_root = ET.fromstring(raw_sheet)
            wb_root = ET.fromstring(z.read("xl/workbook.xml"))
            styles_root = ET.fromstring(z.read("xl/styles.xml"))

        for bad in ("\x00", "\x01", "\x08", "\x0b", "\x0c", "\x1f"):
            self.assertNotIn(bad, raw_sheet)
        self.assertIn("ab\tc\nd\re", raw_sheet)

        cols = sheet_root.findall("s:cols/s:col", self.NS)
        self.assertEqual([int(c.attrib["width"]) for c in cols], [30, 40, 18, 18])
        texts = [t.text or "" for t in sheet_root.findall(".//s:t", self.NS)]
        self.assertEqual(texts[:4], ["col1", "col2", "col3", "col4"])
        # XML 解析器按规范将 \r 归一为 \n
        self.assertEqual(texts[4:], ["ab\tc\nd\ne", "x<y&z", "ok", "end"])
        sheet_el = wb_root.find("s:sheets/s:sheet", self.NS)
        self.assertEqual(sheet_el.attrib["name"], '表"1"')
        # 未指定 header_fill 时保持默认 2 个 fill、fillId="0"
        self.assertEqual(styles_root.find("s:fills", self.NS).attrib["count"], "2")
        self.assertEqual(styles_root.findall("s:cellXfs/s:xf", self.NS)[1].attrib["fillId"], "0")

        # 切片、自动 19 列、自动 3 列与非通用 10 列
        for rows_in, widths_in, expected in (
            ([["1", "2"]], (10, 20, 30, 40), [10, 20]),
            ([["1", "2", "3"]], None, [18, 18, 18]),
            ([[f"c{i}" for i in range(10)]], None, [18] * 10),
            ([list(ex.EXPORT_COLUMNS)], None, [10, 60, 24, 24, 24, 24, 10, 50, 24, 10]),
            ([list(ex.XUEXITONG_COLUMNS)], None, list(ex.XUEXITONG_WIDTHS)),
        ):
            with zipfile.ZipFile(io.BytesIO(ex.build_xlsx(rows_in, widths=widths_in))) as z:
                root = ET.fromstring(z.read("xl/worksheets/sheet1.xml"))
                got = [int(c.attrib["width"]) for c in root.findall("s:cols/s:col", self.NS)]
                self.assertEqual(got, expected)

    def test_header_fill_and_export_xuexitong_xlsx(self):
        q = ex.normalize_question(single(), "single", {2})[0]
        blob = ex.export_xuexitong_xlsx([q], catalog_name="第一章")
        with zipfile.ZipFile(io.BytesIO(blob)) as z:
            styles_root = ET.fromstring(z.read("xl/styles.xml"))
            sheet_root = ET.fromstring(z.read("xl/worksheets/sheet1.xml"))

        fills = styles_root.findall("s:fills/s:fill", self.NS)
        self.assertEqual(len(fills), 3)
        fg = fills[2].find("s:patternFill/s:fgColor", self.NS)
        self.assertIsNotNone(fg)
        self.assertEqual(fg.attrib["rgb"], "FFD9EAD3")
        header_xf = styles_root.findall("s:cellXfs/s:xf", self.NS)[1]
        self.assertEqual((header_xf.attrib["fillId"], header_xf.attrib.get("applyFill")), ("2", "1"))

        cols = sheet_root.findall("s:cols/s:col", self.NS)
        self.assertEqual([int(c.attrib["width"]) for c in cols], list(ex.XUEXITONG_WIDTHS))
        rows = sheet_root.findall("s:sheetData/s:row", self.NS)
        self.assertEqual(len(rows), 2)
        header_cells = rows[0].findall("s:c", self.NS)
        self.assertEqual(len(header_cells), 20)
        self.assertTrue(all(c.attrib.get("s") == "1" for c in header_cells))
        self.assertEqual([c.find("s:is/s:t", self.NS).text for c in header_cells], list(ex.XUEXITONG_COLUMNS))
        data_cells = rows[1].findall("s:c", self.NS)
        self.assertEqual(data_cells[0].find("s:is/s:t", self.NS).text, "/第一章")
        self.assertEqual(data_cells[1].find("s:is/s:t", self.NS).text, "单选题")
        self.assertEqual(data_cells[6].find("s:is/s:t", self.NS).text, "A")

    def test_export_xuexitong_txt_formats_all_types(self):
        qs = [
            {"type": "single", "question": "位图由什么组成？",
             "options": {"a": "像素", "b": "矢量", "c": "曲线", "d": "路径"},
             "answer": "a", "explanation": "点阵组成。", "page": 2},
            {"type": "multiple", "question": "三原色包括？",
             "options": {"a": "红", "b": "绿", "c": "蓝", "d": "黑"},
             "answer": ["a", "b", "c"], "explanation": "RGB。", "page": 3},
            {"type": "judge", "question": "位图放大不失真。", "answer": "b",
             "explanation": "会失真。", "page": 4},
        ]
        txt = ex.export_xuexitong_txt(qs)
        self.assertIn("1.【单选题】位图由什么组成？\nA. 像素", txt)
        self.assertIn("答案：A\n解析：点阵组成。", txt)
        self.assertIn("2.【多选题】三原色包括？", txt)
        self.assertIn("答案：ABC\n解析：RGB。", txt)
        self.assertIn("3.【判断题】位图放大不失真。（错）\n答案：错\n解析：会失真。", txt)

    def test_export_xuexitong_docx_includes_score_difficulty_and_points(self):
        qs = [
            {"type": "single", "question": "位图由什么组成？", "score": 2.0,
             "options": {"a": "像素", "b": "矢量", "c": "曲线", "d": "路径"},
             "answer": "a", "explanation": "点阵组成。", "difficulty": "中",
             "knowledge_points": ["位图", "像素"], "page": 2},
            {"type": "judge", "question": "位图放大不失真。", "score": 1.5,
             "answer": "b", "explanation": "会失真。", "page": 4},
        ]
        raw = ex.export_xuexitong_docx(qs, preserve_order=True, include_score=True)
        with zipfile.ZipFile(io.BytesIO(raw)) as zf:
            xml = zf.read("word/document.xml").decode("utf-8")
        self.assertIn("1.【单选题】位图由什么组成？（2分）", xml)
        self.assertIn("难易程度：中", xml)
        self.assertIn("知识点：位图；像素", xml)
        self.assertIn("2.【判断题】位图放大不失真。（1.5分）", xml)

    def test_smart_import_sanitizes_chaoxing_keywords_and_tree_txt(self):
        from lectio import knowledge as kn

        short_q = {
            "type": "short", "question": "结合代码请回答：（1）输出是什么？",
            "answer": "标准答案。\n常见漏答：容易漏掉边界。",
            "explanation": "评分要点：写出循环条件即可。", "page": 3,
        }
        txt = ex.export_xuexitong_txt([short_q])
        self.assertIn("请说明：", txt)
        self.assertIn("常见遗漏：", txt)
        self.assertIn("评分标准：", txt)
        self.assertNotIn("请回答：", txt)
        self.assertNotIn("常见漏答：", txt)
        self.assertNotIn("评分要点：", txt)

        tree = kn.build_chaoxing_tree_txt([
            {"title": "第一章 计算思维", "sections": [
                {"number": "1.1", "title": "1.1 计算工具", "points": [{"title": "算盘"}, {"title": "图灵机"}]},
            ]}
        ]).decode("utf-8")
        self.assertEqual(tree, "第一章 计算思维\n\t计算工具\n\t\t算盘\n\t\t图灵机\n")


#: 一章的知识点（`knowledge.load()` 的形状）
KNOWLEDGE = {"source": "model", "sections": [
    {"number": "1.1", "title": "图像基础", "pages": [1, 2, 3], "points": [
        {"number": "", "title": "位图", "pages": [2], "brief": ""},
        {"number": "", "title": "矢量图", "pages": [2, 3], "brief": ""},
        {"number": "", "title": "数字媒体概念", "pages": [1, 2, 3], "brief": ""},
    ]},
    {"number": "1.2", "title": "色彩", "pages": [4], "points": [
        {"number": "", "title": "RGB 色彩模型", "pages": [4], "brief": ""},
        {"number": "", "title": "色彩发展史", "pages": [], "brief": "只在目录里提到"},
        {"number": "7", "title": "", "pages": [4], "brief": ""},          # 没名字：不进清单
    ]},
]}


class TestKnowledgeCatalog(unittest.TestCase):
    def test_catalog_and_page_fallback(self):
        catalog = ex.point_catalog(KNOWLEDGE)
        self.assertEqual([p["title"] for p in catalog], ["位图", "矢量图", "数字媒体概念", "RGB 色彩模型", "色彩发展史"])
        self.assertEqual(catalog[3]["section"], "1.2 色彩")
        self.assertEqual(ex.point_catalog(None), [])
        self.assertEqual(ex.point_catalog({**KNOWLEDGE, "source": "auto"}), [])
        # 页数少（讲得集中）的排前面
        self.assertEqual(ex.link_by_pages(3, catalog), ["矢量图", "数字媒体概念"])
        self.assertEqual(ex.link_by_pages(2, catalog), ["位图", "矢量图", "数字媒体概念"])
        self.assertEqual(ex.link_by_pages(2, catalog, limit=1), ["位图"])
        self.assertEqual(ex.link_by_pages(0, catalog), [])

    def test_check_points(self):
        catalog = ex.point_catalog(KNOWLEDGE)
        self.assertEqual(ex.check_points(["矢量图"], 4, catalog), (["矢量图"], False))
        self.assertEqual(ex.check_points(["rgb色彩模型", "位图", "矢量图", "色彩发展史"], 4, catalog),
                         (["RGB 色彩模型", "位图", "矢量图"], False))         # 换成清单写法，最多 3 个
        self.assertEqual(ex.check_points(["没有的"], 4, catalog), (["RGB 色彩模型"], True))
        self.assertEqual(ex.check_points([], 0, catalog), ([], True))


#: 第 1 章真实知识图谱里的几条（名字、页码照抄）
CH1 = {"source": "model", "sections": [
    {"number": "1.1", "title": "数字媒体技术概述", "pages": list(range(3, 19)), "points": [
        {"title": "媒质与媒介", "pages": [4]},
        {"title": "媒体五种类型", "pages": [5]},
        {"title": "数字媒体定义", "pages": [6]},
        {"title": "数字媒体技术特点", "pages": [7]},
        {"title": "有损压缩与无损压缩", "pages": [13]},
    ]},
    {"number": "1.3", "title": "数字媒体作品的创作", "pages": list(range(22, 28)), "points": [
        {"title": "原型法", "pages": [26]},
    ]},
]}


class TestResolvePoints(unittest.TestCase):
    """知识图谱之前出的题：名字是模型随手起的，`resolve_points` 把它们对到图谱上。用例是第 1 章那 8 道题的真名字。"""

    def setUp(self):
        self.catalog = ex.point_catalog(CH1)

    def titles(self, names, page):
        return [p["title"] for p in ex.resolve_points(names, page, self.catalog)]

    def test_same_name_ignoring_de(self):
        self.assertEqual(self.titles(["原型法", "数字媒体作品集成"], 26), ["原型法"])
        self.assertEqual(self.titles(["数字媒体技术的特点", "数字化", "集成性"], 7), ["数字媒体技术特点"])

    def test_single_char_exact_point_matches(self):
        """单字知识点（如「帧」）应精确命中，不被 `len < 2` 跳过错归到同页其它知识点。"""
        cat = [
            {"section": "5.1 基础", "title": "视觉暂留效应", "pages": [4]},
            {"section": "5.1 基础", "title": "帧", "pages": [4]},
        ]
        got = ex.resolve_points(["帧"], 4, cat)
        self.assertEqual([p["title"] for p in got], ["帧"])

    def test_name_contains_point(self):
        self.assertEqual(self.titles(["有损压缩与无损压缩的区别", "压缩比例", "典型算法"], 13), ["有损压缩与无损压缩"])
        # 「媒体的定义」是「数字媒体定义」的一段，可那个知识点在第 6 页、题目出处是第 4 页：不认
        self.assertEqual(self.titles(["媒质与媒介的区别", "媒体的定义"], 4), ["媒质与媒介"])

    def test_part_of_point_on_same_page(self):
        self.assertEqual(self.titles(["有损压缩", "无损压缩", "霍夫曼算法"], 13), ["有损压缩与无损压缩"])  # 两个名字认到同一个，只留一个
        self.assertEqual(self.titles(["有损压缩"], 5), ["媒体五种类型"])          # 页不对：不认，按出处页挂

    def test_page_fallback(self):
        self.assertEqual(self.titles(["媒体的分类", "表示媒体的定义"], 5), ["媒体五种类型"])
        self.assertEqual(self.titles(["对不上"], 0), [])
        self.assertEqual(self.titles("媒质与媒介的区别、原型法", 4), ["媒质与媒介", "原型法"])  # 顿号分隔的字符串也认

    def test_shape_and_limit(self):
        got = ex.resolve_points(["原型法"], 26, self.catalog)
        self.assertEqual(got, [{"section": "1.3 数字媒体作品的创作", "title": "原型法", "pages": [26]}])
        many = ["媒质与媒介", "媒体五种类型", "数字媒体定义", "原型法"]
        self.assertEqual(len(ex.resolve_points(many, 4, self.catalog)), ex.MAX_LINKED_POINTS)

    def test_with_graph_points(self):
        questions = [{"id": "a", "page": 4, "knowledge_points": ["媒质与媒介的区别"]},
                     {"id": "b", "page": "bad", "knowledge_points": []}]
        out = ex.with_graph_points(questions, self.catalog)
        self.assertEqual([p["title"] for p in out[0]["graph_points"]], ["媒质与媒介"])
        self.assertEqual(out[1]["graph_points"], [])
        self.assertNotIn("graph_points", questions[0])                         # 不改传进来的题
        self.assertEqual(ex.with_graph_points(questions, []), questions)       # 没有图谱：原样，不加字段
        self.assertNotIn("graph_points", ex.with_graph_points(questions, [])[0])

    def test_export_uses_graph_names(self):
        q = {**ex.normalize_question(single(page="4"), "single", {4})[0], "knowledge_points": ["媒质与媒介的区别"]}
        rows = ex.export_rows(ex.with_graph_points([q], self.catalog))
        self.assertEqual(rows[1][8], "媒质与媒介")
        self.assertEqual(ex.export_rows([q])[1][8], "媒质与媒介的区别")         # 没有图谱照旧


class TestGenerateWithKnowledge(unittest.TestCase):
    pages = [P(1, "数字媒体的概念。"), P(2, "位图由像素组成，矢量图由数学公式描述。")]

    def test_list_injected_and_names_checked(self):
        reply = json.dumps({"questions": [
            {**single(), "knowledge_points": ["位图 ", "rgb色彩模型", "自己起的名字", "位图"]},
            {**single("矢量图用什么描述？"), "knowledge_points": ["数学公式"]},      # 全不在清单：按出处页 2 补
            {**single("数字媒体指什么？", page="99"), "knowledge_points": ["瞎写"]},  # 出处页无效：补不上
        ]}, ensure_ascii=False)
        client = FakeClient([reply])
        result = ex.generate(client, "m", self.pages, {"single": 3}, knowledge=KNOWLEDGE)
        prompt = client.seen[0][1]["content"]
        self.assertIn("- 1.1 图像基础\n  - 位图（第 2 页）\n  - 矢量图（第 2–3 页）", prompt)
        self.assertIn("- 1.2 色彩\n  - RGB 色彩模型（第 4 页）\n  - 色彩发展史\n", prompt)
        self.assertIn("只能从这份清单里选 1～3 个", prompt)
        self.assertLess(prompt.index("只能从这份清单里选"), prompt.index("返回 JSON 对象格式"))
        self.assertEqual([q["knowledge_points"] for q in result["questions"]],
                         [["位图", "RGB 色彩模型"], ["位图", "矢量图", "数字媒体概念"], []])
        self.assertIn("2 道题给的知识点不在清单里", result["notes"][-1])

    def test_without_knowledge_prompt_unchanged(self):
        for knowledge in (None, {**KNOWLEDGE, "source": "auto"}):
            client = FakeClient([json.dumps({"questions": [{**single(), "knowledge_points": ["自由写的"]}]},
                                            ensure_ascii=False)])
            result = ex.generate(client, "m", self.pages, {"single": 1}, knowledge=knowledge)
            prompt = client.seen[0][1]["content"]
            self.assertNotIn("本章已经整理好", prompt)
            self.assertIn("（只填数字）。\n返回 JSON 对象格式：", prompt)   # 占位符整段消失，不留空行
            self.assertEqual(result["questions"][0]["knowledge_points"], ["自由写的"])
            self.assertEqual(result["notes"], [])


class TestLinkKnowledge(unittest.TestCase):
    REPLY = json.dumps({"links": [
        {"no": 1, "knowledge_points": ["位图", "矢量图"]},
        {"no": 2, "knowledge_points": ["不在清单里"]},                           # 保持原样
        {"no": "3", "knowledge_points": ["RGB色彩模型", "色彩发展史", "位图", "矢量图"]},
        {"no": 9, "knowledge_points": ["位图"]},                                 # 没有这道题
    ]}, ensure_ascii=False)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        report = {"pages": [{"index": i, "raw_text": f"第 {i} 页正文"} for i in range(1, 5)]}
        (self.dir / "report.json").write_text(json.dumps(report, ensure_ascii=False), encoding="utf-8")
        kn.save(self.dir, KNOWLEDGE["sections"])
        multi = {**single("位图和矢量图分别由什么组成？", answer=["a", "c"], page="4"), "knowledge_points": []}
        self.questions = [
            {"id": "q1", **ex.normalize_question(single(), "single", {1, 2, 3, 4})[0],
             "reviewed": True, "created_at": "2026-11-01 10:00:00"},
            {"id": "q2", **ex.normalize_question({"question": "位图放大后会失真。", "answer": "a", "page_number": 2,
                                                  "knowledge_points": ["旧名字"]}, "judge", {2})[0],
             "reviewed": False, "created_at": "2026-11-01 10:00:00"},
            {"id": "q3", **ex.normalize_question(multi, "multiple", {1, 2, 3, 4})[0],
             "reviewed": False, "created_at": "2026-11-01 10:00:00"},
        ]
        ex.save(self.dir, {"questions": self.questions, "summary": "小结"})
        self.file = self.dir / ex.EXERCISE_FILE

    def raw(self):
        return json.loads(self.file.read_text(encoding="utf-8"))

    def test_only_knowledge_points_change(self):
        client = FakeClient([self.REPLY])
        result = ex.link_knowledge(client, "m", self.dir)
        prompt = client.seen[0][1]["content"]
        self.assertIn("【题 1】（出处：第 2 页）位图由什么组成？\n  答案：像素", prompt)
        self.assertIn("【题 2】（出处：第 2 页）位图放大后会失真。\n【题 3】", prompt)   # 判断题不带答案行
        self.assertIn("答案：像素；曲线", prompt)
        self.assertIn("- 1.2 色彩\n  - RGB 色彩模型（第 4 页）", prompt)

        after = self.raw()
        self.assertEqual([q["knowledge_points"] for q in after["questions"]],
                         [["位图", "矢量图"], ["旧名字"], ["RGB 色彩模型", "色彩发展史", "位图"]])
        strip = lambda q: {k: v for k, v in q.items() if k != "knowledge_points"}  # noqa: E731
        self.assertEqual([strip(q) for q in after["questions"]], [strip(q) for q in self.questions])
        self.assertEqual(after["summary"], "小结")
        self.assertEqual(result["linked"], 2)
        self.assertEqual(result["notes"], ["1 道题模型没有给出清单里的知识点，保持原样"])
        self.assertEqual(result["questions"], after["questions"])

    def test_keeps_edits_made_while_waiting_for_model(self):
        """模型在算的时候老师改了别的字段：写回前重新读文件，只换 knowledge_points。"""
        def teacher_edits():
            data = ex.load(self.dir)
            data["questions"][0]["reviewed"] = False
            data["questions"][1]["explanation"] = "老师刚补的解析"
            ex.save(self.dir, data)

        class EditingClient(FakeClient):
            def chat(self, model, messages, **kw):
                teacher_edits()
                return super().chat(model, messages, **kw)

        ex.link_knowledge(EditingClient([self.REPLY]), "m", self.dir)
        after = self.raw()["questions"]
        self.assertFalse(after[0]["reviewed"])
        self.assertEqual(after[0]["knowledge_points"], ["位图", "矢量图"])
        self.assertEqual(after[1]["explanation"], "老师刚补的解析")

    def test_retries_once_on_bad_json(self):
        client = FakeClient(["好的，下面是结果", self.REPLY])
        self.assertEqual(ex.link_knowledge(client, "m", self.dir)["linked"], 2)
        self.assertEqual(len(client.seen), 2)
        self.assertIn("仅输出 JSON", client.seen[1][-1]["content"])

    def test_failures_leave_file_alone(self):
        before = self.file.read_bytes()
        nothing_valid = json.dumps({"links": [{"no": 1, "knowledge_points": ["瞎写"]}]}, ensure_ascii=False)
        for replies in (["坏的", "还是坏的"], [nothing_valid], [RuntimeError("HTTP 401")]):
            with self.assertRaises(RuntimeError):
                ex.link_knowledge(FakeClient(replies), "m", self.dir)
        with self.assertRaises(BudgetExceeded):
            ex.link_knowledge(FakeClient([BudgetExceeded("超了")]), "m", self.dir)
        self.assertEqual(self.file.read_bytes(), before)

    def test_needs_knowledge_and_questions(self):
        kn.reset(self.dir)
        with self.assertRaisesRegex(ValueError, "先生成知识点"):
            ex.link_knowledge(FakeClient([]), "m", self.dir)
        kn.save(self.dir, KNOWLEDGE["sections"])
        ex.save(self.dir, {"questions": []})
        with self.assertRaisesRegex(ValueError, "没有习题"):
            ex.link_knowledge(FakeClient([]), "m", self.dir)


try:
    from test_server import HAS_FLASK, ServerTestCase, server
except ImportError:  # pragma: no cover
    HAS_FLASK = False
    ServerTestCase = unittest.TestCase  # type: ignore[misc,assignment]


@unittest.skipUnless(HAS_FLASK, "没装 Flask")
class TestExerciseKnowledgeApi(ServerTestCase):
    """`/exercises/link-knowledge` 与出题接口带知识点清单。假产物「测试课」有 3 页，只有第 1 页有讲义。"""

    URL = "/api/courses/测试课/exercises/link-knowledge"

    def setUp(self):
        super().setUp()
        self.course = self.out_root / "测试课"

    def add_knowledge(self):
        kn.save(self.course, [{"number": "", "title": "本章", "pages": [1, 2, 3], "points": [
            {"title": "封面概念", "pages": [1]}, {"title": "正文概念", "pages": [2, 3]}]}])

    def add_questions(self):
        q = ex.normalize_question(single(page="2"), "single", {1, 2, 3})[0]
        ex.save(self.course, {"questions": [{"id": "q1", **q, "reviewed": True}], "summary": ""})

    def post(self, url, client, body=None):
        with mock.patch.object(server, "_task_client", return_value=(client, SimpleNamespace(text_model="m"))):
            return self.client.post(url, json=body or {})

    def test_link_needs_knowledge(self):
        self.add_questions()
        response = self.post(self.URL, FakeClient([]))
        self.assertEqual(response.status_code, 409)
        self.assertIn("先生成知识点", response.get_json()["message"])

    def test_link_needs_questions(self):
        self.add_knowledge()
        response = self.post(self.URL, FakeClient([]))
        self.assertEqual(response.status_code, 409)
        self.assertIn("没有习题", response.get_json()["message"])

    def test_link_without_provider(self):
        self.add_knowledge()
        self.add_questions()
        with mock.patch.object(server, "_task_client", return_value=(None, None)):
            self.assertEqual(self.client.post(self.URL, json={}).status_code, 409)

    def test_link_success(self):
        self.add_knowledge()
        self.add_questions()
        fake = FakeClient([json.dumps({"links": [{"no": 1, "knowledge_points": ["正文概念"]}]}, ensure_ascii=False)])
        fake.spent_cny = 0.0042
        response = self.post(self.URL, fake)
        self.assertEqual(response.status_code, 200, response.data)
        data = response.get_json()
        self.assertEqual(data["questions"][0]["knowledge_points"], ["正文概念"])
        self.assertEqual((data["linked"], data["notes"], data["costCny"]), (1, [], 0.0042))
        _, listed = self.get_json("/api/courses/测试课/exercises")
        self.assertEqual({k: data[k] for k in listed}, listed)              # 和 GET 习题接口同一格式

    def test_link_bad_model_reply_is_502(self):
        self.add_knowledge()
        self.add_questions()
        response = self.post(self.URL, FakeClient(["坏的", "还是坏的"]))
        self.assertEqual(response.status_code, 502)
        self.assertEqual(ex.load(self.course)["questions"][0]["knowledge_points"], ["位图"])

    def test_list_maps_points_onto_graph(self):
        self.add_questions()                                                  # 名字「位图」，出处第 2 页
        _, listed = self.get_json("/api/courses/测试课/exercises")
        self.assertNotIn("graph_points", listed["questions"][0])              # 还没有知识图谱
        self.add_knowledge()
        _, listed = self.get_json("/api/courses/测试课/exercises")
        self.assertEqual(listed["questions"][0]["graph_points"],
                         [{"section": "本章", "title": "正文概念", "pages": [2, 3]}])
        self.assertEqual(listed["questions"][0]["knowledge_points"], ["位图"])  # 文件里的名字不动
        response = self.client.get("/api/courses/测试课/exercises/export")
        self.assertEqual(response.status_code, 200)
        with zipfile.ZipFile(io.BytesIO(response.data)) as z:
            sheet_xml = z.read("xl/worksheets/sheet1.xml").decode("utf-8")
            self.assertIn("正文概念", sheet_xml)
            self.assertIn("大题题干", sheet_xml)
        response.close()

        # format=txt 与 format=generic 与非法 format
        r_txt = self.client.get("/api/courses/测试课/exercises/export?format=txt")
        self.assertEqual(r_txt.status_code, 200)
        self.assertIn("【单选题】", r_txt.get_data(as_text=True))
        r_txt.close()

        r_gen = self.client.get("/api/courses/测试课/exercises/export?format=generic")
        self.assertEqual(r_gen.status_code, 200)
        with zipfile.ZipFile(io.BytesIO(r_gen.data)) as z:
            self.assertIn("讲义页码", z.read("xl/worksheets/sheet1.xml").decode("utf-8"))
        r_gen.close()

        r_bad = self.client.get("/api/courses/测试课/exercises/export?format=bad")
        self.assertEqual(r_bad.status_code, 400)
        r_bad.close()

        # scope=course 合并同一课程下多章已审核题
        ch2 = self.out_root / "第2章 音频"
        (ch2 / "notes").mkdir(parents=True)
        (ch2 / "notes" / "page_001.md").write_text("音频正文", encoding="utf-8")
        q2 = ex.normalize_question(single(stem="采样率单位是什么？", page="1"), "single", {1})[0]
        ex.save(ch2, {"questions": [{"id": "q2", **q2, "reviewed": True}], "summary": ""})
        import catalog
        catalog.create("数字媒体技术", ["测试课", "第2章 音频"])
        r_all = self.client.get("/api/courses/测试课/exercises/export?format=xuexitong&scope=course")
        self.assertEqual(r_all.status_code, 200)
        with zipfile.ZipFile(io.BytesIO(r_all.data)) as z:
            sheet_all = z.read("xl/worksheets/sheet1.xml").decode("utf-8")
            self.assertIn("测试课", sheet_all)
            self.assertIn("第2章 音频", sheet_all)
            self.assertIn("采样率单位是什么？", sheet_all)
        r_all.close()

    def test_generate_sends_knowledge_list(self):
        self.add_knowledge()
        reply = json.dumps({"questions": [{**single(page="1"), "knowledge_points": ["瞎写"]}]}, ensure_ascii=False)
        fake = FakeClient([reply])
        response = self.post("/api/courses/测试课/exercises/generate", fake, {"single": 1})
        self.assertEqual(response.status_code, 200, response.data)
        self.assertIn("  - 封面概念（第 1 页）", fake.seen[0][1]["content"])
        self.assertEqual(response.get_json()["questions"][0]["knowledge_points"], ["封面概念"])

    def test_review_all_respects_ids_subset(self):
        """传入 ids 时只审核指定题目，不误审当前被筛选隐藏的其它题目。"""
        q1 = ex.normalize_question(single(stem="第一题？", page="1"), "single", {1})[0]
        q2 = ex.normalize_question(single(stem="第二题？", page="1"), "single", {1})[0]
        ex.save(self.out_root / "测试课", {
            "questions": [
                {"id": "q1", **q1, "reviewed": False},
                {"id": "q2", **q2, "reviewed": False},
            ],
            "summary": "",
        })
        resp = self.client.post("/api/courses/测试课/exercises/review-all", json={"reviewed": True, "ids": ["q1"]})
        self.assertEqual(resp.status_code, 200)
        by_id = {q["id"]: q["reviewed"] for q in resp.get_json()["questions"]}
        self.assertEqual(by_id, {"q1": True, "q2": False})

    def test_generate_prepends_new_questions_and_returns_added_ids(self):
        """新生成的习题置顶在列表最前面，并返回 addedIds 供前端标记「新生成」。"""
        old = ex.normalize_question(single(stem="旧题：原题干？", page="1"), "single", {1})[0]
        ex.save(self.out_root / "测试课", {
            "questions": [{"id": "q_old", **old, "reviewed": True}],
            "summary": "",
        })
        reply = json.dumps({"questions": [single(stem="新题：刚生成的题目？", page="1")]}, ensure_ascii=False)
        fake = FakeClient([reply])
        response = self.post("/api/courses/测试课/exercises/generate", fake, {"single": 1})
        self.assertEqual(response.status_code, 200, response.data)
        body = response.get_json()
        self.assertEqual(body["added"], 1)
        self.assertEqual(len(body["addedIds"]), 1)
        self.assertEqual(body["questions"][0]["id"], body["addedIds"][0])
        self.assertEqual(body["questions"][0]["question"], "新题：刚生成的题目？")
        self.assertEqual(body["questions"][1]["id"], "q_old")


class TestChatStream(unittest.TestCase):
    """`LLMClient.chat_stream`：解析 SSE、记账、报错。"""

    class Resp:
        def __init__(self, lines):
            self.lines = [line.encode("utf-8") for line in lines]

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def __iter__(self):
            return iter(self.lines)

    def client(self):
        from lectio.llm import LLMClient
        calls = []
        return LLMClient("k", "http://x/v1", recorder=calls.append), calls

    def test_yields_content_and_logs_usage(self):
        from unittest import mock
        lines = ['data: {"choices":[{"delta":{"reasoning_content":"想"}}]}\n', "\n",
                 'data: {"choices":[{"delta":{"content":"你"}}]}\n',
                 'data: {"choices":[{"delta":{"content":"好"}}]}\n',
                 'data: {"choices":[],"usage":{"prompt_tokens":10,"completion_tokens":2}}\n',
                 "data: [DONE]\n"]
        client, calls = self.client()
        with mock.patch("urllib.request.urlopen", return_value=self.Resp(lines)) as opened:
            self.assertEqual("".join(client.chat_stream("m", [{"role": "user", "content": "hi"}])), "你好")
        body = json.loads(opened.call_args[0][0].data.decode("utf-8"))
        self.assertTrue(body["stream"])
        self.assertEqual((calls[0]["ok"], calls[0]["prompt_tokens"], calls[0]["completion_tokens"]), (True, 10, 2))

    def test_retries_without_stream_options_on_400(self):
        import urllib.error
        from unittest import mock
        err = urllib.error.HTTPError("http://x", 400, "bad", {}, io.BytesIO(b"unknown field stream_options"))
        ok = self.Resp(['data: {"choices":[{"delta":{"content":"行"}}]}\n', "data: [DONE]\n"])
        client, _ = self.client()
        with mock.patch("urllib.request.urlopen", side_effect=[err, ok]) as opened:
            self.assertEqual("".join(client.chat_stream("m", [])), "行")
        self.assertNotIn("stream_options", json.loads(opened.call_args[0][0].data.decode("utf-8")))

    def test_http_error_raises(self):
        import urllib.error
        from unittest import mock
        from lectio.llm import ApiError
        err = urllib.error.HTTPError("http://x", 401, "no", {}, io.BytesIO(b"invalid key"))
        client, calls = self.client()
        with mock.patch("urllib.request.urlopen", side_effect=err):
            with self.assertRaises(ApiError):
                list(client.chat_stream("m", []))
        self.assertFalse(calls[0]["ok"])


if __name__ == "__main__":
    unittest.main()
