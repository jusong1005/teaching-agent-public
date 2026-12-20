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


if __name__ == "__main__":
    unittest.main(verbosity=2)
