"""安装版（PyInstaller 打包）相关的单元测试：入口分派、路径解析、只读资源的位置。

不真的打包：`sys.frozen` 在子进程里手动设上，模拟 PyInstaller 的运行环境。

运行：
    cd 代码
    python -m unittest backend.tests.test_packaging -v
"""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

_BACKEND = Path(__file__).resolve().parent.parent
_SRC = _BACKEND / "src"
for _path in (_SRC, _BACKEND):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from lectio import paths, tts  # noqa: E402

_spec = importlib.util.spec_from_file_location("ta_sidecar_for_tests", _BACKEND / "sidecar.py")
sidecar = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sidecar)


class TestSidecarDispatch(unittest.TestCase):
    """一个 exe 两种用法：`cli` 跑生成任务，其余（含不带子命令）起本机服务。"""

    def setUp(self):
        self.cli = types.SimpleNamespace(main=mock.Mock(return_value=4))
        self.server = types.SimpleNamespace(main=mock.Mock(return_value=0))
        patch = mock.patch.dict(sys.modules, {"cli": self.cli, "server": self.server})
        patch.start()
        self.addCleanup(patch.stop)

    def test_cli_subcommand_passes_the_rest_through(self):
        code = sidecar.main(["cli", "--tts-only", "D:/课程", "--pages", "3"])
        self.cli.main.assert_called_once_with(["--tts-only", "D:/课程", "--pages", "3"])
        self.server.main.assert_not_called()
        self.assertEqual(code, 4)  # 退出码原样带回去：任务中心靠它认「到预算上限已停」

    def test_serve_subcommand_and_default_start_the_api(self):
        sidecar.main(["serve", "--port", "9000"])
        self.server.main.assert_called_with(["--port", "9000"])
        sidecar.main(["--port", "9001"])
        self.server.main.assert_called_with(["--port", "9001"])
        sidecar.main([])
        self.server.main.assert_called_with([])
        self.cli.main.assert_not_called()


def _paths_in_child(env: dict[str, str], frozen: bool, meipass: str = "") -> dict[str, str]:
    """在子进程里导入 paths（它在导入时就把目录算好了），返回算出来的几个目录。"""
    setup = "import sys\n"
    if frozen:
        setup += f"sys.frozen = True\nsys._MEIPASS = {meipass!r}\n"
    code = setup + (
        f"sys.path.insert(0, {str(_SRC)!r})\n"
        "import json\n"
        "from lectio import paths\n"
        "print(json.dumps({'root': str(paths.REPO_ROOT), 'assets': str(paths.ASSETS_DIR),"
        " 'state': str(paths.STATE_DIR), 'out': str(paths.DEFAULT_OUT_DIR), 'frozen': paths.FROZEN}))\n"
    )
    clean = {k: v for k, v in os.environ.items() if k not in ("LECTIO_ROOT", "LECTIO_STATE")}
    done = subprocess.run([sys.executable, "-c", code], env={**clean, **env}, capture_output=True,
                          text=True, encoding="utf-8", check=True)
    return json.loads(done.stdout)


class TestPackagedPaths(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)

    def test_shell_given_data_dir_holds_everything(self):
        """壳用 LECTIO_ROOT 指定数据目录：课件、产物、状态库都在里面。"""
        root = self.tmp / "workspace"
        got = _paths_in_child({"LECTIO_ROOT": str(root)}, frozen=True, meipass=str(self.tmp / "_internal"))
        self.assertTrue(got["frozen"])
        self.assertEqual(Path(got["root"]), root.resolve())
        self.assertEqual(Path(got["out"]), root.resolve() / "output")
        self.assertEqual(Path(got["state"]), root.resolve() / ".state")
        # 只读资源跟着程序走，不在数据目录里
        self.assertEqual(Path(got["assets"]), self.tmp / "_internal" / "assets")

    def test_packaged_without_data_dir_falls_back_to_user_dir(self):
        """单独双击 exe（没有壳传数据目录）：别写进安装目录的 _internal 里。"""
        got = _paths_in_child({"LOCALAPPDATA": str(self.tmp)}, frozen=True, meipass=str(self.tmp / "_internal"))
        self.assertEqual(Path(got["root"]), self.tmp / "Lectio" / "workspace")

    def test_source_run_is_unchanged(self):
        got = _paths_in_child({}, frozen=False)
        self.assertFalse(got["frozen"])
        self.assertEqual(Path(got["root"]), _BACKEND.parent.parent)
        self.assertEqual(Path(got["assets"]), _BACKEND.parent / "assets")


class TestAssets(unittest.TestCase):
    def test_pronunciation_table_is_found_even_when_data_dir_moves(self):
        """发音表是随程序分发的资源：换了数据目录（安装版）也要找得到。"""
        self.assertTrue((paths.ASSETS_DIR / tts.PRONUNCIATION_FILE).is_file())
        with mock.patch.object(paths, "REPO_ROOT", Path(tempfile.gettempdir()) / "别处"):
            self.assertTrue(tts.load_pronunciation())

    def test_spec_bundles_every_runtime_resource(self):
        """打包配方要带上提示词和发音表，否则安装版一跑生成就找不到提示词。"""
        spec = (_BACKEND.parent / "desktop" / "backend.spec").read_text(encoding="utf-8")
        self.assertIn("prompt_files", spec)
        self.assertIn("pronunciation.json", spec)
        self.assertIn("sidecar.py", spec)

    def test_spec_turns_on_utf8_mode(self):
        """打包版不读 PYTHONUTF8，UTF-8 模式要在配方里开：否则数据目录路径里有 ✅ 之类字符时本机服务起不来。"""
        spec = (_BACKEND.parent / "desktop" / "backend.spec").read_text(encoding="utf-8")
        self.assertIn('("X utf8=1", None, "OPTION")', spec)

    def test_nsis_uninstall_hook_cleans_workspace_when_requested(self):
        """卸载勾了「删除应用数据」时，NSIS 钩子要顺手清掉默认 workspace 目录。"""
        tauri_dir = _BACKEND.parent / "desktop" / "src-tauri"
        conf = json.loads((tauri_dir / "tauri.conf.json").read_text(encoding="utf-8"))
        hook_rel = conf["bundle"]["windows"]["nsis"]["installerHooks"]
        hook_path = (tauri_dir / hook_rel).resolve()
        self.assertTrue(hook_path.is_file(), f"缺少 NSIS 钩子文件：{hook_path}")
        text = hook_path.read_text(encoding="utf-8")
        self.assertIn("NSIS_HOOK_POSTUNINSTALL", text)
        self.assertIn("$DeleteAppDataCheckboxState", text)
        self.assertIn("$INSTDIR\\workspace", text)
        self.assertIn("$UpdateMode", text)


if __name__ == "__main__":
    unittest.main()
