"""文本预检只读文字 + PowerPoint / WPS 的超时看门狗。

**不启动任何 Office**：COM 会话、渲染引擎全是假的；凡是会去碰真 Office 的入口都换成「一调就报错」，
预检路线如果误入渲染，测试当场失败。杀进程的 `_kill_pid_tree` 也是假的，只记下想杀谁。

    python -m unittest discover -s backend/tests -t backend/tests -p "test_preflight_and_timeout.py"
"""
from __future__ import annotations

import importlib.util
import io
import json
import sys
import tempfile
import threading
import types
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

_BACKEND = Path(__file__).resolve().parent.parent
for _path in (_BACKEND / "src", _BACKEND, Path(__file__).resolve().parent):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from lectio import io as ta_io  # noqa: E402
from lectio import knowledge  # noqa: E402
from lectio import ppt as ta_ppt  # noqa: E402
from lectio.models import Slide  # noqa: E402

import test_server as ts  # noqa: E402
import server  # noqa: E402

_spec = importlib.util.spec_from_file_location("ta_cli_for_preflight_tests", _BACKEND / "cli.py")
assert _spec and _spec.loader
cli = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cli)

try:
    from pptx import Presentation
    from pptx.util import Inches

    HAS_PPTX = True
except ImportError:  # pragma: no cover
    HAS_PPTX = False

TEXTS = ["1.1 第一节 网络概述", "1.2 协议分层与封装，这一页文字比较多" * 3, "1.3 小结"]


def make_pptx(path: Path, texts: list[str]) -> Path:
    """用 python-pptx 造一份真的 .pptx（空白版式 + 一个文本框）。"""
    prs = Presentation()
    for text in texts:
        slide = prs.slides.add_slide(prs.slide_layouts[6])
        box = slide.shapes.add_textbox(Inches(1), Inches(1), Inches(6), Inches(2))
        box.text_frame.text = text
    prs.save(str(path))
    return path


def _boom(*args, **kwargs):
    raise AssertionError("文本预检不该启动任何渲染引擎 / Office")


def no_office_patches() -> list:
    """凡是会碰到 Office 或渲染的入口，一调就让测试失败。"""
    return [
        mock.patch.object(ta_ppt, "PowerPointSession", _boom),
        mock.patch.object(ta_ppt, "renderer_candidates", _boom),
        mock.patch.object(ta_ppt, "_run_engine", _boom),
        mock.patch.object(ta_ppt, "run_soffice", _boom),
    ]


class TempDirCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.work = self.root / "work"

    def tearDown(self):
        self._tmp.cleanup()

    def start(self, patches: list) -> None:
        for p in patches:
            p.start()
            self.addCleanup(p.stop)


# ================================================================ 超时时长

class TestComTimeout(unittest.TestCase):
    def test_grows_with_slides(self):
        self.assertEqual(ta_ppt.com_timeout(28),
                         ta_ppt.COM_TIMEOUT_BASE + ta_ppt.COM_TIMEOUT_PER_SLIDE * 28)

    def test_unknown_slide_count_uses_the_assumed_count(self):
        expected = ta_ppt.COM_TIMEOUT_BASE + ta_ppt.COM_TIMEOUT_PER_SLIDE * ta_ppt.COM_ASSUMED_SLIDES
        self.assertEqual(ta_ppt.com_timeout(None), expected)
        self.assertEqual(ta_ppt.com_timeout(0), expected)

    def test_capped(self):
        self.assertEqual(ta_ppt.com_timeout(10_000), ta_ppt.COM_TIMEOUT_MAX)


# ================================================================ 看门狗

class TestRunGuarded(unittest.TestCase):
    def setUp(self):
        self.release = threading.Event()
        # 卡住的假引擎线程最后一定放掉，不留到别的测试里
        self.addCleanup(self.release.set)
        self.killed: list[int] = []

    def kill(self, pid: int) -> bool:
        """假的按 PID 杀进程：记下来，并让「卡在 COM 调用里」的线程报错返回（真杀掉 Office 时就是这样）。"""
        self.killed.append(pid)
        self.release.set()
        return True

    def hung_engine(self, before=None, pids=None):
        def engine(*args):
            watch = ta_ppt._current_watch()
            watch.images = {"powerpnt.exe"}
            if before is not None:
                watch.before = set(before)
            if pids is not None:
                watch.pids = set(pids)
            self.release.wait(10)
            raise RuntimeError("RPC 服务器不可用")
        return engine

    def test_fast_engine_returns_its_result(self):
        result = ta_ppt._run_guarded("powerpoint", lambda a, b: (a, b), (1, 2), 5)
        self.assertEqual(result, (1, 2))

    def test_engine_errors_are_raised_as_is(self):
        def engine():
            raise ValueError("COM 报错")
        with self.assertRaises(ValueError):
            ta_ppt._run_guarded("wps", engine, (), 5)

    def test_engine_runs_under_a_watch_only_inside_the_guard(self):
        seen = ta_ppt._run_guarded("powerpoint", ta_ppt._current_watch, (), 5)
        self.assertIsInstance(seen, ta_ppt._ComWatch)
        self.assertIsNone(ta_ppt._current_watch(), "主线程不在看门狗底下")

    def test_timeout_kills_only_the_process_we_started(self):
        engine = self.hung_engine(before={111}, pids={222})
        with mock.patch.object(ta_ppt, "_kill_pid_tree", self.kill):
            with self.assertRaises(ta_ppt.RenderError) as ctx:
                ta_ppt._run_guarded("powerpoint", engine, (), 0.2)
        self.assertEqual(self.killed, [222], "老师自己开着的 111 不能动")
        message = str(ctx.exception)
        self.assertIn("PowerPoint 超过 0.2 秒", message)
        self.assertIn("PID 222", message)

    def test_hung_inside_dispatch_kills_what_appeared_after_the_snapshot(self):
        """Office 一启动就弹框，Dispatch 都没返回：快照之后冒出来的进程才算我们的。"""
        engine = self.hung_engine(before={111})
        with mock.patch.object(ta_ppt, "_kill_pid_tree", self.kill), \
                mock.patch.object(ta_ppt, "_pids_by_image", return_value={111, 333}):
            with self.assertRaises(ta_ppt.RenderError):
                ta_ppt._run_guarded("wps", engine, (), 0.2)
        self.assertEqual(self.killed, [333])

    def test_users_own_instance_is_never_killed(self):
        """Dispatch 接上的是老师自己开着的 PowerPoint：一个都不杀，报错里请他去看对话框。"""
        engine = self.hung_engine(before={111}, pids=set())
        with mock.patch.object(ta_ppt, "_kill_pid_tree", self.kill):
            with self.assertRaises(ta_ppt.RenderError) as ctx:
                ta_ppt._run_guarded("powerpoint", engine, (), 0.2)
        self.assertEqual(self.killed, [])
        self.assertIn("你自己开着的 PowerPoint", str(ctx.exception))

    def test_cancel_flag_is_set_on_timeout(self):
        watches = []

        def engine():
            watches.append(ta_ppt._current_watch())
            self.release.wait(10)

        with mock.patch.object(ta_ppt, "_kill_pid_tree", self.kill):
            with self.assertRaises(ta_ppt.RenderError):
                ta_ppt._run_guarded("powerpoint", engine, (), 0.2)
        self.assertTrue(watches[0].cancelled.is_set())


@unittest.skipUnless(sys.platform == "win32", "taskkill 只在 Windows 上")
class TestKillByPid(unittest.TestCase):
    def test_uses_pid_never_image_name(self):
        done = types.SimpleNamespace(returncode=0)
        with mock.patch.object(ta_ppt.subprocess, "run", return_value=done) as run:
            self.assertTrue(ta_ppt._kill_pid_tree(4321))
        cmd = run.call_args.args[0]
        self.assertEqual(cmd, ["taskkill", "/F", "/T", "/PID", "4321"])
        self.assertNotIn("/IM", cmd)

    def test_reports_failure(self):
        with mock.patch.object(ta_ppt.subprocess, "run", return_value=types.SimpleNamespace(returncode=128)):
            self.assertFalse(ta_ppt._kill_pid_tree(4321))


# ================================================================ 会话记下「哪个进程是我们拉起来的」

class TestSessionRecordsOwnedProcess(unittest.TestCase):
    def setUp(self):
        class App:
            Visible = False
            DisplayAlerts = 0
            Presentations = types.SimpleNamespace(Count=1)    # 有别的文件开着：不 Quit

        self.dispatch = mock.Mock(return_value=App())
        pythoncom = types.SimpleNamespace(CoInitialize=mock.Mock(), CoUninitialize=mock.Mock())
        client = types.SimpleNamespace(Dispatch=self.dispatch)
        modules = mock.patch.dict(sys.modules, {
            "pythoncom": pythoncom, "win32com": types.SimpleNamespace(client=client),
            "win32com.client": client})
        modules.start()
        self.addCleanup(modules.stop)
        images = mock.patch.object(ta_ppt, "_server_images", return_value={"powerpnt.exe"})
        images.start()
        self.addCleanup(images.stop)

    def test_new_process_after_dispatch_is_ours(self):
        watch = ta_ppt._ComWatch("PowerPoint")
        ta_ppt._local.watch = watch
        try:
            with mock.patch.object(ta_ppt, "_pids_by_image", side_effect=[{111}, {111, 222}]):
                with ta_ppt.PowerPointSession():
                    pass
        finally:
            ta_ppt._local.watch = None
        self.assertEqual((watch.before, watch.pids), ({111}, {222}))

    def test_attaching_to_the_users_powerpoint_owns_nothing(self):
        watch = ta_ppt._ComWatch("PowerPoint")
        ta_ppt._local.watch = watch
        try:
            with mock.patch.object(ta_ppt, "_pids_by_image", return_value={111}):
                with ta_ppt.PowerPointSession():
                    pass
        finally:
            ta_ppt._local.watch = None
        self.assertEqual(watch.pids, set())

    def test_no_snapshot_outside_the_guard(self):
        with mock.patch.object(ta_ppt, "_pids_by_image") as snapshot:
            with ta_ppt.PowerPointSession():
                pass
        snapshot.assert_not_called()


# ================================================================ 超时后不再往 png/ 写

class TestCancelledExportStops(TempDirCase):
    def _cancelled(self):
        watch = ta_ppt._ComWatch("PowerPoint")
        watch.cancelled.set()
        ta_ppt._local.watch = watch
        self.addCleanup(setattr, ta_ppt._local, "watch", None)

    def test_powerpoint_export_loop(self):
        exports = []
        slides = mock.Mock(side_effect=lambda i: types.SimpleNamespace(Export=lambda *a: exports.append(i)))
        slides.Count = 3
        prs = types.SimpleNamespace(Slides=slides, Close=lambda: None)
        app =types.SimpleNamespace(Presentations=types.SimpleNamespace(Open=lambda *a, **k: prs))
        self._cancelled()
        with self.assertRaises(ta_ppt.RenderError):
            ta_ppt.render_slides_png(app, self.root / "a.ppt", self.work / "png")
        self.assertEqual(exports, [])

    def test_wps_does_not_fall_back_to_pdf_after_timeout(self):
        from test_wps_render import FakeApp

        app = FakeApp()
        self._cancelled()
        with self.assertRaises(ta_ppt.RenderError) as ctx:
            ta_ppt.wps_render(app, self.root / "a.ppt", self.work)
        self.assertIn("已超时", str(ctx.exception))
        self.assertEqual(app.saves, [], "超时后不该再另存 PDF")


# ================================================================ convert_and_render：卡住就换下一个引擎

class TestConvertAndRenderTimeout(TempDirCase):
    SLIDES = 3

    def setUp(self):
        super().setUp()
        self.release = threading.Event()
        self.addCleanup(self.release.set)
        self.timeouts: list = []
        self.lo_fails = False

        def hung_powerpoint(ppt_path, work_dir, width, height, pptx, pngs):
            self.release.wait(10)
            return pptx, pngs

        def libreoffice(ppt_path, work_dir, width, height, pptx, pngs):
            if self.lo_fails:
                raise ta_ppt.RenderError("LibreOffice 没有转出 PDF")
            out = Path(work_dir) / "png"
            out.mkdir(parents=True, exist_ok=True)
            got = []
            for i in range(1, self.SLIDES + 1):
                p = out / f"Slide{i:03d}.png"
                p.write_bytes(b"png")
                got.append(p)
            return pptx, got

        def timeout(slides):
            self.timeouts.append(slides)
            return 0.2

        self.start([
            mock.patch.dict("os.environ", {ta_ppt.RENDERER_ENV: ""}),
            mock.patch.object(ta_ppt, "renderer_problems", lambda n: ["没装"] if n == "wps" else []),
            mock.patch.object(ta_ppt, "_render_with_powerpoint", hung_powerpoint),
            mock.patch.object(ta_ppt, "_render_with_libreoffice", libreoffice),
            mock.patch.object(ta_ppt, "extract_text_via_pptx", lambda p: ["t"] * self.SLIDES),
            mock.patch.object(ta_ppt, "com_timeout", timeout),
            mock.patch.object(ta_ppt, "_kill_pid_tree", _boom),   # 假引擎没登记进程：一个都不该杀
        ])

    def test_hung_powerpoint_falls_back_to_libreoffice(self):
        src = self.root / "第4章.pptx"
        src.write_bytes(b"pptx")
        pngs, texts = ta_ppt.convert_and_render(src, self.work)
        self.assertEqual((len(pngs), len(texts)), (self.SLIDES, self.SLIDES))
        self.assertEqual(ta_ppt.rendered_by(self.work), "libreoffice")
        self.assertEqual(self.timeouts, [self.SLIDES], ".pptx 按页数定超时")

    def test_old_ppt_without_page_count_uses_the_assumed_count(self):
        src = self.root / "第4章.ppt"
        src.write_bytes(b"ppt")
        ta_ppt.convert_and_render(src, self.work)
        self.assertEqual(self.timeouts, [None])

    def test_everything_failing_names_every_engine(self):
        self.lo_fails = True
        src = self.root / "第4章.pptx"
        src.write_bytes(b"pptx")
        with self.assertRaises(ta_ppt.RenderError) as ctx:
            ta_ppt.convert_and_render(src, self.work)
        message = str(ctx.exception)
        self.assertIn("课件渲染失败", message)
        self.assertIn("PowerPoint 超过 0.2 秒没有完成", message)
        self.assertIn("LibreOffice", message)


# ================================================================ 文本预检：.pptx 只读文字

@unittest.skipUnless(HAS_PPTX, "没装 python-pptx")
class TestReadForPreflight(TempDirCase):
    def setUp(self):
        super().setUp()
        self.src = make_pptx(self.root / "第1章 测试.pptx", TEXTS)

    def test_pptx_reads_text_without_any_office(self):
        self.start(no_office_patches())
        pngs, texts = ta_ppt.read_for_preflight(self.src, self.work)
        self.assertEqual(pngs, [])
        self.assertEqual(len(texts), 3)
        self.assertIn("协议分层", texts[1])
        self.assertFalse(self.work.exists(), "预检不该往中间目录里写东西")

    def test_reuses_a_complete_render_of_the_same_file(self):
        """以前生成过的课：中间目录里有这份课件完整的图，预检后页面预览不倒退。"""
        ta_ppt.reset_if_source_changed(self.src, self.work)
        (self.work / "png").mkdir(parents=True)
        for i in (1, 2, 3):
            (self.work / "png" / f"Slide{i:03d}.png").write_bytes(b"png")
        marker = ta_ppt._read_marker(self.work)
        ta_ppt._write_marker(self.work, {**marker, "slides": 3, "renderer": "powerpoint"})

        self.start(no_office_patches())
        pngs, _ = ta_ppt.read_for_preflight(self.src, self.work)
        self.assertEqual([p.name for p in pngs], ["Slide001.png", "Slide002.png", "Slide003.png"])

    def test_render_of_another_file_is_ignored_and_left_alone(self):
        other = make_pptx(self.root / "别的课件.pptx", ["a", "b", "c"])
        ta_ppt.reset_if_source_changed(other, self.work)
        (self.work / "png").mkdir(parents=True)
        for i in (1, 2, 3):
            (self.work / "png" / f"Slide{i:03d}.png").write_bytes(b"png")
        marker = ta_ppt._read_marker(self.work)
        ta_ppt._write_marker(self.work, {**marker, "slides": 3})

        self.start(no_office_patches())
        pngs, texts = ta_ppt.read_for_preflight(self.src, self.work)
        self.assertEqual((pngs, len(texts)), ([], 3))
        self.assertEqual(len(list((self.work / "png").glob("*.png"))), 3, "预检不清理别人的缓存")

    def test_old_ppt_still_converts(self):
        src = self.root / "第2章.ppt"
        src.write_bytes(b"binary ppt")
        with mock.patch.object(ta_ppt, "convert_and_render", return_value=([Path("x.png")], ["t"])) as convert:
            self.assertEqual(ta_ppt.read_for_preflight(src, self.work, renderer="wps"),
                             ([Path("x.png")], ["t"]))
        convert.assert_called_once_with(src, self.work, renderer="wps")

    def test_without_python_pptx_falls_back_to_rendering(self):
        with mock.patch.object(ta_ppt, "has_python_pptx", return_value=False), \
                mock.patch.object(ta_ppt, "convert_and_render", return_value=([], [])) as convert:
            ta_ppt.read_for_preflight(self.src, self.work)
        convert.assert_called_once()


@unittest.skipUnless(HAS_PPTX, "没装 python-pptx")
class TestSlidesFromPptTextOnly(TempDirCase):
    def test_pages_come_from_the_text_layer(self):
        src = make_pptx(self.root / "课件.pptx", TEXTS)
        self.start(no_office_patches())
        slides, title = ta_io.slides_from_ppt(src, self.work, render=False)
        self.assertEqual(title, "课件")
        self.assertEqual([s.index for s in slides], [1, 2, 3])
        self.assertEqual([s.image_path for s in slides], ["", "", ""])
        self.assertTrue(slides[0].raw_text.startswith("1.1"))

    def test_render_true_still_goes_through_convert_and_render(self):
        src = self.root / "课件.pptx"
        src.write_bytes(b"pptx")
        with mock.patch.object(ta_io, "convert_and_render",
                               return_value=([Path("a.png"), Path("b.png")], ["一"])) as convert:
            slides, _ = ta_io.slides_from_ppt(src, self.work)
        convert.assert_called_once()
        self.assertEqual([(s.image_path, s.raw_text) for s in slides], [("a.png", "一"), ("b.png", "")])


# ================================================================ 预检产物：字段不变，image 为空

class TestTextOnlyOutput(TempDirCase):
    def setUp(self):
        super().setUp()
        self.out = self.root / "output" / "课件"
        slides = [Slide(index=i + 1, raw_text=t) for i, t in enumerate(TEXTS)]
        ta_io.write_text_only(slides, "课件", self.out)

    def test_pages_json_keeps_every_field(self):
        data = json.loads((self.out / "pages.json").read_text(encoding="utf-8"))
        self.assertEqual(data["kind"], "text-only")
        self.assertEqual(len(data["pages"]), 3)
        for page in data["pages"]:
            self.assertEqual(
                set(page),
                {"index", "chars", "section", "topic", "image", "needsVision", "hasFigure", "raw_text",
                 "pageType", "pageTypeLabel"},
            )
            self.assertEqual(page["image"], "")
        self.assertEqual(data["pages"][0]["topic"], TEXTS[0])

    def test_text_layer_has_no_empty_image_line(self):
        text = (self.out / "文字层.md").read_text(encoding="utf-8")
        self.assertNotIn("- 图片：", text)
        # 知识点划分读的就是这份文件：格式变了也要读得出来
        pages = knowledge.page_texts(self.out)
        self.assertEqual([n for n, _ in pages], [1, 2, 3])
        self.assertEqual(pages[0][1], TEXTS[0])


class TestServerServesPagesWithoutImages(ts.ServerTestCase):
    """预检不出图之后，界面拿到的页面行：hasImage=false、imageUrl=null，其余字段照旧。"""

    def setUp(self):
        super().setUp()
        self.course = self.out_root / "只读文字的课"
        slides = [Slide(index=i + 1, raw_text=t) for i, t in enumerate(TEXTS)]
        ta_io.write_text_only(slides, "只读文字的课", self.course)

    def test_course_detail_rows(self):
        detail = server._course_detail(self.course)
        self.assertTrue(detail["preflightOnly"])
        self.assertEqual(detail["pages"], 3)
        rows = detail["pageRows"]
        self.assertEqual([r["index"] for r in rows], [1, 2, 3])
        self.assertTrue(all(r["hasImage"] is False and r["imageUrl"] is None for r in rows))
        self.assertTrue(all(r["preflightOnly"] for r in rows))
        self.assertEqual(rows[0]["textChars"], Slide(index=1, raw_text=TEXTS[0]).text_len)

    def test_page_detail(self):
        page = server._page_detail(self.course, 2)
        self.assertIsNone(page["imageUrl"])
        self.assertEqual(page["imagePath"], "")
        self.assertTrue(page["preflightOnly"])


# ================================================================ CLI：--dry-run 整条

@unittest.skipUnless(HAS_PPTX, "没装 python-pptx")
class TestCliDryRun(TempDirCase):
    def run_cli(self, ppt: Path) -> int:
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            return cli.main(["--ppt", str(ppt), "--dry-run", "--quiet",
                             "--out", str(self.root / "output"), "--work", str(self.work)])

    def test_pptx_dry_run_never_touches_office(self):
        src = make_pptx(self.root / "第5章 测试.pptx", TEXTS)
        self.start(no_office_patches())
        self.assertEqual(self.run_cli(src), 0)
        out = self.root / "output" / "第5章 测试"
        data = json.loads((out / "pages.json").read_text(encoding="utf-8"))
        self.assertEqual([p["index"] for p in data["pages"]], [1, 2, 3])
        self.assertTrue(all(p["image"] == "" for p in data["pages"]))
        self.assertTrue((out / "文字层.md").is_file())
        self.assertFalse((self.work / "png").exists())

    def test_old_ppt_dry_run_still_converts(self):
        src = self.root / "第6章.ppt"
        src.write_bytes(b"binary ppt")
        png = self.root / "Slide001.png"
        png.write_bytes(b"png")
        # .ppt 的预检走 render=True，调的是 io 里的 convert_and_render；两处都换掉，外加「碰 Office 就失败」兜底
        self.start(no_office_patches())
        fake = mock.Mock(return_value=([png], ["正文"]))
        with mock.patch.object(ta_io, "convert_and_render", fake), \
                mock.patch.object(ta_ppt, "convert_and_render", fake):
            self.assertEqual(self.run_cli(src), 0)
        fake.assert_called_once()
        data = json.loads((self.root / "output" / "第6章" / "pages.json").read_text(encoding="utf-8"))
        self.assertEqual(data["pages"][0]["image"], str(png))


if __name__ == "__main__":
    unittest.main()
