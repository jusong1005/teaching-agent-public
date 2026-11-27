"""主链路上实测踩过的坑（2026-11-12 通读时发现），修完钉在这里。

每一条都是"各模块自己的测试全绿，接起来却是错的"：

1. 阶段① 失败的页把 PPT 原文当初稿缓存，`--retry-failed` 再也不会重做它；
2. 文字充足的页不传图，却照样发给读图模型（贵两三倍）；
3. 渲染图缓存不认课件，两份课件共用一个中间目录时后者拿到前者的图；
4. 单个 .ppt/.pptx 没有章节号，生成讲义的任务却强制要求它；
5. 生成结束时把老师自己开着的 PowerPoint 一起关掉。

不联网、不调模型、不起 PowerPoint。
"""

from __future__ import annotations

import importlib.util
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_BACKEND = Path(__file__).resolve().parent.parent
for _p in (_BACKEND / "src", _BACKEND.parent, _BACKEND):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from lectio import ppt as ta_ppt                       # noqa: E402
from lectio.cache import Cache                         # noqa: E402
from lectio.config import RunConfig                    # noqa: E402
from lectio.models import Slide                        # noqa: E402
from lectio.pipeline import run_pipeline               # noqa: E402

from test_pipeline_integration import FakeClient               # noqa: E402

import jobs                                                    # noqa: E402

_spec = importlib.util.spec_from_file_location("ta_cli_for_tests", _BACKEND / "cli.py")
assert _spec and _spec.loader
cli = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cli)

RAW = "原文" * 50          # 文字充足的页（≥ 60 字，不需要读图）


class FailNotes(FakeClient):
    """初稿这一步必失败，其余步骤正常。"""

    def chat_text(self, model, prompt, **kw):
        if "【本页文字层原文】" in prompt and "口播讲稿" not in prompt and "教学督导" not in prompt:
            self._record(model, "note", prompt)
            raise RuntimeError("HTTP 500")
        return super().chat_text(model, prompt, **kw)


class TestStage1FailureAndRetry(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.work = Path(self._tmp.name)
        self.cfg = RunConfig(workers=1)

    def tearDown(self):
        self._tmp.cleanup()

    def slides(self):
        return [Slide(index=1, raw_text=RAW)]

    def test_failed_note_is_not_cached_as_a_draft(self):
        cache = Cache(self.work, title="t")
        slides = self.slides()
        run_pipeline(slides, FailNotes(), self.cfg, cache=cache, verbose=False)

        self.assertEqual(cache.get_page(1)["note"], "", "失败的页不该把原文写进缓存冒充初稿")
        self.assertIn("stage1_notes", cache.failed_stages(1))
        self.assertEqual(slides[0].body, RAW, "产物仍然退到原文，内容不丢")

    def test_retry_failed_regenerates_the_note(self):
        cache = Cache(self.work, title="t")
        run_pipeline(self.slides(), FailNotes(), self.cfg, cache=cache, verbose=False)
        cache.save()

        again = Cache(self.work)
        self.assertTrue(again.load())
        again.clear_failures()                  # CLI 的 --retry-failed 就是这一步
        client = FakeClient()
        slides = self.slides()
        run_pipeline(slides, client, self.cfg, cache=again, verbose=False)

        kinds = [c["kind"] for c in client.calls]
        self.assertIn("note", kinds, f"重试时必须重做初稿，实际只调了 {kinds}")
        self.assertNotEqual(slides[0].note, RAW)
        self.assertNotEqual(slides[0].note_final, RAW)
        self.assertIn("script", kinds, "讲稿是照着原文写的，也要重写")

    def test_retry_also_heals_caches_written_by_the_old_code(self):
        """旧版缓存里，失败页的 note 就是原文，下游产物也都是拿原文凑的。"""
        cache = Cache(self.work, title="t")
        cache.data["pages"]["1"] = {
            "note": RAW, "topic": "旧主题", "note_final": RAW, "script": "旧讲稿",
            "script_clean": "旧讲稿", "char_budget": 0,
            "attempted": {"stage1_notes": {"ok": False}, "stage2_topics": {"ok": True}},
            "failed_stages": ["stage1_notes"],
        }
        cache.clear_failures()
        client = FakeClient()
        run_pipeline(self.slides(), client, self.cfg, cache=cache, verbose=False)
        self.assertIn("note", [c["kind"] for c in client.calls])

    def test_retry_leaves_pages_whose_note_succeeded(self):
        """只有主题失败的页：初稿是好的，重试不该重做它。"""
        cache = Cache(self.work, title="t")
        cache.data["pages"]["1"] = {
            "note": "好的初稿", "topic": "", "note_final": "好的初稿",
            "attempted": {"stage1_notes": {"ok": True}, "stage2_topics": {"ok": False}},
            "failed_stages": ["stage2_topics"],
        }
        cache.clear_failures()
        self.assertEqual(cache.get_page(1)["note"], "好的初稿")


class TestTextPagesUseTextModel(unittest.TestCase):
    def test_text_rich_page_goes_to_text_model(self):
        cfg = RunConfig(workers=1, vision_model="VISION", text_model="TEXT", script=False)
        client = FakeClient()
        run_pipeline([Slide(index=1, raw_text=RAW)], client, cfg, cache=None, verbose=False)

        note_calls = [c for c in client.calls if c["kind"] == "note"]
        self.assertEqual(len(note_calls), 1)
        self.assertEqual(note_calls[0]["model"], "TEXT", "不传图的页不该付读图模型的价钱")
        self.assertNotIn("VISION", {c["model"] for c in client.calls})


class TestRenderCacheKnowsItsSource(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.work = self.root / "work"
        self.a = self.root / "a.pptx"
        self.b = self.root / "b.pptx"
        self.a.write_bytes(b"A" * 10)
        self.b.write_bytes(b"B" * 20)

    def tearDown(self):
        self._tmp.cleanup()

    def render(self):
        (self.work / "png").mkdir(parents=True, exist_ok=True)
        (self.work / "png" / "Slide001.png").write_bytes(b"x")
        (self.work / "pptx").mkdir(parents=True, exist_ok=True)
        (self.work / "pptx" / "a.pptx").write_bytes(b"x")

    def test_same_source_keeps_rendered_slides(self):
        ta_ppt.reset_if_source_changed(self.a, self.work)
        self.render()
        self.assertFalse(ta_ppt.reset_if_source_changed(self.a, self.work))
        self.assertTrue((self.work / "png" / "Slide001.png").exists())

    def test_different_courseware_in_same_work_dir_is_rerendered(self):
        ta_ppt.reset_if_source_changed(self.a, self.work)
        self.render()
        self.assertTrue(ta_ppt.reset_if_source_changed(self.b, self.work))
        self.assertFalse((self.work / "png").exists(), "另一份课件的渲染图不能留着")
        self.assertFalse((self.work / "pptx").exists())

    def test_edited_courseware_is_rerendered(self):
        ta_ppt.reset_if_source_changed(self.a, self.work)
        self.render()
        self.a.write_bytes(b"A" * 99)
        self.assertTrue(ta_ppt.reset_if_source_changed(self.a, self.work))

    def test_unmarked_legacy_dir_is_treated_as_unknown(self):
        self.render()                               # 旧目录：有图，但没记来源
        self.assertTrue(ta_ppt.reset_if_source_changed(self.a, self.work))
        self.assertFalse((self.work / "png").exists())

    def test_single_files_get_their_own_work_dir(self):
        one = cli.default_work_dir("data/imported/课件甲.pptx", 1)
        two = cli.default_work_dir("data/imported/课件乙.ppt", 1)
        self.assertNotEqual(one, two)
        self.assertEqual(one.parent.name, "import")

    def test_zip_keeps_chapter_work_dir(self):
        self.assertEqual(cli.default_work_dir("data/ppt.zip", 3).name, "ch3")
        self.assertEqual(cli.default_work_dir(None, 2).name, "ch2")


class TestNotesJobForSingleFile(unittest.TestCase):
    def test_single_ppt_needs_no_chapter(self):
        """界面对单个文件不传章节号——以前这里直接 400。"""
        argv, _ = jobs.build_argv("notes", {"ppt": r"D:\课件\第5章.pptx"})
        self.assertIn("--ppt", argv)
        self.assertNotIn("--chapter", argv)

    def test_chapter_sent_for_single_ppt_is_ignored(self):
        argv, _ = jobs.build_argv("notes", {"ppt": "a.ppt", "chapter": 3})
        self.assertNotIn("--chapter", argv)

    def test_zip_still_requires_chapter(self):
        with self.assertRaises(ValueError):
            jobs.build_argv("notes", {"ppt": "data/ppt.zip"})
        argv, _ = jobs.build_argv("notes", {"ppt": "data/ppt.zip", "chapter": 2})
        self.assertEqual(argv[argv.index("--chapter") + 1], "2")

    def test_preflight_and_generation_share_one_work_dir(self):
        """预检与生成共用中间目录：两种任务都不自己指定 --work。
        （.pptx 的预检现在只读文字、不出图；.ppt 预检转换渲染的结果仍要能被生成复用。）"""
        for kind in ("dry-run", "notes"):
            argv, _ = jobs.build_argv(kind, {"ppt": "a.pptx"})
            self.assertNotIn("--work", argv, kind)


class TestPowerPointIsNotClosedOnTheUser(unittest.TestCase):
    def _session(self, open_presentations: int):
        session = ta_ppt.PowerPointSession()
        session.app = mock.Mock()
        session.app.Presentations.Count = open_presentations
        session._pythoncom = mock.Mock()
        return session

    def test_quits_when_nothing_else_is_open(self):
        session = self._session(0)
        session.__exit__(None, None, None)
        session.app.Quit.assert_called_once()

    def test_leaves_powerpoint_running_when_the_user_has_files_open(self):
        session = self._session(2)
        session.__exit__(None, None, None)
        session.app.Quit.assert_not_called()
        session._pythoncom.CoUninitialize.assert_called_once()



class TestThinkingSwitch(unittest.TestCase):
    """`reasoning_effort=low` 关不掉思考（实测 87% 的输出 token 仍是思考），要有真开关。"""

    def _payload(self, **kw):
        from lectio.llm import LLMClient

        return LLMClient("k", **kw)._payload("m", [], 0.3, 100)

    def test_auto_sends_nothing(self):
        self.assertNotIn("thinking", self._payload())

    def test_off_disables_thinking_and_drops_effort(self):
        payload = self._payload(thinking="off", reasoning_effort="low")
        self.assertEqual(payload["thinking"], {"type": "disabled"})
        self.assertNotIn("reasoning_effort", payload)

    def test_on_keeps_effort(self):
        payload = self._payload(thinking="on", reasoning_effort="high")
        self.assertEqual(payload["thinking"], {"type": "enabled"})
        self.assertEqual(payload["reasoning_effort"], "high")

    def test_unknown_mode_rejected(self):
        with self.assertRaises(ValueError):
            self._payload(thinking="maybe")


class TestRenderSkipsPowerPointWhenCached(unittest.TestCase):
    """真机实测：渲染图全在缓存里，重跑仍要 12 秒、桌面闪一下 Office——因为先起了 PowerPoint。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.work = self.root / "work"
        self.src = self.root / "课件.pptx"
        self.src.write_bytes(b"x" * 10)

    def tearDown(self):
        self._tmp.cleanup()

    def _fake_session(self, slides: int):
        """假 PowerPoint：进入时计数，渲染时往 png/ 写 `slides` 张图。"""
        test = self
        test.sessions = 0

        class Session:
            def __enter__(self):
                test.sessions += 1
                return object()

            def __exit__(self, *exc):
                return False

        def render(app, ppt_path, out_dir, width, height):
            out_dir.mkdir(parents=True, exist_ok=True)
            paths = []
            for i in range(1, slides + 1):
                p = out_dir / f"Slide{i:03d}.png"
                p.write_bytes(b"png")
                paths.append(p)
            return paths

        return [
            # 引擎探测不看本机装了什么：两个都当作能用，auto 先走（假的）PowerPoint
            mock.patch.object(ta_ppt, "renderer_problems", lambda name: []),
            mock.patch.dict("os.environ", {ta_ppt.RENDERER_ENV: ""}),
            mock.patch.object(ta_ppt, "PowerPointSession", Session),
            mock.patch.object(ta_ppt, "render_slides_png", render),
            mock.patch.object(ta_ppt, "extract_text_via_pptx", lambda p: ["t"] * slides),
        ]

    def _run(self, slides=3):
        patches = self._fake_session(slides)
        for p in patches:
            p.start()
        try:
            return ta_ppt.convert_and_render(self.src, self.work)
        finally:
            for p in patches:
                p.stop()

    def test_second_run_does_not_start_powerpoint(self):
        pngs, texts = self._run()
        self.assertEqual((len(pngs), len(texts), self.sessions), (3, 3, 1))
        pngs, texts = self._run()
        self.assertEqual((len(pngs), len(texts)), (3, 3))
        self.assertEqual(self.sessions, 0, "缓存齐全时不该启动 PowerPoint")

    def test_half_rendered_dir_is_redone(self):
        """渲染到一半被关掉：有图但没记"渲染完整"，不能当成渲染好了。"""
        ta_ppt.reset_if_source_changed(self.src, self.work)
        (self.work / "png").mkdir(parents=True)
        (self.work / "png" / "Slide001.png").write_bytes(b"half")
        pngs, _ = self._run(slides=3)
        self.assertEqual(len(pngs), 3)
        self.assertEqual(self.sessions, 1)

    def test_changed_courseware_starts_powerpoint_again(self):
        self._run()
        self.src.write_bytes(b"y" * 99)
        self._run()
        self.assertEqual(self.sessions, 1)

if __name__ == "__main__":
    unittest.main()
