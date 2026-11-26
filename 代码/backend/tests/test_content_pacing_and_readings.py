"""讲稿不凑字数、停顿与读音、两级分组（2026-11-17 老师反馈后的一轮改动）。

- 讲稿扯远、凑字数：每页预算按讲义字数 × 1.5 封顶，整章时长只是上限；
  衔接阶段只写过渡句；质量检查打开时成稿再查一遍，编造、扯远、凑字数的句子删掉。
- 音频断句不对：句子中间的停顿换逗号、数字前面的删掉；合成前列出英文缩写、
  数字带符号的写法让老师定读法（章目录的 `读音.json`），可以试听。
- 小节只要 4.1、4.2：默认按两级分组，生成参数里能切回三级，老产物保持原样。

不联网、不花钱：模型和 edge-tts 都是假的。
"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from lectio import contracts, pacing, tts  # noqa: E402
from lectio.config import RunConfig  # noqa: E402
from lectio.models import Slide  # noqa: E402
from lectio.pipeline import check_script_sentences  # noqa: E402

import test_pipeline_integration as tpi  # noqa: E402


def _slide(index: int, section: str, note_chars: int) -> Slide:
    return Slide(index=index, raw_text=f"{section}标题", note="讲" * note_chars)


# ================================================================ 按内容封顶的预算

class TestContentCap(unittest.TestCase):
    def test_single_page_section_no_longer_gets_the_whole_section(self):
        """第1章的坑：只有 1 页的小节按 10 分钟分到一千多字，讲义只有两三百字。"""
        slides = [_slide(1, "1.1", 300)] + [_slide(i, "1.2", 300) for i in range(2, 6)]
        report = pacing.audit(slides, 10.0, 244.0, 2, chapter_minutes=90.0)
        self.assertEqual(report.pages[0].budget, 450)                 # 300 × 1.5
        self.assertTrue(report.content_limited)
        self.assertLess(report.content_minutes, 90)

    def test_unused_time_goes_to_dense_sections(self):
        """内容少的节省下来的时间给内容多的节（水填充），整章仍不超上限。"""
        thin = [_slide(1, "1.1", 100)]
        dense = [_slide(i, "1.2", 2000) for i in range(2, 8)]
        report = pacing.audit(thin + dense, 30.0, 244.0, 2, chapter_minutes=20.0)
        sec = {s.section: s for s in report.sections}
        self.assertLess(sec["1.1"].target_minutes, 1.5)
        self.assertGreater(sec["1.2"].target_minutes, 18.0)
        self.assertLessEqual(sum(s.target_minutes for s in report.sections), 20.0 + 1e-6)
        self.assertFalse(report.content_limited)

    def test_no_notes_falls_back_to_equal_split(self):
        """还没有讲义（预检）时算不出内容需要多久，退回 min(单节上限, 整章 ÷ 节数)。"""
        slides = [Slide(index=i, raw_text=f"1.{i} 标题") for i in range(1, 7)]
        report = pacing.audit(slides, 10.0, 244.0, 2, chapter_minutes=30.0)
        self.assertAlmostEqual(report.effective_section_minutes, 5.0)
        self.assertEqual(report.content_minutes, 0.0)
        self.assertFalse(report.content_limited)

    def test_caps_inside_a_section(self):
        budgets = pacing.allocate_page_budgets([400, 400, 400], 3000, max_page=3000, caps=[90, None, 300])
        self.assertEqual(budgets[0], 90)
        self.assertEqual(budgets[2], 300)
        self.assertEqual(sum(budgets), 3000)

    def test_fill_minutes(self):
        shares, level = pacing.fill_minutes([2.0, 10.0, 10.0], 12.0)
        self.assertEqual(shares, [2.0, 5.0, 5.0])
        self.assertEqual(level, 5.0)
        self.assertEqual(pacing.fill_minutes([1.0, 2.0], 10.0)[0], [1.0, 2.0])

    def test_short_against_plan_not_target(self):
        """内容只够 20 分钟的章，讲稿 19 分钟不算讲不够。"""
        slides = [_slide(i, "1.1", 300) for i in range(1, 4)]
        for s in slides:
            s.script = "讲" * 430
        report = pacing.audit(slides, 10.0, 244.0, 2, chapter_minutes=90.0)
        self.assertTrue(report.content_limited)
        self.assertFalse(report.chapter_short)
        self.assertIn("本章内容约够", pacing.summary_line(report))
        self.assertIn("content_minutes", report.to_dict())


class TestSqueezedSections(unittest.TestCase):
    """第1章实测：1.1 节 16 页压在 10 分钟里，以前时长表写「本章内容约够 28 分钟」。"""

    def _chapter(self):
        dense = [_slide(i, "1.1", 330) for i in range(1, 17)]
        rest = [_slide(i, "1.2", 300) for i in range(17, 20)]
        return dense + rest

    def test_section_cap_shows_as_squeezed_not_as_short_content(self):
        report = pacing.audit(self._chapter(), 10.0, 244.0, 2, chapter_minutes=30.0)
        sec = {s.section: s for s in report.sections}
        self.assertTrue(sec["1.1"].squeezed)
        self.assertLess(sec["1.1"].budget_ratio, 0.6)
        self.assertFalse(sec["1.2"].squeezed)
        self.assertEqual([s.section for s in report.squeezed_sections], ["1.1"])
        # 内容本身超过 30 分钟，是单节上限卡住了 1.1
        self.assertGreater(report.content_minutes, 30)
        self.assertFalse(report.content_limited)
        line = pacing.summary_line(report)
        self.assertIn("时间偏紧：1.1（16 页 10 分钟", line)
        self.assertNotIn("本章内容约够", line)
        self.assertIn("时间偏紧的节", pacing.render_markdown(report))
        data = report.to_dict()
        self.assertEqual(data["squeezed_sections"], ["1.1"])
        self.assertIn("budget_ratio", data["sections"][0])

    def test_larger_section_cap_clears_the_squeeze(self):
        report = pacing.audit(self._chapter(), 30.0, 244.0, 2, chapter_minutes=60.0)
        self.assertEqual(report.squeezed_sections, [])

    def test_short_scripts_are_not_flagged_once_notes_exist(self):
        """有讲义时预算是讲义 × 1.5 的上限，讲稿只有讲义 0.8 倍很正常，不报「比计划短」。"""
        slides = self._chapter()
        for s in slides:
            s.script = "讲" * 250
        report = pacing.audit(slides, 30.0, 244.0, 2, chapter_minutes=60.0)
        self.assertFalse(report.chapter_short)
        self.assertNotIn("比计划短", pacing.summary_line(report))
        self.assertGreater(report.plan_minutes, 0)


class TestSectionLevel(unittest.TestCase):
    def test_default_is_two_levels(self):
        self.assertEqual(RunConfig().section_level, 2)
        slides = [Slide(index=1, raw_text="4.1.1 概念"), Slide(index=2, raw_text="4.1.2 分类"),
                  Slide(index=3, raw_text="4.2 应用")]
        groups = pacing.assign_sections(slides, RunConfig().section_level)
        self.assertEqual([k for k, _ in groups], ["4.1", "4.2"])

    def test_cli_keeps_the_level_of_an_existing_chapter(self):
        import argparse

        import cli

        with tempfile.TemporaryDirectory() as tmp:
            args = argparse.Namespace(chapter_minutes=None, section_minutes=None,
                                      section_level=None, speech_rate=None)
            cli.inherit_pacing_args(args, Path(tmp), verbose=False)
            self.assertEqual(args.section_level, 2)            # 第一次生成：两级
            (Path(tmp) / "pacing.json").write_text(json.dumps({"section_level": 3}), encoding="utf-8")
            args.section_level = None
            cli.inherit_pacing_args(args, Path(tmp), verbose=False)
            self.assertEqual(args.section_level, 3)            # 生成过的章沿用三级

    def test_jobs_pass_section_level(self):
        import jobs

        argv, _ = jobs.build_argv("notes", {"ppt": "x.pptx", "sectionLevel": 3})
        self.assertEqual(argv[argv.index("--section-level") + 1], "3")
        argv_kp, _ = jobs.build_argv("notes", {"ppt": "x.pptx", "sectionLevel": 4})
        self.assertEqual(argv_kp[argv_kp.index("--section-level") + 1], "4")
        plain, _ = jobs.build_argv("notes", {"ppt": "x.pptx"})
        self.assertNotIn("--section-level", plain)
        with self.assertRaises(ValueError):
            jobs.build_argv("notes", {"ppt": "x.pptx", "sectionLevel": 5})


class TestStopKillsTree(unittest.TestCase):
    def test_stop_ends_the_whole_process_tree_on_windows(self):
        """停止合成视频的任务：并行的 ffmpeg 也要一起结束，按任务自己的进程号，不按进程名。"""
        import subprocess

        import jobs

        process = mock.MagicMock(spec=subprocess.Popen)
        process.pid = 4321
        process.poll.return_value = None
        job = mock.MagicMock(_process=process)
        with mock.patch.object(jobs.sys, "platform", "win32"),                 mock.patch.object(jobs.subprocess, "run") as run:
            jobs.JobRunner._terminate(mock.MagicMock(), job)
        self.assertEqual(run.call_args[0][0], ["taskkill", "/F", "/T", "/PID", "4321"])
        process.terminate.assert_called_once()


class TestCliCwd(unittest.TestCase):
    def test_source_run_ignores_data_root(self):
        """LECTIO_ROOT 指到别处（副本）时，子进程照样在源码的 代码/ 目录里起。"""
        import jobs

        with tempfile.TemporaryDirectory() as tmp,                 mock.patch.object(jobs.paths, "REPO_ROOT", Path(tmp)),                 mock.patch.object(jobs.paths, "BACKEND_DIR", Path(tmp) / "代码" / "backend"),                 mock.patch.object(jobs.paths, "FROZEN", False):
            cwd = jobs.cli_cwd()
        self.assertTrue((cwd / "backend" / "cli.py").is_file())


# ================================================================ 成稿检查

class CheckingClient(tpi.FakeClient):
    def __init__(self, answer: str, rewrite: str = "重写后的讲稿。") -> None:
        super().__init__()
        self.answer, self.rewrite = answer, rewrite

    def chat_text(self, model, prompt, **kw):
        if "按句编号" in prompt:
            self._record(model, "script_check", prompt)
            return self.answer
        if "上一次的输出不合格" in prompt:
            self._record(model, "script_rewrite", prompt)
            return self.rewrite
        return super().chat_text(model, prompt, **kw)


class TestScriptCheck(unittest.TestCase):
    SCRIPT = "数字媒体用二进制记录信息。[停顿]它的发展历史可以追溯到上世纪。文字图像声音都是媒体。比如你家里的电视机。"

    def slide(self):
        return Slide(index=1, note="数字媒体用二进制记录信息，包括文字图像声音。", raw_text="数字媒体", char_budget=200)

    def test_flagged_sentences_are_deleted(self):
        client = CheckingClient('{"delete": [{"no": 2, "why": "扯远"}]}')
        text, notes = check_script_sentences(client, RunConfig(), self.slide(), self.SCRIPT, "提示词")
        self.assertNotIn("发展历史", text)
        self.assertIn("[停顿]", text)
        self.assertTrue(notes and "扯远" in notes[0])

    def test_too_many_flags_rewrites_the_page(self):
        client = CheckingClient('{"delete": [{"no": 1}, {"no": 2}, {"no": 3}, {"no": 4}]}')
        text, notes = check_script_sentences(client, RunConfig(), self.slide(), self.SCRIPT, "提示词")
        self.assertEqual(text, "重写后的讲稿。")
        self.assertIn("script_rewrite", tpi.kinds(client))
        self.assertTrue(notes and "整页重写" in notes[0])

    def test_bad_answer_keeps_the_script(self):
        client = CheckingClient("我觉得都挺好")
        self.assertEqual(check_script_sentences(client, RunConfig(), self.slide(), self.SCRIPT, "p"),
                         (self.SCRIPT, []))

    def test_runs_in_pipeline_only_with_quality_check(self):
        with tempfile.TemporaryDirectory() as tmp:
            for quality, expected in ((False, 0), (True, 2)):
                slides = tpi.make_slides(2, Path(tmp))
                client = CheckingClient('{"delete": []}')
                tpi.run_pipeline(slides, client, RunConfig(workers=1, quality_check=quality),
                                 cache=None, verbose=False)
                self.assertEqual(tpi.kinds(client).count("script_check"), expected)


# ================================================================ 停顿、读音

class TestReadings(unittest.TestCase):
    def test_scan_lists_abbreviations_and_numbers(self):
        items = tts.scan_readings([(2, "采样率 44.1kHz，画面 16:9。"), (5, "H.264 和 RGB，再说一次 RGB。")])
        terms = {i["term"]: i for i in items}
        self.assertEqual(set(terms), {"44.1kHz", "16:9", "H.264", "RGB"})
        self.assertEqual(terms["RGB"]["count"], 2)
        self.assertEqual(terms["RGB"]["pages"], [5])
        self.assertEqual(terms["16:9"]["kind"], "数字和符号")
        # 第1章讲稿把「一千零二十四乘七百六十八」写成了 1024×768
        self.assertEqual([i["term"] for i in tts.scan_readings([(11, "分辨率 1024×768。")])], ["1024×768"])

    def test_course_table_round_trip_and_speech_text(self):
        with tempfile.TemporaryDirectory() as tmp:
            tts.save_course_readings(tmp, {"H.264": "H 二六四", "空": ""})
            self.assertEqual(tts.load_course_readings(tmp), {"H.264": "H 二六四"})
            slide = Slide(index=1, script="H.264 压缩[停顿]画面 1920×1080。")
            self.assertEqual(tts.speech_text(slide, tts.load_course_readings(tmp)),
                             "H 二六四 压缩，画面 1920乘以1080。")
            tts.save_course_readings(tmp, {})
            self.assertFalse((Path(tmp) / tts.COURSE_READINGS_FILE).exists())

    def test_run_tts_applies_course_table(self):
        seen: list[str] = []

        async def fake_synth(text, voice, rate):
            seen.append(text)
            return b"ID3" + b"\x00" * 100, 1.0, [{"start": 0.0, "end": 1.0, "text": text}]

        with tempfile.TemporaryDirectory() as tmp:
            tts.save_course_readings(tmp, {"RGB": "R G B"})
            slide = Slide(index=1, script="RGB 三原色。")
            tts.run_tts([slide], Path(tmp), synth=fake_synth, verbose=False)
            self.assertEqual(seen, ["R G B 三原色。"])

    def test_long_sentence_is_cut_at_a_comma(self):
        chunks = tts.split_for_synthesis("甲" * 120 + "，" + "乙" * 150 + "。", 250)
        self.assertEqual(len(chunks), 2)
        self.assertTrue(chunks[0].endswith("，"))


try:
    import server
    HAS_SERVER = True
except Exception:                                       # 没装 Flask
    HAS_SERVER = False


@unittest.skipUnless(HAS_SERVER, "没装 Flask")
class TestReadingsApi(unittest.TestCase):
    def setUp(self):
        import test_server

        self.case = test_server.ServerTestCase()
        self.case.setUp()
        self.addCleanup(self.case.tearDown)
        self.client = self.case.client
        self.course = self.case.out_root / "测试课"
        report = json.loads((self.course / "report.json").read_text(encoding="utf-8"))
        report["pages"][0]["script"] = "RGB 三原色，采样 44.1kHz。"
        (self.course / "report.json").write_text(json.dumps(report, ensure_ascii=False), encoding="utf-8")

    def test_get_and_save(self):
        body = self.client.get("/api/courses/测试课/readings").get_json()
        terms = {i["term"]: i for i in body["items"]}
        self.assertEqual(terms["RGB"]["pages"], [1])
        self.assertEqual(terms["RGB"]["reading"], "")

        response = self.client.post("/api/courses/测试课/readings", json={
            "items": [{"term": "RGB", "reading": "R G B"}, {"term": "多音字", "reading": "多因字"}]})
        self.assertEqual(response.status_code, 200)
        saved = response.get_json()
        terms = {i["term"]: i for i in saved["items"]}
        self.assertEqual(terms["RGB"]["reading"], "R G B")
        self.assertEqual(terms["多音字"]["kind"], "自定义")
        self.assertEqual(saved["staleAudio"], [1])               # 第 1 页有音频，读法变了
        self.assertTrue((self.course / tts.COURSE_READINGS_FILE).is_file())

        detail = self.client.get("/api/courses/测试课/pages/1").get_json()
        self.assertIn("R G B", detail["speechText"])

        self.assertEqual(self.client.post("/api/courses/测试课/readings", json={"items": "x"}).status_code, 400)

    def test_preview(self):
        async def fake_synth(text, voice, rate):
            return b"ID3audio", 0.5, []

        with mock.patch.object(tts, "edge_synth", fake_synth):
            response = self.client.post("/api/tts/preview", json={"text": "H 二六四", "voice": tts.EDGE_VOICE})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.mimetype, "audio/mpeg")
            self.assertEqual(response.data, b"ID3audio")
        self.assertEqual(self.client.post("/api/tts/preview", json={"text": ""}).status_code, 400)
        self.assertEqual(self.client.post("/api/tts/preview", json={"text": "字" * 200}).status_code, 400)

    def test_run_settings_section_level(self):
        response = self.client.post("/api/courses/测试课/run-settings", json={"sectionLevel": 3})
        self.assertEqual(response.get_json()["sectionLevel"], 3)
        self.assertEqual(self.client.post("/api/courses/测试课/run-settings",
                                          json={"sectionLevel": 5}).status_code, 400)


if __name__ == "__main__":
    unittest.main()
