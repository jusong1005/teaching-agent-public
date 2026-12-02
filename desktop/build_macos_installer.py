"""macOS 安装包构建器：同时产出「双击直接向导安装」的 .pkg 与「左拖右引导界面」的 .dmg。

解决两个痛点：
1. Tauri 自带的 bundle_dmg.sh 依赖 AppleScript 操控 Finder 写 .DS_Store，
   在 GitHub Actions（CI=true）或未授权终端自动化权限的 Mac 上会跳过排版，
   导致打开 .dmg 变成无背景、Applications 排在左边的原始文件夹；
   这里改用纯 Python 的 dmgbuild 直接写二进制 .DS_Store + Retina 背景图，任何环境排版一致。
2. 习惯 Windows 安装向导的用户更期待双击「下一步 → 直接装进应用程序」，
   这里调用 macOS 原生 pkgbuild + productbuild 同步生成标准 .pkg 安装向导包。
"""

from __future__ import annotations

import argparse
from html import escape
import json
import os
import platform
import plistlib
import shutil
import subprocess
import sys
import tempfile
import venv
from pathlib import Path

HERE = Path(__file__).resolve().parent
TAURI_CONF = HERE / "src-tauri" / "tauri.conf.json"
DMG_ASSETS = HERE / "src-tauri" / "dmg"
DMG_VENV = HERE / ".build" / "dmg-venv"
DMGBUILD_SPEC = "dmgbuild==1.6.2"


def run(cmd: list[str | Path], **kwargs) -> subprocess.CompletedProcess:
    print("$", " ".join(str(c) for c in cmd), flush=True)
    return subprocess.run([str(c) for c in cmd], check=True, **kwargs)


def infer_arch_and_platform(arch: str | None, platform_key: str | None) -> tuple[str, str]:
    if not arch:
        machine = platform.machine().lower()
        arch = "aarch64" if machine in ("arm64", "aarch64") else "x64"
    if not platform_key:
        platform_key = "darwin-aarch64" if arch == "aarch64" else "darwin-x86_64"
    return arch, platform_key


def find_bundle_dir(target: str | None) -> Path:
    candidates: list[Path] = []
    if target:
        candidates.append(HERE / "src-tauri" / "target" / target / "release" / "bundle")
    candidates.append(HERE / "src-tauri" / "target" / "release" / "bundle")
    for root in candidates:
        if root.is_dir():
            return root
    raise SystemExit(f"未找到 Tauri bundle 输出目录：{candidates}")


def disable_bundle_relocation(plist_bytes: bytes) -> bytes:
    """禁止 macOS Installer 把应用重定位覆盖到 ~/Downloads 等旧副本，强制安装到 /Applications。"""
    items = plistlib.loads(plist_bytes)
    if isinstance(items, list):
        for entry in items:
            if isinstance(entry, dict):
                entry["BundleIsRelocatable"] = False
                entry["BundleHasStrictIdentifier"] = True
                entry["BundleOverwriteAction"] = "upgrade"
    return plistlib.dumps(items)


def build_distribution_xml(*, product: str, identifier: str, version: str, arch: str, component_pkg_name: str) -> str:
    host_arch = "arm64" if arch == "aarch64" else "x86_64,arm64"
    prod = escape(product)
    ident = escape(identifier)
    ver = escape(version)
    pkg_file = escape(component_pkg_name)
    return f"""<?xml version="1.0" encoding="utf-8"?>
<installer-gui-script minSpecVersion="2">
  <title>{prod} {ver}</title>
  <organization>{ident}</organization>
  <options customize="never" require-scripts="false" hostArchitectures="{host_arch}" rootVolumeOnly="true" />
  <domains enable_anywhere="false" enable_currentUserHome="false" enable_localSystem="true" />
  <welcome file="welcome.html" mime-type="text/html" />
  <conclusion file="conclusion.html" mime-type="text/html" />
  <choices-outline>
    <line choice="default">
      <line choice="{ident}" />
    </line>
  </choices-outline>
  <choice id="default" />
  <choice id="{ident}" visible="false">
    <pkg-ref id="{ident}" />
  </choice>
  <pkg-ref id="{ident}" version="{ver}" onConclusion="none">{pkg_file}</pkg-ref>
</installer-gui-script>
"""


def build_installer_html(*, product: str, version: str, stage: str) -> str:
    prod = escape(product)
    ver = escape(version)
    if stage == "welcome":
        heading = f"欢迎安装 {prod} v{ver}"
        body = (
            f"<p>本安装程序会将 <b>{prod}.app</b> 直接安装到 macOS 的「<b>应用程序（/Applications）</b>」文件夹。</p>"
            "<p>软件已内置 Python 运行环境与 FFmpeg 音视频组件，无需额外配置运行依赖；"
            "如果此前安装过旧版本，直接继续即可无损覆盖升级并保留原有课程数据与密钥配置。</p>"
            "<p>点击右下角「<b>继续</b>」开始安装。</p>"
        )
    else:
        heading = f"{prod} 已安装完成"
        body = (
            f"<p><b>{prod}</b> 已安装至「<b>应用程序（/Applications/{prod}.app）</b>」。</p>"
            "<p>你现在可以在「启动台（Launchpad）」或访达「应用程序」中打开它。</p>"
            "<p style='font-size:12px;opacity:0.82;'>提示：若首次启动弹出系统安全拦截，可在「系统设置 → 隐私与安全性」底部点击「仍要打开」，"
            f"或在终端执行一次 <code>xattr -cr /Applications/{prod}.app</code>。</p>"
        )
    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<style>
  :root {{ color-scheme: light dark; }}
  body {{
    font-family: -apple-system, BlinkMacSystemFont, "PingFang SC", "Hiragino Sans GB", sans-serif;
    font-size: 13.5px;
    line-height: 1.65;
    margin: 12px 8px;
  }}
  h2 {{ font-size: 18px; margin: 0 0 12px; }}
  p {{ margin: 0 0 10px; }}
  code {{ font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 12px; }}
</style>
</head>
<body>
  <h2>{heading}</h2>
  {body}
</body>
</html>
"""


def build_pkg(*, app_path: Path, out_pkg: Path, product: str, identifier: str, version: str, arch: str) -> None:
    """使用 macOS 原生 pkgbuild + productbuild 生成双击直接安装的向导式 .pkg。"""
    with tempfile.TemporaryDirectory(prefix="lectio-pkg-") as tmp:
        tmp_dir = Path(tmp)
        pkg_root = tmp_dir / "root"
        pkg_root.mkdir(parents=True, exist_ok=True)
        shutil.copytree(app_path, pkg_root / app_path.name, symlinks=True)

        comp_plist = tmp_dir / "component.plist"
        run(["/usr/bin/pkgbuild", "--analyze", "--root", pkg_root, comp_plist])
        comp_plist.write_bytes(disable_bundle_relocation(comp_plist.read_bytes()))

        comp_pkg = tmp_dir / "component.pkg"
        run(
            [
                "/usr/bin/pkgbuild",
                "--root",
                pkg_root,
                "--component-plist",
                comp_plist,
                "--identifier",
                identifier,
                "--version",
                version,
                "--install-location",
                "/Applications",
                comp_pkg,
            ]
        )

        res_dir = tmp_dir / "resources"
        res_dir.mkdir(parents=True, exist_ok=True)
        (res_dir / "welcome.html").write_text(
            build_installer_html(product=product, version=version, stage="welcome"), encoding="utf-8"
        )
        (res_dir / "conclusion.html").write_text(
            build_installer_html(product=product, version=version, stage="conclusion"), encoding="utf-8"
        )

        dist_xml = tmp_dir / "distribution.xml"
        dist_xml.write_text(
            build_distribution_xml(
                product=product,
                identifier=identifier,
                version=version,
                arch=arch,
                component_pkg_name=comp_pkg.name,
            ),
            encoding="utf-8",
        )

        out_pkg.unlink(missing_ok=True)
        run(
            [
                "/usr/bin/productbuild",
                "--distribution",
                dist_xml,
                "--resources",
                res_dir,
                "--package-path",
                tmp_dir,
                out_pkg,
            ]
        )


def ensure_dmgbuild_python() -> Path:
    py = DMG_VENV / "bin" / "python"
    if py.is_file():
        chk = subprocess.run([str(py), "-c", "import dmgbuild"], capture_output=True)
        if chk.returncode == 0:
            return py
        shutil.rmtree(DMG_VENV, ignore_errors=True)
    DMG_VENV.parent.mkdir(parents=True, exist_ok=True)
    venv.create(DMG_VENV, with_pip=True)
    run([py, "-m", "pip", "install", "--disable-pip-version-check", "-q", DMGBUILD_SPEC])
    return py


def build_dmgbuild_settings_source(*, app_path: Path, background_path: Path, icon_path: Path | None) -> str:
    icon_line = f"icon = {str(icon_path)!r}\n" if icon_path and icon_path.is_file() else ""
    app_name = app_path.name
    return f"""# Auto-generated dmgbuild settings for Lectio
format = 'UDZO'
compression_level = 9
size = None
files = [{str(app_path)!r}]
symlinks = {{'Applications': '/Applications'}}
hide_extensions = [{app_name!r}]
{icon_line}background = {str(background_path)!r}
show_status_bar = False
show_tab_view = False
show_toolbar = False
show_pathbar = False
show_sidebar = False
sidebar_width = 180
window_rect = ((220, 180), (660, 428))
default_view = 'icon-view'
show_icon_preview = False
include_icon_view_settings = 'auto'
include_list_view_settings = 'auto'
arrange_by = None
grid_offset = (0, 0)
grid_spacing = 100
scroll_position = (0, 0)
label_pos = 'bottom'
text_size = 13
icon_size = 104
icon_locations = {{
    {app_name!r}: (180, 190),
    'Applications': (480, 190),
}}
"""


def build_dmg(*, app_path: Path, out_dmg: Path, volume_name: str) -> None:
    """使用纯 Python dmgbuild 写出精确 .DS_Store 布局与 Retina 背景图，不依赖 Finder AppleScript。"""
    py = ensure_dmgbuild_python()
    bg_1x = DMG_ASSETS / "background.png"
    bg_2x = DMG_ASSETS / "background@2x.png"
    icon_icns = HERE / "src-tauri" / "icons" / "icon.icns"

    with tempfile.TemporaryDirectory(prefix="lectio-dmg-") as tmp:
        tmp_dir = Path(tmp)
        bg_target = bg_1x
        if bg_1x.is_file() and bg_2x.is_file() and Path("/usr/bin/tiffutil").is_file():
            bg_tiff = tmp_dir / "background.tiff"
            run(["/usr/bin/tiffutil", "-cathidpicheck", bg_1x, bg_2x, "-out", bg_tiff])
            bg_target = bg_tiff

        settings_py = tmp_dir / "dmg_settings.py"
        settings_py.write_text(
            build_dmgbuild_settings_source(app_path=app_path, background_path=bg_target, icon_path=icon_icns),
            encoding="utf-8",
        )
        out_dmg.unlink(missing_ok=True)
        run([py, "-m", "dmgbuild", "-s", settings_py, volume_name, out_dmg])


def collect_updater_bundle(*, macos_dir: Path, out_dir: Path, product: str, version: str, arch: str, plat: str) -> None:
    tarballs = sorted(macos_dir.glob("*.app.tar.gz")) if macos_dir.is_dir() else []
    if not tarballs:
        return
    tb = tarballs[0]
    sig = Path(str(tb) + ".sig")
    tb_name = f"{product}_{version}_{arch}.app.tar.gz"
    shutil.copy2(tb, out_dir / tb_name)
    print("Collected updater archive:", tb_name)
    if sig.is_file():
        meta = {
            "version": version,
            "platform": plat,
            "file": tb_name,
            "signature": sig.read_text(encoding="utf-8").strip(),
        }
        (out_dir / f"updater-{plat}.json").write_text(
            json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        print("Collected signed updater metadata:", f"updater-{plat}.json")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--app", type=Path, default=None, help="已构建的 Lectio.app 路径（默认自动在 target 中查找）")
    parser.add_argument("--target", default="", help="Rust target triple（如 aarch64-apple-darwin）")
    parser.add_argument("--arch", default="", help="安装包架构后缀（aarch64 或 x64）")
    parser.add_argument("--platform-key", default="", help="Updater 平台键（darwin-aarch64 或 darwin-x86_64）")
    parser.add_argument("--out-dir", type=Path, default=HERE / "dist-macos", help="安装包输出目录")
    parser.add_argument("--skip-pkg", action="store_true", help="跳过生成 .pkg 安装包")
    parser.add_argument("--skip-dmg", action="store_true", help="跳过生成 .dmg 磁盘映像")
    args = parser.parse_args()

    if sys.platform != "darwin":
        raise SystemExit("build_macos_installer.py 需要在 macOS 上运行（依赖系统 hdiutil / pkgbuild / productbuild）")

    conf = json.loads(TAURI_CONF.read_text(encoding="utf-8"))
    product = conf["productName"]
    version = conf["version"]
    identifier = conf["identifier"]
    arch, plat = infer_arch_and_platform(args.arch.strip() or None, args.platform_key.strip() or None)

    bundle_dir = find_bundle_dir(args.target.strip() or None) if args.app is None else args.app.parent.parent
    macos_dir = bundle_dir / "macos"
    app_path = args.app.resolve() if args.app else (macos_dir / f"{product}.app").resolve()
    if not app_path.is_dir():
        raise SystemExit(f"未找到应用包：{app_path}")

    out_dir = args.out_dir.resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    # 若未配置苹果付费开发者证书，统一对整个 .app 包补齐 ad-hoc 深度签名，避免 Apple Silicon 校验证书封条时报「已损坏」
    if not os.environ.get("APPLE_SIGNING_IDENTITY", "").strip() and Path("/usr/bin/codesign").is_file():
        run(["/usr/bin/codesign", "--force", "--deep", "--sign", "-", app_path])

    if not args.skip_pkg:
        out_pkg = out_dir / f"{product}_{version}_{arch}.pkg"
        build_pkg(
            app_path=app_path,
            out_pkg=out_pkg,
            product=product,
            identifier=identifier,
            version=version,
            arch=arch,
        )
        print(f"已生成直接安装向导包：{out_pkg}（{out_pkg.stat().st_size / 1024 / 1024:.1f} MB）")

    if not args.skip_dmg:
        out_dmg = out_dir / f"{product}_{version}_{arch}.dmg"
        build_dmg(app_path=app_path, out_dmg=out_dmg, volume_name=product)
        print(f"已生成引导式磁盘映像：{out_dmg}（{out_dmg.stat().st_size / 1024 / 1024:.1f} MB）")

    collect_updater_bundle(
        macos_dir=macos_dir,
        out_dir=out_dir,
        product=product,
        version=version,
        arch=arch,
        plat=plat,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
