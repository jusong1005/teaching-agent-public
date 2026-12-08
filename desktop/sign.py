"""代码签名与自动更新清单（可选）：
- Windows 代码签名：配了证书就给桌面壳、安装包和本机服务的 exe 签名；没配就跳过。
- Tauri Updater 签名：检测到 TAURI_SIGNING_PRIVATE_KEY 或 ~/.tauri/lectio-updater.key 时，
  自动开启 createUpdaterArtifacts 产出 .exe.sig，并在构建后生成标准 latest.json；
  未配置私钥（例如外部开发者 clone 公开库自行编译）时自动跳过，保证普通打包不报错。

环境变量（Windows Authenticode 代码签名，可选，二选一）：
    LECTIO_SIGN_THUMBPRINT     证书指纹（SHA1）。证书要已经导入「当前用户 → 个人」证书存储
      LECTIO_SIGN_TIMESTAMP_URL  时间戳服务器（RFC 3161），默认 http://timestamp.digicert.com
    LECTIO_SIGN_COMMAND        自定义签名命令，%1 代表要签名的文件（U 盾、云签名服务用这个）

环境变量（Tauri 自动更新 Ed25519 签名，可选）：
    TAURI_SIGNING_PRIVATE_KEY  私钥内容或私钥文件路径（默认自动探测 ~/.tauri/lectio-updater.key）
    LECTIO_PUBLIC_REPO         公开 Release 仓库，默认 jusong1005/teaching-agent-public

build.cmd 会自动调用这个脚本：
    py -3.12 sign.py config                     写 .build/sign.conf.json（按需叠加代码签名与 updater 产物开关）
    py -3.12 sign.py file <文件>                给单个 exe 签名（build_backend.py 调用）
    py -3.12 sign.py manifest [--notes <说明>]  构建完成后读取 .exe.sig 生成 latest.json
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
CONFIG = HERE / ".build" / "sign.conf.json"
TAURI_CONF = HERE / "src-tauri" / "tauri.conf.json"
NSIS_DIR = HERE / "src-tauri" / "target" / "release" / "bundle" / "nsis"
DEFAULT_UPDATER_KEY = Path.home() / ".tauri" / "lectio-updater.key"
DEFAULT_PUBLIC_REPO = "jusong1005/teaching-agent-public"
DEFAULT_TIMESTAMP = "http://timestamp.digicert.com"


def _env(name: str) -> str:
    return os.environ.get(name, "").strip()


def _split(command: str) -> list[str]:
    """按 Windows 命令行的习惯拆：双引号括起来的算一段（路径里常有空格），反斜杠不是转义符"""
    return [p[1:-1] if len(p) >= 2 and p[0] == p[-1] == '"' else p for p in shlex.split(command, posix=False)]


def settings() -> dict | None:
    """环境变量里的 Windows 代码签名设置（tauri 配置 `bundle.windows` 的写法）；没配返回 None。"""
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


def updater_key_configured(default_key_path: Path | None = None) -> bool:
    """本机是否配置了 Tauri 自动更新私钥（环境变量或 ~/.tauri/lectio-updater.key）。"""
    env_val = _env("TAURI_SIGNING_PRIVATE_KEY")
    if env_val:
        if "untrusted comment:" in env_val or len(env_val) > 80:
            return True
        try:
            return Path(env_val).is_file()
        except OSError:
            return False
    key_file = default_key_path if default_key_path is not None else DEFAULT_UPDATER_KEY
    return key_file.is_file()


def build_overlay_dict(default_key_path: Path | None = None) -> dict | None:
    """组装写入 .build/sign.conf.json 的叠加配置；代码签名与自动更新均未配置时返回 None。"""
    win_sign = settings()
    has_updater = updater_key_configured(default_key_path)
    if not win_sign and not has_updater:
        return None
    bundle: dict = {}
    if win_sign:
        bundle["windows"] = win_sign
    if has_updater:
        bundle["createUpdaterArtifacts"] = True
    return {"bundle": bundle}


def write_config(config_path: Path = CONFIG, default_key_path: Path | None = None) -> Path | None:
    overlay = build_overlay_dict(default_key_path)
    if not overlay:
        config_path.unlink(missing_ok=True)
        print("未配置代码签名与自动更新私钥：构建普通安装包（配置方法见 sign.py 开头）")
        return None

    config_path.parent.mkdir(parents=True, exist_ok=True)
    config_path.write_text(json.dumps(overlay, ensure_ascii=False, indent=2), encoding="utf-8")

    bundle = overlay["bundle"]
    parts: list[str] = []
    if "windows" in bundle:
        win = bundle["windows"]
        parts.append("自定义代码签名" if "signCommand" in win else f"证书签名 {win['certificateThumbprint'][:8]}…")
    else:
        parts.append("未配 Windows 代码签名")
    if bundle.get("createUpdaterArtifacts"):
        parts.append("已开启自动更新签名（.sig）")
    print(f"构建叠加配置：{' · '.join(parts)}（{config_path.name}）")
    return config_path


def _compact_note_line(text: str, max_chars: int = 44) -> str:
    """将 README 里的详细条目提炼为适合软件内更新弹窗阅读的一句话摘要。"""
    clean = re.sub(r"\*\*(.+?)\*\*", r"\1", text).replace("`", "").strip()
    clean = re.sub(r"\s+", " ", clean).rstrip("；;。")
    if len(clean) <= max_chars:
        return clean
    # 长条目先去掉补充括号说明，再优先取首分句
    short = re.sub(r"（[^（）]*）|\([^()]*\)", "", clean).strip().rstrip("；;，,。")
    if len(short) <= max_chars:
        return short
    first = re.split(r"[；;。]|，(?:并|同时|支持|彻底|避免)", short, maxsplit=1)[0].strip().rstrip("，,：:")
    if 6 <= len(first) <= max_chars:
        return first
    if "：" in short:
        head = short.split("：", 1)[0].strip()
        if 4 <= len(head) <= max_chars:
            return head
    return short[: max_chars - 1].rstrip("，,、：: ") + "…"


def extract_readme_notes(
    version: str,
    readme_path: Path | None = None,
    *,
    max_items: int = 4,
    max_chars: int = 44,
) -> str:
    """从 README.md「版本记录」提取指定版本号（如 0.3.3）的精简更新条目，供弹窗直接展示。"""
    target = readme_path if readme_path is not None else (HERE.parent / "README.md")
    if not target.is_file():
        return ""
    ver = version.lstrip("v").strip()
    if not ver:
        return ""
    header_re = re.compile(rf"^\s*-\s+\*\*`?v?{re.escape(ver)}`?\*\*")
    lines = target.read_text(encoding="utf-8").splitlines()
    bullets: list[str] = []
    collecting = False
    for line in lines:
        if not collecting:
            if header_re.match(line):
                collecting = True
            continue
        if re.match(r"^\s{2,}-\s+", line):
            raw = re.sub(r"^\s{2,}-\s+", "", line).strip()
            text = _compact_note_line(raw, max_chars=max_chars)
            if text:
                bullets.append(f"• {text}")
                if len(bullets) >= max_items:
                    break
        elif line.strip():
            break
    return "\n".join(bullets)


def build_latest_manifest(
    *,
    version: str,
    signature: str,
    exe_name: str,
    repo: str = DEFAULT_PUBLIC_REPO,
    notes: str = "",
    pub_date: str | None = None,
) -> dict:
    """生成符合 Tauri v2 Updater 规范的 latest.json 字典。"""
    ver = version.lstrip("v").strip()
    stamp = pub_date or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    clean_notes = notes.strip() or f"Lectio v{ver} 版本更新，详见 GitHub Releases 发布说明。"
    url = f"https://github.com/{repo.strip('/')}/releases/download/v{ver}/{exe_name}"
    return {
        "version": ver,
        "notes": clean_notes,
        "pub_date": stamp,
        "platforms": {
            "windows-x86_64": {
                "signature": signature.strip(),
                "url": url,
            }
        },
    }


def write_manifest(
    *,
    tauri_conf_path: Path = TAURI_CONF,
    nsis_dir: Path = NSIS_DIR,
    notes: str = "",
    out_path: Path | None = None,
) -> Path | None:
    """读取构建生成的 .exe.sig，在 nsis 目录写出 latest.json；无 .sig 时优雅跳过。"""
    conf = json.loads(tauri_conf_path.read_text(encoding="utf-8"))
    product = conf.get("productName", "Lectio")
    version = str(conf.get("version", "")).strip()
    if not version:
        raise SystemExit(f"{tauri_conf_path} 缺少 version 字段")

    exe_name = f"{product}_{version}_x64-setup.exe"
    sig_path = nsis_dir / f"{exe_name}.sig"
    if not sig_path.is_file():
        print(f"未找到 {sig_path.name}，跳过 latest.json 生成")
        return None

    sig_text = sig_path.read_text(encoding="utf-8").strip()
    if not sig_text:
        raise SystemExit(f"签名文件为空：{sig_path}")

    repo = _env("LECTIO_PUBLIC_REPO") or DEFAULT_PUBLIC_REPO
    resolved_notes = notes.strip() or extract_readme_notes(version)
    manifest = build_latest_manifest(
        version=version,
        signature=sig_text,
        exe_name=exe_name,
        repo=repo,
        notes=resolved_notes,
    )
    target = out_path or (nsis_dir / "latest.json")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"已生成自动更新清单：{target}")
    return target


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
    if argv[:1] == ["manifest"]:
        parser = argparse.ArgumentParser(prog="sign.py manifest")
        parser.add_argument("--notes", default="", help="写入 latest.json 的更新说明文本")
        parser.add_argument("--notes-file", default="", help="从文件读取更新说明文本")
        parser.add_argument("--out", default="", help="输出 latest.json 路径（默认在 nsis/ 目录下）")
        args = parser.parse_args(argv[1:])
        notes = args.notes
        if args.notes_file:
            notes = Path(args.notes_file).read_text(encoding="utf-8")
        out = Path(args.out) if args.out else None
        write_manifest(notes=notes, out_path=out)
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
