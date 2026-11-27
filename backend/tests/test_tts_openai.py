"""通用 OpenAI 兼容 `/audio/speech` 语音合成单元测试（智谱 GLM-TTS / OpenAI / 硅基流动 / 自定义网关）。"""

from __future__ import annotations

import asyncio
import io
import json
import sys
import tempfile
import unittest
import wave
from pathlib import Path
from unittest import mock

_BACKEND = Path(__file__).resolve().parent.parent
_SRC = _BACKEND / "src"
for _p in (_BACKEND, _SRC):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import jobs  # noqa: E402
from lectio import paths, providers, tts, tts_openai as oa  # noqa: E402
from lectio.tts_sentence import TtsHttpError  # noqa: E402

WINDOWS = sys.platform == "win32"


def _fake_wav(seconds: float = 0.25, rate: int = 24000) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        n = int(seconds * rate)
        wf.writeframes(b"\x00\x10" * n)
    return buf.getvalue()


class TestOpenAiTtsHelpers(unittest.TestCase):
    def test_voice_validation_and_engine_routing(self):
        self.assertEqual(tts.engine_of("openai:alloy"), "openai")
        self.assertEqual(tts.engine_of("openai:tongtong"), "openai")
        self.assertEqual(tts.engine_of("openai:FunAudioLLM/CosyVoice2-0.5B:anna"), "openai")
        self.assertTrue(oa.is_openai_voice("openai:tongtong"))
        self.assertTrue(oa.is_openai_voice("openai:FunAudioLLM/CosyVoice2-0.5B:anna"))
        self.assertFalse(oa.is_openai_voice("openai:"))
        self.assertFalse(oa.is_openai_voice("openai:bad voice; rm -rf"))
        self.assertTrue(jobs.valid_voice("openai:tongtong"))
        self.assertTrue(jobs.valid_voice("openai:FunAudioLLM/CosyVoice2-0.5B:alex"))
        self.assertFalse(jobs.valid_voice("openai:bad voice"))

    def test_speech_url_and_defaults(self):
        self.assertEqual(oa.speech_url("https://open.bigmodel.cn/api/paas/v4"), "https://open.bigmodel.cn/api/paas/v4/audio/speech")
        self.assertEqual(oa.speech_url("https://api.openai.com/v1/"), "https://api.openai.com/v1/audio/speech")
        self.assertEqual(oa.speech_url("https://my.proxy/v1/audio/speech"), "https://my.proxy/v1/audio/speech")
        self.assertEqual(oa.default_voice_for("https://open.bigmodel.cn/api/paas/v4", "glm-tts"), "openai:tongtong")
        self.assertEqual(oa.default_voice_for("https://api.siliconflow.cn/v1", "FunAudioLLM/CosyVoice2-0.5B"),
                         "openai:FunAudioLLM/CosyVoice2-0.5B:anna")
        self.assertEqual(oa.default_voice_for("https://api.openai.com/v1", "tts-1"), "openai:alloy")

    def test_parse_rate(self):
        self.assertIsNone(oa.parse_rate(""))
        self.assertIsNone(oa.parse_rate("+0%"))
        self.assertEqual(oa.parse_rate("+20%"), 1.2)
        self.assertEqual(oa.parse_rate("-25%"), 0.75)
        self.assertEqual(oa.parse_rate("+200%"), 2.0)
        self.assertEqual(oa.parse_rate("-90%"), 0.5)

    def test_post_payload_and_wav_to_mp3_fallback(self):
        seen: list[dict] = []

        def fake_req(api_key, url, payload, timeout):
            seen.append(dict(payload))
            if payload["response_format"] == "wav":
                raise TtsHttpError(400, "only mp3 supported")
            return b"FAKE-MP3-BYTES"

        with mock.patch.object(oa, "_request_once", side_effect=fake_req):
            got = oa._post(
                "sk-test",
                "https://api.siliconflow.cn/v1/audio/speech",
                "你好",
                "openai:anna",
                30.0,
                model="FunAudioLLM/CosyVoice2-0.5B",
                rate="+10%",
            )
        self.assertEqual(got, b"FAKE-MP3-BYTES")
        self.assertEqual(len(seen), 2)
        self.assertEqual(seen[0]["model"], "FunAudioLLM/CosyVoice2-0.5B")
        self.assertEqual(seen[0]["voice"], "FunAudioLLM/CosyVoice2-0.5B:anna")
        self.assertEqual(seen[0]["speed"], 1.1)
        self.assertEqual(seen[0]["response_format"], "wav")
        self.assertEqual(seen[1]["response_format"], "mp3")

    def test_make_synth_pipelines_sentences_to_mp3(self):
        calls: list[dict] = []
        sent_texts: list[str] = []
        wav = _fake_wav(0.3)

        def fake_post(api_key, url, text, voice, timeout):
            sent_texts.append(text)
            return wav

        synth = oa.make_synth(
            "sk-zhipu",
            "https://open.bigmodel.cn/api/paas/v4/audio/speech",
            model="glm-tts",
            after=calls.append,
            ffmpeg="fake-ffmpeg",
            post=fake_post,
        )
        pcm = b"\x00\x10" * 4800
        with mock.patch.object(oa, "to_pcm", return_value=pcm), \
                mock.patch("lectio.tts_sentence.encode_mp3", return_value=b"ID3" + b"\x00" * 64), \
                mock.patch("lectio.tts_sentence.mp3_seconds", return_value=0.6):
            mp3, secs, cues = asyncio.run(synth("第一句。第二句。", "openai:tongtong", "+0%"))
        self.assertTrue(mp3.startswith(b"ID3"))
        self.assertAlmostEqual(secs, 0.6)
        self.assertEqual(sent_texts, ["第一句。第二句。"])
        self.assertEqual([c["text"] for c in cues], ["第一句。", "第二句。"])
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["model"], "glm-tts")
        self.assertFalse(calls[0]["price_known"])


class TestProviderOpenAiTts(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._p = mock.patch.object(paths, "STATE_DIR", Path(self._tmp.name) / ".state")
        self._p.start()

    def tearDown(self):
        self._p.stop()
        self._tmp.cleanup()

    def test_tts_engine_of_with_and_without_model(self):
        self.assertEqual(providers.tts_engine_of("https://open.bigmodel.cn/api/paas/v4"), "")
        self.assertEqual(providers.tts_engine_of("https://open.bigmodel.cn/api/paas/v4", "glm-tts"), "openai")
        self.assertEqual(providers.tts_engine_of("https://api.openai.com/v1", "gpt-4o-mini-tts"), "openai")
        self.assertEqual(providers.tts_engine_of("https://dashscope.aliyuncs.com/compatible-mode/v1", ""), "qwen")
        self.assertEqual(providers.tts_engine_of("https://api.deepseek.com/v1", ""), "deepseek")

    @unittest.skipUnless(WINDOWS, "Key 入库依赖 DPAPI")
    def test_zhipu_provider_with_tts_model_endpoint_and_preview(self):
        providers.sync(
            [{
                "id": "p-zhipu",
                "name": "智谱 GLM",
                "baseUrl": "https://open.bigmodel.cn/api/paas/v4",
                "textModel": "glm-4-plus",
                "visionModel": "glm-4v-plus",
                "ttsModel": "glm-tts",
                "thinking": "auto",
            }],
            {"text": "p-zhipu", "vision": "p-zhipu", "tts": "p-zhipu"},
        )
        providers.set_key("p-zhipu", "sk-zhipu-key")
        view = providers.public_view()
        self.assertEqual(view["providers"][0]["ttsModel"], "glm-tts")

        ep = providers.tts_endpoint()
        self.assertEqual(ep["engine"], "openai")
        self.assertEqual(ep["url"], "https://open.bigmodel.cn/api/paas/v4/audio/speech")
        self.assertEqual(ep["model"], "glm-tts")
        self.assertEqual(ep["key"], "sk-zhipu-key")
        self.assertEqual(providers.tts_problem(ep, "openai"), "")
        self.assertIn("OpenAI 兼容语音合成", providers.tts_problem(ep, "qwen"))

        # preview_voice 走通用 OpenAI 兼容引擎
        called: list[tuple[str, str, str]] = []

        def fake_make_synth(key, url, model="", after=None):
            called.append((key, url, model))

            async def _synth(text, voice, rate):
                return b"FAKE-MP3", 1.0, []

            return _synth

        with mock.patch.object(oa, "make_synth", side_effect=fake_make_synth):
            audio = tts.preview_voice("openai:tongtong", "测试试听", cache_dir=Path(self._tmp.name) / "cache")
        self.assertEqual(audio, b"FAKE-MP3")
        self.assertEqual(called, [("sk-zhipu-key", "https://open.bigmodel.cn/api/paas/v4/audio/speech", "glm-tts")])

    @unittest.skipUnless(WINDOWS, "Key 入库依赖 DPAPI")
    def test_zhipu_default_voice_auto_selected_even_after_saving_qwen_voice(self):
        """未显式设置 openai 默认音色时（哪怕已保存过千问默认音色），智谱自动默认用 openai:tongtong 而非 alloy。"""
        providers.set_default_voice("qwen:longxiaochun_v3.1")
        providers.sync(
            [{
                "id": "p-zhipu",
                "name": "智谱 GLM",
                "baseUrl": "https://open.bigmodel.cn/api/paas/v4",
                "textModel": "glm-4-plus",
                "visionModel": "glm-4v-plus",
                "ttsModel": "glm-tts",
                "thinking": "auto",
            }],
            {"text": "p-zhipu", "vision": "p-zhipu", "tts": "p-zhipu"},
        )
        providers.set_key("p-zhipu", "sk-zhipu-key")
        self.assertEqual(providers.default_voice("openai"), "openai:tongtong")
        self.assertEqual(providers.public_view()["defaultVoices"]["openai"], "openai:tongtong")
        self.assertEqual(providers.default_voice("qwen"), "qwen:longxiaochun_v3.1")


if __name__ == "__main__":
    unittest.main(verbosity=2)
