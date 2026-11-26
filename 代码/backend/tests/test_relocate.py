"""数据目录搬家：产物、缓存、任务记录里记下的绝对路径要能换算到新位置。

桌面版可以在「设置 → 数据目录」里把整个数据目录挪到另一块盘。挪完之后：
- report.json / pages.json 里的渲染图路径还是老位置 → 页面上的图全没了、重拼视频找不到图；
- 两处缓存指纹（逐页缓存 state.json、渲染标记 render-source.json）按课件路径认人 →
  逐字比会判成「换了课件」，渲染图被清掉、讲义要重新调一遍模型（花钱）；
- 任务记的课件与日志路径 → 老任务的日志打不开、导入的课件全变回「待生成」。

这里在临时目录里造两个数据目录，把第一个整个改名成第二个，模拟搬家。

运行：
    cd 代码
    python -m unittest discover -s backend/tests -t backend/tests -p test_relocate.py -v
"""

from __future__ import annotations

import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_BACKEND = Path(__file__).resolve().parent.parent
for _path in (_BACKEND / "src", _BACKEND, _BACKEND.parent):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

import jobs  # noqa: E402
from lectio import cache as ta_cache  # noqa: E402
from lectio import paths  # noqa: E402
from lectio import ppt as ta_ppt  # noqa: E402

try:
    import flask  # noqa: F401

    HAS_FLASK = True
except ImportError:
    HAS_FLASK = False

if HAS_FLASK:
    _spec = importlib.util.spec_from_file_location("ta_server_relocate", _BACKEND / "server.py")
    assert _spec and _spec.loader
    server = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(server)


class MovedWorkspaceCase(unittest.TestCase):
    """`old/` 里有一份数据，整个改名成 `new/`；之后 `paths.REPO_ROOT` 指向 `new/`。"""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        # 老位置的上级目录里故意也有一段叫 data：换算时不能被它带偏
        self.old = base / "data" / "老位置" / "workspace"
        self.new = base / "D盘" / "Lectio数据"
        self.old_image = self.old / ".work" / "import" / "第1章" / "png" / "Slide001.png"
        self.old_ppt = self.old / "data" / "imported" / "第1章.ppt"
        self.old_image.parent.mkdir(parents=True)
        self.old_image.write_bytes(b"png")
        self.old_ppt.parent.mkdir(parents=True)
        self.old_ppt.write_bytes(b"ppt")

    def move(self):
        self.new.parent.mkdir(parents=True, exist_ok=True)
        self.old.rename(self.new)
        patcher = mock.patch.object(paths, "REPO_ROOT", self.new)
        patcher.start()
        self.addCleanup(patcher.stop)

    @property
    def new_image(self) -> Path:
        return self.new / ".work" / "import" / "第1章" / "png" / "Slide001.png"

    @property
    def new_ppt(self) -> Path:
        return self.new / "data" / "imported" / "第1章.ppt"


class TestRelocate(MovedWorkspaceCase):
    def test_path_inside_current_workspace_is_left_alone(self):
        with mock.patch.object(paths, "REPO_ROOT", self.old):
            self.assertEqual(paths.relocate(self.old_image), self.old_image)
            missing = self.old / "output" / "还没生成.md"
            self.assertEqual(paths.relocate(missing), missing)

    def test_copied_workspace_prefers_its_own_files(self):
        """同一台电脑上复制出来的一份：老位置还在，也要用现在这份里的文件（本机服务只提供数据目录里的文件）。"""
        import shutil

        shutil.copytree(self.old, self.new)
        with mock.patch.object(paths, "REPO_ROOT", self.new):
            self.assertTrue(self.old_image.exists())
            self.assertEqual(paths.relocate(self.old_image), self.new_image)
            self.assertTrue(paths.same_file(str(self.old_ppt), self.new_ppt))

    def test_existing_path_outside_with_no_counterpart_is_left_alone(self):
        with mock.patch.object(paths, "REPO_ROOT", self.new):
            self.assertEqual(paths.relocate(self.old_image), self.old_image)

    def test_moved_path_lands_in_new_workspace(self):
        self.move()
        self.assertEqual(paths.relocate(str(self.old_image)), self.new_image)
        self.assertEqual(paths.relocate(self.old_ppt), self.new_ppt)

    def test_missing_everywhere_returns_original(self):
        self.move()
        gone = self.old / "output" / "第9章" / "notes.md"
        self.assertEqual(paths.relocate(gone), gone)

    def test_relative_and_empty_are_untouched(self):
        self.move()
        self.assertEqual(paths.relocate("output/第1章"), Path("output/第1章"))
        self.assertEqual(paths.relocate(""), Path(""))

    def test_same_file(self):
        self.move()
        self.assertTrue(paths.same_file(str(self.old_ppt), self.new_ppt))
        self.assertTrue(paths.same_file(str(self.new_ppt), str(self.new_ppt)))
        self.assertFalse(paths.same_file(str(self.old / "data" / "imported" / "别的.ppt"), self.new_ppt))
        self.assertFalse(paths.same_file(None, self.new_ppt))


class TestCachesSurviveTheMove(MovedWorkspaceCase):
    def test_page_cache_fingerprint_still_matches(self):
        """逐页缓存：搬家后还认得这份课件，重新生成讲义不用把模型再调一遍。"""
        before = ta_cache.source_fingerprint(self.old_ppt)
        self.move()
        after = ta_cache.source_fingerprint(self.new_ppt)
        self.assertNotEqual(before["path"], after["path"])
        self.assertFalse(ta_cache.fingerprint_changed(before, after))

    def test_page_cache_still_notices_a_different_file(self):
        before = ta_cache.source_fingerprint(self.old_ppt)
        self.move()
        self.new_ppt.write_bytes(b"ppt, but edited")
        self.assertTrue(ta_cache.fingerprint_changed(before, ta_cache.source_fingerprint(self.new_ppt)))

    def test_render_cache_is_kept(self):
        """渲染标记：搬家后不清渲染图。没有渲染引擎的电脑上，清掉就再也出不了图。"""
        work = self.old / ".work" / "import" / "第1章"
        ta_ppt.reset_if_source_changed(self.old_ppt, work)     # 写下标记（没有标记的图会被当成来源不明清掉）
        self.old_image.parent.mkdir(parents=True, exist_ok=True)
        self.old_image.write_bytes(b"png")
        self.assertFalse(ta_ppt.reset_if_source_changed(self.old_ppt, work))
        self.move()
        new_work = self.new / ".work" / "import" / "第1章"
        self.assertFalse(ta_ppt.reset_if_source_changed(self.new_ppt, new_work))
        self.assertTrue(self.new_image.exists())


class TestJobRecordsSurviveTheMove(MovedWorkspaceCase):
    def setUp(self):
        super().setUp()
        sources = self.old / ".work" / "job-sources.json"
        sources.write_text(json.dumps({"第1章": str(self.old_ppt)}, ensure_ascii=False), encoding="utf-8")
        self.sources_file = sources

    def test_known_source_points_to_new_location(self):
        self.move()
        with mock.patch.object(jobs, "SOURCES_FILE", self.new / ".work" / "job-sources.json"):
            self.assertEqual(jobs.known_source("第1章"), str(self.new_ppt))
            self.assertIsNone(jobs.known_source("第2章"))

    def test_old_job_log_is_found(self):
        log = self.old / ".work" / "jobs" / "j1.log"
        log.parent.mkdir(parents=True)
        log.write_text("$ cli\n", encoding="utf-8")
        row = {"id": "j1", "kind": "notes", "status": "done", "started_at": "2026-11-15 10:00:00",
               "argv": ["cli"], "log_path": str(log)}
        self.move()
        self.assertEqual(jobs.Job.from_row(row).log_path, self.new / ".work" / "jobs" / "j1.log")


@unittest.skipUnless(HAS_FLASK, "没装 Flask（pip install -e '.[server]'）")
class TestServerImagesSurviveTheMove(MovedWorkspaceCase):
    def test_image_url_and_path(self):
        self.move()
        self.assertEqual(server._image_url(str(self.old_image)), "/files/work/import/第1章/png/Slide001.png")
        self.assertEqual(server._image_path(str(self.old_image)), str(self.new_image))
        self.assertEqual(server._image_path(""), "")
        self.assertIsNone(server._image_url(""))


if __name__ == "__main__":
    unittest.main()
