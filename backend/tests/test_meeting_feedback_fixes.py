"""本轮会议反馈修复的回归测试：
1. 重型任务全局并发队列与排队调度（backend/jobs.py）；
2. 服务端取消 API 预算硬限制（backend/server.py）；
3. 数学公式/坐标页不再误判为目录页 + 人工编辑页面分类持久化与预算重算（pacing.py + server.py）；
4. 无显式节号大章允许模型自主划分逻辑主题节（knowledge.py）；
5. 习题批量 AI 编辑接口（/api/exercises/batch-ai-edit）。
"""

from __future__ import annotations

import json
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

_BACKEND = Path(__file__).resolve().parent.parent
for _path in (_BACKEND / "src", _BACKEND):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

import jobs  # noqa: E402
import server  # noqa: E402
from lectio import exercises as ex  # noqa: E402
from lectio import knowledge, pacing, paths  # noqa: E402
from lectio.models import Slide  # noqa: E402


class FakeProcess:
    def __init__(self, argv, **kwargs):
        self.argv = argv
        self.kwargs = kwargs
        self.returncode: int | None = None

    def poll(self):
        return self.returncode

    def finish(self, code: int = 0):
        self.returncode = code

    def terminate(self):
        self.returncode = -15


class TestJobQueueConcurrency(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        (self.root / "output").mkdir(parents=True)
        (self.root / ".work").mkdir(parents=True)
        self.processes: list[FakeProcess] = []
        self._monitors: list[threading.Thread] = []

        self._patches = [
            mock.patch.object(paths, "REPO_ROOT", self.root),
            mock.patch.object(paths, "DEFAULT_OUT_DIR", self.root / "output"),
            mock.patch.object(paths, "DEFAULT_WORK_DIR", self.root / ".work"),
            mock.patch.object(jobs, "SOURCES_FILE", self.root / ".work" / "job-sources.json"),
            mock.patch.object(jobs, "JOBS_DIR", self.root / ".work" / "jobs"),
            mock.patch.object(jobs.subprocess, "Popen", side_effect=self._fake_popen),
        ]
        for p in self._patches:
            p.start()
            self.addCleanup(p.stop)

    def _fake_popen(self, argv, **kwargs):
        proc = FakeProcess(argv, **kwargs)
        self.processes.append(proc)
        return proc

    def tearDown(self):
        for proc in self.processes:
            if proc.returncode is None:
                proc.finish(0)
        for t in self._monitors:
            t.join(timeout=5)
        self._tmp.cleanup()

    def test_heavy_jobs_queue_and_promote(self):
        runner = jobs.JobRunner(max_concurrent=2)
        before = set(threading.enumerate())
        j1 = runner.start("notes", {"ppt": "a.pptx"})
        j2 = runner.start("notes", {"ppt": "b.pptx"})
        j3 = runner.start("notes", {"ppt": "c.pptx"})
        j4 = runner.start("notes", {"ppt": "d.pptx"})
        self._monitors += [t for t in threading.enumerate() if t not in before]

        self.assertEqual(j1.status, "running")
        self.assertEqual(j2.status, "running")
        self.assertEqual(j3.status, "queued")
        self.assertEqual(j4.status, "queued")
        self.assertEqual(j3.elapsed, 0.0)
        self.assertEqual(len(self.processes), 2)

        # 取消排队中的 j4
        stopped = runner.stop(j4.id)
        self.assertEqual(stopped.status, "stopped")

        # j1 结束后 j3 自动拉起
        before2 = set(threading.enumerate())
        self.processes[0].finish(0)
        deadline = time.time() + 4
        while j3.status != "running" and time.time() < deadline:
            time.sleep(0.05)
        self._monitors += [t for t in threading.enumerate() if t not in before2]

        self.assertEqual(j3.status, "running")
        self.assertEqual(len(self.processes), 3)


class TestPageKindClassificationAndOverride(unittest.TestCase):
    def test_math_distance_slides_not_classified_as_toc(self):
        euclid = "欧几里得距离的计算公式\nd = √((x1-x2)^2 + (y1-y2)^2)\n1.2\n2.5\n3.4"
        manhattan = "曼哈顿距离定义\n点A(1.5, 2.5) 与 点B(4.2, 6.1)\nd = |x1 - x2| + |y1 - y2|"
        chebyshev = "切比雪夫距离的定义\n国际象棋国王移动示例\n2.1\n3.2\nmax(|x1-x2|, |y1-y2|)"
        for raw in (euclid, manhattan, chebyshev):
            self.assertEqual(pacing.classify_slide(16, 53, raw), "content", raw)

        # 真正的目录页仍然判为 toc
        real_toc = "目录\n2.1 距离度量\n2.2 分类决策规则"
        self.assertEqual(pacing.classify_slide(2, 53, real_toc), "toc")

    def test_manual_page_kind_override_and_api(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            out_dir = root / "output"
            ch = out_dir / "第2讲 K近邻法"
            ch.mkdir(parents=True)
            slides = [
                Slide(index=1, raw_text="第2讲 K近邻法\n主讲人：徐老师", note="欢迎来到第二讲。", script="欢迎来到第二讲。"),
                Slide(
                    index=2,
                    raw_text="2.1 欧几里得距离\n2.2 曼哈顿距离",
                    note="欧几里得距离衡量空间中两点的直线距离，是最常用的距离度量方法之一。" * 4,
                    script="欧几里得距离衡量空间中两点的直线距离，是最常用的距离度量方法之一。" * 4,
                ),
            ]
            audit = pacing.audit(slides, section_minutes=3, chapter_minutes=90, level=2)
            report = {"title": ch.name, "pages": [s.to_dict() for s in slides], "pacing": audit.to_dict()}
            (ch / "report.json").write_text(json.dumps(report, ensure_ascii=False), encoding="utf-8")
            (ch / "pacing.json").write_text(json.dumps(audit.to_dict(), ensure_ascii=False), encoding="utf-8")

            with mock.patch.object(paths, "REPO_ROOT", root), mock.patch.object(paths, "DEFAULT_OUT_DIR", out_dir):
                client = server.app.test_client()
                # 修改前第 2 页为目录/过渡页，字数上限被压到 <= 80
                before_resp = client.get(f"/api/courses/{ch.name}")
                self.assertEqual(before_resp.status_code, 200)
                p2_before = next(r for r in before_resp.get_json()["pageRows"] if r["index"] == 2)
                self.assertEqual(p2_before["pageKind"], "toc")
                self.assertLessEqual(p2_before["budget"], 80)

                # 人工改为正文页后，持久落盘并立刻放大预算
                resp = client.post(f"/api/courses/{ch.name}/pages/2/kind", json={"pageKind": "content"})
                self.assertEqual(resp.status_code, 200, resp.data)
                data = resp.get_json()
                self.assertEqual(data["pageKind"], "content")
                self.assertTrue(data["pageKindEdited"])
                self.assertGreater(data["budget"], 80)

                after_resp = client.get(f"/api/courses/{ch.name}")
                p2_after = next(r for r in after_resp.get_json()["pageRows"] if r["index"] == 2)
                self.assertEqual(p2_after["pageKind"], "content")
                self.assertTrue(p2_after["pageKindEdited"])
                self.assertGreater(p2_after["budget"], 80)


class TestKnowledgeAutoSections(unittest.TestCase):
    def test_unnumbered_chapter_allows_model_logical_sections(self):
        with tempfile.TemporaryDirectory() as td:
            ch = Path(td) / "第9讲 集成学习"
            ch.mkdir(parents=True)
            report_pages = [
                {"index": i, "raw_text": f"集成学习内容页 {i} 详细介绍算法推导与工程应用"}
                for i in range(1, 9)
            ]
            (ch / "report.json").write_text(
                json.dumps({"title": ch.name, "pages": report_pages}, ensure_ascii=False),
                encoding="utf-8",
            )
            notes = [SimpleNamespace(index=i, text=f"第{i}页讲稿：讲解集成学习核心概念与推导。") for i in range(1, 9)]
            model_reply = json.dumps(
                {
                    "sections": [
                        {
                            "section": "Bagging与随机森林",
                            "points": [
                                {"name": "Bagging采样机制", "pages": [1, 2], "brief": "自助采样并行训练基学习器"},
                                {"name": "随机森林特征随机性", "pages": [3, 4], "brief": "双重随机降低模型方差"},
                            ],
                        },
                        {
                            "section": "Boosting与梯度提升",
                            "points": [
                                {"name": "AdaBoost样本加权", "pages": [5, 6], "brief": "串行关注错分样本权重"},
                                {"name": "XGBoost目标函数", "pages": [7, 8], "brief": "二阶泰勒展开与正则化项"},
                            ],
                        },
                    ]
                },
                ensure_ascii=False,
            )

            class FakeLLM:
                def chat(self, *args, **kwargs):
                    return model_reply

            res = knowledge.generate(FakeLLM(), "qwen-plus", ch, notes)
            secs = res["knowledge"]["sections"]
            self.assertEqual([s["title"] for s in secs], ["Bagging与随机森林", "Boosting与梯度提升"])
            self.assertEqual(res["points"], 4)


class TestBatchAiEditAndNoBudgetCap(unittest.TestCase):
    def test_batch_ai_edit_updates_selected_questions(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            out_dir = root / "output"
            ch = out_dir / "第4讲 线性回归"
            (ch / "讲稿").mkdir(parents=True)
            (ch / "讲稿" / "page_001.md").write_text("线性回归通过最小化均方误差求解权重参数。", encoding="utf-8")
            ex.save(
                ch,
                {
                    "version": 1,
                    "summary": "",
                    "questions": [
                        {
                            "id": "q-1",
                            "type": "single",
                            "question": "线性回归的损失函数是什么？",
                            "options": {"a": "均方误差", "b": "交叉熵", "c": "合页损失", "d": "余弦距离"},
                            "answer": "a",
                            "difficulty": "易",
                            "explanation": "回归任务默认使用均方误差。",
                            "page": 1,
                            "knowledge_points": ["损失函数"],
                            "reviewed": False,
                        },
                        {
                            "id": "q-2",
                            "type": "judge",
                            "question": "线性回归只能处理单变量特征。",
                            "options": {"a": "正确", "b": "错误"},
                            "answer": "b",
                            "difficulty": "易",
                            "explanation": "多元线性回归可以处理多个特征。",
                            "page": 1,
                            "knowledge_points": ["线性回归模型"],
                            "reviewed": False,
                        },
                    ],
                },
            )

            class FakeBatchClient:
                stage = ""

                def chat(self, _model, messages, **_kw):
                    user_msg = messages[-1]["content"]
                    if "q-1" in user_msg or "损失函数" in user_msg:
                        return json.dumps(
                            {
                                "question": "在房价预测场景中，普通最小二乘线性回归最小化的核心损失函数是哪一项？",
                                "options": {"a": "均方误差（MSE）", "b": "二元交叉熵", "c": "合页损失", "d": "KL 散度"},
                                "answer": "a",
                                "difficulty": "中",
                                "explanation": "普通最小二乘法通过最小化预测值与真实值的均方误差求解参数。",
                            },
                            ensure_ascii=False,
                        )
                    return json.dumps(
                        {
                            "question": "多元线性回归无法对多个输入特征进行联合建模。",
                            "answer": "b",
                            "difficulty": "中",
                            "explanation": "多元线性回归可同时对多维特征矩阵建模。",
                        },
                        ensure_ascii=False,
                    )

            with (
                mock.patch.object(paths, "REPO_ROOT", root),
                mock.patch.object(paths, "DEFAULT_OUT_DIR", out_dir),
                mock.patch.object(
                    server,
                    "_resolve_assistant_client",
                    return_value=(FakeBatchClient(), SimpleNamespace(text_model="m")),
                ),
            ):
                client = server.app.test_client()
                resp = client.post(
                    "/api/exercises/batch-ai-edit",
                    json={
                        "items": [
                            {"chapterId": ch.name, "id": "q-1"},
                            {"chapterId": ch.name, "id": "q-2"},
                        ],
                        "instruction": "结合工程场景提高难度至中等",
                    },
                )
                self.assertEqual(resp.status_code, 200, resp.data)
                body = resp.get_json()
                self.assertEqual(body["updated"], 2)
                self.assertEqual(body["failed"], 0)

                saved = ex.load(ch)["questions"]
                by_id = {q["id"]: q for q in saved}
                self.assertIn("房价预测", by_id["q-1"]["question"])
                self.assertEqual(by_id["q-1"]["difficulty"], "中")
                self.assertEqual(by_id["q-2"]["difficulty"], "中")

    def test_server_clients_disable_budget_cap(self):
        fake_resolved = SimpleNamespace(
            api_key="sk-test",
            base_url="https://example.invalid/v1",
            vision_api_key="",
            vision_base_url="",
            thinking="auto",
            text_model="m",
        )
        with (
            mock.patch.object(server.providers_mod, "resolve", return_value=fake_resolved),
            mock.patch.object(server.providers_mod, "task_thinking", return_value="auto"),
        ):
            tc, _ = server._task_client("测试课", 1.0, "exercise")
            vc, _ = server._vision_client("测试课")
            sc, _ = server._sync_client("测试课")
            self.assertIsNone(tc.budget_cny)
            self.assertIsNone(vc.budget_cny)
            self.assertIsNone(sc.budget_cny)


if __name__ == "__main__":
    unittest.main()
