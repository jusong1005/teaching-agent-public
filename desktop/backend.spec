# -*- mode: python -*-
# PyInstaller 配方：把本机服务（Flask）和生成用的 CLI 打成一个目录版 exe，随桌面壳装进安装包。
# 用 build_backend.py 跑（它会先建好专用的虚拟环境），别直接在开发环境里调 pyinstaller：
# 开发环境里装的测试、调试工具会被一起打进去。
#
# 为什么是目录版（onedir）：单文件版每次启动都要把一百多 MB（大头是 ffmpeg）解压到临时目录，
# 本机服务冷启动要多等好几秒，任务中心每起一个生成任务还要再解压一遍。目录版装好就能直接跑。
#
# 产物：.build/dist/lectio-backend/
#     lectio-backend.exe           入口是 backend/sidecar.py：`serve` 起本机服务，`cli` 跑生成任务
#     _internal/                   Python 运行时与依赖；提示词在 lectio/prompt_files，
#                                  发音表在 assets/，ffmpeg 在 imageio_ffmpeg/binaries/

from pathlib import Path
import sys

from PyInstaller.utils.hooks import collect_data_files, collect_submodules

CODE = Path(SPECPATH).resolve().parent  # 代码/
BACKEND = CODE / "backend"
SRC = BACKEND / "src"
NAME = "lectio-backend"

datas = [
    # 提示词正文：prompts.py 按自己的位置找 prompt_files/，所以放在包目录里
    (str(SRC / "lectio" / "prompt_files"), "lectio/prompt_files"),
    # 发音替换表：paths.ASSETS_DIR 在安装版里指向 _internal/assets/
    (str(CODE / "assets" / "pronunciation.json"), "assets"),
    # 学习通题库参考模板
    (str(CODE / "assets" / "xuexitong" / "题库导入模板-学习通.xlsx"), "assets/xuexitong"),
]
# 视频合成用的 ffmpeg 静态二进制（imageio-ffmpeg 自带，约 100 MB）
datas += collect_data_files("imageio_ffmpeg", subdir="binaries")
# python-pptx 抽文字层要用它自带的模板
datas += collect_data_files("pptx")
# edge-tts 连微软语音服务走 HTTPS，证书包在 certifi 里
datas += collect_data_files("certifi")

hiddenimports = [
    # 流水线的模块有的是函数里按需导入的，整包收进来最稳
    *collect_submodules("lectio"),
    # macOS 打包版独立 OpenSSL 无默认证书路径，lectio.ensure_ssl_certs() 需用 certifi 注入根证书
    "certifi",
]
if sys.platform == "win32":
    # PowerPoint / WPS 渲染走 Windows COM
    hiddenimports += [
        "win32com.client",
        "pythoncom",
        "pywintypes",
        "win32timezone",
    ]

_ICON = (
    str(CODE / "desktop" / "src-tauri" / "icons" / "icon.icns")
    if sys.platform == "darwin"
    else str(CODE / "desktop" / "src-tauri" / "icons" / "icon.ico")
    if sys.platform == "win32"
    else None
)

a = Analysis(
    [str(BACKEND / "sidecar.py")],
    # backend/：server.py、jobs.py、cli.py 是顶层模块；src/：lectio 包
    pathex=[str(BACKEND), str(SRC)],
    datas=datas,
    hiddenimports=hiddenimports,
    excludes=["tkinter"],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    # 开 UTF-8 模式。打包版不读 PYTHONUTF8、PYTHONIOENCODING 这些环境变量（壳设了也不生效），
    # 不开就按系统代码页（中文 Windows 是 GBK）往日志里写：数据目录路径里有 GBK 编不了的字符（比如 ✅），
    # 本机服务启动时一打印路径就抛 UnicodeEncodeError 退出（2026-11-16 实测）。开发时壳给的 PYTHONUTF8=1 生效，
    # 开了以后两边一致。写法和 `python -X utf8=1` 一样：写成 `X utf8_mode=1` 的话 bootloader 不认、也不报错
    [("X utf8=1", None, "OPTION")],
    exclude_binaries=True,
    name=NAME,
    icon=_ICON,
    # 控制台程序：壳起它时用 CREATE_NO_WINDOW，不会弹窗；日志照常写进壳给的文件。
    # 出问题时也能直接在终端里跑 `lectio-backend.exe serve` 看输出
    console=True,
    upx=False,
)
coll = COLLECT(exe, a.binaries, a.datas, name=NAME, upx=False)
