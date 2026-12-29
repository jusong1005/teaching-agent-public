"""千问语音合成（qwen3-tts-flash，2026-11-17 接入，老师定的「语音合成都用千问」）。

不联网、不花钱：HTTP 请求换成假的，返回造出来的 wav。编 MP3、转采样率要 ffmpeg（imageio-ffmpeg 自带），找不到就跳过那几条。
"""

from __future__ import annotations

import asyncio
import importlib.util
import io
import json
import math
import re
import sys
import unittest
import urllib.error
import wave
from array import array
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

_BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_BACKEND / "src"))
sys.path.insert(0, str(_BACKEND))

from lectio import providers, tts, tts_qwen as qw  # noqa: E402
from lectio.video import find_ffmpeg  # noqa: E402

import jobs  # noqa: E402

FFMPEG = find_ffmpeg()
SR = qw.SAMPLE_RATE
WORKSPACE = "https://ws-test123.cn-beijing.maas.aliyuncs.com/compatible-mode/v1"


def tone(speech: float, rate: int = SR, pad: float = 0.2) -> bytes:
    """前后各 `pad` 秒静音，中间 `speech` 秒 440 Hz 正弦，16 位单声道 PCM。"""
    data = array("h", [0] * int(pad * rate))
    data.extend(int(8000 * math.sin(2 * math.pi * 440 * i / rate)) for i in range(int(speech * rate)))
    data.extend([0] * int(pad * rate))
    return data.tobytes()


def wav(pcm: bytes, rate: int = SR) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)
    return buf.getvalue()


class FakeResponse:
    def __init__(self, body: bytes) -> None:
        self.body = body

    def read(self) -> bytes:
        return self.body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class TestVoicesAndPricing(unittest.TestCase):
    def test_engine_and_default(self):
        self.assertEqual(tts.DEFAULT_VOICE, "qwen:longshu_v3.1")
        self.assertEqual(
            tts.ENGINE_DEFAULT_VOICE,
            {"qwen": qw.DEFAULT_VOICE, "deepseek": "stella", "openai": "openai:alloy", "edge": tts.EDGE_VOICE},
        )
        self.assertEqual(tts.engine_of("qwen:longxiaochun_v3.1"), "qwen")
        self.assertEqual(tts.engine_of("stella"), "deepseek")                 # DeepSeek 的 stella 不受千问影响
        self.assertEqual(tts.engine_of(tts.EDGE_VOICE), "edge")
        self.assertEqual(qw.voice_param("qwen:longshu_v3.1"), "longshu_v3.1")
        self.assertTrue(qw.is_qwen_voice("qwen:longanhuan_v3.1"))
        self.assertFalse(qw.is_qwen_voice("longanhuan_v3.1"))
        self.assertTrue(qw.is_legacy_voice("qwen:Elias"))
        self.assertTrue(qw.is_supported_voice("qwen:Elias"))
        self.assertEqual(qw.parse_rate("+20%"), 1.2)
        self.assertEqual(qw.parse_rate("-15%"), 0.85)
        self.assertIsNone(qw.parse_rate("+0%"))

    def test_cost(self):
        self.assertAlmostEqual(qw.token_cost_cny(1_000_000, 0), 1.5)
        self.assertAlmostEqual(qw.token_cost_cny(0, 1_000_000), 12.0)
        self.assertAlmostEqual(qw.cost_cny("讲" * 5000, legacy=True), 0.8)    # 旧版一万计费字符 ¥0.8
        self.assertEqual(qw.billed_chars("数字A1，"), 2 * 2 + 3)

    def test_whitelists_agree(self):
        self.assertEqual(set(jobs.QWEN_VOICES), set(qw.VOICES))
        voices_ts = (_BACKEND.parent / "frontend" / "src" / "lib" / "voices.ts").read_text(encoding="utf-8")
        self.assertEqual(set(re.findall(r"id: '(qwen:[\w.]+)'", voices_ts)), set(qw.VOICES))
        self.assertEqual(set(re.findall(r"id: '(stella|tide)'", voices_ts)), set(tts.DEEPSEEK_VOICES))
        self.assertEqual(set(re.findall(r"id: '(zh-CN-\w+Neural)'", voices_ts)), set(tts.EDGE_VOICES))
        defaults = tts.ENGINE_DEFAULT_VOICE
        for eng, default_v in defaults.items():
            self.assertIn(f"{eng}: '{default_v}'", voices_ts)
        hosts = re.search(r"ALIYUN_HOSTS = \[(.*?)\]", voices_ts)
        self.assertIsNotNone(hosts)
        self.assertEqual(tuple(re.findall(r"'([^']+)'", hosts.group(1))), providers._ALIYUN_HOSTS)
        from lectio import tts_deepseek
        self.assertIn(f"qwen: '{qw.MODEL_NAME}'", voices_ts)
        self.assertIn(f"deepseek: '{tts_deepseek.MODEL_NAME}'", voices_ts)
        for voice in qw.VOICES:
            self.assertTrue(jobs.valid_voice(voice))
        self.assertTrue(jobs.valid_voice("qwen:Elias"))                       # 向后兼容旧音色
        self.assertFalse(jobs.valid_voice("qwen:longshu_v3.1; rm -rf"))
        self.assertFalse(jobs.valid_voice("qwen:Nobody"))
        with mock.patch.object(jobs, "_course_dir", lambda cid: f"/out/{cid}"):
            argv, _ = jobs.build_argv("tts", {"courseId": "课", "voice": "qwen:longxiaochun_v3.1"})
            self.assertEqual(argv[argv.index("--voice") + 1], "qwen:longxiaochun_v3.1")


class TestPost(unittest.TestCase):
    def test_request_and_download(self):
        audio = wav(tone(0.3))
        seen = []

        def urlopen(req, timeout=0):
            seen.append(req)
            if req.get_method() == "POST":
                return FakeResponse(json.dumps({
                    "output": {"audio": {"url": "https://oss.example/a.wav", "data": ""}, "finish_reason": "stop"},
                    "usage": {"input_tokens": 20, "output_tokens": 50, "characters": 12}}).encode())
            return FakeResponse(audio)

        url = "https://ws-test123.cn-beijing.maas.aliyuncs.com" + qw.QWEN_TTS_PATH
        with mock.patch.object(qw.urllib.request, "urlopen", urlopen):
            got, chars = qw._post("sk-x", url, "讲课。", "qwen:longshu_v3.1", 5, rate="+15%")
        self.assertEqual((got, chars), (audio, 12))
        self.assertEqual((chars.input_tokens, chars.output_tokens), (20, 50))
        post = seen[0]
        self.assertEqual(post.full_url, url)
        self.assertEqual(post.get_header("Authorization"), "Bearer sk-x")
        body = json.loads(post.data.decode("utf-8"))
        self.assertEqual(body, {
            "model": "qwen-audio-3.1-tts-flash",
            "input": {"text": "讲课。", "voice": "longshu_v3.1", "format": "wav", "sample_rate": 24000, "rate": 1.15},
        })
        self.assertEqual(seen[1].full_url, "https://oss.example/a.wav")

    def test_legacy_voice_routes_to_legacy_endpoint(self):
        audio = wav(tone(0.2))
        seen = []

        def urlopen(req, timeout=0):
            seen.append(req)
            if req.get_method() == "POST":
                return FakeResponse(json.dumps({
                    "output": {"audio": {"url": "https://oss.example/old.wav", "data": ""}},
                    "usage": {"characters": 8}}).encode())
            return FakeResponse(audio)

        url = "https://ws-test123.cn-beijing.maas.aliyuncs.com" + qw.QWEN_TTS_PATH
        with mock.patch.object(qw.urllib.request, "urlopen", urlopen):
            got, chars = qw._post("sk-x", url, "讲课。", "qwen:Elias", 5)
        self.assertEqual((got, chars), (audio, 8))
        self.assertEqual(seen[0].full_url, "https://ws-test123.cn-beijing.maas.aliyuncs.com" + qw.LEGACY_TTS_PATH)
        body = json.loads(seen[0].data.decode("utf-8"))
        self.assertEqual(body["model"], "qwen3-tts-flash")
        self.assertEqual(body["input"]["voice"], "Elias")

    def test_http_error_keeps_status_and_message(self):
        def urlopen(req, timeout=0):
            raise urllib.error.HTTPError(req.full_url, 429, "Too Many", {},
                                         io.BytesIO(b'{"code":"Throttling","message":"Requests rate limit exceeded"}'))

        with mock.patch.object(qw.urllib.request, "urlopen", urlopen):
            with self.assertRaises(qw.TtsHttpError) as ctx:
                qw._post("sk-x", qw.DEFAULT_URL, "讲课。", "qwen:longshu_v3.1", 5)
        self.assertEqual(ctx.exception.status, 429)
        self.assertIn("Throttling", str(ctx.exception))

    def test_http_audio_url_auto_upgrades_to_https(self):
        audio = wav(tone(0.2))
        seen = []

        def urlopen(req, timeout=0):
            seen.append(req.full_url)
            if req.get_method() == "POST":
                return FakeResponse(json.dumps({
                    "output": {"audio": {"url": "http://dashscope-result-bj.oss-cn-beijing.aliyuncs.com/1d/a.wav"}},
                    "usage": {"characters": 6}}).encode())
            return FakeResponse(audio)

        with mock.patch.object(qw.urllib.request, "urlopen", urlopen):
            got, chars = qw._post("sk-x", qw.DEFAULT_URL, "试听。", "qwen:longshu_v3.1", 5)
        self.assertEqual((got, chars), (audio, 6))
        self.assertEqual(seen[1], "https://dashscope-result-bj.oss-cn-beijing.aliyuncs.com/1d/a.wav")

    def test_http_audio_url_falls_back_to_public_http_when_https_fails(self):
        audio = wav(tone(0.2))
        seen = []

        def urlopen(req, timeout=0):
            seen.append(req.full_url)
            if req.get_method() == "POST":
                return FakeResponse(json.dumps({
                    "output": {"audio": {"url": "http://dashscope-result-sh.oss-cn-shanghai.aliyuncs.com/1d/b.wav"}},
                    "usage": {"characters": 6}}).encode())
            if req.full_url.startswith("https://"):
                raise urllib.error.HTTPError(req.full_url, 403, "Forbidden", {}, io.BytesIO(b"SignatureDoesNotMatch"))
            return FakeResponse(audio)

        with mock.patch.object(qw.urllib.request, "urlopen", urlopen):
            got, chars = qw._post("sk-x", qw.DEFAULT_URL, "试听。", "qwen:longshu_v3.1", 5)
        self.assertEqual((got, chars), (audio, 6))
        self.assertEqual(
            seen[1:],
            [
                "https://dashscope-result-sh.oss-cn-shanghai.aliyuncs.com/1d/b.wav",
                "http://dashscope-result-sh.oss-cn-shanghai.aliyuncs.com/1d/b.wav",
            ],
        )

    def test_no_audio_is_an_error(self):
        def urlopen(req, timeout=0):
            return FakeResponse(b'{"output": {"audio": {}}}')

        with mock.patch.object(qw.urllib.request, "urlopen", urlopen):
            with self.assertRaises(RuntimeError):
                qw._post("sk-x", qw.DEFAULT_URL, "讲课。", "qwen:longshu_v3.1", 5)


@unittest.skipUnless(FFMPEG, "没有 ffmpeg")
class TestSynth(unittest.TestCase):
    def setUp(self):
        self.records = []

    def make(self, post):
        return qw.make_synth("sk-x", qw.DEFAULT_URL, after=self.records.append, ffmpeg=FFMPEG,
                             post=post, pace=lambda: None)

    def test_wav_to_pcm(self):
        pcm = tone(0.3)
        self.assertEqual(qw.wav_to_pcm(wav(pcm), FFMPEG), pcm)                # 24 kHz 单声道直接取
        # 流式 WAV 头（chunk size 声明 0x7FFFFFFF）也能安全读取实际字节而不爆内存
        raw_wav = bytearray(wav(pcm))
        raw_wav[40:44] = (0x7FFFFFFF).to_bytes(4, "little")
        self.assertEqual(qw.wav_to_pcm(bytes(raw_wav), FFMPEG), pcm)
        resampled = qw.wav_to_pcm(wav(tone(0.3, rate=16000), rate=16000), FFMPEG)
        self.assertAlmostEqual(len(resampled) / 2 / SR, 0.7, delta=0.02)    # 别的采样率交给 ffmpeg 转成 24 kHz

    def test_sentences_cues_and_cost(self):
        seen_texts: list[str] = []

        def fake_post(key, url, text, voice, timeout):
            seen_texts.append(text)
            return wav(tone(0.8)), qw.TokenUsage(10, input_tokens=40, output_tokens=100)

        synth = self.make(fake_post)
        mp3, seconds, cues = asyncio.run(synth("第一句。第二句。\n\n换段。", "qwen:longshu_v3.1", "+0%"))
        self.assertTrue(mp3)
        self.assertEqual(seen_texts, ["第一句。第二句。\n换段。"])
        self.assertEqual([c["text"] for c in cues], ["第一句。", "第二句。", "换段。"])
        for a, b in zip(cues, cues[1:]):
            self.assertLess(a["start"], a["end"])
            self.assertEqual(a["end"], b["start"])
        self.assertGreater(seconds, 0.7)
        self.assertEqual(len(self.records), 1)
        self.assertTrue(self.records[0]["ok"] and self.records[0]["model"] == "qwen-audio-3.1-tts-flash")
        # 整页一次请求，按服务端返回的 input_tokens / output_tokens 精确算账
        expected_one = round(qw.token_cost_cny(40, 100), 6)
        self.assertAlmostEqual(sum(r["cost_cny"] for r in self.records), expected_one, places=6)
        self.assertEqual(self.records[0]["prompt_tokens"], 40)
        self.assertEqual(self.records[0]["completion_tokens"], 100)

    def test_throttled_429_is_retried(self):
        calls = []

        def flaky(*_args):
            calls.append(1)
            if len(calls) == 1:
                raise qw.TtsHttpError(429, "千问语音合成 HTTP 429：Throttling")
            return wav(tone(0.3)), 0

        synth = self.make(flaky)
        with mock.patch.object(qw.urllib.request, "urlopen"), mock.patch("time.sleep"):
            _mp3, _s, cues = asyncio.run(synth("一句。", "qwen:Neil", "+0%"))
        self.assertEqual((len(calls), len(cues)), (2, 1))
        self.assertEqual([r["ok"] for r in self.records], [False, True])
        self.assertEqual(self.records[0]["cost_cny"], 0.0)                     # 失败的不计费

    def test_bad_key_is_not_retried(self):
        def refuse(*_args):
            raise qw.TtsHttpError(401, "千问语音合成 HTTP 401：InvalidApiKey")

        synth = self.make(refuse)
        with self.assertRaises(qw.TtsHttpError):
            asyncio.run(synth("一句。", "qwen:Neil", "+0%"))
        self.assertEqual(len(self.records), 1)

    def test_value_error_is_not_retried(self):
        def bad_url(*_args):
            raise ValueError("目标地址不允许指向本机或内网网段")

        synth = self.make(bad_url)
        with self.assertRaises(ValueError):
            asyncio.run(synth("一句。", "qwen:longshu_v3.1", "+0%"))
        self.assertEqual(len(self.records), 1)

    def test_needs_key(self):
        with self.assertRaises(ValueError):
            qw.make_synth("", ffmpeg=FFMPEG)


def endpoint(engine: str, key: str = "sk-test", url: str = "https://h/api", name: str = "某家",
             assigned: bool = True) -> dict:
    """`providers.tts_endpoint()` 的返回值，给打桩用。"""
    return {"engine": engine, "key": key, "url": url, "provider": "p", "name": name, "assigned": assigned}


class TestEndpoint(unittest.TestCase):
    """语音合成用哪家：以「模型分配 → 语音合成」为准，没分配过才自己找。"""

    def patch(self, items: dict, tts_role: str = "", env: dict | None = None):
        roles = {"text": "", "vision": "", "tts": tts_role}
        stack = [
            mock.patch.object(providers, "_load", lambda: {"providers": items, "roles": roles}),
            mock.patch.object(providers, "_key_of", lambda item: item.get("key", "")),
            mock.patch.dict(providers.os.environ, env or {}, clear=False),
        ]
        for p in stack:
            p.start()
            self.addCleanup(p.stop)
        for name in (providers.API_KEY_ENV, "DEEPSEEK_API_KEY"):
            if name not in (env or {}):
                providers.os.environ.pop(name, None)

    def test_engine_of_host(self):
        self.assertEqual(providers.tts_engine_of(WORKSPACE), "qwen")
        self.assertEqual(
            providers.tts_engine_of("http://ws-test123.cn-beijing.maas.aliyuncs.com/compatible-mode/v1"),
            "qwen",
        )
        self.assertEqual(
            providers._tts_url("qwen", "http://ws-test123.cn-beijing.maas.aliyuncs.com/compatible-mode/v1"),
            "https://ws-test123.cn-beijing.maas.aliyuncs.com" + qw.QWEN_TTS_PATH,
        )
        self.assertEqual(providers.tts_engine_of("https://dashscope.aliyuncs.com/compatible-mode/v1"), "qwen")
        self.assertEqual(providers.tts_engine_of("http://dashscope.aliyuncs.com/compatible-mode/v1"), "qwen")
        self.assertEqual(providers.tts_engine_of("https://dashscope-intl.aliyuncs.com/compatible-mode/v1"), "qwen")
        self.assertEqual(providers.tts_engine_of("https://api.deepseek.com/v1"), "deepseek")
        self.assertEqual(providers.tts_engine_of("http://api.deepseek.com/v1"), "deepseek")
        self.assertEqual(providers.tts_engine_of("https://api.moonshot.cn/v1"), "")
        self.assertEqual(providers.tts_engine_of("https://evil.example/maas.aliyuncs.com/v1"), "")
        self.assertEqual(providers.tts_engine_of("https://notmaas.aliyuncs.com.evil.example/v1"), "")
        self.assertEqual(providers.tts_engine_of("dashscope.aliyuncs.com"), "")

    def test_assigned_workspace_host_is_kept(self):
        self.patch({"a": {"baseUrl": "https://api.deepseek.com/v1", "key": "sk-ds"},
                    "b": {"name": "阿里云百炼", "baseUrl": WORKSPACE, "key": "sk-ali"}}, tts_role="b")
        got = providers.tts_endpoint()
        self.assertEqual((got["engine"], got["key"], got["assigned"]), ("qwen", "sk-ali", True))
        self.assertEqual(got["url"], "https://ws-test123.cn-beijing.maas.aliyuncs.com" + qw.QWEN_TTS_PATH)
        self.assertEqual(providers.tts_problem(got, "qwen"), "")

    def test_assigned_beats_the_others(self):
        from lectio.tts_deepseek import DEEPSEEK_TTS_URL

        self.patch({"b": {"baseUrl": WORKSPACE, "key": "sk-ali"},
                    "a": {"baseUrl": "https://api.deepseek.com/v1", "key": "sk-ds"}}, tts_role="a")
        got = providers.tts_endpoint()
        self.assertEqual((got["engine"], got["key"], got["url"]), ("deepseek", "sk-ds", DEEPSEEK_TTS_URL))
        problem = providers.tts_problem(got, "qwen")             # 千问音色配 DeepSeek：报错，不偷偷换
        self.assertIn("千问语音合成", problem)
        self.assertIn("语音合成", problem)

    def test_assigned_without_key_is_not_replaced(self):
        self.patch({"b": {"name": "阿里云百炼", "baseUrl": WORKSPACE, "key": ""},
                    "a": {"baseUrl": "https://api.deepseek.com/v1", "key": "sk-ds"}}, tts_role="b")
        got = providers.tts_endpoint()
        self.assertEqual((got["engine"], got["key"], got["assigned"]), ("qwen", "", True))
        self.assertIn("「阿里云百炼」，它还没填 Key", providers.tts_problem(got, "qwen"))

    def test_assigned_provider_cannot_speak(self):
        self.patch({"k": {"name": "Kimi", "baseUrl": "https://api.moonshot.cn/v1", "key": "sk-k"},
                    "b": {"baseUrl": WORKSPACE, "key": "sk-ali"}}, tts_role="k")
        got = providers.tts_endpoint()
        self.assertEqual((got["engine"], got["key"]), ("", ""))
        self.assertIn("「Kimi」做不了语音合成", providers.tts_problem(got, "qwen"))

    def test_unassigned_falls_back_qwen_first(self):
        self.patch({"a": {"baseUrl": "https://api.deepseek.com/v1", "key": "sk-ds"},
                    "b": {"baseUrl": "https://dashscope.aliyuncs.com/compatible-mode/v1", "key": "sk-ali"}})
        got = providers.tts_endpoint()
        self.assertEqual((got["engine"], got["key"], got["url"], got["assigned"]),
                         ("qwen", "sk-ali", qw.DEFAULT_URL, False))

    def test_assignment_to_a_removed_provider_falls_back(self):
        self.patch({"a": {"baseUrl": "https://api.deepseek.com/v1", "key": "sk-ds"}}, tts_role="gone")
        self.assertEqual(providers.tts_endpoint()["engine"], "deepseek")

    def test_env(self):
        self.patch({}, env={providers.API_KEY_ENV: "sk-env"})
        got = providers.tts_endpoint()
        self.assertEqual((got["engine"], got["key"], got["url"]), ("qwen", "sk-env", qw.DEFAULT_URL))

    def test_nothing(self):
        self.patch({"c": {"baseUrl": "https://evil.example/maas.aliyuncs.com/v1", "key": "sk-x"}})
        got = providers.tts_endpoint()
        self.assertEqual(got["engine"], "")
        self.assertIn("语音合成还没配好", providers.tts_problem(got, ""))

    def test_builtin_edge_assigned_needs_no_key(self):
        self.patch({"k": {"name": "Kimi", "baseUrl": "https://api.moonshot.cn/v1", "key": "sk-k"}},
                   tts_role=providers.EDGE_PROVIDER_ID)
        got = providers.tts_endpoint()
        self.assertEqual((got["engine"], got["key"], got["provider"], got["assigned"]),
                         ("edge", "", providers.EDGE_PROVIDER_ID, True))
        self.assertEqual(providers.tts_problem(got, ""), "")
        self.assertEqual(providers.tts_problem(got, "edge"), "")
        self.assertIn("edge-tts", providers.tts_problem(got, "qwen"))


class TestCliPicksQwen(unittest.TestCase):
    def setUp(self):
        spec = importlib.util.spec_from_file_location("ta_cli_for_qwen_tests", _BACKEND / "cli.py")
        assert spec and spec.loader
        self.cli = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.cli)
        self.args = SimpleNamespace(voice="qwen:longxiaochun_v3.1", budget_cny=1.0, tts_rate="+0%")

    def test_nothing_assigned(self):
        with mock.patch.object(providers, "tts_endpoint", lambda: endpoint("", key="", url="", assigned=False)):
            synth, problem = self.cli._tts_synth(self.args, None, "run", "课")
        self.assertIsNone(synth)
        self.assertIn("语音合成", problem)

    def test_voice_must_match_assignment(self):
        with mock.patch.object(providers, "tts_endpoint", lambda: endpoint("deepseek", name="DeepSeek")):
            synth, problem = self.cli._tts_synth(self.args, None, "run", "课")
        self.assertIsNone(synth)
        self.assertIn("「DeepSeek」", problem)

    def test_with_key(self):
        seen = {}

        def fake_make(key, url, **kwargs):
            seen.update(key=key, url=url, **kwargs)
            return "SYNTH"

        with mock.patch.object(providers, "tts_endpoint", lambda: endpoint("qwen", "sk-ali")), \
                mock.patch.object(qw, "make_synth", fake_make):
            synth, problem = self.cli._tts_synth(self.args, None, "run", "课")
        self.assertEqual((synth, problem), ("SYNTH", ""))
        self.assertEqual((seen["key"], seen["url"]), ("sk-ali", "https://h/api"))
        self.assertTrue(callable(seen["before"]) and callable(seen["after"]))   # 记账、查费用上限
        self.assertIn("龙小淳", self.cli._tts_label(self.args))

    def test_no_voice_uses_the_assigned_default(self):
        from lectio import tts_deepseek as ds

        self.args.voice = ""
        with mock.patch.object(providers, "tts_endpoint", lambda: endpoint("deepseek", "sk-ds")), \
                mock.patch.object(ds, "make_synth", lambda *a, **k: "DS"):
            synth, problem = self.cli._tts_synth(self.args, None, "run", "课")
        self.assertEqual((synth, problem, self.args.voice), ("DS", "", "stella"))

    def test_all_audio_failed_returns_nonzero(self):
        import contextlib
        import tempfile
        from pathlib import Path
        from types import SimpleNamespace

        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "测试章"
            scripts_dir = out_dir / "讲稿"
            scripts_dir.mkdir(parents=True)
            (scripts_dir / "page_001.md").write_text("# 第1页\n\n测试讲稿内容。", encoding="utf-8")

            failed_report = SimpleNamespace(
                pages=[SimpleNamespace(page=1, path="", seconds=0.0, chars=6, pauses=0, error="下载失败：mock error", cached=False, hash="", cues=[])],
                failed_pages=[1],
                total_seconds=0.0,
                spoken_chars=0,
                cached_pages=0,
                seconds=0.2,
                voice="qwen:longshu_v3.1",
                rate="+0%",
            )
            self.assertTrue(self.cli._all_audio_failed(failed_report))
            self.assertEqual(self.cli._first_audio_error(failed_report), "下载失败：mock error")

            args = SimpleNamespace(
                tts_only=str(out_dir),
                run_id="test-all-fail",
                voice="qwen:longshu_v3.1",
                tts_rate="+0%",
                tts_concurrency=1,
                pronounce=None,
                speech_rate=244.0,
                pages="",
                no_subtitles=True,
                video=False,
                then_video=False,
                budget=0.0,
            )
            err_buf = io.StringIO()
            with (
                mock.patch.object(self.cli, "_tts_synth", return_value=(lambda *a, **k: None, "")),
                mock.patch.object(self.cli.ta_tts, "run_tts", return_value=failed_report),
                mock.patch.object(self.cli.ta_io, "write_audio", return_value={"audio_dir": str(out_dir / "audio"), "audio_md": str(out_dir / "音频清单.md")}),
                contextlib.redirect_stderr(err_buf),
            ):
                rc = self.cli._run_tts_only(args, verbose=False)
            self.assertEqual(rc, 1)
            self.assertIn("下载失败：mock error", err_buf.getvalue())


class TestServerPreview(unittest.TestCase):
    def setUp(self):
        import test_server

        self.case = test_server.ServerTestCase()
        self.case.setUp()
        self.addCleanup(self.case.tearDown)
        self.client = self.case.client

    def test_follows_the_assignment(self):
        import server

        with mock.patch.object(server.providers_mod, "tts_endpoint",
                               lambda: endpoint("", key="", url="", assigned=False)):
            response = self.client.post("/api/tts/preview", json={"text": "你好"})
        self.assertEqual(response.status_code, 400)
        self.assertIn("语音合成", response.get_json()["message"])

        with mock.patch.object(server.providers_mod, "tts_endpoint", lambda: endpoint("deepseek", name="DeepSeek")):
            response = self.client.post("/api/tts/preview", json={"text": "你好", "voice": "qwen:Maia"})
        self.assertEqual(response.status_code, 400)
        self.assertIn("「DeepSeek」", response.get_json()["message"])

        async def fake(text, voice, rate):
            return b"ID3qwen", 0.5, []

        seen = {}

        def fake_make(key, url, **kwargs):
            seen.update(key=key, url=url)
            return fake

        with mock.patch.object(server.providers_mod, "tts_endpoint", lambda: endpoint("qwen", "sk-ali")), \
                mock.patch.object(qw, "make_synth", fake_make):
            response = self.client.post("/api/tts/preview", json={"text": "你好", "voice": "qwen:Maia"})
            self.assertEqual((response.status_code, response.data), (200, b"ID3qwen"))
            self.assertEqual(seen, {"key": "sk-ali", "url": "https://h/api"})
            seen.clear()
            response = self.client.post("/api/tts/preview", json={"text": "你好"})   # 不传音色：用这家的默认音色
            self.assertEqual((response.status_code, seen["key"]), (200, "sk-ali"))

    def test_run_settings_accept_qwen_voice(self):
        response = self.client.post("/api/courses/测试课/run-settings", json={"voice": "qwen:longanhuan_v3.1"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.client.get("/api/courses/测试课/run-settings").get_json()["voice"], "qwen:longanhuan_v3.1")
        self.assertEqual(self.client.post("/api/courses/测试课/run-settings", json={"voice": "qwen:Nobody"}).status_code, 400)


if __name__ == "__main__":
    unittest.main()
