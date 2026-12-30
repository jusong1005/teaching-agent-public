"""TTS（edge-tts）的单元测试。

**不联网**：合成函数是注入进来的假函数，测试只验证文本准备、缓存语义、
失败处理、时间轴这些纯逻辑。

运行：
    cd 代码
    python -m unittest backend.tests.test_tts -v
"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

_SRC = Path(__file__).resolve().parent.parent / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from lectio import tts                                              # noqa: E402
from lectio.models import Slide                                     # noqa: E402


# ================================================================ 文本准备

class TestPrepareSpeechText(unittest.TestCase):
    def test_mid_sentence_pause_becomes_comma(self):
        """句子中间的停顿换逗号：以前换句号，一句话被劈成两半。"""
        self.assertEqual(tts.prepare_speech_text("先给结论[停顿]再给证据。"),
                         "先给结论，再给证据。")

    def test_english_pause_marker(self):
        self.assertEqual(tts.prepare_speech_text("先给结论[PAUSE]再给证据。"),
                         "先给结论，再给证据。")

    def test_pause_before_number_is_dropped(self):
        """「分辨率是。1920」：数字前面的停顿删掉。"""
        self.assertEqual(tts.prepare_speech_text("分辨率是[停顿]1920乘1080。"), "分辨率是1920乘1080。")

    def test_pause_at_edges_or_after_punct_is_dropped(self):
        self.assertEqual(tts.prepare_speech_text("[停顿]开头，[停顿]中间[停顿][停顿]结尾[停顿]"), "开头，中间，结尾")

    def test_other_marks_are_dropped(self):
        self.assertEqual(tts.prepare_speech_text("[重读]数字媒体[重点]技术"),
                         "数字媒体技术")

    def test_duplicate_periods_collapsed(self):
        self.assertEqual(tts.prepare_speech_text("结论。[停顿]再讲。"),
                         "结论。再讲。")

    def test_whitespace_tidied(self):
        self.assertEqual(tts.prepare_speech_text("甲  \n\n\n乙"), "甲\n乙")

    def test_empty(self):
        self.assertEqual(tts.prepare_speech_text(""), "")
        self.assertEqual(tts.prepare_speech_text(None), "")


class TestPronunciation(unittest.TestCase):
    def test_longest_key_first(self):
        """kHz 必须先于 Hz 匹配，否则 44.1kHz 会被拆错。"""
        table = {"Hz": "赫兹", "kHz": "千赫兹"}
        self.assertEqual(tts.apply_pronunciation("44.1kHz", table), "44.1千赫兹")

    def test_unit_after_number_still_matches(self):
        """单位几乎总跟在数字后面，词边界不能把数字排除掉。"""
        table = {"kHz": "千赫兹", "MB": "兆字节", "GB": "吉字节"}
        self.assertEqual(tts.apply_pronunciation("44.1kHz 和 2.26MB 和 34.8GB", table),
                         "44.1千赫兹 和 2.26兆字节 和 34.8吉字节")

    def test_ascii_key_respects_word_boundary(self):
        """AI 不该命中 AIT，也不该命中 OpenAI。"""
        table = {"AI": "人工智能"}
        self.assertEqual(tts.apply_pronunciation("AI 与 AIT 与 OpenAI", table),
                         "人工智能 与 AIT 与 OpenAI")

    def test_symbol_key_replaced_anywhere(self):
        table = {"×": "乘以"}
        self.assertEqual(tts.apply_pronunciation("1024×768", table), "1024乘以768")

    def test_empty_table_is_identity(self):
        self.assertEqual(tts.apply_pronunciation("原文", {}), "原文")

    def test_load_missing_file_returns_empty(self):
        self.assertEqual(tts.load_pronunciation(Path("不存在.json")), {})

    def test_load_real_table(self):
        table = tts.load_pronunciation()
        self.assertIn("H.264", table)
        self.assertIn("kHz", table)

    def test_symbol_readings(self):
        self.assertEqual(tts.apply_symbol_readings("1024×768÷2≈394"),
                         "1024乘以768除以2约等于394")


class TestDuration(unittest.TestCase):
    def test_byte_estimate_for_unknown_data(self):
        """mutagen 解析不了就按 24kHz/48kbps 的字节率估。"""
        self.assertAlmostEqual(tts.mp3_seconds(b"\x00" * 6000), 1.0, places=3)

    def test_estimate_scales(self):
        self.assertAlmostEqual(tts.mp3_seconds(b"\x00" * 12000), 2.0, places=3)


class TestContentHash(unittest.TestCase):
    def test_same_input_same_hash(self):
        a = tts.content_hash("正文", "v", "+0%")
        b = tts.content_hash("正文", "v", "+0%")
        self.assertEqual(a, b)

    def test_text_change_changes_hash(self):
        self.assertNotEqual(tts.content_hash("正文", "v", "+0%"),
                            tts.content_hash("正文改", "v", "+0%"))

    def test_voice_change_changes_hash(self):
        self.assertNotEqual(tts.content_hash("正文", "v1", "+0%"),
                            tts.content_hash("正文", "v2", "+0%"))

    def test_rate_change_changes_hash(self):
        self.assertNotEqual(tts.content_hash("正文", "v", "+0%"),
                            tts.content_hash("正文", "v", "+10%"))


# ================================================================ 合成流程

class _FakeSynth:
    """假合成器：返回固定长度的假 MP3 + 假逐句时间，并记录被调用的文本。"""

    def __init__(self, seconds: float = 1.0, fail_pages: set[int] | None = None,
                 texts: dict[str, int] | None = None) -> None:
        self.seconds = seconds
        self.fail_pages = fail_pages or set()
        self.calls: list[str] = []
        self._seen = 0
        self._texts = texts or {}

    async def __call__(self, text: str, voice: str, rate: str):
        self._seen += 1
        self.calls.append(text)
        if self._seen in self.fail_pages:
            raise RuntimeError("模拟网络错误")
        # 逐句时间：按「。」切成两句，时间对半分（真值来自 edge-tts，这里模拟）
        half = self.seconds / 2
        cues = [
            {"start": 0.0, "end": half, "text": text[:len(text) // 2]},
            {"start": half, "end": self.seconds, "text": text[len(text) // 2:]},
        ]
        return (b"\x00" * int(self.seconds * tts.MP3_BYTES_PER_SECOND),
                self.seconds, cues)


def make_slides(n: int = 3) -> list[Slide]:
    return [Slide(index=i, script=f"第{i}页的结论[停顿]这是第{i}页的内容。")
            for i in range(1, n + 1)]


class TestRunTts(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.out = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_fresh_seconds_match_the_manifest(self):
        """刚合成的页，报告里的时长要和清单里的一样（两位小数）。

        分页视频的指纹里有时长：一键生成用报告里的值，之后的「生成视频」读清单。
        两边差在第三位小数，指纹就对不上，全部分页视频白白重做一遍。
        """
        report = tts.run_tts(make_slides(2), self.out, synth=_FakeSynth(seconds=2.34567), verbose=False)
        items = json.loads((self.out / "audio" / "manifest.json").read_text(encoding="utf-8"))["items"]
        for page in report.pages:
            self.assertEqual(page.seconds, items[str(page.page)]["seconds"])
            self.assertEqual(page.seconds, round(page.seconds, 2))

    def test_only_pages_leaves_the_rest_alone(self):
        """「重新合成本页」：别的页即使讲稿也改了，音频和清单记录都不动。"""
        tts.run_tts(make_slides(3), self.out, synth=_FakeSynth(seconds=2.0), verbose=False)
        manifest_path = self.out / "audio" / "manifest.json"
        before = json.loads(manifest_path.read_text(encoding="utf-8"))["items"]
        first_audio = (self.out / "audio" / "page_001.mp3").read_bytes()

        changed = make_slides(3)
        changed[0].script = "第一页也改了，但没有点它。"
        changed[1].script = "第二页改成了新的内容。"
        synth = _FakeSynth(seconds=5.0)
        report = tts.run_tts(changed, self.out, synth=synth, verbose=False, only_pages={2})

        self.assertEqual(len(synth.calls), 1)
        self.assertIn("第二页改成了新的内容", synth.calls[0])
        after = json.loads(manifest_path.read_text(encoding="utf-8"))["items"]
        self.assertEqual(after["1"], before["1"])
        self.assertEqual(after["3"], before["3"])
        self.assertNotEqual(after["2"]["hash"], before["2"]["hash"])
        self.assertEqual(after["2"]["seconds"], 5.0)
        self.assertEqual((self.out / "audio" / "page_001.mp3").read_bytes(), first_audio)
        self.assertEqual(len(report.pages), 3)
        self.assertAlmostEqual(report.total_seconds, 9.0, places=3)

    def test_writes_audio_and_manifest(self):
        slides = make_slides(3)
        synth = _FakeSynth(seconds=2.0)
        report = tts.run_tts(slides, self.out, synth=synth, verbose=False)

        self.assertEqual(len(report.pages), 3)
        self.assertEqual(report.failed_pages, [])
        for p in report.pages:
            self.assertTrue(Path(p.path).exists(), f"第 {p.page} 页音频没写出来")
        self.assertAlmostEqual(report.total_seconds, 6.0, places=3)

        manifest = json.loads((self.out / "audio" / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["items"]["1"]["seconds"], 2.0)
        self.assertIn("timeline", report.to_dict())

    def test_pause_marker_not_sent_to_tts(self):
        """`[停顿]` 必须已经换成标点，不能原样送给 TTS。"""
        synth = _FakeSynth()
        tts.run_tts(make_slides(1), self.out, synth=synth, verbose=False)
        self.assertNotIn("[停顿]", synth.calls[0])
        self.assertIn("。", synth.calls[0])

    def test_second_run_reuses_cache(self):
        """讲稿没改 → 一次网络请求都不该发。"""
        slides = make_slides(3)
        first = _FakeSynth()
        tts.run_tts(slides, self.out, synth=first, verbose=False)
        self.assertEqual(len(first.calls), 3)

        second = _FakeSynth()
        report = tts.run_tts(make_slides(3), self.out, synth=second, verbose=False)
        self.assertEqual(len(second.calls), 0, "讲稿没改不该重新合成")
        self.assertEqual(report.cached_pages, 3)
        self.assertAlmostEqual(report.total_seconds, 3.0, places=3)

    def test_changed_script_regenerates_only_that_page(self):
        tts.run_tts(make_slides(3), self.out, synth=_FakeSynth(), verbose=False)

        changed = make_slides(3)
        changed[1].script = "第2页改过了。"
        synth = _FakeSynth()
        report = tts.run_tts(changed, self.out, synth=synth, verbose=False)

        self.assertEqual(len(synth.calls), 1, "只该重合成第 2 页")
        self.assertEqual(report.cached_pages, 2)

    def test_voice_change_invalidates_cache(self):
        tts.run_tts(make_slides(2), self.out, synth=_FakeSynth(), verbose=False)
        synth = _FakeSynth()
        tts.run_tts(make_slides(2), self.out, voice="zh-CN-YunxiNeural",
                    synth=synth, verbose=False)
        self.assertEqual(len(synth.calls), 2, "换音色必须重新合成")

    def test_failed_page_recorded_and_others_survive(self):
        synth = _FakeSynth(fail_pages={2})
        report = tts.run_tts(make_slides(3), self.out, synth=synth,
                             retries=0, verbose=False)

        self.assertEqual(report.failed_pages, [2])
        self.assertTrue(Path(report.pages[0].path).exists())
        self.assertFalse(report.pages[1].path)
        self.assertIn("网络错误", report.pages[1].error)

    def test_failed_page_is_retried_within_the_same_run(self):
        """实测 edge-tts 会瞬时抽风，重试要自动做，别让教师自己再跑一遍。"""
        class Flaky(_FakeSynth):
            def __init__(self):
                super().__init__()
                self.attempts = 0

            async def __call__(self, text, voice, rate):
                self.attempts += 1
                if self.attempts <= 2:                 # 前两次失败
                    raise RuntimeError("NoAudioReceived")
                return await super().__call__(text, voice, rate)

        synth = Flaky()
        report = tts.run_tts(make_slides(1), self.out, synth=synth,
                             retries=2, retry_wait=0, verbose=False)
        self.assertEqual(report.failed_pages, [])
        self.assertEqual(synth.attempts, 3, "该重试到成功为止")

    def test_retries_exhausted_then_gives_up(self):
        synth = _FakeSynth(fail_pages={1, 2, 3})
        report = tts.run_tts(make_slides(1), self.out, synth=synth,
                             retries=2, retry_wait=0, verbose=False)
        self.assertEqual(report.failed_pages, [1])
        self.assertEqual(len(synth.calls), 3, "初次 + 2 轮重试")

    def test_failed_pages_do_not_poison_speech_rate(self):
        """失败页也带字数，但语速只能按「真的合成出音频的页」算。

        踩过的坑：28 页里 22 页失败时算出「3490 字/分钟」这种荒唐值。
        """
        synth = _FakeSynth(seconds=1.0, fail_pages={2, 3})
        report = tts.run_tts(make_slides(3), self.out, synth=synth,
                             retries=0, verbose=False)
        self.assertEqual(report.failed_pages, [2, 3])
        self.assertEqual(report.total_seconds, 1.0)
        self.assertEqual(report.spoken_chars, report.pages[0].chars)
        self.assertLess(report.measured_speech_rate, 100000)   # 不是荒唐值

    def test_calibration_ignores_failed_pages(self):
        synth = _FakeSynth(seconds=60.0, fail_pages={2})
        report = tts.run_tts(make_slides(2), self.out, synth=synth,
                             retries=0, verbose=False)
        hint = tts.calibration_hint(report, 243.0)
        self.assertNotIn("荒唐", hint)
        self.assertLess(report.measured_speech_rate, 1000)

    def test_failed_page_is_retried_next_run(self):
        """失败的页不写进 manifest，下次重跑要重试。"""
        tts.run_tts(make_slides(3), self.out, synth=_FakeSynth(fail_pages={2}),
                    retries=0, verbose=False)
        synth = _FakeSynth()
        report = tts.run_tts(make_slides(3), self.out, synth=synth, verbose=False)
        self.assertEqual(report.failed_pages, [])
        self.assertEqual(len(synth.calls), 1, "只该重试失败的那一页")

    def test_empty_script_is_skipped(self):
        slides = make_slides(2)
        slides[1].script = ""
        slides[1].note_final = ""
        slides[1].raw_text = ""
        synth = _FakeSynth()
        report = tts.run_tts(slides, self.out, synth=synth, verbose=False)
        self.assertEqual(len(report.pages), 1)
        self.assertEqual(len(synth.calls), 1)

    def test_chars_exclude_punctuation(self):
        """字数口径必须和 pacing 一致（只数要念出来的字），否则实测语速虚高。"""
        slides = [Slide(index=1, script="结论。标点不算。")]
        synth = _FakeSynth(seconds=1.0)
        report = tts.run_tts(slides, self.out, synth=synth, verbose=False)
        self.assertEqual(report.pages[0].chars, 6)          # 结论标点不算 = 6 字
        self.assertEqual(report.total_chars, 6)

    def test_measured_rate_matches_pacing_count(self):
        """100 个字念 60 秒 → 100 字/分钟，不能因为标点变成别的数。"""
        slides = [Slide(index=1, script="字" * 50 + "。" * 50)]
        synth = _FakeSynth(seconds=60.0)
        report = tts.run_tts(slides, self.out, synth=synth, verbose=False)
        self.assertEqual(report.total_chars, 50)
        self.assertAlmostEqual(report.measured_speech_rate, 50.0, places=1)

    def test_pronounce_off_by_default(self):
        slides = [Slide(index=1, script="压缩标准是 H.264。")]
        synth = _FakeSynth()
        tts.run_tts(slides, self.out, synth=synth, verbose=False)
        self.assertIn("H.264", synth.calls[0])

    def test_pronounce_on_applies_table(self):
        slides = [Slide(index=1, script="压缩标准是 H.264。")]
        synth = _FakeSynth()
        tts.run_tts(slides, self.out, synth=synth, pronounce=True, verbose=False)
        self.assertNotIn("H.264", synth.calls[0])
        self.assertIn("H two six four", synth.calls[0])


class TestVoiceList(unittest.TestCase):
    """音色列表的排版是纯函数，不联网也能测。"""

    VOICES = [
        {"ShortName": "zh-CN-YunxiNeural", "Locale": "zh-CN", "Gender": "Male"},
        {"ShortName": "zh-CN-XiaoxiaoNeural", "Locale": "zh-CN", "Gender": "Female"},
        {"ShortName": "zh-TW-HsiaoChenNeural", "Locale": "zh-TW", "Gender": "Female"},
    ]

    def test_lists_every_voice(self):
        out = tts.format_voices(self.VOICES)
        for v in self.VOICES:
            self.assertIn(v["ShortName"], out)

    def test_sorted_by_locale_then_name(self):
        out = tts.format_voices(self.VOICES)
        self.assertLess(out.index("zh-CN-XiaoxiaoNeural"), out.index("zh-CN-YunxiNeural"))
        self.assertLess(out.index("zh-CN-YunxiNeural"), out.index("zh-TW-HsiaoChenNeural"))

    def test_shows_gender_and_note(self):
        out = tts.format_voices(self.VOICES)
        self.assertIn("Female", out)
        self.assertIn("晓晓", out)

    def test_warns_about_rate_recalibration(self):
        """换音色 = 换语速，必须提醒重新校准。"""
        self.assertIn("语速会变", tts.format_voices(self.VOICES))

    def test_empty(self):
        self.assertIn("没有匹配", tts.format_voices([]))

    def test_unknown_voice_has_blank_note(self):
        out = tts.format_voices([{"ShortName": "xx-XX-NobodyNeural",
                                  "Locale": "xx-XX", "Gender": "Female"}])
        self.assertIn("xx-XX-NobodyNeural", out)


class TestCues(unittest.TestCase):
    """逐句时间：字幕全靠它对齐，不能丢。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.out = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_cues_collected_per_page(self):
        report = tts.run_tts(make_slides(2), self.out, synth=_FakeSynth(seconds=4.0),
                             verbose=False)
        for p in report.pages:
            self.assertEqual(len(p.cues), 2)
            self.assertAlmostEqual(p.cues[0]["start"], 0.0, places=3)
            self.assertAlmostEqual(p.cues[-1]["end"], 4.0, places=3)

    def test_cues_persisted_to_manifest(self):
        """清单里要存逐句时间，否则 --video-only 做字幕得重新合成。"""
        tts.run_tts(make_slides(1), self.out, synth=_FakeSynth(seconds=3.0),
                    verbose=False)
        manifest = json.loads((self.out / "audio" / "manifest.json").read_text(encoding="utf-8"))
        cues = manifest["items"]["1"]["cues"]
        self.assertEqual(len(cues), 2)
        self.assertIn("text", cues[0])

    def test_cues_reused_from_cache(self):
        tts.run_tts(make_slides(1), self.out, synth=_FakeSynth(seconds=3.0), verbose=False)
        synth = _FakeSynth(seconds=3.0)
        report = tts.run_tts(make_slides(1), self.out, synth=synth, verbose=False)
        self.assertEqual(len(synth.calls), 0)
        self.assertEqual(len(report.pages[0].cues), 2, "缓存里也要带回逐句时间")

    def test_manifest_without_cues_is_regenerated(self):
        """老清单没有 cues → 该重新合成，否则字幕做不出来。"""
        tts.run_tts(make_slides(1), self.out, synth=_FakeSynth(seconds=3.0), verbose=False)
        path = self.out / "audio" / "manifest.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        data["items"]["1"].pop("cues")
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

        synth = _FakeSynth(seconds=3.0)
        report = tts.run_tts(make_slides(1), self.out, synth=synth, verbose=False)
        self.assertEqual(len(synth.calls), 1, "缺 cues 的缓存不该复用")
        self.assertEqual(len(report.pages[0].cues), 2)

    def test_incremental_flush_survives_interruption(self):
        """中途中断时，前序已合成页应已原子落盘到 MP3 与 manifest.json，续跑直接复用。"""
        slides = make_slides(2)

        async def interrupt_on_second(text: str, voice: str, rate: str):
            if "2" in text:
                raise KeyboardInterrupt("simulated restart")
            return b"MP3-PAGE-1", 2.5, [{"start": 0.0, "end": 2.5, "text": text}]

        with self.assertRaises(KeyboardInterrupt):
            tts.run_tts(slides, self.out, synth=interrupt_on_second, concurrency=1, retries=0, verbose=False)

        self.assertTrue((self.out / "audio" / "page_001.mp3").is_file())
        manifest = json.loads((self.out / "audio" / "manifest.json").read_text(encoding="utf-8"))
        self.assertIn("1", manifest["items"])
        self.assertNotIn("2", manifest["items"])

        # 续跑：第 1 页命中缓存不重合成，只合成第 2 页
        resumed = _FakeSynth(seconds=2.5)
        report = tts.run_tts(slides, self.out, synth=resumed, concurrency=1, retries=0, verbose=False)
        self.assertEqual(len(resumed.calls), 1)
        self.assertEqual(report.cached_pages, 1)
        self.assertEqual(len(report.pages), 2)


class TestCalibration(unittest.TestCase):
    """语速校准：预算模型的 165 是借来的经验值，必须和真实音频对账。

    实测 edge-tts 的 zh-CN-XiaoxiaoNeural 在 `+0%` 下是 **243 字/分钟**，
    比假设的 165 快 47% —— 不校准的话「预算 90 分钟」的讲稿实际只念 54 分钟。
    """

    @staticmethod
    def _report(chars: int, seconds: float, assumed: float = 165.0) -> tts.AudioReport:
        r = tts.AudioReport(assumed_speech_rate=assumed)
        r.pages = [tts.PageAudio(page=1, chars=chars, seconds=seconds)]
        return r

    def test_measured_rate(self):
        self.assertAlmostEqual(tts.measured_rate(2430, 600), 243.0, places=1)

    def test_measured_rate_zero_guard(self):
        self.assertEqual(tts.measured_rate(100, 0), 0.0)

    def test_report_exposes_measured_rate(self):
        self.assertAlmostEqual(self._report(2430, 600).measured_speech_rate, 243.0, places=1)

    def test_no_hint_when_rates_match(self):
        hint = tts.calibration_hint(self._report(1650, 600), 165.0)
        self.assertIn("一致", hint)

    def test_hint_when_tts_is_faster(self):
        """实测 243 而假设 165 —— 正是本项目的真实情况。"""
        hint = tts.calibration_hint(self._report(2430, 600), 165.0)
        self.assertIn("243", hint)
        self.assertIn("--speech-rate 243", hint)
        self.assertIn("--tts-rate", hint)

    def test_hint_when_tts_is_slower(self):
        hint = tts.calibration_hint(self._report(1000, 600), 165.0)
        self.assertIn("--speech-rate 100", hint)

    def test_suggest_tts_rate_matches_measurement(self):
        """实测：+0% → 243 字/分钟，-30% → 170。反解公式该给出约 -32%。"""
        suggested = tts.suggest_tts_rate(243.0, 165.0)
        self.assertAlmostEqual(suggested, -0.32, places=2)

    def test_suggest_tts_rate_no_change_when_equal(self):
        self.assertAlmostEqual(tts.suggest_tts_rate(165.0, 165.0), 0.0, places=3)

    def test_suggest_tts_rate_is_clamped(self):
        self.assertGreaterEqual(tts.suggest_tts_rate(1.0, 165.0), -0.9)

    def test_hint_empty_without_assumption(self):
        self.assertEqual(tts.calibration_hint(self._report(100, 60), 0.0), "")

    def test_hint_empty_without_audio(self):
        self.assertEqual(tts.calibration_hint(self._report(100, 0), 165.0), "")


class TestTimeline(unittest.TestCase):
    def test_timeline_is_cumulative(self):
        report = tts.AudioReport()
        report.pages = [
            tts.PageAudio(page=1, seconds=3.0),
            tts.PageAudio(page=2, seconds=2.5),
            tts.PageAudio(page=3, seconds=1.5),
        ]
        tl = report.timeline()
        self.assertEqual(tl[0]["start"], 0.0)
        self.assertEqual(tl[0]["end"], 3.0)
        self.assertEqual(tl[1]["start"], 3.0)
        self.assertEqual(tl[1]["end"], 5.5)
        self.assertEqual(tl[2]["end"], 7.0)
        self.assertEqual(report.total_seconds, 7.0)

    def test_timeline_has_no_gaps(self):
        """逐页片段的边界必须首尾相接，否则视频会漂。"""
        report = tts.AudioReport()
        report.pages = [tts.PageAudio(page=i, seconds=1.0 + i * 0.1) for i in range(1, 6)]
        tl = report.timeline()
        for a, b in zip(tl, tl[1:]):
            self.assertEqual(a["end"], b["start"])


class TestRenderMarkdown(unittest.TestCase):
    def test_contains_table_and_total(self):
        report = tts.AudioReport(voice="zh-CN-XiaoxiaoNeural", rate="+0%")
        report.pages = [tts.PageAudio(page=1, path="a/page_001.mp3", seconds=3.0, chars=10),
                        tts.PageAudio(page=2, path="a/page_002.mp3", seconds=4.0, chars=12)]
        md = tts.render_markdown(report, "第1章")
        self.assertIn("# 第1章 · 音频清单", md)
        self.assertIn("zh-CN-XiaoxiaoNeural", md)
        self.assertIn("page_001.mp3", md)
        self.assertIn("**合计**", md)
        self.assertIn("0:07", md)

    def test_mentions_failed_pages(self):
        report = tts.AudioReport()
        report.pages = [tts.PageAudio(page=2, error="boom")]
        md = tts.render_markdown(report, "第1章")
        self.assertIn("合成失败", md)
        self.assertIn("第 2 页", md)


class TestTtsFailFast(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.out = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_fatal_401_aborts_immediately_without_retries_or_remaining_pages(self):
        from lectio.tts_sentence import TtsHttpError

        calls = 0

        async def bad_auth(_text, _voice, _rate):
            nonlocal calls
            calls += 1
            raise TtsHttpError(401, "InvalidApiKey: key revoked")

        report = tts.run_tts(
            make_slides(15), self.out, synth=bad_auth,
            concurrency=1, retries=2, retry_wait=0.0, verbose=False,
        )
        self.assertEqual(calls, 1, "遇到 401 鉴权错误应在首错立刻熔断，不再跑剩余 14 页或 2 轮重试")
        self.assertIn("InvalidApiKey", report.aborted_reason)
        self.assertEqual(len(report.failed_pages), 15)

    def test_consecutive_transient_failures_trip_circuit_breaker(self):
        calls = 0

        async def always_timeout(_text, _voice, _rate):
            nonlocal calls
            calls += 1
            raise RuntimeError("timed out")

        report = tts.run_tts(
            make_slides(15), self.out, synth=always_timeout,
            concurrency=1, retries=2, retry_wait=0.0, verbose=False,
        )
        self.assertEqual(calls, tts.FAST_FAIL_CONSECUTIVE,
                         "连续失败达到熔断阈值后应立即停止，不再空跑剩余页和重试轮次")
        self.assertIn("timed out", report.aborted_reason)
        self.assertEqual(len(report.failed_pages), 15)


if __name__ == "__main__":
    unittest.main(verbosity=2)
