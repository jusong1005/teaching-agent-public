"""图文混排的页：字够多、页上有内容图，也走读图。不联网、不花钱、不启动 Office。

    python -m unittest discover -s backend/tests -t backend/tests -p "test_figures.py"

覆盖：从 .pptx 里认内容图（去模板图、图标、整页背景）、预检产物带上标记、分流、
图文混排页的提示词、质检只对字少的读图页放过「编造」、旧缓存里按纯文字生成过的图文页下次重做。
"""
from __future__ import annotations

import importlib.util
import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path

_BACKEND = Path(__file__).resolve().parent.parent
for _path in (_BACKEND / "src", _BACKEND, Path(__file__).resolve().parent):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from lectio import io as ta_io  # noqa: E402
from lectio import ppt as ta_ppt  # noqa: E402
from lectio import prompts, quality  # noqa: E402
from lectio.cache import Cache  # noqa: E402
from lectio.config import VISION_REQUIRED_CHARS, RunConfig, needs_vision  # noqa: E402
from lectio.models import Slide  # noqa: E402
from lectio.pipeline import stage1_notes, summarize  # noqa: E402

from test_pipeline_integration import FakeClient, write_dummy_png  # noqa: E402

try:
    from pptx import Presentation
    from pptx.chart.data import CategoryChartData
    from pptx.enum.chart import XL_CHART_TYPE
    from pptx.util import Inches

    HAS_PPTX = True
except ImportError:  # pragma: no cover
    HAS_PPTX = False

_spec = importlib.util.spec_from_file_location("ta_cli_for_figure_tests", _BACKEND / "cli.py")
assert _spec and _spec.loader
cli = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cli)

LONG = "字" * (VISION_REQUIRED_CHARS + 20)


def png_bytes(color: tuple[int, int, int]) -> bytes:
    """一张小 PNG；颜色不同，图片内容（哈希）就不同。"""
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (8, 8), color).save(buf, "PNG")
    return buf.getvalue()


def make_deck(path: Path) -> Path:
    """5 页（默认 10×7.5 英寸，整页 75 平方英寸）：

    1. 只有模板图 + 三个小图标 + 整页背景 → 没有内容图
    2. 两张小照片（各 2%）→ 张数够
    3. 一张大图（16%）→ 面积够（单张图要 15% 以上）
    4. 一张中图（5%），文字说「如图」→ 文字指着图
    5. 一张中图（5%），文字没提图 → 不算
    每页都有同一张模板图（5%）。最后一页再加一张图表的版本见 `make_chart_deck`。
    """
    prs = Presentation()
    template = io.BytesIO(png_bytes((10, 10, 10)))
    texts = [LONG, LONG, LONG, "创作流程如图" + LONG, LONG]
    for i, text in enumerate(texts):
        slide = prs.slides.add_slide(prs.slide_layouts[6])
        slide.shapes.add_textbox(Inches(1), Inches(1), Inches(6), Inches(1)).text_frame.text = text
        template.seek(0)
        slide.shapes.add_picture(template, 0, 0, Inches(2.5), Inches(1.5))          # 5%，每页都有
        def pic(color, w, h):
            slide.shapes.add_picture(io.BytesIO(png_bytes(color)), Inches(1), Inches(3), Inches(w), Inches(h))
        if i == 0:
            for k in range(3):
                pic((200, 0, k * 40), 0.5, 0.45)                                     # 0.3%：图标
            pic((0, 0, 200), 10, 7.2)                                                # 96%：整页背景
        elif i == 1:
            pic((0, 200, 0), 1.5, 1)
            pic((0, 150, 0), 1.5, 1)                                                 # 两张 2%
        elif i == 2:
            pic((150, 150, 0), 3.5, 3.5)                                             # 16%
        elif i == 3:
            pic((0, 150, 150), 2.5, 1.5)                                             # 5% + 「如图」
        else:
            pic((150, 0, 150), 2.5, 1.5)                                             # 5%，没提图
    prs.save(str(path))
    return path


def make_chart_deck(path: Path) -> Path:
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    slide.shapes.add_textbox(Inches(1), Inches(1), Inches(6), Inches(1)).text_frame.text = LONG
    data = CategoryChartData()
    data.categories = ["一季度", "二季度"]
    data.add_series("成本", (1.0, 2.0))
    slide.shapes.add_chart(XL_CHART_TYPE.COLUMN_CLUSTERED, Inches(1), Inches(3), Inches(4), Inches(3), data)
    prs.save(str(path))
    return path


class TempCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()


@unittest.skipUnless(HAS_PPTX, "没装 python-pptx")
class TestDetectFigures(TempCase):
    def setUp(self):
        super().setUp()
        try:
            import PIL  # noqa: F401
        except ImportError:  # pragma: no cover
            self.skipTest("没装 Pillow")
        self.deck = make_deck(self.root / "课件.pptx")
        self.texts = ta_ppt.extract_text_via_pptx(self.deck)

    def test_stats_drop_template_icons_and_background(self):
        stats = ta_ppt.figure_stats(self.deck)
        self.assertEqual([s["pictures"] for s in stats], [0, 2, 1, 1, 1])
        self.assertAlmostEqual(stats[1]["area"], 0.04, places=3)
        self.assertAlmostEqual(stats[2]["area"], 0.1633, places=3)

    def test_detect(self):
        self.assertEqual(ta_ppt.detect_figures(self.deck, self.texts), [False, True, True, True, False])

    def test_chart_counts(self):
        deck = make_chart_deck(self.root / "图表.pptx")
        self.assertEqual(ta_ppt.figure_stats(deck)[0]["objects"], 1)
        self.assertEqual(ta_ppt.detect_figures(deck, [LONG]), [True])

    def test_falls_back_to_no_figures(self):
        self.assertEqual(ta_ppt.detect_figures(None, ["a", "b"]), [False, False])
        self.assertEqual(ta_ppt.detect_figures(self.deck, ["只给一页"]), [False])     # 页数对不上
        broken = self.root / "坏的.pptx"
        broken.write_bytes(b"not a zip")
        with redirect_stderr(io.StringIO()):
            self.assertEqual(ta_ppt.detect_figures(broken, ["a"]), [False])

    def test_has_figure_rules(self):
        self.assertFalse(ta_ppt.has_figure(None))
        self.assertFalse(ta_ppt.has_figure({"pictures": 0, "area": 0, "objects": 0}, "如图"))
        self.assertTrue(ta_ppt.has_figure({"pictures": 0, "area": 0, "objects": 1}))
        self.assertTrue(ta_ppt.has_figure({"pictures": 1, "area": 0.05, "objects": 0}, "结构见下图"))
        self.assertFalse(ta_ppt.has_figure({"pictures": 1, "area": 0.08, "objects": 0}, "教材封面"))
        # 第 1 章第 4 页的跨栏卡通占 11.5%：单张、文字没提图，不算
        self.assertFalse(ta_ppt.has_figure({"pictures": 1, "area": 0.115, "objects": 0}, "媒体是承载信息的载体"))
        self.assertTrue(ta_ppt.has_figure({"pictures": 1, "area": 0.28, "objects": 0}, "网页首页展示 KPI"))

    def test_pptx_for(self):
        self.assertEqual(ta_ppt.pptx_for(self.deck, self.root), self.deck)
        old = self.root / "第1章.ppt"
        self.assertIsNone(ta_ppt.pptx_for(old, self.root))
        converted = self.root / "pptx" / "第1章.pptx"
        converted.parent.mkdir()
        converted.write_bytes(b"x")
        self.assertEqual(ta_ppt.pptx_for(old, self.root), converted)

    def test_preflight_marks_pages(self):
        """预检（只读文字，不渲染）就把图文混排的页标出来：pages.json 和 文字层.md。"""
        slides, title = ta_io.slides_from_ppt(self.deck, self.root / "work", render=False)
        self.assertEqual([s.has_figure for s in slides], [False, True, True, True, False])
        out = self.root / "output" / title
        ta_io.write_text_only(slides, title, out)
        pages = json.loads((out / "pages.json").read_text(encoding="utf-8"))["pages"]
        self.assertEqual([p["hasFigure"] for p in pages], [False, True, True, True, False])
        self.assertEqual([p["needsVision"] for p in pages], [False, True, True, True, False])
        md = (out / "文字层.md").read_text(encoding="utf-8")
        self.assertIn("## 第 2 页 【图文混排·需视觉模型】", md)
        self.assertIn("## 第 5 页 \n", md)


class TestRouting(TempCase):
    def test_needs_vision(self):
        self.assertTrue(needs_vision(VISION_REQUIRED_CHARS - 1))
        self.assertFalse(needs_vision(VISION_REQUIRED_CHARS))
        self.assertTrue(needs_vision(500, has_figure=True))

    def test_vision_decision_with_figure(self):
        self.assertTrue(RunConfig().vision_decision(LONG, has_figure=True))
        self.assertFalse(RunConfig().vision_decision(LONG))
        self.assertFalse(RunConfig(skip_vision=True).vision_decision(LONG, has_figure=True))

    def test_summarize(self):
        slides = [Slide(index=1, raw_text=LONG, has_figure=True), Slide(index=2, raw_text="短"),
                  Slide(index=3, raw_text=LONG), Slide(index=4, raw_text="短", has_figure=True)]
        self.assertEqual(summarize(slides), {"total": 4, "need_vision": 3, "with_figure": 1, "text_only": 1})

    def test_figure_page_reads_image_with_figure_block(self):
        class Recorder(FakeClient):
            def __init__(self):
                super().__init__()
                self.vision_prompts: list[str] = []

            def chat_with_image(self, model, prompt, image_bytes, **kw):
                self.vision_prompts.append(prompt)
                return super().chat_with_image(model, prompt, image_bytes, **kw)

        slides = [
            Slide(index=1, raw_text=LONG, has_figure=True),       # 图文混排
            Slide(index=2, raw_text="比较"),                       # 字少
            Slide(index=3, raw_text=LONG),                         # 纯文字
        ]
        for s in slides:
            s.image_path = str(write_dummy_png(self.root / f"Slide{s.index:03d}.png"))
        client = Recorder()
        stage1_notes(slides, client, RunConfig(workers=1), cache=None, verbose=False)
        self.assertEqual([s.used_vision for s in slides], [True, True, False])
        self.assertEqual(len(client.vision_prompts), 2)
        figure_prompt, scarce_prompt = sorted(client.vision_prompts, key=len, reverse=True)
        self.assertIn("这一页字多，页上也有图", figure_prompt)
        self.assertIn(LONG, figure_prompt)                              # 文字层照样带上
        self.assertNotIn("这一页字多，页上也有图", scarce_prompt)
        self.assertIn("figure_block", prompts.STAGE_PROMPTS["stage1_notes"])


class TestQualityWithImage(TempCase):
    """所有读图页（含字少读图页与图文混排页）在渲染图存在时质检都带上图片；纯文字页或无图时只看文字。"""

    class Client:
        def __init__(self):
            self.calls: list[tuple[str, str]] = []

        def chat_text(self, model, prompt, **kw):
            self.calls.append(("text", prompt))
            return "无"

        def chat_with_image(self, model, prompt, image_bytes, **kw):
            self.calls.append(("image", prompt))
            return "不一致 | 内置三G内存 | 运行4G 内存32G"

    def slide(self, **kw):
        image = write_dummy_png(self.root / "Slide020.png")
        base = dict(index=20, raw_text=LONG, note="讲义", has_figure=True, used_vision=True, image_path=str(image))
        base.update(kw)
        return Slide(**base)

    def test_figure_page_checks_against_image(self):
        client = self.Client()
        issues = quality.check_page(client, RunConfig(), self.slide())
        self.assertEqual([k for k, _ in client.calls], ["image"])
        self.assertIn("这一页还有图", client.calls[0][1])
        self.assertEqual([(i.kind, i.page) for i in issues], [("不一致", 20)])

    def test_scarce_vision_page_also_checks_against_image(self):
        for kw in ({"raw_text": "比较", "has_figure": False}, {"has_figure": False}):
            client = self.Client()
            quality.check_page(client, RunConfig(), self.slide(**kw))
            self.assertEqual([k for k, _ in client.calls], ["image"], kw)
            self.assertIn("这一页还有图", client.calls[0][1])

    def test_other_pages_check_text_only(self):
        for kw in ({"used_vision": False}, {"image_path": ""},
                   {"image_path": str(self.root / "没有这张图.png")}):
            client = self.Client()
            quality.check_page(client, RunConfig(), self.slide(**kw))
            self.assertEqual([k for k, _ in client.calls], ["text"], kw)
            self.assertNotIn("这一页还有图", client.calls[0][1])

    def test_prompt_version(self):
        self.assertIn("quality_figure_block", prompts.STAGE_PROMPTS["quality_check"])


class TestQualityFilter(TempCase):
    def run_filter(self, slide):
        kept, dropped = quality.filter_issues(slide, [
            quality.Issue(page=1, kind="编造", note_excerpt="机械硬盘容量大、成本低。", source_excerpt="")])
        return len(kept), dropped

    def test_scarce_vision_page_without_image_is_not_judged(self):
        slide = Slide(index=1, raw_text="比较", used_vision=True, note="机械硬盘容量大、成本低。")
        self.assertEqual(self.run_filter(slide), (0, {quality.DROP_VISION: 1}))

    def test_scarce_vision_page_with_image_keeps_fabrication_check(self):
        image = write_dummy_png(self.root / "Slide001.png")
        slide = Slide(index=1, raw_text="比较", used_vision=True, image_path=str(image),
                      note="机械硬盘容量大、成本低。")
        self.assertEqual(self.run_filter(slide), (1, {}))

    def test_figure_page_keeps_fabrication_check(self):
        slide = Slide(index=1, raw_text=LONG, has_figure=True, used_vision=True, note="机械硬盘容量大、成本低。")
        self.assertEqual(self.run_filter(slide), (1, {}))


class TestRedoOldFigurePages(TempCase):
    """以前按纯文字生成过讲义的图文页，这次只重做它们。"""

    def setUp(self):
        super().setUp()
        self.cache = Cache(self.root, title="课")
        self.slides = []
        for i, (text, figure, vision) in enumerate([
                (LONG, True, False),     # 1：图文页，当时没读图 → 重做
                (LONG, True, True),      # 2：图文页，已经读过图
                ("比较", True, True),    # 3：字少，本来就读图
                (LONG, False, False),    # 4：纯文字
                (LONG, True, False),     # 5：图文页，但缓存里没有初稿（还没生成过）
        ], start=1):
            s = Slide(index=i, raw_text=text, image_path=f"Slide{i:03d}.png", has_figure=figure,
                      note="初稿" if i != 5 else "", used_vision=vision)
            self.cache.put_page(s)
            self.slides.append(s)

    def test_pages(self):
        self.assertEqual(cli.figure_pages_to_redo(self.slides, self.cache, RunConfig()), {1})

    def test_only_selected_pages(self):
        self.assertEqual(cli.figure_pages_to_redo(self.slides, self.cache, RunConfig(), only_pages={4}), set())
        self.assertEqual(cli.figure_pages_to_redo(self.slides, self.cache, RunConfig(), only_pages={1}), {1})

    def test_skip_vision_or_no_image(self):
        self.assertEqual(cli.figure_pages_to_redo(self.slides, self.cache, RunConfig(skip_vision=True)), set())
        self.slides[0].image_path = ""
        self.assertEqual(cli.figure_pages_to_redo(self.slides, self.cache, RunConfig()), set())


if __name__ == "__main__":
    unittest.main()
