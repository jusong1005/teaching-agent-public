"""WPS 演示渲染：注册表探测（含 WPS 冒充 PowerPoint）、逐页导出、导不出时改走 PDF。

不需要真装 WPS：注册表读值与 COM 对象都是假的。只有「PDF → PNG」会真的调 pypdfium2（没装就跳过）。

    python -m unittest discover -s backend/tests -t backend/tests
"""
from __future__ import annotations

import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

_BACKEND = Path(__file__).resolve().parent.parent
_SRC = _BACKEND / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from lectio import ppt as ta_ppt  # noqa: E402

try:
    import pypdfium2
    from PIL import Image

    HAS_PDFIUM = True
except ImportError:  # pragma: no cover
    HAS_PDFIUM = False


def _size(path: Path) -> tuple[int, int]:
    with Image.open(path) as im:
        return im.size


# ================================================================ 注册表

WPS_SERVER = r"C:\Users\t\AppData\Local\Kingsoft\WPS Office\12.1.0\office6\wpp.exe /Automation"
PPT_SERVER = r"C:\Program Files\Microsoft Office\Root\Office16\POWERPNT.EXE /AUTOMATION"


def registry(values: dict[str, str]):
    """假注册表：HKCR 子键 → 默认值。"""
    return [
        mock.patch.object(ta_ppt, "_on_windows", return_value=True),
        mock.patch.object(ta_ppt, "_hkcr_default", side_effect=lambda key: values.get(key)),
    ]


class RegistryCase(unittest.TestCase):
    def use(self, values: dict[str, str]):
        for p in registry(values):
            p.start()
            self.addCleanup(p.stop)
        # 退路检查（看 POWERPNT.EXE 在不在）不能看本机
        exists = mock.patch.object(ta_ppt.Path, "exists", return_value=False)
        exists.start()
        self.addCleanup(exists.stop)


class TestWpsDetection(RegistryCase):
    def test_kwpp_progid(self):
        self.use({
            "KWPP.Application": "",
            r"KWPP.Application\CLSID": "{AAA}",
            r"WOW6432Node\CLSID\{AAA}\LocalServer32": WPS_SERVER,   # WPS 是 32 位
        })
        self.assertEqual(ta_ppt.wps_info(), ("KWPP.Application", WPS_SERVER))
        self.assertIsNone(ta_ppt.powerpoint_version())

    def test_old_wpp_progid(self):
        self.use({"WPP.Application": ""})
        self.assertEqual(ta_ppt.wps_info()[0], "WPP.Application")

    def test_wps_posing_as_powerpoint(self):
        """WPS 开了「兼容第三方系统和软件」：PowerPoint.Application 指向 wpp.exe。"""
        self.use({
            "PowerPoint.Application": "PowerPoint.Application",
            r"PowerPoint.Application\CurVer": "PowerPoint.Application.12",
            r"PowerPoint.Application.12\CLSID": "{BBB}",
            r"CLSID\{BBB}\LocalServer32": WPS_SERVER,
        })
        self.assertIsNone(ta_ppt.powerpoint_version(), "Dispatch 拿到的是 WPS，不能算 PowerPoint")
        self.assertEqual(ta_ppt.wps_info(), ("PowerPoint.Application", WPS_SERVER))

    def test_real_powerpoint_is_not_wps(self):
        self.use({
            "PowerPoint.Application": "",
            r"PowerPoint.Application\CurVer": "PowerPoint.Application.16",
            r"PowerPoint.Application\CLSID": "{CCC}",
            r"CLSID\{CCC}\LocalServer32": PPT_SERVER,
        })
        self.assertEqual(ta_ppt.powerpoint_version(), "16.0")
        self.assertIsNone(ta_ppt.wps_info())

    def test_nothing_installed(self):
        self.use({})
        self.assertIsNone(ta_ppt.wps_info())
        self.assertIn("本机没检测到 WPS 演示", ta_ppt.renderer_problems("wps"))

    def test_not_windows(self):
        with mock.patch.object(ta_ppt, "_on_windows", return_value=False):
            self.assertIsNone(ta_ppt.wps_info())


class TestRendererChoiceWithWps(unittest.TestCase):
    def test_aliases(self):
        self.assertEqual(ta_ppt.requested_renderer("kingsoft"), "wps")
        self.assertEqual(ta_ppt.requested_renderer("WPS"), "wps")


# ================================================================ 假的 WPS 自动化对象

class FakePresentation:
    def __init__(self, app, slides=3, width=720.0, height=540.0):
        self.app = app
        self.PageSetup = types.SimpleNamespace(SlideWidth=width, SlideHeight=height)
        self._slides = slides
        self.Slides = self._Slides(self)
        self.closed = False

    class _Slides:
        def __init__(self, prs):
            self.prs = prs

        @property
        def Count(self):
            return self.prs._slides

        def __call__(self, i):
            prs = self.prs

            def export(path, fmt, w, h):
                prs.app.exports.append((Path(path).name, fmt, w, h))
                if prs.app.export_mode == "raise":
                    raise RuntimeError("Member not found")
                if prs.app.export_mode == "write":
                    Path(path).write_bytes(b"png")
                # "silent"：调用成功但什么也不写

            return types.SimpleNamespace(Export=export)

    def SaveAs(self, path, fmt):
        self.app.saves.append((Path(path).suffix, fmt))
        if fmt == ta_ppt.PP_SAVE_AS_OPENXML and self.app.pptx_ok:
            Path(path).write_bytes(b"PK")
        elif fmt == ta_ppt.PP_SAVE_AS_PDF:
            if self.app.pdf_mode == "saveas":
                self.app.write_pdf(Path(path))
            else:
                raise RuntimeError("SaveAs 32 not supported")

    def ExportAsFixedFormat(self, path, fmt):
        self.app.saves.append(("fixed", fmt))
        if self.app.pdf_mode == "fixed":
            self.app.write_pdf(Path(path))

    def Close(self):
        self.closed = True


class FakeApp:
    def __init__(self, export_mode="write", pdf_mode="saveas", pptx_ok=True, slides=3,
                 pdf_pages=None, size=(720.0, 540.0)):
        self.export_mode, self.pdf_mode, self.pptx_ok = export_mode, pdf_mode, pptx_ok
        self.slides, self.pdf_pages, self.size = slides, pdf_pages, size
        self.exports: list = []
        self.saves: list = []
        self.opens: list = []
        self.presentations: list[FakePresentation] = []
        self.Presentations = types.SimpleNamespace(Open=self._open)

    def _open(self, *args, **kwargs):
        self.opens.append((args, kwargs))
        prs = FakePresentation(self, self.slides, *self.size)
        self.presentations.append(prs)
        return prs

    def write_pdf(self, path: Path):
        if not HAS_PDFIUM:
            path.write_bytes(b"%PDF fake")
            return
        pdf = pypdfium2.PdfDocument.new()
        for _ in range(self.pdf_pages if self.pdf_pages is not None else self.slides):
            pdf.new_page(*self.size)
        pdf.save(str(path))
        pdf.close()


class TempDirCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.work = self.root / "work"
        self.src = self.root / "第3章 课件.ppt"
        self.src.write_bytes(b"ppt")

    def tearDown(self):
        self._tmp.cleanup()


class TestWpsRender(TempDirCase):
    def test_slide_export_path(self):
        app = FakeApp()
        pngs = ta_ppt.wps_render(app, self.src, self.work)
        self.assertEqual([p.name for p in pngs], ["Slide001.png", "Slide002.png", "Slide003.png"])
        self.assertEqual(app.exports[0], ("Slide001.png", "PNG", 1920, 1440))
        self.assertTrue(all(prs.closed for prs in app.presentations))

    def test_open_uses_positional_arguments(self):
        """WPS 类型库里的参数名未必和 PowerPoint 一样，不能靠关键字参数。"""
        app = FakeApp()
        ta_ppt.wps_render(app, self.src, self.work)
        args, kwargs = app.opens[0]
        self.assertEqual((args[1:], kwargs), ((True, False, False), {}))
        self.assertTrue(Path(args[0]).is_absolute())

    def test_wide_slides_keep_their_ratio(self):
        app = FakeApp(size=(960.0, 540.0))
        ta_ppt.wps_render(app, self.src, self.work)
        self.assertEqual(app.exports[0][2:], (1920, 1080))

    @unittest.skipUnless(HAS_PDFIUM, "没装 pypdfium2 / Pillow")
    def test_export_failure_falls_back_to_pdf(self):
        app = FakeApp(export_mode="raise")
        pngs = ta_ppt.wps_render(app, self.src, self.work)
        self.assertEqual(len(pngs), 3)
        self.assertEqual(_size(pngs[0]), (1920, 1440))
        self.assertIn((".pdf", ta_ppt.PP_SAVE_AS_PDF), app.saves)
        self.assertTrue((self.work / "pdf" / f"{self.src.stem}.pdf").is_file())

    @unittest.skipUnless(HAS_PDFIUM, "没装 pypdfium2 / Pillow")
    def test_silent_export_is_caught(self):
        """调用不报错但没写文件：当成失败，改走 PDF，而不是拿一堆不存在的路径往下走。"""
        app = FakeApp(export_mode="silent")
        pngs = ta_ppt.wps_render(app, self.src, self.work)
        self.assertTrue(all(p.is_file() for p in pngs))
        self.assertEqual(len(app.exports), 1, "第 1 页没落盘就该停下改走 PDF")

    @unittest.skipUnless(HAS_PDFIUM, "没装 pypdfium2 / Pillow")
    def test_export_as_fixed_format_when_saveas_pdf_fails(self):
        app = FakeApp(export_mode="raise", pdf_mode="fixed")
        self.assertEqual(len(ta_ppt.wps_render(app, self.src, self.work)), 3)
        self.assertIn(("fixed", ta_ppt.PP_FIXED_FORMAT_PDF), app.saves)

    def test_everything_failing_is_a_render_error(self):
        app = FakeApp(export_mode="raise", pdf_mode="none")
        with mock.patch.object(ta_ppt, "has_pypdfium2", return_value=True), \
                mock.patch.object(ta_ppt, "has_pillow", return_value=True):
            with self.assertRaises(ta_ppt.RenderError) as ctx:
                ta_ppt.wps_render(app, self.src, self.work)
        self.assertIn("PDF", str(ctx.exception))
        self.assertEqual(list((self.work / "pdf").iterdir()), [], "不留半个 PDF")

    def test_fallback_needs_pdfium(self):
        app = FakeApp(export_mode="raise")
        with mock.patch.object(ta_ppt, "has_pypdfium2", return_value=False):
            with self.assertRaises(ta_ppt.RenderError) as ctx:
                ta_ppt.wps_render(app, self.src, self.work)
        self.assertIn("pypdfium2", str(ctx.exception))

    @unittest.skipUnless(HAS_PDFIUM, "没装 pypdfium2 / Pillow")
    def test_pdf_page_count_mismatch_stops(self):
        app = FakeApp(export_mode="raise", pdf_pages=2)
        with self.assertRaises(ta_ppt.RenderError) as ctx:
            ta_ppt.wps_render(app, self.src, self.work)
        self.assertIn("对不上", str(ctx.exception))
        self.assertFalse((self.work / "png").exists())


class TestWpsConvertToPptx(TempDirCase):
    def test_converts(self):
        app = FakeApp()
        out = ta_ppt.wps_convert_to_pptx(app, self.src, self.work / "pptx")
        self.assertEqual(out, self.work / "pptx" / f"{self.src.stem}.pptx")
        self.assertIn((".pptx", ta_ppt.PP_SAVE_AS_OPENXML), app.saves)

    def test_failure_only_loses_text_layer(self):
        app = FakeApp(pptx_ok=False)
        self.assertIsNone(ta_ppt.wps_convert_to_pptx(app, self.src, self.work / "pptx"))
        self.assertTrue(app.presentations[0].closed)


# ================================================================ 会话与整条链路

class TestSessionProgid(unittest.TestCase):
    def _fake_modules(self, dispatch):
        pythoncom = types.SimpleNamespace(CoInitialize=mock.Mock(), CoUninitialize=mock.Mock())
        client = types.SimpleNamespace(Dispatch=dispatch)
        win32com = types.SimpleNamespace(client=client)
        return pythoncom, mock.patch.dict(sys.modules, {
            "pythoncom": pythoncom, "win32com": win32com, "win32com.client": client})

    def test_dispatches_the_given_progid_and_tolerates_missing_display_alerts(self):
        class App:
            Visible = False
            Presentations = types.SimpleNamespace(Count=0)

            def __setattr__(self, name, value):
                if name == "DisplayAlerts":
                    raise AttributeError("WPS 没有这个属性")
                object.__setattr__(self, name, value)

            def Quit(self):
                pass

        dispatch = mock.Mock(return_value=App())
        _, modules = self._fake_modules(dispatch)
        with modules:
            with ta_ppt.PowerPointSession("KWPP.Application") as app:
                self.assertTrue(app.Visible)
        dispatch.assert_called_once_with("KWPP.Application")

    def test_failed_dispatch_still_uninitializes(self):
        pythoncom, modules = self._fake_modules(mock.Mock(side_effect=OSError("无效的类字符串")))
        with modules:
            with self.assertRaises(OSError):
                with ta_ppt.PowerPointSession("KWPP.Application"):
                    pass
        pythoncom.CoUninitialize.assert_called_once()


class TestConvertAndRenderWithWps(TempDirCase):
    def test_auto_without_office_uses_wps(self):
        app = FakeApp()

        class Session:
            def __init__(self, progid):
                self.progid = progid

            def __enter__(self):
                return app

            def __exit__(self, *exc):
                return False

        patches = [
            mock.patch.dict("os.environ", {ta_ppt.RENDERER_ENV: ""}),
            mock.patch.object(ta_ppt, "renderer_problems", lambda n: ["没装"] if n == "powerpoint" else []),
            mock.patch.object(ta_ppt, "wps_info", return_value=("KWPP.Application", "wpp.exe")),
            mock.patch.object(ta_ppt, "PowerPointSession", Session),
            mock.patch.object(ta_ppt, "extract_text_via_pptx", lambda p: ["t"] * 3),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        pngs, texts = ta_ppt.convert_and_render(self.src, self.work)
        self.assertEqual((len(pngs), len(texts)), (3, 3))
        self.assertEqual(ta_ppt.rendered_by(self.work), "wps")


if __name__ == "__main__":
    unittest.main()
