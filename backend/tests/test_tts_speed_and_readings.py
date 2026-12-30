"""TTS 并发提速、Keep-Alive 复用、单句缓存防重复计费、音色试听与读音扫描修复的单元测试。

不联网、不花钱：HTTP Keep-Alive 用本机回环 HTTP/1.1 服务验证真实复用，其余走假函数或打桩。
"""

from __future__ import annotations

import asyncio
import hashlib
import http.client
import io
import json
import math
import sys
import tempfile
import threading
import unittest
import urllib.error
import wave
from array import array
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

_BACKEND = Path(__file__).resolve().parents[1]
for _p in (_BACKEND / "src", _BACKEND):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from lectio import paths, providers, store, tts, tts_deepseek as ds, tts_qwen as qw, tts_sentence as ts  # noqa: E402
from lectio.models import Slide  # noqa: E402
from lectio.video import find_ffmpeg  # noqa: E402

FFMPEG = find_ffmpeg()
SR = ts.SAMPLE_RATE


def make_pcm(speech: float = 0.25, rate: int = SR, pad: float = 0.08) -> bytes:
    """前后各 `pad` 秒静音，中间 `speech` 秒 440 Hz 正弦，16 位单声道 PCM。"""
    data = array("h", [0] * int(pad * rate))
    data.extend(int(8000 * math.sin(2 * math.pi * 440 * i / rate)) for i in range(int(speech * rate)))
    data.extend([0] * int(pad * rate))
    return data.tobytes()


def make_wav(pcm: bytes, rate: int = SR) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)
    return buf.getvalue()


class _FakeUrlopenResp:
    def __init__(self, body: bytes) -> None:
        self._body = body

    def read(self) -> bytes:
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


# ================================================================ 1. Keep-Alive 连接复用与 OSS 下载独立重试


class _KeepAliveServer:
    """本机 HTTP/1.1 服务：记录收到的请求和新建 TCP 连接的次数。"""

    def __init__(self, responder):
        self.requests: list[tuple[str, str, bytes]] = []
        self.accepted_connections = 0
        self._lock = threading.Lock()
        outer = self

        class Server(ThreadingHTTPServer):
            def get_request(self):
                sock, addr = super().get_request()
                with outer._lock:
                    outer.accepted_connections += 1
                return sock, addr

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def _handle(self, method: str) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length) if length else b""
                with outer._lock:
                    outer.requests.append((method, self.path, body))
                status, payload, close = responder(method, self.path, body, len(outer.requests))
                self.send_response(status)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Length", str(len(payload)))
                if close:
                    self.send_header("Connection", "close")
                    self.close_connection = True
                self.end_headers()
                self.wfile.write(payload)

            def do_POST(self):  # noqa: N802
                self._handle("POST")

            def do_GET(self):  # noqa: N802
                self._handle("GET")

            def log_message(self, *args):
                pass

        self.server = Server(("127.0.0.1", 0), Handler)
        self.base_url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


class TestQwenKeepAliveAndOssRetry(unittest.TestCase):
    def tearDown(self):
        qw.close_connections()

    def test_keepalive_reuses_socket_for_api_and_oss_separately(self):
        audio = make_wav(make_pcm(0.2))
        oss = _KeepAliveServer(lambda m, p, b, n: (200, audio, False))
        self.addCleanup(oss.close)

        def api_responder(method, path, body, n):
            payload = json.dumps({
                "output": {"audio": {"url": f"{oss.base_url}/a-{n}.wav"}},
                "usage": {"characters": 8},
            }).encode("utf-8")
            return 200, payload, False

        api = _KeepAliveServer(api_responder)
        self.addCleanup(api.close)

        api_url = api.base_url + qw.QWEN_TTS_PATH
        self.assertIs(qw.urllib.request.urlopen, qw._ORIG_URLOPEN)
        for i in range(5):
            got, chars = qw._post("sk-test", api_url, f"第{i}句。", "qwen:Elias", 5.0)
            self.assertEqual((got, chars), (audio, 8))

        self.assertEqual(len(api.requests), 5)
        self.assertEqual(len(oss.requests), 5)
        # 同一线程连续发 5 句：API 和 OSS 各自只建 1 条 TCP 连接
        self.assertEqual(api.accepted_connections, 1)
        self.assertEqual(oss.accepted_connections, 1)

    def test_stale_keepalive_connection_reconnects_automatically(self):
        audio = make_wav(make_pcm(0.2))
        created: list[object] = []

        class FakeHTTPSConnection:
            def __init__(self, netloc, timeout=None):
                self.netloc = netloc
                self.timeout = timeout
                self.sock = None
                self.closed = False
                self._idx = len(created)
                created.append(self)

            def request(self, method, target, body=None, headers=None):
                self._method = method

            def getresponse(self):
                # 模拟池中旧连接被远端静默断开，第一次读响应抛 RemoteDisconnected
                if self._idx == 0:
                    raise http.client.RemoteDisconnected("Remote end closed connection")
                payload = (
                    json.dumps({
                        "output": {"audio": {"url": "https://oss.example/ok.wav"}},
                        "usage": {"characters": 6},
                    }).encode("utf-8")
                    if self._method == "POST"
                    else audio
                )
                return mock.MagicMock(status=200, reason="OK", headers={}, will_close=False,
                                      read=lambda: payload)

            def close(self):
                self.closed = True

        with mock.patch.object(qw.http.client, "HTTPSConnection", FakeHTTPSConnection), \
                mock.patch.object(qw.net, "_assert_public_host", lambda _host: None):
            # 预先塞入一条即将断开的旧连接（idx=0）
            qw._conn_pool()[("https", "dashscope.aliyuncs.com")] = FakeHTTPSConnection("dashscope.aliyuncs.com")
            got, chars = qw._post("sk-test", qw.DEFAULT_URL, "讲课。", "qwen:Elias", 5.0)

        self.assertEqual((got, chars), (audio, 6))
        self.assertTrue(created[0].closed, "断开的旧连接应当关闭并驱逐")
        self.assertEqual(len(created), 3, "旧 API 连接失败后重建 1 条新 API 连接 + 1 条 OSS 连接")

    def test_oss_download_retries_independently_without_resending_post(self):
        audio = make_wav(make_pcm(0.2))
        post_calls = 0
        get_calls = 0
        sleeps: list[float] = []

        def urlopen(req, timeout=0):
            nonlocal post_calls, get_calls
            if req.get_method() == "POST":
                post_calls += 1
                return _FakeUrlopenResp(json.dumps({
                    "output": {"audio": {"url": "https://oss.example/flaky.wav"}},
                    "usage": {"characters": 10},
                }).encode("utf-8"))
            get_calls += 1
            if get_calls == 1:
                raise urllib.error.HTTPError(req.full_url, 503, "SlowDown", {}, io.BytesIO(b"busy"))
            if get_calls == 2:
                raise urllib.error.URLError("temporary network glitch")
            return _FakeUrlopenResp(audio)

        with mock.patch.object(qw.urllib.request, "urlopen", urlopen), \
                mock.patch.object(qw.time, "sleep", sleeps.append):
            got, chars = qw._post("sk-test", qw.DEFAULT_URL, "讲课。", "qwen:Elias", 5.0)

        self.assertEqual((got, chars), (audio, 10))
        self.assertEqual(post_calls, 1, "OSS 下载抖动绝不能重发 POST 重复计费")
        self.assertEqual(get_calls, 3, "初次 + 2 次独立下载重试")
        self.assertEqual(sleeps, [0.4, 0.4])

    def test_oss_download_404_is_not_retried(self):
        get_calls = 0

        def urlopen(req, timeout=0):
            nonlocal get_calls
            get_calls += 1
            raise urllib.error.HTTPError(req.full_url, 404, "Not Found", {}, io.BytesIO(b"missing"))

        with mock.patch.object(qw.urllib.request, "urlopen", urlopen), \
                mock.patch.object(qw.time, "sleep") as sleep_mock:
            with self.assertRaises(urllib.error.HTTPError):
                qw._download("https://oss.example/missing.wav", 5.0)

        self.assertEqual(get_calls, 1)
        sleep_mock.assert_not_called()


# ================================================================ 2. Pacer 突发窗口与 429 平滑退避


class TestPacerAndBackoff(unittest.TestCase):
    def test_qwen_default_pace_and_concurrency(self):
        self.assertEqual(qw.PER_MINUTE, 165)
        self.assertEqual(qw.BURST, 2)
        self.assertEqual(qw.SENTENCE_CONCURRENCY, 4)
        self.assertEqual(qw._PACE.burst, 2)

    def test_pacer_default_burst_1_keeps_legacy_spacing(self):
        clock = [10.0]
        slept: list[float] = []

        def fake_sleep(dt: float) -> None:
            slept.append(round(dt, 4))
            clock[0] += dt

        pacer = ts.Pacer(150)  # gap = 0.4s, burst = 1
        with mock.patch.object(ts.time, "monotonic", lambda: clock[0]), \
                mock.patch.object(ts.time, "sleep", fake_sleep):
            pacer()
            pacer()
            pacer()
        self.assertEqual(slept, [0.4, 0.4])

    def test_pacer_burst_2_allows_two_immediate_after_idle(self):
        clock = [100.0]
        slept: list[float] = []
        pacer = ts.Pacer(150, burst=2)  # gap = 0.4s, idle_reset = 1.5s

        with mock.patch.object(ts.time, "monotonic", lambda: clock[0]), \
                mock.patch.object(ts.time, "sleep", lambda dt: slept.append(round(dt, 4))):
            # 冷启动连续 4 个并发请求：前 2 个无需等待，第 3、4 个分别等 0.4s、0.8s
            pacer()
            pacer()
            pacer()
            pacer()
            self.assertEqual(slept, [0.4, 0.8])

            # 仅空闲 1.0s（距上次排期 100.8 只过到 101.8 < 100.8 + 1.5）：不恢复突发额度
            slept.clear()
            clock[0] = 101.8
            pacer()  # 自身不用等，但把 _next 推到 102.2
            pacer()  # 紧随其后必须等 0.4s
            self.assertEqual(slept, [0.4])

            # 空闲超过 1.5s（102.2 + 1.6 = 103.8）：重新获得 2 个突发额度
            slept.clear()
            clock[0] = 103.8
            pacer()
            pacer()
            pacer()
            self.assertEqual(slept, [0.4])

    def test_429_uses_smooth_backoff(self):
        sleeps: list[float] = []
        calls = 0

        def send(_s: str, _v: str) -> tuple[bytes, int]:
            nonlocal calls
            calls += 1
            if calls <= 3:
                raise ts.TtsHttpError(429, "HTTP 429 Throttling")
            return make_pcm(0.2), 4

        req = ts.make_request(
            send,
            lambda s, ok, sec, err, b: {"ok": ok},
            label="千问语音合成",
            retries=3,
            backoff=3.0,
        )
        with mock.patch.object(ts.time, "sleep", sleeps.append):
            pcm = req("测试。", "qwen:Elias")
        self.assertTrue(pcm)
        self.assertEqual(sleeps, [1.5, 3.0, 5.0])


# ================================================================ 3. 单句级 PCM 缓存（防整页重试 3 倍扣费）


@unittest.skipUnless(FFMPEG, "没有 ffmpeg")
class TestSentencePcmCache(unittest.TestCase):
    def test_page_retry_reuses_succeeded_chunks_without_rebilling(self):
        """超长页分为 3 块且最后一块初次失败触发 run_tts 整页重试时，前 2 块命中缓存不二次计费。"""
        billed_records: list[dict] = []
        sent_counts: dict[str, int] = {}
        fail_last = True

        # 3 段共 6 句（每句约 205 字、每段约 410 字），超过 550 上限，按段落均衡分成 3 块
        paragraphs = [
            f"第{p}段第一句{'文' * 195}。第{p}段第二句{'字' * 195}。"
            for p in (1, 2, 3)
        ]
        script = "\n\n".join(paragraphs)
        wav_60s = make_wav(make_pcm(60.0))

        def fake_post(_key, _url, text, _voice, _timeout):
            nonlocal fail_last
            sent_counts[text] = sent_counts.get(text, 0) + 1
            if "第3段" in text and fail_last:
                raise qw.TtsHttpError(503, "千问语音合成 HTTP 503：ServiceUnavailable")
            return wav_60s, 10

        def on_after(rec: dict) -> None:
            billed_records.append(rec)
            # 第 3 块走完本轮全部重试（1 + RETRIES 次）后，下一轮整页重试恢复正常
            failed_last_calls = sum(v for k, v in sent_counts.items() if "第3段" in k)
            if not rec["ok"] and failed_last_calls >= qw.RETRIES + 1:
                nonlocal fail_last
                fail_last = False

        synth = qw.make_synth(
            "sk-test",
            after=on_after,
            ffmpeg=FFMPEG,
            concurrency=4,
            post=fake_post,
            pace=lambda: None,
        )
        slides = [Slide(index=1, script=script)]

        with tempfile.TemporaryDirectory() as tmp, mock.patch("time.sleep"):
            report = tts.run_tts(
                slides, Path(tmp), voice="qwen:Elias", synth=synth,
                concurrency=1, retries=2, retry_wait=0, verbose=False,
            )

        self.assertEqual(report.failed_pages, [])
        self.assertEqual(len(report.pages[0].cues), 6)
        self.assertEqual(len(sent_counts), 3)
        for chunk_text, count in sent_counts.items():
            if "第3段" in chunk_text:
                self.assertEqual(count, qw.RETRIES + 2, "仅最后一块在整页重试时真正重发")
            else:
                self.assertEqual(count, 1, "前序成功块在整页重试时必须命中块级缓存")

        paid = [r for r in billed_records if r["ok"]]
        self.assertEqual(len(paid), 3, "整页 3 块最终只应成功计费 3 笔")

    def test_sentence_cache_evicts_oldest_when_exceeding_limit(self):
        calls: list[str] = []

        def req(sentence: str, _voice: str) -> bytes:
            calls.append(sentence)
            return make_pcm(0.2)

        synth = ts.build_synth(req, FFMPEG, concurrency=1, max_chars=250, max_cache_entries=2)
        asyncio.run(synth("甲句。乙句。丙句。", "qwen:Elias", "+0%"))
        self.assertEqual(calls, ["甲句。", "乙句。", "丙句。"])

        # 缓存上限 2：最早的「甲句。」已被淘汰，「乙句。」「丙句。」仍在缓存中
        calls.clear()
        asyncio.run(synth("乙句。丙句。甲句。", "qwen:Elias", "+0%"))
        self.assertEqual(calls, ["甲句。"])


# ================================================================ 4. edge_synth 分段并发 + preview_voice


class TestEdgeSynthConcurrencyAndPreview(unittest.TestCase):
    def test_edge_synth_runs_chunks_concurrently_and_preserves_order(self):
        active = 0
        max_active = 0

        async def fake_once(chunk: str, voice: str, rate: str):
            nonlocal active, max_active
            active += 1
            max_active = max(max_active, active)
            await asyncio.sleep(0.03)
            active -= 1
            idx = int(chunk[1])
            data = bytes([idx]) * 6000  # 恰好 1.0 秒（6000 B/s）
            return data, 1.0, [{"start": 0.1, "end": 0.9, "text": chunk.strip()}]

        # 4 段，每段 ~200 字（超过 MAX_SYNTH_CHARS=250 会按句切分成 4 段）
        long_text = "".join(f"第{i}段" + "内" * 180 + "。" for i in range(1, 5))
        with mock.patch.object(tts, "_synth_once", fake_once):
            blob, seconds, cues = asyncio.run(tts.edge_synth(long_text, tts.EDGE_VOICE, "+0%"))

        self.assertEqual(max_active, 3, "edge_synth 应以 Semaphore(3) 并发合成各分段")
        self.assertAlmostEqual(seconds, 4.0, places=2)
        self.assertEqual([blob[i * 6000] for i in range(4)], [1, 2, 3, 4], "音频字节必须按原分段顺序拼接")
        self.assertEqual([round(c["start"], 2) for c in cues], [0.1, 1.1, 2.1, 3.1])
        self.assertEqual([round(c["end"], 2) for c in cues], [0.9, 1.9, 2.9, 3.9])

    def test_preview_voice_caching_and_all_engines(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache_dir = Path(tmp) / "preview-cache"

            # 1) Edge 分支 + 默认文案 + 缓存命中
            edge_calls: list[tuple[str, str]] = []

            async def fake_edge(text: str, voice: str, rate: str):
                edge_calls.append((text, voice))
                return b"ID3-edge-mp3", 1.0, []

            no_ep = {"engine": "", "key": "", "url": "", "provider": "", "name": "", "assigned": False}
            with mock.patch.object(providers, "tts_endpoint", lambda: no_ep), \
                    mock.patch.object(tts, "edge_synth", fake_edge):
                first = tts.preview_voice("", "", cache_dir=cache_dir)
                second = tts.preview_voice(tts.EDGE_VOICE, tts.DEFAULT_PREVIEW_TEXT, cache_dir=cache_dir)

            self.assertEqual(first, b"ID3-edge-mp3")
            self.assertEqual(second, b"ID3-edge-mp3")
            self.assertEqual(edge_calls, [(tts.DEFAULT_PREVIEW_TEXT, tts.EDGE_VOICE)], "第二次应命中磁盘缓存")

            expected_hash = hashlib.sha1(
                f"{tts.EDGE_VOICE}|{tts.DEFAULT_PREVIEW_TEXT}|edge".encode("utf-8")
            ).hexdigest()[:16]
            self.assertTrue((cache_dir / f"{expected_hash}.mp3").is_file())

            # 2) Qwen 分支：自动选默认音色 qwen:longshu_v3.1、截断 120 字、按 url 区分缓存
            qwen_calls: list[tuple[str, str, str]] = []

            def fake_qwen_make(key: str, url: str, **kwargs):
                async def _s(text: str, voice: str, rate: str):
                    qwen_calls.append((url, voice, text))
                    return b"ID3-qwen-mp3", 1.0, []
                return _s

            qwen_ep = {
                "engine": "qwen", "key": "sk-ali", "url": qw.DEFAULT_URL,
                "provider": "ali", "name": "百炼", "assigned": True,
            }
            long_input = "  " + "课" * 150 + "  "
            with mock.patch.object(providers, "tts_endpoint", lambda: qwen_ep), \
                    mock.patch.object(qw, "make_synth", fake_qwen_make), \
                    mock.patch.object(store, "record_call"):
                out1 = tts.preview_voice("", long_input, cache_dir=cache_dir)
                out2 = tts.preview_voice("qwen:longshu_v3.1", "课" * 120, cache_dir=cache_dir)

            self.assertEqual(out1, b"ID3-qwen-mp3")
            self.assertEqual(out2, b"ID3-qwen-mp3")
            self.assertEqual(len(qwen_calls), 1, "去空白并截断至 120 字后与缓存键一致，不重复合成")
            self.assertEqual(qwen_calls[0], (qw.DEFAULT_URL, "qwen:longshu_v3.1", "课" * 120))

            # 3) DeepSeek 分支与服务商校验失败抛 ValueError
            ds_calls: list[str] = []

            def fake_ds_make(key: str, url: str, **kwargs):
                async def _s(text: str, voice: str, rate: str):
                    ds_calls.append(voice)
                    return b"ID3-ds-mp3", 1.0, []
                return _s

            ds_ep = {
                "engine": "deepseek", "key": "sk-ds", "url": ds.DEEPSEEK_TTS_URL,
                "provider": "ds", "name": "DeepSeek", "assigned": True,
            }
            with mock.patch.object(providers, "tts_endpoint", lambda: ds_ep), \
                    mock.patch.object(ds, "make_synth", fake_ds_make):
                self.assertEqual(tts.preview_voice("", "试听", cache_dir=cache_dir), b"ID3-ds-mp3")
                self.assertEqual(ds_calls, ["stella"])
                with self.assertRaises(ValueError):
                    tts.preview_voice("qwen:Elias", "试听", cache_dir=cache_dir)
                with self.assertRaises(ValueError):
                    tts.preview_voice("qwen:UnknownVoice", "试听", cache_dir=cache_dir)


# ================================================================ 5. 读音扫描修复与校准提示修复


class TestScanReadingsAndCalibrationFixes(unittest.TestCase):
    def test_rle_example_does_not_produce_false_units(self):
        pages = [
            (3, "游程编码示例：原串压缩后写作 *6A*4RT*3SD*9E。"),
            (4, "其中 6A 表示六个 A，4R 表示四个 R，3S 表示三个 S，9E 表示九个 E，而 *4K 也不是单位。"),
        ]
        self.assertEqual(tts.scan_readings(pages), [])
        # 紧跟在字母后面的数字+字母（如 A4B）属于英文缩写整体，绝不能把 4B 拆成「数字和单位」
        abbr = tts.scan_readings([(5, "编码标识 A4B。")])
        self.assertEqual([(r["term"], r["kind"]) for r in abbr], [("A4B", "英文缩写")])

    def test_chained_formula_kept_intact_and_real_units_preserved(self):
        pages = [
            (7, "立体声数据量 = 44100×16×2×3×60÷8 字节，采样率 44.1kHz，分辨率 1024×768，支持 4K 与 1080P，约 30.28MB。"),
        ]
        items = {row["term"]: row["kind"] for row in tts.scan_readings(pages)}
        self.assertEqual(items.get("44100×16×2×3×60÷8"), "数字和符号")
        self.assertEqual(items.get("1024×768"), "数字和符号")
        self.assertNotIn("44100×16", items)
        self.assertNotIn("2×3", items)
        self.assertEqual(items.get("44.1kHz"), "数字和单位")
        self.assertEqual(items.get("4K"), "数字和单位")
        self.assertEqual(items.get("1080P"), "数字和单位")
        self.assertEqual(items.get("30.28MB"), "数字和单位")

    def test_calibration_hint_omits_tts_rate_for_qwen_legacy_and_deepseek(self):
        for voice in ("qwen:Elias", "stella"):
            report = tts.AudioReport(voice=voice, assumed_speech_rate=165.0)
            report.pages = [tts.PageAudio(page=1, chars=2430, seconds=600.0)]
            hint = tts.calibration_hint(report, 165.0)
            self.assertIn("--speech-rate 243", hint)
            self.assertNotIn("--tts-rate", hint)
            md = tts.render_markdown(report, "第1章")
            self.assertNotIn("--tts-rate", md)

        for voice in (tts.EDGE_VOICE, "qwen:longshu_v3.1"):
            report = tts.AudioReport(voice=voice, assumed_speech_rate=165.0)
            report.pages = [tts.PageAudio(page=1, chars=2430, seconds=600.0)]
            self.assertIn("--tts-rate", tts.calibration_hint(report, 165.0))
            self.assertIn("--tts-rate", tts.render_markdown(report, "第1章"))


if __name__ == "__main__":
    unittest.main()
