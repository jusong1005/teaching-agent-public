"""代码签名（可选）：配了证书就给桌面壳、安装包和本机服务的 exe 签名；没配就什么都不做。

没签名的安装包第一次运行时，Windows SmartScreen 会拦一下（「Windows 已保护你的电脑」），
老师要点「更多信息 → 仍要运行」。有了代码签名证书以后，设好下面的环境变量（二选一）再跑 build.cmd：

    LECTIO_SIGN_THUMBPRINT     证书指纹（SHA1）。证书要已经导入「当前用户 → 个人」证书存储
      LECTIO_SIGN_TIMESTAMP_URL  时间戳服务器（RFC 3161），默认 http://timestamp.digicert.com
    LECTIO_SIGN_COMMAND        自定义签名命令，%1 代表要签名的文件（U 盾、云签名服务用这个）。
                                       路径里有空格就用双引号括起来，例如：
                                       signtool sign /fd sha256 /tr http://timestamp.digicert.com /td sha256 /a %1

环境变量请在「系统属性 → 环境变量」或 PowerShell（`$env:名字 = "值"`）里设：
在 .cmd 文件里写 `set` 的话，`%1` 会被当成批处理参数替换掉。

build.cmd 会自动调用这个脚本，一般不用手动跑：
    py -3.12 sign.py config        写 .build/sign.conf.json（tauri build 叠加这份配置，签桌面壳和安装包）；
                                   没配签名就删掉它
    py -3.12 sign.py file <文件>   签一个文件（build_backend.py 用它签本机服务的 exe）
"""

from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
CONFIG = HERE / ".build" / "sign.conf.json"
DEFAULT_TIMESTAMP = "http://timestamp.digicert.com"


def _env(name: str) -> str:
    return os.environ.get(name, "").strip()


def _split(command: str) -> list[str]:
    """按 Windows 命令行的习惯拆：双引号括起来的算一段（路径里常有空格），反斜杠不是转义符"""
    return [p[1:-1] if len(p) >= 2 and p[0] == p[-1] == '"' else p for p in shlex.split(command, posix=False)]


def settings() -> dict | None:
    """环境变量里的签名设置（tauri 配置 `bundle.windows` 的写法）；没配返回 None。"""
    command = _env("LECTIO_SIGN_COMMAND")
    if command:
        parts = _split(command)
        if not any("%1" in arg for arg in parts[1:]):
            raise SystemExit("LECTIO_SIGN_COMMAND 里要有 %1（代表要签名的文件）")
        return {"signCommand": {"cmd": parts[0], "args": parts[1:]}}
    thumbprint = _env("LECTIO_SIGN_THUMBPRINT").replace(" ", "")
    if thumbprint:
        return {
            "certificateThumbprint": thumbprint,
            "digestAlgorithm": "sha256",
            "timestampUrl": _env("LECTIO_SIGN_TIMESTAMP_URL") or DEFAULT_TIMESTAMP,
            "tsp": True,
        }
    return None


def write_config() -> Path | None:
    current = settings()
    if not current:
        CONFIG.unlink(missing_ok=True)
        print("未配置代码签名：安装包不签名（配置方法见 sign.py 开头）")
        return None
    CONFIG.parent.mkdir(parents=True, exist_ok=True)
    CONFIG.write_text(json.dumps({"bundle": {"windows": current}}, ensure_ascii=False, indent=2), encoding="utf-8")
    how = "自定义签名命令" if "signCommand" in current else f"证书 {current['certificateThumbprint'][:8]}…"
    print(f"代码签名：{how}（{CONFIG.relative_to(HERE)}）")
    return CONFIG


def find_signtool() -> str | None:
    """signtool.exe：PATH 里的优先，否则在 Windows SDK 里找版本最新的 x64 版"""
    found = shutil.which("signtool")
    if found:
        return found
    roots: list[Path] = []
    try:
        import winreg

        for flag in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
            try:
                with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows Kits\Installed Roots",
                                    0, winreg.KEY_READ | flag) as key:
                    roots.append(Path(winreg.QueryValueEx(key, "KitsRoot10")[0]))
            except OSError:
                pass
    except ImportError:
        pass
    roots.append(Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Windows Kits" / "10")
    for root in roots:
        tools = sorted((root / "bin").glob("10.*/x64/signtool.exe"),
                       key=lambda p: [int(x) for x in p.parent.parent.name.split(".") if x.isdigit()], reverse=True)
        if tools:
            return str(tools[0])
    return None


def sign_file(path: Path) -> bool:
    """给一个文件签名；没配签名返回 False。签名失败直接退出（不出一个只签了一半的安装包）"""
    current = settings()
    if not current:
        return False
    if "signCommand" in current:
        spec = current["signCommand"]
        cmd = [spec["cmd"], *(arg.replace("%1", str(path)) for arg in spec["args"])]
    else:
        tool = find_signtool()
        if not tool:
            raise SystemExit("找不到 signtool.exe：装 Windows SDK，或者用 LECTIO_SIGN_COMMAND 指定签名命令")
        cmd = [tool, "sign", "/sha1", current["certificateThumbprint"], "/fd", "sha256",
               "/tr", current["timestampUrl"], "/td", "sha256", str(path)]
    print(f"签名：{path.name}", flush=True)
    done = subprocess.run(cmd)
    if done.returncode != 0:
        raise SystemExit(f"签名失败（退出码 {done.returncode}）：{path}")
    return True


def main(argv: list[str]) -> int:
    if argv[:1] == ["config"] and len(argv) == 1:
        write_config()
        return 0
    if argv[:1] == ["file"] and len(argv) == 2:
        if not sign_file(Path(argv[1])):
            print("未配置代码签名，跳过")
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
