"""不生成也能翻看课件（2026-11-19）。

以前页面清单只在两个时候写出来：文本预检跑完，或者整次生成全部跑完。所以：
- 导入课件后一页都看不到，要先预检或生成；
- 生成到一半（或中途停了、失败了）这一章在界面上是「暂无页面」。

现在：
- 导入时就读一遍文字层写出页面清单（不启动 Office、不调模型）；
- 导入后排队把每页渲染成图片（`render` 任务，一次一份，不调模型）；
- 生成时渲染完就先写页面清单，再去调模型。
"""

from __future__ import annotations

import io
import json
import sys
import types
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

_BACKEND = Path(__file__).resolve().parent.parent
_SRC = _BACKEND / "src"
for _p in (_SRC, _BACKEND, _BACKEND.parent):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import cli  # noqa: E402
import jobs  # noqa: E402
from lectio import paths  # noqa: E402
from lectio.models import Slide  # noqa: E402

from test_figures import TempCase  # noqa: E402
from test_pipeline_integration import write_dummy_png  # noqa: E402

try:
    from test_server import HAS_FLASK, ServerTestCase, server
except ImportError:  # 没装 Flask
    HAS_FLASK = False
    ServerTestCase = unittest.TestCase  # type: ignore[misc,assignment]

try:
    from test_preflight_and_timeout import HAS_PPTX, make_pptx, no_office_patches
except ImportError:
    HAS_PPTX = False


def quiet(fn, *args):
    with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
        return fn(*args)


# ================================================================ 中间目录、任务参数


class TestWorkDirAndJobKind(unittest.TestCase):
    def test_work_dir_rule_is_shared_by_cli_and_server(self):
        for ppt, chapter in (("data/imported/课件甲.pptx", 1), ("data/imported/a:b?.ppt", 1),
                             ("data/ppt.zip", 3), (None, 2)):
            self.assertEqual(cli.default_work_dir(ppt, chapter), paths.default_work_dir(ppt, chapter))
        self.assertEqual(paths.default_work_dir("data/imported/课件甲.pptx").parent.name, "import")
        self.assertEqual(paths.default_work_dir(Path("data/imported/课件甲.pptx")).name, "课件甲")
        self.assertEqual(paths.default_work_dir("data/ppt.zip", 3).name, "ch3")

    def test_render_job_is_a_preflight_that_also_renders(self):
        argv, course = jobs.build_argv("render", {"ppt": "data/imported/第2章 音频.ppt"})
        self.assertEqual(course, "第2章 音频")
        self.assertIn("--dry-run", argv)
        self.assertIn("--render", argv)
        self.assertNotIn("--render", jobs.build_argv("dry-run", {"ppt": "data/imported/第2章 音频.ppt"})[0])
        self.assertFalse(jobs.KINDS["render"]["paid"])            # 不调模型
        self.assertNotIn("render", jobs.COSTED_KINDS)
        with self.assertRaises(ValueError):
            jobs.build_argv("render", {})                          # 要知道渲染哪份课件


# ================================================================ CLI


class TestCli(TempCase):
    def test_render_flag_makes_the_preflight_render(self):
        seen: list[bool] = []

        def fake_slides(ppt, work_dir, renderer=None, render=True):
            seen.append(render)
            return [Slide(index=1, raw_text="一页")], Path(ppt).stem

        deck = self.root / "第1章 课.pptx"
        deck.write_bytes(b"fake")
        base = ["--ppt", str(deck), "--dry-run", "--quiet",
                "--out", str(self.root / "output"), "--work", str(self.root / "work")]
        with mock.patch.object(cli.ta_io, "slides_from_ppt", fake_slides), \
                mock.patch.object(cli.ta_ppt, "text_only_supported", return_value=True):
            self.assertEqual(quiet(cli.main, base), 0)
            self.assertEqual(quiet(cli.main, base + ["--render"]), 0)
        self.assertEqual(seen, [False, True])                      # 预检只读文字；带 --render 才出图

    def test_generation_writes_the_page_list_before_any_model_call(self):
        """渲染完就写页面清单。这里没有 Key，生成在调模型之前就停了，页面清单照样在。"""
        images = self.root / "接缝课"
        for i in (1, 2, 3):
            write_dummy_png(images / f"Slide{i:03d}.png")
        out = self.root / "output"
        no_key = types.SimpleNamespace(api_key="", base_url="", vision_model="v", text_model="t",
                                       thinking="auto", vision_api_key="", vision_base_url="",
                                       describe=lambda: "")
        with mock.patch.object(cli.ta_providers, "resolve", return_value=no_key):
            code = quiet(cli.main, ["--images", str(images), "--out", str(out),
                                    "--work", str(self.root / "work"), "--quiet"])
        self.assertEqual(code, 3)                                   # 没有 Key
        data = json.loads((out / "接缝课" / "pages.json").read_text(encoding="utf-8"))
        self.assertEqual([p["index"] for p in data["pages"]], [1, 2, 3])
        self.assertTrue(all(Path(p["image"]).is_file() for p in data["pages"]))
        self.assertFalse((out / "接缝课" / "report.json").exists())


# ================================================================ 导入就能翻看


@unittest.skipUnless(HAS_FLASK, "没装 Flask")
class TestImportReadsPages(ServerTestCase):
    def upload(self, name: str, content: bytes):
        return self.client.post("/api/import", data={"file": (io.BytesIO(content), name)},
                                content_type="multipart/form-data")

    @unittest.skipUnless(HAS_PPTX, "没装 python-pptx")
    def test_imported_courseware_is_browsable_without_office(self):
        deck = make_pptx(self.root / "第7章 新课.pptx", ["封面", "7.1 第一节\n正文", "小结"])
        for patch in no_office_patches():
            patch.start()
            self.addCleanup(patch.stop)
        response = self.upload("第7章 新课.pptx", deck.read_bytes())
        self.assertEqual(response.status_code, 201)

        chapter = self.out_root / "第7章 新课"
        pages = json.loads((chapter / "pages.json").read_text(encoding="utf-8"))["pages"]
        self.assertEqual([p["index"] for p in pages], [1, 2, 3])
        status, detail = self.get_json("/api/courses/第7章 新课")
        self.assertEqual(status, 200)
        self.assertEqual([r["index"] for r in detail["pageRows"]], [1, 2, 3])
        _, page = self.get_json("/api/courses/第7章 新课/pages/2")
        self.assertIn("7.1 第一节", page["rawText"])
        self.assertIsNone(page["imageUrl"])                         # 画面要等渲染
        self.assertTrue(page["preflightOnly"])

    def test_unreadable_courseware_still_imports(self):
        response = quiet(self.upload, "第8章 坏的.pptx", b"PK\x03\x04fake")
        self.assertEqual(response.status_code, 201)
        self.assertFalse((self.out_root / "第8章 坏的").exists())    # 读不出来就不留半截目录

    @unittest.skipUnless(HAS_PPTX, "没装 python-pptx")
    def test_generated_chapter_is_left_alone(self):
        deck = make_pptx(self.root / "测试课.pptx", ["只有一页"])
        before = (self.out_root / "测试课" / "report.json").read_bytes()
        self.assertFalse(server._read_pages_on_import(deck))        # 已经生成过
        self.assertEqual((self.out_root / "测试课" / "report.json").read_bytes(), before)
        self.assertFalse((self.out_root / "测试课" / "pages.json").exists())

    @unittest.skipUnless(HAS_PPTX, "没装 python-pptx")
    def test_leftover_imports_get_their_pages_at_startup(self):
        imported = self.root / "data" / "imported"
        imported.mkdir(parents=True)
        make_pptx(imported / "第9章 旧的.pptx", ["一", "二"])
        (imported / "说明.txt").write_text("不是课件", encoding="utf-8")
        server._read_pages_of_leftover_imports()
        pages = json.loads((self.out_root / "第9章 旧的" / "pages.json").read_text(encoding="utf-8"))["pages"]
        self.assertEqual(len(pages), 2)


# ================================================================ 排队渲染画面


class _FakeRunner:
    """记下起了哪些任务；每个任务一起就算跑完。"""

    def __init__(self):
        self.started: list[tuple[str, str]] = []

    def start(self, kind, params, budget_cny=None):
        self.started.append((kind, Path(params["ppt"]).name))
        return types.SimpleNamespace(id=f"j{len(self.started)}")

    def get(self, job_id):
        return types.SimpleNamespace(status="done")

    def list(self, limit=20):
        return []


@unittest.skipUnless(HAS_FLASK, "没装 Flask")
class TestRenderQueue(ServerTestCase):
    def setUp(self):
        super().setUp()
        self.imported = self.root / "data" / "imported"
        self.imported.mkdir(parents=True)
        self.files = []
        for name in ("第1章 甲.pptx", "第2章 乙.ppt", "第3章 丙.pptx"):
            path = self.imported / name
            path.write_bytes(b"fake")
            self.files.append(path)
        server._render_pending.clear()

    def post(self, paths):
        response = self.client.post("/api/imported/render", json={"paths": paths})
        return response.status_code, response.get_json()

    def test_only_imported_courseware_is_queued(self):
        outside = self.root / "别处.pptx"
        outside.write_bytes(b"fake")
        (self.imported / "说明.txt").write_text("x", encoding="utf-8")
        with mock.patch.object(server, "_queue_renders", side_effect=len) as queue:
            status, body = self.post([str(self.files[0]), str(outside), str(self.imported / "说明.txt"),
                                      str(self.imported / "不存在.pptx"), "../../etc/passwd"])
        self.assertEqual((status, body["queued"], body["reason"]), (200, 1, ""))
        self.assertEqual(queue.call_args.args[0], [self.files[0].resolve()])
        self.assertEqual(self.client.post("/api/imported/render", json={}).status_code, 400)

    def test_nothing_is_queued_without_a_render_engine(self):
        with mock.patch.object(server, "_engines", return_value=([], None, "auto")), \
                mock.patch.object(server, "_queue_renders") as queue:
            status, body = self.post([str(self.files[0])])
        self.assertEqual((status, body["queued"]), (200, 0))
        self.assertIn("渲染引擎", body["reason"])
        queue.assert_not_called()

    def test_chapter_with_images_is_not_rendered_again(self):
        """页面都有渲染图了（生成过或渲染过）就不排。夹具里的「测试课」只有第 1 页有图，还算没渲染。"""
        self.assertFalse(server._has_page_images("测试课"))
        self.assertFalse(server._has_page_images("没有这门课"))
        chapter = self.out_root / "第1章 甲"
        chapter.mkdir()
        image = write_dummy_png(self.root / ".work" / "import" / "第1章 甲" / "png" / "Slide001.png")
        (chapter / "pages.json").write_text(json.dumps(
            {"pages": [{"index": 1, "image": str(image), "raw_text": "一"}]}, ensure_ascii=False), encoding="utf-8")
        self.assertTrue(server._has_page_images("第1章 甲"))
        with mock.patch.object(server, "_queue_renders", side_effect=len) as queue:
            _, body = self.post([str(self.files[0]), str(self.files[1])])
        self.assertEqual(body["queued"], 1)
        self.assertEqual(queue.call_args.args[0], [self.files[1].resolve()])

    def test_renders_run_one_at_a_time_in_order(self):
        runner = _FakeRunner()
        busy = {"第2章 乙"}                                          # 这一章正在生成：生成自己会渲染
        with mock.patch.object(server, "runner", runner), \
                mock.patch.object(server, "_course_busy", side_effect=lambda cid: cid in busy), \
                mock.patch.object(server.time, "sleep"):
            self.assertEqual(server._queue_renders(list(self.files)), 3)
            worker = server._render_worker
            assert worker is not None
            worker.join(timeout=10)
        self.assertFalse(worker.is_alive())
        self.assertEqual(runner.started, [("render", "第1章 甲.pptx"), ("render", "第3章 丙.pptx")])
        self.assertEqual(server._pending_renders(), 0)

    def test_job_list_reports_pending_renders(self):
        _, data = self.get_json("/api/jobs")
        self.assertEqual(data["pendingRenders"], 0)
        self.assertEqual(data["pendingRenderCourses"], [])
        with server._render_lock:
            server._render_pending.extend(self.files[:2])
        try:
            _, data = self.get_json("/api/jobs")
            self.assertEqual(data["pendingRenders"], 2)
            self.assertEqual(data["pendingRenderCourses"], ["第1章 甲", "第2章 乙"])
        finally:
            server._render_pending.clear()

    def test_generation_preempts_background_render_job(self):
        """导入后自动在后台渲染画面时，用户马上点「生成讲义与讲稿」应平滑接管而不是报 409。"""
        stopped: list[tuple[str, str]] = []
        started: list[tuple[str, str]] = []

        class _RenderRunning:
            def list(self, limit=50):
                return [{"id": "j-render", "kind": "render", "status": "running",
                         "courseId": "第1章 甲", "title": "解析并渲染画面"}]

            def stop(self, job_id, reason="manual"):
                stopped.append((job_id, reason))
                return types.SimpleNamespace(id=job_id, status="stopped")

            def start(self, kind, params, budget_cny=None):
                started.append((kind, Path(params["ppt"]).name))
                return types.SimpleNamespace(as_dict=lambda: {"id": "j-notes", "kind": kind, "status": "running"})

        with mock.patch.object(server, "runner", _RenderRunning()):
            resp = self.client.post("/api/jobs", json={"kind": "notes", "ppt": str(self.files[0])})
        self.assertEqual(resp.status_code, 201)
        self.assertEqual(stopped, [("j-render", "superseded")])
        self.assertEqual(started, [("notes", "第1章 甲.pptx")])


if __name__ == "__main__":
    unittest.main(verbosity=2)
