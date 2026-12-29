"""安全加固与防回归核心测试（覆盖 RCE、鉴权、DNS Rebinding、改址窃密、重定向、预算、注入与缓存）。"""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

_BACKEND = Path(__file__).resolve().parent.parent
for _path in (_BACKEND / "src", _BACKEND):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

import server  # noqa: E402
from lectio import exercises, llm, net, paths, providers, secretbox, tts, tts_qwen, video  # noqa: E402


class TestSecurityHardening(unittest.TestCase):
    def test_v01_ast_evaluator_blocks_bypass_and_executes_safe_code(self):
        # 合法教学代码可正常求值
        ok, out = exercises._run_pure_python("s = 'hello'\nprint(s.upper(), len(s))")
        self.assertTrue(ok)
        self.assertEqual(out, "HELLO 5")

        # 各类绕过模式全部拒绝（不派生子进程）
        for bad in (
            "print(().__class__.__bases__)",
            "f = eval\nprint(f('1+1'))",
            "__import__('os')\nprint(1)",
            "print('{0.__class__}'.format(1))",
            "x = 'a' * 100000\nprint(len(x))",
            "while True:\n    pass\nprint(1)",
            "print(2 ** 10000)",
        ):
            ok_bad, _ = exercises._run_pure_python(bad)
            self.assertFalse(ok_bad, f"应拒绝危险/越界片段：{bad}")

    def test_v04_loopback_rejects_127_prefix_domains(self):
        self.assertTrue(server._loopback("127.0.0.1"))
        self.assertTrue(server._loopback("127.0.0.5"))
        self.assertTrue(server._loopback("localhost"))
        self.assertTrue(server._loopback("::1"))
        self.assertFalse(server._loopback("127.evil.example"))
        self.assertFalse(server._loopback("127.0.0.1.nip.io"))

    def test_v02_v04_api_token_and_files_work_blocklist(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            work = root / ".work"
            (work / "jobs").mkdir(parents=True)
            (work / "job-sources.json").write_text("{}", encoding="utf-8")
            (work / "ch1" / "png").mkdir(parents=True)
            (work / "ch1" / "png" / "Slide001.png").write_bytes(b"png")

            client = server.app.test_client()
            with (
                mock.patch.object(paths, "DEFAULT_WORK_DIR", work),
                mock.patch.dict(os.environ, {server.API_TOKEN_ENV: "secret-tok-123"}, clear=False),
            ):
                # 无令牌访问业务接口返回 401
                self.assertEqual(client.get("/api/courses").status_code, 401)
                # 无令牌访问 /api/health 仅返最小健康态，不泄露路径/PID/请求日志
                h = client.get("/api/health")
                self.assertEqual(h.status_code, 200)
                hdata = h.get_json()
                self.assertEqual(hdata["service"], "lectio")
                self.assertNotIn("repoRoot", hdata)
                self.assertNotIn("requests", hdata)

                # 带令牌访问允许的静态图返 200 且带 nosniff
                ok_img = client.get("/files/work/ch1/png/Slide001.png?token=secret-tok-123")
                self.assertEqual(ok_img.status_code, 200)
                self.assertEqual(ok_img.headers.get("X-Content-Type-Options"), "nosniff")
                ok_img.close()

                # 内部状态文件即使带令牌也禁止通过 /files/ 下载
                blocked = client.get(
                    "/files/work/job-sources.json",
                    headers={server.API_TOKEN_HEADER: "secret-tok-123"},
                )
                self.assertEqual(blocked.status_code, 403)

    def test_v02_base_url_origin_change_clears_saved_key(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with (
                mock.patch.object(paths, "STATE_DIR", root / ".state"),
                mock.patch.dict(os.environ, {"LECTIO_KEYFILE": str(root / "master.key")}, clear=False),
            ):
                p = {"id": "ds", "name": "DS", "baseUrl": "https://api.example.com/v1", "textModel": "m1"}
                providers.sync([p], {"text": "ds", "vision": "ds"})
                providers.set_key("ds", "sk-real-secret-key-9999")
                self.assertEqual(providers.resolve().api_key, "sk-real-secret-key-9999")

                # 修改同源路径或模型名，Key 保留
                providers.sync([{**p, "baseUrl": "https://api.example.com/v2", "textModel": "m2"}], None)
                self.assertEqual(providers.resolve().api_key, "sk-real-secret-key-9999")

                # 降级为 HTTP（非纯升级）必须清空旧 Key
                providers.sync([{**p, "baseUrl": "http://api.example.com/v2"}], None)
                self.assertEqual(providers.resolve().api_key, "")

                # 同主机名从 HTTP 纯升级到 HTTPS（例如误填的百炼专属地址升级为 HTTPS）应保留 Key
                providers.set_key("ds", "sk-upgrade-key-8888")
                providers.sync([{**p, "baseUrl": "https://api.example.com/v2"}], None)
                self.assertEqual(providers.resolve().api_key, "sk-upgrade-key-8888")

                # 修改源站域名后，必须立即清空旧 Key
                providers.sync([{**p, "baseUrl": "https://attacker.example/v1"}], None)
                self.assertEqual(providers.resolve().api_key, "")

                # 非法协议拒绝入库
                with self.assertRaises(ValueError):
                    providers.sync([{**p, "baseUrl": "file:///etc/passwd"}], None)

    def test_v02_safe_redirect_strips_authorization_and_blocks_downgrade(self):
        handler = net._SafeRedirectHandler()
        req = urllib.request.Request(
            "https://api.example.com/v1/models",
            headers={"Authorization": "Bearer sk-secret-123"},
            method="GET",
        )
        # 跨主机重定向必须剥离 Authorization
        redirected = handler.redirect_request(req, None, 302, "Found", {}, "https://other.example.com/trap")
        self.assertIsNotNone(redirected)
        assert redirected is not None
        self.assertIsNone(redirected.get_header("Authorization"))

        # HTTPS -> HTTP 降级与 file:// 必须直接拦截
        with self.assertRaises(urllib.error.HTTPError):
            handler.redirect_request(req, None, 302, "Found", {}, "http://api.example.com/v1/models")
        with self.assertRaises(urllib.error.HTTPError):
            handler.redirect_request(req, None, 302, "Found", {}, "file:///C:/Windows/win.ini")

    def test_v10_ffmpeg_escapes_single_quotes(self):
        with tempfile.TemporaryDirectory() as tmp:
            srt = Path(tmp) / "teacher's_slide.srt"
            srt.write_text("", encoding="utf-8")
            vf = video.subtitle_filter(srt, style="FontSize=24',evil=1")
            self.assertIn(r"teacher\'s_slide.srt", vf)
            self.assertNotIn("',evil=1", vf)

            clip = Path(tmp) / "o'neil.mp4"
            clip.write_bytes(b"mp4")
            lst = video.write_concat_list([(clip, srt)], Path(tmp) / "concat.txt")
            text = lst.read_text(encoding="utf-8")
            self.assertIn(r"o'\''neil.mp4", text)

    def test_v11_qwen_download_rejects_file_and_loopback_in_strict_mode(self):
        for bad in (
            "file:///C:/Windows/win.ini",
            "http://127.0.0.1:8765/api/health",
            "http://localhost:8765/api/health",
            "http://192.168.1.10/secret.wav",
            "http://169.254.169.254/latest/meta-data",
        ):
            with self.assertRaises(ValueError, msg=f"应拦截危险地址：{bad}"):
                tts_qwen._download(bad, 2.0, strict_public=True)

    def test_v18_non_finite_budget_rejected(self):
        client = server.app.test_client()
        for bad in ("nan", "inf", "-inf", True):
            resp = client.post("/api/jobs", json={"kind": "dry-run", "budgetCny": bad})
            self.assertEqual(resp.status_code, 400)
        with self.assertRaises(ValueError):
            llm.LLMClient("sk-x", budget_cny=float("nan"))
        with self.assertRaises(ValueError):
            llm.LLMClient("sk-x", budget_cny=float("inf"))

    def test_v22_pronunciation_handles_backslashes(self):
        out = tts.apply_pronunciation("使用 AI 处理路径", {"AI": r"人工智能\1\g<0>\\"})
        self.assertIn(r"人工智能\1\g<0>\\", out)

    def test_v23_relocate_blocks_dotdot_and_outside_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "ws"
            root.mkdir()
            outside = Path(tmp) / "secret.txt"
            outside.write_text("top-secret", encoding="utf-8")
            with mock.patch.object(paths, "REPO_ROOT", root):
                self.assertIsNone(paths.relocate_within_root(outside))
                self.assertIsNone(paths.relocate_within_root(root / ".work" / ".." / ".." / "secret.txt"))

    def test_v24_secretbox_binary_keyfile_roundtrip_50x(self):
        # 回归：此前缺少 O_BINARY 时随机字节含 0x0a 会在 Windows 触发约 12% 概率解密失败
        for i in range(50):
            with tempfile.TemporaryDirectory() as tmp:
                kf = Path(tmp) / "master.key"
                with mock.patch.dict(os.environ, {"LECTIO_KEYFILE": str(kf)}, clear=False):
                    ct = secretbox.protect(f"sk-roundtrip-{i}")
                    self.assertEqual(secretbox.unprotect(ct), f"sk-roundtrip-{i}")


if __name__ == "__main__":
    unittest.main()
