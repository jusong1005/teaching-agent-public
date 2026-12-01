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


if __name__ == "__main__":
    unittest.main()
