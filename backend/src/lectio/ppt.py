"""PPT / PPTX 处理：转换、渲染、文字层抽取。

本模块集中了所有「实测踩过的坑」，改动前请先读注释。

核心事实（实测，不是推测）
--------------------------
1. 老式二进制 `.ppt` 用 `python-pptx` **打不开**（`PackageNotFoundError`），
   必须先走 PowerPoint COM 转成 `.pptx`。
2. `Presentation.SaveAs(path, 17)` 是 **JPG 不是 PNG**；`18` 才是 PNG。
   而且两者分辨率都锁死 960x720。要高清只能用 `Slide.Export`。
3. 所有传给 COM 的路径**必须是绝对路径** —— PowerPoint 是独立进程，
   工作目录不同，相对路径会解析错。
4. 「转 pptx」和「导 PNG」要**复用同一个 PowerPoint 实例**，
   分别启停会偶发 COM 报错。
5. `app.Visible = True` 必须显式设置，否则部分环境调用直接失败。

三个渲染引擎（计划书 5.4「三路降级」，按优先级）
------------------------------------------------
- **PowerPoint COM**：保真度最高，要求装了 Office + pywin32。默认优先。
- **WPS 演示 COM**：只装了 WPS 的机器用（学校电脑很常见）。WPS 提供与 PowerPoint
  基本兼容的自动化接口（`KWPP.Application`），流程同 PowerPoint；逐页导出图片失败时
  改为先导出 PDF，再用 pypdfium2 出图。
- **LibreOffice**：都没有时用。`soffice --headless` 把课件转成 PDF，
  再用 pypdfium2 逐页栅格化成 PNG；文字层同样先转 `.pptx` 再用 python-pptx 抽。

选哪个：环境变量 `LECTIO_RENDERER`（或 CLI `--renderer`）=
`auto`（默认：能用的都列上，按上面的顺序，前一个失败就换下一个）/ `powerpoint` / `wps` / `libreoffice`。

PowerPoint / WPS 有超时看门狗（见「COM 超时」一节）：弹对话框卡住就杀掉本次拉起的那个进程，换下一个引擎。
文本预检（`--dry-run`）遇到 `.pptx` 与 OLE2 `.ppt` 不进这里的渲染流程，直接纯 Python 抽文字（`read_for_preflight`）。
"""

from __future__ import annotations

import io
import locale
import os
import re
import shutil
import struct
import subprocess
import sys
import threading
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import BinaryIO

from . import paths
from .config import RENDER_HEIGHT, RENDER_WIDTH


# ---------------------------------------------------------------- 路径

def com_path(p: str | Path) -> str:
    """转成绝对路径再交给 COM。

    踩过的坑：PowerPoint 是独立进程，它的工作目录和我们不同。
    把 `.work/ch1/ppt/xxx.ppt` 这样的相对路径直接传给 COM，它会按自己的
    目录去解析，报：
        com_error (-2147352567, '发生意外。', ..., -2147024893)   # 路径未找到
    所以所有传给 COM 的路径都必须先 resolve()。
    """
    return str(Path(p).resolve())


# ---------------------------------------------------------------- 依赖探测

def has_pywin32() -> bool:
    try:
        import win32com.client  # noqa: F401
        return True
    except ImportError:
        return False


def has_python_pptx() -> bool:
    try:
        import pptx  # noqa: F401
        return True
    except ImportError:
        return False


def has_pillow() -> bool:
    try:
        from PIL import Image  # noqa: F401
        return True
    except ImportError:
        return False


def has_pypdfium2() -> bool:
    try:
        import pypdfium2  # noqa: F401
        return True
    except ImportError:
        return False


def check_dependencies() -> dict[str, bool]:
    """检查可选依赖，供 CLI 启动时提示。"""
    return {
        "pywin32": has_pywin32(),        # PowerPoint 渲染需要
        "python-pptx": has_python_pptx(),  # 强烈建议：抽取文字层
        "Pillow": has_pillow(),          # 建议：压缩上传图片；LibreOffice 渲染必需
        "pypdfium2": has_pypdfium2(),    # LibreOffice 渲染需要：PDF → 逐页 PNG
    }


def describe_missing() -> list[str]:
    """返回缺失依赖的人话说明。"""
    deps = check_dependencies()
    notes: list[str] = []
    usable = available_renderers()
    if not usable:
        notes.append("没有可用的 PPT 渲染引擎，课件出不了图，也转换不了非标准 .ppt"
                     "（.pptx 与标准 .ppt 的文本预检不受影响）。" + _install_hint())
    elif "powerpoint" not in usable:
        notes.append(f"没检测到可用的 PowerPoint，将用 {RENDERER_LABELS[usable[0]]} 渲染"
                     "（版式可能与 PowerPoint 略有出入）")
    if not deps["python-pptx"]:
        notes.append("缺少 python-pptx：拿不到 PPT 文字层，模型误读风险上升")
    if not deps["Pillow"]:
        notes.append("缺少 Pillow：上传原图而非压缩图，单页约 430 KB 而不是 122 KB")
    return notes


# ---------------------------------------------------------------- 渲染引擎探测

#: 选引擎：auto（默认）/ powerpoint / libreoffice
RENDERER_ENV = "LECTIO_RENDERER"
#: soffice 不在常见位置时，用这个环境变量指过去（soffice.exe 的完整路径）
SOFFICE_ENV = "LECTIO_SOFFICE"

#: 按优先级排：auto 时先试 PowerPoint / WPS / LibreOffice（导出 PDF 后转图），最后使用内置纯 Python（PPT → PDF → 图片）兜底
RENDERERS = ("powerpoint", "wps", "libreoffice", "builtin")
RENDERER_LABELS = {
    "powerpoint": "PowerPoint",
    "wps": "WPS",
    "libreoffice": "LibreOffice",
    "builtin": "内置 PDF 转换",
}
_RENDERER_ALIASES = {
    "com": "powerpoint",
    "ppt": "powerpoint",
    "office": "powerpoint",
    "kingsoft": "wps",
    "wpp": "wps",
    "lo": "libreoffice",
    "soffice": "libreoffice",
    "pdf": "builtin",
    "pdfium": "builtin",
    "python": "builtin",
}

#: WPS 演示注册的自动化 ProgID：新版是 KWPP，个别旧版是 WPP
WPS_PROGIDS = ("KWPP.Application", "WPP.Application")
POWERPOINT_PROGID = "PowerPoint.Application"


class RenderError(RuntimeError):
    """渲染不了：没有可用的引擎，或引擎跑失败。消息是给人看的，可以直接打印。"""


# ---- 注册表（只读，不启动任何程序）

def _on_windows() -> bool:
    return sys.platform == "win32"


def _hkcr_default(subkey: str) -> str | None:
    """HKEY_CLASSES_ROOT\\<subkey> 的默认值；键不存在返回 None。"""
    if not _on_windows():
        return None
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, subkey) as handle:
            value, _ = winreg.QueryValueEx(handle, "")
    except (ImportError, OSError):
        return None
    return str(value) if value else ""


def _hkcr_exists(subkey: str) -> bool:
    return _hkcr_default(subkey) is not None


def com_server_path(progid: str) -> str | None:
    """ProgID 实际指向的可执行文件（`LocalServer32`）。查不到返回 None。

    32 位的 COM 服务（WPS 多半是 32 位）登记在 `WOW6432Node\\CLSID` 下，两处都要看。
    """
    clsid = _hkcr_default(rf"{progid}\CLSID")
    if not clsid:
        current = _hkcr_default(rf"{progid}\CurVer")
        clsid = _hkcr_default(rf"{current}\CLSID") if current else None
    if not clsid:
        return None
    for base in ("CLSID", r"WOW6432Node\CLSID"):
        server = _hkcr_default(rf"{base}\{clsid}\LocalServer32")
        if server:
            return server.strip()
    return None


def _is_wps_server(path: str | None) -> bool:
    low = (path or "").lower()
    return "wpp.exe" in low or "kingsoft" in low or "wps office" in low


def powerpoint_version() -> str | None:
    """从注册表读 PowerPoint 版本，**不启动 COM**（启动一次要好几秒）。没装返回 None。

    WPS 有个「兼容第三方系统和软件」选项，打开后会把 `PowerPoint.Application` 也登记成它自己。
    这时 Dispatch 拿到的其实是 WPS，所以按「没有 PowerPoint」算（由 `wps_info` 认领）。
    """
    if not _on_windows():
        return None
    if _is_wps_server(com_server_path(POWERPOINT_PROGID)):
        return None
    for key in (rf"{POWERPOINT_PROGID}\CurVer", POWERPOINT_PROGID):
        value = _hkcr_default(key)
        match = re.search(r"\.(\d+)", value or "")
        if match:
            return f"{int(match.group(1))}.0"
    # 退路：看可执行文件在不在
    for guess in (
        Path(r"C:\Program Files\Microsoft Office\root\Office16\POWERPNT.EXE"),
        Path(r"C:\Program Files (x86)\Microsoft Office\root\Office16\POWERPNT.EXE"),
    ):
        if guess.exists():
            return "16.0"
    return None


def wps_info() -> tuple[str, str] | None:
    """本机的 WPS 演示：(要 Dispatch 的 ProgID, 可执行文件路径)。没装返回 None。"""
    if not _on_windows():
        return None
    for progid in WPS_PROGIDS:
        if _hkcr_exists(progid):
            return progid, com_server_path(progid) or "已检测到"
    server = com_server_path(POWERPOINT_PROGID)
    if _is_wps_server(server):
        return POWERPOINT_PROGID, server or "已检测到"
    return None


def _soffice_guesses() -> list[Path]:
    guesses = [
        Path(r"C:\Program Files\LibreOffice\program\soffice.exe"),
        Path(r"C:\Program Files (x86)\LibreOffice\program\soffice.exe"),
        Path("/usr/bin/soffice"),
        Path("/usr/lib/libreoffice/program/soffice"),
        Path("/Applications/LibreOffice.app/Contents/MacOS/soffice"),
    ]
    # 官网 Linux 包装在 /opt/libreoffice<版本>/ 下
    guesses += sorted(Path("/opt").glob("libreoffice*/program/soffice"), reverse=True) \
        if Path("/opt").is_dir() else []
    return guesses


def find_soffice() -> str | None:
    """找 LibreOffice 的 soffice。顺序：环境变量 → PATH → 常见安装位置。"""
    env = os.environ.get(SOFFICE_ENV, "").strip().strip('"')
    if env and Path(env).is_file():
        return env
    for name in ("soffice", "soffice.exe"):
        found = shutil.which(name)
        if found:
            return found
    for guess in _soffice_guesses():
        if guess.is_file():
            return str(guess)
    return None


def _libreoffice_download_url() -> str:
    if sys.platform == "darwin":
        import platform

        arch = "mac-aarch64" if platform.machine().lower() in ("arm64", "aarch64") else "mac-x86_64"
        return f"https://zh-cn.libreoffice.org/download/libreoffice/?type={arch}"
    return "https://zh-cn.libreoffice.org/download/libreoffice/?type=win-x86_64"


#: LibreOffice 简体中文官网的下载页（按当前系统与架构定位安装包）
LIBREOFFICE_DOWNLOAD_URL = _libreoffice_download_url()


def _install_hint() -> str:
    if sys.platform == "darwin":
        if paths.FROZEN:
            return ("可直接导入 PDF 或幻灯片图片（免 Office 渲染）；如需在 macOS 上直接渲染 PPT，"
                    f"请安装免费的 LibreOffice（{LIBREOFFICE_DOWNLOAD_URL}）。")
        return ("可直接导入 PDF 或幻灯片图片（免 Office 渲染）；如需在 macOS 上直接渲染 PPT，"
                "请安装 LibreOffice（brew install --cask libreoffice）并 pip install pypdfium2 Pillow。")
    if paths.FROZEN:
        # 安装版里 pywin32 / pypdfium2 / Pillow 都打包好了，老师缺的只是渲染软件本身，没有 pip 可敲
        return ("可直接导入 PDF 或幻灯片图片（免 Office 渲染）；如需直接渲染 PPT，请安装 Microsoft PowerPoint、WPS Office 或免费的 LibreOffice"
                f"（{LIBREOFFICE_DOWNLOAD_URL}）。")
    return ("可直接导入 PDF 或幻灯片图片（免 Office 渲染）；如需直接渲染 PPT，三选一：装 Microsoft PowerPoint 或 WPS Office 并 pip install pywin32，"
            "或装 LibreOffice（winget install TheDocumentFoundation.LibreOffice）"
            "并 pip install pypdfium2 Pillow。")


#: PowerPoint 探测得到、却跑失败时补的一句。Microsoft 365 订阅过期、预装 Office 没激活时
#: 会进「功能简化模式」：能打开能看，不能另存，而转 .pptx 和导出图片都要另存
OFFICE_INACTIVE_HINT = (
    "Office 未激活或订阅已过期时只能查看、不能另存：可以直接导入 PDF 或幻灯片图片（免 Office 渲染），"
    f"或者安装免费的 LibreOffice（{LIBREOFFICE_DOWNLOAD_URL}）。"
)


def renderer_problems(name: str) -> list[str]:
    """这个引擎现在为什么用不了；空列表 = 能用。只做探测，不启动任何程序。"""
    problems: list[str] = []
    if name == "powerpoint":
        if not has_pywin32():
            problems.append("缺少 pywin32（pip install pywin32）")
        if not powerpoint_version():
            problems.append("本机没检测到 Microsoft PowerPoint")
    elif name == "wps":
        if not has_pywin32():
            problems.append("缺少 pywin32（pip install pywin32）")
        if not wps_info():
            problems.append("本机没检测到 WPS 演示")
    elif name == "libreoffice":
        if not find_soffice():
            problems.append("本机没检测到 LibreOffice（winget install TheDocumentFoundation.LibreOffice；"
                            f"装在别处可用环境变量 {SOFFICE_ENV} 指定 soffice 路径）")
        if not has_pypdfium2():
            problems.append("缺少 pypdfium2（pip install pypdfium2），用来把 PDF 逐页转成图片")
        if not has_pillow():
            problems.append("缺少 Pillow（pip install Pillow），用来保存 PNG")
    elif name == "builtin":
        if not has_python_pptx():
            problems.append("缺少 python-pptx（pip install python-pptx）")
        if not has_pypdfium2():
            problems.append("缺少 pypdfium2（pip install pypdfium2），用来把 PDF 逐页转成图片")
        if not has_pillow():
            problems.append("缺少 Pillow（pip install Pillow），用来生成 PDF 与 PNG")
    else:
        raise ValueError(f"不认识的渲染引擎：{name}")
    return problems


def available_renderers() -> list[str]:
    """现在能用的引擎，按优先级排。"""
    return [name for name in RENDERERS if not renderer_problems(name)]


def requested_renderer(value: str | None = None) -> str:
    """调用方 / 环境变量要求的引擎：auto / powerpoint / wps / libreoffice / builtin。"""
    raw = (value or os.environ.get(RENDERER_ENV) or "auto").strip().lower()
    name = _RENDERER_ALIASES.get(raw, raw)
    if name != "auto" and name not in RENDERERS:
        raise RenderError(f"不认识的渲染引擎：{raw}（可选 auto / powerpoint / wps / libreoffice / builtin）")
    return name


def renderer_candidates(value: str | None = None) -> list[str]:
    """按顺序要试的引擎。

    auto：能用的都列上（PowerPoint 在前），前一个跑失败就换下一个；
    指定了某一个：只用它，用不了就直接说为什么——不偷偷换成另一个，
    否则老师以为在对比 LibreOffice 的效果，看到的其实是 PowerPoint 的图。
    """
    want = requested_renderer(value)
    if want != "auto":
        problems = renderer_problems(want)
        if problems:
            raise RenderError(f"指定了用 {RENDERER_LABELS[want]} 渲染，但" + "；".join(problems))
        return [want]
    found = available_renderers()
    if not found:
        details = "；".join(f"{RENDERER_LABELS[n]}：{'、'.join(renderer_problems(n))}" for n in RENDERERS)
        raise RenderError(f"没有可用的 PPT 渲染引擎。{_install_hint()}\n  （{details}）")
    return found


# ---------------------------------------------------------------- COM 超时
#
# PowerPoint / WPS 是进程外的 COM 服务器：调一个方法，它在自己的进程里做完才返回。
# 它一弹对话框（「修复这个文件吗」「受保护的视图」、激活向导、缺字体……）调用就不返回，
# 整个任务跟着卡死。COM 调用没有超时参数，所以：
# 1. 引擎放进**后台线程**里跑，主线程按时限等（`_run_guarded`）；
# 2. 超时就按 PID 杀掉**这次 Dispatch 拉起来的那个 Office 进程**（`taskkill /F /T /PID`），
#    卡住的 COM 调用随之报错返回，线程收尾退出，然后换下一个引擎；
# 3. 「是不是我们拉起来的」看 Dispatch 前后的进程快照：Dispatch 之后才出现的同名进程才算。
#    PowerPoint 和 WPS 都是单实例程序，老师自己开着时 Dispatch 会接上那个实例：
#    这时一个进程都不杀，只放弃这个线程、换下一个引擎，报错里请老师去它的窗口看看有没有对话框。
#    绝不按进程名杀：`taskkill /IM POWERPNT.EXE` 会把老师正在编辑的课件一起关掉。
#    剩下一个管不了的情况：我们拉起的实例还在跑时，老师双击打开的课件也会进这个实例，超时会一起被关。
#
# 用线程不用子进程：会话类和渲染函数在测试里都是原地替换的（mock），换成子进程 mock 就不生效，
# 测试会真的去启动 Office。CLI 本身就是任务中心起的子进程，被放弃的线程随 CLI 退出一起结束。
# 卡住期间那个线程也不会接着往 png/ 里写：主线程超时后会置取消标记，逐页循环每页都检查。

#: 启动 Office、打开课件的固定时间（冷启动 PowerPoint 实测 5~12 秒，WPS 更慢，留足余量）
COM_TIMEOUT_BASE = 60
#: 每页再加几秒。PowerPoint `Slide.Export` 实测 0.142 秒/页；WPS 改走 PDF 时还要 PDFium 出图，按 3 秒给
COM_TIMEOUT_PER_SLIDE = 3
#: 不知道页数时（老式 .ppt 还没转成 .pptx，python-pptx 读不了）按这么多页算：60 + 3 × 100 = 360 秒
COM_ASSUMED_SLIDES = 100
#: 再大的课件也只等这么久（10 分钟；LibreOffice 单次调用是 5 分钟，见 SOFFICE_TIMEOUT）
COM_TIMEOUT_MAX = 600
#: 杀掉 Office 之后，等卡住的线程收尾（关文件、释放 COM）最多这么久，再换下一个引擎
COM_KILL_GRACE = 15

#: 走 COM 的引擎，要套超时看门狗。LibreOffice 是我们自己起的子进程，`run_soffice` 自带超时
COM_RENDERERS = ("powerpoint", "wps")


def com_timeout(slides: int | None) -> float:
    """一个 COM 引擎这次最多等多久（秒）：固定时间 + 每页 × 页数，封顶 COM_TIMEOUT_MAX。"""
    n = slides if slides and slides > 0 else COM_ASSUMED_SLIDES
    return float(min(COM_TIMEOUT_MAX, COM_TIMEOUT_BASE + COM_TIMEOUT_PER_SLIDE * n))


def _server_images(progid: str) -> set[str]:
    """这个 ProgID 背后的 Office 进程名（小写）：注册表 LocalServer32 指的那个，加上引擎的默认进程名。"""
    names = {"powerpnt.exe"} if progid == POWERPOINT_PROGID else {"wpp.exe"}
    match = re.search(r'([^\\/"]+\.exe)', com_server_path(progid) or "", re.IGNORECASE)
    if match:
        names.add(match.group(1).lower())
    return names


def _pids_by_image(names: set[str]) -> set[int]:
    """现在在跑、可执行文件名是 `names` 之一的进程号。只列，不碰；不是 Windows 或列不出来返回空集。"""
    if not _on_windows() or not names:
        return set()
    try:
        import ctypes
        from ctypes import wintypes
    except ImportError:
        return set()

    class Entry(ctypes.Structure):          # PROCESSENTRY32W
        _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD),
                    ("th32ProcessID", wintypes.DWORD), ("th32DefaultHeapID", ctypes.c_size_t),
                    ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
                    ("th32ParentProcessID", wintypes.DWORD), ("pcPriClassBase", ctypes.c_long),
                    ("dwFlags", wintypes.DWORD), ("szExeFile", ctypes.c_wchar * 260)]

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel32.CreateToolhelp32Snapshot.argtypes = (wintypes.DWORD, wintypes.DWORD)
    kernel32.Process32FirstW.argtypes = (wintypes.HANDLE, ctypes.POINTER(Entry))
    kernel32.Process32NextW.argtypes = (wintypes.HANDLE, ctypes.POINTER(Entry))
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)

    snapshot = kernel32.CreateToolhelp32Snapshot(0x2, 0)        # TH32CS_SNAPPROCESS
    if not snapshot or snapshot == wintypes.HANDLE(-1).value:
        return set()
    wanted = {n.lower() for n in names}
    found: set[int] = set()
    try:
        entry = Entry()
        entry.dwSize = ctypes.sizeof(Entry)
        ok = kernel32.Process32FirstW(snapshot, ctypes.byref(entry))
        while ok:
            if entry.szExeFile.lower() in wanted:
                found.add(int(entry.th32ProcessID))
            ok = kernel32.Process32NextW(snapshot, ctypes.byref(entry))
    finally:
        kernel32.CloseHandle(snapshot)
    return found


def _kill_pid_tree(pid: int) -> bool:
    """按进程号强制结束一个进程和它的子进程。只能传本程序启动的进程。返回是否结束成功。"""
    if sys.platform == "win32":
        result = subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)], capture_output=True,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return result.returncode == 0
    import signal

    try:
        os.kill(pid, signal.SIGKILL)
    except OSError:
        return False
    return True


class _ComWatch:
    """一次 COM 引擎尝试的看门狗记录：后台线程在 Dispatch 前后写，主线程超时时读。"""

    def __init__(self, label: str) -> None:
        self.label = label
        self.images: set[str] = set()
        self.before: set[int] | None = None     # Dispatch 前同名进程的快照
        self.pids: set[int] | None = None       # Dispatch 后新冒出来的：本程序拉起来的
        self.cancelled = threading.Event()

    def owned_pids(self) -> set[int]:
        """本次拉起来的 Office 进程。Dispatch 还没返回（Office 一启动就弹了框）时，快照之后冒出来的才算。"""
        if self.pids is not None:
            return set(self.pids)
        if self.before is not None:
            return _pids_by_image(self.images) - self.before
        return set()


_local = threading.local()


def _current_watch() -> _ComWatch | None:
    """当前线程是不是在看门狗底下跑（`_run_guarded` 起的线程才有）。"""
    return getattr(_local, "watch", None)


def _raise_if_cancelled() -> None:
    """主线程已经判超时：别再往 png/ 里写了（下一个引擎可能正在写同一个目录）。"""
    watch = _current_watch()
    if watch is not None and watch.cancelled.is_set():
        raise RenderError(f"{watch.label} 已超时，停止导出")


def _run_guarded(name: str, fn, args: tuple, timeout: float):
    """在后台线程里跑一个 COM 引擎（`_render_with_powerpoint` / `_render_with_wps`）。

    timeout 秒内做完：原样返回结果或抛出它的异常。超时：按 PID 杀掉本次拉起的 Office 进程，
    抛 RenderError（消息说清楚杀了谁、没杀谁），由 `convert_and_render` 换下一个引擎。
    """
    label = RENDERER_LABELS[name]
    watch = _ComWatch(label)
    box: dict = {}

    def work() -> None:
        _local.watch = watch
        try:
            box["result"] = fn(*args)
        except BaseException as e:      # noqa: BLE001 — 原样交回主线程
            box["error"] = e
        finally:
            _local.watch = None

    worker = threading.Thread(target=work, name=f"lectio-render-{name}", daemon=True)
    worker.start()
    worker.join(timeout)
    if not worker.is_alive():
        if "error" in box:
            raise box["error"]
        return box["result"]

    watch.cancelled.set()
    owned = sorted(watch.owned_pids())
    killed = [pid for pid in owned if _kill_pid_tree(pid)]
    if killed:
        worker.join(COM_KILL_GRACE)
        what = f"已强制结束本次启动的 {label} 进程（PID {'、'.join(map(str, killed))}）"
    elif owned:
        what = (f"本次启动的 {label} 进程（PID {'、'.join(map(str, owned))}）没能结束，"
                "请在任务管理器里手动结束")
    elif watch.before is not None:
        what = f"连接的是你自己开着的 {label}，没有关闭它；请切到 {label} 窗口看看有没有等待处理的对话框"
    else:
        what = f"没找到本次启动的 {label} 进程，没有结束任何进程"
    raise RenderError(f"{label} 超过 {timeout:g} 秒没有完成（多半是弹出了对话框），{what}")


# ---------------------------------------------------------------- COM 会话

class PowerPointSession:
    """复用同一个 PowerPoint 实例完成「转 pptx」与「导 PNG」。

    实测：把两件事放在同一个实例里做，比分别启停更稳也更快；
    分别启停会偶发 COM 报错（上一个实例还没退干净）。

    用法：
        with PowerPointSession() as app:
            pptx = convert_ppt_to_pptx(app, ppt, out_dir)
            pngs = render_slides_png(app, ppt, png_dir)

    WPS 演示走同一个会话，只是 ProgID 不同：`PowerPointSession("KWPP.Application")`。
    """

    def __init__(self, progid: str = POWERPOINT_PROGID) -> None:
        self.progid = progid
        self._pythoncom = None
        self.app = None
        self._already_running = False

    def __enter__(self):
        import pythoncom
        import win32com.client

        self._pythoncom = pythoncom
        pythoncom.CoInitialize()
        # 在看门狗底下跑时，记下 Dispatch 前后的同名进程：超时只杀 Dispatch 之后才冒出来的那个
        watch = _current_watch()
        if watch is not None:
            watch.images = _server_images(self.progid)
            watch.before = _pids_by_image(watch.images)
        try:
            self.app = win32com.client.Dispatch(self.progid)
        except Exception:
            pythoncom.CoUninitialize()      # 进不了 with 块就不会走 __exit__，这里自己收尾
            self._pythoncom = None
            raise
        if watch is not None:
            watch.pids = _pids_by_image(watch.images) - watch.before
        try:
            was_visible = bool(self.app.Visible)
        except Exception:
            was_visible = False
        try:
            open_count = int(self.app.Presentations.Count)
        except Exception:
            open_count = 0
        if watch is not None and watch.before is not None and watch.pids is not None:
            if watch.pids:
                self._already_running = False
            elif watch.before:
                self._already_running = True
            else:
                self._already_running = was_visible or open_count > 0
        else:
            self._already_running = was_visible or open_count > 0
        self.app.Visible = True          # 必须显式设置，否则部分环境调用失败
        if not self._already_running:
            try:
                self.app.WindowState = 2     # ppWindowMinimized = 2：收起新拉起的空白主窗口
            except Exception:
                pass
        try:
            self.app.AutomationSecurity = 3  # msoAutomationSecurityForceDisable：打开外部课件时强制禁宏
        except Exception:
            pass
        try:
            self.app.DisplayAlerts = 1   # ppAlertsNone；WPS 个别版本没有这个属性
        except Exception:
            if self.progid == POWERPOINT_PROGID:
                raise
        return self.app

    def __exit__(self, *exc):
        # `Dispatch` 会**接上已经在跑的 PowerPoint**（它是单实例程序）。
        # 无条件 Quit() 会把老师正开着的课件一起关掉。我们自己打开的演示文稿
        # 都在各函数的 finally 里 Close() 了，所以这里只在"一个都不剩"时才退出。
        try:
            if self.app is not None and self.app.Presentations.Count == 0:
                self.app.Quit()
        except Exception:
            pass
        try:
            if self._pythoncom is not None:
                self._pythoncom.CoUninitialize()
        except Exception:
            pass
        return False


# ---------------------------------------------------------------- 转换

#: PowerPoint 的另存格式常量
PP_SAVE_AS_JPG = 17                    # 注意：17 是 JPG，不是 PNG！
PP_SAVE_AS_PNG = 18                    # 真 PNG，但分辨率锁死 960x720
PP_SAVE_AS_OPENXML = 24                # .pptx


def convert_ppt_to_pptx(app, ppt_path: Path, out_dir: Path) -> Path | None:
    """把 .ppt 另存为 .pptx（常量 24）。

    app 由调用方传入并复用 —— 见 PowerPointSession 的说明。
    已有转换结果则直接复用（幂等）。
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    target = out_dir / (Path(ppt_path).stem + ".pptx")
    if target.exists():
        return target

    prs = None
    try:
        prs = app.Presentations.Open(com_path(ppt_path), ReadOnly=True, WithWindow=False)
        prs.SaveAs(com_path(target), PP_SAVE_AS_OPENXML)
        return target
    except Exception as e:
        print(f"  ! COM 转换失败：{e}", file=sys.stderr)
        return None
    finally:
        if prs is not None:
            try:
                prs.Close()
            except Exception:
                pass


def _powerpoint_export_pdf(prs, target: Path) -> None:
    """PowerPoint COM 导出 PDF：优先屏幕精度 ExportAsFixedFormat2（快 30%+、含隐藏页），失败再试 ExportAsFixedFormat / SaveAs(32)。"""
    staging = target.with_name(target.stem + ".converting.pdf")
    staging.unlink(missing_ok=True)
    errors: list[str] = []
    attempts = []
    if hasattr(prs, "ExportAsFixedFormat2"):
        # Intent=1 (ppFixedFormatIntentScreen), PrintHiddenSlides=-1 (msoTrue), 关闭结构标签与多余属性提速
        attempts.append(lambda: prs.ExportAsFixedFormat2(
            com_path(staging), PP_FIXED_FORMAT_PDF, 1, 0, 1, 1, -1, None, 1, "",
            False, False, False, False, False, False,
        ))
    if hasattr(prs, "ExportAsFixedFormat"):
        attempts.append(lambda: prs.ExportAsFixedFormat(com_path(staging), PP_FIXED_FORMAT_PDF))
    if hasattr(prs, "SaveAs"):
        attempts.append(lambda: prs.SaveAs(com_path(staging), PP_SAVE_AS_PDF))
    for attempt in attempts:
        try:
            attempt()
        except Exception as e:
            errors.append(str(e))
            continue
        if _nonempty(staging):
            staging.replace(target)
            return
    staging.unlink(missing_ok=True)
    raise RenderError("PowerPoint 导出 PDF 失败：" + ("；".join(errors) or "没有生成文件"))


def render_slides_png(
    app,
    ppt_path: Path,
    out_dir: Path,
    width: int = RENDER_WIDTH,
    height: int = RENDER_HEIGHT,
) -> list[Path]:
    """把 PPT 渲染为逐页 PNG。

    ① 优先直接 `Slide.Export` 逐页导出（保留原比例 `_fit`，实测 69 页 72MB 大课件约 10s，
       比「转 PDF + 栅格化」快 4 倍，且天然包含隐藏页、每页都能响应超时取消与实时进度）；
    ② 若部分 PowerPoint 环境 `Slide.Export` 抛 `<unknown>.Export` 等 COM 错误，第 1 页毫秒级失败后
       立即自动降级走「屏幕精度 PDF → 多线程 pypdfium2 栅格化」，兼顾速度与兼容性。
    """
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    existing = sorted(out_dir.glob("Slide*.png"))
    if existing:
        return existing

    prs = None
    try:
        prs = app.Presentations.Open(com_path(ppt_path), ReadOnly=True, WithWindow=False)
        n = int(prs.Slides.Count)
        _raise_if_cancelled()

        # ① 优先：Slide.Export 逐页直出 PNG（按幻灯片原比例缩放，16:9 与 4:3 都不拉伸）
        try:
            setup = prs.PageSetup
            w, h = _fit(float(setup.SlideWidth), float(setup.SlideHeight), width, height)
        except Exception:
            w, h = width, height

        step = max(1, min(5, n // 10 or 1))
        slide_err: Exception | None = None
        try:
            paths: list[Path] = []
            for i in range(1, n + 1):
                _raise_if_cancelled()
                p = out_dir / f"Slide{i:03d}.png"
                prs.Slides(i).Export(com_path(p), "PNG", w, h)
                if not _nonempty(p):
                    raise RenderError(f"第 {i} 页调用成功但没有生成图片")
                paths.append(p)
                if i == 1 or i % step == 0 or i == n:
                    print(f"  [渲染] 进度 {i}/{n}", flush=True)
            return paths
        except Exception as e:
            _raise_if_cancelled()
            slide_err = e

        # ② 降级：PPT → PDF → 并行 PNG（处理部分环境 Slide.Export 报 <unknown>.Export）
        can_pdf = has_pypdfium2() and has_pillow() and (
            hasattr(prs, "ExportAsFixedFormat2")
            or hasattr(prs, "ExportAsFixedFormat")
            or hasattr(prs, "SaveAs")
        )
        if not can_pdf:
            raise slide_err

        print(f"  ! PowerPoint 逐页导出失败（{slide_err}），改试导出 PDF 再渲染", file=sys.stderr)
        shutil.rmtree(out_dir, ignore_errors=True)
        out_dir.mkdir(parents=True, exist_ok=True)
        pdf_dir = out_dir.parent / "pdf"
        pdf_dir.mkdir(parents=True, exist_ok=True)
        pdf_path = pdf_dir / (Path(ppt_path).stem + ".pdf")
        if not _nonempty(pdf_path):
            _powerpoint_export_pdf(prs, pdf_path)
        _raise_if_cancelled()
        pdf_pngs = render_pdf_pages(pdf_path, out_dir, width, height)
        if len(pdf_pngs) != n:
            shutil.rmtree(out_dir, ignore_errors=True)
            raise RenderError(
                f"PowerPoint 导出的 PDF 有 {len(pdf_pngs)} 页，与幻灯片 {n} 页不一致"
            )
        return pdf_pngs
    finally:
        if prs is not None:
            try:
                prs.Close()
            except Exception:
                pass


# ---------------------------------------------------------------- LibreOffice
#
# 路线：soffice --headless --convert-to pdf → pypdfium2 逐页栅格化成 PNG。
# 不直接 `--convert-to png`：那只导出**第一页**。
#
# 几条防护（来自 LibreOffice 的已知行为，写代码时本机还没装 LibreOffice，未实测）：
# 1. **单独的用户配置目录**（`-env:UserInstallation`）。老师自己开着 LibreOffice 时，
#    用默认配置的 headless 调用会挂到那个正在跑的实例上，什么都不做就返回；
#    独立目录也避开了首次启动的向导与「恢复文档」对话框。
# 2. **隐藏页也导出**（`ExportHiddenSlides`）。默认不导出隐藏页，PDF 就会比幻灯片少几页，
#    图和文字层整体错位。导完还会再对一次页数，对不上就报错，不拿错位的结果往下走。
# 3. **超时就连子进程一起杀**：Windows 上 soffice.exe 只是个启动器，真正干活的是 soffice.bin，
#    只杀启动器会留下一个占着配置目录的僵尸进程，下一次调用就会卡住。

#: 单次 soffice 调用的上限（计划书 5.4：单文件 5 分钟）
SOFFICE_TIMEOUT = 300

#: 另存 .pptx（给 python-pptx 抽文字层）
LO_PPTX_FILTER = "pptx:Impress MS PowerPoint 2007 XML"
#: 导出 PDF：隐藏页也导出，不导备注页。JSON 写法的过滤器参数要 LibreOffice 7.4+
LO_PDF_FILTER = ('pdf:impress_pdf_Export:{"ExportHiddenSlides":{"type":"boolean","value":"true"},'
                 '"ExportNotesPages":{"type":"boolean","value":"false"}}')

#: 每个中间目录自己一份 LibreOffice 配置（不同章可以同时跑，互不抢锁）
LO_PROFILE_DIR = "lo-profile"


def _soffice_command(soffice: str) -> str:
    """Windows 上优先用同目录的 soffice.com：它是控制台版启动器，会等转换做完、输出能拿到。"""
    p = Path(soffice)
    if p.name.lower() == "soffice.exe":
        console = p.with_name("soffice.com")
        if console.is_file():
            return str(console)
    return soffice


def _kill_tree(proc: subprocess.Popen) -> None:
    if sys.platform == "win32":
        _kill_pid_tree(proc.pid)
    else:
        import signal

        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            proc.kill()


def run_soffice(soffice: str, args: list[str], profile_dir: Path,
                timeout: float = SOFFICE_TIMEOUT) -> tuple[int, str]:
    """跑一次 headless soffice，返回 (退出码, 输出)。超时连子进程一起杀并抛 RenderError。"""
    profile_dir = Path(profile_dir).resolve()
    profile_dir.mkdir(parents=True, exist_ok=True)
    cmd = [_soffice_command(soffice), f"-env:UserInstallation={profile_dir.as_uri()}",
           "--headless", "--invisible", "--nologo", "--nodefault", "--norestore", "--nolockcheck",
           *args]
    kwargs: dict = {}
    if sys.platform == "win32":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    else:
        kwargs["start_new_session"] = True
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, **kwargs)
    except OSError as e:
        raise RenderError(f"启动 LibreOffice 失败：{e}") from e
    try:
        out, _ = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        _kill_tree(proc)
        proc.communicate()
        raise RenderError(f"LibreOffice 超过 {timeout:g} 秒没转完，已强制结束") from None
    text = (out or b"").decode(locale.getpreferredencoding(False) or "utf-8", errors="replace")
    return proc.returncode, text


def libreoffice_convert(soffice: str, src: Path, out_dir: Path, filter_spec: str, suffix: str,
                        profile_dir: Path, timeout: float = SOFFICE_TIMEOUT) -> Path:
    """`soffice --convert-to`，产物是 `out_dir/<原文件名><suffix>`。已有就直接复用。

    先转进临时目录、成功后再挪过去：转到一半被杀掉时，留下的半个文件不会被下次当成成品。
    """
    out_dir = Path(out_dir)
    target = out_dir / (Path(src).stem + suffix)
    if target.exists():
        return target
    staging = out_dir / ".converting"
    shutil.rmtree(staging, ignore_errors=True)
    staging.mkdir(parents=True, exist_ok=True)
    try:
        code, output = run_soffice(
            soffice, ["--convert-to", filter_spec, "--outdir", str(staging.resolve()),
                      str(Path(src).resolve())], profile_dir, timeout)
        produced = staging / target.name
        if not produced.is_file() or produced.stat().st_size == 0:
            tail = output.strip()[-300:] or "没有输出"
            raise RenderError(f"LibreOffice 没有转出 {target.name}（退出码 {code}）：{tail}")
        produced.replace(target)
        return target
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def _fit(page_w: float, page_h: float, width: int, height: int) -> tuple[int, int]:
    """等比缩放进 width×height 的框，宽高取偶数（H.264 / yuv420p 要求）。

    和 PowerPoint 的 `Slide.Export(w, h)` 不同：那个会把 16:9 的课件**拉伸**成 4:3；
    这里保持原始比例，16:9 的课件出 1920×1080。视频合成按图片自身尺寸走，不受影响。
    """
    scale = min(width / page_w, height / page_h)
    w, h = round(page_w * scale), round(page_h * scale)
    # 与目标只差一两个像素（浮点误差）就对齐到目标，4:3 的课件出来正好 1920×1440
    if abs(w - width) <= 2:
        w = width
    if abs(h - height) <= 2:
        h = height
    return max(2, w - w % 2), max(2, h - h % 2)


def extract_text_via_pdf(pdf_path: Path) -> list[str]:
    """用内置 pypdfium2 逐页抽取 PDF 课件文字层（免 Office），返回与页码对齐的字符串列表。"""
    p = Path(pdf_path)
    if not p.is_file():
        raise RenderError(f"找不到 PDF 课件：{p}")
    try:
        import pypdfium2 as pdfium
    except ImportError as exc:
        raise RenderError("读取 PDF 需要 pypdfium2（pip install pypdfium2）") from exc

    try:
        pdf = pdfium.PdfDocument(p.read_bytes())
    except Exception as exc:
        raise RenderError(f"无法打开 PDF 课件（{p.name}）：{exc}") from exc

    out: list[str] = []
    try:
        for i in range(len(pdf)):
            page = pdf[i]
            try:
                textpage = page.get_textpage()
                try:
                    raw = textpage.get_text_range() or ""
                finally:
                    textpage.close()
            finally:
                page.close()
            out.append(_clean_ppt_text(raw))
    finally:
        pdf.close()
    return out


def render_pdf_pages(pdf_path: Path, out_dir: Path, width: int = RENDER_WIDTH,
                     height: int = RENDER_HEIGHT) -> list[Path]:
    """PDF 逐页栅格化成 `Slide001.png`…，流水线多线程快速无损编码（compress_level=1），速度提升 3 倍以上。"""
    from collections import deque
    from concurrent.futures import ThreadPoolExecutor

    import pypdfium2 as pdfium

    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    # 读成字节再交给 PDFium：中文路径不经过它自己的文件名编码
    pdf = pdfium.PdfDocument(Path(pdf_path).read_bytes())
    total = len(pdf)
    workers = min(8, max(2, os.cpu_count() or 4))
    max_in_flight = workers * 2
    step = max(1, min(5, total // 10 or 1))

    def _encode_png(image, w: int, h: int, target: Path) -> Path:
        if image.mode != "RGB":
            image = image.convert("RGB")
        if image.size != (w, h):
            image = image.resize((w, h))
        image.save(target, "PNG", compress_level=1)
        return target

    paths: list[Path] = []
    pending: deque = deque()
    try:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            for i in range(total):
                _raise_if_cancelled()
                page = pdf[i]
                try:
                    page_w, page_h = page.get_size()
                    w, h = _fit(page_w, page_h, width, height)
                    bitmap = page.render(scale=max(w / page_w, h / page_h))
                    image = bitmap.to_pil()
                finally:
                    page.close()
                target = out_dir / f"Slide{i + 1:03d}.png"
                pending.append(pool.submit(_encode_png, image, w, h, target))
                if len(pending) >= max_in_flight:
                    paths.append(pending.popleft().result())
                    done = len(paths)
                    if done == 1 or done % step == 0 or done == total:
                        print(f"  [渲染] 进度 {done}/{total}", flush=True)
            while pending:
                paths.append(pending.popleft().result())
                done = len(paths)
                if done == 1 or done % step == 0 or done == total:
                    print(f"  [渲染] 进度 {done}/{total}", flush=True)
    finally:
        pdf.close()
    return paths


# ---------------------------------------------------------------- WPS 演示
#
# WPS 的自动化接口照着 PowerPoint 做的：Presentations.Open / SaveAs / Slides(i).Export
# 名字和常量都一样。但写这段时本机没装 WPS，下面几处是**防着没验证过的差异**写的：
# 1. Open 用**位置参数**（FileName, ReadOnly, Untitled, WithWindow）：WPS 类型库里的
#    参数名未必和 PowerPoint 一致，关键字参数可能不认。
# 2. 每页导出后**检查文件真的落盘**：有的自动化实现调用不报错、但什么也没写。
# 3. 逐页 Export 不行就整份另存 PDF（SaveAs 32，再不行 ExportAsFixedFormat），
#    再走和 LibreOffice 一样的 pypdfium2 出图——WPS 的「输出为 PDF」是它的主打功能，最可靠。
# 4. 出图尺寸按幻灯片比例算（`_fit`），16:9 的课件不会像 PowerPoint 那样被拉成 4:3。

PP_SAVE_AS_PDF = 32
PP_FIXED_FORMAT_PDF = 2


def _open_readonly(app, path: Path):
    return app.Presentations.Open(com_path(path), True, False, False)


def _close_quietly(prs) -> None:
    if prs is not None:
        try:
            prs.Close()
        except Exception:
            pass


def _nonempty(p: Path) -> bool:
    return p.is_file() and p.stat().st_size > 0


def wps_convert_to_pptx(app, ppt_path: Path, out_dir: Path) -> Path | None:
    """WPS 另存 .pptx（常量 24，与 PowerPoint 相同）。失败只是没有文字层，不中断渲染。"""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    target = out_dir / (Path(ppt_path).stem + ".pptx")
    if target.exists():
        return target
    prs = None
    try:
        prs = _open_readonly(app, ppt_path)
        prs.SaveAs(com_path(target), PP_SAVE_AS_OPENXML)
    except Exception as e:
        print(f"  ! WPS 转 pptx 失败（没有文字层）：{e}", file=sys.stderr)
    finally:
        _close_quietly(prs)
    if _nonempty(target):
        return target
    target.unlink(missing_ok=True)
    return None


def _wps_export_pdf(prs, target: Path) -> None:
    staging = target.with_name(target.stem + ".converting.pdf")
    staging.unlink(missing_ok=True)
    errors = []
    for attempt in (lambda: prs.SaveAs(com_path(staging), PP_SAVE_AS_PDF),
                    lambda: prs.ExportAsFixedFormat(com_path(staging), PP_FIXED_FORMAT_PDF)):
        try:
            attempt()
        except Exception as e:
            errors.append(str(e))
            continue
        if _nonempty(staging):
            staging.replace(target)
            return
    staging.unlink(missing_ok=True)
    raise RenderError("WPS 导出 PDF 也失败了：" + ("；".join(errors) or "没有生成文件"))


def wps_render(app, ppt_path: Path, work_dir: Path, width: int = RENDER_WIDTH,
               height: int = RENDER_HEIGHT) -> list[Path]:
    """WPS 出逐页 PNG：先试 `Slide.Export`，不行就另存 PDF 再用 pypdfium2 出图。"""
    work_dir = Path(work_dir)
    png_dir = work_dir / "png"
    png_dir.mkdir(parents=True, exist_ok=True)
    prs = None
    try:
        prs = _open_readonly(app, ppt_path)
        count = int(prs.Slides.Count)
        _raise_if_cancelled()
        try:
            setup = prs.PageSetup
            w, h = _fit(float(setup.SlideWidth), float(setup.SlideHeight), width, height)
        except Exception:
            w, h = width, height

        try:
            paths: list[Path] = []
            for i in range(1, count + 1):
                _raise_if_cancelled()
                p = png_dir / f"Slide{i:03d}.png"
                prs.Slides(i).Export(com_path(p), "PNG", w, h)
                if not _nonempty(p):
                    raise RenderError(f"第 {i} 页调用成功但没有生成图片")
                paths.append(p)
            return paths
        except Exception as e:
            _raise_if_cancelled()           # 已超时：别再改走 PDF
            if not (has_pypdfium2() and has_pillow()):
                raise RenderError(f"WPS 逐页导出图片失败（{e}）；改走 PDF 需要 pip install pypdfium2 Pillow") from e
            print(f"  ! WPS 逐页导出图片失败（{e}），改为先导出 PDF 再出图", file=sys.stderr)
            shutil.rmtree(png_dir, ignore_errors=True)

        pdf = work_dir / "pdf" / (Path(ppt_path).stem + ".pdf")
        pdf.parent.mkdir(parents=True, exist_ok=True)
        if not pdf.exists():
            _wps_export_pdf(prs, pdf)
        paths = render_pdf_pages(pdf, png_dir, width, height)
        if len(paths) != count:
            shutil.rmtree(png_dir, ignore_errors=True)
            raise RenderError(f"WPS 导出的 PDF 有 {len(paths)} 页，课件却有 {count} 张幻灯片，图和文字对不上")
        return paths
    finally:
        _close_quietly(prs)


# ---------------------------------------------------------------- 转换引擎统一入口
#
# 签名一致：拿到「还缺什么」（pptx 为 None = 缺文字层的来源；pngs 为空 = 缺渲染图），
# 补齐后返回 (pptx, pngs)。已有的东西原样带回，不重做。

def _render_with_powerpoint(ppt_path: Path, work_dir: Path, width: int, height: int,
                            pptx: Path | None, pngs: list[Path]) -> tuple[Path | None, list[Path]]:
    with PowerPointSession() as app:
        if pptx is None:
            pptx = convert_ppt_to_pptx(app, ppt_path, work_dir / "pptx")
        if not pngs:
            _raise_if_cancelled()
            pngs = render_slides_png(app, ppt_path, work_dir / "png", width, height)
    return pptx, pngs


def _render_with_libreoffice(ppt_path: Path, work_dir: Path, width: int, height: int,
                             pptx: Path | None, pngs: list[Path]) -> tuple[Path | None, list[Path]]:
    soffice = find_soffice()
    if not soffice:
        raise RenderError("本机没检测到 LibreOffice")
    profile = work_dir / LO_PROFILE_DIR
    if pptx is None:
        try:
            pptx = libreoffice_convert(soffice, ppt_path, work_dir / "pptx",
                                       LO_PPTX_FILTER, ".pptx", profile)
        except RenderError as e:
            # 与 COM 路线一致：转不出 pptx 只是少了文字层，图照样渲
            print(f"  ! LibreOffice 转 pptx 失败（没有文字层）：{e}", file=sys.stderr)
    if not pngs:
        # PDF 直接从原课件转：LibreOffice 读 .ppt 是原生导入，绕一道自己导出的 pptx 只会多丢东西
        pdf = libreoffice_convert(soffice, ppt_path, work_dir / "pdf", LO_PDF_FILTER, ".pdf", profile)
        pngs = render_pdf_pages(pdf, work_dir / "png", width, height)
    return pptx, pngs


def _render_with_wps(ppt_path: Path, work_dir: Path, width: int, height: int,
                     pptx: Path | None, pngs: list[Path]) -> tuple[Path | None, list[Path]]:
    info = wps_info()
    if not info:
        raise RenderError("本机没检测到 WPS 演示")
    with PowerPointSession(info[0]) as app:
        if pptx is None:
            pptx = wps_convert_to_pptx(app, ppt_path, work_dir / "pptx")
        if not pngs:
            _raise_if_cancelled()
            pngs = wps_render(app, ppt_path, work_dir, width, height)
    return pptx, pngs


def _render_with_builtin(ppt_path: Path, work_dir: Path, width: int, height: int,
                         pptx: Path | None, pngs: list[Path]) -> tuple[Path | None, list[Path]]:
    """纯 Python 内置路线：PPT / PPTX → PDF → pypdfium2 逐页转图片，无需安装任何外部软件。"""
    from . import ppt_pdf

    if not pngs:
        pdf_path = Path(work_dir) / "pdf" / (Path(ppt_path).stem + ".pdf")
        pdf_path.parent.mkdir(parents=True, exist_ok=True)
        if not _nonempty(pdf_path):
            src_pptx = pptx if (pptx is not None and Path(pptx).is_file()) else None
            if src_pptx is None and Path(ppt_path).suffix.lower() == ".pptx":
                src_pptx = Path(ppt_path)
            if src_pptx is not None:
                ppt_pdf.convert_pptx_to_pdf(src_pptx, pdf_path, width, height)
            elif Path(ppt_path).suffix.lower() == ".ppt" and is_ole_ppt(ppt_path):
                ole_texts = extract_text_via_ole_ppt(ppt_path)
                ppt_pdf.convert_texts_to_pdf(ole_texts, pdf_path, width, height)
            else:
                raise RenderError(f"无法直接解析课件格式：{Path(ppt_path).name}")
        pngs = render_pdf_pages(pdf_path, Path(work_dir) / "png", width, height)
    return pptx, pngs


def _runner(name: str):
    # 调用时再查：测试可以替换 `_render_with_*`
    return {
        "powerpoint": _render_with_powerpoint,
        "wps": _render_with_wps,
        "libreoffice": _render_with_libreoffice,
        "builtin": _render_with_builtin,
    }[name]


def _run_engine(name: str, timeout: float, *args):
    """跑一个引擎。PowerPoint / WPS 套超时看门狗（`_run_guarded`），LibreOffice 的超时在 `run_soffice` 里。"""
    runner = _runner(name)
    if name in COM_RENDERERS:
        return _run_guarded(name, runner, args, timeout)
    return runner(*args)


# ---------------------------------------------------------------- 文字层

#: 组合对象的 shape_type 值（MSO_SHAPE_TYPE.GROUP）
_SHAPE_TYPE_GROUP = 6


def _iter_shapes(shapes, depth: int = 0, max_depth: int = 6):
    """递归展开形状树，产出叶子形状。

    为什么必须递归：PPT 里的「组合对象」（Group）会把若干形状打包成一个，
    `slide.shapes` 只能看到最外层那一个组，**组里的文字全部拿不到**。

    实测第1章 28 页里有 109 个组合对象，其中 4 页（p3/p13/p19/p22）的文字
    藏在组里，合计 125 字（占该章文字量的 3.2%）。
    最严重的是 p13：顶层只抽出 53 字，组里还有 84 字 —— 加上之后这页
    从「图多字少·需视觉模型」变成文字充足，可以省掉一次图片上传。

    来源：这个坑由开源项目 imzybbb/courseware-notes-pipeline 的 SKILL.md 指出
    （"dump 抽不到的定义常被组合对象包住 → COM 递归 GroupItems 抽文字"），
    我在本项目课件上实测确认了影响面。
    """
    for shape in shapes:
        is_group = getattr(shape, "shape_type", None) == _SHAPE_TYPE_GROUP
        if is_group and hasattr(shape, "shapes") and depth < max_depth:
            yield from _iter_shapes(shape.shapes, depth + 1, max_depth)
        else:
            yield shape


def _shape_text(shape) -> list[str]:
    """取一个形状里的文字：文本框 + 表格。"""
    parts: list[str] = []

    try:
        if shape.has_text_frame:
            t = shape.text_frame.text.strip()
            if t:
                parts.append(t)
    except Exception:
        pass

    try:
        if getattr(shape, "has_table", False):
            for row in shape.table.rows:
                cells = [c.text.strip() for c in row.cells]
                if any(cells):
                    parts.append(" | ".join(cells))
    except Exception:
        pass

    return parts


def extract_text_via_pptx(pptx_path: Path) -> list[str]:
    """用 python-pptx 抽取每页文字层，返回与页码对齐的字符串列表。

    这是整条链路里最关键的一步之一：文字层是 100% 准确的「标准答案」，
    喂给模型可以显著压制它读图上小字时的误读。

    实测注意：这 6 份课件 296 页里**没有任何一页**使用标题占位符
    （`shapes.title` 全返回 None），所以不能靠占位符取标题，
    这里是把所有文本框与表格都拼起来，并且**递归进组合对象**。
    """
    try:
        from pptx import Presentation
    except ImportError:
        print("  ! 未安装 python-pptx，跳过文字层抽取", file=sys.stderr)
        return []

    prs = Presentation(str(pptx_path))
    out: list[str] = []

    for slide in prs.slides:
        parts: list[str] = []
        seen: set[str] = set()
        for shape in _iter_shapes(slide.shapes):
            for t in _shape_text(shape):
                # 同一页里母版与版式可能带来重复文字，去重避免污染文字量统计
                if t not in seen:
                    seen.add(t)
                    parts.append(t)
        out.append("\n".join(parts))

    return out


# ---------------------------------------------------------------- 老式二进制 .ppt（OLE2 免 Office 文字层抽取）

_OLE2_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
_OLE_MAXREGSECT = 0xFFFFFFFA
_OLE_ENDOFCHAIN = 0xFFFFFFFE
_OLE_NOSTREAM = 0xFFFFFFFF

_PPT_RT_DOCUMENT = 0x03E8
_PPT_RT_SLIDE = 0x03EE
_PPT_RT_SLIDE_PERSIST_ATOM = 0x03F3
_PPT_RT_PPDRAWING = 0x040C
_PPT_RT_SLIDE_LIST_WITH_TEXT = 0x0FF0
_PPT_RT_USER_EDIT_ATOM = 0x0FF5
_PPT_RT_CURRENT_USER_ATOM = 0x0FF6
_PPT_RT_TEXT_CHARS_ATOM = 0x0FA0
_PPT_RT_TEXT_BYTES_ATOM = 0x0FA8
_PPT_RT_PERSIST_DIRECTORY_ATOM = 0x1772
_PPT_ENCRYPTED_TOKEN = 0xF3D1C4DF

_ESCHER_SPGR_CONTAINER = 0xF003
_ESCHER_SP_CONTAINER = 0xF004
_ESCHER_FOPT = 0xF00B
_ESCHER_TEXTBOX = 0xF00D
_ESCHER_CHILD_ANCHOR = 0xF00F
_ESCHER_TERTIARY_FOPT = 0xF122

_FOPT_GTEXT_UNICODE = 0x00C0
_FOPT_TABLE_PROPS = 0x039F
_FOPT_METRO_BLOB = 0x03A9

_PPT_CTRL_RE = re.compile(r"[\x00-\x08\x0c\x0e-\x1f\x7f]")
_DRAWINGML_NS = "{http://schemas.openxmlformats.org/drawingml/2006/main}"


class _OleDirEntry:
    __slots__ = ("name", "obj_type", "left_id", "right_id", "child_id", "start_sid", "size")

    def __init__(self, name: str, obj_type: int, left_id: int, right_id: int,
                 child_id: int, start_sid: int, size: int) -> None:
        self.name = name
        self.obj_type = obj_type
        self.left_id = left_id
        self.right_id = right_id
        self.child_id = child_id
        self.start_sid = start_sid
        self.size = size


class _OleCompoundFile:
    """最小 OLE2（MS-CFB）只读解析器：按需读取指定流，跳过动辄几十 MB 的 Pictures 流。"""

    def __init__(self, fh: BinaryIO) -> None:
        self._fh = fh
        fh.seek(0, io.SEEK_END)
        self._file_size = fh.tell()
        if self._file_size < 512:
            raise RenderError("不是有效的 OLE2 .ppt 文件（文件过短）")
        fh.seek(0)
        header = fh.read(512)
        if len(header) < 512 or header[:8] != _OLE2_MAGIC:
            raise RenderError("不是有效的 OLE2 .ppt 文件（文件头魔数不匹配）")

        byte_order, sec_shift, mini_shift = struct.unpack_from("<HHH", header, 28)
        if byte_order != 0xFFFE or sec_shift not in (9, 12) or not (4 <= mini_shift <= sec_shift):
            raise RenderError("OLE2 文件头损坏或扇区规格不受支持")

        self._sec_size = 1 << sec_shift
        self._mini_size = 1 << mini_shift
        (
            self._num_fat_sectors,
            self._first_dir_sector,
            _,
            self._mini_cutoff,
            self._first_minifat_sector,
            self._num_minifat_sectors,
            self._first_difat_sector,
            self._num_difat_sectors,
        ) = struct.unpack_from("<IIIIIIII", header, 44)

        self._fat = self._load_fat(header)
        self._root_entry: _OleDirEntry | None = None
        self._streams = self._load_directory()
        self._mini_stream: bytes | None = None
        self._minifat: list[int] | None = None

    def _read_sector_run(self, start_sid: int, count: int) -> bytes:
        sec_size = self._sec_size
        off = (start_sid + 1) * sec_size
        if start_sid > _OLE_MAXREGSECT or off >= self._file_size:
            raise RenderError("OLE2 扇区越界，文件可能已损坏")
        need = count * sec_size
        self._fh.seek(off)
        chunk = self._fh.read(need)
        if len(chunk) < need:
            # 仅容忍文件末尾最后一个扇区未补齐零字节；中间扇区缺失直接判损坏
            if need - len(chunk) >= sec_size or off + len(chunk) < self._file_size:
                raise RenderError("OLE2 扇区截断，文件可能已损坏")
            chunk = chunk.ljust(need, b"\x00")
        return chunk

    def _load_fat(self, header: bytes) -> list[int]:
        difat = [s for s in struct.unpack_from("<109I", header, 76) if s <= _OLE_MAXREGSECT]
        curr = self._first_difat_sector
        seen_difat: set[int] = set()
        max_sectors = max(1, self._file_size // self._sec_size)
        entries_per_sec = self._sec_size // 4

        while curr != _OLE_ENDOFCHAIN and curr != _OLE_NOSTREAM:
            if curr > _OLE_MAXREGSECT or curr in seen_difat or len(seen_difat) > max_sectors:
                raise RenderError("OLE2 DIFAT 链损坏")
            seen_difat.add(curr)
            sec = self._read_sector_run(curr, 1)
            vals = struct.unpack(f"<{entries_per_sec}I", sec)
            difat.extend(s for s in vals[:-1] if s <= _OLE_MAXREGSECT)
            curr = vals[-1]

        if self._num_fat_sectors == 0 or len(difat) < self._num_fat_sectors:
            raise RenderError("OLE2 FAT 表缺失或不完整")

        fat: list[int] = []
        fmt = f"<{entries_per_sec}I"
        for sid in difat[:self._num_fat_sectors]:
            sec = self._read_sector_run(sid, 1)
            fat.extend(struct.unpack(fmt, sec))
        return fat

    def _sector_chain(self, start_sid: int) -> list[int]:
        if start_sid == _OLE_ENDOFCHAIN:
            return []
        chain: list[int] = []
        seen: set[int] = set()
        sid = start_sid
        fat = self._fat
        while sid != _OLE_ENDOFCHAIN:
            if sid > _OLE_MAXREGSECT or sid >= len(fat):
                raise RenderError("OLE2 扇区链指向非法扇区")
            if sid in seen:
                raise RenderError("OLE2 扇区链存在环路")
            seen.add(sid)
            chain.append(sid)
            sid = fat[sid]
        return chain

    def _read_chain(self, start_sid: int, expected_size: int | None = None) -> bytes:
        if expected_size == 0:
            return b""
        sids = self._sector_chain(start_sid)
        sec_size = self._sec_size
        if expected_size is not None:
            need_secs = (expected_size + sec_size - 1) // sec_size
            if len(sids) < need_secs:
                raise RenderError("OLE2 流扇区数不足，文件可能已截断")
            sids = sids[:need_secs]
        if not sids:
            if expected_size:
                raise RenderError("OLE2 非空流缺少起始扇区")
            return b""

        chunks: list[bytes] = []
        run_start = sids[0]
        run_len = 1
        for sid in sids[1:]:
            if sid == run_start + run_len:
                run_len += 1
            else:
                chunks.append(self._read_sector_run(run_start, run_len))
                run_start = sid
                run_len = 1
        chunks.append(self._read_sector_run(run_start, run_len))
        raw = b"".join(chunks)
        return raw[:expected_size] if expected_size is not None else raw

    def _load_directory(self) -> dict[str, _OleDirEntry]:
        dir_raw = self._read_chain(self._first_dir_sector)
        if len(dir_raw) < 128:
            raise RenderError("OLE2 目录流为空或已损坏")

        entries: list[_OleDirEntry] = []
        for pos in range(0, len(dir_raw) - len(dir_raw) % 128, 128):
            raw = dir_raw[pos : pos + 128]
            name_cb, obj_type = struct.unpack_from("<HB", raw, 64)
            left_id, right_id, child_id = struct.unpack_from("<III", raw, 68)
            start_sid, size = struct.unpack_from("<IQ", raw, 116)
            if self._sec_size == 512:
                size &= 0xFFFFFFFF      # MS-CFB 2.6.4：v3 扇区下高 32 位可能含未初始化脏值
            if obj_type == 0 or name_cb == 0:
                entries.append(_OleDirEntry("", 0, _OLE_NOSTREAM, _OLE_NOSTREAM, _OLE_NOSTREAM, start_sid, 0))
                continue
            name_bytes = raw[: min(64, name_cb)]
            if len(name_bytes) >= 2 and name_bytes[-2:] == b"\x00\x00":
                name_bytes = name_bytes[:-2]
            name = name_bytes.decode("utf-16-le", errors="replace").rstrip("\x00")
            entries.append(_OleDirEntry(name, obj_type, left_id, right_id, child_id, start_sid, size))

        root = next((e for e in entries if e.obj_type == 5), None)
        self._root_entry = root

        streams: dict[str, _OleDirEntry] = {}
        # 优先只遍历根存储（Root Entry）的直接子项红黑树，防止页内嵌入的 OLE 子对象同名流覆盖主文档流
        if root is not None and root.child_id < len(entries):
            stack = [root.child_id]
            visited: set[int] = set()
            while stack:
                idx = stack.pop()
                if idx >= len(entries) or idx in visited:
                    continue
                visited.add(idx)
                ent = entries[idx]
                if ent.obj_type == 2 and ent.name and ent.name not in streams:
                    streams[ent.name] = ent
                if ent.left_id < len(entries):
                    stack.append(ent.left_id)
                if ent.right_id < len(entries):
                    stack.append(ent.right_id)

        # 兜底：部分精简构造或非标工具未维护红黑树指针时，按目录顺序补充顶层未收录的流
        for ent in entries:
            if ent.obj_type == 2 and ent.name:
                streams.setdefault(ent.name, ent)
        return streams

    def _ensure_ministream(self) -> None:
        if self._mini_stream is not None and self._minifat is not None:
            return
        root = self._root_entry
        if root is None or root.size == 0:
            self._mini_stream = b""
        else:
            self._mini_stream = self._read_chain(root.start_sid, root.size)

        minifat: list[int] = []
        if self._first_minifat_sector <= _OLE_MAXREGSECT and self._num_minifat_sectors > 0:
            mf_raw = self._read_chain(self._first_minifat_sector, self._num_minifat_sectors * self._sec_size)
            minifat.extend(struct.unpack(f"<{len(mf_raw) // 4}I", mf_raw))
        elif self._first_minifat_sector <= _OLE_MAXREGSECT:
            mf_raw = self._read_chain(self._first_minifat_sector)
            minifat.extend(struct.unpack(f"<{len(mf_raw) // 4}I", mf_raw))
        self._minifat = minifat

    def has_stream(self, name: str) -> bool:
        return name in self._streams

    def read_stream(self, name: str) -> bytes:
        ent = self._streams.get(name)
        if ent is None:
            raise KeyError(name)
        if ent.size == 0:
            return b""
        if ent.size >= self._mini_cutoff:
            return self._read_chain(ent.start_sid, ent.size)

        self._ensure_ministream()
        assert self._mini_stream is not None and self._minifat is not None
        mini_size = self._mini_size
        chunks: list[bytes] = []
        seen: set[int] = set()
        msid = ent.start_sid
        total = 0
        while msid != _OLE_ENDOFCHAIN and total < ent.size:
            if msid > _OLE_MAXREGSECT or msid >= len(self._minifat):
                raise RenderError(f"OLE2 MiniFAT 链损坏（流 {name}）")
            if msid in seen:
                raise RenderError(f"OLE2 MiniFAT 链存在环路（流 {name}）")
            seen.add(msid)
            off = msid * mini_size
            if off >= len(self._mini_stream):
                raise RenderError(f"OLE2 MiniStream 越界（流 {name}）")
            chunk = self._mini_stream[off : off + mini_size]
            if len(chunk) < mini_size:
                chunk = chunk.ljust(mini_size, b"\x00")
            chunks.append(chunk)
            total += mini_size
            msid = self._minifat[msid]
        raw = b"".join(chunks)
        if len(raw) < ent.size:
            raise RenderError(f"OLE2 MiniStream 长度不足（流 {name}）")
        return raw[:ent.size]


def _clean_ppt_text(raw: str) -> str:
    raw = raw.replace("\r\n", "\n").replace("\r", "\n").replace("\x0b", "\n")
    raw = _PPT_CTRL_RE.sub("", raw)
    return raw.strip()


def _decode_ppt_text_atom(rec_type: int, payload: bytes) -> str:
    if rec_type == _PPT_RT_TEXT_CHARS_ATOM:
        raw = payload.decode("utf-16-le", errors="replace")
    elif rec_type == _PPT_RT_TEXT_BYTES_ATOM:
        for enc in ("cp936", "gb18030"):
            try:
                raw = payload.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        else:
            raw = payload.decode("latin-1")
    else:
        return ""
    return _clean_ppt_text(raw)


def _iter_ppt_records(buf: bytes, start: int, end: int):
    pos = start
    limit = min(end, len(buf))
    while pos + 8 <= limit:
        ver_inst, rec_type, rec_len = struct.unpack_from("<HHI", buf, pos)
        rec_ver = ver_inst & 0x000F
        rec_inst = (ver_inst >> 4) & 0x0FFF
        p_start = pos + 8
        p_end = p_start + rec_len
        if p_end > limit:
            break
        yield rec_ver, rec_inst, rec_type, p_start, p_end
        pos = p_end


def _parse_persist_directory(buf: bytes, start: int, end: int, out: dict[int, int]) -> None:
    pos = start
    limit = min(end, len(buf))
    while pos + 4 <= limit:
        info = struct.unpack_from("<I", buf, pos)[0]
        pos += 4
        persist_id = info & 0x000FFFFF
        count = (info >> 20) & 0x0FFF
        if pos + 4 * count > limit:
            break
        offsets = struct.unpack_from(f"<{count}I", buf, pos)
        pos += 4 * count
        for idx, offset in enumerate(offsets):
            out[persist_id + idx] = offset


def _locate_ppt_document(doc_buf: bytes, current_user_buf: bytes | None) -> tuple[int, int, dict[int, int]]:
    """返回 `(doc_payload_start, doc_payload_end, persist_id -> offset)`。

    优先从 `Current User` 指向的最新 `UserEditAtom` 沿增量编辑链回溯并按旧→新合并
    `PersistDirectoryAtom`；缺失或损坏时回退顺序扫描首个合法 `Document` 容器。
    """
    persist_map: dict[int, int] = {}

    if current_user_buf and len(current_user_buf) >= 20:
        _, cu_type, cu_len = struct.unpack_from("<HHI", current_user_buf, 0)
        if cu_type == _PPT_RT_CURRENT_USER_ATOM and cu_len >= 12:
            _, token, edit_off = struct.unpack_from("<III", current_user_buf, 8)
            if token == _PPT_ENCRYPTED_TOKEN:
                raise RenderError("该 .ppt 课件受密码加密保护，无法直接读取文字层")

            chain: list[tuple[int, int]] = []   # [(pdir_offset, doc_persist_id), ...] 新 → 旧
            seen_edits: set[int] = set()
            off = edit_off
            first = True
            while (first or off > 0) and off + 28 <= len(doc_buf) and off not in seen_edits:
                first = False
                seen_edits.add(off)
                _, e_type, e_len = struct.unpack_from("<HHI", doc_buf, off)
                if e_type != _PPT_RT_USER_EDIT_ATOM or e_len < 20 or off + 8 + e_len > len(doc_buf):
                    break
                _, _, _, _, prev_off, pdir_off, doc_pid = struct.unpack_from("<iHBBIII", doc_buf, off + 8)
                chain.append((pdir_off, doc_pid))
                if prev_off == 0:
                    break
                off = prev_off

            if chain:
                for pdir_off, _ in reversed(chain):
                    if pdir_off + 8 <= len(doc_buf):
                        _, p_type, p_len = struct.unpack_from("<HHI", doc_buf, pdir_off)
                        if p_type == _PPT_RT_PERSIST_DIRECTORY_ATOM and pdir_off + 8 + p_len <= len(doc_buf):
                            _parse_persist_directory(doc_buf, pdir_off + 8, pdir_off + 8 + p_len, persist_map)
                doc_off = persist_map.get(chain[0][1])
                if doc_off is not None and doc_off + 8 <= len(doc_buf):
                    _, d_type, d_len = struct.unpack_from("<HHI", doc_buf, doc_off)
                    if d_type == _PPT_RT_DOCUMENT and doc_off + 8 + d_len <= len(doc_buf):
                        return doc_off + 8, doc_off + 8 + d_len, persist_map

    # 回退：顺序扫描顶层记录，汇总 PersistDirectoryAtom 并取首个有效 Document 容器
    fallback_map: dict[int, int] = {}
    doc_span: tuple[int, int] | None = None
    for _, _, rec_type, ps, pe in _iter_ppt_records(doc_buf, 0, len(doc_buf)):
        if rec_type == _PPT_RT_PERSIST_DIRECTORY_ATOM:
            _parse_persist_directory(doc_buf, ps, pe, fallback_map)
        elif rec_type == _PPT_RT_DOCUMENT and doc_span is None:
            doc_span = (ps, pe)

    if doc_span is None:
        raise RenderError("无效或已损坏的 .ppt 文件：未找到 Document 容器")
    if not persist_map:
        persist_map = fallback_map
    return doc_span[0], doc_span[1], persist_map


def _fopt_complex_prop(buf: bytes, ps: int, pe: int, n_props: int, target_pid: int) -> bytes | None:
    complex_pos = ps + 6 * n_props
    if complex_pos > pe:
        return None
    for i in range(n_props):
        opid, op = struct.unpack_from("<HI", buf, ps + 6 * i)
        if opid & 0x8000:
            nxt = complex_pos + op
            if nxt > pe:
                return None
            if (opid & 0x3FFF) == target_pid:
                return buf[complex_pos:nxt]
            complex_pos = nxt
    return None


def _fopt_has_flag_prop(buf: bytes, ps: int, pe: int, n_props: int, target_pid: int, mask: int = 1) -> bool:
    if ps + 6 * n_props > pe:
        return False
    for i in range(n_props):
        opid, op = struct.unpack_from("<HI", buf, ps + 6 * i)
        if (opid & 0x3FFF) == target_pid and not (opid & 0x8000):
            return bool(op & mask)
    return False


def _metro_shape_text(blob: bytes) -> str:
    """PowerPoint 2007+ 另存为 `.ppt` 时，新版艺术字无 EscherTextbox，文字存于 metroBlob 的 shapexml.xml。"""
    if len(blob) < 30 or blob[:4] != b"PK\x03\x04" or b"drs/shapexml.xml" not in blob:
        return ""
    try:
        with zipfile.ZipFile(io.BytesIO(blob)) as zf:
            info = zf.getinfo("drs/shapexml.xml")
            if info.file_size > 8 * 1024 * 1024:
                return ""
            with zf.open(info) as f:
                xml_bytes = f.read(8 * 1024 * 1024 + 1)
            if len(xml_bytes) > 8 * 1024 * 1024:
                return ""
        if b":t>" not in xml_bytes and b"<t>" not in xml_bytes:
            return ""
        root = ET.fromstring(xml_bytes)
    except Exception:
        return ""
    paragraphs: list[str] = []
    for p_elem in root.iter(f"{_DRAWINGML_NS}p"):
        runs: list[str] = []
        for elem in p_elem.iter():
            if elem.tag == f"{_DRAWINGML_NS}t" and elem.text:
                runs.append(elem.text)
            elif elem.tag == f"{_DRAWINGML_NS}br":
                runs.append("\n")
        paragraphs.append("".join(runs))
    return _clean_ppt_text("\n".join(paragraphs))


def _extract_textbox_payload(buf: bytes, ps: int, pe: int) -> str:
    parts: list[str] = []
    for ver, _, rt, bps, bpe in _iter_ppt_records(buf, ps, pe):
        if rt in (_PPT_RT_TEXT_CHARS_ATOM, _PPT_RT_TEXT_BYTES_ATOM):
            t = _decode_ppt_text_atom(rt, buf[bps:bpe])
            if t:
                parts.append(t)
        elif ver == 0xF:
            nested = _extract_textbox_payload(buf, bps, bpe)
            if nested:
                parts.append(nested)
    return "\n".join(parts)


def _extract_sp_container_text(buf: bytes, ps: int, pe: int) -> str:
    textbox_parts: list[str] = []
    gtext = ""
    metro_blob: bytes | None = None
    for _, inst, rt, cps, cpe in _iter_ppt_records(buf, ps, pe):
        if rt == _ESCHER_TEXTBOX:
            t = _extract_textbox_payload(buf, cps, cpe)
            if t:
                textbox_parts.append(t)
        elif rt == _ESCHER_FOPT:
            raw_u = _fopt_complex_prop(buf, cps, cpe, inst, _FOPT_GTEXT_UNICODE)
            if raw_u:
                gtext = _clean_ppt_text(raw_u.decode("utf-16-le", errors="replace"))
        elif rt == _ESCHER_TERTIARY_FOPT:
            metro_blob = _fopt_complex_prop(buf, cps, cpe, inst, _FOPT_METRO_BLOB)
    if textbox_parts:
        return "\n".join(textbox_parts)
    if gtext:
        return gtext
    if metro_blob:
        return _metro_shape_text(metro_blob)
    return ""


def _extract_table_spgr_rows(buf: bytes, children: list[tuple[int, int, int, int, int]]) -> list[str] | None:
    """若组合形状是 PPT 表格（首形状 TertiaryFOPT 的 tableProperties 置位），按行拼接 ` | `，与 python-pptx 对齐。"""
    if not children or children[0][2] != _ESCHER_SP_CONTAINER:
        return None
    is_table = False
    for _, inst, rt, cps, cpe in _iter_ppt_records(buf, children[0][3], children[0][4]):
        if rt == _ESCHER_TERTIARY_FOPT and _fopt_has_flag_prop(buf, cps, cpe, inst, _FOPT_TABLE_PROPS, 1):
            is_table = True
            break
    if not is_table:
        return None

    cells: list[tuple[int, int, str]] = []
    for _, _, rt, cps, cpe in children[1:]:
        if rt != _ESCHER_SP_CONTAINER:
            continue
        has_textbox = False
        anchor: tuple[int, int, int, int] | None = None
        for _, _, srt, sps, spe in _iter_ppt_records(buf, cps, cpe):
            if srt == _ESCHER_TEXTBOX:
                has_textbox = True
            elif srt == _ESCHER_CHILD_ANCHOR and spe - sps >= 16:
                anchor = struct.unpack_from("<iiii", buf, sps)
        if has_textbox and anchor is not None:
            cells.append((anchor[1], anchor[0], _extract_sp_container_text(buf, cps, cpe)))

    if not cells:
        return []
    cells.sort(key=lambda item: (item[0], item[1]))
    grouped_rows: list[list[tuple[int, str]]] = []
    row_tops: list[int] = []
    for top, left, txt in cells:
        if row_tops and abs(top - row_tops[-1]) <= 4:
            grouped_rows[-1].append((left, txt))
        else:
            row_tops.append(top)
            grouped_rows.append([(left, txt)])

    out_rows: list[str] = []
    for row in grouped_rows:
        vals = [txt.strip() for _, txt in sorted(row, key=lambda x: x[0])]
        if any(vals):
            out_rows.append(" | ".join(vals))
    return out_rows


def _extract_escher_texts(buf: bytes, start: int, end: int, out: list[str], depth: int = 0) -> None:
    if depth > 16:
        return
    for ver, _, rt, ps, pe in _iter_ppt_records(buf, start, end):
        if rt == _ESCHER_SPGR_CONTAINER:
            children = list(_iter_ppt_records(buf, ps, pe))
            table_rows = _extract_table_spgr_rows(buf, children)
            if table_rows is not None:
                out.extend(table_rows)
            else:
                _extract_escher_texts(buf, ps, pe, out, depth + 1)
        elif rt == _ESCHER_SP_CONTAINER:
            t = _extract_sp_container_text(buf, ps, pe)
            if t:
                out.append(t)
        elif rt == _ESCHER_TEXTBOX:
            t = _extract_textbox_payload(buf, ps, pe)
            if t:
                out.append(t)
        elif ver == 0xF:
            _extract_escher_texts(buf, ps, pe, out, depth + 1)


def is_ole_ppt(ppt_path: Path) -> bool:
    """判断路径是否为包含 `PowerPoint Document` 流的 OLE2 二进制 `.ppt` 文件。"""
    p = Path(ppt_path)
    try:
        if not p.is_file():
            return False
        with p.open("rb") as fh:
            if fh.read(8) != _OLE2_MAGIC:
                return False
            ole = _OleCompoundFile(fh)
            return ole.has_stream("PowerPoint Document")
    except (OSError, RenderError, struct.error, ValueError):
        return False


def extract_text_via_ole_ppt(ppt_path: Path) -> list[str]:
    """纯 Python 免 Office 抽取老式二进制 `.ppt`（OLE2）每页文字层，返回与页码对齐的字符串列表。"""
    p = Path(ppt_path)
    if not p.is_file():
        raise RenderError(f"找不到课件文件：{p}")
    try:
        with p.open("rb") as fh:
            ole = _OleCompoundFile(fh)
            if not ole.has_stream("PowerPoint Document"):
                raise RenderError(f"不是有效的 PowerPoint 二进制课件（缺少 PowerPoint Document 流）：{p.name}")
            doc_buf = ole.read_stream("PowerPoint Document")
            cu_buf = ole.read_stream("Current User") if ole.has_stream("Current User") else None
    except RenderError:
        raise
    except (OSError, struct.error, ValueError, KeyError) as e:
        raise RenderError(f"读取二进制 .ppt 失败（{p.name}）：{e}") from e

    doc_ps, doc_pe, persist_map = _locate_ppt_document(doc_buf, cu_buf)
    doc_header_off = doc_ps - 8

    slides_out: list[str] = []
    for _, rec_inst, rec_type, ps, pe in _iter_ppt_records(doc_buf, doc_ps, doc_pe):
        # 必须只取 instance == 0 的幻灯片列表，跳过 instance == 1（母版）与 instance == 2（备注）
        if rec_type != _PPT_RT_SLIDE_LIST_WITH_TEXT or rec_inst != 0:
            continue

        current_pid: int | None = None
        placeholder_texts: list[str] = []

        def flush_slide() -> None:
            if current_pid is None:
                return
            parts: list[str] = []
            seen: set[str] = set()
            for t in placeholder_texts:
                if t and t not in seen:
                    seen.add(t)
                    parts.append(t)

            s_off = persist_map.get(current_pid)
            if (s_off is not None and s_off != doc_header_off
                    and 0 <= s_off and s_off + 8 <= len(doc_buf)):
                s_vi, s_rt, s_rl = struct.unpack_from("<HHI", doc_buf, s_off)
                s_end = s_off + 8 + s_rl
                if (s_vi & 0x000F) == 0xF and s_rt in (_PPT_RT_SLIDE, _PPT_RT_DOCUMENT) and s_end <= len(doc_buf):
                    for _, _, crt, cps, cpe in _iter_ppt_records(doc_buf, s_off + 8, s_end):
                        if crt == _PPT_RT_PPDRAWING:
                            drawing_boxes: list[str] = []
                            _extract_escher_texts(doc_buf, cps, cpe, drawing_boxes)
                            for t in drawing_boxes:
                                if t and t not in seen:
                                    seen.add(t)
                                    parts.append(t)
            slides_out.append("\n".join(parts))

        for _, _, srt, sps, spe in _iter_ppt_records(doc_buf, ps, pe):
            if srt == _PPT_RT_SLIDE_PERSIST_ATOM and spe - sps >= 4:
                flush_slide()
                current_pid = struct.unpack_from("<I", doc_buf, sps)[0]
                placeholder_texts = []
            elif srt in (_PPT_RT_TEXT_CHARS_ATOM, _PPT_RT_TEXT_BYTES_ATOM) and current_pid is not None:
                t = _decode_ppt_text_atom(srt, doc_buf[sps:spe])
                if t:
                    placeholder_texts.append(t)
        flush_slide()

    return slides_out


# ---------------------------------------------------------------- 内容图
#
# 分流以前只看文字层字数（`config.VISION_REQUIRED_CHARS`）：60 字以上一律只把文字交给文本模型。
# 文字多、图里也有东西的页就丢了图：第 1 章第 20 页五张外围设备照片、第 23 页整个创作流程图
# （文字层只有「创作流程如图」）、第 24 页四张结构图，讲义里要么没有，要么照图注字面去猜
# （把星形结构写成「围绕一个中心」，图上其实是五个界面两两互连）。
# 所以再看一眼页上有没有「内容图」，有就也走读图（`config.needs_vision`）。
#
# 校准用了两份课件（第 1 章 28 页、一份 18 页的实训汇报）：
# - 每页左上角同一张标题装饰图（26 页都有，占页面 5.6%）→ 同一张图出现在一半以上的页，当模板去掉；
# - 汇报封面铺满整页的背景图 → 占 90% 以上当背景；小于 0.5% 的当图标、项目符号；
# - 剩下的：第 20 页 5 张（合计 10%）、第 24 页 4 张（13%）、第 23 页 1 张（9.7%，文字说「如图」）、
#   汇报第 9 页一张系统截图（28%）都要认出来；第 2 页的教材封面（8%）、第 4 页的跨栏卡通（11.5%）不认。
#   单张图的门槛起初是 9%，第 4 页被认进来，读图后模型把卡通写了一大段还加了解读（提示词说了装饰图不讲也没用），
#   所以提到 15%：只有一张、文字也没提图的，要占到页面 15% 以上才算。
# - 连接线不能当信号：这份模板每页都有 5 条装饰线。

#: 小于页面这个比例的图当图标
FIGURE_MIN_AREA = 0.005
#: 大于这个比例的图当整页背景
FIGURE_BACKGROUND_AREA = 0.9
#: 内容图合计占页面这个比例以上，算这一页有图（实际只管「一张图、文字没提图」的情况，两张以上已经算了）
FIGURE_TOTAL_AREA = 0.15
#: 或者内容图有这么多张
FIGURE_MIN_COUNT = 2
#: 或者文字层指着图说话，有一张内容图就算
_FIGURE_CUE = re.compile(r"如图|见图|下图|上图|图中|图示")
#: 图表、SmartArt、嵌入对象（graphicFrame 里 graphicData 的 uri 末段）。表格的字文字层已经抽了，不算
_FIGURE_FRAMES = ("chart", "diagram", "ole")


def pptx_for(ppt_path: Path, work_dir: Path) -> Path | None:
    """这份课件能用 python-pptx 打开的那一份：`.pptx` 本身，或转换好放在中间目录里的。没有就是 None。"""
    ppt_path = Path(ppt_path)
    if ppt_path.suffix.lower() == ".pptx":
        return ppt_path
    converted = Path(work_dir) / "pptx" / (ppt_path.stem + ".pptx")
    return converted if converted.exists() else None


def figure_stats(pptx_path: Path) -> list[dict]:
    """每页的内容图统计 `[{"pictures": 张数, "area": 合计面积占比, "objects": 图表等个数}]`，与页码对齐。

    模板图（同一张图出现在一半以上、且至少 3 页）、图标、整页背景都已去掉。读不了返回空列表。
    """
    try:
        from pptx import Presentation
    except ImportError:
        return []
    import hashlib

    try:
        prs = Presentation(str(pptx_path))
        slide_area = float((prs.slide_width or 0) * (prs.slide_height or 0)) or 1.0
        raw: list[tuple[list[tuple[str, float]], int]] = []
        for slide in prs.slides:
            pictures: list[tuple[str, float]] = []
            objects = 0
            for shape in _iter_shapes(slide.shapes):
                uris = shape._element.xpath(".//a:graphicData/@uri")
                if uris and str(uris[0]).rsplit("/", 1)[-1] in _FIGURE_FRAMES:
                    objects += 1
                    continue
                try:
                    blob = shape.image.blob       # 图片和带图的占位符才有；链接图片会抛
                except Exception:
                    continue
                area = float((shape.width or 0) * (shape.height or 0)) / slide_area
                pictures.append((hashlib.sha1(blob).hexdigest(), area))
            raw.append((pictures, objects))
    except Exception as e:              # noqa: BLE001 — 认不出图不影响生成，只是少走读图
        print(f"  ! 读不了课件里的图片（{e}），按只看字数分流", file=sys.stderr)
        return []

    seen_on: dict[str, int] = {}
    for pictures, _ in raw:
        for digest in {d for d, _ in pictures}:
            seen_on[digest] = seen_on.get(digest, 0) + 1
    template_min = max(3, (len(raw) + 1) // 2)
    out: list[dict] = []
    for pictures, objects in raw:
        kept = [a for d, a in pictures
                if seen_on[d] < template_min and FIGURE_MIN_AREA <= a < FIGURE_BACKGROUND_AREA]
        out.append({"pictures": len(kept), "area": round(sum(kept), 4), "objects": objects})
    return out


def has_figure(stats: dict | None, text: str = "") -> bool:
    """按 `figure_stats` 的一页统计判断这一页有没有内容图。"""
    if not stats:
        return False
    if stats.get("objects"):
        return True
    count = int(stats.get("pictures") or 0)
    if not count:
        return False
    return (count >= FIGURE_MIN_COUNT or float(stats.get("area") or 0) >= FIGURE_TOTAL_AREA
            or bool(_FIGURE_CUE.search(text or "")))


def detect_figures(pptx_path: Path | None, texts: list[str]) -> list[bool]:
    """每页有没有内容图，与 `texts` 对齐。没有 pptx、读不了、页数对不上，都返回全 False（照旧只看字数）。"""
    stats = figure_stats(pptx_path) if pptx_path else []
    if len(stats) != len(texts):
        return [False] * len(texts)
    return [has_figure(st, t) for st, t in zip(stats, texts)]


#: 记着"这个中间目录里的 pptx 与渲染图是哪份课件的"，以及渲染是否完整做完
RENDER_SOURCE_FILE = "render-source.json"

_FINGERPRINT_KEYS = ("path", "size", "mtime")


def _same_source(cached: dict, current: dict) -> bool:
    """标记文件里记的课件就是现在这份。路径按「同一个文件」比：数据目录搬过家，
    记下的还是老位置，逐字比会把渲染图全清掉重渲（没有渲染引擎的电脑上就再也出不了图）。"""
    return (paths.same_file(cached.get("path"), current["path"])
            and all(cached.get(k) == current[k] for k in _FINGERPRINT_KEYS if k != "path"))


def _source_fingerprint(ppt_path: Path) -> dict:
    p = Path(ppt_path)
    st = p.stat()
    return {"path": str(p.resolve()), "size": st.st_size, "mtime": round(st.st_mtime, 3)}


def _read_marker(work_dir: Path) -> dict | None:
    import json

    try:
        data = json.loads((Path(work_dir) / RENDER_SOURCE_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _write_marker(work_dir: Path, data: dict) -> None:
    import json

    Path(work_dir).mkdir(parents=True, exist_ok=True)
    (Path(work_dir) / RENDER_SOURCE_FILE).write_text(
        json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")


def reset_if_source_changed(ppt_path: Path, work_dir: Path) -> bool:
    """中间目录里的转换结果与渲染图不是这份课件的 → 清掉重做。返回是否清过东西。

    `convert_ppt_to_pptx` 与 `render_slides_png` 都是"目录里有就复用"，不看来源。
    两份不同的课件落到同一个中间目录（都当第 1 章跑时就是 `.work/ch1`），
    后跑的那份会拿到前一份的图，页数也跟着错。这里用「路径 + 大小 + 修改时间」认课件，
    与逐页缓存 `state.json` 用的是同一种指纹。

    没有标记文件的旧目录：有渲染图就当作来源不明，同样清掉——重渲一章只要十来秒，
    比拿错图便宜得多。
    """
    current = _source_fingerprint(ppt_path)
    work_dir = Path(work_dir)
    cached = _read_marker(work_dir)
    if cached and _same_source(cached, current):
        return False

    had_products = any((work_dir / name).exists() for name in _PRODUCT_DIRS)
    for name in _PRODUCT_DIRS:
        shutil.rmtree(work_dir / name, ignore_errors=True)
    _write_marker(work_dir, current)
    return had_products


#: 跟着课件走的中间产物（换了课件就整个清掉）。`pdf/` 是 LibreOffice 路线的中间件
_PRODUCT_DIRS = ("png", "pptx", "pdf")


def cached_render(work_dir: Path) -> list[Path]:
    """上次**完整渲染完**留下的图；不完整或没渲染过就返回空列表。

    标记文件里的 `slides` 只在整份课件导出成功后才写。渲染到一半被关掉的目录
    没有这个数（或与文件数对不上），不能当成渲染好了——否则课件会永远少几页。
    """
    marker = _read_marker(work_dir) or {}
    pngs = sorted((Path(work_dir) / "png").glob("Slide*.png"))
    return pngs if pngs and marker.get("slides") == len(pngs) else []


def rendered_by(work_dir: Path) -> str | None:
    """这个中间目录里的渲染图是哪个引擎出的。没加这个字段之前的目录都是 PowerPoint 出的。"""
    marker = _read_marker(work_dir) or {}
    if not marker.get("slides"):
        return None
    return marker.get("renderer") or "powerpoint"


def convert_and_render(
    ppt_path: Path,
    work_dir: Path,
    width: int = RENDER_WIDTH,
    height: int = RENDER_HEIGHT,
    renderer: str | None = None,
) -> tuple[list[Path], list[str]]:
    """「转 pptx + 抽文字 + 导 PNG」。返回 (png 路径列表, 每页文字列表)。

    `renderer`：auto（默认，见 `renderer_candidates`）/ powerpoint / wps / libreoffice；
    不给就看环境变量 `LECTIO_RENDERER`。

    **缓存齐全时完全不启动渲染引擎。** 以前不管有没有活要干，都先起一个
    PowerPoint 再关掉：实测一份 18 页的课件，渲染图全在缓存里，重跑仍然要 12 秒，
    桌面上还会闪一下 Office 窗口。明确指定了引擎、而缓存是另一个引擎出的，才重渲
    （拿来对比两个引擎的效果时，不能看到的还是旧图）。

    已经是 `.pptx` 的课件不用另存：`python-pptx` 能直接读，省一次转换。
    PowerPoint / WPS 超过 `com_timeout(页数)` 秒没做完就杀掉本次拉起的进程、换下一个引擎（见「COM 超时」）。
    渲不出来抛 `RenderError`（消息可以直接给人看）。
    """
    ppt_path = Path(ppt_path)
    work_dir = Path(work_dir)
    reset_if_source_changed(ppt_path, work_dir)

    # PDF 课件直通路径：使用内置 pypdfium2 + Pillow 渲染与抽取文字层，无需 Office / WPS / LibreOffice
    if ppt_path.suffix.lower() == ".pdf":
        if not has_pypdfium2() or not has_pillow():
            raise RenderError("导入 PDF 课件需要 pypdfium2 和 Pillow")
        pngs = cached_render(work_dir)
        fresh_pdf = False
        if not pngs:
            shutil.rmtree(work_dir / "png", ignore_errors=True)
            pngs = render_pdf_pages(ppt_path, work_dir / "png", width, height)
            fresh_pdf = True
        texts = extract_text_via_pdf(ppt_path)
        if fresh_pdf:
            _write_marker(work_dir, {**_source_fingerprint(ppt_path), "slides": len(pngs), "renderer": "pdfium"})
        return pngs, texts

    want = requested_renderer(renderer)
    previous = rendered_by(work_dir)
    if want != "auto" and previous not in (None, want):
        shutil.rmtree(work_dir / "png", ignore_errors=True)

    is_pptx = ppt_path.suffix.lower() == ".pptx"
    converted = work_dir / "pptx" / (ppt_path.stem + ".pptx")
    pptx: Path | None = ppt_path if is_pptx else (converted if converted.exists() else None)
    pngs = cached_render(work_dir)
    fresh = False
    # 能读的文字层先读（.pptx 本身、上次转好的 pptx，或老式 OLE2 .ppt 直接解析）：
    # ① 页数用来定 PowerPoint / WPS 的超时（不再盲等 360 秒）；② LibreOffice 转不出 pptx 时也保住完整文字层
    texts: list[str] | None = extract_text_via_pptx(pptx) if pptx else None
    if texts is None and ppt_path.suffix.lower() == ".ppt" and is_ole_ppt(ppt_path):
        try:
            texts = extract_text_via_ole_ppt(ppt_path)
        except Exception:
            texts = None

    if (pptx is None and texts is None) or not pngs:
        try:
            candidates = renderer_candidates(want)
        except RenderError:
            if pngs:            # 只是缺文字层、又没有引擎可转：图照用，文字层为空
                candidates = []
            else:
                raise
        timeout = com_timeout(len(texts) if texts else None)
        errors: list[str] = []
        for name in candidates:
            if not pngs:
                # 上次渲染到一半留下的图不能复用（两个引擎见到有图都会当成做完了）
                shutil.rmtree(work_dir / "png", ignore_errors=True)
            label = RENDERER_LABELS[name]
            try:
                pptx, got = _run_engine(name, timeout, ppt_path, work_dir, width, height, pptx, pngs)
            except Exception as e:      # noqa: BLE001 — 换下一个引擎；全失败时一起报
                print(f"  ! {label} 渲染失败：{e}", file=sys.stderr)
                errors.append(f"{label}：{e}")
                continue
            if not pngs and got:
                pngs, fresh, previous = got, True, name
            if pngs:
                break
            errors.append(f"{label}：没有导出任何页面")
        if not pngs:
            shutil.rmtree(work_dir / "png", ignore_errors=True)
            # PowerPoint 探测得到却没跑通，多半是没激活或订阅过期（只能看、不能另存），说一句
            hint = f"\n  {OFFICE_INACTIVE_HINT}" if "powerpoint" in candidates else ""
            raise RenderError("课件渲染失败：\n  " + "\n  ".join(errors or ["没有可用的渲染引擎"]) + hint)

    if not texts and pptx:
        texts = extract_text_via_pptx(pptx)
    elif texts is None:
        texts = []

    if fresh:
        # 图与文字层是按下标配对的（`io.slides_from_ppt`），页数不一致就会整体错位。
        # 宁可停下来，也不拿错位的结果去生成讲义。
        if texts and len(texts) != len(pngs):
            shutil.rmtree(work_dir / "png", ignore_errors=True)
            raise RenderError(
                f"{RENDERER_LABELS[previous]} 导出了 {len(pngs)} 页图片，课件却有 {len(texts)} 张幻灯片，"
                "图和文字对不上，已停止。可换一个渲染引擎再试（--renderer / "
                f"{RENDERER_ENV}）。")
        _write_marker(work_dir, {**_source_fingerprint(ppt_path), "slides": len(pngs),
                                 "renderer": previous})
    return pngs, texts


# ---------------------------------------------------------------- 文本预检
#
# 预检（`--dry-run`）以前和生成走同一条 `convert_and_render`：先把每页渲染成图再抽文字。
# 于是一个只想看看文字层的预检也要拉起 PowerPoint，弹个对话框就卡住，没装 Office 的电脑上还跑不了。
# 现在 `.pptx`（python-pptx）和老式 OLE2 `.ppt`（纯 Python 二进制解析）的预检都只读页数和每页文字，
# 完全不启动任何 Office / WPS / LibreOffice、不渲染图片，渲染推迟到真正生成时（生成走 `convert_and_render`，带超时）。
#
# 代价（有意的）：以前「预检渲染好的图，生成时直接复用」，现在预检不出图，第一次生成要自己渲染。
# 预检的页面也就没有渲染图（`pages.json` 里 image 为空），除非中间目录里已经有这份课件完整的渲染图。

def text_only_supported(ppt_path: Path) -> bool:
    """预检能不能只读文字：`.pptx`（装了 python-pptx）、合法的 OLE2 二进制 `.ppt`，或 `.pdf`（装了 pypdfium2）。"""
    p = Path(ppt_path)
    suffix = p.suffix.lower()
    if suffix == ".pptx":
        return has_python_pptx()
    if suffix == ".ppt":
        return is_ole_ppt(p)
    if suffix == ".pdf":
        return has_pypdfium2()
    return False


def _cached_render_of(ppt_path: Path, work_dir: Path) -> list[Path]:
    """中间目录里**这份课件**完整的渲染图；来源对不上或不完整就是空列表。只读，不清理任何东西。"""
    marker = _read_marker(work_dir)
    if not marker or not _same_source(marker, _source_fingerprint(ppt_path)):
        return []
    return cached_render(work_dir)


def read_for_preflight(ppt_path: Path, work_dir: Path,
                       renderer: str | None = None) -> tuple[list[Path], list[str]]:
    """文本预检读课件，返回 (渲染图, 每页文字)，形状与 `convert_and_render` 相同。

    `.pptx` 与合法 OLE2 `.ppt`：只抽取文字，完全不启动 PowerPoint / WPS / LibreOffice、不渲染。
    渲染图只在中间目录里已经有这份课件完整的一套、页数也对得上时才带上
    （以前生成过的课，预检后页面预览不倒退），否则是空列表。
    其余（非 OLE2 的 `.ppt`、没装 python-pptx）：照旧 `convert_and_render`。
    """
    p = Path(ppt_path)
    if not text_only_supported(p):
        return convert_and_render(p, work_dir, renderer=renderer)
    suffix = p.suffix.lower()
    if suffix == ".ppt":
        texts = extract_text_via_ole_ppt(p)
    elif suffix == ".pdf":
        texts = extract_text_via_pdf(p)
    else:
        texts = extract_text_via_pptx(p)
    pngs = _cached_render_of(p, work_dir)
    return (pngs if len(pngs) == len(texts) else []), texts
