"""音频 + 幻灯片 → 授课视频。

做法（调研了 6 个开源项目，它们**唯一一致**的方案）
---------------------------------------------------
    每页：幻灯片图片 + 该页音频 → 一个视频片段（时长 = 音频时长）
    最后：把 N 个片段首尾相连 → 完整视频

**为什么不能「先拼一条总音轨、再反推每张图显示多久」**：
那样误差会累积（第 30 页可能偏几秒）。而逐页做片段时，
每个片段的时长**天然等于**该页音频的时长，不存在「算」的过程，
也就没有误差来源；最后拼接只是把已经对齐的片段连起来。

关键参数（`-t` 是同步的核心）
-----------------------------
    ffmpeg -y -framerate 5 -i page_001.png -i page_001.mp3 \
      -vf "scale=…,format=yuv420p,loop=loop=254:size=1,setpts=N/5/TB,subtitles=…" \
      -c:v libx264 -preset veryfast -tune stillimage -c:a aac -b:a 192k \
      -pix_fmt yuv420p -t 51.050 clip_001.mp4

| 参数 | 作用 |
| --- | --- |
| `loop=loop=254:size=1` | 把解码一次的静态图重复成 255 帧（不超过音频的整帧数；`-loop 1` 会每帧重新解码 PNG） |
| 帧率 5 | 课件是静态图，5 帧/秒足够；以前 25 帧时读图、烧字幕、编码的量都是 5 倍 |
| `-t 时长` | **按该页音频时长截断** —— 音画对齐全靠它（`-shortest` 不可靠，见 `clip_command`） |
| `-tune stillimage` | x264 针对静态图的优化，压缩率更高 |
| `-pix_fmt yuv420p` | 播放器兼容性（浏览器也认） |
| `-c copy`（拼接时） | 不重新编码，快且无损；**要求所有片段编码参数完全一致** |

各页片段互不依赖，`render_video` 同时编几页（默认 `min(4, CPU 数)` 路），
拼接顺序仍按页码。

ffmpeg 从哪来
-------------
本机没装系统级 ffmpeg。按优先级找：环境变量 `FFMPEG_BINARY` → PATH →
`imageio-ffmpeg` 自带的静态二进制（`pip install imageio-ffmpeg`）。
桌面端本来就该把 ffmpeg 打进包里，不该让教师自己去装。
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Sequence

from . import knowledge, pacing, subtitle

# ---------------------------------------------------------------- 参数

#: 帧率。课件是静态图，只有换页、烧进去的字幕换句时画面才变，5 帧足够：
#: 字幕换句最多晚 0.2 秒出现，看不出来。以前是 25，84 分钟一章要处理 12.6 万帧，
#: 改成 5 只剩 2.5 万帧，读图、缩放、烧字幕、编码的量都降到 1/5。
#:
#: **改这个默认值会让已有的片段缓存全部失效**：`clip_hash` 把 fps 算进了指纹，
#: 升级后第一次合成会把每页片段重编一遍，之后照常复用。这个代价是有意接受的
#: （同一次升级里编码参数也变了，见 `DEFAULT_PRESET`，旧片段本来就不能和新片段拼在一起）。
#: 帧率。静态 PPT 课件 2 帧/秒（每 0.5 秒 1 帧，字幕换句误差 ≤ 0.25s 完全无感），
#: 相比 5 帧直接减掉 60% 像素缩放/字幕烧录/x264 编码开销，实测 8 路并发编码快约 2 倍且体积略小。
DEFAULT_FPS = 2

#: 单个 libx264 ffmpeg 进程线程上限：批量多章并发 × 每章多路 ffmpeg 时防止默认满核线程互相争抢 CPU/L3 缓存。
DEFAULT_FFMPEG_THREADS = 2

#: 视频编码连续多少页无一成功即触发熔断停止，避免 ffmpeg/磁盘异常时空跑几十页。
FAST_FAIL_CONSECUTIVE = 5

#: AAC 音频码率。
DEFAULT_AUDIO_BITRATE = "192k"

#: x264 质量（越小越清晰越大）。23 是默认值，18~28 都合理。
DEFAULT_CRF = 23

#: x264 速度档。以前没写，等于 `medium`。配合 `-tune stillimage`，同一页 120 秒、5 帧实测：
#: medium 3.3s/3951 KB，faster 3.4s/3797 KB，**veryfast 2.8s/3686 KB**，
#: superfast 2.9s/4023 KB，ultrafast 2.5s/5656 KB。veryfast 体积最小，
#: CPU 时间是 medium 的七成（21.8s 对 31.2s）；更快的档位省一点时间，体积涨 9%~53%。
DEFAULT_PRESET = "veryfast"

#: 视频编码器
#:
#: - `libx264`（默认）：CPU 编码，结果在哪台机器上都一样；
#: - `auto`：`ffmpeg -encoders` 里有 GPU 编码器（NVENC → QSV → AMF 的顺序）
#:   **并且试编一帧成功**才用，否则退回 x264；
#: - 也可以直接点名 `h264_nvenc` / `h264_qsv` / `h264_amf`（或简写 nvenc / qsv / amf），
#:   点名的那个试编不过同样退回 x264。
#:
#: 换编码器会让片段缓存失效（指纹里有编码参数），因为拼接用 `-c copy`，
#: 不同编码器出的片段不能拼在同一个成片里。
ENCODER_X264 = "libx264"
ENCODER_AUTO = "auto"
GPU_ENCODERS = ("h264_nvenc", "h264_qsv", "h264_amf")
ENCODER_CHOICES = (ENCODER_X264, ENCODER_AUTO, "nvenc", "qsv", "amf")
DEFAULT_VIDEO_ENCODER = ENCODER_X264

#: 同时编码几页。每个 ffmpeg 自己也多线程，再多开收益很小，内存和磁盘反而吃紧
MAX_WORKERS = 4


def default_workers() -> int:
    """同时编码的片段数：`min(4, CPU 数)`，至少 1。"""
    return max(1, min(MAX_WORKERS, os.cpu_count() or 1))

#: 烧字幕的默认样式（libass 的 `force_style`）。
#:
#: **默认样式必须改**。实测 libass 的默认表现是：白字 + 细黑描边、
#: 贴在画面最下沿。我们的课件底部有一条深蓝色装饰条，白字压上去几乎看不清，
#: 而且下沿还被切掉一截。
#:
#: 这一组参数（白字 + 半透明黑底衬 + 抬高 40）实测可读性最好：
#: `BorderStyle=3` 是「不透明底框」，框的颜色取 `OutlineColour`，
#: `&H80000000` 里的 `80` 是透明度（半透明，不挡幻灯片）。
_DEFAULT_SUB_FONT = "PingFang SC" if sys.platform == "darwin" else "Microsoft YaHei"

DEFAULT_SUBTITLE_STYLE = (
    f"FontName={_DEFAULT_SUB_FONT},FontSize=16,"
    "BorderStyle=3,Outline=2,Shadow=0,"
    "OutlineColour=&H80000000,PrimaryColour=&H00FFFFFF,MarginV=24"
)

#: 传给 `--subtitle-style` 表示「用 libass 默认样式，不加底衬」
SUBTITLE_STYLE_NONE = "none"

#: 字幕模式
#:
#: **默认 `both`**，不是 `soft`。原因：
#:
#: 软字幕（`mov_text` 轨）看着优雅 —— 可开关、文字可提取、不挡画面 ——
#: 但**很多播放环境根本不认它**：学习通、微信内置播放器、不少手机播放器
#: 会直接忽略这条轨。教师传上去，学生那边一条字幕都看不到，
#: 「带字幕的 MP4」这个验收标准就等于没达成。
#: 计划书 8.4 第 2 点写的就是「硬字幕版本（兼容学习通等平台）」。
#:
#: 曾经担心烧字幕太贵，实测**只多花 12%**（编 60 秒画面：7.33s → 8.18s；
#: 84 分钟成片约 616s → 687s）。降到 5 帧、并行编码之后再测，84 分钟成片
#: 烧不烧字幕是 60s 对 55s，约 9%。而且正常流程里这次编码本来就躲不掉
#: （讲稿一改，片段就要重编），所以这点开销基本是白送的。
#:
#: `both` = 烧进画面（保证看得见）+ 另挂一条软字幕（能关、能提取）+ 外挂 .srt/.vtt。
SUBTITLE_NONE = "none"      # 不加字幕
SUBTITLE_SOFT = "soft"      # 只封装成可开关的软字幕（不重新编码，最快）
SUBTITLE_BURN = "burn"      # 只烧进画面
SUBTITLE_BOTH = "both"      # 既烧又挂软字幕（默认）
SUBTITLE_MODES = (SUBTITLE_NONE, SUBTITLE_SOFT, SUBTITLE_BURN, SUBTITLE_BOTH)

#: 拼接清单文件名
CONCAT_LIST = "concat.txt"


# ---------------------------------------------------------------- 找 ffmpeg

def find_ffmpeg() -> str | None:
    """找一个能用的 ffmpeg，找不到返回 None。

    顺序：环境变量 → PATH → imageio-ffmpeg 自带的静态二进制。
    最后那条是给桌面端用的：用户不该为了这个去装系统级工具。
    """
    env = os.environ.get("FFMPEG_BINARY")
    if env and Path(env).is_file():
        return env

    found = shutil.which("ffmpeg")
    if found:
        return found

    try:
        import imageio_ffmpeg
        exe = imageio_ffmpeg.get_ffmpeg_exe()
        if exe and Path(exe).exists():
            return exe
    except Exception:
        pass
    return None


def describe_ffmpeg() -> str:
    """给 CLI 打印用的一句话。"""
    exe = find_ffmpeg()
    if not exe:
        return ("没找到 ffmpeg。装一个：pip install imageio-ffmpeg"
                "（自带静态二进制，不需要管理员权限）")
    if "imageio_ffmpeg" in exe:
        return f"ffmpeg：imageio-ffmpeg 自带（{Path(exe).name}）"
    return f"ffmpeg：{exe}"


# ---------------------------------------------------------------- 命令组装

def video_codec_args(encoder: str = ENCODER_X264, crf: int = DEFAULT_CRF,
                     preset: str = DEFAULT_PRESET) -> list[str]:
    """视频编码器和质量参数（纯函数）。

    GPU 编码器的质量参数各叫各的名字，数值都沿用 `crf`，大致同一档清晰度。
    QSV 只收 `nv12`，其余都用 `yuv420p`（两者都是 4:2:0，播放器一样认）。
    """
    q = str(crf)
    if encoder == "h264_nvenc":
        return ["-c:v", "h264_nvenc", "-preset", "p4", "-rc", "vbr", "-cq", q,
                "-b:v", "0", "-pix_fmt", "yuv420p"]
    if encoder == "h264_qsv":
        return ["-c:v", "h264_qsv", "-preset", "veryfast", "-global_quality", q,
                "-pix_fmt", "nv12"]
    if encoder == "h264_amf":
        return ["-c:v", "h264_amf", "-quality", "speed", "-rc", "cqp",
                "-qp_i", q, "-qp_p", q, "-pix_fmt", "yuv420p"]
    return ["-c:v", "libx264", "-preset", preset, "-tune", "stillimage", "-crf", q,
            "-pix_fmt", "yuv420p"]


def _pix_fmt(codec_args: Sequence[str]) -> str:
    """编码参数里的 `-pix_fmt`，没写就是 yuv420p。"""
    if "-pix_fmt" in codec_args:
        return codec_args[list(codec_args).index("-pix_fmt") + 1]
    return "yuv420p"


def encoder_signature(encoder: str = ENCODER_X264, crf: int = DEFAULT_CRF,
                      preset: str = DEFAULT_PRESET) -> str:
    """写进片段指纹的编码参数串：参数一变，旧片段就不能再和新片段拼。"""
    return " ".join(video_codec_args(encoder, crf, preset))


def clip_command(
    ffmpeg: str,
    image: str | Path,
    audio: str | Path,
    out: str | Path,
    fps: int = DEFAULT_FPS,
    audio_bitrate: str = DEFAULT_AUDIO_BITRATE,
    crf: int = DEFAULT_CRF,
    duration: float | None = None,
    subtitle: str | Path | None = None,
    subtitle_style: str = DEFAULT_SUBTITLE_STYLE,
    encoder: str = ENCODER_X264,
    preset: str = DEFAULT_PRESET,
    threads: int | None = DEFAULT_FFMPEG_THREADS,
) -> list[str]:
    """组装「单页片段」的 ffmpeg 命令（纯函数，方便单测）。

    `-vf scale=trunc(iw/2)*2:trunc(ih/2)*2` 是为了 yuv420p 要求宽高为偶数；
    我们的渲染图是 1920×1440（偶数），所以它实际是个空操作，留着防别的尺寸。

    `subtitle` 传单页 SRT 的路径就**把字幕烧进画面**（硬字幕）。
    注意用**页内相对时间**的那份 `page_NNN.srt`：片段自己的时间轴从 0 开始。

    **`-t duration` 不能省**。调研过的项目都靠 `-shortest`，
    但实测 ffmpeg 9.0.2 上它**不可靠**：`-loop 1` 的静态图输入是无限的，
    `-shortest` 本该在音频结束处收尾，实际每页多出约 2.7 秒 ——
    28 页累计多出 75 秒，每页讲完还会多停 2.7 秒静止画面。
    我们已经知道每页音频的精确时长，直接 `-t` 硬截，不依赖 ffmpeg 的推断。

    **有 `-t` 时不再加 `-shortest`，画面由 `loop` 的循环次数限到 `floor(时长 × fps)` 帧**。
    画面只能按整帧结束，5 帧/秒时和音频结尾最多差 0.2 秒，两个方向都出过问题：

    - 画面早结束 + `-shortest`：声音尾巴被跟着截掉（实测每页最多少 0.10 秒）；
    - 画面晚结束（只有 `-t`）：concat 按片段里最长的那条流排下一页的起点，
      每页往后挪一点，84 分钟累计 1.2 秒，按音频时长累加出来的软字幕就对不上了；
    - 用 `-frames:v` 限帧数也不行：画面到数后 ffmpeg 把整个输出收掉，声音照样被截。

    所以在滤镜里就只产出这么多帧，画面流自己结束、**不长于**音频，声音照 `-t` 截满。
    画面差的那不到一帧，拼接时由这一页最后一帧多停一会儿补上。
    不知道时长时无限循环、靠 `-shortest` 收尾。

    **图片只解码一次**。以前用 `-loop 1 -i 图片`，ffmpeg 每一帧都重新读、重新解一遍 PNG，
    再缩放、转色彩格式。现在图片只读一帧，缩放、转成编码器要的像素格式之后，
    用 `loop` 滤镜重复这一帧，`setpts` 按帧率排时间戳；字幕滤镜放在循环之后，
    每帧照常烧。同一页 120 秒实测：CPU 时间 21.8s → 12.9s，编出的文件大小相同。
    `-framerate fps` 给这唯一一帧定时长。
    """
    pix_fmt = _pix_fmt(video_codec_args(encoder, crf, preset))
    # 循环次数 = 总帧数 - 1。不知道时长就无限循环，靠 -shortest 收尾
    repeat = -1
    if duration and duration > 0:
        repeat = max(1, math.floor(duration * fps + 1e-6)) - 1
    filters = ["scale=trunc(iw/2)*2:trunc(ih/2)*2", f"format={pix_fmt}",
               f"loop=loop={repeat}:size=1", f"setpts=N/{fps}/TB"]
    if subtitle:
        filters.append(subtitle_filter(subtitle, subtitle_style))
    cmd = [
        ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
        "-framerate", str(fps), "-i", str(image),
        "-i", str(audio),
        "-vf", ",".join(filters),
        *video_codec_args(encoder, crf, preset),
        "-r", str(fps),
        "-c:a", "aac", "-b:a", audio_bitrate, "-ar", "44100", "-ac", "2",
    ]
    if encoder == ENCODER_X264 and threads and threads > 0:
        cmd += ["-threads", str(int(threads))]
    if duration and duration > 0:
        cmd += ["-t", f"{duration:.3f}"]
    else:
        cmd += ["-shortest"]
    cmd += ["-movflags", "+faststart", str(out)]
    return cmd


def concat_command(ffmpeg: str, list_file: str | Path, out: str | Path) -> list[str]:
    """组装「拼接」命令（纯函数）。

    `-c copy` 不重新编码，所以**所有片段的编码参数必须完全一致** ——
    我们所有片段都用同一个 `clip_command` 生成，天然一致。
    """
    return [
        ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
        "-f", "concat", "-safe", "0", "-i", str(list_file),
        "-c", "copy",
        "-movflags", "+faststart",
        str(out),
    ]


def subtitle_filter(srt_path: str | Path,
                    style: str = DEFAULT_SUBTITLE_STYLE) -> str:
    """`-vf` 里烧字幕用的滤镜串（libass）。

    **路径转义是必须的**：滤镜参数里 `:` 分隔选项、`\\` 是转义符，
    Windows 的 `C:\\a\\b.srt` 直接塞进去会被解析成乱码。
    正确写法是 `subtitles=filename='C\\:/a/b.srt'` —— 冒号前加反斜杠，
    路径用正斜杠。

    `style` 传 `none` 就用 libass 默认样式（实测在深色底上几乎看不清）。
    """
    p = (
        str(Path(srt_path).resolve())
        .replace("\\", "/")
        .replace(":", r"\:")
        .replace("'", r"\'")
    )
    out = f"subtitles=filename='{p}'"
    if style and style.lower() != SUBTITLE_STYLE_NONE:
        # force_style 里的逗号靠单引号保护，同时剥除单引号与换行防止注入滤镜参数
        safe_style = style.replace("'", "").replace("\r", "").replace("\n", "")
        out += f":force_style='{safe_style}'"
    return out


def mux_subtitle_command(ffmpeg: str, video: str | Path, srt: str | Path,
                         out: str | Path) -> list[str]:
    """把外挂字幕**封装**进 MP4（软字幕）。

    不重新编码（`-c copy` + `-c:s mov_text`），几秒钟就能完成，
    而且播放器里可以开关字幕。想要「一定看得见」就改用烧字幕。
    """
    return [
        ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
        "-i", str(video), "-i", str(srt),
        "-map", "0", "-map", "1",
        "-c", "copy", "-c:s", "mov_text",
        "-metadata:s:s:0", "language=chi",
        "-movflags", "+faststart",
        str(out),
    ]


def cut_command(ffmpeg: str, video: str | Path, start: float, duration: float,
                out: str | Path) -> list[str]:
    """从成片里切出某一段（**流拷贝，不重新编码**），只要画面和声音。

    两个要点：

    - **`-ss` 放在 `-i` 前面**（输入定位）。配合 `-c copy` 会从目标时间点
      之前最近的关键帧开始切 —— 而我们每一页正好是一个关键帧：
      每页片段都是独立编码的，首帧必是 IDR，拼接时首尾相接。
      所以按页码累计时长切出来的边界是**精确的**，不用重新编码。
    - **只 map 画面和声音，不要原来的字幕轨**。`mov_text` 的时间戳是绝对的，
      切完之后会错位；调用方应该另外挂该页自己的字幕（页内相对时间）。
    """
    return [
        ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
        "-ss", f"{max(0.0, start):.3f}",
        "-i", str(video),
        "-t", f"{max(0.0, duration):.3f}",
        "-map", "0:v:0", "-map", "0:a:0",
        "-c", "copy",
        "-avoid_negative_ts", "make_zero",
        "-movflags", "+faststart",
        str(out),
    ]


def write_concat_list(pairs: Sequence[tuple[str | Path, str | Path]],
                      path: str | Path) -> Path:
    """写 ffmpeg 的 concat 清单。

    路径要转成**正斜杠**：ffmpeg 的 concat demuxer 在 Windows 上
    会把反斜杠当转义符，`C:\\a\\b.mp4` 会解析失败。
    """
    lines = []
    for clip, _ in pairs:
        p = str(Path(clip).resolve()).replace("\\", "/").replace("\r", "").replace("\n", "")
        p = p.replace("'", r"'\''")
        lines.append(f"file '{p}'")
    target = Path(path)
    target.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return target


# ---------------------------------------------------------------- 单页导出

@dataclass
class PageExport:
    """一页讲解片段的导出账。"""

    page: int = 0
    path: str = ""
    seconds: float = 0.0
    size_bytes: int = 0
    source: str = ""            # clip=复用逐页片段 / cut=从成片切
    subtitle: str = ""
    error: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {"page": self.page, "path": self.path,
                "seconds": round(self.seconds, 2),
                "size_bytes": self.size_bytes, "source": self.source,
                "subtitle": self.subtitle, "error": self.error}


def export_page_clip(
    page: int,
    start: float,
    seconds: float,
    target: str | Path,
    video: str | Path | None = None,
    clip: str | Path | None = None,
    srt: str | Path | None = None,
    runner: Runner | None = None,
) -> PageExport:
    """导出单页讲解片段，**不重新编码**。

    视频源按优先级：

    1. `clips/clip_NNN.mp4` —— 就是拼成片用的那个片段，已经烧好字幕，
       直接拿来用（或再挂一条软字幕）；
    2. 从成片里按时间轴 `-c copy` 切一段（片段被删了也能救）。

    字幕挂的是**该页自己的** `subtitle/page_NNN.srt`（页内相对时间），
    所以时间天然对得上 —— 不能直接沿用成片那条字幕轨，它的时间戳是绝对的，
    切完会错位。
    """
    run = runner or subprocess_runner
    ffmpeg = find_ffmpeg()
    if not ffmpeg:
        raise RuntimeError(
            "没找到 ffmpeg。装一个：pip install imageio-ffmpeg"
            "（自带静态二进制，不需要管理员权限）")

    out = Path(target)
    out.parent.mkdir(parents=True, exist_ok=True)
    got = PageExport(page=page, seconds=seconds, path=str(out))

    has_subs = bool(srt and Path(srt).exists() and Path(srt).stat().st_size > 0)
    if has_subs:
        got.subtitle = str(srt)

    src: Path | None = None
    if clip and Path(clip).exists() and Path(clip).stat().st_size > 0:
        src = Path(clip)
        got.source = "clip"
    elif video and Path(video).exists():
        src = None
        got.source = "cut"
    else:
        got.error = "既没有逐页片段也没有成片，做不出来"
        return got

    if src is not None:
        if not has_subs:
            shutil.copyfile(src, out)
            got.size_bytes = out.stat().st_size
            return got
        code, _, err = run(mux_subtitle_command(ffmpeg, src, srt, out))
    else:
        tmp = out.with_suffix(".cut.mp4")
        try:
            code, _, err = run(cut_command(ffmpeg, video, start, seconds, tmp))
            if code != 0 or not tmp.exists():
                got.error = (err or f"切片段失败，退出码 {code}")[-300:]
                return got
            if has_subs:
                code, _, err = run(mux_subtitle_command(ffmpeg, tmp, srt, out))
            else:
                os.replace(tmp, out)
                code = 0
        finally:
            tmp.unlink(missing_ok=True)

    if code != 0 or not out.exists() or out.stat().st_size == 0:
        got.error = (err or f"导出失败，退出码 {code}")[-300:]
        return got
    got.size_bytes = out.stat().st_size
    return got


def render_clip_markdown(items: Sequence[PageExport], title: str,
                         out_dir: Path) -> str:
    """写出 `单页片段/清单.md`。"""
    ok = [i for i in items if not i.error]
    total = sum(i.seconds for i in ok)
    lines = [
        f"# {title} · 单页讲解片段",
        "",
        f"> 共 {len(ok)} 个片段，合计 **{pacing.format_time(total)}**"
        f"（整章的一小部分）。**不重新编码**，所以导出是秒级的。",
        "> 每个片段都是独立可播放的 MP4：画面里烧着字幕，"
        "同时带一条可开关的软字幕轨。",
        "",
        "| 页 | 文件 | 时长 | 大小 | 来源 | 字幕 |",
        "| ---: | --- | ---: | ---: | --- | --- |",
    ]
    for i in items:
        name = Path(i.path).name if i.path else "—"
        if i.error:
            lines.append(f"| {i.page} | ❌ {i.error[:40]} | | | | |")
            continue
        src = "复用逐页片段" if i.source == "clip" else "从成片切"
        lines.append(f"| {i.page} | `{name}` | {pacing.format_time(i.seconds)} | "
                     f"{i.size_bytes / 1048576:.1f} MB | {src} | "
                     f"{'有' if i.subtitle else '无'} |")
    lines += [
        "",
        "## 怎么做的",
        "",
        "- 视频源优先用 `clips/clip_NNN.mp4`（拼成片用的那个片段，画面里已经烧好字幕），"
        "没有才从 `video.mp4` 按时间轴切一段；",
        "- 切片段用 `-c copy`（**流拷贝**），且 `-ss` 放在 `-i` 前面 —— "
        "每一页片段都是独立编码的、首帧必是关键帧，所以切点精确到帧，不用重新编码；",
        "- 字幕挂的是该页自己的 `subtitle/page_NNN.srt`（**页内相对时间**）。"
        "不能沿用成片那条字幕轨：它的时间戳是绝对的，切完会错位。",
        "",
        f"（本目录相对 `{out_dir.name}` 而言。）",
        "",
    ]
    return "\n".join(lines)

@dataclass
class PageClip:
    """一页的片段账。"""

    page: int = 0
    image: str = ""
    audio: str = ""
    seconds: float = 0.0
    path: str = ""
    cached: bool = False
    #: 片段指纹（含烧进去的字幕），写进 index.json，下次据此判断能否复用
    hash: str = ""
    error: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "page": self.page, "image": self.image, "audio": self.audio,
            "seconds": round(self.seconds, 2), "path": self.path,
            "cached": self.cached, "error": self.error,
        }


@dataclass
class VideoReport:
    """整章视频的汇总。"""

    output: str = ""
    fps: int = DEFAULT_FPS
    clips: list[PageClip] = field(default_factory=list)
    seconds: float = 0.0            # 渲染耗时
    size_bytes: int = 0
    concat_seconds: float = 0.0
    subtitle_mode: str = SUBTITLE_NONE
    subtitle_file: str = ""
    subtitle_error: str = ""
    encoder: str = ENCODER_X264     # 实际用上的编码器（auto 探测后的结果）
    workers: int = 1                # 同时编码的片段数

    @property
    def total_seconds(self) -> float:
        return sum(c.seconds for c in self.clips)

    @property
    def cached_clips(self) -> int:
        return sum(1 for c in self.clips if c.cached)

    @property
    def failed_pages(self) -> list[int]:
        return [c.page for c in self.clips if c.error]

    def to_dict(self) -> dict[str, Any]:
        return {
            "output": self.output,
            "fps": self.fps,
            "clips": len(self.clips),
            "cached_clips": self.cached_clips,
            "failed_pages": self.failed_pages,
            "total_seconds": round(self.total_seconds, 1),
            "total_time": pacing.format_time(self.total_seconds),
            "size_bytes": self.size_bytes,
            "elapsed_seconds": round(self.seconds, 1),
            "subtitle_mode": self.subtitle_mode,
            "subtitle_file": self.subtitle_file,
            "subtitle_error": self.subtitle_error,
            "encoder": self.encoder,
            "workers": self.workers,
            "items": [c.to_dict() for c in self.clips],
        }


# ---------------------------------------------------------------- 渲染

#: 跑一条命令；返回 (returncode, stdout, stderr)。测试里替换掉。
Runner = Callable[[list[str]], "tuple[int, str, str]"]


def subprocess_runner(cmd: list[str]) -> tuple[int, str, str]:
    # 不弹黑框，并设 10 分钟超时防止畸形媒体令 ffmpeg 无限挂起
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=600,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return proc.returncode, proc.stdout or "", proc.stderr or ""
    except subprocess.TimeoutExpired:
        return 124, "", "ffmpeg 执行超时（>600s）"


def file_digest(path: str | Path, chunk: int = 1 << 20) -> str:
    """文件内容的哈希。文件不存在返回空串。"""
    h = hashlib.sha256()
    try:
        with open(path, "rb") as f:
            while True:
                block = f.read(chunk)
                if not block:
                    break
                h.update(block)
    except OSError:
        return ""
    return h.hexdigest()


def clip_hash(image: str | Path, audio: str | Path, fps: int,
              audio_bitrate: str, crf: int, duration: float | None = None,
              subtitle: str | Path | None = None, encoder: str = "",
              title_bar: str = "", subtitle_style: str = "") -> str:
    """片段的指纹：图片内容 + 音频内容 + 编码参数（+ 烧进去的字幕 + 顶部标题条）。

    `encoder` 是 `encoder_signature()` 的结果。`render_video` 总会传它，
    所以没记编码参数的老指纹一个都对不上，升级后第一次合成会全部重编。

    **用内容哈希，不用 mtime**。踩过两次：
    - `int(st_mtime)`：同一秒内重写、大小恰好不变的文件改动会被漏掉；
    - `st_mtime_ns`：内容没变、只是重新落盘的文件会白白重做片段。

    代价是要读一遍文件（一页图片+音频约 1 MB，几十页也就几十 MB，
    实测哈希一遍 0.2 秒），换来的是「内容一样就一定复用」这个干净的语义。
    """
    h = hashlib.sha256()
    h.update(file_digest(image).encode())
    h.update(b"|")
    h.update(file_digest(audio).encode())
    h.update(f"|{fps}|{audio_bitrate}|{crf}".encode())
    if duration and duration > 0:
        h.update(f"|{duration:.3f}".encode())
    if subtitle:
        # 字幕内容或样式改了都要重做片段 —— 它是烧进画面的，属于画面内容
        h.update(b"|burn:")
        h.update(file_digest(subtitle).encode())
        if subtitle_style and subtitle_style != DEFAULT_SUBTITLE_STYLE:
            h.update(f"|style:{subtitle_style}".encode("utf-8"))
    if encoder:
        # 编码器和档位：拼接是 -c copy，参数不同的片段不能拼在一起，所以参数一变就要重做
        h.update(f"|enc:{encoder}".encode())
    if title_bar:
        h.update(f"|tb:{title_bar}".encode("utf-8"))
    return h.hexdigest()[:16]


# ---------------------------------------------------------------- 视频顶部标题条（可选）

_FONT_CANDIDATES = (
    r"C:\Windows\Fonts\msyhbd.ttc",
    r"C:\Windows\Fonts\msyh.ttc",
    r"C:\Windows\Fonts\simhei.ttf",
    r"C:\Windows\Fonts\simsun.ttc",
    "/System/Library/Fonts/PingFang.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
)


def _load_title_font(size: int):
    from PIL import ImageFont

    for path in _FONT_CANDIDATES:
        if os.path.isfile(path):
            try:
                return ImageFont.truetype(path, size=size)
            except OSError:
                continue
    return ImageFont.load_default()


def _truncate_text(draw, text: str, font, max_px: int) -> str:
    s = re.sub(r"\s+", " ", str(text or "")).strip()
    if not s or max_px <= 0:
        return ""
    if draw.textlength(s, font=font) <= max_px:
        return s
    while len(s) > 1 and draw.textlength(s + "…", font=font) > max_px:
        s = s[:-1]
    return s + "…"


def render_title_bar_image(
    src_image: Path,
    out_image: Path,
    left_text: str,
    right_text: str = "",
) -> Path:
    """用 Pillow 在课件画面顶部合成一条半透明深色标题条（左：章名；右：当前知识点/节）。"""
    from PIL import Image, ImageDraw

    src_image = Path(src_image)
    out_image = Path(out_image)
    out_image.parent.mkdir(parents=True, exist_ok=True)

    with Image.open(src_image) as raw:
        base = raw.convert("RGBA")
    w, h = base.size
    bar_h = max(36, min(68, round(h * 0.048)))
    pad_x = max(18, round(w * 0.02))
    font_size = max(14, round(bar_h * 0.44))

    overlay = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    # 半透明深青灰底栏 + 底部 2px 松石青强调线
    draw.rectangle([(0, 0), (w, bar_h)], fill=(15, 23, 42, 198))
    draw.rectangle([(0, bar_h - 2), (w, bar_h)], fill=(14, 148, 168, 225))

    font_left = _load_title_font(font_size)
    font_right = _load_title_font(max(12, round(font_size * 0.9)))
    left_max = int(w * (0.56 if right_text else 0.92)) - pad_x
    left_fit = _truncate_text(draw, left_text, font_left, left_max)
    right_fit = _truncate_text(draw, right_text, font_right, int(w * 0.38) - pad_x) if right_text else ""

    cy = bar_h // 2
    if left_fit:
        draw.text((pad_x, cy), left_fit, font=font_left, fill=(248, 250, 252, 255), anchor="lm")
    if right_fit:
        draw.text((w - pad_x, cy), right_fit, font=font_right, fill=(186, 230, 253, 245), anchor="rm")

    composed = Image.alpha_composite(base, overlay).convert("RGB")
    composed.save(out_image, "PNG")
    return out_image


def _page_title_labels(out_dir: Path) -> dict[int, str]:
    """按知识图谱建立 `{页码: 当前知识点或节名称}`，供顶部标题条右侧显示。"""
    labels: dict[int, str] = {}
    try:
        kdata = knowledge.load(out_dir)
    except Exception:
        return labels
    for sec in kdata.get("sections") or []:
        if not isinstance(sec, dict):
            continue
        sec_lbl = _section_label(sec)
        for p in sec.get("pages") or []:
            try:
                labels.setdefault(int(p), sec_lbl)
            except (TypeError, ValueError):
                continue
        for pt in sec.get("points") or []:
            if not isinstance(pt, dict):
                continue
            pt_title = str(pt.get("title") or "").strip()
            if not pt_title:
                continue
            for p in pt.get("pages") or []:
                try:
                    labels[int(p)] = pt_title
                except (TypeError, ValueError):
                    continue
    return labels


# ---------------------------------------------------------------- GPU 编码器

_ENCODER_ALIASES = {"x264": ENCODER_X264, "cpu": ENCODER_X264,
                    "nvenc": "h264_nvenc", "qsv": "h264_qsv", "amf": "h264_amf"}

#: 真 ffmpeg 的探测结果缓存：{(ffmpeg 路径, 编码器): 能不能用}。只在用默认 runner 时记
_PROBE_CACHE: dict[tuple[str, str], bool] = {}


def list_encoders(ffmpeg: str, runner: Runner | None = None) -> set[str]:
    """`ffmpeg -encoders` 里的视频编码器名。跑不起来返回空集合。"""
    run = runner or subprocess_runner
    try:
        code, out, _ = run([ffmpeg, "-hide_banner", "-encoders"])
    except Exception:
        return set()
    if code != 0:
        return set()
    names: set[str] = set()
    for line in out.splitlines():
        parts = line.split()
        # 形如「 V....D h264_nvenc   NVIDIA NVENC H.264 encoder」；表头「 V..... = Video」跳过
        if (len(parts) >= 2 and len(parts[0]) == 6 and parts[0].startswith("V")
                and parts[1] != "="):
            names.add(parts[1])
    return names


def probe_command(ffmpeg: str, encoder: str) -> list[str]:
    """试编一帧的命令：纯色图编 1 帧，输出丢掉。参数和真编码时一样。"""
    return [ffmpeg, "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", "color=c=black:s=1280x720:r=5",
            "-frames:v", "1", *video_codec_args(encoder),
            "-f", "null", "-"]


def probe_encoder(ffmpeg: str, encoder: str, runner: Runner | None = None) -> bool:
    """这个编码器在这台机器上能不能真编出东西。

    列在 `-encoders` 里只说明 ffmpeg 编进了它，不说明有对应的显卡和驱动
    （本项目用的静态版 ffmpeg 三家 GPU 编码器全都编进去了），所以必须试编一帧。
    """
    key = (ffmpeg, encoder)
    if runner is None and key in _PROBE_CACHE:
        return _PROBE_CACHE[key]
    run = runner or subprocess_runner
    try:
        code, _, _ = run(probe_command(ffmpeg, encoder))
        ok = code == 0
    except Exception:
        ok = False
    if runner is None:
        _PROBE_CACHE[key] = ok
    return ok


def resolve_encoder(ffmpeg: str, choice: str | None = DEFAULT_VIDEO_ENCODER,
                    runner: Runner | None = None) -> str:
    """把用户的选择落到一个确实能用的编码器上，不能用就退回 x264。"""
    name = (choice or ENCODER_X264).strip().lower()
    name = _ENCODER_ALIASES.get(name, name)
    if name == ENCODER_AUTO:
        candidates = list(GPU_ENCODERS)
    elif name in GPU_ENCODERS:
        candidates = [name]
    else:
        return ENCODER_X264
    listed = list_encoders(ffmpeg, runner)
    for enc in candidates:
        if enc in listed and probe_encoder(ffmpeg, enc, runner):
            return enc
    return ENCODER_X264


def _encode_one(run: Runner, cmd: list[str], target: Path) -> str:
    """编一个片段，返回错误信息（成功返回空串）。在线程池里跑。"""
    try:
        code, _, err = run(cmd)
    except Exception as e:          # ffmpeg 起不来之类：记成这一页失败，别拖垮别的页
        return f"调用 ffmpeg 失败：{e}"[-300:]
    if code != 0 or not target.exists() or target.stat().st_size == 0:
        return (err or f"ffmpeg 退出码 {code}")[-300:]
    return ""


def render_video(
    pages: Sequence[Any],
    out_dir: Path,
    fps: int = DEFAULT_FPS,
    audio_bitrate: str = DEFAULT_AUDIO_BITRATE,
    crf: int = DEFAULT_CRF,
    name: str = "",
    subtitle_mode: str = SUBTITLE_BOTH,
    subtitle_dir: Path | None = None,
    all_srt: Path | None = None,
    subtitle_style: str = DEFAULT_SUBTITLE_STYLE,
    runner: Runner | None = None,
    verbose: bool = True,
    encoder: str = DEFAULT_VIDEO_ENCODER,
    preset: str = DEFAULT_PRESET,
    workers: int | None = None,
    merge_full: bool = True,
    title_bar: bool = False,
    chapter_title: str = "",
) -> VideoReport:
    """逐页做片段再拼接。

    `pages` 里每一项要有 `page` / `image` / `audio` / `seconds`
    （`tts.AudioReport` 的条目加上图片路径就能用）。

    要重编的片段放进线程池同时编（`workers`，默认 `min(4, CPU 数)`；
    每个线程只是等一个 ffmpeg 子进程）。时长长的页先开工，最长那页决定总耗时。
    缓存判断、失败记录、拼接顺序都和串行时一样；进度行「片段 x/y」
    在每个片段编完时打一次，x 是已经处理完的页数（含复用的、失败的）。

    字幕两种加法（`subtitle_mode`，默认 `both`）：

    - `both`（默认）：逐页把 `page_NNN.srt` **烧进画面**（保证任何播放器都看得见），
      拼完再挂一条 `all.srt` **软字幕**（可开关、可提取）；
    - `soft`：只挂软字幕，不重新编码，几秒钟完成 —— 但学习通/微信等
      很多播放器不认 `mov_text` 轨，学生会看不到；
    - `burn`：只烧进画面；
    - `none`：不加。

    实测（84 分钟、28 页、Core Ultra 7 155H，2026-11-17）：

    | 做法 | 耗时 | 成片 |
    | --- | ---: | ---: |
    | 以前：25 帧、`-loop 1`、x264 medium、串行 | 746s | 225 MB |
    | 现在：5 帧、图只解一次、x264 veryfast、4 路并行 | 60s | 148 MB |
    | 同上但 `soft`（不烧字幕） | 55s | 129 MB |
    | 同上但 `--video-encoder auto`（用上 NVENC） | 69s | 155 MB |

    烧字幕占现在耗时的 **约 9%**（60s → 55s）。x264 在 `stillimage` 下
    veryfast 比 medium 又快又小（见 `DEFAULT_PRESET`）；
    NVENC 省 CPU，但 4 路一起上反而更慢，所以默认不用 GPU。
    """
    t0 = time.time()
    out_dir = Path(out_dir)
    clips_dir = out_dir / "clips"
    clips_dir.mkdir(parents=True, exist_ok=True)
    run = runner or subprocess_runner
    mode = (subtitle_mode or SUBTITLE_NONE).lower()
    burn = mode in (SUBTITLE_BURN, SUBTITLE_BOTH)
    soft = mode in (SUBTITLE_SOFT, SUBTITLE_BOTH)
    if all_srt is not None and not Path(all_srt).exists():
        soft = False

    ffmpeg = find_ffmpeg()
    if not ffmpeg:
        raise RuntimeError(
            "没找到 ffmpeg。装一个：pip install imageio-ffmpeg"
            "（自带静态二进制，不需要管理员权限）")

    enc = resolve_encoder(ffmpeg, encoder, runner)
    signature = encoder_signature(enc, crf, preset)
    report = VideoReport(fps=fps, encoder=enc)
    report.subtitle_mode = mode if (burn or soft) else SUBTITLE_NONE
    index_path = clips_dir / "index.json"
    old = _load_index(index_path)
    page_labels = _page_title_labels(out_dir) if title_bar else {}
    left_title = (chapter_title or out_dir.name).strip()
    tb_dir = clips_dir / ".titlebar"
    #: 要重编的片段：(账, 目标文件, 命令)
    jobs: list[tuple[PageClip, Path, list[str]]] = []

    for item in pages:
        page = int(_get(item, "page", 0))
        image = str(_get(item, "image", ""))
        audio = str(_get(item, "audio", ""))
        seconds = float(_get(item, "seconds", 0.0) or 0.0)

        clip = PageClip(page=page, image=image, audio=audio, seconds=seconds)
        if not image or not Path(image).exists():
            clip.error = f"图片不存在：{image}"
            report.clips.append(clip)
            continue
        if not audio or not Path(audio).exists():
            clip.error = f"音频不存在：{audio}"
            report.clips.append(clip)
            continue

        # 烧字幕用「页内相对时间」的那份 page_NNN.srt
        burn_srt = None
        if burn and subtitle_dir:
            candidate = Path(subtitle_dir) / f"page_{page:03d}.srt"
            if candidate.exists() and candidate.stat().st_size > 0:
                burn_srt = candidate

        right_title = page_labels.get(page, "") if title_bar else ""
        tb_key = f"{left_title}|{right_title}" if title_bar else ""
        digest = clip_hash(image, audio, fps, audio_bitrate, crf, seconds, burn_srt,
                           encoder=signature, title_bar=tb_key, subtitle_style=subtitle_style)
        clip.hash = digest
        target = clips_dir / f"clip_{page:03d}.mp4"
        entry = old.get(str(page))
        report.clips.append(clip)

        if (entry and entry.get("hash") == digest and target.exists()
                and target.stat().st_size > 0):
            clip.path = str(target)
            clip.cached = True
            continue

        render_image: str | Path = image
        if title_bar:
            try:
                render_image = render_title_bar_image(
                    Path(image), tb_dir / f"page_{page:03d}.png", left_title, right_title,
                )
            except Exception:
                render_image = image

        cmd = clip_command(ffmpeg, render_image, audio, target, fps, audio_bitrate, crf,
                           duration=seconds, subtitle=burn_srt,
                           subtitle_style=subtitle_style, encoder=enc, preset=preset)
        jobs.append((clip, target, cmd))

    report.workers = max(1, min(workers or default_workers(), len(jobs) or 1))
    if jobs:
        if verbose:
            print(f"    编码：{enc}，{report.workers} 路并行，重编 {len(jobs)} 页",
                  file=sys.stderr, flush=True)
        _encode_all(jobs, run, report.workers, len(report.clips) - len(jobs),
                    len(pages), verbose)

    # 拼接顺序按页码（report.clips 的顺序），和完成先后无关
    pairs = [(Path(c.path), Path(c.audio)) for c in report.clips
             if c.path and not c.error]
    if not pairs:
        report.seconds = time.time() - t0
        return report

    if not merge_full:
        report.output = ""
        report.size_bytes = 0
        report.seconds = time.time() - t0
        _save_index(index_path, report, fps, audio_bitrate, crf)
        return report

    list_file = write_concat_list(pairs, clips_dir / CONCAT_LIST)
    final = out_dir / (name or "video.mp4")
    t_concat = time.time()
    code, _, err = run(concat_command(ffmpeg, list_file, final))
    report.concat_seconds = time.time() - t_concat
    if code != 0 or not final.exists():
        raise RuntimeError(f"拼接失败：{(err or f'退出码 {code}')[-300:]}")

    # 软字幕：拼完之后封装进去，不重新编码
    if soft and all_srt is not None:
        muxed = out_dir / (Path(name).stem + ".sub.mp4" if name else "video.sub.mp4")
        code, _, err = run(mux_subtitle_command(ffmpeg, final, all_srt, muxed))
        if code == 0 and muxed.exists() and muxed.stat().st_size > 0:
            os.replace(muxed, final)
            report.subtitle_file = str(all_srt)
        else:
            report.subtitle_error = (err or f"封装字幕失败，退出码 {code}")[-200:]

    report.output = str(final)
    report.size_bytes = final.stat().st_size
    report.seconds = time.time() - t0
    _save_index(index_path, report, fps, audio_bitrate, crf)
    return report


def _encode_all(jobs: Sequence[tuple[PageClip, Path, list[str]]], run: Runner,
                workers: int, done: int, total: int, verbose: bool) -> None:
    """用线程池编一批片段，结果直接写回各自的 `PageClip`；连续多次失败自动熔断提前停止。

    `done` 是开工前已经处理完的页数（复用的、缺图缺音频的），进度从它往上数。
    """
    # 长的先开工：页长差很多（0:46 到 8:24），最长那页压在最后才开始会白等
    ordered = sorted(jobs, key=lambda j: j[0].seconds, reverse=True)
    abort_event = threading.Event()
    state_lock = threading.Lock()
    state = {"consecutive_failures": 0, "abort_reason": "", "printed": False}

    def _run_guarded(cmd: list[str], target: Path) -> str | None:
        if abort_event.is_set():
            return None
        err = _encode_one(run, cmd, target)
        with state_lock:
            if not err:
                state["consecutive_failures"] = 0
            else:
                state["consecutive_failures"] += 1
                if not abort_event.is_set() and state["consecutive_failures"] >= FAST_FAIL_CONSECUTIVE:
                    state["abort_reason"] = err[:200]
                    abort_event.set()
        return err

    pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="clip")
    try:
        futures = {pool.submit(_run_guarded, cmd, target): (clip, target)
                   for clip, target, cmd in ordered}
        for fut in as_completed(futures):
            clip, target = futures[fut]
            if fut.cancelled():
                clip.error = f"已提前停止：{state['abort_reason']}" if state["abort_reason"] else "已取消"
                continue
            res = fut.result()
            if res is None:
                clip.error = f"已提前停止：{state['abort_reason']}" if state["abort_reason"] else "已取消"
                continue
            clip.error = res
            if not clip.error:
                clip.path = str(target)
            if abort_event.is_set() and not state["printed"]:
                state["printed"] = True
                for other in futures:
                    other.cancel()
                if verbose:
                    print(
                        f"    ⏹ 连续 {FAST_FAIL_CONSECUTIVE} 页视频编码失败，已提前停止：{state['abort_reason']}",
                        file=sys.stderr,
                        flush=True,
                    )
            done += 1
            if verbose:                 # 每个片段都报：一个片段要编码好几秒，攒几个才报一次界面像卡住
                print(f"    片段 {done}/{total}", file=sys.stderr, flush=True)
    except BaseException:
        # Ctrl+C 之类：排队的不再开工，正在跑的 ffmpeg 自己收到信号退出
        abort_event.set()
        pool.shutdown(wait=False, cancel_futures=True)
        raise
    pool.shutdown(wait=True)


class AsyncClipPipeline:
    """TTS 期间后台并行预编码单页视频片段，把视频编码时间藏进 TTS 等待期里。

    每完成 1 页音频就立刻写出该页字幕并后台编码 `clips/clip_NNN.mp4`，写回 `clips/index.json`。
    随后 `render_video()` 自动 100% 命中片段缓存，只需做极快的拼接与知识点微课切分。
    """

    def __init__(
        self,
        out_dir: Path,
        images_by_page: dict[int, str],
        *,
        fps: int = DEFAULT_FPS,
        audio_bitrate: str = DEFAULT_AUDIO_BITRATE,
        crf: int = DEFAULT_CRF,
        subtitle_mode: str = SUBTITLE_BURN,
        subtitle_style: str = DEFAULT_SUBTITLE_STYLE,
        encoder: str = DEFAULT_VIDEO_ENCODER,
        preset: str = DEFAULT_PRESET,
        title_bar: bool = False,
        chapter_title: str = "",
        workers: int | None = None,
        runner: Runner | None = None,
    ) -> None:
        self.out_dir = Path(out_dir)
        self.images_by_page = dict(images_by_page)
        self.fps = fps
        self.audio_bitrate = audio_bitrate
        self.crf = crf
        self.mode = (subtitle_mode or SUBTITLE_NONE).lower()
        self.burn = self.mode in (SUBTITLE_BURN, SUBTITLE_BOTH)
        self.subtitle_style = subtitle_style
        self.preset = preset
        self.title_bar = bool(title_bar)
        self.run = runner or subprocess_runner
        self.clips_dir = self.out_dir / "clips"
        self.index_path = self.clips_dir / "index.json"
        self.ffmpeg = find_ffmpeg()
        self.enc = resolve_encoder(self.ffmpeg, encoder, runner) if self.ffmpeg else ENCODER_X264
        self.signature = encoder_signature(self.enc, crf, preset)
        self.page_labels = _page_title_labels(self.out_dir) if self.title_bar else {}
        self.left_title = (chapter_title or self.out_dir.name).strip()
        self.tb_dir = self.clips_dir / ".titlebar"
        self._lock = threading.Lock()
        self._items: dict[str, Any] = _load_index(self.index_path)
        self._futures: list[Future[bool]] = []
        self._encoded = 0
        self._consecutive_failures = 0
        self._aborted = False
        bg_workers = workers if workers is not None else min(2, default_workers())
        self._pool: ThreadPoolExecutor | None = (
            ThreadPoolExecutor(max_workers=max(1, bg_workers), thread_name_prefix="bg-clip")
            if self.ffmpeg
            else None
        )

    def _save_live_index(self) -> None:
        self.clips_dir.mkdir(parents=True, exist_ok=True)
        total_sec = sum(float(v.get("seconds") or 0.0) for v in self._items.values() if isinstance(v, dict))
        tmp = self.index_path.with_name(f"{self.index_path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        tmp.write_text(
            json.dumps(
                {
                    "fps": self.fps,
                    "audio_bitrate": self.audio_bitrate,
                    "crf": self.crf,
                    "encoder": self.enc,
                    "subtitle_mode": self.mode if self.burn else SUBTITLE_NONE,
                    "total_seconds": round(total_sec, 1),
                    "items": self._items,
                },
                ensure_ascii=False,
                indent=1,
            ),
            encoding="utf-8",
        )
        os.replace(tmp, self.index_path)

    def submit(self, page_audio: Any) -> None:
        """提交一页刚落盘（或已命中缓存）的音频到后台编码队列。"""
        if self._pool is None or self._aborted or not self.ffmpeg:
            return
        page = int(_get(page_audio, "page", 0))
        audio_path = str(_get(page_audio, "path", "") or "")
        seconds = float(_get(page_audio, "seconds", 0.0) or 0.0)
        image = self.images_by_page.get(page, "")
        if not image or not Path(image).exists() or not audio_path or not Path(audio_path).exists() or seconds <= 0:
            return
        cues = list(_get(page_audio, "cues", []) or [])
        burn_srt: Path | None = None
        if self.burn and cues:
            burn_srt = subtitle.write_page_subtitle(page, cues, self.out_dir)

        right_title = self.page_labels.get(page, "") if self.title_bar else ""
        tb_key = f"{self.left_title}|{right_title}" if self.title_bar else ""
        digest = clip_hash(
            image, audio_path, self.fps, self.audio_bitrate, self.crf, seconds, burn_srt,
            encoder=self.signature, title_bar=tb_key, subtitle_style=self.subtitle_style,
        )
        target = self.clips_dir / f"clip_{page:03d}.mp4"
        with self._lock:
            entry = self._items.get(str(page))
            if entry and entry.get("hash") == digest and target.exists() and target.stat().st_size > 0:
                return

        def _work() -> bool:
            if self._aborted:
                return False
            self.clips_dir.mkdir(parents=True, exist_ok=True)
            render_image: str | Path = image
            if self.title_bar:
                try:
                    render_image = render_title_bar_image(
                        Path(image), self.tb_dir / f"page_{page:03d}.png", self.left_title, right_title,
                    )
                except Exception:
                    render_image = image
            cmd = clip_command(
                self.ffmpeg, render_image, audio_path, target,
                self.fps, self.audio_bitrate, self.crf,
                duration=seconds, subtitle=burn_srt,
                subtitle_style=self.subtitle_style, encoder=self.enc, preset=self.preset,
            )
            err = _encode_one(self.run, cmd, target)
            with self._lock:
                if err:
                    self._consecutive_failures += 1
                    if self._consecutive_failures >= FAST_FAIL_CONSECUTIVE:
                        self._aborted = True
                    return False
                self._consecutive_failures = 0
                self._encoded += 1
                self._items[str(page)] = {
                    "hash": digest,
                    "seconds": round(seconds, 2),
                    "file": target.name,
                }
                self._save_live_index()
                return True

        with self._lock:
            if self._pool is not None and not self._aborted:
                self._futures.append(self._pool.submit(_work))

    def finish(self, *, cancel: bool = False) -> int:
        """等待后台编码收尾（或在异常中止时取消未启动项）并返回本次预编码成功的页数。"""
        if self._pool is None:
            return 0
        if cancel:
            self._aborted = True
            for fut in self._futures:
                fut.cancel()
            self._pool.shutdown(wait=False, cancel_futures=True)
            self._pool = None
            return self._encoded
        for fut in self._futures:
            try:
                fut.result()
            except Exception:
                pass
        self._pool.shutdown(wait=True)
        self._pool = None
        return self._encoded


def _get(item: Any, key: str, default: Any = None) -> Any:
    """同时支持 dataclass / dict / 普通对象。"""
    if isinstance(item, dict):
        return item.get(key, default)
    return getattr(item, key, default)


def _load_index(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        return data.get("items", {}) if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_index(path: Path, report: VideoReport, fps: int,
                audio_bitrate: str, crf: int) -> None:
    items: dict[str, Any] = {}
    for c in report.clips:
        if c.error or not c.path:
            continue
        items[str(c.page)] = {
            # 必须存**判断复用时算的那个指纹**。以前这里重算了一遍却漏了字幕参数，
            # 烧字幕时两边永远对不上，片段一个都复用不了（改一页也要全部重新编码）。
            "hash": c.hash or clip_hash(c.image, c.audio, fps, audio_bitrate, crf, c.seconds,
                                        encoder=encoder_signature(report.encoder, crf)),
            "seconds": round(c.seconds, 2),
            "file": Path(c.path).name,
        }
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(
        {"fps": fps, "audio_bitrate": audio_bitrate, "crf": crf,
         "encoder": report.encoder,
         "subtitle_mode": report.subtitle_mode,
         "total_seconds": round(report.total_seconds, 1), "items": items},
        ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, path)


def _subtitle_label(report: VideoReport) -> str:
    if report.subtitle_error:
        return f"⚠️ {report.subtitle_mode}（{report.subtitle_error}）"
    if report.subtitle_mode == SUBTITLE_SOFT:
        return "已封装软字幕（播放器里可开关）"
    if report.subtitle_mode == SUBTITLE_BURN:
        return "已烧进画面（硬字幕，一定看得见）"
    if report.subtitle_mode == SUBTITLE_BOTH:
        return "烧进画面 + 另挂一条软字幕"
    return "无"


def render_markdown(report: VideoReport, title: str) -> str:
    """写出给人看的 `视频清单.md`。"""
    size_mb = report.size_bytes / 1048576 if report.size_bytes else 0
    lines = [
        f"# {title} · 视频清单",
        "",
        f"> 输出 `{Path(report.output).name if report.output else '（未生成）'}`，"
        f"时长 **{pacing.format_time(report.total_seconds)}**，"
        f"{size_mb:.1f} MB，{report.fps} fps，{report.encoder}。",
        f"> 逐页片段 {len(report.clips)} 个（复用 {report.cached_clips} 个，"
        f"{report.workers} 路并行），"
        f"渲染耗时 {report.seconds:.1f}s（其中拼接 {report.concat_seconds:.1f}s）。",
        f"> 字幕：{_subtitle_label(report)}",
        "",
        "| 页 | 片段 | 时长 | 累计 | 状态 |",
        "| ---: | --- | ---: | ---: | --- |",
    ]
    cursor = 0.0
    for c in report.clips:
        cursor += c.seconds
        name = Path(c.path).name if c.path else "—"
        state = "❌ " + c.error if c.error else ("复用" if c.cached else "✅")
        lines.append(f"| {c.page} | `{name}` | {pacing.format_time(c.seconds)} | "
                     f"{pacing.format_time(cursor)} | {state} |")
    lines.append(f"| **合计** | | **{pacing.format_time(report.total_seconds)}** | | |")

    if report.failed_pages:
        pages = "、".join(str(p) for p in report.failed_pages)
        lines += ["", f"⚠️ 以下页面没做成片段：第 {pages} 页。重跑同一条命令即可重试。"]

    lines += [
        "",
        "## 为什么这么拼",
        "",
        "每个片段的时长**天然等于**该页音频的时长（按音频时长 `-t` 截断），",
        "不存在「先算总音轨再反推每张图显示多久」那种累积误差。",
        "最后 `-c copy` 拼接不重新编码，快且无损。",
        "",
        "**要保证所有片段编码参数一致**，否则 `-c copy` 会失败或花屏 ——",
        "我们所有片段都由同一个命令生成，天然一致。",
        "",
    ]
    return "\n".join(lines)


# ---------------------------------------------------------------- 学习通按节/按知识点分组视频

_FILENAME_BAD = re.compile(r'[\\/:*?"<>|\'\x00-\x1f]+')
GROUP_MODES = ("section", "point")


def _safe_stem(name: str, fallback: str = "片段") -> str:
    clean = _FILENAME_BAD.sub("_", str(name or "")).strip(" ._")
    clean = re.sub(r"_+", "_", clean)
    return (clean[:60].strip(" ._")) or fallback


def _clip_page_files(directory: Path) -> dict[int, Path]:
    """扫描 `clips/clip_NNN.mp4`，返回 `{页码: 路径}`。"""
    found: dict[int, Path] = {}
    clips_dir = Path(directory) / "clips"
    if not clips_dir.is_dir():
        return found
    for path in sorted(clips_dir.glob("clip_*.mp4")):
        m = re.search(r"clip_(\d+)\.mp4$", path.name)
        if m and path.is_file() and path.stat().st_size > 0:
            found[int(m.group(1))] = path
    return found


def _load_audio_spans(directory: Path) -> dict[int, tuple[float, float]]:
    """读取每页在整章视频里的 `(起点秒, 时长秒)`。取自真实时间轴 `audio/manifest.json` 或 `clips/index.json`。"""
    directory = Path(directory)
    durations: dict[int, float] = {}
    # 优先以 clips/index.json（实际拼进 video.mp4 的真实片段时间轴）为准，避免缺页导致裁剪偏移
    for rel in ("clips/index.json", "audio/manifest.json"):
        path = directory / rel
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        items = data.get("items") if isinstance(data, dict) else None
        if isinstance(items, dict) and items:
            for k, v in items.items():
                if not isinstance(v, dict):
                    continue
                try:
                    p = int(k)
                    sec = float(v.get("seconds") or 0.0)
                except (TypeError, ValueError):
                    continue
                if p > 0 and sec > 0:
                    durations[p] = sec
            if durations:
                break

    spans: dict[int, tuple[float, float]] = {}
    cursor = 0.0
    for p in sorted(durations):
        sec = durations[p]
        spans[p] = (cursor, sec)
        cursor += sec
    return spans


def _section_label(sec: dict[str, Any]) -> str:
    num = str(sec.get("number") or "").strip()
    title = str(sec.get("title") or "").strip()
    return f"{num} {title}".strip() or knowledge.WHOLE_CHAPTER


def build_video_groups(directory: Path, mode: str = "section") -> list[dict[str, Any]]:
    """按「节（section）」或「知识点（point）」划分视频片段组。"""
    if mode not in GROUP_MODES:
        raise ValueError(f"mode 只能是 {' / '.join(GROUP_MODES)}")
    directory = Path(directory)
    kdata = knowledge.load(directory)
    sections = kdata.get("sections") or []
    loose = [int(p) for p in (kdata.get("loose") or []) if int(p) > 0]

    groups: list[dict[str, Any]] = []
    if mode == "section":
        if loose:
            groups.append({"title": "导学与目录", "section": "", "pages": sorted(dict.fromkeys(loose)), "kind": "loose"})
        for s in sections:
            pages = sorted(dict.fromkeys(int(p) for p in (s.get("pages") or []) if int(p) > 0))
            if pages:
                groups.append({"title": _section_label(s), "section": _section_label(s),
                               "pages": pages, "kind": "section"})
        if not groups:
            clips = _clip_page_files(directory)
            spans = _load_audio_spans(directory)
            all_pages = sorted(set(clips) | set(spans))
            if all_pages:
                groups.append({"title": directory.name or "整章视频", "section": "", "pages": all_pages, "kind": "section"})
        return groups

    for s in sections:
        s_label = _section_label(s)
        for pt in s.get("points") or []:
            pages = sorted(dict.fromkeys(int(p) for p in (pt.get("pages") or []) if int(p) > 0))
            if not pages:
                continue
            title = str(pt.get("title") or "").strip()
            if title:
                groups.append({"title": title, "section": s_label, "pages": pages, "kind": "point"})
    if not groups:
        raise ValueError("这一章还没有带页码的知识点，请先在「知识图谱」中生成或配置页码")
    return groups


def _merge_group_srt(directory: Path, pages: Sequence[int], durations: dict[int, float]) -> str:
    """把组内各页的 `subtitle/page_NNN.json` 按累计时长拼成从 0 开始的 SRT。"""
    sub_dir = Path(directory) / "subtitle"
    cues: list[subtitle.Cue] = []
    cursor = 0.0
    for p in pages:
        json_path = sub_dir / f"page_{p:03d}.json"
        page_cues: list[dict[str, Any]] = []
        if json_path.is_file():
            try:
                raw = json.loads(json_path.read_text(encoding="utf-8"))
                if isinstance(raw, list):
                    page_cues = [x for x in raw if isinstance(x, dict)]
            except (OSError, ValueError):
                page_cues = []
        max_end = 0.0
        for item in page_cues:
            text = str(item.get("text") or "").strip()
            if not text:
                continue
            start = float(item.get("start") or 0.0)
            end = float(item.get("end") or 0.0)
            if end <= start:
                continue
            max_end = max(max_end, end)
            cues.append(subtitle.Cue(page=p, start=cursor + start, end=cursor + end, text=text))
        dur = float(durations.get(p) or 0.0)
        cursor += dur if dur > 0 else max_end
    return subtitle.render_srt(cues) if cues else ""


def _pages_range_text(pages: Sequence[int]) -> str:
    nums = sorted(set(pages))
    if not nums:
        return ""
    ranges: list[str] = []
    i = 0
    while i < len(nums):
        j = i
        while j + 1 < len(nums) and nums[j + 1] == nums[j] + 1:
            j += 1
        ranges.append(str(nums[i]) if i == j else f"{nums[i]}-{nums[j]}")
        i = j + 1
    return "、".join(ranges)


def export_grouped_videos(
    directory: Path,
    out_dir: Path,
    mode: str = "section",
    runner: Runner | None = None,
) -> dict[str, Any]:
    """按节或按知识点无损切分/拼接视频（`-c copy` 不重编码）并同步生成分集 SRT 与学习通上传清单。

    优先复用 `clips/clip_NNN.mp4`；缺单个片段时可从整章 `video.mp4` 按音频时间轴无损裁剪。
    """
    directory = Path(directory)
    out_dir = Path(out_dir)
    groups = build_video_groups(directory, mode=mode)
    clips_map = _clip_page_files(directory)
    spans = _load_audio_spans(directory)
    durations = {p: sec for p, (_, sec) in spans.items()}
    chapter_video = directory / "video.mp4"
    has_chapter_video = chapter_video.is_file() and chapter_video.stat().st_size > 0

    def _usable(p: int) -> bool:
        return p in clips_map or (has_chapter_video and p in spans and spans[p][1] > 0)

    planned: list[tuple[dict[str, Any], list[int]]] = []
    for g in groups:
        usable = [p for p in g["pages"] if _usable(p)]
        if usable:
            planned.append((g, usable))
    if not planned:
        raise LookupError("这一章还没有生成视频或分页片段")

    need_ffmpeg = any(len(pages) > 1 or any(p not in clips_map for p in pages) for _, pages in planned)
    ffmpeg = find_ffmpeg() or ("ffmpeg" if runner is not None else None)
    if need_ffmpeg and not ffmpeg:
        raise RuntimeError(
            "没找到 ffmpeg。装一个：pip install imageio-ffmpeg"
            "（自带静态二进制，不需要管理员权限）")
    ffmpeg = ffmpeg or "ffmpeg"

    run = runner or subprocess_runner
    out_dir.mkdir(parents=True, exist_ok=True)
    sub_out_dir = out_dir / "字幕"
    items: list[dict[str, Any]] = []

    with tempfile.TemporaryDirectory(prefix="lectio_split_") as tmp_str:
        tmp_dir = Path(tmp_str)
        cut_cache: dict[int, Path] = {}

        def _page_clip_file(p: int) -> Path:
            if p in clips_map:
                return clips_map[p]
            if p in cut_cache:
                return cut_cache[p]
            start, sec = spans[p]
            cut_target = tmp_dir / f"cut_{p:03d}.mp4"
            code, _, err = run(cut_command(ffmpeg, chapter_video, start, sec, cut_target))
            if code != 0 or not cut_target.is_file() or cut_target.stat().st_size == 0:
                raise RuntimeError(f"第 {p} 页切片段失败：{(err or f'退出码 {code}')[-200:]}")
            cut_cache[p] = cut_target
            return cut_target

        for idx, (g, pages) in enumerate(planned, 1):
            stem = f"{idx:02d}_{_safe_stem(g['title'])}"
            target_mp4 = out_dir / f"{stem}.mp4"
            src_files = [_page_clip_file(p) for p in pages]
            if len(src_files) == 1:
                shutil.copyfile(src_files[0], target_mp4)
            else:
                list_file = write_concat_list([(f, f) for f in src_files], tmp_dir / f"concat_{idx:02d}.txt")
                code, _, err = run(concat_command(ffmpeg, list_file, target_mp4))
                if code != 0 or not target_mp4.is_file() or target_mp4.stat().st_size == 0:
                    raise RuntimeError(f"合并「{g['title']}」失败：{(err or f'退出码 {code}')[-200:]}")

            srt_text = _merge_group_srt(directory, pages, durations)
            srt_name = ""
            if srt_text:
                sub_out_dir.mkdir(parents=True, exist_ok=True)
                srt_file = sub_out_dir / f"{stem}.srt"
                srt_file.write_text(srt_text, encoding="utf-8")
                srt_name = f"字幕/{stem}.srt"

            sec_sum = round(sum(durations.get(p, 0.0) for p in pages), 2)
            items.append({
                "index": idx,
                "title": g["title"],
                "section": g.get("section") or "",
                "kind": g.get("kind") or mode,
                "pages": pages,
                "page_range": _pages_range_text(pages),
                "seconds": sec_sum,
                "time": pacing.format_time(sec_sum),
                "file": target_mp4.name,
                "subtitle": srt_name,
                "size_bytes": target_mp4.stat().st_size,
            })

    mode_label = "按节" if mode == "section" else "按知识点"
    lines = [
        f"# {directory.name} · 学习通分段视频（{mode_label}）",
        "",
        f"> 共 {len(items)} 个 MP4 文件（H.264 + AAC，画面已烧录硬字幕，可直接上传超星学习通章节任务点）。",
        "",
        "| 序号 | 文件名 | 章节/知识点 | 对应页码 | 时长 | 大小 | 字幕文件 |",
        "| ---: | --- | --- | --- | ---: | ---: | --- |",
    ]
    for it in items:
        size_mb = f"{it['size_bytes'] / 1048576:.1f} MB"
        sub_col = f"`{it['subtitle']}`" if it["subtitle"] else "—（画面内含硬字幕）"
        lines.append(
            f"| {it['index']} | `{it['file']}` | {it['title']} | 第 {it['page_range']} 页 | "
            f"{it['time']} | {size_mb} | {sub_col} |"
        )
    lines += [
        "",
        "## 学习通上传提示",
        "",
        "1. 进入学习通课程「章节」→ 选中或新建对应小节 → 点编辑图标激活正文编辑器；",
        "2. 点击工具栏「视频」图标 → 本地上传对应序号的 `.mp4` 文件（已按学习通兼容编码与硬字幕封装）；",
        "3. 上传至 100% 后点「确认」并保存章节卡片，按需勾选「任务点」「防拖拽」。",
        "",
    ]
    manifest_path = out_dir / "学习通上传清单.md"
    manifest_path.write_text("\n".join(lines), encoding="utf-8")
    return {"mode": mode, "items": items, "manifest": str(manifest_path)}


# ---------------------------------------------------------------- 知识点微课短视频切分

_KP_ILLEGAL_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')


def _safe_kp_title(title: str, limit: int = 40) -> str:
    """去除 Windows 非法路径字符与控制字符，截断至 `limit` 字。"""
    cleaned = _KP_ILLEGAL_CHARS.sub("", str(title or ""))
    cleaned = re.sub(r"\s+", " ", cleaned).strip().rstrip(".")
    cleaned = cleaned[:limit].strip().rstrip(".")
    return cleaned or "未命名"


def _load_kp_manifest(manifest_path: Path) -> dict[str, dict[str, Any]]:
    try:
        raw = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    rows = raw.get("items") if isinstance(raw, dict) else raw
    if not isinstance(rows, list):
        return {}
    return {
        str(item["file"]): item
        for item in rows
        if isinstance(item, dict) and item.get("file")
    }


def _load_page_durations(out_dir: Path, index_items: dict[str, Any]) -> dict[int, float]:
    durations: dict[int, float] = {}
    try:
        audio_raw = json.loads((out_dir / "audio" / "manifest.json").read_text(encoding="utf-8"))
        audio_items = audio_raw.get("items", {}) if isinstance(audio_raw, dict) else {}
    except (OSError, ValueError):
        audio_items = {}
    if isinstance(audio_items, dict):
        for k, v in audio_items.items():
            if isinstance(v, dict):
                try:
                    durations[int(k)] = float(v.get("seconds") or 0.0)
                except (TypeError, ValueError):
                    continue
    for k, v in index_items.items():
        if isinstance(v, dict):
            try:
                sec = float(v.get("seconds") or 0.0)
                if sec > 0:
                    durations[int(k)] = sec
            except (TypeError, ValueError):
                continue
    return durations


def _kp_clip_hash(pages: Sequence[int], clip_paths: Sequence[Path], index_items: dict[str, Any]) -> str:
    h = hashlib.sha256()
    h.update((",".join(str(p) for p in pages)).encode("utf-8"))
    for p, cp in zip(pages, clip_paths):
        idx_entry = index_items.get(str(p))
        idx_hash = str(idx_entry.get("hash") or "") if isinstance(idx_entry, dict) else ""
        size = cp.stat().st_size if cp.exists() else 0
        h.update(f"|{p}:{idx_hash}:{size}:{file_digest(cp)}".encode("utf-8"))
    return h.hexdigest()[:16]


def _valid_clip_pages(raw_pages: Any, clips_dir: Path) -> list[int]:
    """解析并去重排序存在有效逐页片段的页码。"""
    if not isinstance(raw_pages, (list, tuple)) or not raw_pages:
        return []
    dedup_pages: set[int] = set()
    for v in raw_pages:
        try:
            p = int(v)
        except (TypeError, ValueError):
            continue
        if p > 0:
            dedup_pages.add(p)
    valid: list[int] = []
    for p in sorted(dedup_pages):
        cp = clips_dir / f"clip_{p:03d}.mp4"
        if cp.is_file() and cp.stat().st_size > 0:
            valid.append(p)
    return valid


def _bucket_section_points(
    sec_points: list[tuple[str, list[int]]],
    durations: dict[int, float],
    min_seconds: float,
) -> list[tuple[list[str], list[int]]]:
    """同节内将短于 `min_seconds` 的相邻知识点合并为短视频桶（绝不跨节合并）。"""
    if not sec_points:
        return []
    if min_seconds <= 0:
        return [([title], pages) for title, pages in sec_points]

    buckets: list[tuple[list[str], set[int]]] = []
    cur_titles: list[str] = []
    cur_pages: set[int] = set()
    for pt_title, valid_pages in sec_points:
        cur_titles.append(pt_title)
        cur_pages.update(valid_pages)
        total_sec = sum(durations.get(p, 0.0) for p in sorted(cur_pages))
        if total_sec >= min_seconds:
            buckets.append((cur_titles, cur_pages))
            cur_titles = []
            cur_pages = set()

    if cur_titles:
        if buckets:
            buckets[-1][0].extend(cur_titles)
            buckets[-1][1].update(cur_pages)
        else:
            buckets.append((cur_titles, cur_pages))

    return [(titles, sorted(pages)) for titles, pages in buckets]


def render_knowledge_videos(
    out_dir: Path,
    knowledge_data: dict[str, Any],
    runner: Runner | None = None,
    min_seconds: float = 0.0,
) -> list[dict[str, Any]]:
    """按知识点无损切分/拼接微课短视频（`-c copy` 不重新编码），写入 `videos/manifest.json` 并返回清单。

    当 `min_seconds > 0` 时，同节内总时长不足 `min_seconds` 的相邻知识点会自动合并，
    共用页码去重后重算总时长，绝不跨节合并；无带页码的知识点时按节兜底成片。
    """
    out_dir = Path(out_dir)
    clips_dir = out_dir / "clips"
    videos_dir = out_dir / "videos"
    videos_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = videos_dir / "manifest.json"

    index_items = _load_index(clips_dir / "index.json")
    durations = _load_page_durations(out_dir, index_items)
    old_by_file = _load_kp_manifest(manifest_path)
    run = runner or subprocess_runner
    ffmpeg: str | None = None

    planned_segments: list[tuple[str, list[str], list[int]]] = []
    if isinstance(knowledge_data, dict):
        sections = [s for s in (knowledge_data.get("sections", []) or []) if isinstance(s, dict)]
        for sec in sections:
            sec_num = str(sec.get("number") or "").strip()
            sec_points: list[tuple[str, list[int]]] = []
            for pt in sec.get("points") or []:
                if not isinstance(pt, dict):
                    continue
                pt_title = str(pt.get("title") or pt.get("name") or "").strip()
                valid_pages = _valid_clip_pages(pt.get("pages"), clips_dir)
                if valid_pages:
                    sec_points.append((pt_title, valid_pages))
            for titles, pages in _bucket_section_points(sec_points, durations, min_seconds):
                planned_segments.append((sec_num, titles, pages))
        if not planned_segments:
            for sec in sections:
                valid_pages = _valid_clip_pages(sec.get("pages"), clips_dir)
                if not valid_pages:
                    continue
                sec_num = str(sec.get("number") or "").strip()
                sec_title = str(sec.get("title") or "").strip()
                seg_title = f"{sec_num} {sec_title}".strip() or "未命名"
                planned_segments.append((sec_num, [seg_title], valid_pages))
    elif isinstance(knowledge_data, list):
        sec_order: list[str] = []
        by_sec: dict[str, list[tuple[str, list[int]]]] = {}
        for pt in knowledge_data:
            if not isinstance(pt, dict):
                continue
            sec_num = str(pt.get("section") or pt.get("number") or "").strip()
            pt_title = str(pt.get("title") or pt.get("name") or "").strip()
            valid_pages = _valid_clip_pages(pt.get("pages"), clips_dir)
            if not valid_pages:
                continue
            if sec_num not in by_sec:
                sec_order.append(sec_num)
                by_sec[sec_num] = []
            by_sec[sec_num].append((pt_title, valid_pages))
        for sec_num in sec_order:
            for titles, pages in _bucket_section_points(by_sec[sec_num], durations, min_seconds):
                planned_segments.append((sec_num, titles, pages))

    results: list[dict[str, Any]] = []
    for idx, (sec_num, titles, valid_pages) in enumerate(planned_segments, 1):
        points_list = [t or "未命名" for t in titles]
        merged_title = " · ".join(points_list)
        clip_paths = [clips_dir / f"clip_{p:03d}.mp4" for p in valid_pages]
        safe_title = _safe_kp_title(merged_title, 40)
        target = videos_dir / f"kp_{idx:02d}_{safe_title}.mp4"
        kp_hash = _kp_clip_hash(valid_pages, clip_paths, index_items)
        cached = old_by_file.get(target.name)

        if not (
            cached
            and cached.get("hash") == kp_hash
            and target.is_file()
            and target.stat().st_size > 0
        ):
            if len(clip_paths) == 1:
                shutil.copy2(clip_paths[0], target)
            else:
                if ffmpeg is None:
                    ffmpeg = find_ffmpeg() or ("ffmpeg" if runner is not None else None)
                    if not ffmpeg:
                        raise RuntimeError(
                            "没找到 ffmpeg。装一个：pip install imageio-ffmpeg"
                            "（自带静态二进制，不需要管理员权限）"
                        )
                list_file = videos_dir / f".concat_kp_{idx:02d}.txt"
                try:
                    write_concat_list([(c, c) for c in clip_paths], list_file)
                    code, _, err = run(concat_command(ffmpeg, list_file, target))
                finally:
                    list_file.unlink(missing_ok=True)
                if code != 0 or not target.is_file() or target.stat().st_size == 0:
                    raise RuntimeError(f"拼接知识点视频失败：{(err or f'退出码 {code}')[-300:]}")

        total_sec = sum(durations.get(p, 0.0) for p in valid_pages)
        results.append({
            "index": idx,
            "section": sec_num,
            "title": merged_title,
            "points": points_list,
            "pages": valid_pages,
            "seconds": round(total_sec, 2),
            "sizeBytes": target.stat().st_size,
            "file": target.name,
            "hash": kp_hash,
        })

    keep_files = {item["file"] for item in results}
    for existing in videos_dir.glob("kp_*.mp4"):
        if existing.name not in keep_files:
            existing.unlink(missing_ok=True)

    tmp_manifest = manifest_path.with_name(manifest_path.name + ".tmp")
    tmp_manifest.write_text(
        json.dumps(
            {
                "count": len(results),
                "totalSeconds": round(sum(r["seconds"] for r in results), 2),
                "minSeconds": round(float(min_seconds), 2),
                "items": results,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    os.replace(tmp_manifest, manifest_path)
    return results
