from __future__ import annotations

import importlib.util
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


def _load_sign_module():
    root = Path(__file__).resolve().parents[2]
    sign_py = root / "desktop" / "sign.py"
    spec = importlib.util.spec_from_file_location("desktop_sign", sign_py)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class UpdaterManifestTests(unittest.TestCase):
    def setUp(self):
        self.sign = _load_sign_module()

    def test_overlay_skipped_when_no_keys_present(self):
        with tempfile.TemporaryDirectory() as tmp:
            missing_key = Path(tmp) / "no-such.key"
            conf_out = Path(tmp) / "sign.conf.json"
            conf_out.write_text("{}", encoding="utf-8")
            with patch.dict(
                os.environ,
                {
                    "LECTIO_SIGN_COMMAND": "",
                    "LECTIO_SIGN_THUMBPRINT": "",
                    "TAURI_SIGNING_PRIVATE_KEY": "",
                },
                clear=False,
            ):
                res = self.sign.write_config(config_path=conf_out, default_key_path=missing_key)
                self.assertIsNone(res)
                self.assertFalse(conf_out.exists())

    def test_overlay_enables_updater_artifacts_when_key_exists(self):
        with tempfile.TemporaryDirectory() as tmp:
            key_file = Path(tmp) / "lectio-updater.key"
            key_file.write_text("dummy-private-key", encoding="utf-8")
            conf_out = Path(tmp) / "sign.conf.json"
            with patch.dict(
                os.environ,
                {
                    "LECTIO_SIGN_COMMAND": "",
                    "LECTIO_SIGN_THUMBPRINT": "",
                    "TAURI_SIGNING_PRIVATE_KEY": "",
                },
                clear=False,
            ):
                res = self.sign.write_config(config_path=conf_out, default_key_path=key_file)
                self.assertEqual(res, conf_out)
                data = json.loads(conf_out.read_text(encoding="utf-8"))
                self.assertEqual(data, {"bundle": {"createUpdaterArtifacts": True}})

    def test_write_manifest_generates_valid_tauri_v2_latest_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            tauri_conf = tmp_path / "tauri.conf.json"
            tauri_conf.write_text(
                json.dumps({"productName": "Lectio", "version": "0.3.2"}),
                encoding="utf-8",
            )
            nsis_dir = tmp_path / "nsis"
            nsis_dir.mkdir()
            sig_path = nsis_dir / "Lectio_0.3.2_x64-setup.exe.sig"
            sig_path.write_text("dW50cnVzdGVkIGNvbW1lbnQ6IHNpZw==\n", encoding="utf-8")

            out = self.sign.write_manifest(
                tauri_conf_path=tauri_conf,
                nsis_dir=nsis_dir,
                notes="修复题库导出与自动更新体验",
            )
            self.assertIsNotNone(out)
            assert out is not None
            manifest = json.loads(out.read_text(encoding="utf-8"))
            self.assertEqual(manifest["version"], "0.3.2")
            self.assertEqual(manifest["notes"], "修复题库导出与自动更新体验")
            self.assertIn("windows-x86_64", manifest["platforms"])
            win = manifest["platforms"]["windows-x86_64"]
            self.assertEqual(win["signature"], "dW50cnVzdGVkIGNvbW1lbnQ6IHNpZw==")
            self.assertEqual(
                win["url"],
                "https://github.com/jusong1005/teaching-agent-public/releases/download/v0.3.2/Lectio_0.3.2_x64-setup.exe",
            )

    def test_write_manifest_skips_gracefully_without_sig(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            tauri_conf = tmp_path / "tauri.conf.json"
            tauri_conf.write_text(
                json.dumps({"productName": "Lectio", "version": "0.3.2"}),
                encoding="utf-8",
            )
            nsis_dir = tmp_path / "nsis"
            nsis_dir.mkdir()
            out = self.sign.write_manifest(tauri_conf_path=tauri_conf, nsis_dir=nsis_dir)
            self.assertIsNone(out)
            self.assertFalse((nsis_dir / "latest.json").exists())

    def test_extract_readme_notes_reads_version_bullets(self):
        with tempfile.TemporaryDirectory() as tmp:
            readme = Path(tmp) / "README.md"
            readme.write_text(
                "### 版本记录\n\n"
                "- **`v0.3.3`**（当前版本）\n"
                "  - **模型配置全面拆分**：文本与语音分开配置；\n"
                "  - 修复 `qwen-vl-max` 误报。\n"
                "- **`v0.3.2`**\n"
                "  - 旧版本说明\n",
                encoding="utf-8",
            )
            notes = self.sign.extract_readme_notes("0.3.3", readme)
            self.assertIn("• 模型配置全面拆分：文本与语音分开配置", notes)
            self.assertIn("• 修复 qwen-vl-max 误报", notes)
            self.assertNotIn("旧版本说明", notes)


class MacSecretBoxTests(unittest.TestCase):
    def test_macbox_roundtrip_and_tamper_detection(self):
        import sys as _sys

        src = Path(__file__).resolve().parents[1] / "src"
        if str(src) not in _sys.path:
            _sys.path.insert(0, str(src))
        from lectio import secretbox

        with tempfile.TemporaryDirectory() as tmp:
            keyfile = Path(tmp) / "master.key"
            with patch.dict(os.environ, {"LECTIO_KEYFILE": str(keyfile)}, clear=False):
                token = secretbox.protect("sk-test-1234567890")
                self.assertTrue(token.startswith(secretbox.MACBOX_PREFIX))
                self.assertTrue(secretbox.is_ciphertext(token))
                self.assertEqual(secretbox.unprotect(token), "sk-test-1234567890")

                # 换到另一台电脑（无对应 master.key 或不同 master.key）必须拒绝解密
                other_key = Path(tmp) / "other.key"
                other_key.write_bytes(b"x" * 32)
                with patch.dict(os.environ, {"LECTIO_KEYFILE": str(other_key)}, clear=False):
                    with self.assertRaises(OSError):
                        secretbox.unprotect(token)


class MacInstallerHelperTests(unittest.TestCase):
    def setUp(self):
        root = Path(__file__).resolve().parents[2]
        installer_py = root / "desktop" / "build_macos_installer.py"
        spec = importlib.util.spec_from_file_location("desktop_macos_installer", installer_py)
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        self.mod = mod

    def test_disable_bundle_relocation_rewrites_component_plist(self):
        import plistlib

        raw = plistlib.dumps([{"RootRelativeBundlePath": "Lectio.app", "BundleIsRelocatable": True}])
        patched = plistlib.loads(self.mod.disable_bundle_relocation(raw))
        self.assertEqual(len(patched), 1)
        self.assertFalse(patched[0]["BundleIsRelocatable"])
        self.assertTrue(patched[0]["BundleHasStrictIdentifier"])
        self.assertEqual(patched[0]["BundleOverwriteAction"], "upgrade")

    def test_distribution_xml_and_dmgbuild_settings(self):
        xml = self.mod.build_distribution_xml(
            product="Lectio",
            identifier="com.lectio.desktop",
            version="0.3.2",
            arch="aarch64",
            component_pkg_name="component.pkg",
        )
        self.assertIn('hostArchitectures="arm64"', xml)
        self.assertIn("component.pkg", xml)
        self.assertIn('enable_localSystem="true"', xml)

        src = self.mod.build_dmgbuild_settings_source(
            app_path=Path("/tmp/Lectio.app"),
            background_path=Path("/tmp/background.tiff"),
            icon_path=None,
        )
        self.assertIn("'Lectio.app': (180, 190)", src)
        self.assertIn("'Applications': (480, 190)", src)
        self.assertIn("show_toolbar = False", src)
        self.assertIn("show_status_bar = False", src)


    def test_ensure_ssl_certs_loads_ca_bundle_on_macos_without_default_cafile(self):
        import ssl
        import sys as _sys

        src = Path(__file__).resolve().parents[1] / "src"
        if str(src) not in _sys.path:
            _sys.path.insert(0, str(src))
        import lectio

        orig_ctx_factory = ssl._create_default_https_context
        fake_paths = ssl.DefaultVerifyPaths(
            None, None, "SSL_CERT_FILE", "/nonexistent/runner/cert.pem", "SSL_CERT_DIR", None
        )
        try:
            with (
                patch.dict(os.environ, {"SSL_CERT_FILE": ""}, clear=False),
                patch.object(_sys, "platform", "darwin"),
                patch.object(ssl, "get_default_verify_paths", return_value=fake_paths),
            ):
                cafile = lectio.ensure_ssl_certs()
                self.assertIsNotNone(cafile)
                assert cafile is not None
                self.assertTrue(Path(cafile).is_file())
                self.assertEqual(os.environ.get("SSL_CERT_FILE"), cafile)
                ctx = ssl._create_default_https_context()
                self.assertGreater(ctx.cert_store_stats().get("x509_ca", 0), 0)
        finally:
            ssl._create_default_https_context = orig_ctx_factory


if __name__ == "__main__":
    unittest.main()
