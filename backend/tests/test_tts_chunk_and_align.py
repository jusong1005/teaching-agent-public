"""整页/大块合成、方案二静音谷底字幕对齐、截断自动二分与 96k MPEG 帧头估算专项单元测试。"""

from __future__ import annotations

import asyncio
import builtins
import hashlib
import io
import json
import math
import sys
import tempfile
import unittest
from array import array
from pathlib import Path
from unittest import mock

_BACKEND = Path(__file__).resolve().parents[1]
for _p in (_BACKEND / "src", _BACKEND):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from lectio import providers, speech_rate, store, tts, tts_qwen as qw, tts_sentence as ts  # noqa: E402
from lectio.llm import BudgetExceeded  # noqa: E402
from lectio.models import Slide  # noqa: E402
from lectio.video import find_ffmpeg  # noqa: E402

FFMPEG = find_ffmpeg()
SR = ts.SAMPLE_RATE


def _sine_samples(seconds: float, amp: int = 8000, freq: int = 440) -> list[int]:
    n = int(round(seconds * SR))
    return [int(amp * math.sin(2 * math.pi * freq * i / SR)) for i in range(n)]


def _silence_samples(seconds: float) -> list[int]:
    return [0] * int(round(seconds * SR))


def _to_pcm(samples: list[int]) -> bytes:
    return array("h", samples).tobytes()


class TestGroupChunks(unittest.TestCase):
    def test_short_page_merged_to_single_chunk_preserving_newlines(self):
        parts = ts.split_sentences("第一句。第二句！\n\n第三句。", 250)
        chunks = ts.group_chunks(parts, 550)
        self.assertEqual(len(chunks), 1)
        chunk_text, chunk_parts, starts_para = chunks[0]
        self.assertEqual(chunk_text, "第一句。第二句！\n第三句。")
        self.assertEqual(chunk_parts, parts)
        self.assertFalse(starts_para)

    def test_long_page_balances_and_prefers_paragraph_boundaries(self):
        # 2 段共 ~700 字（每段 350 字），应均衡切成 2 块且在换段处断开，而不是 540 + 160
        s1 = "甲一" * 85 + "。"
        s2 = "甲二" * 85 + "。"
        s3 = "乙一" * 85 + "。"
        s4 = "乙二" * 85 + "。"
        parts = ts.split_sentences(f"{s1}{s2}\n\n{s3}{s4}", 250)
        chunks = ts.group_chunks(parts, 550)
        self.assertEqual(len(chunks), 2)
        self.assertEqual([len(c[1]) for c in chunks], [2, 2])
        self.assertTrue(all(len(c[0]) <= 550 for c in chunks))
        self.assertTrue(chunks[1][2], "第二块应在换段边界开始")
        flattened = [item for _, c_parts, _ in chunks for item in c_parts]
        self.assertEqual(flattened, parts)


class TestAlignCuesToPcm(unittest.TestCase):
    def test_snaps_to_silence_valleys_within_50ms(self):
        # 构造 3 段明显语速不同但有清晰静音谷底的波形：
        # 句1 (1.2s) -> 谷底1 [1.20, 1.55] 中点 1.375s -> 句2 (1.6s) -> 谷底2 [3.15, 3.70] 中点 3.425s -> 句3 (1.1s)
        samples = (
            _silence_samples(0.10)
            + _sine_samples(1.20)
            + _silence_samples(0.35)
            + _sine_samples(1.60)
            + _silence_samples(0.55)
            + _sine_samples(1.10)
            + _silence_samples(0.10)
        )
        pcm = _to_pcm(samples)
        # 刻意给相近的字数（让字数初始估点与真实谷底中点有几百毫秒偏移，验证能吸附到真实谷底）
        parts = [
            ("第一句核心概念介绍。", False),
            ("第二句具体案例展开分析。", True),
            ("第三句总结回顾。", False),
        ]
        cues = ts.align_cues_to_pcm(parts, pcm, base_offset=0.0)
        self.assertEqual([c["text"] for c in cues], [p[0] for p in parts])
        self.assertAlmostEqual(cues[0]["start"], 0.10, delta=0.05)
        self.assertAlmostEqual(cues[0]["end"], 0.10 + 1.20 + 0.175, delta=0.05)
        self.assertEqual(cues[1]["start"], cues[0]["end"])
        self.assertAlmostEqual(cues[1]["end"], 0.10 + 1.20 + 0.35 + 1.60 + 0.275, delta=0.05)
        self.assertEqual(cues[2]["start"], cues[1]["end"])
        self.assertAlmostEqual(cues[2]["end"], 4.90, delta=0.05)

    def test_continuous_tone_without_silence_falls_back_to_char_weights(self):
        pcm = _to_pcm(_sine_samples(4.0))
        parts = [
            ("短句。", False),                  # 2 字 + 1.5 权重
            ("这是一句非常长的讲稿示例用来测试字数比例切分。", False),  # 22 字 + 1.5 权重
        ]
        cues = ts.align_cues_to_pcm(parts, pcm, base_offset=1.0)
        self.assertEqual(len(cues), 2)
        self.assertEqual(cues[0]["start"], 1.0)
        self.assertEqual(cues[0]["end"], cues[1]["start"])
        self.assertEqual(cues[1]["end"], 5.0)
        dur0 = cues[0]["end"] - cues[0]["start"]
        dur1 = cues[1]["end"] - cues[1]["start"]
        self.assertLess(dur0 * 3.0, dur1, "连续无停顿音频应平滑退化为按口播字数权重分配")

    def test_extreme_inputs_never_crash_or_overlap(self):
        # 0.1s 极短波形配 5 句
        short_pcm = _to_pcm(_sine_samples(0.10))
        five = [(f"第{i}句。", False) for i in range(1, 6)]
        cues = ts.align_cues_to_pcm(five, short_pcm)
        self.assertEqual(len(cues), 5)
        for i, cue in enumerate(cues):
            self.assertGreaterEqual(cue["start"], 0.0)
            self.assertLess(cue["start"], cue["end"])
            if i > 0:
                self.assertEqual(cue["start"], cues[i - 1]["end"])

        # 全零静音波形
        zero_pcm = _to_pcm(_silence_samples(1.0))
        zero_cues = ts.align_cues_to_pcm([("甲。", False), ("乙。", False)], zero_pcm)
        self.assertEqual(len(zero_cues), 2)
        self.assertLess(zero_cues[0]["start"], zero_cues[0]["end"])
        self.assertEqual(zero_cues[0]["end"], zero_cues[1]["start"])

        # 单句与空 PCM
        one_cue = ts.align_cues_to_pcm([("唯一。", False)], short_pcm, base_offset=0.5)
        self.assertEqual(len(one_cue), 1)
        self.assertAlmostEqual(one_cue[0]["start"], 0.5, delta=0.02)
        self.assertAlmostEqual(one_cue[0]["end"], 0.6, delta=0.02)

        empty_cues = ts.align_cues_to_pcm([("甲。", False), ("乙。", False)], b"")
        self.assertEqual(len(empty_cues), 2)
        self.assertLess(empty_cues[0]["start"], empty_cues[0]["end"])
        self.assertLessEqual(empty_cues[0]["end"], empty_cues[1]["start"])


@unittest.skipUnless(FFMPEG, "没有 ffmpeg")
class TestBisectAndWrittenCues(unittest.TestCase):
    def test_truncation_triggers_bisect_and_respects_fast_rate(self):
        # > 60 字块：整块返回极短 1.0s PCM（疑似截断）→ 触发二分拆块，左右半块返回正常时长
        calls: list[str] = []

        def req(text: str, _voice: str, _rate: str = "") -> bytes:
            calls.append(text)
            if "甲" in text and "丁" in text:
                return _to_pcm(_sine_samples(1.0))
            return _to_pcm(_sine_samples(5.0))

        text = (
            "甲" * 20 + "。"
            + "乙" * 20 + "。\n"
            + "丙" * 20 + "。"
            + "丁" * 20 + "。"
        )
        synth = ts.build_synth(req, FFMPEG, concurrency=1, max_chars=250, max_chunk_chars=550, pass_rate=True)
        _mp3, _secs, cues = asyncio.run(synth(text, "qwen:longshu_v3.1", "+0%"))
        self.assertEqual(len(calls), 3, "整块疑似截断后应拆为 2 个子块重试")
        self.assertEqual(len(cues), 4)

        # +100% (2.0x) 高速语速下：80 字约 5.5 秒属于正常倍速（80 / (8*2) = 5.0s），绝不误判截断
        calls.clear()
        fast_pcm = _to_pcm(_sine_samples(5.5))
        synth_fast = ts.build_synth(
            lambda t, _v, _r="": (calls.append(t) or fast_pcm),
            FFMPEG, concurrency=1, max_chars=250, max_chunk_chars=550, pass_rate=True,
        )
        asyncio.run(synth_fast(text, "qwen:longshu_v3.1", "+100%"))
        self.assertEqual(len(calls), 1)

        # -30% (0.7x) 慢速下：80 字下限为 80 / (8*0.7) = 14.29s；给 10s 音频应检出截断并二分
        calls.clear()
        slow_short_pcm = _to_pcm(_sine_samples(10.0))

        def req_slow(t: str, _v: str, _r: str = "") -> bytes:
            calls.append(t)
            return slow_short_pcm

        synth_slow = ts.build_synth(req_slow, FFMPEG, concurrency=1, max_chars=250, max_chunk_chars=550, pass_rate=True)
        asyncio.run(synth_slow(text, "qwen:longshu_v3.1", "-30%"))
        self.assertEqual(len(calls), 3)

    def test_length_400_bisects_while_moderation_400_fails_fast(self):
        calls: list[str] = []

        def req_too_long(text: str, _voice: str) -> bytes:
            calls.append(text)
            if "甲" in text and "乙" in text:
                raise ts.TtsHttpError(400, "HTTP 400: Input length exceeds limit")
            return _to_pcm(_sine_samples(1.0))

        synth = ts.build_synth(req_too_long, FFMPEG, concurrency=1, max_chars=250, max_chunk_chars=550)
        _mp3, _secs, cues = asyncio.run(synth("甲句内容。乙句内容。", "tide", "+0%"))
        self.assertEqual(calls, ["甲句内容。乙句内容。", "甲句内容。", "乙句内容。"])
        self.assertEqual([c["text"] for c in cues], ["甲句内容。", "乙句内容。"])

        mod_calls: list[str] = []

        def req_moderation(text: str, _voice: str) -> bytes:
            mod_calls.append(text)
            raise ts.TtsHttpError(400, "HTTP 400: DataInspectionFailed Content Exists Risk")

        synth_mod = ts.build_synth(req_moderation, FFMPEG, concurrency=1, max_chars=250, max_chunk_chars=550)
        with self.assertRaises(ts.TtsHttpError):
            asyncio.run(synth_mod("甲句内容。乙句内容。", "tide", "+0%"))
        self.assertEqual(len(mod_calls), 1, "内容审核类 400 绝不能拆块重试")

    def test_written_cues_restores_symbol_readings_after_chunk_synth(self):
        def req(_text: str, _voice: str) -> bytes:
            return _to_pcm(_sine_samples(3.0))

        synth = ts.build_synth(req, FFMPEG, concurrency=1, max_chars=250, max_chunk_chars=550)
        slide = Slide(index=1, script="分辨率是 1024×768。下一步做采样÷2。")
        with tempfile.TemporaryDirectory() as tmp:
            report = tts.run_tts([slide], Path(tmp), voice="stella", synth=synth, verbose=False)
        texts = [c["text"] for c in report.pages[0].cues]
        self.assertEqual(texts, ["分辨率是 1024×768。", "下一步做采样÷2。"])


@unittest.skipUnless(FFMPEG, "没有 ffmpeg")
class TestMp3HeaderAndManifestMeta(unittest.TestCase):
    def test_mpeg_header_duration_matches_mutagen_without_mutagen(self):
        from mutagen.mp3 import MP3

        pcm = _to_pcm(_sine_samples(4.2))
        real_import = builtins.__import__

        def block_mutagen(name, *args, **kwargs):
            if name == "mutagen" or name.startswith("mutagen."):
                raise ImportError("simulated missing mutagen")
            return real_import(name, *args, **kwargs)

        with tempfile.TemporaryDirectory() as tmp:
            for br_label, expected_kbps in (("48k", 48000), ("96k", 96000)):
                mp3 = ts.encode_mp3(pcm, FFMPEG, bitrate=br_label)
                info = MP3(io.BytesIO(mp3)).info
                self.assertAlmostEqual(info.bitrate, expected_kbps, delta=2000)
                true_len = float(info.length)
                mp3_path = Path(tmp) / f"test_{br_label}.mp3"
                mp3_path.write_bytes(mp3)

                with mock.patch("builtins.__import__", side_effect=block_mutagen):
                    est = tts.mp3_seconds(mp3)
                    sr_est, source = speech_rate._read_mp3_seconds(mp3_path)

                self.assertEqual(source, "estimated-bytes")
                self.assertLess(abs(est - true_len) / true_len, 0.02)
                self.assertIsNotNone(sr_est)
                self.assertLess(abs(sr_est - true_len) / true_len, 0.02)

    def test_manifest_records_bitrate_and_preserves_legacy_pages_on_only_pages(self):
        slides = [
            Slide(index=1, script="第一页老课内容。"),
            Slide(index=2, script="第二页需要重合成。"),
        ]

        async def fake_synth(text: str, voice: str, rate: str):
            return b"ID3-FAKE-96K", 1.5, [{"start": 0.0, "end": 1.5, "text": text}]

        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            # 先按 edge 合成一页，确认写入 48 / sentence
            tts.run_tts([slides[0]], out, voice=tts.EDGE_VOICE, synth=fake_synth, verbose=False)
            manifest_path = out / "audio" / "manifest.json"
            m_edge = json.loads(manifest_path.read_text(encoding="utf-8"))
            self.assertEqual(m_edge["items"]["1"]["bitrate"], 48)
            self.assertEqual(m_edge["items"]["1"]["synth_mode"], "sentence")

            # 再按 qwen 合成第 1 页并抹除其元数据模拟历史 48k 清单，验证 only_pages={2} 不篡改老记录
            tts.run_tts([slides[0]], out, voice="qwen:longshu_v3.1", synth=fake_synth, verbose=False)
            m1 = json.loads(manifest_path.read_text(encoding="utf-8"))
            m1["items"]["1"].pop("bitrate", None)
            m1["items"]["1"].pop("synth_mode", None)
            old_item1 = dict(m1["items"]["1"])
            manifest_path.write_text(json.dumps(m1, ensure_ascii=False), encoding="utf-8")

            # 仅重合成第 2 页（使用付费引擎 qwen）
            report = tts.run_tts(
                slides, out, voice="qwen:longshu_v3.1", synth=fake_synth,
                verbose=False, only_pages={2},
            )
            m2 = json.loads(manifest_path.read_text(encoding="utf-8"))
            self.assertEqual(m2["items"]["1"], old_item1, "未重合成的老记录不得被擦写或误标")
            self.assertEqual(m2["items"]["2"]["bitrate"], 96)
            self.assertEqual(m2["items"]["2"]["synth_mode"], "chunk")
            self.assertEqual(report.pages[1].bitrate, 96)
            self.assertEqual(report.pages[1].synth_mode, "chunk")

    def test_preview_voice_cache_key_isolates_paid_engines_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache_dir = Path(tmp) / "preview"

            async def fake_qwen(text: str, voice: str, rate: str):
                return b"ID3-qwen-96k", 1.0, []

            qwen_ep = {
                "engine": "qwen", "key": "sk-ali", "url": qw.DEFAULT_URL,
                "provider": "ali", "name": "百炼", "assigned": True,
            }
            with mock.patch.object(providers, "tts_endpoint", lambda: qwen_ep), \
                    mock.patch.object(qw, "make_synth", lambda *a, **k: fake_qwen), \
                    mock.patch.object(store, "record_call"):
                got = tts.preview_voice("qwen:longshu_v3.1", "试听文本", cache_dir=cache_dir)

            self.assertEqual(got, b"ID3-qwen-96k")
            expected_qwen_hash = hashlib.sha1(
                f"qwen:longshu_v3.1|试听文本|{qw.DEFAULT_URL}|v2-96k".encode("utf-8")
            ).hexdigest()[:16]
            self.assertTrue((cache_dir / f"{expected_qwen_hash}.mp3").is_file())


@unittest.skipUnless(FFMPEG, "没有 ffmpeg")
class TestQaFixesRegression(unittest.TestCase):
    def test_s1_only_pages_cross_voice_preserves_other_pages_voice_and_rate(self):
        import server

        slides = [
            Slide(index=1, script="第一页讲稿。"),
            Slide(index=2, script="第二页讲稿。"),
            Slide(index=3, script="第三页讲稿。"),
        ]
        synth_calls: list[tuple[str, str]] = []

        async def fake_synth(text: str, voice: str, rate: str):
            synth_calls.append((text, voice))
            return b"ID3-FAKE-AUDIO", 1.2, [{"start": 0.0, "end": 1.2, "text": text}]

        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            tts.run_tts(slides, out, voice="qwen:longshu_v3.1", rate="+10%", synth=fake_synth, verbose=False)
            # 用不同音色/语速只重合成第 2 页
            tts.run_tts(slides, out, voice="stella", rate="+0%", synth=fake_synth, verbose=False, only_pages={2})

            manifest = json.loads((out / "audio" / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["items"]["1"]["voice"], "qwen:longshu_v3.1")
            self.assertEqual(manifest["items"]["1"]["rate"], "+10%")
            self.assertEqual(manifest["items"]["2"]["voice"], "stella")
            self.assertEqual(manifest["items"]["2"]["rate"], "+0%")
            self.assertEqual(manifest["items"]["3"]["voice"], "qwen:longshu_v3.1")
            self.assertEqual(manifest["items"]["3"]["rate"], "+10%")

            # 3 页在服务端都必须判定为当前有效音频，切回 qwen 整章重跑仅重合成第 2 页
            for s in slides:
                self.assertTrue(server._audio_current(out, s))
            synth_calls.clear()
            report = tts.run_tts(slides, out, voice="qwen:longshu_v3.1", rate="+10%", synth=fake_synth, verbose=False)
            self.assertEqual(len(synth_calls), 1)
            self.assertEqual(synth_calls[0][0], "第二页讲稿。")
            self.assertEqual(report.cached_pages, 2)

    def test_m1_cache_evicts_lru_by_byte_limit(self):
        calls: list[str] = []
        pcm_48kb = _to_pcm(_sine_samples(1.0))  # 48,000 bytes

        def req(text: str, _voice: str) -> bytes:
            calls.append(text)
            return pcm_48kb

        # 上限 100 KB：最多同时容下 2 个 48 KB 块
        synth = ts.build_synth(req, FFMPEG, concurrency=1, max_chars=250, max_chunk_chars=550, max_cache_bytes=100_000)
        asyncio.run(synth("甲句。", "tide", "+0%"))
        asyncio.run(synth("乙句。", "tide", "+0%"))
        asyncio.run(synth("丙句。", "tide", "+0%"))
        self.assertEqual(calls, ["甲句。", "乙句。", "丙句。"])

        # 此时甲已淘汰，留 [乙, 丙]；访问乙命中并将其移至 LRU 末尾 [丙, 乙]
        calls.clear()
        asyncio.run(synth("乙句。", "tide", "+0%"))
        self.assertEqual(calls, [])

        # 重算甲，应淘汰此时最久未用的丙，留 [乙, 甲]
        asyncio.run(synth("甲句。", "tide", "+0%"))
        self.assertEqual(calls, ["甲句。"])

        calls.clear()
        asyncio.run(synth("乙句。", "tide", "+0%"))
        self.assertEqual(calls, [], "乙刚被访问过，不得被淘汰")
        asyncio.run(synth("丙句。", "tide", "+0%"))
        self.assertEqual(calls, ["丙句。"], "丙应已被按字节上限淘汰")

    def test_m2_length_error_classification_and_no_outer_retry_on_4xx(self):
        false_cases = [
            ts.TtsHttpError(400, "InvalidParameter: rate must be in range [0.5, 2.0]"),
            ts.TtsHttpError(400, "BadRequest: speed must be between 0.25 and 4.0 (max)"),
            ts.TtsHttpError(400, "文本包含非法字符"),
            ts.TtsHttpError(400, "InvalidParameter: model max_tokens exceeded"),
            ts.TtsHttpError(400, "DataInspectionFailed Content Exists Risk"),
        ]
        for err in false_cases:
            self.assertFalse(ts._is_length_http_400(err), f"不应误判为超长: {err}")

        # string_too_long 与 HTTP 413 必须能触发二分成功
        for status, msg in (
            (400, "string_too_long: input must have at most 4096 characters"),
            (413, "Payload Too Large"),
        ):
            calls: list[str] = []

            def req(text: str, _voice: str, st=status, m=msg) -> bytes:
                calls.append(text)
                if "甲" in text and "乙" in text:
                    raise ts.TtsHttpError(st, m)
                return _to_pcm(_sine_samples(1.0))

            synth = ts.build_synth(req, FFMPEG, concurrency=1, max_chars=250, max_chunk_chars=550)
            _mp3, _s, cues = asyncio.run(synth("甲句。乙句。", "tide", "+0%"))
            self.assertEqual(len(calls), 3)
            self.assertEqual([c["text"] for c in cues], ["甲句。", "乙句。"])

        # run_tts 外层遇到永久性 400 仅尝试 1 轮，绝不重跑 3 轮
        outer_calls: list[str] = []

        async def perm_400(text: str, _voice: str, _rate: str):
            outer_calls.append(text)
            raise ts.TtsHttpError(400, "Content Exists Risk")

        with tempfile.TemporaryDirectory() as tmp:
            report = tts.run_tts(
                [Slide(index=1, script="触发审核。")], Path(tmp),
                voice="tide", synth=perm_400, retries=2, retry_wait=0, verbose=False,
            )
        self.assertEqual(report.failed_pages, [1])
        self.assertEqual(len(outer_calls), 1)

    def test_m5_single_sentence_truncated_chunk_is_cached_with_warning(self):
        calls: list[str] = []
        short_pcm = _to_pcm(_sine_samples(2.0))

        def req(text: str, _voice: str) -> bytes:
            calls.append(text)
            return short_pcm

        text = "这" * 70 + "。"
        synth = ts.build_synth(req, FFMPEG, concurrency=1, max_chars=250, max_chunk_chars=550)
        stderr_buf = io.StringIO()
        with mock.patch("sys.stderr", stderr_buf):
            asyncio.run(synth(text, "tide", "+0%"))
            asyncio.run(synth(text, "tide", "+0%"))
        self.assertEqual(len(calls), 1, "单句截断到达最小粒度后应写入缓存，避免重复计费")
        self.assertIn("疑似截断", stderr_buf.getvalue())

    def test_l1_nested_bisect_prefers_budget_exceeded_over_sibling_error(self):
        def req(text: str, _voice: str) -> bytes:
            if "甲" in text and "丁" in text:
                raise ts.TtsHttpError(400, "Input text too long")
            if "甲" in text:
                raise ts.TtsHttpError(400, "Content Exists Risk")
            raise BudgetExceeded("reached budget cap")

        synth = ts.build_synth(req, FFMPEG, concurrency=2, max_chars=250, max_chunk_chars=550)
        with self.assertRaises(BudgetExceeded):
            asyncio.run(synth("甲句。乙句。丙句。丁句。", "tide", "+0%"))

    def test_l4_greedy_fallback_for_many_sentences_preserves_order(self):
        parts = [(f"第{i:03d}句内容示例。", i % 10 == 0) for i in range(500)]
        chunks = ts.group_chunks(parts, 550)
        self.assertGreater(len(chunks), 5)
        self.assertTrue(all(len(c[0]) <= 550 for c in chunks))
        flattened = [item for _, c_parts, _ in chunks for item in c_parts]
        self.assertEqual(flattened, parts)

    def test_l5_oversized_id3_header_and_empty_mp3_consistency(self):
        from mutagen.mp3 import MP3

        pcm = _to_pcm(_sine_samples(3.0))
        mp3 = bytearray(ts.encode_mp3(pcm, FFMPEG, bitrate="96k"))
        true_len = float(MP3(io.BytesIO(bytes(mp3))).info.length)
        # 写入一个远超文件大小的 ID3v2 声明长度（syncsafe 0x10_0000）
        self.assertEqual(mp3[:3], b"ID3")
        mp3[6:10] = bytes([0x04, 0x00, 0x00, 0x00])
        est = tts.estimate_mp3_seconds(bytes(mp3))
        self.assertLess(abs(est - true_len) / true_len, 0.02)

        real_import = builtins.__import__

        def block_mutagen(name, *args, **kwargs):
            if name == "mutagen" or name.startswith("mutagen."):
                raise ImportError("no mutagen")
            return real_import(name, *args, **kwargs)

        with tempfile.TemporaryDirectory() as tmp:
            empty_path = Path(tmp) / "empty.mp3"
            empty_path.write_bytes(b"")
            with mock.patch("builtins.__import__", side_effect=block_mutagen):
                sec, src = speech_rate._read_mp3_seconds(empty_path)
            self.assertEqual((sec, src), (None, "unreadable"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
