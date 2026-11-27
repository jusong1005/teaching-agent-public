"""PDF 课件直接导入与免 Office 渲染/文字层抽取测试。"""

from __future__ import annotations

import io
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_BACKEND = Path(__file__).resolve().parent.parent
for _p in (_BACKEND / "src", _BACKEND, Path(__file__).resolve().parent):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from lectio import paths, ppt  # noqa: E402
import jobs  # noqa: E402

try:
    from test_server import HAS_FLASK, ServerTestCase, server
except ImportError:  # pragma: no cover
    HAS_FLASK = False
    ServerTestCase = unittest.TestCase  # type: ignore[misc,assignment]


def _make_minimal_pdf(text_lines: list[str]) -> bytes:
    """纯 Python 构造一个合法的多页 PDF（每页含一段 ASCII 文本，可被 pypdfium2 渲染和抽字）。"""
    objects: list[bytes] = []

    def add_obj(body: bytes) -> int:
        objects.append(body)
        return len(objects)

    # 1: Catalog, 2: Pages placeholder, 3: Font
    add_obj(b"<< /Type /Catalog /Pages 2 0 R >>")
    add_obj(b"")  # placeholder
    add_obj(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")

    page_ids: list[int] = []
    for text in text_lines:
        escaped = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        stream = f"BT /F1 18 Tf 40 200 Td ({escaped}) Tj ET".encode("latin-1")
        content_id = add_obj(
            f"<< /Length {len(stream)} >>\nstream\n".encode("latin-1") + stream + b"\nendstream"
        )
        page_id = add_obj(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 640 360] "
            f"/Resources << /Font << /F1 3 0 R >> >> /Contents {content_id} 0 R >>".encode("latin-1")
        )
        page_ids.append(page_id)

    kids = " ".join(f"{pid} 0 R" for pid in page_ids)
    objects[1] = f"<< /Type /Pages /Kids [{kids}] /Count {len(page_ids)} >>".encode("latin-1")

    buf = io.BytesIO()
    buf.write(b"%PDF-1.4\n")
    offsets = [0]
    for idx, body in enumerate(objects, 1):
        offsets.append(buf.tell())
        buf.write(f"{idx} 0 obj\n".encode("latin-1"))
        buf.write(body)
        buf.write(b"\nendobj\n")
    xref_pos = buf.tell()
    buf.write(f"xref\n0 {len(objects) + 1}\n".encode("latin-1"))
    buf.write(b"0000000000 65535 f \n")
    for off in offsets[1:]:
        buf.write(f"{off:010d} 00000 n \n".encode("latin-1"))
    buf.write(
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode("latin-1")
    )
    return buf.getvalue()


class TestPdfDirectImport(unittest.TestCase):
    def test_default_work_dir_and_jobs_support_pdf(self):
        self.assertEqual(paths.default_work_dir("第1章_讲义.pdf").name, "第1章_讲义")
        self.assertEqual(jobs.course_of_file("C:/slides/lecture01.pdf"), "lecture01")

    @unittest.skipUnless(ppt.has_pypdfium2() and ppt.has_pillow(), "需要 pypdfium2 与 Pillow")
    def test_pdf_preflight_and_render_bypass_office(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pdf_file = root / "chapter01.pdf"
            pdf_file.write_bytes(_make_minimal_pdf(["Chapter 1 Overview", "Section 1.1 Signals"]))
            work_dir = root / "work"

            self.assertTrue(ppt.text_only_supported(pdf_file))

            # 即使没有 Office / WPS / LibreOffice 也能正常抽取文字与渲染图片
            with mock.patch.object(ppt, "available_renderers", return_value=[]):
                pngs_pre, texts_pre = ppt.read_for_preflight(pdf_file, work_dir)
                self.assertEqual(pngs_pre, [])
                self.assertEqual(len(texts_pre), 2)
                self.assertIn("Chapter 1 Overview", texts_pre[0])
                self.assertIn("Section 1.1 Signals", texts_pre[1])

                pngs, texts = ppt.convert_and_render(pdf_file, work_dir)
                self.assertEqual(len(pngs), 2)
                self.assertTrue(all(p.is_file() and p.stat().st_size > 0 for p in pngs))
                self.assertEqual(len(texts), 2)
                self.assertEqual(ppt.rendered_by(work_dir), "pdfium")


@unittest.skipUnless(HAS_FLASK, "没装 Flask")
class TestPdfImportApi(ServerTestCase):
    def test_upload_pdf_and_queue_render_without_office(self):
        pdf_bytes = _make_minimal_pdf(["Slide One"])
        res = self.client.post(
            "/api/import",
            data={"file": (io.BytesIO(pdf_bytes), "演示讲义.pdf")},
            content_type="multipart/form-data",
        )
        self.assertEqual(res.status_code, 201, res.data)
        body = res.get_json()
        self.assertEqual(body["name"], "演示讲义.pdf")
        self.assertTrue(Path(body["path"]).is_file())

        # 无 Office 渲染引擎时，PDF 仍应被允许排队渲染
        with mock.patch.object(server, "_engines", return_value=([], None, "auto")), \
             mock.patch.object(server, "_queue_renders", return_value=1) as q_mock:
            r2 = self.client.post("/api/imported/render", json={"paths": [body["path"]]})
            self.assertEqual(r2.status_code, 200, r2.data)
            if ppt.has_pypdfium2() and ppt.has_pillow():
                self.assertEqual(r2.get_json()["queued"], 1)
                q_mock.assert_called_once()


if __name__ == "__main__":
    unittest.main()
