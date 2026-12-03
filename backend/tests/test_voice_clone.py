"""声音复刻（阿里云百炼 `voice-enrollment` → `qwen-audio-3.1-tts-flash`）离线单元测试。"""

from __future__ import annotations

import io
import math
import sys
import tempfile
import unittest
import wave
from array import array
from pathlib import Path
from unittest import mock

_BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_BACKEND / "src"))
sys.path.insert(0, str(_BACKEND))

from lectio import paths, providers, store, tts, tts_qwen as qw, voice_clone as vc  # noqa: E402
from lectio.video import find_ffmpeg  # noqa: E402

import jobs  # noqa: E402
import server  # noqa: E402

FFMPEG = find_ffmpeg()
SAMPLE_VID = "qwen-audio-3.1-tts-flash-t1vf5609-002d1f07dae94ccfa8eecfa6bc2646ed"
SAMPLE_VOICE = f"qwen:{SAMPLE_VID}"
WORKSPACE_TTS_URL = "https://ws-demo123.cn-beijing.maas.aliyuncs.com" + qw.QWEN_TTS_PATH


def make_wav(seconds: float, *, rate: int = 16000, amplitude: int = 8000, channels: int = 1) -> bytes:
    n = int(seconds * rate)
    samples = array("h")
    for i in range(n):
        v = int(amplitude * math.sin(2 * math.pi * 440 * i / rate)) if amplitude else 0
        for _ in range(channels):
            samples.append(v)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(samples.tobytes())
    return buf.getvalue()


class TestClonedVoiceValidation(unittest.TestCase):
    def test_cloned_voice_allowlist_and_routing(self):
        self.assertTrue(qw.is_cloned_voice(SAMPLE_VOICE))
        self.assertTrue(qw.is_qwen_voice(SAMPLE_VOICE))
        self.assertTrue(qw.is_supported_voice(SAMPLE_VOICE))
        self.assertEqual(tts.engine_of(SAMPLE_VOICE), "qwen")
        self.assertEqual(qw.voice_param(SAMPLE_VOICE), SAMPLE_VID)
        self.assertTrue(jobs.valid_voice(SAMPLE_VOICE))
        self.assertTrue(tts._voice_supports_rate(SAMPLE_VOICE))

        # 非法或注入字符串仍必须严格拦截
        self.assertFalse(qw.is_cloned_voice("qwen:Nobody"))
        self.assertFalse(qw.is_cloned_voice("qwen:qwen-audio-3.1-tts-flash-abc;rm"))
        self.assertFalse(jobs.valid_voice("qwen:Nobody"))
        self.assertFalse(jobs.valid_voice("qwen:qwen-audio-3.1-tts-flash-abc;rm"))

    def test_customization_url_and_prefix(self):
        self.assertEqual(
            vc.customization_url("https://ws-demo123.cn-beijing.maas.aliyuncs.com/compatible-mode/v1"),
            "https://ws-demo123.cn-beijing.maas.aliyuncs.com/api/v1/services/audio/tts/customization",
        )
        self.assertEqual(
            vc.customization_url(WORKSPACE_TTS_URL),
            "https://ws-demo123.cn-beijing.maas.aliyuncs.com/api/v1/services/audio/tts/customization",
        )
        prefix = vc.make_prefix("张老师授课声")
        self.assertRegex(prefix, r"^[a-z0-9]{1,10}$")


@unittest.skipUnless(FFMPEG, "需要 ffmpeg 才能测试音频转码标准化")
class TestNormalizeAudio(unittest.TestCase):
    def test_transcodes_stereo_16k_to_mono_24k_wav(self):
        raw = make_wav(4.0, rate=16000, amplitude=7000, channels=2)
        wav_bytes, dur = vc.normalize_sample_audio(raw, "sample.wav", ffmpeg=FFMPEG)
        self.assertAlmostEqual(dur, 4.0, delta=0.2)
        with wave.open(io.BytesIO(wav_bytes), "rb") as w:
            self.assertEqual(w.getnchannels(), 1)
            self.assertEqual(w.getframerate(), 24000)
            self.assertEqual(w.getsampwidth(), 2)

    def test_rejects_short_and_silent_audio(self):
        with self.assertRaisesRegex(ValueError, "太短"):
            vc.normalize_sample_audio(make_wav(1.5, amplitude=7000), "short.wav", ffmpeg=FFMPEG)
        with self.assertRaisesRegex(ValueError, "没有检测到人声"):
            vc.normalize_sample_audio(make_wav(4.0, amplitude=0), "silent.wav", ffmpeg=FFMPEG)
        with self.assertRaisesRegex(ValueError, "不支持的音频格式"):
            vc.normalize_sample_audio(b"hello", "bad.exe", ffmpeg=FFMPEG)


class TestVoiceCloneLifecycle(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self._p_db = mock.patch.object(paths, "STATE_DIR", Path(self._tmp.name))
        self._p_db.start()
        self._ep = {
            "engine": "qwen",
            "key": "sk-test-aliyun",
            "url": WORKSPACE_TTS_URL,
            "model": "",
            "provider": "p-dashscope",
            "name": "阿里云百炼",
            "assigned": True,
        }

    def tearDown(self) -> None:
        self._p_db.stop()
        self._tmp.cleanup()

    def test_create_poll_rename_sync_delete_and_default_fallback(self):
        calls: list[dict] = []
        poll_count = {"n": 0}

        def fake_post(api_key: str, url: str, payload: dict, timeout: float) -> dict:
            calls.append({"api_key": api_key, "url": url, "payload": payload})
            action = payload["input"]["action"]
            if action == "create_voice":
                self.assertEqual(payload["model"], "voice-enrollment")
                self.assertEqual(payload["input"]["target_model"], qw.MODEL_NAME)
                self.assertTrue(payload["input"]["audio"].startswith("data:audio/wav;base64,"))
                return {"output": {"voice_id": SAMPLE_VID, "status": "DEPLOYING"}}
            if action == "query_voice":
                poll_count["n"] += 1
                status = "DEPLOYING" if poll_count["n"] == 1 else "OK"
                return {
                    "output": {
                        "voice_id": SAMPLE_VID,
                        "target_model": qw.MODEL_NAME,
                        "status": status,
                        "gmt_create": "2026-11-27 10:00:00",
                    }
                }
            if action == "list_voice":
                return {
                    "output": {
                        "voice_list": [
                            {
                                "voice_id": SAMPLE_VID,
                                "target_model": qw.MODEL_NAME,
                                "status": "OK",
                                "gmt_create": "2026-11-27 10:00:00",
                            },
                            {
                                "voice_id": "cosyvoice-v2-other-1234567890",
                                "target_model": "cosyvoice-v2",
                                "status": "OK",
                                "gmt_create": "2026-11-26 10:00:00",
                            },
                        ],
                        "total_count": 2,
                    }
                }
            if action == "delete_voice":
                return {"output": {}}
            raise AssertionError(f"unexpected action {action}")

        wav_bytes = make_wav(5.0, rate=24000, amplitude=8000)
        with (
            mock.patch.object(providers, "tts_endpoint", return_value=self._ep),
            mock.patch.object(vc, "normalize_sample_audio", return_value=(wav_bytes, 5.0)),
        ):
            res = vc.create_cloned_voice(
                wav_bytes, "mine.wav", "张老师讲课声", set_default=True,
                post_json=fake_post, sleep_fn=lambda _: None,
            )
            self.assertEqual(res["voice"]["id"], SAMPLE_VOICE)
            self.assertEqual(res["voice"]["name"], "张老师讲课声")
            self.assertEqual(providers.default_voice("qwen"), SAMPLE_VOICE)
            self.assertEqual(qw.voice_label(SAMPLE_VOICE), "张老师讲课声")
            self.assertEqual(poll_count["n"], 2)

            # 重命名
            renamed = vc.rename_cloned_voice(SAMPLE_VOICE, "王老师课堂声")
            self.assertEqual(renamed["voice"]["name"], "王老师课堂声")
            self.assertEqual(qw.voice_label(SAMPLE_VOICE), "王老师课堂声")

            # 同步云端：保留本地中文名并过滤不兼容的 cosyvoice-v2 音色
            synced = vc.sync_remote_voices(post_json=fake_post)
            self.assertEqual(len(synced["voices"]), 1)
            self.assertEqual(synced["voices"][0]["name"], "王老师课堂声")
            self.assertEqual(synced["added"], 0)

            # 删除：删掉默认音色后自动回退到内置默认音色
            deleted = vc.delete_cloned_voice(SAMPLE_VOICE, post_json=fake_post)
            self.assertTrue(deleted["deleted"])
            self.assertEqual(deleted["voices"], [])
            self.assertEqual(providers.default_voice("qwen"), qw.DEFAULT_VOICE)

    def test_create_fails_when_undeployed(self):
        def fake_post(_key, _url, payload, _timeout):
            if payload["input"]["action"] == "create_voice":
                return {"output": {"voice_id": SAMPLE_VID}}
            return {"output": {"voice_id": SAMPLE_VID, "status": "UNDEPLOYED"}}

        with (
            mock.patch.object(providers, "tts_endpoint", return_value=self._ep),
            mock.patch.object(vc, "normalize_sample_audio", return_value=(b"RIFF", 5.0)),
        ):
            with self.assertRaisesRegex(RuntimeError, "质量审核"):
                vc.create_cloned_voice(b"RIFF", "x.wav", "测试", post_json=fake_post, sleep_fn=lambda _: None)

    def test_server_voice_clone_endpoints(self):
        client = server.app.test_client()
        wav_bytes = make_wav(4.0, rate=24000, amplitude=8000)

        def fake_post(_key, _url, payload, _timeout):
            action = payload["input"]["action"]
            if action == "create_voice":
                return {"output": {"voice_id": SAMPLE_VID}}
            if action == "query_voice":
                return {"output": {"voice_id": SAMPLE_VID, "target_model": qw.MODEL_NAME, "status": "OK"}}
            if action == "list_voice":
                return {"output": {"voice_list": [{"voice_id": SAMPLE_VID, "target_model": qw.MODEL_NAME, "status": "OK"}], "total_count": 1}}
            if action == "delete_voice":
                return {"output": {}}
            return {}

        with (
            mock.patch.object(providers, "tts_endpoint", return_value=self._ep),
            mock.patch.object(vc, "_http_post_json", side_effect=fake_post),
            mock.patch.object(vc, "normalize_sample_audio", return_value=(wav_bytes, 4.0)),
        ):
            r1 = client.post(
                "/api/voices/clones",
                data={"name": "我的声音", "setDefault": "true", "file": (io.BytesIO(wav_bytes), "rec.webm")},
                content_type="multipart/form-data",
            )
            self.assertEqual(r1.status_code, 201)
            body = r1.get_json()
            self.assertEqual(body["voice"]["id"], SAMPLE_VOICE)
            self.assertEqual(body["providers"]["defaultVoices"]["qwen"], SAMPLE_VOICE)

            r2 = client.get("/api/voices/clones?sync=1")
            self.assertEqual(r2.status_code, 200)
            self.assertEqual(len(r2.get_json()["voices"]), 1)

            r3 = client.post(f"/api/voices/clones/{SAMPLE_VOICE}/rename", json={"name": "授课女声"})
            self.assertEqual(r3.status_code, 200)
            self.assertEqual(r3.get_json()["voice"]["name"], "授课女声")

            r4 = client.post(f"/api/voices/clones/{SAMPLE_VOICE}/delete")
            self.assertEqual(r4.status_code, 200)
            self.assertEqual(r4.get_json()["voices"], [])

    def test_local_sample_endpoint_reads_audio_and_rejects_bad_files(self):
        client = server.app.test_client()
        wav_bytes = make_wav(3.2, rate=24000, amplitude=8000)

        with tempfile.TemporaryDirectory() as tmp:
            audio = Path(tmp) / "teacher_sample.wav"
            audio.write_bytes(wav_bytes)
            ppt = Path(tmp) / "slides.pptx"
            ppt.write_bytes(b"PK\x03\x04fake")

            # 合法音频路径：返回音频字节与对应 MIME
            ok = client.post("/api/voices/clones/local-sample", json={"path": str(audio)})
            self.assertEqual(ok.status_code, 200)
            self.assertEqual(ok.mimetype, "audio/wav")
            self.assertEqual(ok.data, wav_bytes)

            # 非音频扩展名：明确拦截
            bad_ext = client.post("/api/voices/clones/local-sample", json={"path": str(ppt)})
            self.assertEqual(bad_ext.status_code, 400)
            self.assertIn("不支持的音频格式", bad_ext.get_json()["message"])

            # 相对路径与不存在路径：拒绝
            rel = client.post("/api/voices/clones/local-sample", json={"path": "relative.wav"})
            self.assertEqual(rel.status_code, 400)
            missing = client.post("/api/voices/clones/local-sample", json={"path": str(Path(tmp) / "missing.mp3")})
            self.assertEqual(missing.status_code, 404)


if __name__ == "__main__":
    unittest.main()
