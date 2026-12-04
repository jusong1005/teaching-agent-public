"""AI 备课共创助手（@ 引用上下文 + 流式对话 + 研究生拔高题草稿一键入库）专项测试。

不联网、不花钱。
"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_BACKEND = Path(__file__).resolve().parent.parent
for _path in (_BACKEND / "src", _BACKEND, Path(__file__).resolve().parent):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

import catalog as catalog_mod  # noqa: E402
import server  # noqa: E402
from lectio import assistant, exercises, knowledge, paths, providers as providers_mod, store  # noqa: E402


def _write_chapter(out_dir: Path, name: str) -> Path:
    cdir = out_dir / name
    (cdir / "notes").mkdir(parents=True, exist_ok=True)
    (cdir / "讲稿").mkdir(parents=True, exist_ok=True)
    (cdir / "notes" / "page_001.md").write_text(
        "反向传播算法通过链式法则从输出层逐层计算损失函数对各层权重的梯度。",
        encoding="utf-8",
    )
    (cdir / "notes" / "page_002.md").write_text(
        "在深层网络中，若激活函数导数长期小于1，连乘会导致梯度消失；反之可能引发梯度爆炸。残差连接与归一化可缓解该问题。",
        encoding="utf-8",
    )
    (cdir / "讲稿" / "page_001.md").write_text(
        "这一页来看反向传播算法，它利用链式法则从输出层把梯度一层一层算回来。",
        encoding="utf-8",
    )
    (cdir / "讲稿" / "page_002.md").write_text(
        "网络层数很深时，激活函数导数连续相乘容易越来越小，形成梯度消失，残差连接可以缓解这个问题。",
        encoding="utf-8",
    )
    (cdir / "report.json").write_text(
        json.dumps(
            {
                "title": name,
                "pages": [
                    {
                        "index": 1,
                        "section": "1.1 反向传播",
                        "topic": "反向传播链式法则",
                        "raw_text": "1.1 反向传播",
                        "note_final": "反向传播算法通过链式法则从输出层逐层计算损失函数对各层权重的梯度。",
                        "script": "这一页来看反向传播算法，它利用链式法则从输出层把梯度一层一层算回来。",
                        "script_clean": "这一页来看反向传播算法，它利用链式法则从输出层把梯度一层一层算回来。",
                    },
                    {
                        "index": 2,
                        "section": "1.1 反向传播",
                        "topic": "梯度消失与残差缓解",
                        "raw_text": "梯度消失与梯度爆炸",
                        "note_final": "在深层网络中，若激活函数导数长期小于1，连乘会导致梯度消失；反之可能引发梯度爆炸。残差连接与归一化可缓解该问题。",
                        "script": "网络层数很深时，激活函数导数连续相乘容易越来越小，形成梯度消失，残差连接可以缓解这个问题。",
                        "script_clean": "网络层数很深时，激活函数导数连续相乘容易越来越小，形成梯度消失，残差连接可以缓解这个问题。",
                    },
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    knowledge.save(
        cdir,
        [
            {
                "number": "1.1",
                "title": "反向传播机制",
                "pages": [1, 2],
                "points": [
                    {
                        "title": "梯度消失与反向传播",
                        "brief": "链式法则求导及深层网络梯度消失的成因与缓解手段",
                        "pages": [1, 2],
                        "tags": ["重点", "难点"],
                    }
                ],
            }
        ],
    )
    exercises.save(
        cdir,
        {
            "summary": "反向传播基础",
            "questions": [
                {
                    "id": "q-base-01",
                    "type": "single",
                    "question": "反向传播算法计算多层神经网络梯度主要依赖哪条微积分法则？",
                    "options": {"a": "链式法则", "b": "洛必达法则", "c": "中值定理", "d": "积分换元法"},
                    "answer": "a",
                    "explanation": "核心依据：反向传播通过链式法则逐层回传误差梯度。\n易错提醒：注意区分求导法则与极限工具。",
                    "page": 1,
                    "difficulty": "易",
                    "knowledge_points": ["梯度消失与反向传播"],
                    "reviewed": True,
                }
            ],
        },
    )
    return cdir


class TestAssistantHelpers(unittest.TestCase):
    def test_parse_requested_exercise_counts(self):
        # 老师原话型：未写数字但含“面向研究生 / 更难”
        c1 = assistant.parse_requested_exercise_counts("帮我生成一些跟这个知识点相关的更难的题目，主要是面向研究生的")
        self.assertEqual(c1["short"], 2)
        self.assertEqual(c1["multiple"], 2)
        self.assertEqual(c1["single"], 2)

        # 显式指定分题型与中文数字
        c2 = assistant.parse_requested_exercise_counts("出3道简答题和两道多选题，偏推导")
        self.assertEqual(c2, {"single": 0, "multiple": 2, "judge": 0, "blank": 0, "short": 3})

        # 仅给总题数
        c3 = assistant.parse_requested_exercise_counts("帮我出5道面向研究生的难题")
        self.assertEqual(sum(c3.values()), 5)
        self.assertGreaterEqual(c3["short"], 2)

        # 显式传 counts 优先
        c4 = assistant.parse_requested_exercise_counts("随便出", explicit_counts={"single": 1, "short": 2})
        self.assertEqual(c4, {"single": 1, "multiple": 0, "judge": 0, "blank": 0, "short": 2})

    def test_looks_like_exercise_request(self):
        self.assertTrue(assistant.looks_like_exercise_request("帮我生成一些更难的题目，面向研究生的"))
        self.assertTrue(assistant.looks_like_exercise_request("出3道简答题"))
        self.assertFalse(assistant.looks_like_exercise_request("帮我解释一下为什么残差连接能缓解梯度消失"))


class TestAssistantApi(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        root = Path(self._tmp.name)
        self.out_dir = root / "output"
        self.work_dir = root / ".work"
        self.state_dir = root / ".state"
        self.out_dir.mkdir(parents=True, exist_ok=True)
        self.work_dir.mkdir(parents=True, exist_ok=True)
        self.state_dir.mkdir(parents=True, exist_ok=True)

        patches = [
            mock.patch.object(paths, "DEFAULT_OUT_DIR", self.out_dir),
            mock.patch.object(paths, "DEFAULT_WORK_DIR", self.work_dir),
            mock.patch.object(paths, "STATE_DIR", self.state_dir),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

        self.chapter_id = "第1章 深度学习基础"
        _write_chapter(self.out_dir, self.chapter_id)
        course = catalog_mod.create("深度学习", [self.chapter_id])
        self.group_id = course["id"]

        self.client = server.app.test_client()

    def test_mentions_catalog_and_context_assembly(self):
        resp = self.client.get(f"/api/assistant/mentions?group={self.group_id}&chapter={self.chapter_id}")
        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()
        self.assertEqual(len(data["points"]), 1)
        self.assertEqual(data["points"][0]["title"], "梯度消失与反向传播")
        self.assertEqual(data["points"][0]["questionCount"], 1)
        self.assertEqual(len(data["pages"]), 2)
        self.assertEqual(len(data["chapters"]), 1)
        self.assertEqual(len(data["questions"]), 1)

        assembled = assistant.assemble_context(
            [data["points"][0]],
            {self.chapter_id: self.out_dir / self.chapter_id},
            active_chapter_id=self.chapter_id,
        )
        self.assertIn("梯度消失与反向传播", assembled["contextText"])
        self.assertIn("残差连接", assembled["contextText"])
        self.assertIn("反向传播算法计算多层神经网络梯度", assembled["contextText"])
        self.assertEqual(assembled["focusPoints"], ["梯度消失与反向传播"])

    def test_streaming_chat_and_history_persistence(self):
        captured_messages: list[list[dict]] = []

        class FakeChatClient:
            spent_cny = 0.0021
            stage = ""

            def chat_stream(self, model, messages, **kw):
                captured_messages.append(messages)
                yield "针对研究生层次，"
                yield "可以从雅可比矩阵奇异值分布展开讲。"

        resolved = mock.Mock(text_model="deepseek-chat")
        mentions = self.client.get(
            f"/api/assistant/mentions?group={self.group_id}&chapter={self.chapter_id}"
        ).get_json()["points"]

        with mock.patch.object(server, "_task_client", return_value=(FakeChatClient(), resolved)):
            resp = self.client.post(
                "/api/assistant/chat",
                json={
                    "scope": self.group_id,
                    "groupId": self.group_id,
                    "chapterId": self.chapter_id,
                    "prompt": "怎么给研究生把这一块讲透？",
                    "mentions": mentions,
                },
            )
        self.assertEqual(resp.status_code, 200)
        body = resp.get_data(as_text=True)
        self.assertIn("event: meta", body)
        self.assertIn("event: delta", body)
        self.assertIn("雅可比矩阵奇异值分布", body)
        self.assertIn("event: done", body)

        # 验证上下文确实带入了 @ 知识点讲义
        self.assertIn("链式法则", captured_messages[0][-1]["content"])

        # 历史已落库并可清空
        hist = self.client.get(f"/api/assistant/history?scope={self.group_id}").get_json()
        self.assertEqual(len(hist["messages"]), 2)
        self.assertEqual(hist["messages"][0]["role"], "user")
        self.assertEqual(hist["messages"][1]["role"], "assistant")
        self.assertIn("雅可比矩阵", hist["messages"][1]["content"])

        cleared = self.client.post("/api/assistant/history/clear", json={"scope": self.group_id}).get_json()
        self.assertEqual(cleared["deleted"], 2)
        self.assertEqual(
            self.client.get(f"/api/assistant/history?scope={self.group_id}").get_json()["messages"],
            [],
        )

    def test_assistant_generate_exercises_and_import_draft(self):
        captured_prompts: list[str] = []

        class FakeExClient:
            spent_cny = 0.015

            def chat(self, model, messages, **kw):
                user_msg = messages[-1]["content"]
                captured_prompts.append(user_msg)
                if "简答题" in user_msg:
                    return json.dumps(
                        {
                            "blueprint": [{"no": 1, "kp": "梯度消失与反向传播", "bloom": "分析诊断", "angle": "推导追踪", "misconception": "忽略雅可比谱半径"}],
                            "questions": [
                                {
                                    "reasoning": "通过链式法则展开多层雅可比矩阵连乘并分析残差项引入恒等映射对特征值下界的保护。",
                                    "type": "short",
                                    "question": "从链式法则与雅可比矩阵连乘的角度，推导深层网络发生梯度消失的数学条件，并说明残差连接如何改变梯度回传路径。",
                                    "page_number": 2,
                                    "difficulty": "难",
                                    "options": {},
                                    "answer": "1. 反向传播中深层梯度含各层雅可比矩阵连乘，若谱范数长期小于1则呈指数衰减；2. 残差块输出 y=F(x)+x 使回传导数包含恒等项 I+dF/dx，即使子网络梯度较小仍能保持主干梯度畅通。",
                                    "explanation": "评分要点：写出链式法则连乘形式与谱范数条件，给出残差恒等项对梯度流的保护作用。\n常见漏答：仅背诵现象而未写出恒等映射导数项。",
                                    "knowledge_points": ["梯度消失与反向传播"],
                                }
                            ],
                            "summary": "梯度消失高阶推导",
                        },
                        ensure_ascii=False,
                    )
                return json.dumps({"blueprint": [], "questions": [], "summary": ""}, ensure_ascii=False)

        resolved = mock.Mock(text_model="deepseek-chat")
        mentions = self.client.get(
            f"/api/assistant/mentions?group={self.group_id}&chapter={self.chapter_id}"
        ).get_json()["points"]

        with mock.patch.object(server, "_task_client", return_value=(FakeExClient(), resolved)):
            resp = self.client.post(
                "/api/assistant/exercises",
                json={
                    "scope": self.group_id,
                    "groupId": self.group_id,
                    "chapterId": self.chapter_id,
                    "prompt": "帮我生成 1 道跟这个知识点相关的更难的简答题，主要是面向研究生的",
                    "mentions": mentions,
                },
            )
        self.assertEqual(resp.status_code, 200)
        payload = resp.get_json()
        self.assertEqual(len(payload["questions"]), 1)
        draft = payload["questions"][0]
        self.assertEqual(draft["type"], "short")
        self.assertEqual(draft["difficulty"], "难")
        self.assertEqual(draft["chapterId"], self.chapter_id)
        self.assertFalse(draft["imported"])
        self.assertIn("面向研究生", captured_prompts[0])
        self.assertIn("梯度消失与反向传播", captured_prompts[0])

        # 草稿生成时尚未直接写入 习题.json
        before_qs = exercises.load(self.out_dir / self.chapter_id)["questions"]
        self.assertEqual(len(before_qs), 1)

        # 一键入库
        imp = self.client.post(
            f"/api/courses/{self.chapter_id}/exercises/import-draft",
            json={
                "questions": [draft],
                "messageId": payload["assistantMessage"]["id"],
            },
        )
        self.assertEqual(imp.status_code, 200)
        imp_data = imp.get_json()
        self.assertEqual(imp_data["added"], 1)
        self.assertEqual(len(imp_data["questions"]), 2)
        newest = imp_data["questions"][0]
        self.assertFalse(newest["reviewed"])
        self.assertEqual(newest["graph_points"][0]["title"], "梯度消失与反向传播")

        # 历史消息里的草稿已被标为 imported=True
        hist = self.client.get(f"/api/assistant/history?scope={self.group_id}").get_json()
        self.assertTrue(hist["messages"][-1]["drafts"][0]["imported"])

        # 重复入库自动去重
        imp2 = self.client.post(
            f"/api/courses/{self.chapter_id}/exercises/import-draft",
            json={"questions": [draft]},
        ).get_json()
        self.assertEqual(imp2["added"], 0)
        self.assertEqual(imp2["skippedDuplicates"], 1)

    def test_rewrite_script_and_notes_apply_with_backup(self):
        class FakeRewriteClient:
            spent_cny = 0.008
            stage = ""

            def chat(self, model, messages, **kw):
                return json.dumps(
                    {
                        "pages": [
                            {
                                "slot": 1,
                                "page": 1,
                                "text": "反向传播的核心是链式法则。就像接力赛传递接力棒一样，误差从输出层出发，逐层把每个权重对最终误差的贡献精准算出来。",
                            },
                            {
                                "slot": 2,
                                "page": 2,
                                "text": "当网络堆到几十层时，每层导数都小于一，一路乘下来梯度很快衰减到几乎为零。残差连接专门开了一条直通车，把梯度原封不动送回浅层。",
                            },
                        ]
                    },
                    ensure_ascii=False,
                )

        resolved = mock.Mock(text_model="deepseek-chat")
        mentions = self.client.get(
            f"/api/assistant/mentions?group={self.group_id}&chapter={self.chapter_id}"
        ).get_json()["points"]

        with mock.patch.object(server, "_task_client", return_value=(FakeRewriteClient(), resolved)):
            resp = self.client.post(
                "/api/assistant/rewrite",
                json={
                    "scope": self.group_id,
                    "groupId": self.group_id,
                    "chapterId": self.chapter_id,
                    "target": "script",
                    "prompt": "讲得更生动详细一些，补一个直观类比",
                    "mentions": mentions,
                },
            )
        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()
        self.assertEqual(data["target"], "script")
        self.assertEqual(len(data["items"]), 2)
        self.assertFalse(data["items"][0]["applied"])

        # 生成预览阶段不应改动磁盘讲稿
        cdir = self.out_dir / self.chapter_id
        self.assertIn("这一页来看反向传播算法", (cdir / "讲稿" / "page_001.md").read_text(encoding="utf-8"))

        # 一键应用写回磁盘并备份旧稿
        apply_resp = self.client.post(
            "/api/assistant/rewrite/apply",
            json={
                "messageId": data["assistantMessage"]["id"],
                "items": [
                    {
                        "draftId": it["draftId"],
                        "chapterId": it["chapterId"],
                        "page": it["page"],
                        "target": "script",
                        "text": it["after"],
                    }
                    for it in data["items"]
                ],
            },
        )
        self.assertEqual(apply_resp.status_code, 200)
        ap = apply_resp.get_json()
        self.assertEqual(ap["appliedCount"], 2)
        self.assertEqual(ap["errors"], [])
        self.assertIn("接力赛", (cdir / "讲稿" / "page_001.md").read_text(encoding="utf-8"))
        self.assertIn("直通车", (cdir / "讲稿" / "page_002.md").read_text(encoding="utf-8"))

        # 确认备份已生成且历史记录里已标为 applied=True
        backups = list((self.work_dir / "script-backup" / self.chapter_id).glob("page_001.*.md"))
        self.assertEqual(len(backups), 1)
        hist = self.client.get(f"/api/assistant/history?scope={self.group_id}").get_json()
        self.assertTrue(all(d["applied"] for d in hist["messages"][-1]["drafts"]))

        # 测试讲义 target=notes 应用与备份
        note_apply = self.client.post(
            "/api/assistant/rewrite/apply",
            json={
                "items": [
                    {
                        "draftId": "n1",
                        "chapterId": self.chapter_id,
                        "page": 1,
                        "target": "notes",
                        "text": "反向传播利用链式法则逐层计算损失函数对各层参数的偏导数，是训练神经网络的核心算法。",
                    }
                ]
            },
        )
        self.assertEqual(note_apply.status_code, 200)
        self.assertEqual(note_apply.get_json()["appliedCount"], 1)
        self.assertIn("偏导数", (cdir / "notes" / "page_001.md").read_text(encoding="utf-8"))
        note_backups = list((self.work_dir / "notes-backup" / self.chapter_id).glob("page_001.*.md"))
        self.assertEqual(len(note_backups), 1)

    def test_inline_edit_text_endpoint(self):
        class FakeInlineClient:
            spent_cny = 0.0012
            stage = ""

            def chat(self, model, messages, **kw):
                return "「误差像接力棒一样[停顿]从输出层逐层传回每一层参数」"

        resolved = mock.Mock(text_model="deepseek-chat")
        with mock.patch.object(server, "_task_client", return_value=(FakeInlineClient(), resolved)):
            resp = self.client.post(
                "/api/assistant/inline-edit",
                json={
                    "chapterId": self.chapter_id,
                    "page": 1,
                    "target": "script",
                    "selectedText": "它利用链式法则从输出层把梯度一层一层算回来",
                    "fullText": "这一页来看反向传播算法，它利用链式法则从输出层把梯度一层一层算回来。",
                    "instruction": "改得更形象口语化",
                },
            )
        self.assertEqual(resp.status_code, 200)
        out = resp.get_json()
        # 自动剥离多余外层引号与 [停顿]
        self.assertEqual(out["replacement"], "误差像接力棒一样从输出层逐层传回每一层参数")

        bad = self.client.post(
            "/api/assistant/inline-edit",
            json={"target": "script", "selectedText": "", "instruction": "润色"},
        )
        self.assertEqual(bad.status_code, 400)

    def test_knowledge_ai_edit_point_and_section(self):
        class FakeGraphClient:
            spent_cny = 0.0035
            stage = ""

            def chat(self, model, messages, **kw):
                user_msg = messages[-1]["content"]
                if "当前选中的知识点" in user_msg:
                    return json.dumps(
                        {
                            "action": "split",
                            "summary": "已拆分为链式法则与梯度消失缓解 2 个子知识点",
                            "points": [
                                {
                                    "title": "反向传播链式法则",
                                    "pages": [1],
                                    "brief": "利用微积分链式法则自顶向下计算各层权重梯度",
                                    "tags": ["重点"],
                                    "classify": "理论",
                                    "goal": "掌握多层网络梯度反向传导推导过程",
                                },
                                {
                                    "title": "深层网络梯度消失与残差缓解",
                                    "pages": [2],
                                    "brief": "剖析连乘衰减机制及残差恒等映射的梯度保护作用",
                                    "tags": ["难点", "考点"],
                                    "classify": "理论",
                                    "goal": "能从雅可比矩阵角度解释残差网络为何易于训练",
                                },
                            ],
                        },
                        ensure_ascii=False,
                    )
                return json.dumps(
                    {
                        "action": "expand",
                        "summary": "在原有 2 个知识点基础上拓展梯度裁剪节点",
                        "sectionTitle": "反向传播与训练稳定性",
                        "points": [
                            {"title": "反向传播链式法则", "pages": [1], "brief": "链式法则求导"},
                            {"title": "深层网络梯度消失与残差缓解", "pages": [2], "brief": "残差缓解梯度消失"},
                            {"title": "梯度裁剪与归一化实战", "pages": [], "brief": "针对梯度爆炸与分布偏移的工程稳定手段", "tags": ["难点"]},
                        ],
                    },
                    ensure_ascii=False,
                )

        resolved = mock.Mock(text_model="deepseek-chat")
        with mock.patch.object(server, "_task_client", return_value=(FakeGraphClient(), resolved)):
            resp = self.client.post(
                f"/api/courses/{self.chapter_id}/knowledge/ai-edit",
                json={
                    "nodeKind": "point",
                    "sectionIndex": 0,
                    "pointIndex": 0,
                    "instruction": "拆分成 2 个更细的子知识点",
                },
            )
        self.assertEqual(resp.status_code, 200)
        prev = resp.get_json()
        self.assertEqual(prev["action"], "split")
        self.assertEqual(len(prev["beforePoints"]), 1)
        self.assertEqual(len(prev["afterPoints"]), 2)
        self.assertEqual(len(prev["nextSections"][0]["points"]), 2)

        # 仅预览，磁盘知识点尚未改动
        self.assertEqual(len(knowledge.load(self.out_dir / self.chapter_id)["sections"][0]["points"]), 1)

        # 老师确认写回
        save_resp = self.client.post(
            f"/api/courses/{self.chapter_id}/knowledge",
            json={"sections": prev["nextSections"]},
        )
        self.assertEqual(save_resp.status_code, 200)
        self.assertEqual(len(knowledge.load(self.out_dir / self.chapter_id)["sections"][0]["points"]), 2)

        # 再测试整节拓展
        with mock.patch.object(server, "_task_client", return_value=(FakeGraphClient(), resolved)):
            sec_resp = self.client.post(
                f"/api/courses/{self.chapter_id}/knowledge/ai-edit",
                json={
                    "nodeKind": "section",
                    "sectionIndex": 0,
                    "instruction": "补充 1 个前沿工程稳定手段知识点",
                },
            )
        self.assertEqual(sec_resp.status_code, 200)
        sec_prev = sec_resp.get_json()
        self.assertEqual(sec_prev["action"], "expand")
        self.assertEqual(len(sec_prev["afterPoints"]), 3)
        self.assertEqual(sec_prev["afterSectionTitle"], "反向传播与训练稳定性")

    def test_prompt_templates_crud_and_import(self):
        # 初始含系统内置模板
        r0 = self.client.get("/api/assistant/templates")
        self.assertEqual(r0.status_code, 200)
        builtins = r0.get_json()["templates"]
        self.assertGreaterEqual(len(builtins), 5)

        # 新建自定义模板
        r1 = self.client.post(
            "/api/assistant/templates",
            json={
                "name": "计算机考研真题风",
                "mode": "exercise",
                "stylePreset": "graduate",
                "prompt": "按计算机统考 408 风格生成 3 道综合分析题。",
            },
        )
        self.assertEqual(r1.status_code, 200)
        created = r1.get_json()["template"]
        self.assertFalse(created["builtin"])
        self.assertEqual(r1.get_json()["templates"][0]["id"], created["id"])

        # 内置模板不可删除
        bad_del = self.client.post("/api/assistant/templates/builtin-graduate-ex/delete")
        self.assertEqual(bad_del.status_code, 400)

        # 删除自定义模板
        r2 = self.client.post(f"/api/assistant/templates/{created['id']}/delete")
        self.assertEqual(r2.status_code, 200)
        self.assertTrue(r2.get_json()["deleted"])

        # 批量导入 JSON 模板并自动去重
        batch = [
            {"name": "同课共享模板A", "mode": "rewrite", "target": "script", "prompt": "改为 60 秒精炼开场口播。"},
            {"name": "同课共享模板A", "mode": "rewrite", "target": "script", "prompt": "改为 60 秒精炼开场口播。"},
        ]
        r3 = self.client.post("/api/assistant/templates/import", json={"templates": batch})
        self.assertEqual(r3.status_code, 200)
        imp = r3.get_json()
        self.assertEqual(imp["imported"], 1)
        self.assertEqual(imp["skipped"], 1)

    def test_resolve_override_and_invalid_provider_returns_400(self):
        providers_mod.sync(
            [
                {
                    "id": "p-a",
                    "name": "服务商A",
                    "baseUrl": "https://api.example-a.com/v1",
                    "textModel": "model-a",
                    "visionModel": "",
                    "thinking": "off",
                },
                {
                    "id": "p-b",
                    "name": "服务商B",
                    "baseUrl": "https://api.example-b.com/v1",
                    "textModel": "model-b",
                    "visionModel": "",
                    "thinking": "on",
                },
            ],
            {"text": "p-a", "vision": "p-a", "tts": ""},
        )
        providers_mod.set_key("p-a", "sk-test-a-123456")
        providers_mod.set_key("p-b", "sk-test-b-654321")

        ov = providers_mod.resolve_override("p-b", "model-b-pro")
        self.assertEqual(ov.api_key, "sk-test-b-654321")
        self.assertEqual(ov.base_url, "https://api.example-b.com/v1")
        self.assertEqual(ov.text_model, "model-b-pro")
        self.assertEqual(ov.thinking, "on")

        # 请求不存在的服务商返回 400
        bad = self.client.post(
            "/api/assistant/inline-edit",
            json={
                "target": "notes",
                "selectedText": "反向传播算法",
                "instruction": "精简",
                "providerId": "p-missing",
                "model": "unknown-model",
            },
        )
        self.assertEqual(bad.status_code, 400)

    def test_stale_audio_pages_cache_invalidates_on_script_edit(self):
        from lectio import tts as tts_mod

        cdir = self.out_dir / self.chapter_id
        audio_dir = cdir / "audio"
        audio_dir.mkdir(parents=True, exist_ok=True)
        (audio_dir / "page_001.mp3").write_bytes(b"mp3-1")
        (audio_dir / "page_002.mp3").write_bytes(b"mp3-2")
        s1 = (cdir / "讲稿" / "page_001.md").read_text(encoding="utf-8")
        s2 = (cdir / "讲稿" / "page_002.md").read_text(encoding="utf-8")
        manifest = {
            "voice": "qwen:Maia",
            "rate": "+0%",
            "items": {
                "1": {"hash": tts_mod.content_hash(s1, "qwen:Maia", "+0%"), "voice": "qwen:Maia", "rate": "+0%"},
                "2": {"hash": tts_mod.content_hash(s2, "qwen:Maia", "+0%"), "voice": "qwen:Maia", "rate": "+0%"},
            },
        }
        (audio_dir / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
        pages_raw = server._pages_of(server._read_json(cdir / "report.json") or {})

        self.assertEqual(server._stale_audio_pages(cdir, pages_raw), 0)
        # 命中缓存
        self.assertEqual(server._stale_audio_pages(cdir, pages_raw), 0)
        # 修改磁盘讲稿后缓存立即失效，准确检出 1 页过期
        (cdir / "讲稿" / "page_001.md").write_text(s1 + "（补充课堂示例）", encoding="utf-8")
        self.assertEqual(server._stale_audio_pages(cdir, pages_raw), 1)


if __name__ == "__main__":
    unittest.main()
