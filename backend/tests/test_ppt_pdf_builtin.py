"""内置纯 Python「PPT / PPTX → PDF → 图片」通道单元测试。"""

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

from lectio import ppt as ta_ppt  # noqa: E402
from lectio import ppt_pdf  # noqa: E402


@unittest.skipUnless(
    ta_ppt.has_python_pptx() and ta_ppt.has_pypdfium2() and ta_ppt.has_pillow(),
    "需要 python-pptx、pypdfium2、Pillow",
)
class TestBuiltinPptPdfPipeline(unittest.TestCase):
    def test_pptx_converts_to_pdf_and_pngs_without_any_external_engine(self):
        from PIL import Image
        from pptx import Presentation
        from pptx.dml.color import RGBColor
        from pptx.util import Inches, Pt

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            deck = root / "第3章_数据结构.pptx"
            work = root / "work"

            prs = Presentation()
            prs.slide_width = Inches(13.333)
            prs.slide_height = Inches(7.5)

            # 第 1 页：标题 + 彩色矩形 + 内嵌位图
            s1 = prs.slides.add_slide(prs.slide_layouts[6])
            tb = s1.shapes.add_textbox(Inches(1), Inches(0.8), Inches(10), Inches(1.2))
            p = tb.text_frame.paragraphs[0]
            run = p.add_run()
            run.text = "3.1 Python 序列与列表推导式"
            run.font.size = Pt(34)
            run.font.bold = True
            run.font.color.rgb = RGBColor(190, 24, 24)

            img_buf = io.BytesIO()
            Image.new("RGB", (240, 140), (37, 99, 235)).save(img_buf, "PNG")
            img_buf.seek(0)
            s1.shapes.add_picture(img_buf, Inches(1.2), Inches(2.5), Inches(4.0), Inches(2.4))

            # 第 2 页：表格页
            s2 = prs.slides.add_slide(prs.slide_layouts[6])
            tbl_shape = s2.shapes.add_table(2, 2, Inches(1.0), Inches(1.5), Inches(8.0), Inches(2.0))
            tbl = tbl_shape.table
            tbl.cell(0, 0).text = "方法"
            tbl.cell(0, 1).text = "说明"
            tbl.cell(1, 0).text = "append(x)"
            tbl.cell(1, 1).text = "在列表末尾追加元素"

            prs.save(str(deck))

            # 模拟 macOS / 无 Office / 无 WPS / 无 LibreOffice 环境
            with mock.patch.object(ta_ppt, "powerpoint_version", return_value=None), \
                 mock.patch.object(ta_ppt, "wps_info", return_value=None), \
                 mock.patch.object(ta_ppt, "find_soffice", return_value=None):
                self.assertEqual(ta_ppt.available_renderers(), ["builtin"])
                pngs, texts = ta_ppt.convert_and_render(deck, work)

            self.assertEqual(len(pngs), 2)
            self.assertEqual(len(texts), 2)
            self.assertIn("3.1 Python 序列与列表推导式", texts[0])
            self.assertIn("append(x)", texts[1])
            self.assertTrue((work / "pdf" / "第3章_数据结构.pdf").is_file())
            self.assertEqual(ta_ppt.rendered_by(work), "builtin")
            with Image.open(pngs[0]) as im:
                self.assertEqual(im.size, (1920, 1080))

    def test_texts_to_pdf_fallback_matches_slide_count(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pdf_path = root / "ole.pdf"
            ppt_pdf.convert_texts_to_pdf(["第一章 概述\n基本概念", "1.1 发展历程\n第一阶段\n第二阶段"], pdf_path)
            self.assertTrue(pdf_path.is_file())
            pngs = ta_ppt.render_pdf_pages(pdf_path, root / "png")
            self.assertEqual(len(pngs), 2)


if __name__ == "__main__":
    unittest.main()
