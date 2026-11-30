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


class TestPortedPromptAndQualityGuards(unittest.TestCase):
    """覆盖全链路提示词升级、自包含检查、去草稿独白、沙箱验题、近似去重、防模板扎堆与独立解析重写。"""

    def test_upgraded_prompts_and_knowledge_prefix_stripping(self):
        from lectio import knowledge, prompts

        self.assertIn("blueprint", prompts.PROMPT_EXERCISE_USER)
        self.assertIn("reasoning", prompts.PROMPT_EXERCISE_USER)
        self.assertIn("Haladyna", prompts.PROMPT_EXERCISE_SYSTEM)
        self.assertIn("讲义X指出", prompts.PROMPT_EXERCISE_SYSTEM)
        self.assertIn("根据讲义", prompts.PROMPT_EXERCISE_SYSTEM)
        self.assertIn("锁定事实", prompts.PROMPT_EXERCISE_EXPLANATION_SYSTEM)
        self.assertIn("explanations", prompts.PROMPT_EXERCISE_EXPLANATION_USER)
        self.assertIn("严禁用括号罗列子项", prompts.PROMPT_KNOWLEDGE_USER)

        pt = knowledge._clean_point({"name": "1.2.1 字符编码体系", "pages": [3], "brief": "ASCII与Unicode"}, 10)
        self.assertEqual(pt["title"], "字符编码体系")
        pt_cn = knowledge._clean_point({"name": "（二）早期计算工具演变", "pages": [2]}, 10)
        self.assertEqual(pt_cn["title"], "早期计算工具演变")

    def test_self_contained_stem_and_blank_count_guards(self):
        bad_fig, reason_fig = ex.normalize_question(
            {
                "question": "如下图所示，该拓扑结构属于哪一种？",
                "options": {"a": "星型", "b": "环型", "c": "总线型", "d": "网状"},
                "answer": "a",
                "explanation": "星型结构以中央节点为中心连接各节点。",
                "page_number": 2,
            },
            "single",
            {2},
        )
        self.assertIsNone(bad_fig)
        self.assertIn("图表", reason_fig)

        bad_code, reason_code = ex.normalize_question(
            {
                "question": "执行以下 Python 代码后，输出结果是什么？",
                "options": {"a": "1", "b": "2", "c": "3", "d": "4"},
                "answer": "b",
                "explanation": "累加结果为 2。",
                "page_number": 2,
            },
            "single",
            {2},
        )
        self.assertIsNone(bad_code)
        self.assertIn("未给出完整内容", reason_code)

        bad_blank, reason_blank = ex.normalize_question(
            {
                "question": "采样包含 ____ 和 ____ 两个步骤。",
                "answer": ["时间离散化"],
                "explanation": "包含采样与量化。",
                "page_number": 3,
            },
            "blank",
            {3},
        )
        self.assertIsNone(bad_blank)
        self.assertIn("数量不一致", reason_blank)

    def test_explanation_cleaning_monologue_and_judge_consistency(self):
        cleaned = ex.clean_explanation(
            "根据讲义第3页指出，**核心依据**：`2 ** 3 = 8`。\n\n**干扰项排错**：误算为 6。\n\n**易错提醒**：区分乘方与乘法。"
        )
        self.assertNotIn("**核心依据**", cleaned)
        self.assertIn("2 ** 3 = 8", cleaned)
        self.assertNotIn("\n\n", cleaned)

        q_ok, err_ok = ex.normalize_question(
            {
                "question": "无损压缩解压后能否完全还原原始数据？",
                "options": {"a": "能完全还原", "b": "会丢失高频", "c": "仅保留轮廓", "d": "无法解压"},
                "answer": "a",
                "explanation": cleaned,
                "difficulty": "中等",
                "page_number": 3,
            },
            "single",
            {3},
        )
        self.assertEqual(err_ok, "")
        self.assertEqual(q_ok["difficulty"], "中")
        # 多行解析在学习通 TXT 导出与校验中不应因空行被误拆题块
        check = ex.validate_xuexitong_export([{**q_ok, "id": "q1", "reviewed": True}])
        self.assertTrue(check["ok"], check)

        bad_mono, err_mono = ex.normalize_question(
            {
                "question": "位图由什么构成？",
                "options": {"a": "像素", "b": "公式", "c": "路径", "d": "锚点"},
                "answer": "a",
                "explanation": "等等，让我重新计算一下，我选择修改选项为像素。",
                "page_number": 1,
            },
            "single",
            {1},
        )
        self.assertIsNone(bad_mono)
        self.assertIn("自言自语", err_mono)

        bad_judge, err_judge = ex.normalize_question(
            {
                "question": "矢量图放大后会出现锯齿失真。",
                "answer": "b",
                "explanation": "判断依据：矢量图用数学公式描述轮廓，因此该说法正确\n易错提醒：注意区分位图与矢量图。",
                "page_number": 2,
            },
            "judge",
            {2},
        )
        self.assertIsNone(bad_judge)
        self.assertIn("自相矛盾", err_judge)

    def test_python_objective_sandbox_verifier_including_multiline_judge_and_quotes(self):
        # 1. 单选题算错结果被拦截，算对放行
        stem_calc = "执行以下 Python 代码后，输出结果是？\nx = 7 // 2 + 7 % 2\nprint(x)"
        opts_calc = {"a": "3", "b": "4", "c": "4.5", "d": "5"}
        bad_s, err_s = ex.normalize_question(
            {"question": stem_calc, "options": opts_calc, "answer": "a", "explanation": "整除加取余。", "page_number": 1},
            "single",
            {1},
        )
        self.assertIsNone(bad_s)
        self.assertIn("实际运行结果为 '4'", err_s)

        good_s, err_ok = ex.normalize_question(
            {"question": stem_calc, "options": opts_calc, "answer": "b", "explanation": "7 // 2 = 3，7 % 2 = 1，合计为 4。", "page_number": 1},
            "single",
            {1},
        )
        self.assertEqual(err_ok, "")
        self.assertIsNotNone(good_s)

        # 2. 专门考 print("abc") 是否带引号时，不因剥引号误放行错误项 "'abc'"
        stem_quote = '执行以下 Python 代码后，输出结果是？\nprint("abc")'
        opts_quote = {"a": "abc", "b": "'abc'", "c": '"abc"', "d": "报错"}
        bad_q, err_q = ex.normalize_question(
            {"question": stem_quote, "options": opts_quote, "answer": "b", "explanation": "输出字符串内容。", "page_number": 1},
            "single",
            {1},
        )
        self.assertIsNone(bad_q)
        self.assertIn("不一致", err_q)
        good_q, err_q_ok = ex.normalize_question(
            {"question": stem_quote, "options": opts_quote, "answer": "a", "explanation": "print 输出字符串时不带外层引号。", "page_number": 1},
            "single",
            {1},
        )
        self.assertEqual(err_q_ok, "")
        self.assertIsNotNone(good_q)

        # 3. 多行判断题（结论写在最后一行）也能被沙箱检出错误标注
        stem_jf = "阅读以下 Python 代码：\nnums = [10, 20, 30]\nprint(len(nums))\n其输出结果是 4。"
        bad_jf, err_jf = ex.normalize_question(
            {"question": stem_jf, "answer": "a", "explanation": "列表包含元素。", "page_number": 1},
            "judge",
            {1},
        )
        self.assertIsNone(bad_jf)
        self.assertIn("实际运行结果为 '3'", err_jf)

        # 4. 单行表达式填空题验算
        stem_blank = "已知整数 x = 2025，表达式 x // 100 % 10 的计算结果为 ____。"
        bad_b, err_b = ex.normalize_question(
            {"question": stem_blank, "answer": ["2"], "explanation": "先整除再取余。", "page_number": 1},
            "blank",
            {1},
        )
        self.assertIsNone(bad_b)
        self.assertIn("实际运行结果为 '0'", err_b)

    def test_near_duplicate_protects_polarity_and_distinct_tokens(self):
        self.assertTrue(
            ex.is_near_duplicate_stem("无损压缩的核心特点是什么？", "无损压缩最核心的特点是什么？", same_kind=True)
        )
        self.assertFalse(
            ex.is_near_duplicate_stem("数字媒体的核心特征包括哪些？", "数字媒体的核心特征不包括哪些？", same_kind=True)
        )
        self.assertFalse(
            ex.is_near_duplicate_stem("表达式 7 // 2 的结果是？", "表达式 7 % 2 的结果是？", same_kind=True)
        )

    def test_monotony_pruning_and_replenishment_with_assistant_turn(self):
        from dataclasses import dataclass

        @dataclass
        class P:
            index: int
            text: str

        class SeqClient:
            def __init__(self, replies):
                self.replies = list(replies)
                self.seen = []

            def chat(self, model, messages, **kw):
                self.seen.append(list(messages))
                return self.replies.pop(0)

        def code_q(val: int) -> dict:
            return {
                "type": "single",
                "question": f"在 Python 中，执行以下代码后，输出结果是？\nx = {val}\nprint(x + 1)",
                "options": {"a": str(val), "b": str(val + 1), "c": str(val + 2), "d": str(val + 3)},
                "answer": "b",
                "explanation": f"x 为 {val}，加 1 输出 {val + 1}。",
                "page_number": 1,
            }

        # 请求 4 道单选：第 1 轮全套同一代码输出模板（上限 ceil(4/3)=2 道），触发第 2 轮换角度补齐 2 道
        r1 = json.dumps({"questions": [code_q(1), code_q(2), code_q(3), code_q(4)]}, ensure_ascii=False)
        r2 = json.dumps(
            {
                "questions": [
                    {
                        "type": "single",
                        "question": "Python 中不可变序列类型在原处修改元素时会抛出哪种异常？",
                        "options": {"a": "TypeError", "b": "ValueError", "c": "KeyError", "d": "IndexError"},
                        "answer": "a",
                        "explanation": "元组与字符串不支持原处元素赋值，抛出 TypeError。",
                        "page_number": 1,
                    },
                    {
                        "type": "single",
                        "question": "在需要去重且快速判断成员是否存在时，最适合选用哪种内置容器？",
                        "options": {"a": "列表 list", "b": "元组 tuple", "c": "集合 set", "d": "字符串 str"},
                        "answer": "c",
                        "explanation": "集合基于哈希表实现，天然去重且成员查询平均 O(1)。",
                        "page_number": 1,
                    },
                ]
            },
            ensure_ascii=False,
        )
        client = SeqClient([r1, r2])
        res = ex.generate(client, "m", [P(1, "Python 序列与集合基础讲义内容。" * 5)], {"single": 4})
        self.assertEqual(len(client.seen), 2)
        # 验证重试轮严格交替角色（system, user, assistant, user）且附带了已采用题干防重提示
        self.assertEqual([m["role"] for m in client.seen[1]], ["system", "user", "assistant", "user"])
        self.assertIn("以下题目已采用", client.seen[1][-1]["content"])
        self.assertEqual(len(res["questions"]), 4)

    def test_dedicated_explanation_generator_and_docx_linebreaks(self):
        from lectio import exams

        class FakeExpClient:
            def chat(self, model, messages, **kw):
                return json.dumps(
                    {
                        "explanations": [
                            {
                                "no": 1,
                                "flag": "ok",
                                "flag_reason": "",
                                "explanation": "**核心依据**：采样率不低于最高频率 2 倍。\n**易错提醒**：注意区分最高频率与带宽。",
                            },
                            {
                                "no": 2,
                                "flag": "mismatch",
                                "flag_reason": "标准答案与题干计算结果矛盾",
                                "explanation": "",
                            },
                        ]
                    },
                    ensure_ascii=False,
                )

        qs = [
            {
                "id": "q1",
                "type": "single",
                "question": "执行以下代码：\nx = 2\nprint(x * 2)",
                "options": {"a": "2", "b": "4", "c": "6", "d": "8"},
                "answer": "b",
                "explanation": "",
                "knowledge_points": ["基础运算"],
                "page": 1,
                "reviewed": True,
            },
            {
                "id": "q2",
                "type": "judge",
                "question": "错误命题示例。",
                "options": {"a": "正确", "b": "错误"},
                "answer": "a",
                "explanation": "",
                "page": 1,
                "reviewed": True,
            },
        ]
        out = ex.generate_question_explanations(FakeExpClient(), "m", qs)
        self.assertIn(1, out["explanations"])
        self.assertNotIn("**", out["explanations"][1])
        self.assertIn("\n", out["explanations"][1])
        self.assertEqual(out["flags"], {2: "标准答案与题干计算结果矛盾"})

        # 验证试卷 Word 导出将多行题干与分段解析转为 <w:br/> 换行
        qs[0]["explanation"] = out["explanations"][1]
        paper = exams.generate_exam(
            [{**qs[0], "chapter": "第1章"}],
            title="期末卷",
            chapters=["第1章"],
            sections=[{"type": "single", "count": 1, "scoreEach": 100}],
            total_score=100,
        )
        docx_bytes = exams.export_docx_teacher(paper, "A")
        with zipfile.ZipFile(io.BytesIO(docx_bytes)) as zf:
            xml_text = zf.read("word/document.xml").decode("utf-8")
            self.assertIn("<w:br/>", xml_text)


if __name__ == "__main__":
    unittest.main()
