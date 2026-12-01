"""打桌面版的本机服务：建专用虚拟环境 → 装依赖 → PyInstaller 出目录版 exe → 冒烟检查。

    py -3.12 build_backend.py           用哪个 Python 跑这个脚本，安装包里就带哪个版本的 Python
    py -3.12 build_backend.py --clean   删掉虚拟环境和上次的产物，从头来

产物在 `.build/dist/lectio-backend/`，`tauri.release.conf.json` 把它作为资源装进安装包
（装好后是安装目录下的 `backend/`）。一般不单独跑这个脚本，用 `build.cmd` 一次出安装包。

依赖版本锁在 `backend-requirements.lock`：每次打出来的包用的是同一批版本，
不会因为 PyPI 上发了新版就悄悄换掉。要升级依赖就删掉这个文件再跑一次，它会按
`backend/requirements.txt` 装最新的，并重新写锁文件。
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import venv
from pathlib import Path

HERE = Path(__file__).resolve().parent  # 代码/desktop
CODE = HERE.parent
BUILD = HERE / ".build"
VENV = BUILD / "venv"
DIST = BUILD / "dist"
WORK = BUILD / "work"
NAME = "lectio-backend"
LOCK = HERE / "backend-requirements.lock"
REQUIREMENTS = CODE / "backend" / "requirements.txt"
PYINSTALLER = "pyinstaller==6.20.0"


def venv_python() -> Path:
    return VENV / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def run(cmd: list, **kwargs) -> subprocess.CompletedProcess:
    print("$", " ".join(str(c) for c in cmd), flush=True)
    return subprocess.run([str(c) for c in cmd], check=True, **kwargs)


def dir_size_mb(path: Path) -> float:
    return sum(f.stat().st_size for f in path.rglob("*") if f.is_file()) / 1024 / 1024


def ensure_venv(python_tag: str) -> Path:
    py = venv_python()
    if py.exists():
        # 换了 Python 版本跑这个脚本：旧虚拟环境作废，否则打出来的还是旧版本
        done = subprocess.run([str(py), "-c", "import sys; print('%d.%d' % sys.version_info[:2])"],
                              capture_output=True, text=True)
        if done.returncode == 0 and done.stdout.strip() == python_tag:
            return py
        print(f"虚拟环境的 Python 不是 {python_tag}，重建")
        shutil.rmtree(VENV, ignore_errors=True)
    print(f"建虚拟环境：{VENV}")
    venv.create(VENV, with_pip=True)
    return py


def install(py: Path) -> None:
    if LOCK.exists():
        # 非 Windows 下额外附带 PYINSTALLER，确保自动补齐 macOS 所需的 macholib 等平台子依赖
        extra = [] if os.name == "nt" else [PYINSTALLER]
        run([py, "-m", "pip", "install", "--disable-pip-version-check", "-r", LOCK, *extra])
        return
    run([py, "-m", "pip", "install", "--disable-pip-version-check", "-r", REQUIREMENTS, PYINSTALLER])
    frozen = run([py, "-m", "pip", "freeze", "--disable-pip-version-check"],
                 capture_output=True, text=True).stdout
    header = ("# 桌面版本机服务的依赖锁定（build_backend.py 生成，别手改）。\n"
              "# 要升级依赖就删掉这个文件，再跑一次 build_backend.py。\n")
    LOCK.write_text(header + frozen, encoding="utf-8")
    print(f"已写锁文件：{LOCK.name}")


def smoke_test(exe: Path) -> None:
    """打出来的 exe 至少要能把两个入口都跑起来（缺模块、缺数据文件在这一步就会报出来）。

    还要看 `serve --help` 的输出是不是 UTF-8：打包版不读 PYTHONIOENCODING，输出编码全靠
    backend.spec 里的 UTF-8 模式；没开的话这里是 GBK，本机服务遇到路径里的 ✅ 之类字符就起不来。
    """
    env = dict(os.environ)
    env.pop("LECTIO_ROOT", None)
    for args in (["cli", "--help"], ["serve", "--help"]):
        done = subprocess.run([str(exe), *args], capture_output=True, env=env, timeout=120)
        if done.returncode != 0:
            print(done.stdout.decode("utf-8", "replace")[-2000:], done.stderr.decode("utf-8", "replace")[-2000:],
                  sep="\n")
            raise SystemExit(f"冒烟检查失败：{exe.name} {' '.join(args)} 退出码 {done.returncode}")
        if args[0] == "serve":
            try:
                ok = "本机 API" in done.stdout.decode("utf-8")
            except UnicodeDecodeError:
                ok = False
            if not ok:
                raise SystemExit(f"冒烟检查失败：{exe.name} serve 的输出不是 UTF-8，backend.spec 里的 UTF-8 模式没生效")
    print("冒烟检查通过：cli、serve 两个入口都能启动，输出是 UTF-8")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--clean", action="store_true", help="删掉虚拟环境和上次的产物，从头来")
    args = parser.parse_args()

    if sys.version_info < (3, 11):
        raise SystemExit("后端要 Python 3.11 及以上（pyproject.toml 的 requires-python）")
    if args.clean:
        for path in (VENV, DIST, WORK):
            shutil.rmtree(path, ignore_errors=True)

    tag = "%d.%d" % sys.version_info[:2]
    py = ensure_venv(tag)
    install(py)
    run([py, "-m", "PyInstaller", "--noconfirm", "--clean",
         "--distpath", DIST, "--workpath", WORK, HERE / "backend.spec"])

    out = DIST / NAME
    exe = out / (f"{NAME}.exe" if os.name == "nt" else NAME)
    if not exe.exists():
        raise SystemExit(f"没有生成 {exe}")
    if os.name != "nt":
        exe.chmod(0o755)
        for ff in out.rglob("ffmpeg*"):
            if ff.is_file():
                ff.chmod(0o755)
    smoke_test(exe)
    # Windows 下配了代码签名就把本机服务的 exe 也签上（tauri 只签桌面壳和安装包，不管资源里的 exe）
    if os.name == "nt":
        import sign

        if sign.sign_file(exe):
            smoke_test(exe)
    print(f"本机服务：{out}（{dir_size_mb(out):.0f} MB，Python {tag}）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
