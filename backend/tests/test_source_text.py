"""课件原文的「重新识别本页」（2026-11-19）。

编辑器「课件原文」页签的两种做法：
- 从课件文件提取：免 Office 重新读文字层，撤掉读图识别结果；
- 读图模型识别：把渲染图上的字转写出来，存进产物目录的 `原文识别.json`。

识别结果只换「原文」这一份依据：讲义、讲稿、质量检查的提示词用它，一页走不走读图仍只看文字层。
"""

from __future__ import annotations

import json
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

_BACKEND = Path(__file__).resolve().parent.parent
_SRC = _BACKEND / "src"
for _p in (_SRC, _BACKEND.parent):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from lectio import prompts, quality, source_text  # noqa: E402
from lectio.config import RunConfig  # noqa: E402
from lectio.models import Slide  # noqa: E402
from lectio.pipeline import stage1_notes  # noqa: E402

from test_figures import LONG, TempCase  # noqa: E402
from test_pipeline_integration import FakeClient, write_dummy_png  # noqa: E402

try:
    from test_server import HAS_FLASK, ServerTestCase, server
except ImportError:  # 没装 Flask
    HAS_FLASK = False
    ServerTestCase = unittest.TestCase  # type: ignore[misc,assignment]

try:
    from test_preflight_and_timeout import HAS_PPTX, make_pptx
except ImportError:
    HAS_PPTX = False


# ================================================================ 识别结果的存取


class TestStore(TempCase):
    def test_save_load_clear(self):
        self.assertEqual(source_text.load(self.root), {})
        self.assertEqual(source_text.text_of(self.root, 2), "")
        item = source_text.save(self.root, 2, "  图里的标题\n正文  ", "vl-fake")
        self.assertEqual(item["text"], "图里的标题\n正文")
        self.assertEqual(source_text.text_of(self.root, 2), "图里的标题\n正文")
        self.assertEqual(source_text.load(self.root)[2]["model"], "vl-fake")
        source_text.save(self.root, 2, "第二次", "vl-fake")          # 覆盖上一次的
        source_text.save(self.root, 5, "另一页")
        self.assertEqual(sorted(source_text.load(self.root)), [2, 5])
        self.assertEqual(source_text.text_of(self.root, 2), "第二次")

        self.assertTrue(source_text.clear(self.root, 2))
        self.assertFalse(source_text.clear(self.root, 2))            # 本来就没有
        self.assertEqual(sorted(source_text.load(self.root)), [5])
        source_text.clear(self.root, 5)
        self.assertFalse((self.root / source_text.FILE_NAME).exists())   # 一页都不剩就不留空文件

    def test_broken_file_is_empty(self):
        target = self.root / source_text.FILE_NAME
        for content in ("不是 JSON", "[]", '{"pages": {"x": {"text": "页码不是数"}, "3": {"text": "  "}}}'):
            target.write_text(content, encoding="utf-8")
            self.assertEqual(source_text.load(self.root), {}, content)

    def test_result_is_dropped_when_the_text_layer_changes(self):
        """识别结果记着当时的文字层。课件换过、这一页文字层变了，就不再用。"""
        source_text.save(self.root, 1, "识别出的字", raw_text="旧文字层")
        self.assertEqual(source_text.text_of(self.root, 1, "旧文字层"), "识别出的字")
        self.assertEqual(source_text.text_of(self.root, 1, " 旧文字层\n"), "识别出的字")   # 首尾空白不算变
        self.assertEqual(source_text.text_of(self.root, 1, "新文字层"), "")
        self.assertEqual(source_text.text_of(self.root, 1), "识别出的字")                 # 没给文字层就不比

    def test_apply_fills_slides_and_clears_stale_values(self):
        source_text.save(self.root, 1, "第一页识别结果", raw_text="")
        source_text.save(self.root, 2, "对着旧课件识别的", raw_text="旧")
        slides = [Slide(index=1, raw_text=""),
                  Slide(index=2, raw_text="新"),
                  Slide(index=3, raw_text="三", recognized_text="report.json 里带回来的旧结果")]
        self.assertEqual(source_text.apply(slides, self.root), 1)
        self.assertEqual([s.recognized_text for s in slides], ["第一页识别结果", "", ""])


class TestRecognize(TempCase):
    def test_clean(self):
        for reply, expected in (("无文字", ""), ("无文字。", ""), ("  \n ", ""), ("", ""),
                                ("标题  \n正文 \n", "标题\n正文"),
                                ("```\n标题\n正文\n```", "标题\n正文")):
            self.assertEqual(source_text.clean(reply), expected, repr(reply))

    def test_recognize_sends_the_image_with_the_transcription_prompt(self):
        seen: dict = {}

        class Client:
            def chat_with_image(self, model, prompt, image_bytes, **kw):
                seen.update(model=model, prompt=prompt, image=image_bytes, kw=kw)
                return "数字媒体技术\n1.1 基本概念\n"

        image = write_dummy_png(self.root / "Slide001.png")
        text = source_text.recognize(Client(), "vl-fake", image)
        self.assertEqual(text, "数字媒体技术\n1.1 基本概念")
        self.assertEqual(seen["model"], "vl-fake")
        self.assertEqual(seen["prompt"], prompts.PROMPT_SOURCE_RECOGNIZE)
        self.assertTrue(seen["image"])
        self.assertEqual(seen["kw"]["temperature"], 0.0)

    def test_prompt_is_registered_outside_the_generation_stages(self):
        self.assertIn(source_text.NO_TEXT, prompts.PROMPT_SOURCE_RECOGNIZE)
        # 改这条提示词不该让任何一页的讲义、讲稿缓存作废
        self.assertNotIn("source_recognize", [n for names in prompts.STAGE_PROMPTS.values() for n in names])


# ================================================================ 生成和质检用识别后的原文


class TestSlide(unittest.TestCase):
    def test_source_text_prefers_the_recognized_text(self):
        plain = Slide(index=1, raw_text="文字层")
        self.assertEqual((plain.source_text, plain.body), ("文字层", "文字层"))
        seen = Slide(index=1, raw_text="图", recognized_text=LONG)
        self.assertEqual(seen.source_text, LONG)
        self.assertEqual(seen.body, LONG)                    # 讲义没出来时兜底也用它
        self.assertEqual(seen.to_dict()["recognized_text"], LONG)

    def test_routing_still_follows_the_text_layer(self):
        """图片页识别出一大段字以后照样算「字少」：还得看图。"""
        seen = Slide(index=1, raw_text="图", recognized_text=LONG)
        self.assertTrue(seen.text_scarce)
        self.assertEqual(seen.text_len, 1)
        self.assertTrue(RunConfig().vision_decision(seen.raw_text, seen.has_figure))


class TestPipelineUsesRecognizedText(TempCase):
    def test_note_prompt_carries_the_recognized_text_and_still_reads_the_image(self):
        class Recorder(FakeClient):
            def __init__(self):
                super().__init__()
                self.vision_prompts: list[str] = []

            def chat_with_image(self, model, prompt, image_bytes, **kw):
                self.vision_prompts.append(prompt)
                return super().chat_with_image(model, prompt, image_bytes, **kw)

        slide = Slide(index=1, raw_text="图", recognized_text="铭牌上写着：额定功率 750 瓦")
        slide.image_path = str(write_dummy_png(self.root / "Slide001.png"))
        client = Recorder()
        stage1_notes([slide], client, RunConfig(workers=1), cache=None, verbose=False)
        self.assertTrue(slide.used_vision)
        self.assertEqual(len(client.vision_prompts), 1)
        self.assertIn("额定功率 750 瓦", client.vision_prompts[0])


class TestQualityUsesRecognizedText(unittest.TestCase):
    ISSUE = quality.Issue(page=1, kind="编造", note_excerpt="机械硬盘容量大、成本低。", source_excerpt="")

    def test_scarce_vision_page_is_judged_once_it_has_recognized_text(self):
        bare = Slide(index=1, raw_text="比较", used_vision=True, note="机械硬盘容量大、成本低。")
        self.assertEqual(quality.filter_issues(bare, [self.ISSUE])[1], {quality.DROP_VISION: 1})
        seen = Slide(index=1, raw_text="比较", used_vision=True, note="机械硬盘容量大、成本低。",
                     recognized_text="固态硬盘与机械硬盘的比较")
        kept, dropped = quality.filter_issues(seen, [self.ISSUE])
        self.assertEqual((len(kept), dropped), (1, {}))

    def test_page_without_text_layer_becomes_checkable(self):
        bare = Slide(index=1, raw_text="", note="讲义")
        self.assertEqual(quality.skip_reason(bare), quality.SKIP_NO_SOURCE)
        seen = Slide(index=1, raw_text="", note="讲义", recognized_text="图里的字")
        self.assertIsNone(quality.skip_reason(seen))

    def test_check_prompt_carries_the_recognized_text(self):
        prompts_seen: list[str] = []

        class Client:
            def chat_text(self, model, prompt, **kw):
                prompts_seen.append(prompt)
                return "无"

        quality.check_page(Client(), RunConfig(), Slide(index=1, raw_text="", note="讲义",
                                                        recognized_text="图里的字：额定功率 750 瓦"))
        self.assertIn("额定功率 750 瓦", prompts_seen[0])


# ================================================================ 接口


class _VisionClient:
    spent_cny = 0.0123

    def __init__(self, reply="数字媒体技术基础\n主讲：某老师", error: Exception | None = None):
        self.reply, self.error, self.calls = reply, error, 0
        self.stage = ""

    def chat_with_image(self, model, prompt, image_bytes, **kw):
        self.calls += 1
        if self.error:
            raise self.error
        return self.reply


@unittest.skipUnless(HAS_FLASK, "没装 Flask")
class TestRawTextApi(ServerTestCase):
    URL = "/api/courses/测试课/pages/{}/raw-text"

    def setUp(self):
        super().setUp()
        self.course = self.out_root / "测试课"
        # 夹具里的渲染图是假字节，不让 Pillow 去打开它
        patch = mock.patch("lectio.textutil.shrink_for_api", return_value=b"jpeg")
        patch.start()
        self.addCleanup(patch.stop)

    def post(self, page: int, client: _VisionClient | None = None, busy: bool = False, **body):
        resolved = types.SimpleNamespace(vision_model="vl-fake")
        with mock.patch.object(server, "_course_busy", return_value=busy), \
                mock.patch.object(server, "_vision_client",
                                  return_value=(client, resolved) if client else (None, None)):
            response = self.client.post(self.URL.format(page), json=body)
        return response.status_code, response.get_json()

    def report_page(self, index: int) -> dict:
        report = json.loads((self.course / "report.json").read_text(encoding="utf-8"))
        return next(p for p in report["pages"] if p["index"] == index)

    # ---------------------------------------------------------- 读图模型识别

    def test_page_detail_says_where_the_text_came_from(self):
        _, page = self.get_json("/api/courses/测试课/pages/1")
        self.assertEqual((page["rawText"], page["rawSource"]), ("封面文字", "layer"))

    def test_vision_saves_the_recognized_text(self):
        client = _VisionClient()
        status, page = self.post(1, client, mode="vision")
        self.assertEqual(status, 200)
        self.assertEqual(client.calls, 1)
        self.assertEqual((page["rawText"], page["rawSource"]), ("数字媒体技术基础\n主讲：某老师", "vision"))
        self.assertEqual(page["costCny"], 0.0123)
        self.assertEqual(page["noteFinal"], "第一页讲义（终）")                 # 讲义、讲稿不动
        self.assertEqual(source_text.load(self.course)[1]["model"], "vl-fake")
        row = self.report_page(1)
        self.assertEqual(row["recognized_text"], "数字媒体技术基础\n主讲：某老师")
        self.assertEqual(row["raw_text"], "封面文字")                           # 文字层原样留着
        _, again = self.get_json("/api/courses/测试课/pages/1")
        self.assertEqual(again["rawSource"], "vision")

    def test_vision_changes_nothing_when_the_model_sees_no_text(self):
        status, body = self.post(1, _VisionClient(reply="无文字"), mode="vision")
        self.assertEqual(status, 409)
        self.assertIn("没有改动", body["message"])
        self.assertEqual(source_text.load(self.course), {})
        self.assertNotIn("recognized_text", self.report_page(1))

    def test_vision_failures(self):
        status, _ = self.post(1, _VisionClient(error=RuntimeError("HTTP 500")), mode="vision")
        self.assertEqual(status, 502)
        status, _ = self.post(1, None, mode="vision")                           # 没配服务商
        self.assertEqual(status, 409)
        client = _VisionClient()
        status, _ = self.post(2, client, mode="vision")                         # 这一页没有渲染图
        self.assertEqual((status, client.calls), (409, 0))
        status, _ = self.post(1, client, busy=True, mode="vision")              # 这门课有任务在跑
        self.assertEqual((status, client.calls), (409, 0))
        self.assertEqual(source_text.load(self.course), {})

    def test_bad_requests(self):
        self.assertEqual(self.post(1, _VisionClient(), mode="ocr")[0], 400)
        self.assertEqual(self.post(1, _VisionClient())[0], 400)
        self.assertEqual(self.post(99, _VisionClient(), mode="vision")[0], 404)
        response = self.client.post("/api/courses/没有这门课/pages/1/raw-text", json={"mode": "extract"})
        self.assertEqual(response.status_code, 404)

    # ---------------------------------------------------------- 从课件文件提取

    def test_extract_needs_a_courseware_file(self):
        status, _ = self.post(1, mode="extract")                                # 没记过这门课用哪份课件
        self.assertEqual(status, 409)
        status, _ = self.post(1, mode="extract", ppt=str(self.root / "不在了.pptx"))
        self.assertEqual(status, 409)
        status, _ = self.post(1, mode="extract", ppt=str(self.course / "report.json"))   # 不是课件
        self.assertEqual(status, 409)
        self.assertEqual(self.report_page(1)["raw_text"], "封面文字")

    @unittest.skipUnless(HAS_PPTX, "没装 python-pptx")
    def test_extract_rereads_the_text_layer_and_drops_the_recognized_text(self):
        deck = make_pptx(self.root / "测试课.pptx", ["封面", "正文改过了", "第三页有字了"])
        source_text.save(self.course, 2, "读图识别的旧结果", raw_text="正文文字")
        self.assertEqual(self.get_json("/api/courses/测试课/pages/2")[1]["rawSource"], "vision")

        status, page = self.post(2, mode="extract", ppt=str(deck))
        self.assertEqual(status, 200)
        self.assertEqual((page["rawText"], page["rawSource"], page["costCny"]), ("正文改过了", "layer", 0))
        row = self.report_page(2)
        self.assertEqual((row["raw_text"], row["text_len"]), ("正文改过了", 5))
        self.assertEqual(source_text.load(self.course), {})
        self.assertEqual(self.report_page(3)["raw_text"], "")                   # 只动这一页
        self.assertEqual(page["noteFinal"], "第二页讲义（终）")

    @unittest.skipUnless(HAS_PPTX, "没装 python-pptx")
    def test_extract_uses_the_remembered_courseware(self):
        deck = make_pptx(self.root / "测试课.pptx", ["封面", "正文", "第三页有字了"])
        sources = self.root / ".work" / "job-sources.json"
        sources.parent.mkdir(parents=True, exist_ok=True)
        sources.write_text(json.dumps({"测试课": str(deck)}, ensure_ascii=False), encoding="utf-8")
        status, page = self.post(3, mode="extract")
        self.assertEqual((status, page["rawText"]), (200, "第三页有字了"))

    @unittest.skipUnless(HAS_PPTX, "没装 python-pptx")
    def test_extract_refuses_a_courseware_with_another_page_count(self):
        deck = make_pptx(self.root / "测试课.pptx", ["只有一页"])
        source_text.save(self.course, 1, "读图识别的结果", raw_text="封面文字")
        status, _ = self.post(1, mode="extract", ppt=str(deck))
        self.assertEqual(status, 409)
        self.assertEqual(self.report_page(1)["raw_text"], "封面文字")
        self.assertEqual(source_text.text_of(self.course, 1), "读图识别的结果")   # 什么都没动

    @unittest.skipUnless(HAS_PPTX, "没装 python-pptx")
    def test_extract_updates_a_preflight_only_chapter(self):
        chapter = self.out_root / "预检课"
        chapter.mkdir()
        (chapter / "pages.json").write_text(json.dumps({"title": "预检课", "pages": [
            {"index": 1, "chars": 2, "section": "", "topic": "旧字", "raw_text": "旧字",
             "image": "", "needsVision": True, "hasFigure": False},
            {"index": 2, "chars": 0, "section": "", "topic": "", "raw_text": "",
             "image": "", "needsVision": True, "hasFigure": False},
        ]}, ensure_ascii=False), encoding="utf-8")
        deck = make_pptx(self.root / "预检课.pptx", [LONG, "二"])
        with mock.patch.object(server, "_course_busy", return_value=False):
            response = self.client.post("/api/courses/预检课/pages/1/raw-text",
                                        json={"mode": "extract", "ppt": str(deck)})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["rawText"], LONG)
        row = json.loads((chapter / "pages.json").read_text(encoding="utf-8"))["pages"][0]
        self.assertEqual((row["raw_text"], row["chars"], row["needsVision"]), (LONG, len(LONG), False))


if __name__ == "__main__":
    unittest.main(verbosity=2)
