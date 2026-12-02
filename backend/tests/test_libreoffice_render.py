"""LibreOffice 渲染路线：引擎选择、soffice 调用、PDF 出图、与 PowerPoint 的降级切换。

全部不需要真装 LibreOffice / PowerPoint：soffice 调用用假的 `run_soffice` 替掉，
只有「PDF → PNG」那一条会真的调 pypdfium2（没装就跳过）。

    python -m unittest discover -s backend/tests -t backend/tests
"""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_BACKEND = Path(__file__).resolve().parent.parent
_SRC = _BACKEND / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from lectio import ppt as ta_ppt  # noqa: E402

try:
    import pypdfium2  # noqa: F401
    from PIL import Image

    HAS_PDFIUM = True
except ImportError:  # pragma: no cover
    HAS_PDFIUM = False


def _size(path: Path) -> tuple[int, int]:
    with Image.open(path) as im:
        return im.size


def _problems(**missing: list[str]):
    """假的 `renderer_problems`：没列出来的引擎都当作能用。"""
    return lambda name: missing.get(name, [])


class TempDirCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        env = mock.patch.dict("os.environ", {ta_ppt.RENDERER_ENV: "", ta_ppt.SOFFICE_ENV: ""})
        env.start()
        self.addCleanup(env.stop)

    def tearDown(self):
        self._tmp.cleanup()


# ================================================================ 选引擎

class TestRendererChoice(TempDirCase):
    def test_default_is_auto(self):
        self.assertEqual(ta_ppt.requested_renderer(), "auto")

    def test_env_and_aliases(self):
        with mock.patch.dict("os.environ", {ta_ppt.RENDERER_ENV: "LO"}):
            self.assertEqual(ta_ppt.requested_renderer(), "libreoffice")
        self.assertEqual(ta_ppt.requested_renderer("com"), "powerpoint")

    def test_argument_wins_over_env(self):
        with mock.patch.dict("os.environ", {ta_ppt.RENDERER_ENV: "libreoffice"}):
            self.assertEqual(ta_ppt.requested_renderer("powerpoint"), "powerpoint")

    def test_unknown_renderer_rejected(self):
        with self.assertRaises(ta_ppt.RenderError):
            ta_ppt.requested_renderer("keynote")

    def test_auto_lists_powerpoint_first(self):
        with mock.patch.object(ta_ppt, "renderer_problems", _problems()):
            self.assertEqual(ta_ppt.renderer_candidates(), ["powerpoint", "wps", "libreoffice", "builtin"])

    def test_auto_without_office_uses_wps_then_libreoffice(self):
        with mock.patch.object(ta_ppt, "renderer_problems", _problems(powerpoint=["没装"])):
            self.assertEqual(ta_ppt.renderer_candidates(), ["wps", "libreoffice", "builtin"])
        with mock.patch.object(ta_ppt, "renderer_problems", _problems(powerpoint=["没装"], wps=["没装"])):
            self.assertEqual(ta_ppt.renderer_candidates(), ["libreoffice", "builtin"])
        with mock.patch.object(ta_ppt, "renderer_problems",
                               _problems(powerpoint=["没装"], wps=["没装"], libreoffice=["没装"])):
            self.assertEqual(ta_ppt.renderer_candidates(), ["builtin"])

    def test_nothing_available_says_how_to_fix(self):
        with mock.patch.object(ta_ppt, "renderer_problems",
                               _problems(powerpoint=["没装 PPT"], wps=["没装 WPS"],
                                         libreoffice=["没装 LO"], builtin=["缺少 pypdfium2"])), \
                mock.patch.object(ta_ppt.sys, "platform", "win32"):
            with self.assertRaises(ta_ppt.RenderError) as ctx:
                ta_ppt.renderer_candidates()
        message = str(ctx.exception)
        for part in ("三选一", "没装 PPT", "没装 WPS", "没装 LO", "pypdfium2"):
            self.assertIn(part, message)

    def test_packaged_hint_has_nothing_to_pip(self):
        """安装版里依赖都打包好了：只让老师装渲染软件，给 LibreOffice 的下载地址，不出现 pip。"""
        with mock.patch.object(ta_ppt, "renderer_problems",
                               _problems(powerpoint=["没装 PPT"], wps=["没装 WPS"],
                                         libreoffice=["没装 LO"], builtin=["缺少 pypdfium2"])), \
                mock.patch.object(ta_ppt.paths, "FROZEN", True):
            with self.assertRaises(ta_ppt.RenderError) as ctx:
                ta_ppt.renderer_candidates()
        message = str(ctx.exception)
        self.assertIn(ta_ppt.LIBREOFFICE_DOWNLOAD_URL, message)
        self.assertNotIn("pip install", message)
        self.assertIn("免 Office", message)

    def test_explicit_choice_never_silently_switches(self):
        """指定了 LibreOffice 却用不了：报错，而不是悄悄换成 PowerPoint。"""
        with mock.patch.object(ta_ppt, "renderer_problems", _problems(libreoffice=["缺少 pypdfium2"])):
            with self.assertRaises(ta_ppt.RenderError) as ctx:
                ta_ppt.renderer_candidates("libreoffice")
            self.assertIn("缺少 pypdfium2", str(ctx.exception))
            self.assertEqual(ta_ppt.renderer_candidates("powerpoint"), ["powerpoint"])

    def test_describe_missing(self):
        with mock.patch.object(ta_ppt, "renderer_problems", _problems(powerpoint=["x"], wps=["x"])):
            self.assertTrue(any("LibreOffice 渲染" in n for n in ta_ppt.describe_missing()))
        with mock.patch.object(ta_ppt, "renderer_problems", _problems(powerpoint=["x"])):
            self.assertTrue(any("WPS 渲染" in n for n in ta_ppt.describe_missing()))
        with mock.patch.object(ta_ppt, "renderer_problems",
                               _problems(powerpoint=["x"], wps=["x"], libreoffice=["y"])):
            self.assertTrue(any("内置 PDF 转换 渲染" in n for n in ta_ppt.describe_missing()))
        with mock.patch.object(ta_ppt, "renderer_problems",
                               _problems(powerpoint=["x"], wps=["x"], libreoffice=["y"], builtin=["z"])):
            self.assertTrue(any("没有可用的 PPT 渲染引擎" in n for n in ta_ppt.describe_missing()))


class TestFindSoffice(TempDirCase):
    def test_env_override(self):
        fake = self.root / "soffice.exe"
        fake.write_bytes(b"")
        with mock.patch.dict("os.environ", {ta_ppt.SOFFICE_ENV: f'"{fake}"'}):
            self.assertEqual(ta_ppt.find_soffice(), str(fake))

    def test_env_pointing_nowhere_is_ignored(self):
        with mock.patch.dict("os.environ", {ta_ppt.SOFFICE_ENV: str(self.root / "nope.exe")}), \
                mock.patch.object(ta_ppt.shutil, "which", return_value=None), \
                mock.patch.object(ta_ppt, "_soffice_guesses", return_value=[]):
            self.assertIsNone(ta_ppt.find_soffice())

    def test_common_install_location(self):
        guess = self.root / "LibreOffice" / "program" / "soffice.exe"
        guess.parent.mkdir(parents=True)
        guess.write_bytes(b"")
        with mock.patch.object(ta_ppt.shutil, "which", return_value=None), \
                mock.patch.object(ta_ppt, "_soffice_guesses", return_value=[self.root / "x", guess]):
            self.assertEqual(ta_ppt.find_soffice(), str(guess))


# ================================================================ 调 soffice

class TestRunSoffice(TempDirCase):
    def _popen(self, communicate):
        proc = mock.Mock(pid=4321, returncode=0)
        proc.communicate.side_effect = communicate
        return proc

    def test_command_uses_private_profile_and_headless(self):
        proc = self._popen([(b"convert ok", None)])
        with mock.patch.object(ta_ppt.subprocess, "Popen", return_value=proc) as popen:
            code, out = ta_ppt.run_soffice("soffice", ["--convert-to", "pdf", "a.ppt"], self.root / "profile")
        cmd = popen.call_args.args[0]
        self.assertEqual((code, out), (0, "convert ok"))
        self.assertTrue(cmd[1].startswith("-env:UserInstallation=file:"))
        self.assertIn("--headless", cmd)
        self.assertEqual(cmd[-3:], ["--convert-to", "pdf", "a.ppt"])
        self.assertTrue((self.root / "profile").is_dir())

    def test_prefers_console_launcher_on_windows(self):
        exe = self.root / "soffice.exe"
        exe.write_bytes(b"")
        self.assertEqual(ta_ppt._soffice_command(str(exe)), str(exe))
        (self.root / "soffice.com").write_bytes(b"")
        self.assertEqual(ta_ppt._soffice_command(str(exe)), str(self.root / "soffice.com"))

    def test_timeout_kills_the_whole_tree(self):
        proc = self._popen([subprocess.TimeoutExpired("soffice", 1), (b"", None)])
        with mock.patch.object(ta_ppt.subprocess, "Popen", return_value=proc), \
                mock.patch.object(ta_ppt, "_kill_tree") as kill:
            with self.assertRaises(ta_ppt.RenderError) as ctx:
                ta_ppt.run_soffice("soffice", [], self.root / "p", timeout=1)
        kill.assert_called_once_with(proc)
        self.assertIn("强制结束", str(ctx.exception))

    def test_missing_executable_is_a_render_error(self):
        with mock.patch.object(ta_ppt.subprocess, "Popen", side_effect=FileNotFoundError("nope")):
            with self.assertRaises(ta_ppt.RenderError):
                ta_ppt.run_soffice("soffice", [], self.root / "p")


def fake_soffice(calls: list, produce: bool = True):
    """假的 `run_soffice`：按 `--convert-to` 的格式往 `--outdir` 写一个同名文件。"""
    def run(soffice, args, profile_dir, timeout=ta_ppt.SOFFICE_TIMEOUT):
        fmt = args[args.index("--convert-to") + 1].split(":")[0]
        outdir = Path(args[args.index("--outdir") + 1])
        src = Path(args[-1])
        calls.append((fmt, src.name))
        if produce:
            (outdir / f"{src.stem}.{fmt}").write_bytes(b"%PDF fake" if fmt == "pdf" else b"PK fake")
        return (0, "") if produce else (1, "Error: source file could not be loaded")
    return run


class TestLibreofficeConvert(TempDirCase):
    def test_converts_into_target(self):
        calls: list = []
        src = self.root / "第1章 测试.ppt"
        src.write_bytes(b"ppt")
        with mock.patch.object(ta_ppt, "run_soffice", fake_soffice(calls)):
            out = ta_ppt.libreoffice_convert("soffice", src, self.root / "pdf", ta_ppt.LO_PDF_FILTER,
                                             ".pdf", self.root / "profile")
            self.assertEqual(out, self.root / "pdf" / "第1章 测试.pdf")
            self.assertTrue(out.is_file())
            self.assertFalse((self.root / "pdf" / ".converting").exists())
            # 第二次：已有成品就不再调 soffice
            ta_ppt.libreoffice_convert("soffice", src, self.root / "pdf", ta_ppt.LO_PDF_FILTER,
                                       ".pdf", self.root / "profile")
        self.assertEqual(calls, [("pdf", src.name)])

    def test_no_output_is_an_error_and_leaves_nothing(self):
        src = self.root / "坏课件.ppt"
        src.write_bytes(b"ppt")
        with mock.patch.object(ta_ppt, "run_soffice", fake_soffice([], produce=False)):
            with self.assertRaises(ta_ppt.RenderError) as ctx:
                ta_ppt.libreoffice_convert("soffice", src, self.root / "pdf", ta_ppt.LO_PDF_FILTER,
                                           ".pdf", self.root / "profile")
        self.assertIn("could not be loaded", str(ctx.exception))
        self.assertEqual(list((self.root / "pdf").iterdir()), [])

    def test_pdf_filter_exports_hidden_slides(self):
        """隐藏页不导出 → PDF 比幻灯片少页，图和文字层整体错位。"""
        self.assertIn('"ExportHiddenSlides":{"type":"boolean","value":"true"}', ta_ppt.LO_PDF_FILTER)


# ================================================================ PDF → PNG

class TestFit(unittest.TestCase):
    def test_four_by_three_hits_render_size_exactly(self):
        self.assertEqual(ta_ppt._fit(720, 540, 1920, 1440), (1920, 1440))

    def test_sixteen_by_nine_keeps_its_ratio(self):
        self.assertEqual(ta_ppt._fit(960, 540, 1920, 1440), (1920, 1080))

    def test_always_even(self):
        w, h = ta_ppt._fit(701, 333, 1001, 999)
        self.assertEqual((w % 2, h % 2), (0, 0))


@unittest.skipUnless(HAS_PDFIUM, "没装 pypdfium2 / Pillow")
class TestRenderPdfPages(TempDirCase):
    def _make_pdf(self, path: Path, sizes: list[tuple[int, int]]) -> None:
        pdf = pypdfium2.PdfDocument.new()
        for w, h in sizes:
            pdf.new_page(w, h)
        pdf.save(str(path))
        pdf.close()

    def test_renders_every_page_at_render_size(self):
        pdf = self.root / "第1章 课件.pdf"          # 中文路径
        self._make_pdf(pdf, [(720, 540), (720, 540), (960, 540)])
        pngs = ta_ppt.render_pdf_pages(pdf, self.root / "png")
        self.assertEqual([p.name for p in pngs], ["Slide001.png", "Slide002.png", "Slide003.png"])
        sizes = [_size(p) for p in pngs]
        self.assertEqual(sizes, [(1920, 1440), (1920, 1440), (1920, 1080)])
        # 空白页渲出来是白底，不是透明/黑底
        with Image.open(pngs[0]) as im:
            self.assertEqual(im.convert("RGB").getpixel((10, 10)), (255, 255, 255))


# ================================================================ convert_and_render 整条

class TestConvertAndRenderWithLibreoffice(TempDirCase):
    SLIDES = 4

    def setUp(self):
        super().setUp()
        self.work = self.root / "work"
        self.src = self.root / "第2章 课件.ppt"
        self.src.write_bytes(b"binary ppt")
        self.calls: list = []
        self.texts = ["t"] * self.SLIDES
        self.powerpoint_runs = 0

        def render_pdf(pdf_path, out_dir, width, height):
            out_dir.mkdir(parents=True, exist_ok=True)
            paths = []
            for i in range(1, self.SLIDES + 1):
                p = out_dir / f"Slide{i:03d}.png"
                p.write_bytes(b"png")
                paths.append(p)
            return paths

        def powerpoint(ppt_path, work_dir, width, height, pptx, pngs):
            self.powerpoint_runs += 1
            raise RuntimeError("COM 报错：-2147352567")

        self.patches = [
            mock.patch.object(ta_ppt, "find_soffice", return_value="soffice"),
            mock.patch.object(ta_ppt, "run_soffice", fake_soffice(self.calls)),
            mock.patch.object(ta_ppt, "render_pdf_pages", render_pdf),
            mock.patch.object(ta_ppt, "extract_text_via_pptx", lambda p: list(self.texts)),
            mock.patch.object(ta_ppt, "_render_with_powerpoint", powerpoint),
        ]
        for p in self.patches:
            p.start()
            self.addCleanup(p.stop)

    def _marker(self) -> dict:
        return json.loads((self.work / ta_ppt.RENDER_SOURCE_FILE).read_text(encoding="utf-8"))

    def test_without_office_renders_and_caches(self):
        with mock.patch.object(ta_ppt, "renderer_problems", _problems(powerpoint=["没装"])):
            pngs, texts = ta_ppt.convert_and_render(self.src, self.work)
            self.assertEqual((len(pngs), len(texts)), (self.SLIDES, self.SLIDES))
            self.assertEqual(sorted(self.calls), [("pdf", self.src.name), ("pptx", self.src.name)])
            self.assertEqual(self._marker()["renderer"], "libreoffice")
            self.assertEqual(ta_ppt.rendered_by(self.work), "libreoffice")
            self.assertEqual(self.powerpoint_runs, 0)

            self.calls.clear()
            pngs, _ = ta_ppt.convert_and_render(self.src, self.work)
        self.assertEqual(len(pngs), self.SLIDES)
        self.assertEqual(self.calls, [], "缓存齐全时不该再启动 LibreOffice")

    def test_falls_back_when_powerpoint_fails(self):
        with mock.patch.object(ta_ppt, "renderer_problems", _problems(wps=["没装"])):
            pngs, _ = ta_ppt.convert_and_render(self.src, self.work)
        self.assertEqual(self.powerpoint_runs, 1)
        self.assertEqual(len(pngs), self.SLIDES)
        self.assertEqual(ta_ppt.rendered_by(self.work), "libreoffice")

    def test_page_count_mismatch_stops(self):
        """PDF 页数与幻灯片数对不上：停下，不拿错位的图和文字去生成讲义。"""
        self.texts = ["t"] * (self.SLIDES + 1)
        with mock.patch.object(ta_ppt, "renderer_problems", _problems(powerpoint=["没装"])):
            with self.assertRaises(ta_ppt.RenderError) as ctx:
                ta_ppt.convert_and_render(self.src, self.work)
        self.assertIn("对不上", str(ctx.exception))
        self.assertEqual(ta_ppt.cached_render(self.work), [])
        self.assertIsNone(ta_ppt.rendered_by(self.work))

    def test_explicit_renderer_redoes_other_engines_cache(self):
        """缓存是 PowerPoint 出的、这次指定 LibreOffice：要重渲，否则对比的还是旧图。"""
        ta_ppt.reset_if_source_changed(self.src, self.work)
        (self.work / "png").mkdir(parents=True)
        (self.work / "pptx").mkdir(parents=True)
        (self.work / "pptx" / f"{self.src.stem}.pptx").write_bytes(b"PK com")
        for i in range(1, self.SLIDES + 1):
            (self.work / "png" / f"Slide{i:03d}.png").write_bytes(b"com")
        marker = self._marker()
        marker["slides"] = self.SLIDES          # 老目录：没有 renderer 字段 = PowerPoint 出的
        (self.work / ta_ppt.RENDER_SOURCE_FILE).write_text(json.dumps(marker), encoding="utf-8")

        with mock.patch.object(ta_ppt, "renderer_problems", _problems(wps=["没装"])):
            ta_ppt.convert_and_render(self.src, self.work)          # auto：直接用缓存
            self.assertNotIn("pdf", [c[0] for c in self.calls])
            ta_ppt.convert_and_render(self.src, self.work, renderer="libreoffice")
        self.assertIn(("pdf", self.src.name), self.calls)
        self.assertEqual(self.powerpoint_runs, 0)
        self.assertEqual(ta_ppt.rendered_by(self.work), "libreoffice")

    def test_every_engine_failing_reports_all_of_them(self):
        with mock.patch.object(ta_ppt, "renderer_problems", _problems(wps=["没装"])), \
                mock.patch.object(ta_ppt, "run_soffice", fake_soffice([], produce=False)):
            with self.assertRaises(ta_ppt.RenderError) as ctx:
                ta_ppt.convert_and_render(self.src, self.work)
        message = str(ctx.exception)
        self.assertIn("PowerPoint", message)
        self.assertIn("LibreOffice", message)
        # PowerPoint 探测得到却跑失败：提醒没激活 / 订阅过期（功能简化模式只能看、不能另存）
        self.assertIn(ta_ppt.OFFICE_INACTIVE_HINT, message)

    def test_no_office_hint_when_powerpoint_was_not_tried(self):
        with mock.patch.object(ta_ppt, "renderer_problems", _problems(powerpoint=["没装"], wps=["没装"])), \
                mock.patch.object(ta_ppt, "run_soffice", fake_soffice([], produce=False)):
            with self.assertRaises(ta_ppt.RenderError) as ctx:
                ta_ppt.convert_and_render(self.src, self.work)
        self.assertNotIn(ta_ppt.OFFICE_INACTIVE_HINT, str(ctx.exception))

    def test_pptx_conversion_failure_only_loses_text_layer(self):
        """和 COM 路线一致：转不出 pptx 只是没有文字层，图照样渲。"""
        real = fake_soffice(self.calls)

        def only_pdf(soffice, args, profile_dir, timeout=ta_ppt.SOFFICE_TIMEOUT):
            if args[args.index("--convert-to") + 1].startswith("pptx"):
                return 1, "pptx export failed"
            return real(soffice, args, profile_dir, timeout)

        with mock.patch.object(ta_ppt, "renderer_problems", _problems(powerpoint=["没装"])), \
                mock.patch.object(ta_ppt, "run_soffice", only_pdf):
            pngs, texts = ta_ppt.convert_and_render(self.src, self.work)
        self.assertEqual((len(pngs), texts), (self.SLIDES, []))


if __name__ == "__main__":
    unittest.main()
