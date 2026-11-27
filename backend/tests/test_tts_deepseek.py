"""DeepSeek 官方语音合成（2026-11-17 接入）。

不联网、不花钱：HTTP 请求换成假的，返回一段造出来的 PCM。
编 MP3 要 ffmpeg（imageio-ffmpeg 自带），找不到就跳过那几条。
"""

from __future__ import annotations

import asyncio
import json
import math
import sys
import tempfile
import unittest
from array import array
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from lectio import tts, tts_deepseek as ds  # noqa: E402
from lectio.llm import BudgetExceeded, LLMClient  # noqa: E402
from lectio.models import Slide  # noqa: E402
from lectio.video import find_ffmpeg  # noqa: E402

import jobs  # noqa: E402

FFMPEG = find_ffmpeg()
SR = ds.SAMPLE_RATE


def pcm(speech: float, pad: float = 0.2) -> bytes:
    """前后各 `pad` 秒静音，中间 `speech` 秒 440 Hz 正弦。"""
    data = array("h", [0] * int(pad * SR))
    data.extend(int(8000 * math.sin(2 * math.pi * 440 * i / SR)) for i in range(int(speech * SR)))
    data.extend([0] * int(pad * SR))
    return data.tobytes()


class TestPricingAndSplitting(unittest.TestCase):
    def test_billed_chars(self):
        self.assertEqual(ds.billed_chars("数字A1，"), 2 * 2 + 3)      # 汉字 2 个，字母、数字、标点各 1 个
        self.assertAlmostEqual(ds.cost_cny("讲" * 5000), 1.5)        # 一万计费字符 ¥1.5（限时价）

    def test_engine_of(self):
        self.assertEqual(tts.engine_of("stella"), "deepseek")
        self.assertEqual(tts.engine_of("tide"), "deepseek")
        self.assertEqual(tts.engine_of(tts.EDGE_VOICE), "edge")

    def test_split_sentences_marks_paragraphs_and_drops_bare_punctuation(self):
        parts = ds.split_sentences("第一句。第二句！\n\n换段了。……")
        self.assertEqual([p for p, _ in parts], ["第一句。", "第二句！", "换段了。"])
        self.assertEqual([para for _, para in parts], [False, False, True])

    def test_trim_silence(self):
        trimmed = ds.trim_silence(pcm(0.5, pad=0.3))
        seconds = len(trimmed) / 2 / SR
        self.assertAlmostEqual(seconds, 0.5 + 2 * ds.KEEP_MARGIN, delta=0.03)
        self.assertEqual(ds.trim_silence(b"\x00\x00" * SR), b"")


@unittest.skipUnless(FFMPEG, "没有 ffmpeg")
class TestSynth(unittest.TestCase):
    def setUp(self):
        self.sent: list[str] = []
        self.records: list[dict] = []
        self.checks = 0

    def fake_post(self, key, url, text, voice, timeout):
        self.sent.append(text)
        self.assertEqual(voice, "tide")
        return pcm(0.4)

    def before(self):
        self.checks += 1

    def make(self, post=None):
        return ds.make_synth("sk-test", before=self.before, after=self.records.append,
                             ffmpeg=FFMPEG, post=post or self.fake_post)

    def test_whole_page_chunk_request_and_96k_cues(self):
        synth = self.make()
        mp3, seconds, cues = asyncio.run(synth("第一句。第二句。\n换段。", "tide", "+0%"))
        self.assertEqual(self.sent, ["第一句。第二句。\n换段。"])
        self.assertTrue(mp3[:3] == b"ID3" or mp3[0] == 0xFF)
        self.assertEqual([c["text"] for c in cues], ["第一句。", "第二句。", "换段。"])
        for a, b in zip(cues, cues[1:]):
            self.assertLess(a["start"], a["end"])
            self.assertEqual(a["end"], b["start"])
        self.assertLess(cues[-1]["start"], cues[-1]["end"])
        self.assertGreater(seconds, 0.3)
        # 整页合并为 1 次请求，只查一次上限、记一笔账
        self.assertEqual(self.checks, 1)
        self.assertEqual(len(self.records), 1)
        self.assertTrue(self.records[0]["ok"] and self.records[0]["stage"] == "tts")
        self.assertAlmostEqual(
            self.records[0]["cost_cny"],
            ds.cost_cny("第一句。第二句。\n换段。"),
            places=6,
        )
        import io
        from mutagen.mp3 import MP3
        info = MP3(io.BytesIO(mp3)).info
        self.assertAlmostEqual(info.bitrate, 96000, delta=2000)

    def test_content_review_400_is_not_retried(self):
        def refuse(*_args):
            raise ds.TtsHttpError(400, "DeepSeek 语音合成 HTTP 400：Content Exists Risk")

        synth = self.make(post=refuse)
        with self.assertRaises(Exception) as ctx:
            asyncio.run(synth("第一句。第二句。", "tide", "+0%"))
        self.assertIn("400", str(ctx.exception))
        self.assertEqual(len(self.records), 1)
        self.assertEqual(self.records[0]["cost_cny"], 0.0)

    def test_busy_503_is_retried(self):
        calls = []

        def flaky(*args):
            calls.append(1)
            if len(calls) == 1:
                raise ds.TtsHttpError(503, "busy")
            return pcm(0.3)

        synth = self.make(post=flaky)
        with mock.patch.object(ds.time, "sleep"):
            _mp3, _seconds, cues = asyncio.run(synth("一句。", "tide", "+0%"))
        self.assertEqual(len(calls), 2)
        self.assertEqual(len(cues), 1)

    def test_budget_stops_the_whole_run_but_keeps_finished_pages(self):
        """到费用上限：run_tts 不重试，已合成的页写进清单，再把 BudgetExceeded 抛出去。"""
        client = LLMClient("sk-test", budget_cny=ds.cost_cny("第一页。") * 1.01)
        synth = ds.make_synth("sk-test", before=client.check_budget, after=client.charge,
                              ffmpeg=FFMPEG, post=lambda *a: pcm(0.3))
        slides = [Slide(index=1, script="第一页。"), Slide(index=2, script="第二页。"),
                  Slide(index=3, script="第三页。")]
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(BudgetExceeded):
                tts.run_tts(slides, Path(tmp), voice="stella", synth=synth, concurrency=1,
                            retries=2, retry_wait=0, verbose=False)
            manifest = json.loads((Path(tmp) / "audio" / "manifest.json").read_text(encoding="utf-8"))
            # 每次请求前查：第 1 页花完还没到上限，第 2 页照发，花过了线，第 3 页才停
            self.assertEqual(sorted(manifest["items"]), ["1", "2"])
            self.assertEqual(manifest["voice"], "stella")
        self.assertGreaterEqual(client.spent_cny, ds.cost_cny("第一页。"))


class TestChargeAndWhitelists(unittest.TestCase):
    def test_charge_counts_towards_budget(self):
        seen = []
        client = LLMClient("sk-test", budget_cny=0.01, recorder=seen.append)
        client.charge({"stage": "tts", "cost_cny": 0.02})
        self.assertEqual(len(seen), 1)
        with self.assertRaises(BudgetExceeded):
            client.check_budget()

    def test_jobs_pass_voice_through_whitelist(self):
        with mock.patch.object(jobs, "_course_dir", lambda cid: f"/out/{cid}"):
            argv, _ = jobs.build_argv("tts", {"courseId": "课", "voice": "stella"})
            self.assertEqual(argv[argv.index("--voice") + 1], "stella")
            argv, _ = jobs.build_argv("page", {"courseId": "课", "pages": "3", "voice": "zh-CN-YunxiNeural"})
            self.assertIn("zh-CN-YunxiNeural", argv)
            argv, _ = jobs.build_argv("tts", {"courseId": "课"})
            self.assertNotIn("--voice", argv)
            with self.assertRaises(ValueError):
                jobs.build_argv("tts", {"courseId": "课", "voice": "stella; rm -rf"})

    def test_whitelists_agree(self):
        self.assertEqual(tuple(jobs.DEEPSEEK_VOICES), tuple(tts.DEEPSEEK_VOICES))
        self.assertEqual(set(jobs.DEEPSEEK_VOICES), set(ds.VOICES))
        self.assertTrue(jobs._VOICE_RE.match(tts.EDGE_VOICE))


class TestServerVoice(unittest.TestCase):
    def setUp(self):
        import test_server

        self.case = test_server.ServerTestCase()
        self.case.setUp()
        self.addCleanup(self.case.tearDown)
        self.client = self.case.client

    def test_run_settings_keep_voice(self):
        response = self.client.post("/api/courses/测试课/run-settings", json={"voice": "tide"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.client.get("/api/courses/测试课/run-settings").get_json()["voice"], "tide")
        bad = self.client.post("/api/courses/测试课/run-settings", json={"voice": "../x"})
        self.assertEqual(bad.status_code, 400)

    def test_preview_with_deepseek_voice(self):
        import server

        def endpoint(key):
            return lambda: {"engine": "deepseek", "key": key, "url": ds.DEEPSEEK_TTS_URL, "provider": "ds",
                            "name": "DeepSeek", "assigned": True}

        with mock.patch.object(server.providers_mod, "tts_endpoint", endpoint("")):
            response = self.client.post("/api/tts/preview", json={"text": "你好", "voice": "stella"})
            self.assertEqual(response.status_code, 400)
            self.assertIn("「DeepSeek」，它还没填 Key", response.get_json()["message"])

        async def fake(text, voice, rate):
            return b"ID3deepseek", 0.5, []

        with mock.patch.object(server.providers_mod, "tts_endpoint", endpoint("sk-test")), \
                mock.patch.object(ds, "make_synth", lambda *a, **k: fake):
            response = self.client.post("/api/tts/preview", json={"text": "你好", "voice": "stella"})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.data, b"ID3deepseek")
        self.assertEqual(self.client.post("/api/tts/preview", json={"text": "你好", "voice": "x"}).status_code, 400)


if __name__ == "__main__":
    unittest.main()
