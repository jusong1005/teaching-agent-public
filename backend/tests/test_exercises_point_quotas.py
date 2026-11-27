"""按知识点定量精确出题（`generate_by_point_quotas` 与 `pointQuotas` API）单元测试。"""
from __future__ import annotations

import json
import re
import sys
import threading
import unittest
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from lectio import exercises as ex  # noqa: E402
from lectio import knowledge as kn  # noqa: E402

try:
    from test_server import HAS_FLASK, ServerTestCase, server
except ImportError:  # pragma: no cover
    HAS_FLASK = False
    ServerTestCase = unittest.TestCase  # type: ignore[misc,assignment]


@dataclass
class P:
    index: int
    text: str
    topic: str = ""


def make_question(
    kind: str,
    stem: str,
    page: int | str,
    kps: list[str],
    answer: str | list[str] | None = None,
) -> dict:
    if kind == "judge":
        return {
            "type": "judge",
            "question": stem,
            "page_number": page,
            "options": {"a": "正确", "b": "错误"},
            "answer": answer or "a",
            "explanation": f"{stem}的解析说明。",
            "knowledge_points": kps,
        }
    return {
        "type": kind,
        "question": stem,
        "page_number": page,
        "options": {"a": "选项甲", "b": "选项乙", "c": "选项丙", "d": "选项丁"},
        "answer": answer or (["a", "c"] if kind == "multiple" else "b"),
        "explanation": f"{stem}的解析说明。",
        "knowledge_points": kps,
    }


class QuotaAwareFakeClient:
    """线程安全的假模型客户端：解析提示词中的题型与各知识点配额，精准返回对应题目并记录调用。"""

    def __init__(self, handler=None, spent_cny: float = 0.0123):
        self._lock = threading.Lock()
        self.calls: list[dict] = []
        self.active_workers = 0
        self.max_concurrent = 0
        self.spent_cny = spent_cny
        self._seq = 0
        self._handler = handler

    def chat(self, model: str, messages: list[dict], **kw) -> str:
        user_prompt = messages[-1]["content"]
        with self._lock:
            self.active_workers += 1
            self.max_concurrent = max(self.max_concurrent, self.active_workers)
            self._seq += 1
            call_no = self._seq
            self.calls.append({"model": model, "messages": messages, "kw": kw})

        try:
            if self._handler is not None:
                return self._handler(user_prompt, call_no, messages, kw)

            kind_match = re.search(r'type 填 "(single|multiple|judge)"', user_prompt)
            kind = kind_match.group(1) if kind_match else "single"
            kp_specs = re.findall(
                r"- 知识点「([^」]+)」（对应讲义编号：([^）]+)）：必须出 (\d+) 道",
                user_prompt,
            )
            avoided = {ex.stem_key(line[2:]) for line in user_prompt.splitlines() if line.startswith("- ")}
            questions = []
            for title, pages_str, count_str in kp_specs:
                first_page = int(re.search(r"\d+", pages_str).group())
                needed = int(count_str)
                idx = 1
                while needed > 0:
                    stem = f"围绕{title}考查的{ex.TYPE_LABELS[kind]}第{idx}题是什么？"
                    idx += 1
                    if ex.stem_key(stem) in avoided:
                        continue
                    questions.append(make_question(kind, stem, first_page, [title]))
                    needed -= 1
            return json.dumps({"questions": questions, "summary": "按知识点配额生成小结"}, ensure_ascii=False)
        finally:
            with self._lock:
                self.active_workers -= 1


class TestGenerateByPointQuotas(unittest.TestCase):
    """覆盖 `exercises.generate_by_point_quotas` 的多题型配额、上下文裁剪、归位截断、并发分批与空页跳过。"""

    def setUp(self):
        # 包含短讲义页（<35 字，验证不会被 filter_content_pages 误删）与无关讲义页（第 6 页）
        self.pages = [
            P(1, "第一章 数字媒体技术导论封面"),
            P(2, "媒质是存储信息的实体。"),  # 故意短于 35 字，验证关联知识点的页不会被过滤掉
            P(3, "感觉媒体、表示媒体、表现媒体、存储媒体与传输媒体是五种基本媒体类型，各自承担不同职责。"),
            P(4, "奈奎斯特采样定理要求采样频率不低于信号最高频率的两倍，量化位数决定动态范围与信噪比。"),
            P(5, "无损压缩可完全还原原始数据，有损压缩利用人类视觉或听觉冗余换取更高压缩比。"),
            P(6, "本章无关附录与拓展阅读材料，不应出现在无关批次的讲义上下文里。" * 2),
        ]
        self.knowledge = {
            "source": "model",
            "sections": [
                {
                    "number": "1.1",
                    "title": "数字媒体概述",
                    "pages": [2, 3],
                    "points": [
                        {"title": "媒质与媒介", "pages": [2]},
                        {"title": "媒体五种类型", "pages": [3]},
                    ],
                },
                {
                    "number": "1.2",
                    "title": "音频数字化",
                    "pages": [4, 5],
                    "points": [
                        {"title": "采样与量化", "pages": [4]},
                        {"title": "有损与无损压缩", "pages": [5]},
                        {"title": "仅在目录提及的概念", "pages": []},
                    ],
                },
                {
                    "number": "1.3",
                    "title": "附录",
                    "pages": [6],
                    "points": [
                        {"title": "拓展阅读", "pages": [6]},
                    ],
                },
            ],
        }

    def test_constants_and_quota_blocks(self):
        self.assertEqual(ex.MAX_PER_POINT_TYPE, 20)
        self.assertEqual(ex.MAX_QUOTA_TOTAL, 120)
        text = ex.build_quota_blocks(
            "multiple",
            [({"title": "媒质与媒介", "pages": [2, 3]}, 2), ({"title": "采样与量化", "pages": [4]}, 1)],
            avoid=["已有旧题干？"],
        )
        self.assertIn("多选题的正确选项至少两个", text)
        self.assertIn("- 知识点「媒质与媒介」（对应讲义编号：2、3）：必须出 2 道多选题", text)
        self.assertIn("- 知识点「采样与量化」（对应讲义编号：4）：必须出 1 道多选题", text)
        self.assertIn("本批合计共 3 道多选题，各知识点题量必须严格对齐", text)
        self.assertIn("- 已有旧题干？", text)

    def test_mixed_quotas_context_cropping_dedupe_and_canonical_names(self):
        existing = [{"question": "媒质与媒介的旧单选题是什么？"}]

        def custom_handler(user_prompt: str, call_no: int, _messages: list[dict], _kw: dict) -> str:
            if 'type 填 "single"' in user_prompt:
                # KP1 请求 2 单选（返回 1 道与 existing 重复 + 3 道新题，测试去重与截断到 2 道）
                # KP2 请求 1 单选（返回带变体名「采样和量化」+ 合法副知识点「有损与无损压缩」+ 非法名「乱起名」）
                qs = [
                    make_question("single", "媒质与媒介的旧单选题是什么?", 2, ["媒质与媒介"]),
                    make_question("single", "物理存储实体在数字媒体中称为什么？", 2, ["媒质和媒介", "媒体五种类型", "瞎编词"]),
                    make_question("single", "承载并传递信息的符号系统称为什么？", 2, ["媒质与媒介"]),
                    make_question("single", "媒质与媒介超额生成的第三道题是什么？", 2, ["媒质与媒介"]),
                    make_question("single", "奈奎斯特采样频率至少应为最高频率的几倍？", 4, ["乱起名", "采样和量化", "有损与无损压缩"]),
                ]
                return json.dumps({"questions": qs, "summary": "精准命题总结"}, ensure_ascii=False)
            if 'type 填 "multiple"' in user_prompt:
                qs = [
                    make_question("multiple", "音频数字化过程包含哪些核心环节？", 4, ["采样与量化"]),
                    make_question("multiple", "影响数字音频质量的参数有哪些？", 4, ["采样与量化"]),
                ]
                return json.dumps({"questions": qs}, ensure_ascii=False)
            # judge: KP1 请求 1 道判断
            qs = [
                make_question("judge", "光盘和光纤本身属于存储或传输媒质。", 2, ["媒质与媒介"], answer="正确"),
            ]
            return json.dumps({"questions": qs}, ensure_ascii=False)

        client = QuotaAwareFakeClient(handler=custom_handler)
        quotas = [
            # 未显式传 pages，验证自动从 knowledge 按 (section, title) 解析出 [2]
            {"title": "媒质与媒介", "section": "1.1", "single": 2, "multiple": 0, "judge": 1},
            {"title": "采样与量化", "section": "1.2 音频数字化", "pages": [4], "single": 1, "multiple": 2, "judge": 0},
            # 全部为 0 的条目应直接忽略
            {"title": "拓展阅读", "section": "1.3", "pages": [6], "single": 0, "multiple": 0, "judge": 0},
        ]

        res = ex.generate_by_point_quotas(
            client, "m", self.pages, quotas, existing=existing, knowledge=self.knowledge
        )

        self.assertEqual(res["summary"], "精准命题总结")
        self.assertEqual(res["notes"], [])
        qs = res["questions"]
        self.assertEqual(len(qs), 6)  # KP1: 2单+1判=3；KP2: 1单+2多=3

        by_kp_type: dict[tuple[str, str], list[dict]] = {}
        for q in qs:
            self.assertFalse(q["reviewed"])
            self.assertTrue(q["id"])
            key = (q["knowledge_points"][0], q["type"])
            by_kp_type.setdefault(key, []).append(q)

        self.assertEqual(len(by_kp_type[("媒质与媒介", "single")]), 2)
        self.assertEqual(len(by_kp_type[("媒质与媒介", "judge")]), 1)
        self.assertEqual(len(by_kp_type[("采样与量化", "single")]), 1)
        self.assertEqual(len(by_kp_type[("采样与量化", "multiple")]), 2)

        # 验证首项强制为标准名、保留合法副知识点、剔除非法名，且去重生效
        stems = [q["question"] for q in qs]
        self.assertNotIn("媒质与媒介的旧单选题是什么?", stems)
        self.assertNotIn("媒质与媒介超额生成的第三道题是什么？", stems)
        kp1_first = by_kp_type[("媒质与媒介", "single")][0]
        self.assertEqual(kp1_first["knowledge_points"], ["媒质与媒介", "媒体五种类型"])
        kp2_single = by_kp_type[("采样与量化", "single")][0]
        self.assertEqual(kp2_single["knowledge_points"], ["采样与量化", "有损与无损压缩"])

        # 验证每个题型调用只裁剪了本批涉及的目标讲义页，不含无关页（如第 1、3、5、6 页）
        prompts_by_kind = {}
        for call in client.calls:
            up = call["messages"][-1]["content"]
            k = re.search(r'type 填 "(single|multiple|judge)"', up).group(1)
            prompts_by_kind[k] = up

        self.assertIn("【讲义 2】", prompts_by_kind["single"])  # 短页未被 filter_content_pages 误删
        self.assertIn("【讲义 4】", prompts_by_kind["single"])
        self.assertNotIn("【讲义 3】", prompts_by_kind["single"])
        self.assertNotIn("【讲义 6】", prompts_by_kind["single"])

        self.assertIn("【讲义 4】", prompts_by_kind["multiple"])
        self.assertNotIn("【讲义 2】", prompts_by_kind["multiple"])
        self.assertNotIn("【讲义 6】", prompts_by_kind["multiple"])

        self.assertIn("【讲义 2】", prompts_by_kind["judge"])
        self.assertNotIn("【讲义 4】", prompts_by_kind["judge"])

    def test_page_fallback_and_shortfall_notes(self):
        """验证模型漏填 knowledge_points 时按页码/缺额兜底归位，以及产出不足时记录 notes。"""
        def handler(_prompt: str, _call_no: int, _messages: list[dict], _kw: dict) -> str:
            # KP1 请求 2 道、KP2 请求 2 道；只返回 1 道带页码 2（无知识点名）+ 1 道无页码无知识点名
            qs = [
                make_question("single", "存储实体与信息载体有什么区别？", 2, []),
                make_question("single", "量化位数越高对动态范围有何影响？", 99, []),
            ]
            return json.dumps({"questions": qs}, ensure_ascii=False)

        client = QuotaAwareFakeClient(handler=handler)
        quotas = [
            {"title": "媒质与媒介", "pages": [2], "single": 2},
            {"title": "采样与量化", "pages": [4], "single": 2},
        ]
        res = ex.generate_by_point_quotas(client, "m", self.pages, quotas, knowledge=self.knowledge)
        self.assertEqual(len(res["questions"]), 2)
        # 第一题按 page=2 归入「媒质与媒介」；第二题 page=99->0，词面命中「量化」兜底归入「采样与量化」并补齐页码 4
        self.assertEqual(res["questions"][0]["knowledge_points"], ["媒质与媒介"])
        self.assertEqual(res["questions"][1]["knowledge_points"], ["采样与量化"])
        self.assertEqual(res["questions"][1]["page"], 4)
        self.assertIn("知识点「媒质与媒介」的单选题请求 2 道，实际生成 1 道", res["notes"])
        self.assertIn("知识点「采样与量化」的单选题请求 2 道，实际生成 1 道", res["notes"])

    def test_batches_over_six_points_and_over_eighteen_questions_concurrently(self):
        """验证超过 6 个知识点或单批超过 18 道题时自动切分 batch 并通过线程池并发调用。"""
        import time as _time

        pages = [P(i, f"第{i}节核心知识点讲义正文：详细介绍概念{i}的原理与应用场景。") for i in range(1, 10)]
        quotas_8_points = [
            {"title": f"知识点{i}", "section": f"1.{i}", "pages": [i], "single": 2, "multiple": 0, "judge": 0}
            for i in range(1, 9)
        ]

        def slow_handler(user_prompt: str, call_no: int, messages: list[dict], kw: dict) -> str:
            _time.sleep(0.05)
            return QuotaAwareFakeClient().chat("m", messages, **kw)

        client = QuotaAwareFakeClient(handler=slow_handler)
        res = ex.generate_by_point_quotas(client, "m", pages, quotas_8_points)

        # 8 个知识点（每点 2 道 = 16 道）：因每批最多 6 个知识点，自动拆成 6 + 2 两个 batch
        self.assertEqual(len(client.calls), 2)
        self.assertGreaterEqual(client.max_concurrent, 2)
        self.assertEqual(len(res["questions"]), 16)
        self.assertEqual(res["notes"], [])

        batch1_prompt = client.calls[0]["messages"][-1]["content"]
        batch2_prompt = client.calls[1]["messages"][-1]["content"]
        prompts_combined = [batch1_prompt, batch2_prompt]
        self.assertTrue(any("【讲义 1】" in p and "【讲义 7】" not in p for p in prompts_combined))
        self.assertTrue(any("【讲义 7】" in p and "【讲义 1】" not in p for p in prompts_combined))

        # 验证单批总题数上限 18 道：4 个知识点 × 6 道 = 24 道 -> 拆成 (3×6=18) + (1×6=6) 两批
        quotas_24_questions = [
            {"title": f"知识点{i}", "section": f"1.{i}", "pages": [i], "single": 6}
            for i in range(1, 5)
        ]
        client2 = QuotaAwareFakeClient()
        res2 = ex.generate_by_point_quotas(client2, "m", pages, quotas_24_questions)
        self.assertEqual(len(client2.calls), 2)
        self.assertEqual(len(res2["questions"]), 24)
        self.assertEqual(res2["notes"], [])

    def test_skips_empty_or_blank_page_points_with_notes(self):
        """验证空页码或对应页无讲义正文的知识点自动跳过并写入 notes。"""
        pages_with_blank = [*self.pages, P(7, "   ")]
        quotas = [
            {"title": "仅在目录提及的概念", "section": "1.2", "single": 2},  # knowledge 中 pages=[]
            {"title": "空白讲义知识点", "pages": [7], "multiple": 1},        # 第 7 页无正文
            {"title": "媒质与媒介", "section": "1.1", "single": 1},          # 正常有效知识点
        ]
        client = QuotaAwareFakeClient()
        res = ex.generate_by_point_quotas(client, "m", pages_with_blank, quotas, knowledge=self.knowledge)
        self.assertEqual(len(client.calls), 1)
        self.assertEqual(len(res["questions"]), 1)
        self.assertEqual(res["questions"][0]["knowledge_points"], ["媒质与媒介"])
        self.assertIn("知识点「仅在目录提及的概念」未关联有效讲义页码，已跳过", res["notes"])
        self.assertIn("知识点「空白讲义知识点」未关联有效讲义页码，已跳过", res["notes"])

        # 全部知识点均无有效页码时，不调模型且返回跳过提示
        client_empty = QuotaAwareFakeClient()
        res_empty = ex.generate_by_point_quotas(
            client_empty,
            "m",
            self.pages,
            [{"title": "空点A", "pages": [], "single": 1}],
        )
        self.assertEqual(len(client_empty.calls), 0)
        self.assertEqual(res_empty["questions"], [])
        self.assertEqual(res_empty["notes"], ["知识点「空点A」未关联有效讲义页码，已跳过"])


@unittest.skipUnless(HAS_FLASK, "没装 Flask")
class TestPointQuotasApi(ServerTestCase):
    """覆盖 `POST /api/courses/<id>/exercises/generate` 的 `pointQuotas` 参数校验、成功流与向后兼容。"""

    URL = "/api/courses/测试课/exercises/generate"

    def setUp(self):
        super().setUp()
        self.course = self.out_root / "测试课"
        # 为第 2、3 页补齐讲义文件，使 1/2/3 页均有可用讲义
        (self.course / "notes" / "page_002.md").write_text(
            "媒质是存储信息的实体，媒介是传递信息的载体。", encoding="utf-8"
        )
        (self.course / "notes" / "page_003.md").write_text(
            "奈奎斯特采样定理要求采样频率至少为最高频率的两倍。", encoding="utf-8"
        )
        kn.save(
            self.course,
            [
                {
                    "number": "1.1",
                    "title": "数字媒体概述",
                    "pages": [1, 2],
                    "points": [
                        {"title": "导论概念", "pages": [1]},
                        {"title": "媒质与媒介", "pages": [2]},
                    ],
                },
                {
                    "number": "1.2",
                    "title": "音频基础",
                    "pages": [3],
                    "points": [
                        {"title": "采样定理", "pages": [3]},
                        {"title": "目录空概念", "pages": []},
                    ],
                },
            ],
        )

    def post_gen(self, client, body: dict):
        captured_budgets: list[float] = []

        def fake_task_client(_course: str, budget: float, _prefix: str):
            captured_budgets.append(budget)
            return client, SimpleNamespace(text_model="m")

        with mock.patch.object(server, "_task_client", side_effect=fake_task_client):
            resp = self.client.post(self.URL, json=body)
        return resp, captured_budgets

    def test_point_quotas_success_and_dynamic_budget(self):
        fake = QuotaAwareFakeClient(spent_cny=0.0356)
        body = {
            "pointQuotas": [
                # 测试 section 传 "1.1"
                {"title": "媒质与媒介", "section": "1.1", "single": 2, "multiple": 0, "judge": 1},
                # 测试 section 传空串回退按 title 匹配
                {"title": "采样定理", "section": "", "single": 1, "multiple": 2, "judge": 0},
                # 测试全 0 条目自动过滤
                {"title": "导论概念", "section": "1.1 数字媒体概述", "single": 0, "multiple": 0, "judge": 0},
                # 测试混合一个空页码知识点：整体仍可执行，并在 notes 中提示跳过
                {"title": "目录空概念", "section": "1.2", "single": 1, "multiple": 0, "judge": 0},
            ]
        }
        # total_wanted = 3 + 3 + 1 = 7 -> budget = max(1.0, round(0.5 + 7*0.04, 2)) = 1.0
        resp, budgets = self.post_gen(fake, body)
        self.assertEqual(resp.status_code, 200, resp.data)
        self.assertEqual(budgets, [1.0])

        data = resp.get_json()
        self.assertEqual(data["added"], 6)
        self.assertEqual(len(data["questions"]), 6)
        self.assertEqual(data["costCny"], 0.0356)
        self.assertIn("知识点「目录空概念」未关联有效讲义页码，已跳过", data["notes"])
        # 返回 payload 带上对齐图谱后的 graph_points
        self.assertTrue(all(q.get("graph_points") for q in data["questions"]))
        # 已持久化到 习题.json
        saved = ex.load(self.course)
        self.assertEqual(len(saved["questions"]), 6)

        # 测试大题量动态预算：total_wanted = 30 -> round(0.5 + 30 * 0.04, 2) = 1.7 > 1.0
        fake_large = QuotaAwareFakeClient(spent_cny=0.25)
        resp2, budgets2 = self.post_gen(
            fake_large,
            {
                "pointQuotas": [
                    {"title": "媒质与媒介", "section": "1.1", "single": 15, "multiple": 0, "judge": 0},
                    {"title": "采样定理", "section": "1.2 音频基础", "single": 0, "multiple": 15, "judge": 0},
                ]
            },
        )
        self.assertEqual(resp2.status_code, 200, resp2.data)
        self.assertEqual(budgets2, [1.7])
        self.assertEqual(resp2.get_json()["added"], 30)

    def test_point_quotas_validation_errors_return_400(self):
        fake = QuotaAwareFakeClient()

        # 1. 非列表
        r, _ = self.post_gen(fake, {"pointQuotas": "invalid"})
        self.assertEqual(r.status_code, 400)

        # 2. 空列表
        r, _ = self.post_gen(fake, {"pointQuotas": []})
        self.assertEqual(r.status_code, 400)
        self.assertIn("请至少选择一个知识点并设置题量", r.get_json()["message"])

        # 3. 负数题量（即使三项之和 <= 0 也必须报参数非法 400）
        r, _ = self.post_gen(fake, {"pointQuotas": [{"title": "媒质与媒介", "single": -1, "multiple": 0, "judge": 0}]})
        self.assertEqual(r.status_code, 400)

        # 4. 单知识点单题型超 20
        r, _ = self.post_gen(fake, {"pointQuotas": [{"title": "媒质与媒介", "single": 21, "multiple": 0, "judge": 0}]})
        self.assertEqual(r.status_code, 400)

        # 5. 非整数（小数、布尔值、字母）
        for bad_val in (1.5, True, "abc"):
            r, _ = self.post_gen(fake, {"pointQuotas": [{"title": "媒质与媒介", "single": bad_val}]})
            self.assertEqual(r.status_code, 400)

        # 6. 全部为 0
        r, _ = self.post_gen(
            fake,
            {
                "pointQuotas": [
                    {"title": "媒质与媒介", "single": 0, "multiple": 0, "judge": 0},
                    {"title": "采样定理", "single": 0, "multiple": 0, "judge": 0},
                ]
            },
        )
        self.assertEqual(r.status_code, 400)
        self.assertIn("请至少为一个知识点设置大于 0 的题量", r.get_json()["message"])

        # 7. 总计超过 120 道（3 个知识点 × 每点 20+20+5 = 135 > 120）
        r, _ = self.post_gen(
            fake,
            {
                "pointQuotas": [
                    {"title": "导论概念", "single": 20, "multiple": 20, "judge": 5},
                    {"title": "媒质与媒介", "single": 20, "multiple": 20, "judge": 5},
                    {"title": "采样定理", "single": 20, "multiple": 20, "judge": 5},
                ]
            },
        )
        self.assertEqual(r.status_code, 400)
        self.assertIn("单次最多生成 120 道题", r.get_json()["message"])

        # 8. 所选知识点全部未找到或全部无有效讲义页码
        r, _ = self.post_gen(fake, {"pointQuotas": [{"title": "不存在的知识点", "single": 2}]})
        self.assertEqual(r.status_code, 400)
        self.assertIn("所选知识点未找到或尚未关联讲义页码", r.get_json()["message"])

        r, _ = self.post_gen(fake, {"pointQuotas": [{"title": "目录空概念", "section": "1.2", "single": 2}]})
        self.assertEqual(r.status_code, 400)
        self.assertIn("所选知识点未找到或尚未关联讲义页码", r.get_json()["message"])

        self.assertEqual(len(fake.calls), 0)

    def test_backward_compatibility_without_point_quotas(self):
        """未传 `pointQuotas`（或传 `None`）时，保持原有按页码范围与 `points` 出题逻辑不变。"""
        reply1 = json.dumps(
            {"questions": [make_question("single", "整章模式下媒质是什么？", 2, ["媒质与媒介"])]},
            ensure_ascii=False,
        )
        fake1 = QuotaAwareFakeClient(handler=lambda *_: reply1)
        r1, _ = self.post_gen(fake1, {"single": 1, "pageFrom": 1, "pageTo": 3})
        self.assertEqual(r1.status_code, 200, r1.data)
        self.assertEqual(r1.get_json()["added"], 1)

        reply2 = json.dumps(
            {"questions": [make_question("judge", "采样频率需满足奈奎斯特准则。", 3, ["采样定理"], answer="a")]},
            ensure_ascii=False,
        )
        fake2 = QuotaAwareFakeClient(handler=lambda *_: reply2)
        r2, _ = self.post_gen(fake2, {"pointQuotas": None, "points": ["采样定理"], "judge": 1})
        self.assertEqual(r2.status_code, 200, r2.data)
        self.assertEqual(r2.get_json()["added"], 1)
        self.assertIn("【命题聚焦要求】", fake2.calls[0]["messages"][-1]["content"])


if __name__ == "__main__":
    unittest.main()
