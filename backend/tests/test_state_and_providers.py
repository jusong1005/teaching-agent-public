"""阶段 1 第二批：Key 入库、成本账本、预算上限、`--pages`、设置接口。

**不联网、不花钱**。需要"上游模型服务"的地方起一个本机假服务（回环地址），
这样能断言真正发出去的请求头，而不只是断言某个函数被调用过。

盯的几件事：

1. Key **只进不出**：库里是密文，任何接口的响应里都找不到明文；
2. 账本**每次调用即时写**，课程成本是所有运行的累计；
3. 预算到顶：整次运行停下，已完成页留在缓存，没做的页不被记成失败；
4. `--pages` 只生成选中的页，其余页与整章预算不受影响；
5. 接缝：界面存的 Key → CLI 读到 → 上游收到 → 账本有记录 → 课程成本接口能读到。

运行：
    cd 代码
    python -m unittest backend.tests.test_state_and_providers -v
"""

from __future__ import annotations

import io
import json
import sqlite3
import sys
import tempfile
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

_BACKEND = Path(__file__).resolve().parent.parent
for _path in (_BACKEND / "src", _BACKEND, _BACKEND / "tests"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

import cli  # noqa: E402
import test_pipeline_integration as tpi  # noqa: E402
import test_server as ts  # noqa: E402
from lectio import paths, providers, secretbox, store  # noqa: E402
from lectio.cache import Cache  # noqa: E402
from lectio.config import API_KEY_ENV, RunConfig  # noqa: E402
from lectio.llm import BudgetExceeded, LLMClient  # noqa: E402
from lectio.pipeline import run_pipeline  # noqa: E402

WINDOWS = sys.platform == "win32"
#: 假 Key。拆开写是为了不被 scripts/check.py 的密钥扫描当成真的
SECRET = "sk-" + "unit-test-0123456789abcdef"


class StateTestCase(unittest.TestCase):
    """每条用例一个干净的状态库，环境变量里的 Key 也拿掉。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        for patch in (
            mock.patch.object(paths, "STATE_DIR", self.root / ".state"),
            mock.patch.dict("os.environ", {}, clear=False),
        ):
            patch.start()
            self.addCleanup(patch.stop)
        import os
        os.environ.pop(API_KEY_ENV, None)
        self.addCleanup(self._tmp.cleanup)


# ================================================================ 假上游

class Upstream:
    """本机假模型服务：记下收到的请求，回一个固定答案。"""

    def __init__(self, status: int = 200, answer: str = "这是讲义。\n- 第一点\n- 第二点"):
        self.requests: list[dict] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):  # noqa: N802
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                outer.requests.append({"path": self.path, "auth": self.headers.get("Authorization"),
                                       "body": body})
                payload = json.dumps({
                    "choices": [{"message": {"content": answer}}],
                    "usage": {"prompt_tokens": 1000, "completion_tokens": 500},
                } if status == 200 else {"error": "nope"}).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/v1"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


# ================================================================ 加密

@unittest.skipUnless(WINDOWS, "DPAPI 只在 Windows 上有")
class TestSecretBox(unittest.TestCase):
    def test_round_trip(self):
        box = secretbox.protect(SECRET)
        self.assertTrue(box.startswith(secretbox.PREFIX))
        self.assertNotIn(SECRET, box)
        self.assertEqual(secretbox.unprotect(box), SECRET)

    def test_chinese_survives(self):
        self.assertEqual(secretbox.unprotect(secretbox.protect("密钥·测试")), "密钥·测试")

    def test_garbage_is_rejected(self):
        with self.assertRaises(ValueError):
            secretbox.unprotect(SECRET)
        with self.assertRaises(Exception):
            secretbox.unprotect(secretbox.PREFIX + "AAAA")

    def test_tail_hides_short_keys(self):
        self.assertEqual(secretbox.tail(SECRET), "cdef")
        self.assertEqual(secretbox.tail("short"), "")


# ================================================================ 服务商配置

DEEPSEEK = {"id": "ds", "name": "DeepSeek", "baseUrl": "https://api.example.com/v1/",
            "textModel": "t-model", "visionModel": "v-model", "thinking": "off"}


@unittest.skipUnless(WINDOWS, "Key 入库依赖 DPAPI")
class TestProviders(StateTestCase):
    def test_key_is_stored_encrypted_and_never_returned(self):
        providers.sync([DEEPSEEK], {"text": "ds", "vision": "ds"})
        view = providers.set_key("ds", SECRET)
        self.assertNotIn(SECRET, json.dumps(view))
        self.assertNotIn("keyCipher", json.dumps(view))
        self.assertEqual(view["providers"][0]["keyTail"], "cdef")
        self.assertTrue(view["providers"][0]["hasKey"])

        raw = b"".join(f.read_bytes() for f in (self.root / ".state").iterdir())
        self.assertNotIn(SECRET.encode(), raw, "状态库文件里不能有明文 Key")

    def test_resolve_prefers_saved_over_env(self):
        import os
        os.environ[API_KEY_ENV] = "env-key"
        self.assertEqual(providers.resolve().source, "env")

        providers.sync([DEEPSEEK], {"text": "ds", "vision": "ds"})
        providers.set_key("ds", SECRET)
        got = providers.resolve()
        self.assertEqual((got.source, got.api_key), ("saved", SECRET))
        self.assertEqual(got.base_url, "https://api.example.com/v1")
        self.assertEqual((got.text_model, got.vision_model, got.thinking),
                         ("t-model", "v-model", "off"))

    def test_command_line_beats_saved(self):
        providers.sync([DEEPSEEK], {"text": "ds", "vision": "ds"})
        providers.set_key("ds", SECRET)
        got = providers.resolve(text_model="other", thinking="on")
        self.assertEqual((got.text_model, got.thinking, got.api_key), ("other", "on", SECRET))
        self.assertEqual(providers.resolve(api_key="cli-key").source, "args")

    def test_nothing_configured_means_no_key(self):
        got = providers.resolve()
        self.assertEqual((got.api_key, got.source), ("", "default"))

    def test_vision_can_go_to_another_provider(self):
        other = {"id": "qw", "name": "通义", "baseUrl": "https://vision.example.com/v1",
                 "textModel": "", "visionModel": "qw-vl", "thinking": "auto"}
        providers.sync([DEEPSEEK, other], {"text": "ds", "vision": "qw"})
        providers.set_key("ds", SECRET)
        # 读图那家没填 Key：不分流，退回文本这家的读图模型
        self.assertEqual(providers.resolve().vision_base_url, "")
        self.assertEqual(providers.resolve().vision_model, "v-model")

        providers.set_key("qw", "sk-vision-key-000000")
        got = providers.resolve()
        self.assertEqual((got.vision_model, got.vision_base_url, got.vision_api_key),
                         ("qw-vl", "https://vision.example.com/v1", "sk-vision-key-000000"))

    def test_sync_keeps_keys_and_drops_removed_providers(self):
        providers.sync([DEEPSEEK], {"text": "ds", "vision": "ds"})
        providers.set_key("ds", SECRET)
        providers.sync([{**DEEPSEEK, "textModel": "renamed"}], None)
        self.assertEqual(providers.resolve().api_key, SECRET)
        self.assertEqual(providers.resolve().text_model, "renamed")

        providers.sync([], None)
        self.assertEqual(providers.resolve().api_key, "")
        raw = json.dumps(store.get_setting(providers.SETTING_KEY))
        self.assertNotIn("keyCipher", raw, "删掉服务商要连它的 Key 一起删")

    def test_tts_role(self):
        ali = {"id": "ali", "name": "阿里云百炼", "baseUrl": "https://dashscope.aliyuncs.com/compatible-mode/v1",
               "textModel": "qwen-plus", "visionModel": "", "thinking": "off"}
        providers.sync([DEEPSEEK, ali], {"text": "ds", "vision": "ds", "tts": "ali"})
        self.assertEqual(providers.public_view()["roles"]["tts"], "ali")
        providers.sync([DEEPSEEK, ali], {"text": "ds", "vision": "ds"})          # 老界面不传 tts：留着
        self.assertEqual(providers.public_view()["roles"]["tts"], "ali")

        got = providers.tts_endpoint()
        self.assertEqual((got["engine"], got["key"], got["assigned"]), ("qwen", "", True))
        self.assertIn("还没填 Key", providers.tts_problem(got, "qwen"))
        providers.set_key("ali", SECRET)
        got = providers.tts_endpoint()
        self.assertEqual((got["key"], providers.tts_problem(got, "qwen")), (SECRET, ""))

        providers.sync([DEEPSEEK, ali], {"text": "ds", "vision": "ds", "tts": ""})
        self.assertEqual(providers.public_view()["roles"]["tts"], "")

    def test_empty_key_clears_it(self):
        providers.sync([DEEPSEEK], None)
        providers.set_key("ds", SECRET)
        view = providers.set_key("ds", "")
        self.assertFalse(view["providers"][0]["hasKey"])

    def test_bad_input(self):
        with self.assertRaises(KeyError):
            providers.set_key("nobody", SECRET)
        with self.assertRaises(ValueError):
            providers.sync([{**DEEPSEEK, "thinking": "maybe"}], None)
        providers.sync([DEEPSEEK], None)
        with self.assertRaises(ValueError):
            providers.set_key("ds", secretbox.PREFIX + "abc")

    def test_test_endpoint_really_calls_upstream(self):
        up = Upstream()
        self.addCleanup(up.close)
        providers.sync([{**DEEPSEEK, "baseUrl": up.url}], None)
        self.assertEqual(providers.test("ds")["error"], "还没有填 Key")
        providers.set_key("ds", SECRET)
        result = providers.test("ds")
        self.assertTrue(result["ok"], result)
        self.assertEqual(up.requests[0]["auth"], f"Bearer {SECRET}")
        self.assertEqual(up.requests[0]["body"]["thinking"], {"type": "disabled"})

    def test_test_endpoint_explains_a_bad_key(self):
        up = Upstream(status=401)
        self.addCleanup(up.close)
        providers.sync([{**DEEPSEEK, "baseUrl": up.url}], None)
        providers.set_key("ds", SECRET)
        result = providers.test("ds")
        self.assertFalse(result["ok"])
        self.assertIn("Key 不对", result["error"])
        self.assertNotIn(SECRET, json.dumps(result))
        self.assertIsNone(result["tts"], "自建地址做不了语音合成，不测这一路")
        self.assertEqual(result["text"]["reason"], "Key 不对或已失效")

    # ---- 能做语音合成的服务商：文本模型、语音合成各测一次

    ALI = {"id": "ali", "name": "阿里云百炼", "baseUrl": "https://dashscope.aliyuncs.com/compatible-mode/v1",
           "textModel": "qwen-plus", "visionModel": "", "thinking": "off"}

    def probe(self, roles, chat=None, post=None):
        """百炼填好 Key，按 `roles` 分配，文本请求和语音合成请求都换成假的，返回（结果, 语音合成收到的参数）。"""
        from lectio import tts_qwen
        providers.sync([DEEPSEEK, self.ALI], roles)
        providers.set_key("ali", SECRET)
        chat = chat if chat is not None else mock.Mock(return_value="收到")
        post = post if post is not None else mock.Mock(return_value=(b"RIFF....", 4))
        with mock.patch.object(providers.LLMClient, "chat_text", chat), mock.patch.object(tts_qwen, "_post", post):
            return providers.test("ali"), post

    DENIED = RuntimeError('HTTP 403: {"error":{"message":"Access denied by API-Key restrictions."}}')

    def test_tts_only_key_passes_when_assigned_to_tts(self):
        """只开了语音合成权限的 Key：文本模型 403，语音合成是好的，分配给语音合成就该算通。"""
        from lectio import tts_qwen
        result, post = self.probe({"text": "ds", "vision": "ds", "tts": "ali"}, chat=mock.Mock(side_effect=self.DENIED))
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["error"], "")
        self.assertEqual(result["roles"], ["tts"])
        self.assertEqual((result["text"]["ok"], result["text"]["reason"]), (False, "这把 Key 没有权限"))
        self.assertTrue(result["tts"]["ok"])
        key, url, text, voice, _timeout = post.call_args.args
        self.assertEqual((key, text), (SECRET, providers.TTS_PROBE_TEXT))
        self.assertEqual(url, "https://dashscope.aliyuncs.com" + tts_qwen.QWEN_TTS_PATH)
        self.assertTrue(tts_qwen.is_qwen_voice(voice))
        self.assertNotIn(SECRET, json.dumps(result))

    def test_same_key_fails_when_it_also_writes_scripts(self):
        result, _ = self.probe({"text": "ali", "vision": "ds", "tts": "ali"}, chat=mock.Mock(side_effect=self.DENIED))
        self.assertFalse(result["ok"])
        self.assertIn("文本模型：这把 Key 没有权限", result["error"])
        self.assertNotIn("语音合成：", result["error"])
        self.assertTrue(result["tts"]["ok"], "语音合成那一路照样如实报")

    def test_tts_failure_counts_only_for_the_tts_provider(self):
        from lectio.tts_sentence import TtsHttpError
        broken = mock.Mock(side_effect=TtsHttpError(401, "千问语音合成 HTTP 401：InvalidApiKey"))
        result, _ = self.probe({"text": "ds", "vision": "ds", "tts": "ali"}, post=broken)
        self.assertFalse(result["ok"])
        self.assertIn("语音合成：Key 不对或已失效", result["error"])
        self.assertEqual(result["tts"]["reason"], "Key 不对或已失效")

        result, _ = self.probe({"text": "ali", "vision": "ali", "tts": "ds"}, post=broken)
        self.assertTrue(result["ok"], "只写讲稿的那家，语音合成不通不算它的毛病")
        self.assertEqual((result["text"]["ok"], result["tts"]["ok"]), (True, False))

    def test_unassigned_provider_passes_if_either_works(self):
        roles = {"text": "ds", "vision": "ds", "tts": "ds"}
        result, _ = self.probe(roles, chat=mock.Mock(side_effect=self.DENIED))
        self.assertTrue(result["ok"])
        self.assertEqual(result["roles"], [])
        result, _ = self.probe(roles, chat=mock.Mock(side_effect=self.DENIED), post=mock.Mock(return_value=(b"", 0)))
        self.assertFalse(result["ok"])
        self.assertIn("文本模型：", result["error"])
        self.assertIn("语音合成：语音服务没有返回音频", result["error"])

    def test_tts_probe_is_recorded(self):
        self.probe({"text": "ds", "vision": "ds", "tts": "ali"})
        conn = store.connect()
        try:
            rows = conn.execute(
                "SELECT model, ok FROM llm_calls WHERE run_id='settings-test' AND stage='provider_test'").fetchall()
        finally:
            conn.close()
        from lectio import tts_qwen
        self.assertIn((tts_qwen.MODEL_NAME, 1), [tuple(r) for r in rows])

    def test_vision_probe_detects_non_vision_model(self):
        """填了不支持读图的纯文本模型时，连通测试能真实测出 `vision` 失败并给出清晰提示。"""
        ali_vl = {**self.ALI, "visionModel": "deepseek-chat"}
        providers.sync([DEEPSEEK, ali_vl], {"text": "ali", "vision": "ali", "tts": "ds"})
        providers.set_key("ali", SECRET)
        bad_img = mock.Mock(side_effect=RuntimeError("HTTP 400: unknown variant `image_url`, expected `text`"))
        with mock.patch.object(providers.LLMClient, "chat_text", mock.Mock(return_value="收到")), \
             mock.patch.object(providers.LLMClient, "chat_with_image", bad_img), \
             mock.patch("lectio.tts_qwen._post", mock.Mock(return_value=(b"RIFF....", 4))):
            result = providers.test("ali")
        self.assertFalse(result["ok"])
        self.assertTrue(result["text"]["ok"])
        self.assertFalse(result["vision"]["ok"])
        self.assertIn("不支持读图", result["vision"]["reason"])
        self.assertIn("视觉模型：该模型不支持读图", result["error"])

    def test_vision_probe_png_meets_vlm_min_size(self):
        """视觉探针 PNG 边长至少 64×64（高于千问 VL 28×28 的最小尺寸限制），避免误报 HTTP 400。"""
        import struct
        png = providers._VISION_PROBE_PNG
        self.assertTrue(png.startswith(b"\x89PNG\r\n\x1a\n"))
        w, h = struct.unpack(">II", png[16:24])
        self.assertGreaterEqual(w, 64)
        self.assertGreaterEqual(h, 64)

    def test_scoped_tests_isolate_llm_and_tts(self):
        """`scope='llm'` 只测文本+视觉绝不调语音；`scope='tts'` 只测语音绝不调文本/视觉。"""
        ali_vl = {**self.ALI, "visionModel": "qwen-vl-max"}
        providers.sync([DEEPSEEK, ali_vl], {"text": "ds", "vision": "ds", "tts": "ali"})
        providers.set_key("ali", SECRET)

        chat = mock.Mock(return_value="收到")
        img = mock.Mock(return_value="收到")
        post = mock.Mock(return_value=(b"RIFF....", 4))
        with mock.patch.object(providers.LLMClient, "chat_text", chat), \
             mock.patch.object(providers.LLMClient, "chat_with_image", img), \
             mock.patch("lectio.tts_qwen._post", post):
            tts_res = providers.test("ali", scope="tts")
        self.assertTrue(tts_res["ok"], tts_res)
        self.assertIsNone(tts_res["text"])
        self.assertIsNone(tts_res["vision"])
        self.assertTrue(tts_res["tts"]["ok"])
        self.assertEqual(chat.call_count, 0)
        self.assertEqual(img.call_count, 0)
        self.assertEqual(post.call_count, 1)

        chat.reset_mock()
        img.reset_mock()
        post.reset_mock()
        with mock.patch.object(providers.LLMClient, "chat_text", chat), \
             mock.patch.object(providers.LLMClient, "chat_with_image", img), \
             mock.patch("lectio.tts_qwen._post", post):
            llm_res = providers.test("ali", scope="llm")
        self.assertTrue(llm_res["ok"], llm_res)
        self.assertTrue(llm_res["text"]["ok"])
        self.assertTrue(llm_res["vision"]["ok"])
        self.assertIsNone(llm_res["tts"])
        self.assertEqual(chat.call_count, 1)
        self.assertEqual(img.call_count, 1)
        self.assertEqual(post.call_count, 0)

        with self.assertRaises(ValueError):
            providers.test("ali", scope="invalid")

    def test_stage4_skips_page_whose_stage1_failed(self):
        """阶段①读图失败且无讲义的页，阶段④直接跳过，绝不拿 3 字标题原文生成假讲稿。"""
        from lectio.config import RunConfig
        from lectio.models import Slide
        from lectio.pipeline import stage4_scripts

        s1 = Slide(index=1, raw_text="第一轮", note="", error="HTTP 400: unknown variant image_url")
        s2 = Slide(index=2, raw_text="第二轮说明", note="第二轮中根据第一轮误差更新样本权重分布。")
        client = tpi.FakeClient()
        stage4_scripts([s1, s2], client, RunConfig(api_key="k", workers=1), cache=None, verbose=False)
        self.assertEqual(s1.script, "")
        self.assertEqual(s1.script_clean, "")
        self.assertTrue(s2.script)


# ================================================================ 账本与预算

class TestLedgerAndBudget(StateTestCase):
    def client(self, up: Upstream, **kw) -> LLMClient:
        return LLMClient("k", up.url, max_retries=1, **kw)

    def test_every_call_is_recorded_immediately(self):
        up = Upstream()
        self.addCleanup(up.close)
        client = self.client(up, recorder=lambda c: store.record_call(c, run_id="r1", course="课"))
        client.stage = "stage1_notes"
        client.chat_text("qwen3-vl-plus", "你好")
        usage = store.run_usage("r1")           # 不等运行结束，现在就查得到
        self.assertEqual(usage["calls"], 1)
        self.assertEqual((usage["promptTokens"], usage["completionTokens"]), (1000, 500))
        self.assertAlmostEqual(usage["cny"], (1000 * 1.6 + 500 * 6.4) / 1e6, places=6)
        self.assertEqual(usage["unpricedCalls"], 0)
        conn = sqlite3.connect(store.db_path())
        try:
            stage = conn.execute("SELECT stage FROM llm_calls").fetchone()[0]
        finally:
            conn.close()                # with 只管事务不管关连接；不关的话 Windows 上临时目录删不掉
        self.assertEqual(stage, "stage1_notes")

    def test_failed_calls_are_recorded_too(self):
        up = Upstream(status=401)
        self.addCleanup(up.close)
        client = self.client(up, recorder=lambda c: store.record_call(c, run_id="r2"))
        with self.assertRaises(Exception):
            client.chat_text("m", "你好")
        usage = store.run_usage("r2")
        self.assertEqual((usage["calls"], usage["failed"]), (1, 1))

    def test_unknown_model_is_flagged_not_free(self):
        up = Upstream()
        self.addCleanup(up.close)
        client = self.client(up, recorder=lambda c: store.record_call(c, run_id="r3"))
        client.chat_text("some-new-model", "你好")
        usage = store.run_usage("r3")
        self.assertEqual(usage["unpricedCalls"], 1)
        self.assertGreater(usage["cny"], 0)

    def test_course_usage_adds_up_across_runs(self):
        for run in ("a", "b", "c"):
            store.record_call({"model": "m", "ok": True, "prompt_tokens": 10,
                               "completion_tokens": 5, "cost_cny": 0.1}, run_id=run, course="第1章")
        store.record_call({"model": "m", "ok": True, "cost_cny": 7}, run_id="x", course="别的课")
        usage = store.course_usage("第1章")
        self.assertEqual((usage["calls"], usage["runs"]), (3, 3))
        self.assertAlmostEqual(usage["cny"], 0.3)

    def test_recorder_failure_does_not_break_generation(self):
        up = Upstream()
        self.addCleanup(up.close)

        def broken(_):
            raise OSError("磁盘满了")

        with redirect_stderr(io.StringIO()):
            self.assertTrue(self.client(up, recorder=broken).chat_text("m", "你好"))

    def test_budget_stops_before_the_next_request(self):
        up = Upstream()
        self.addCleanup(up.close)
        one_call = (1000 * 1.0 + 500 * 4.0) / 1e6           # default 单价
        client = self.client(up, budget_cny=one_call * 1.5)
        client.chat_text("m", "一")
        client.chat_text("m", "二")                          # 第二次发出去时还没超
        with self.assertRaises(BudgetExceeded):
            client.chat_text("m", "三")
        self.assertEqual(len(up.requests), 2, "超了以后不能再发请求")

    def test_no_budget_means_no_limit(self):
        up = Upstream()
        self.addCleanup(up.close)
        client = self.client(up)
        for _ in range(5):
            client.chat_text("m", "x")
        self.assertEqual(len(up.requests), 5)

    def test_vision_route_uses_the_other_provider(self):
        text_up, vision_up = Upstream(), Upstream()
        self.addCleanup(text_up.close)
        self.addCleanup(vision_up.close)
        client = LLMClient("text-key", text_up.url, max_retries=1,
                           vision_api_key="vision-key", vision_base_url=vision_up.url)
        client.chat_text("t", "文字")
        client.chat_with_image("v", "看图", b"\x89PNG")
        self.assertEqual([r["auth"] for r in text_up.requests], ["Bearer text-key"])
        self.assertEqual([r["auth"] for r in vision_up.requests], ["Bearer vision-key"])


# ================================================================ 流水线：预算到顶 / 只跑几页

class BudgetedFake(tpi.FakeClient):
    """调够 `limit` 次就报预算到顶（模拟 LLMClient.check_budget）。"""

    def __init__(self, limit: int) -> None:
        super().__init__()
        self.limit = limit

    def _record(self, model, kind, prompt):
        if self.n_chat >= self.limit:
            raise BudgetExceeded("到上限了")
        super()._record(model, kind, prompt)


class TestPipelineBudgetStop(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.work = Path(self._tmp.name)

    def slides(self, n=6):
        return [tpi.Slide(index=i, raw_text="字" * 200) for i in range(1, n + 1)]

    def test_budget_stops_the_run_and_keeps_finished_pages(self):
        cfg = RunConfig(api_key="k", workers=1)
        cache = Cache(self.work, title="t")
        with self.assertRaises(BudgetExceeded), redirect_stdout(io.StringIO()):
            run_pipeline(self.slides(), BudgetedFake(limit=4), cfg, cache, verbose=False)

        reloaded = Cache(self.work, title="t")
        reloaded.load(None)
        summary = reloaded.summary()
        self.assertEqual(summary["with_note"], 4, "到顶之前做完的页要落盘")
        self.assertEqual(summary["failed_pages"], [], "没做的页不是失败页")

    def test_rerun_with_more_budget_only_does_the_rest(self):
        cfg = RunConfig(api_key="k", workers=1)
        with self.assertRaises(BudgetExceeded):
            run_pipeline(self.slides(), BudgetedFake(limit=4), cfg,
                         Cache(self.work, title="t"), verbose=False)

        cache = Cache(self.work, title="t")
        cache.load(None)
        second = tpi.FakeClient()
        slides = self.slides()
        run_pipeline(slides, second, cfg, cache, verbose=False)
        self.assertEqual(tpi.kinds(second).count("note"), 2, "已有初稿的 4 页不重做")
        self.assertTrue(all(s.script for s in slides))


class TestOnlyPages(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.work = Path(self._tmp.name)

    def slides(self, n=6):
        return [tpi.Slide(index=i, raw_text="字" * 200) for i in range(1, n + 1)]

    def full_run(self):
        cache = Cache(self.work, title="t")
        slides = self.slides()
        run_pipeline(slides, tpi.FakeClient(), RunConfig(api_key="k", workers=1), cache, verbose=False)
        cache.save()
        return slides

    def test_unselected_pages_keep_their_results_and_budget(self):
        before = self.full_run()

        cache = Cache(self.work, title="t")
        cache.load(None)
        cache.clear_pages({3})
        client = tpi.FakeClient()
        slides = self.slides()
        run_pipeline(slides, client, RunConfig(api_key="k", workers=1, only_pages={3}),
                     cache, verbose=False)

        self.assertEqual(tpi.kinds(client).count("note"), 1, "只有第 3 页重新生成")
        self.assertEqual(len(slides), 6, "整章都还在")
        for old, new in zip(before, slides):
            self.assertEqual(new.char_budget, old.char_budget,
                             f"第 {new.index} 页的时长预算不该因为只跑一页而变")
            if new.index != 3:
                self.assertEqual(new.script, old.script)
        self.assertTrue(slides[2].script)

    def test_unselected_pages_are_not_generated_even_without_cache(self):
        client = tpi.FakeClient()
        slides = self.slides()
        run_pipeline(slides, client, RunConfig(api_key="k", workers=1, only_pages={2}),
                     Cache(self.work, title="t"), verbose=False)
        self.assertEqual(tpi.kinds(client).count("note"), 1)
        self.assertEqual([s.index for s in slides if s.note], [2])


# ================================================================ 设置接口

@unittest.skipUnless(WINDOWS, "Key 入库依赖 DPAPI")
class TestSettingsApi(ts.ServerTestCase):
    def post(self, url, body):
        response = self.client.post(url, json=body)
        return response.status_code, json.loads(response.data.decode("utf-8"))

    def test_task_thinking_defaults_and_overrides(self):
        from lectio import providers
        code, view = self.get_json("/api/settings/providers")
        self.assertEqual(view["taskThinking"], {"exercise": "inherit"})
        self.assertEqual(providers.task_thinking("exercise", "auto"), "auto")

        code, view = self.post("/api/settings/task-thinking", {"exercise": "on"})
        self.assertEqual((code, view["taskThinking"]), (200, {"exercise": "on"}))
        self.assertEqual(providers.task_thinking("exercise", "off"), "on")
        # 保存服务商列表不会把它冲掉
        self.post("/api/settings/providers", {"providers": [DEEPSEEK], "roles": {"text": "ds", "vision": "ds"}})
        self.assertEqual(self.get_json("/api/settings/providers")[1]["taskThinking"]["exercise"], "on")

        self.assertEqual(self.post("/api/settings/task-thinking", {"exercise": "loud"})[0], 400)
        self.assertEqual(self.post("/api/settings/task-thinking", {"qa": "off"})[0], 400, "答疑已删")
        self.assertEqual(self.post("/api/settings/task-thinking", {"notes": "on"})[0], 400)

    def test_default_voice_defaults_and_overrides(self):
        from lectio import providers
        code, view = self.get_json("/api/settings/providers")
        self.assertEqual(code, 200)
        self.assertEqual(
            view["defaultVoices"],
            {"qwen": "qwen:longshu_v3.1", "deepseek": "stella", "openai": "openai:alloy", "edge": "zh-CN-XiaoxiaoNeural"},
        )
        self.assertEqual(providers.default_voice("qwen"), "qwen:longshu_v3.1")
        self.assertEqual(providers.default_voice("deepseek"), "stella")
        self.assertEqual(providers.default_voice("openai"), "openai:alloy")
        self.assertEqual(providers.default_voice("edge"), "zh-CN-XiaoxiaoNeural")

        code, view = self.post("/api/settings/default-voice", {"voice": "qwen:longxiaochun_v3.1"})
        self.assertEqual(code, 200)
        self.assertEqual(
            view["defaultVoices"],
            {"qwen": "qwen:longxiaochun_v3.1", "deepseek": "stella", "openai": "openai:alloy", "edge": "zh-CN-XiaoxiaoNeural"},
        )
        self.assertEqual(providers.default_voice("qwen"), "qwen:longxiaochun_v3.1")

        code, view = self.post("/api/settings/default-voice", {"voice": "TIDE"})
        self.assertEqual(code, 200)
        self.assertEqual(
            view["defaultVoices"],
            {"qwen": "qwen:longxiaochun_v3.1", "deepseek": "tide", "openai": "openai:alloy", "edge": "zh-CN-XiaoxiaoNeural"},
        )
        self.assertEqual(providers.default_voice("deepseek"), "tide")

        code, view = self.post("/api/settings/default-voice", {"voice": "openai:tongtong"})
        self.assertEqual(code, 200)
        self.assertEqual(providers.default_voice("openai"), "openai:tongtong")

        code, view = self.post("/api/settings/default-voice", {"voice": "zh-CN-YunxiNeural"})
        self.assertEqual(code, 200)
        self.assertEqual(
            view["defaultVoices"],
            {"qwen": "qwen:longxiaochun_v3.1", "deepseek": "tide", "openai": "openai:tongtong", "edge": "zh-CN-YunxiNeural"},
        )
        self.assertEqual(providers.default_voice("edge"), "zh-CN-YunxiNeural")

        # 保存服务商列表不会把默认音色冲掉
        self.post("/api/settings/providers", {"providers": [DEEPSEEK], "roles": {"text": "ds", "vision": "ds"}})
        self.assertEqual(
            self.get_json("/api/settings/providers")[1]["defaultVoices"],
            {"qwen": "qwen:longxiaochun_v3.1", "deepseek": "tide", "openai": "openai:tongtong", "edge": "zh-CN-YunxiNeural"},
        )

        # 非法音色或空参数返回 400
        for bad in ({}, {"voice": ""}, {"voice": "qwen:Nobody"}, {"voice": "not-a-valid-voice"}):
            self.assertEqual(self.post("/api/settings/default-voice", bad)[0], 400, bad)

    def test_script_style_defaults_and_overrides(self):
        from lectio import prompts, providers
        code, view = self.get_json("/api/settings/providers")
        self.assertEqual(code, 200)
        self.assertEqual(view["scriptStyle"], {"preset": "natural", "customPrompt": ""})
        self.assertEqual(providers.script_style_block(), "")

        code, view = self.post(
            "/api/settings/script-style",
            {"preset": "conversational", "customPrompt": "多用「咱们」称呼学生，语气轻松自然。"},
        )
        self.assertEqual(code, 200)
        self.assertEqual(
            view["scriptStyle"],
            {"preset": "conversational", "customPrompt": "多用「咱们」称呼学生，语气轻松自然。"},
        )
        block = providers.script_style_block()
        self.assertIn("多用「咱们」称呼学生", block)
        prompt = prompts.build_script_prompt("讲义内容", "原文", section="1.1", page=1, char_budget=200, style_hint=block)
        self.assertIn("教师统一授课风格要求", prompt)
        self.assertLess(prompt.index("教师统一授课风格要求"), prompt.index("【本节】"))

        # 保存服务商列表不会把讲稿风格冲掉
        self.post("/api/settings/providers", {"providers": [DEEPSEEK], "roles": {"text": "ds", "vision": "ds"}})
        self.assertEqual(self.get_json("/api/settings/providers")[1]["scriptStyle"]["preset"], "conversational")

        # 非法预设或超长文本返回 400
        self.assertEqual(self.post("/api/settings/script-style", {"preset": "unknown"})[0], 400)
        self.assertEqual(self.post("/api/settings/script-style", {"preset": "natural", "customPrompt": "字" * 1600})[0], 400)

    def test_exercise_style_defaults_and_overrides(self):
        from lectio import prompts, providers
        code, view = self.get_json("/api/settings/providers")
        self.assertEqual(code, 200)
        self.assertEqual(view["exerciseStyle"], {"preset": "standard", "customPrompt": ""})
        self.assertEqual(providers.exercise_style_block(), "")

        code, view = self.post(
            "/api/settings/exercise-style",
            {"preset": "practical", "customPrompt": "出得更接地气，尽量结合职场实际案例。"},
        )
        self.assertEqual(code, 200)
        self.assertEqual(
            view["exerciseStyle"],
            {"preset": "practical", "customPrompt": "出得更接地气，尽量结合职场实际案例。"},
        )
        block = providers.exercise_style_block()
        self.assertIn("日常应用", block)
        self.assertIn("职场实际案例", block)

        # 单次出题临时覆盖
        override_block = providers.exercise_style_block(preset="graduate", custom_prompt="侧重公式推导")
        self.assertIn("研究生", override_block)
        self.assertIn("侧重公式推导", override_block)
        self.assertNotIn("职场实际案例", override_block)

        user_prompt = prompts.build_exercise_user_prompt("题量块\n", "", "讲义正文", custom_prompt=override_block)
        self.assertIn("教师自定义命题要求", user_prompt)
        self.assertLess(user_prompt.index("教师自定义命题要求"), user_prompt.index("返回 JSON 对象格式"))

        # 保存服务商列表不会把出题风格冲掉
        self.post("/api/settings/providers", {"providers": [DEEPSEEK], "roles": {"text": "ds", "vision": "ds"}})
        self.assertEqual(self.get_json("/api/settings/providers")[1]["exerciseStyle"]["preset"], "practical")

        # 非法预设或超长文本返回 400
        self.assertEqual(self.post("/api/settings/exercise-style", {"preset": "unknown"})[0], 400)
        self.assertEqual(
            self.post("/api/settings/exercise-style", {"preset": "standard", "customPrompt": "字" * 1600})[0],
            400,
        )

    def test_setup_done_defaults_false_and_persists_per_workspace(self):
        code, view = self.get_json("/api/settings/providers")
        self.assertEqual(code, 200)
        self.assertFalse(view["setupDone"])

        code, view = self.post("/api/settings/setup-done", {"done": True})
        self.assertEqual(code, 200)
        self.assertTrue(view["setupDone"])

        # 保存服务商列表不会把 setupDone 冲掉
        self.post("/api/settings/providers", {"providers": [DEEPSEEK], "roles": {"text": "ds", "vision": "ds"}})
        self.assertTrue(self.get_json("/api/settings/providers")[1]["setupDone"])

        # 非布尔参数返回 400
        self.assertEqual(self.post("/api/settings/setup-done", {"done": "yes"})[0], 400)

    def test_save_then_read_back_without_the_key(self):
        code, _ = self.post("/api/settings/providers",
                            {"providers": [DEEPSEEK], "roles": {"text": "ds", "vision": "ds"}})
        self.assertEqual(code, 200)
        code, view = self.post("/api/settings/providers/ds/key", {"apiKey": SECRET})
        self.assertEqual(code, 200)
        self.assertNotIn(SECRET, json.dumps(view))

        code, view = self.get_json("/api/settings/providers")
        self.assertEqual(code, 200)
        self.assertNotIn(SECRET, json.dumps(view))
        self.assertEqual(view["providers"][0]["keyTail"], "cdef")
        self.assertEqual(view["roles"]["text"], "ds")
        self.assertEqual(view["secretStore"], "dpapi")

    def test_key_for_unknown_provider_is_404(self):
        code, _ = self.post("/api/settings/providers/ghost/key", {"apiKey": SECRET})
        self.assertEqual(code, 404)

    def test_bad_bodies_are_400(self):
        self.assertEqual(self.post("/api/settings/providers", {"providers": "x"})[0], 400)
        self.assertEqual(self.post("/api/settings/providers",
                                   {"providers": [{**DEEPSEEK, "thinking": "?"}]})[0], 400)
        self.post("/api/settings/providers", {"providers": [DEEPSEEK]})
        self.assertEqual(self.post("/api/settings/providers/ds/key", {"apiKey": 123})[0], 400)

    def test_settings_refuse_foreign_origins(self):
        response = self.client.post("/api/settings/providers/ds/key", json={"apiKey": SECRET},
                                    headers={"Origin": "https://evil.example"})
        self.assertEqual(response.status_code, 403)

    def test_course_cost_prefers_the_ledger(self):
        _, data = self.get_json("/api/courses")
        course = data["courses"][0]
        self.assertEqual(course["cost"]["source"], "report")

        for run in ("r1", "r2"):
            store.record_call({"model": "m", "ok": True, "prompt_tokens": 100,
                               "completion_tokens": 50, "cost_cny": 0.25},
                              run_id=run, course=course["id"])
        _, data = self.get_json("/api/courses")
        cost = next(c for c in data["courses"] if c["id"] == course["id"])["cost"]
        self.assertEqual((cost["source"], cost["runs"]), ("ledger", 2))
        self.assertAlmostEqual(cost["cny"], 0.5)
        self.assertTrue(cost["estimated"])


# ================================================================ 接缝：界面存 Key → CLI → 上游 → 账本 → 成本接口

@unittest.skipUnless(WINDOWS, "Key 入库依赖 DPAPI")
class TestSeam(ts.ServerTestCase):
    def run_cli(self, *extra: str) -> tuple[int, str]:
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(out):
            code = cli.main(["--images", str(self.images), "--out", str(self.out_root),
                             "--work", str(self.root / ".work" / "seam"),
                             "--workers", "1", *extra])
        return code, out.getvalue()

    def setUp(self):
        super().setUp()
        import os
        patch = mock.patch.dict("os.environ", {}, clear=False)
        patch.start()
        self.addCleanup(patch.stop)
        os.environ.pop(API_KEY_ENV, None)

        self.up = Upstream()
        self.addCleanup(self.up.close)
        self.images = self.root / "接缝课"
        for i in (1, 2, 3):
            tpi.write_dummy_png(self.images / f"Slide{i:03d}.png")

    def configure(self):
        self.client.post("/api/settings/providers", json={
            "providers": [{**DEEPSEEK, "baseUrl": self.up.url}],
            "roles": {"text": "ds", "vision": "ds"}})
        self.client.post("/api/settings/providers/ds/key", json={"apiKey": SECRET})

    def test_without_any_key_the_cli_says_where_to_put_it(self):
        code, text = self.run_cli()
        self.assertEqual(code, 3)
        self.assertIn("设置", text)
        self.assertEqual(self.up.requests, [])

    def test_rerun_without_duration_flags_keeps_last_settings(self):
        """上次按 40 分钟生成的，这次不带时长参数续跑：沿用 40 分钟，不重写讲稿。"""
        self.configure()
        code, text = self.run_cli("--chapter-minutes", "40")
        self.assertEqual(code, 0, text)
        first = len(self.up.requests)

        code, text = self.run_cli()
        self.assertEqual(code, 0, text)
        self.assertEqual(len(self.up.requests), first, text)
        self.assertIn("沿用上一次的时长设置", text)
        pacing = json.loads((self.out_root / "接缝课" / "pacing.json").read_text(encoding="utf-8"))
        self.assertEqual(pacing["chapter_minutes"], 40)

    def test_no_resume_still_writes_the_cache(self):
        """`--no-resume` 只是不读旧缓存；它的结果要写回去，下一次续跑才接得上。"""
        self.configure()
        code, text = self.run_cli("--no-resume")
        self.assertEqual(code, 0, text)
        first = len(self.up.requests)
        self.assertTrue(first)

        code, text = self.run_cli()
        self.assertEqual(code, 0, text)
        self.assertEqual(len(self.up.requests), first, "续跑应当全部命中刚才写的缓存")

        code, text = self.run_cli("--no-resume")
        self.assertEqual(len(self.up.requests), first * 2, "--no-resume 不读缓存，全部重做")

    def test_key_saved_in_settings_reaches_the_model_and_the_ledger(self):
        self.configure()
        code, text = self.run_cli("--run-id", "job-1")
        self.assertEqual(code, 0, text)
        self.assertNotIn(SECRET, text, "日志里不能出现 Key")

        self.assertTrue(self.up.requests)
        self.assertEqual({r["auth"] for r in self.up.requests}, {f"Bearer {SECRET}"})
        self.assertEqual({r["body"]["thinking"]["type"] for r in self.up.requests}, {"disabled"})
        models = {r["body"]["model"] for r in self.up.requests}
        self.assertEqual(models, {"t-model", "v-model"})

        usage = store.run_usage("job-1")
        self.assertEqual(usage["calls"], len(self.up.requests))

        _, data = self.get_json("/api/courses")
        cost = next(c for c in data["courses"] if c["id"] == "接缝课")["cost"]
        self.assertEqual(cost["source"], "ledger")
        self.assertEqual(cost["calls"], len(self.up.requests))

    def test_budget_exit_code_and_resume(self):
        self.configure()
        code, text = self.run_cli("--run-id", "job-cap", "--budget-cny", "0.000001")
        self.assertEqual(code, cli.EXIT_BUDGET, text)
        self.assertIn("上限", text)
        first = len(self.up.requests)
        self.assertEqual(first, 1, "第一次调用后就到顶，不该再发")
        self.assertFalse((self.out_root / "接缝课" / "report.json").exists(),
                         "半截的结果不写产物")

        code, text = self.run_cli("--run-id", "job-cap-2")
        self.assertEqual(code, 0, text)
        self.assertGreater(len(self.up.requests), first)
        # 两次运行的钱都算在这门课头上
        self.assertEqual(store.course_usage("接缝课")["runs"], 2)


# ================================================================ 推理默认值

class TestThinkingDefaults(StateTestCase):
    """DeepSeek 服务端默认开着推理：新建默认关；老版本存下的 auto 升级时改成关，只改一次。"""

    DS = {"name": "DeepSeek", "baseUrl": "https://api.deepseek.com/v1",
          "textModel": "deepseek-flash", "visionModel": "", "thinking": "auto"}
    QW = {"name": "百炼", "baseUrl": "https://dashscope.aliyuncs.com/compatible-mode/v1",
          "textModel": "qwen-plus", "visionModel": "", "thinking": "auto"}

    @staticmethod
    def thinking_of(view):
        return {p["id"]: p["thinking"] for p in view["providers"]}

    def test_default_follows_the_official_host(self):
        self.assertEqual(providers.default_thinking("https://api.deepseek.com/v1"), "off")
        self.assertEqual(providers.default_thinking("https://deepseek.com"), "off")
        self.assertEqual(providers.default_thinking(self.QW["baseUrl"]), "auto")
        # 长得像的不算，只认 deepseek.com 本身和它的子域名
        self.assertEqual(providers.default_thinking("https://notdeepseek.com/v1"), "auto")
        self.assertEqual(providers.default_thinking("https://api.deepseek.com.example.cn/v1"), "auto")
        self.assertEqual(providers.default_thinking(""), "auto")

    def test_old_deepseek_auto_becomes_off_once(self):
        store.set_setting(providers.SETTING_KEY, {"providers": {"ds": dict(self.DS), "qw": dict(self.QW)},
                                                  "roles": {"text": "ds", "vision": "ds"}})
        self.assertEqual(self.thinking_of(providers.public_view()), {"ds": "off", "qw": "auto"})
        # 写回了库：CLI 子进程读到的也是关
        self.assertEqual(store.get_setting(providers.SETTING_KEY)["providers"]["ds"]["thinking"], "off")

        # 之后老师明确选回「服务端默认」，不再动它
        providers.sync([{"id": "ds", **self.DS}], None)
        self.assertEqual(self.thinking_of(providers.public_view()), {"ds": "auto"})

    def test_settings_saved_by_the_new_version_are_not_migrated(self):
        providers.sync([{"id": "ds", **self.DS}], None)
        self.assertEqual(self.thinking_of(providers.public_view()), {"ds": "auto"})

    def test_missing_thinking_uses_the_host_default(self):
        bare = [{"id": "ds", **self.DS}, {"id": "qw", **self.QW}]
        for item in bare:
            item.pop("thinking")
        providers.sync(bare, None)
        self.assertEqual(self.thinking_of(providers.public_view()), {"ds": "off", "qw": "auto"})

    def test_reading_with_nothing_to_migrate_does_not_write(self):
        """每个生成任务都要读配置：没有要改的就别写库。"""
        store.set_setting(providers.SETTING_KEY, {"providers": {"qw": dict(self.QW)}})
        with mock.patch.object(store, "set_setting") as write:
            providers.public_view()
            providers.resolve()
        write.assert_not_called()


# ================================================================ 拉取服务商可用模型

class TestProviderListModels(StateTestCase):
    """GET /api/settings/providers/<id>/models：用已存 Key 拉取该 Key 下全部可用模型。"""

    def test_list_models_parses_dedupes_sorts_and_handles_errors(self):
        import io
        import urllib.error
        import server as srv

        providers.sync(
            [{"id": "p1", "name": "百炼", "baseUrl": "https://dashscope.aliyuncs.com/compatible-mode/v1/",
              "textModel": "qwen-plus", "visionModel": "qwen-vl-max"}],
            {"text": "p1", "vision": "p1", "tts": "p1"},
        )
        # 未填 Key
        res_nokey = providers.list_models("p1")
        self.assertFalse(res_nokey["ok"])
        self.assertIn("Key", res_nokey["error"])

        providers.set_key("p1", "sk-secret-list-models")
        seen = {}

        class _Resp:
            def __init__(self, data: bytes) -> None:
                self._data = data
            def read(self) -> bytes:
                return self._data
            def __enter__(self):
                return self
            def __exit__(self, *a):
                return False

        def fake_urlopen(req, timeout=0):
            seen["url"] = req.full_url
            seen["auth"] = req.get_header("Authorization")
            return _Resp(json.dumps({
                "object": "list",
                "data": [
                    {"id": "qwen4-max"},
                    {"id": "deepseek-flash"},
                    {"id": "qwen4-max"},
                    {"id": "qwen3-vl-plus"},
                ],
            }).encode("utf-8"))

        with mock.patch.object(providers.urllib.request, "urlopen", fake_urlopen):
            res = providers.list_models("p1")
        self.assertTrue(res["ok"])
        self.assertEqual(res["models"], ["deepseek-flash", "qwen3-vl-plus", "qwen4-max"])
        self.assertEqual(res["count"], 3)
        self.assertEqual(seen["url"], "https://dashscope.aliyuncs.com/compatible-mode/v1/models")
        self.assertEqual(seen["auth"], "Bearer sk-secret-list-models")

        # HTTP 错误友好转译
        def fake_401(req, timeout=0):
            raise urllib.error.HTTPError(req.full_url, 401, "Unauthorized", {}, io.BytesIO(b"invalid key"))

        with mock.patch.object(providers.urllib.request, "urlopen", fake_401):
            err = providers.list_models("p1")
        self.assertFalse(err["ok"])
        self.assertIn("Key 不对", err["error"])

        # HTTP 端点测试（含 404）
        client = srv.app.test_client()
        with mock.patch.object(providers.urllib.request, "urlopen", fake_urlopen):
            r = client.get("/api/settings/providers/p1/models")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json()["models"], ["deepseek-flash", "qwen3-vl-plus", "qwen4-max"])
        self.assertEqual(client.get("/api/settings/providers/no-such/models").status_code, 404)

    def test_tts_only_key_never_falls_back_for_text(self):
        ali = {"id": "ali", "name": "阿里云百炼", "baseUrl": "https://dashscope.aliyuncs.com/compatible-mode/v1",
               "textModel": "qwen-plus", "visionModel": "", "thinking": "off"}
        providers.sync([DEEPSEEK, ali], {"text": "ds", "vision": "ds", "tts": "ali"})
        providers.set_key("ali", SECRET)
        # 文本分工指向 ds（未填 Key），ali 仅担任语音：resolve 不得静默挪用 ali 的语音 Key 跑文本模型
        self.assertEqual(providers.resolve().api_key, "")

    def test_exercise_style_block_deduplicates_preset_instruction(self):
        preset_inst = providers.EXERCISE_STYLE_PRESETS["practical"]["instruction"]
        block = providers.exercise_style_block(preset="practical", custom_prompt=preset_inst)
        self.assertEqual(block.count(preset_inst), 1)
        edited = f"{preset_inst}\n额外要求：尽量结合临床案例"
        block2 = providers.exercise_style_block(preset="practical", custom_prompt=edited)
        self.assertEqual(block2.count(preset_inst), 1)
        self.assertIn("结合临床案例", block2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
