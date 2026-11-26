"""测试：PowerPoint 优先 PPT→PDF→PNG 渲染 + 免 Office 直接导入幻灯片图片 / 图片压缩包。"""

from __future__ import annotations

import io
import sys
import tempfile
import types
import unittest
import zipfile
from pathlib import Path
from unittest import mock

_BACKEND = Path(__file__).resolve().parent.parent
_SRC = _BACKEND / "src"
for _p in (_BACKEND, _SRC):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from lectio import ppt as ta_ppt  # noqa: E402

try:
    import pypdfium2
    from PIL import Image

    HAS_PDF_DEPS = True
except ImportError:  # pragma: no cover
    HAS_PDF_DEPS = False


def _png_bytes(color: tuple[int, int, int], size: tuple[int, int] = (320, 180)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="PNG")
    return buf.getvalue()


class TestPowerPointPdfFirstRender(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.work = self.root / "work"
        self.ppt = self.root / "demo.pptx"
        self.ppt.write_bytes(b"pptx")

    def tearDown(self):
        self._tmp.cleanup()

    @unittest.skipUnless(HAS_PDF_DEPS, "缺少 pypdfium2 或 Pillow")
    def test_powerpoint_falls_back_to_pdf_when_slide_export_fails(self):
        """若 Slide.Export 抛 <unknown>.Export，立即自动降级走 PDF → 并行 PNG 并正常出图。"""
        exports_called: list[int] = []
        pdf_calls: list[tuple[str, int]] = []

        class _Slides:
            Count = 2

            def __call__(self, i):
                exports_called.append(i)
                raise RuntimeError("<unknown>.Export")

        class _Prs:
            Slides = _Slides()
            closed = False

            def ExportAsFixedFormat(self, path, fmt):
                pdf_calls.append(("fixed", fmt))
                pdf = pypdfium2.PdfDocument.new()
                for _ in range(2):
                    pdf.new_page(960, 540)
                pdf.save(str(path))
                pdf.close()

            def Close(self):
                self.closed = True

        prs = _Prs()
        app = types.SimpleNamespace(Presentations=types.SimpleNamespace(Open=lambda *a, **k: prs))

        pngs = ta_ppt.render_slides_png(app, self.ppt, self.work / "png", width=1280, height=720)
        self.assertEqual([p.name for p in pngs], ["Slide001.png", "Slide002.png"])
        self.assertEqual(exports_called, [1], "第 1 页失败后即应立即降级，不重复尝试后续页")
        self.assertEqual(pdf_calls, [("fixed", ta_ppt.PP_FIXED_FORMAT_PDF)])
        self.assertTrue(prs.closed)
        with Image.open(pngs[0]) as im:
            self.assertEqual(im.size, (1280, 720))

    @unittest.skipUnless(HAS_PDF_DEPS, "缺少 pypdfium2 或 Pillow")
    def test_powerpoint_prefers_fast_direct_slide_export_with_aspect_ratio(self):
        """PowerPoint 正常时优先走直出 Slide.Export（快 4 倍、不绕 PDF），并保持 16:9 比例。"""
        exports: list[tuple[str, int, int]] = []
        pdf_called = False

        class _Slides:
            Count = 2

            def __call__(self, i):
                def export(path, fmt, w, h):
                    exports.append((Path(path).name, w, h))
                    Path(path).write_bytes(_png_bytes((20, 30, 40), (w, h)))

                return types.SimpleNamespace(Export=export)

        class _Prs:
            Slides = _Slides()
            PageSetup = types.SimpleNamespace(SlideWidth=960.0, SlideHeight=540.0)
            closed = False

            def ExportAsFixedFormat(self, path, fmt):
                nonlocal pdf_called
                pdf_called = True

            def SaveAs(self, path, fmt):
                nonlocal pdf_called
                pdf_called = True

            def Close(self):
                self.closed = True

        prs = _Prs()
        app = types.SimpleNamespace(Presentations=types.SimpleNamespace(Open=lambda *a, **k: prs))

        pngs = ta_ppt.render_slides_png(app, self.ppt, self.work / "png", width=1920, height=1440)
        self.assertEqual([p.name for p in pngs], ["Slide001.png", "Slide002.png"])
        self.assertEqual(exports[0], ("Slide001.png", 1920, 1080))
        self.assertFalse(pdf_called, "直出成功时不应额外导出 PDF")
        self.assertTrue(prs.closed)


class TestImportImagesAndImageZip(unittest.TestCase):
    def setUp(self):
        import server as srv
        from lectio import paths

        self._tmp = tempfile.TemporaryDirectory()
        root = Path(self._tmp.name)
        self.out_dir = root / "output"
        self.work_dir = root / ".work"
        self.import_dir = root / "data" / "imported"

        self._patches = [
            mock.patch.object(paths, "DEFAULT_OUT_DIR", self.out_dir),
            mock.patch.object(paths, "DEFAULT_WORK_DIR", self.work_dir),
            mock.patch.object(srv, "IMPORT_DIR", self.import_dir),
        ]
        for p in self._patches:
            p.start()
        self.client = srv.app.test_client()

    def tearDown(self):
        for p in self._patches:
            p.stop()
        self._tmp.cleanup()

    @unittest.skipUnless(HAS_PDF_DEPS, "缺少 Pillow / pypdfium2")
    def test_import_images_natural_order_and_prebuilt_cache(self):
        """直接上传多张图片：按自然顺序排序（Slide2 在 Slide10 前），自动打包成 .pdf 且立即可看图。"""
        data = {
            "chapterName": "雷锋精神",
            "files": [
                (io.BytesIO(_png_bytes((255, 0, 0))), "Slide10.png"),
                (io.BytesIO(_png_bytes((0, 255, 0))), "Slide2.png"),
                (io.BytesIO(_png_bytes((0, 0, 255))), "Slide1.png"),
            ],
        }
        resp = self.client.post("/api/import/images", data=data, content_type="multipart/form-data")
        self.assertEqual(resp.status_code, 201, resp.get_data(as_text=True))
        body = resp.get_json()
        self.assertEqual(body["name"], "雷锋精神.pdf")
        pdf_path = Path(body["path"])
        self.assertTrue(pdf_path.is_file())

        # 预填 PNG 缓存并按自然序排列：1=蓝, 2=绿, 3=红
        from lectio import paths

        work = paths.default_work_dir(pdf_path)
        cached = ta_ppt.cached_render(work)
        self.assertEqual(len(cached), 3)
        colors = [Image.open(p).getpixel((10, 10)) for p in cached]
        self.assertEqual(colors, [(0, 0, 255), (0, 255, 0), (255, 0, 0)])

        # pages.json 已经带上图片，无需再调用 Office
        pages_json = self.out_dir / "雷锋精神" / "pages.json"
        self.assertTrue(pages_json.is_file())

    @unittest.skipUnless(HAS_PDF_DEPS, "缺少 Pillow / pypdfium2")
    def test_import_image_zip_packs_into_pdf(self):
        """只装着图片的 .zip 也能直接导入并打包为免 Office 课件。"""
        zbuf = io.BytesIO()
        with zipfile.ZipFile(zbuf, "w") as zf:
            zf.writestr("page_2.png", _png_bytes((0, 200, 0)))
            zf.writestr("page_1.png", _png_bytes((200, 0, 0)))
        zbuf.seek(0)
        resp = self.client.post(
            "/api/import",
            data={"file": (zbuf, "图片演示.zip")},
            content_type="multipart/form-data",
        )
        self.assertEqual(resp.status_code, 201, resp.get_data(as_text=True))
        body = resp.get_json()
        self.assertEqual(len(body["files"]), 1)
        self.assertTrue(body["files"][0]["name"].endswith(".pdf"))

    @unittest.skipUnless(HAS_PDF_DEPS, "缺少 Pillow / pypdfium2")
    def test_import_local_images_and_single_local_image(self):
        """桌面端拖入多张本地图片或单张本地图片时，自动按自然顺序打包成免 Office PDF。"""
        src_dir = Path(self._tmp.name) / "drop"
        src_dir.mkdir(parents=True, exist_ok=True)
        p10 = src_dir / "讲义10.png"
        p2 = src_dir / "讲义2.png"
        p1 = src_dir / "讲义1.png"
        p10.write_bytes(_png_bytes((255, 0, 0)))
        p2.write_bytes(_png_bytes((0, 255, 0)))
        p1.write_bytes(_png_bytes((0, 0, 255)))

        resp = self.client.post(
            "/api/import/local-images",
            json={"paths": [str(p10), str(p2), str(p1)]},
        )
        self.assertEqual(resp.status_code, 201, resp.get_data(as_text=True))
        body = resp.get_json()
        self.assertEqual(body["name"], "讲义.pdf")
        from lectio import paths

        cached = ta_ppt.cached_render(paths.default_work_dir(Path(body["path"])))
        self.assertEqual(len(cached), 3)
        colors = [Image.open(p).getpixel((10, 10)) for p in cached]
        self.assertEqual(colors, [(0, 0, 255), (0, 255, 0), (255, 0, 0)])

        # 单张图片走 /api/import/local 也直接打包
        single = src_dir / "封面图.png"
        single.write_bytes(_png_bytes((12, 34, 56)))
        resp2 = self.client.post("/api/import/local", json={"path": str(single)})
        self.assertEqual(resp2.status_code, 201, resp2.get_data(as_text=True))
        self.assertEqual(resp2.get_json()["name"], "封面图.pdf")


if __name__ == "__main__":
    unittest.main(verbosity=2)
