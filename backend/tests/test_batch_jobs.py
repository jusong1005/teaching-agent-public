"""课程级批量生成接口测试。

这些测试不启动真实 CLI 子进程，只检查批量接口是否把课程中的每个章节
展开为一个普通子任务，并且给每个子任务绑定了自己的源课件。
"""

from __future__ import annotations

import importlib.util
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_BACKEND = Path(__file__).resolve().parent.parent
_SRC = _BACKEND / "src"
for _path in (_SRC, _BACKEND.parent):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

try:
    import flask  # noqa: F401
except ImportError:  # pragma: no cover - 与其他服务端测试保持一致
    flask = None

if flask is not None:
    _spec = importlib.util.spec_from_file_location("ta_server_batch", _BACKEND / "server.py")
    assert _spec and _spec.loader
    server = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(server)


@unittest.skipUnless(flask is not None, "没装 Flask")
class BatchJobsTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.out_root = self.root / "output"
        self.out_root.mkdir()
        self.work_root = self.root / ".work"
        self.import_root = self.root / "data" / "imported"
        self.import_root.mkdir(parents=True)
        self.patches = [
            mock.patch.object(server.paths, "REPO_ROOT", self.root),
            mock.patch.object(server.paths, "DEFAULT_OUT_DIR", self.out_root),
            mock.patch.object(server.paths, "DEFAULT_WORK_DIR", self.work_root),
            mock.patch.object(server.paths, "DATA_DIR", self.root / "data"),
            mock.patch.object(server, "IMPORT_DIR", self.import_root),
            mock.patch.object(sys.modules["jobs"], "SOURCES_FILE", self.work_root / "job-sources.json"),
        ]
        for patcher in self.patches:
            patcher.start()
            self.addCleanup(patcher.stop)
        server.app.config.update(TESTING=True)
        self.client = server.app.test_client()

    def tearDown(self):
        self._tmp.cleanup()

    def add_chapter(self, name: str) -> Path:
        path = self.import_root / name
        path.write_bytes(b"PK" + name.encode("utf-8"))
        return path

    def test_batch_expands_group_and_keeps_each_source(self):
        first = self.add_chapter("第1章 基础.pptx")
        second = self.add_chapter("第2章 音频.pptx")
        created = self.client.post(
            "/api/catalog/courses",
            json={"name": "机器学习", "chapters": [first.stem, second.stem]},
        )
        self.assertEqual(created.status_code, 201, created.get_data(as_text=True))
        group_id = created.get_json()["course"]["id"]

        jobs = []
        for index, chapter in enumerate((first.stem, second.stem), start=1):
            job = mock.Mock()
            job.as_dict.return_value = {"id": f"job-{index}", "courseId": chapter, "status": "queued"}
            jobs.append(job)

        with mock.patch.object(server, "_course_busy", return_value=False), \
                mock.patch.object(server.runner, "start", side_effect=jobs) as start:
            response = self.client.post(
                "/api/jobs/batch",
                # Simulate the legacy global data/ppt.zip fallback still being
                # present in the UI while this course uses individual files.
                json={"groupId": group_id, "kind": "notes", "ppt": str(self.root / "data" / "ppt.zip")},
            )

        self.assertEqual(response.status_code, 201, response.get_data(as_text=True))
        payload = response.get_json()
        self.assertEqual(payload["total"], 2)
        self.assertEqual([item["courseId"] for item in payload["jobs"]], [first.stem, second.stem])
        self.assertEqual(start.call_count, 2)
        child_payloads = [call.args[1] for call in start.call_args_list]
        self.assertEqual([item["courseId"] for item in child_payloads], [first.stem, second.stem])
        self.assertEqual([Path(item["ppt"]).name for item in child_payloads], [first.name, second.name])

    def test_batch_falls_back_to_each_imported_source(self):
        chapter = self.add_chapter("第1章 基础.pptx")
        created = self.client.post(
            "/api/catalog/courses",
            json={"name": "机器学习", "chapters": [chapter.stem]},
        )
        group_id = created.get_json()["course"]["id"]
        child_job = mock.Mock()
        child_job.as_dict.return_value = {"id": "job-1", "courseId": chapter.stem, "status": "queued"}
        with mock.patch.object(server.runner, "start", return_value=child_job) as start:
            response = self.client.post(
                "/api/jobs/batch",
                json={"groupId": group_id, "kind": "notes", "ppt": str(self.root / "missing.pptx")},
            )
        self.assertEqual(response.status_code, 201, response.get_data(as_text=True))
        start.assert_called_once()
        self.assertEqual(Path(start.call_args.args[1]["ppt"]).name, chapter.name)

    def test_batch_rejects_empty_group(self):
        created = self.client.post("/api/catalog/courses", json={"name": "空课程"})
        group_id = created.get_json()["course"]["id"]
        response = self.client.post("/api/jobs/batch", json={"groupId": group_id, "kind": "notes"})
        self.assertEqual(response.status_code, 400)

    def test_batch_accepts_explicit_chapter_ids_without_group(self):
        """导入弹窗把多份课件导入「未归类」或已有课程后，可仅对刚导入的 chapterIds 发起批量生成。"""
        first = self.add_chapter("第1章 绪论.pptx")
        second = self.add_chapter("第2章 回归.pptx")
        untouched = self.add_chapter("旧未归类章.pptx")
        jobs = []
        for index, chapter in enumerate((first.stem, second.stem), start=1):
            job = mock.Mock()
            job.as_dict.return_value = {"id": f"job-{index}", "courseId": chapter, "status": "queued"}
            jobs.append(job)

        with mock.patch.object(server, "_course_busy", return_value=False), \
                mock.patch.object(server.runner, "start", side_effect=jobs) as start:
            response = self.client.post(
                "/api/jobs/batch",
                json={"chapterIds": [first.stem, second.stem], "kind": "notes"},
            )
        self.assertEqual(response.status_code, 201, response.get_data(as_text=True))
        payload = response.get_json()
        self.assertEqual(payload["total"], 2)
        self.assertEqual([item["courseId"] for item in payload["jobs"]], [first.stem, second.stem])
        self.assertNotIn(untouched.stem, [call.args[1]["courseId"] for call in start.call_args_list])

    def test_batch_busy_check_does_not_preempt_render_before_rejecting(self):
        first = self.add_chapter("第1章.pptx")
        second = self.add_chapter("第2章.pptx")
        created = self.client.post(
            "/api/catalog/courses",
            json={"name": "机器学习", "chapters": [first.stem, second.stem]},
        )
        group_id = created.get_json()["course"]["id"]

        def fake_running(cid: str):
            if cid == first.stem:
                return [{"id": "r1", "kind": "render", "status": "running", "courseId": first.stem}]
            if cid == second.stem:
                return [{"id": "n2", "kind": "notes", "status": "running", "courseId": second.stem}]
            return []

        with mock.patch.object(server, "_course_busy", return_value=True), \
                mock.patch.object(server, "_running_jobs", side_effect=fake_running), \
                mock.patch.object(server, "_preempt_render_job") as preempt:
            response = self.client.post("/api/jobs/batch", json={"groupId": group_id, "kind": "notes"})
        self.assertEqual(response.status_code, 409)
        preempt.assert_not_called()

    def test_stop_all_clears_queue_before_stopping_running_and_list_keeps_all_active(self):
        jobs_mod = sys.modules["jobs"]
        local_runner = jobs_mod.JobRunner()
        local_runner.persist = False
        for i in range(6):
            j = jobs_mod.Job(
                id=f"j-{i}",
                kind="notes",
                course_id=f"第{i}章",
                argv=["python"],
                log_path=self.work_root / f"j-{i}.log",
                status="running" if i == 0 else "queued",
                seq=i,
            )
            local_runner._jobs[j.id] = j
            if j.status == "queued":
                local_runner._queue.append(j)
        # 即使 limit=3，所有运行中和排队中的 6 个任务也必须完整列出不被截断
        listed = local_runner.list(limit=3)
        self.assertEqual(len(listed), 6)

        with mock.patch.object(local_runner, "_terminate") as term, \
                mock.patch.object(local_runner, "_dispatch_next") as dispatch:
            stopped = local_runner.stop_all()
        self.assertEqual(len(stopped), 6)
        term.assert_called_once()
        dispatch.assert_not_called()
        self.assertEqual(local_runner._queue, [])
        self.assertTrue(all(j.status == "stopped" for j in local_runner._jobs.values()))

    def test_stop_all_endpoint(self):
        fake_job = mock.Mock()
        with mock.patch.object(server.runner, "stop_all", return_value=[fake_job]) as stop_all, \
                mock.patch.object(server.runner, "list", return_value=[]):
            res = self.client.post("/api/jobs/stop-all")
        self.assertEqual(res.status_code, 200, res.get_data(as_text=True))
        stop_all.assert_called_once()
        self.assertEqual(res.get_json()["stopped"], 1)

    def test_clear_finished_and_retry(self):
        import jobs as jobs_mod
        local_runner = jobs_mod.JobRunner(max_concurrent=1)
        local_runner.persist = False
        log_path = self.root / "job.log"
        j_run = jobs_mod.Job(id="j1", kind="notes", course_id="c1", argv=["cli", "--ppt", "a.pptx"], log_path=log_path, status="running", started_at=10.0)
        j_fail = jobs_mod.Job(id="j2", kind="notes", course_id="c2", argv=["cli", "--ppt", "b.pptx", "--no-resume", "--run-id", "j2"], log_path=log_path, status="failed", started_at=9.0, ended_at=9.5)
        j_done = jobs_mod.Job(id="j3", kind="render", course_id="c3", argv=["cli", "--ppt", "c.pptx"], log_path=log_path, status="done", started_at=8.0, ended_at=8.5)
        local_runner._jobs = {"j1": j_run, "j2": j_fail, "j3": j_done}

        with mock.patch.object(local_runner, "_launch") as launch_mock:
            retried = local_runner.retry("j2")
        self.assertEqual(retried.status, "queued")
        self.assertNotIn("--no-resume", retried.argv)
        self.assertIn(retried.id, retried.argv)
        launch_mock.assert_not_called()

        cleared = local_runner.clear_finished()
        self.assertEqual(cleared, 2)
        self.assertIn("j1", local_runner._jobs)
        self.assertIn(retried.id, local_runner._jobs)
        self.assertNotIn("j2", local_runner._jobs)
        self.assertNotIn("j3", local_runner._jobs)

    def test_set_max_concurrent_dispatches_queued_jobs_immediately(self):
        jobs_mod = sys.modules["jobs"]
        local_runner = jobs_mod.JobRunner(max_concurrent=1)
        local_runner.persist = False
        for i in range(4):
            j = jobs_mod.Job(
                id=f"q-{i}",
                kind="full",
                course_id=f"第{i + 1}章",
                argv=["python"],
                log_path=self.work_root / f"q-{i}.log",
                status="running" if i == 0 else "queued",
                seq=i + 1,
            )
            local_runner._jobs[j.id] = j
            if j.status == "queued":
                local_runner._queue.append(j)

        launched: list[str] = []
        with mock.patch.object(local_runner, "_launch", side_effect=lambda job: launched.append(job.id)):
            applied = local_runner.set_max_concurrent(3)
        self.assertEqual(applied, 3)
        self.assertEqual(launched, ["q-1", "q-2"])
        self.assertEqual(local_runner._jobs["q-1"].status, "running")
        self.assertEqual(local_runner._jobs["q-2"].status, "running")
        self.assertEqual(local_runner._jobs["q-3"].status, "queued")

        # 调小上限不强杀正在运行的任务，也不触发补位
        with mock.patch.object(local_runner, "_launch") as launch_mock:
            applied_down = local_runner.set_max_concurrent(2)
        self.assertEqual(applied_down, 2)
        launch_mock.assert_not_called()
        self.assertEqual(local_runner._jobs["q-3"].status, "queued")

    def test_batch_concurrency_setting_endpoint_persists_and_validates(self):
        from lectio import providers as providers_mod

        orig_limit = server.runner.max_concurrent
        try:
            for bad in (0, 5, -1, True, "3", None):
                res = self.client.post("/api/settings/batch-concurrency", json={"concurrency": bad})
                self.assertEqual(res.status_code, 400, f"expected 400 for {bad!r}")

            with mock.patch.object(server.runner, "set_max_concurrent", wraps=server.runner.set_max_concurrent) as spy:
                res = self.client.post("/api/settings/batch-concurrency", json={"concurrency": 3})
            self.assertEqual(res.status_code, 200, res.get_data(as_text=True))
            self.assertEqual(res.get_json()["batchConcurrency"], 3)
            spy.assert_called_once_with(3)
            self.assertEqual(server.runner.max_concurrent, 3)
            self.assertEqual(providers_mod.batch_concurrency(), 3)

            view = self.client.get("/api/settings/providers").get_json()
            self.assertEqual(view["batchConcurrency"], 3)
        finally:
            server.runner.max_concurrent = orig_limit


if __name__ == "__main__":
    unittest.main(verbosity=2)
