"""路径解析。

设计约定
--------
**仓库根目录** = 本文件往上 3 级：

    <repo>/backend/src/lectio/paths.py
          ↑       ↑    ↑       ↑
          1       2    3       4（本文件）

即 `Path(__file__).resolve().parents[3]`。

所有相对路径都按仓库根解析，所以从任何目录启动 CLI 行为都一致。
想换位置可以设环境变量 `LECTIO_ROOT` 覆盖。

生成物统一放在仓库根的 `output/` 与 `.work/`，不进源码目录，
这样源码目录可以干净地打包或提交。

安装版（PyInstaller 打包的 `lectio-backend.exe`）
-------------------------------------------------------
没有仓库，「仓库根」换成**数据目录**：桌面壳起本机服务时用 `LECTIO_ROOT` 指过来
（默认是安装目录下的 `workspace/`），里面同样是 `data/`、`output/`、`.work/`、`.state/`。
随程序分发的只读资源（发音替换表）不在数据目录里，见 `ASSETS_DIR`。
"""

from __future__ import annotations

import os
import re
import sys
import tempfile
from pathlib import Path

# ---------------------------------------------------------------- 仓库根

_ENV_ROOT = "LECTIO_ROOT"

#: 是不是 PyInstaller 打包后的安装版
FROZEN = bool(getattr(sys, "frozen", False))

if os.environ.get(_ENV_ROOT):
    REPO_ROOT = Path(os.environ[_ENV_ROOT]).expanduser().resolve()
elif FROZEN:
    # 安装版由壳指定数据目录；单独双击 exe 时退到用户目录下，免得写进安装目录的 _internal 里
    REPO_ROOT = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "Lectio" / "workspace"
else:
    REPO_ROOT = Path(__file__).resolve().parents[3]

CODE_DIR = REPO_ROOT
BACKEND_DIR = CODE_DIR / "backend"

#: 随程序分发的只读资源（`pronunciation.json` 等）。按本文件的位置找，不跟 `LECTIO_ROOT` 走：
#: 源码运行时是 `assets/`，安装版打包在 exe 旁边的 `_internal/assets/`（PyInstaller 的 `sys._MEIPASS`）
if FROZEN:
    ASSETS_DIR = Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent)) / "assets"
else:
    ASSETS_DIR = Path(__file__).resolve().parents[3] / "assets"

# ---------------------------------------------------------------- 生成物

DEFAULT_WORK_DIR = REPO_ROOT / ".work"
DEFAULT_OUT_DIR = REPO_ROOT / "output"

# ---------------------------------------------------------------- 本机状态

_ENV_STATE = "LECTIO_STATE"


def _under_test() -> bool:
    """是不是被 unittest / pytest 拉起来的。"""
    spec = getattr(sys.modules.get("__main__"), "__spec__", None)
    return bool(spec and spec.name.split(".")[0] in ("unittest", "pytest"))


#: 状态库目录（`agent.db`：成本账本、任务记录、加密后的 Key）。不进版本库。
#: 跑测试时落到临时目录：状态库里有老师存的真 Key，测试读到它就会真的去调模型花钱。
if os.environ.get(_ENV_STATE):
    STATE_DIR = Path(os.environ[_ENV_STATE]).expanduser().resolve()
elif _under_test():
    STATE_DIR = Path(tempfile.mkdtemp(prefix="lectio-state-"))
else:
    STATE_DIR = REPO_ROOT / ".state"

# ---------------------------------------------------------------- 输入素材

DATA_DIR = REPO_ROOT / "data"
RAW_DATA_DIR = DATA_DIR / "原始素材"
COURSEWARE_ZIP = DATA_DIR / "ppt.zip"

# 勘察产物（规划期间实测的原始数据与证据）
PROBE_DIR = DATA_DIR / "勘察产物"


def default_work_dir(ppt: str | Path | None, chapter: int = 1) -> Path:
    """没另外指定时，一份课件的中间产物（渲染图、逐页缓存）放哪。

    - 课件包（.zip）或图片目录：`.work/ch<章号>`（沿用，已有缓存不作废）；
    - **单个课件文件**：`.work/import/<文件名>`。它没有"第几章"可言，
      都落到 `ch1` 的话两份课件会共用渲染图与逐页缓存。

    CLI（`--work` 没给时）和本机服务（导入时读页面清单）用同一条规则，
    这样导入时读到的、预检和生成时写的是同一个目录。
    """
    if ppt and Path(ppt).suffix.lower() in (".ppt", ".pptx", ".pdf"):
        name = re.sub(r'[\\/:*?"<>|\'\x00-\x1f]+', "_", Path(ppt).stem).strip(" .")[:60] or "courseware"
        return DEFAULT_WORK_DIR / "import" / name
    return DEFAULT_WORK_DIR / f"ch{chapter}"


def resolve_input(p: str | Path) -> Path:
    """解析输入路径。

    绝对路径原样返回；相对路径先按仓库根试，找不到再按当前工作目录试。
    """
    path = Path(p).expanduser()
    if path.is_absolute():
        return path
    by_root = REPO_ROOT / path
    if by_root.exists():
        return by_root
    return Path.cwd() / path


def resolve_output(p: str | Path) -> Path:
    """解析输出目录：绝对路径原样返回，相对路径按仓库根解析。"""
    path = Path(p).expanduser()
    return path if path.is_absolute() else REPO_ROOT / path


def ensure_dirs(*paths: Path) -> None:
    for p in paths:
        Path(p).mkdir(parents=True, exist_ok=True)


# ---------------------------------------------------------------- 数据目录搬家

#: 数据目录里的四个顶层目录。产物与缓存里记下的绝对路径（渲染图、课件、任务日志）都落在它们下面
WORKSPACE_DIRS = ("data", "output", ".work", ".state")


def relocate(p: str | Path) -> Path:
    """产物、缓存、任务记录里记下的绝对路径，换算到**现在的**数据目录下。

    `report.json` / `pages.json` 的渲染图、任务记的课件与日志、两处缓存指纹里的课件路径都是绝对路径。
    数据目录整个搬过家（设置里改了位置、重装到别的盘、拷到另一台电脑）之后，记下的还是老位置：
    在路径里找 `data` / `output` / `.work` / `.state` 这一段，连同后面的部分接到现在的数据目录下，
    接出来的文件存在就用它。

    **老位置的文件还在也一样换**：同一台电脑上复制出来的一份数据（或者切换到这样一份数据），
    老路径指向的是另一份数据目录，本机服务不提供数据目录以外的文件，页面上的图会全部消失。
    已经在现在的数据目录里、不是绝对路径、或者怎么接都不存在的，原样返回（调用方照旧报「找不到」）。
    """
    path = Path(p)
    if not str(p) or not path.is_absolute():
        return path
    root_resolved = REPO_ROOT.resolve()
    try:
        resolved = path.resolve()
        resolved.relative_to(root_resolved)
        return path
    except (OSError, ValueError):
        pass
    parts = path.parts
    for i, part in enumerate(parts):
        if part in WORKSPACE_DIRS:
            tail = parts[i:]
            if ".." in tail:
                continue
            candidate = REPO_ROOT.joinpath(*tail)
            try:
                candidate.resolve().relative_to(root_resolved)
            except (OSError, ValueError):
                continue
            if candidate.exists():
                return candidate
    return path


def relocate_within_root(p: str | Path) -> Path | None:
    """换算路径并强校验其最终落在 `REPO_ROOT` 内，越界返回 `None`。"""
    if not str(p or "").strip():
        return None
    moved = relocate(p)
    try:
        resolved = moved.resolve()
        resolved.relative_to(REPO_ROOT.resolve())
        return moved
    except (OSError, ValueError):
        return None


def relocated_str(p: str) -> str:
    """同 `relocate`，返回字符串；没换算时原样返回（不改斜杠写法，记录与界面上看到的还是原来那串）。"""
    moved = relocate(p)
    return p if moved == Path(p) else str(moved)


def same_file(stored: str | Path | None, current: str | Path) -> bool:
    """缓存指纹里记的课件路径和现在这份是不是同一个文件（数据目录搬过家也算同一个）。

    只按路径比：大小与修改时间由调用方另外比。搬家（同盘改名、跨盘复制）都不改修改时间。
    """
    if not stored:
        return False
    if str(stored) == str(current):
        return True
    try:
        return relocate(stored).resolve() == Path(current).resolve()
    except OSError:
        return False
