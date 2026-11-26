"""6 类 PPT 页面分类与分类专属提示词（阶段①讲义 + 阶段④口播）专项测试。

不联网、不花钱、不启动 Office。
覆盖：
1. 6 类（封面 / 大纲 / 目录 / 正文纯文字 / 正文纯图片 / 正文文字+图片）+ 小结致谢页的精准识别；
2. 大纲页与目录页的区分，以及大纲页在 `pacing.audit` 中的字数封顶；
3. 阶段①与阶段④的专属分类提示词注入、无图降级防呆、与公共前缀缓存布局；
4. 流水线 `stage1_notes` / `stage4_scripts` 端到端接线、手动覆写 `page_type`、与预检 `pages.json` 输出。
"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

_BACKEND = Path(__file__).resolve().parent.parent
for _path in (_BACKEND / "src", _BACKEND, Path(__file__).resolve().parent):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from lectio import io as ta_io  # noqa: E402
from lectio import pacing, pipeline, prompts  # noqa: E402
from lectio.config import VISION_REQUIRED_CHARS, RunConfig  # noqa: E402
from lectio.models import Slide  # noqa: E402
from test_pipeline_integration import FakeClient, write_dummy_png  # noqa: E402

LONG_BODY = (
    "数字图像由像素矩阵构成，采样决定空间分辨率，量化决定颜色深度。"
    "常见的位图格式包括 BMP、PNG 与 JPEG，各自在压缩比与保真度上存在明显取舍。"
)
assert len(LONG_BODY) >= VISION_REQUIRED_CHARS


def common_prefix(a: str, b: str) -> int:
    n = 0
    for x, y in zip(a, b):
        if x != y:
            break
        n += 1
    return n


class TestSixPageCategoryClassification(unittest.TestCase):
    def test_distinguishes_all_six_categories_and_ending(self):
        self.assertEqual(
            pacing.classify_page_category(1, 20, "第3章 数字图像基础\n主讲教师：王老师\n计算机学院"),
            "cover",
        )
        self.assertEqual(
            pacing.classify_page_category(
                2,
                20,
                "学习目标\n1. 掌握位图与矢量图的核心区别\n2. 理解 RGB 与 CMYK 色彩模型\n3. 了解常见图像格式",
            ),
            "outline",
        )
        self.assertEqual(
            pacing.classify_page_category(
                3,
                20,
                "目录\n• 3.1 图像基本概念\n• 3.2 色彩空间模型\n• 3.3 图像压缩编码",
            ),
            "toc",
        )
        self.assertEqual(
            pacing.classify_page_category(4, 20, "3.1 图像基本概念"),
            "toc",
        )
        self.assertEqual(
            pacing.classify_page_category(5, 20, LONG_BODY, has_figure=False),
            "body_text",
        )
        self.assertEqual(
            pacing.classify_page_category(6, 20, "系统架构对比", has_figure=False),
            "body_image",
        )
        self.assertEqual(
            pacing.classify_page_category(7, 20, LONG_BODY, has_figure=True),
            "body_mixed",
        )
        self.assertEqual(
            pacing.classify_page_category(20, 20, "谢谢观看！"),
            "ending",
        )

    def test_outline_variants_and_toc_priority(self):
        # 知识框架 / 重难点 / 目标动词条列应识别为大纲页
        self.assertEqual(
            pacing.classify_page_category(2, 18, "本章知识框架\n核心概念、编码原理与工程应用", has_figure=True),
            "outline",
        )
        self.assertEqual(
            pacing.classify_page_category(2, 18, "教学重点：采样定理与量化误差\n教学难点：频谱混叠原因"),
            "outline",
        )
        self.assertEqual(
            pacing.classify_page_category(2, 18, "1. 熟练掌握二分查找思想\n2. 理解时间复杂度推导过程"),
            "outline",
        )
        # 明确标明「目录」时仍归目录页，不被误判成大纲页
        self.assertEqual(
            pacing.classify_page_category(2, 18, "目录\n1. 掌握基础概念\n2. 理解核心原理"),
            "toc",
        )

    def test_outline_page_budget_is_capped_in_pacing_audit(self):
        slides = [
            Slide(index=1, raw_text="第1章 绪论\n主讲人：李老师", note="进入绪论学习。" * 20),
            Slide(
                index=2,
                raw_text="学习目标\n1. 掌握基本概念\n2. 理解核心框架",
                note="本阶段重点掌握基本概念并理解核心框架。" * 15,
            ),
            Slide(index=3, raw_text="1.1 概述\n" + LONG_BODY, note="正文讲解内容。" * 40),
        ]
        report = pacing.audit(slides, section_minutes=10.0, chars_per_min=244.0, level=2, chapter_minutes=90.0)
        by_page = {p.page: p.budget for p in report.pages}
        self.assertLessEqual(by_page[1], pacing.PAGE_KIND_MAX_CHARS["cover"])
        self.assertLessEqual(by_page[2], pacing.PAGE_KIND_MAX_CHARS["outline"])
        self.assertGreater(by_page[3], pacing.PAGE_KIND_MAX_CHARS["outline"])


class TestCategoryPromptsAndPrefixCache(unittest.TestCase):
    def test_stage1_all_categories_have_distinct_targeted_blocks(self):
        expected_markers = {
            "cover": "【当前页面类型：封面页】",
            "outline": "【当前页面类型：大纲页】",
            "toc": "【当前页面类型：目录页】",
            "body_text": "【当前页面类型：正文纯文字页】",
            "body_image": "【当前页面类型：正文纯图片页】",
            "body_mixed": "【当前页面类型：正文文字+图片页｜这一页字多，页上也有图】",
            "ending": "【当前页面类型：小结/致谢页】",
        }
        for page_type, marker in expected_markers.items():
            use_vision = page_type in ("body_image", "body_mixed")
            p = prompts.build_slide_prompt(LONG_BODY, page_type=page_type, use_vision=use_vision)
            self.assertIn(marker, p, page_type)
            # 分类策略块必须位于原文之前，避免破坏前缀缓存
            self.assertLess(p.index(marker), p.index("【本页文字层原文】"), page_type)

    def test_stage1_text_only_fallback_for_image_and_mixed_pages(self):
        # 跳过视觉模型或无渲染图时，绝不能要求纯文本模型去读图
        p_img = prompts.build_slide_prompt("架构示意", page_type="body_image", use_vision=False)
        self.assertIn("当前未附图片", p_img)
        self.assertNotIn("现提供课程PPT图片", p_img)
        self.assertNotIn("请仔细读图", p_img)

        p_mix = prompts.build_slide_prompt(LONG_BODY, page_type="body_mixed", use_vision=False)
        self.assertIn("【当前页面类型：正文纯文字页】", p_mix)
        self.assertNotIn("这一页字多，页上也有图", p_mix)
        self.assertNotIn("现提供课程PPT图片", p_mix)

    def test_stage4_all_categories_and_prefix_cache_layout(self):
        expected_markers = {
            "cover": "【本页类型专项要求：封面页】",
            "outline": "【本页类型专项要求：大纲页】",
            "toc": "【本页类型专项要求：目录页】",
            "body_text": "【本页类型专项要求：正文纯文字页】",
            "body_image": "【本页类型专项要求：正文纯图片页】",
            "body_mixed": "【本页类型专项要求：正文文字+图片页】",
            "ending": "【本页类型专项要求：小结/致谢页】",
        }
        built: dict[str, str] = {}
        for page_type, marker in expected_markers.items():
            p = prompts.build_script_prompt(
                note="讲义正文内容",
                raw_text="原文内容",
                section="1.1",
                page=3,
                char_budget=240,
                style_hint="语气亲切自然",
                page_type=page_type,
            )
            built[page_type] = p
            self.assertIn(marker, p, page_type)
            self.assertLess(p.index("语气亲切自然"), p.index("只输出讲稿正文"))
            self.assertLess(p.index("只输出讲稿正文"), p.index(marker))
            self.assertLess(p.index(marker), p.index("【本节】"))

        # 不同分类之间仍然共享完整的公共规则前缀（> 900 字）
        shared_cross = common_prefix(built["cover"], built["body_text"])
        self.assertGreater(shared_cross, 900)
        self.assertIn("只输出讲稿正文", built["cover"][:shared_cross])

        # 同一分类的两页连分类专属策略块也一并落入公共前缀
        same_a = prompts.build_script_prompt("讲义一", "原文一", section="1.1", page=4, char_budget=200, page_type="body_mixed")
        same_b = prompts.build_script_prompt("讲义二", "原文二", section="2.2", page=9, char_budget=500, page_type="body_mixed")
        shared_same = common_prefix(same_a, same_b)
        self.assertIn("【本页类型专项要求：正文文字+图片页】", same_a[:shared_same])

    def test_stage1_prefix_cache_across_and_within_categories(self):
        same_a = prompts.build_slide_prompt("第一页原文" * 20, page_type="body_text", use_vision=False)
        same_b = prompts.build_slide_prompt("第二页原文" * 20, page_type="body_text", use_vision=False)
        shared_same = common_prefix(same_a, same_b)
        self.assertGreater(shared_same, 800)
        self.assertIn("【当前页面类型：正文纯文字页】", same_a[:shared_same])

        cross_a = prompts.build_slide_prompt("封面", page_type="cover", use_vision=True)
        cross_b = prompts.build_slide_prompt(LONG_BODY, page_type="body_mixed", use_vision=True)
        self.assertGreater(common_prefix(cross_a, cross_b), 600)

    def test_spoken_naturalness_guidelines_and_guardrails(self):
        # 主口播提示词包含书面改口语原则、声腔对照示例且不引入违规断言词
        self.assertIn("写给耳朵听", prompts.PROMPT_NOTE_TO_SCRIPT)
        self.assertIn("拆长定语、去名词化", prompts.PROMPT_NOTE_TO_SCRIPT)
        self.assertIn("声音与语感对照示例", prompts.PROMPT_NOTE_TO_SCRIPT)
        self.assertNotIn("为什么重要", prompts.PROMPT_NOTE_TO_SCRIPT)
        # 压缩与自检护栏保护真人口语呼吸感与自然引导，且不再引导输出 [停顿]
        self.assertIn("口语呼吸感", prompts.PROMPT_SCRIPT_COMPRESS)
        self.assertIn("自然课堂口语引导或简短设问", prompts.PROMPT_SCRIPT_CHECK)
        self.assertIn("严禁输出「[停顿]」", prompts.PROMPT_NOTE_TO_SCRIPT)
        self.assertNotIn("{pause_mark}", prompts.PROMPT_NOTE_TO_SCRIPT)
        self.assertNotIn("{pause_mark}", prompts.PROMPT_SCRIPT_COMPRESS)
        self.assertNotIn("{pause_mark}", prompts.PROMPT_SCRIPT_EXPAND)
        self.assertNotIn("{pause_mark}", prompts.PROMPT_TERM_NORMALIZE)


class TestCategoryPromptsInPipelineAndPreflight(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

    def test_pipeline_dispatches_per_category_prompts_in_stage1_and_stage4(self):
        class CaptureClient(FakeClient):
            def __init__(self):
                super().__init__()
                self.stage1_prompts: list[tuple[str, str]] = []
                self.stage4_prompts: list[str] = []

            def chat_text(self, model, prompt, **kw):
                if "口播讲稿" in prompt and "压缩到" not in prompt and "讲得太短了" not in prompt:
                    self.stage4_prompts.append(prompt)
                elif all(k not in prompt for k in ("主题提取智能体", "衔接优化", "教学督导", "压缩到", "讲得太短了", "口播讲稿")):
                    self.stage1_prompts.append(("text", prompt))
                return super().chat_text(model, prompt, **kw)

            def chat_with_image(self, model, prompt, image_bytes, **kw):
                self.stage1_prompts.append(("vision", prompt))
                return super().chat_with_image(model, prompt, image_bytes, **kw)

        slides = [
            Slide(index=1, raw_text="第1章 数字媒体基础\n主讲教师：陈老师"),
            Slide(index=2, raw_text="学习目标\n1. 掌握基本定义\n2. 理解分类方法\n3. 了解应用场景"),
            Slide(index=3, raw_text="目录\n• 1.1 基本定义\n• 1.2 分类方法"),
            Slide(index=4, raw_text="1.1 基本定义\n" + LONG_BODY, has_figure=False),
            Slide(index=5, raw_text="流程图", has_figure=False),
            Slide(index=6, raw_text="1.2 分类方法\n" + LONG_BODY, has_figure=True),
            Slide(index=7, raw_text="谢谢观看"),
        ]
        for s in slides:
            s.image_path = str(write_dummy_png(self.root / f"Slide{s.index:03d}.png"))

        client = CaptureClient()
        cfg = RunConfig(workers=1, contract_retry=False, speech_normalize=False)
        pipeline.stage1_notes(slides, client, cfg, cache=None, verbose=False)
        pipeline.stage4_scripts(slides, client, cfg, cache=None, verbose=False)

        self.assertEqual(
            [s.page_type for s in slides],
            ["cover", "outline", "toc", "body_text", "body_image", "body_mixed", "ending"],
        )
        stage1_all = [p for _, p in client.stage1_prompts]
        self.assertEqual(len(stage1_all), 7)
        self.assertIn("【当前页面类型：封面页】", stage1_all[0])
        self.assertIn("【当前页面类型：大纲页】", stage1_all[1])
        self.assertIn("【当前页面类型：目录页】", stage1_all[2])
        self.assertIn("【当前页面类型：正文纯文字页】", stage1_all[3])
        self.assertIn("【当前页面类型：正文纯图片页】", stage1_all[4])
        self.assertIn("【当前页面类型：正文文字+图片页｜这一页字多，页上也有图】", stage1_all[5])
        self.assertIn("【当前页面类型：小结/致谢页】", stage1_all[6])

        self.assertEqual(len(client.stage4_prompts), 7)
        self.assertIn("【本页类型专项要求：封面页】", client.stage4_prompts[0])
        self.assertIn("【本页类型专项要求：大纲页】", client.stage4_prompts[1])
        self.assertIn("【本页类型专项要求：目录页】", client.stage4_prompts[2])
        self.assertIn("【本页类型专项要求：正文纯文字页】", client.stage4_prompts[3])
        self.assertIn("【本页类型专项要求：正文纯图片页】", client.stage4_prompts[4])
        self.assertIn("【本页类型专项要求：正文文字+图片页】", client.stage4_prompts[5])
        self.assertIn("【本页类型专项要求：小结/致谢页】", client.stage4_prompts[6])

    def test_manual_page_type_override_is_respected(self):
        seen: list[str] = []

        class Capture(FakeClient):
            def chat_text(self, model, prompt, **kw):
                seen.append(prompt)
                return super().chat_text(model, prompt, **kw)

        slide = Slide(index=1, raw_text=LONG_BODY, page_type="outline")
        pipeline.stage1_notes([slide], Capture(), RunConfig(workers=1, skip_vision=True), cache=None, verbose=False)
        self.assertEqual(slide.page_type, "outline")
        self.assertIn("【当前页面类型：大纲页】", seen[0])

    def test_preflight_pages_json_includes_page_type_and_label(self):
        slides = [
            Slide(index=1, raw_text="第1章 绪论\n主讲人：周老师"),
            Slide(index=2, raw_text="学习目标\n1. 掌握概念\n2. 理解流程"),
            Slide(index=3, raw_text=LONG_BODY, has_figure=True),
        ]
        out_path = ta_io.write_preflight_pages(slides, self.root / "out", title="第1章")
        data = json.loads(out_path.read_text(encoding="utf-8"))
        got = [(p["pageType"], p["pageTypeLabel"]) for p in data["pages"]]
        self.assertEqual(
            got,
            [("cover", "封面页"), ("outline", "大纲页"), ("body_mixed", "正文文字+图片页")],
        )


if __name__ == "__main__":
    unittest.main()
