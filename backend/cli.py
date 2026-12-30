#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""PPT → 讲义（命令行入口）

这是 [代码/backend/src/lectio](../src/lectio/) 的命令行外壳，
业务逻辑都在包里，方便后续被 FastAPI 服务或桌面端复用。

用法
----
所有相对路径都按**仓库根目录**解析，从任何目录启动都一样。

    cd 代码

    # 1) 只看文字层抽取效果，不调模型（不需要 API Key）
    python -m backend.cli --ppt "data/ppt.zip" --chapter 1 --dry-run

    # 2) 完整跑一遍（讲义 + 口播讲稿 + 时长表 + 质量自检）
    $env:DASHSCOPE_API_KEY = "sk-xxxx"        # PowerShell
    python -m backend.cli --ppt "data/ppt.zip" --chapter 1 --quality-check

    # 2b) 讲稿控时：整章 90 分钟（一个 PPT 一堂课）、每个小节（1.1.1）10 分钟
    python -m backend.cli --ppt "data/ppt.zip" --chapter 5 --chapter-minutes 90
    python -m backend.cli --ppt "data/ppt.zip" --chapter 5 --section-minutes 10
    python -m backend.cli --ppt "data/ppt.zip" --chapter 5 --speech-rate 180

    # 2c) 只要讲义，不要讲稿（省一次逐页调用）
    python -m backend.cli --ppt "data/ppt.zip" --chapter 1 --no-script

    # 2d) 讲稿 → 逐页音频（联网；默认千问「墨讲师」，要阿里云百炼的 Key）
    python -m backend.cli --ppt "data/ppt.zip" --chapter 1 --tts
    python -m backend.cli --ppt "data/ppt.zip" --chapter 1 --tts --voice qwen:Neil
    python -m backend.cli --ppt "data/ppt.zip" --chapter 1 --tts --voice zh-CN-YunxiNeural   # edge-tts，免费

    # 3) 只跑指定页码范围（调提示词时用，省钱）
    python -m backend.cli --ppt "data/ppt.zip" --chapter 1 --pages 1-10

    # 4) 断点续跑：中断后重跑同一条命令即可，已完成的页会自动跳过
    python -m backend.cli --ppt "data/ppt.zip" --chapter 1 --quality-check

    # 5) 只重跑某几页（比如教师改了第 12、13 页的原文）
    python -m backend.cli --ppt "data/ppt.zip" --chapter 1 --regen-pages 12,13

    # 6) 忽略缓存，全部重来
    python -m backend.cli --ppt "data/ppt.zip" --chapter 1 --no-resume

    # 7) 已有渲染图，跳过 PPT 转换（不需要装 Office）
    python -m backend.cli --images "data/勘察产物/样例-第1章渲染图" `
                          --text-json "data/勘察产物/structure_raw.json"

    # 8) 效果对比实验
    python -m backend.cli --ppt "data/ppt.zip" --chapter 1 --skip-vision
    python -m backend.cli --ppt "data/ppt.zip" --chapter 1 --no-coherence
    python -m backend.cli --ppt "data/ppt.zip" --chapter 1 --force-vision

依赖
----
必需：无（只用 Python 标准库）。
可选：pywin32 / python-pptx / Pillow，见 requirements.txt。
"""

from __future__ import annotations

import argparse
import inspect
import json
import re
import sys
import time
from pathlib import Path

# Windows 控制台默认 GBK，输出中文/符号会炸。
# 按行刷新：界面起的任务把输出重定向到日志文件，文件上的 stdout 默认整块缓冲，
# 「[阶段①]」「[TTS]」「[视频]」这些标题要等攒满一块或进程结束才落盘——
# 任务页的阶段因此一直显示「启动中」（进度行走 stderr，不缓冲，所以只有进度在动）。
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", line_buffering=True)  # type: ignore[union-attr]
    except Exception:
        pass

# 允许直接 `python backend/cli.py` 运行（把 src/ 加进 sys.path）
_SRC = Path(__file__).resolve().parent / "src"
if _SRC.is_dir() and str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from lectio import io as ta_io                                    # noqa: E402
from lectio import knowledge as ta_knowledge                      # noqa: E402
from lectio import pacing                                         # noqa: E402
from lectio import paths                                          # noqa: E402
from lectio import prompts as ta_prompts                          # noqa: E402
from lectio import providers as ta_providers                      # noqa: E402
from lectio import source_text as ta_source_text                  # noqa: E402
from lectio import store as ta_store                              # noqa: E402
from lectio import ppt as ta_ppt                                  # noqa: E402
from lectio import subtitle as ta_subtitle                        # noqa: E402
from lectio import tts as ta_tts                                  # noqa: E402
from lectio import video as ta_video                              # noqa: E402
from lectio.cache import Cache, source_fingerprint                # noqa: E402
from lectio.config import (                                       # noqa: E402
    API_KEY_ENV,
    DEFAULT_BASE_URL,
    DEFAULT_TEXT_MODEL,
    DEFAULT_VISION_MODEL,
    VISION_REQUIRED_CHARS,
    RunConfig,
)
from lectio.pacing import (                                       # noqa: E402
    CHAPTER_TARGET_MINUTES,
    CHARS_PER_MIN,
    DEFAULT_SECTION_LEVEL,
    SECTION_TARGET_MINUTES,
)
from lectio.tts import (                                          # noqa: E402
    DEFAULT_CONCURRENCY as DEFAULT_TTS_CONCURRENCY,
    DEFAULT_RATE as DEFAULT_TTS_RATE,
    DEFAULT_VOICE,
)
from lectio.video import (                                        # noqa: E402
    DEFAULT_CRF,
    DEFAULT_FPS,
    DEFAULT_SUBTITLE_STYLE,
    SUBTITLE_BOTH,
    SUBTITLE_BURN,
    SUBTITLE_MODES,
    describe_ffmpeg,
)
from lectio.llm import BudgetExceeded, LLMClient, REASONING_EFFORTS                   # noqa: E402
from lectio.models import RunReport, Slide                          # noqa: E402
from lectio.pipeline import (                                     # noqa: E402
    FatalStageError,
    SCRIPT_CHECK_STAGE,
    audit_pacing,
    run_pipeline,
    summarize,
    warn_if_all_failed,
)
from lectio.quality import run_quality_check                      # noqa: E402
from lectio.textutil import parse_page_spec                       # noqa: E402


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="ppt2notes",
        description="PPT → 讲义 + 口播讲稿（按节控时 + 质量自检 + 断点续跑）",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )

    src = ap.add_mutually_exclusive_group(required=False)
    src.add_argument("--ppt", help="PPT 文件，或含课件的 ppt.zip")
    src.add_argument("--images", help="已有的渲染图目录（跳过 PPT 转换）")
    src.add_argument("--tts-only",
                     help="只做 TTS：从已有产物目录（含 讲稿/page_*.md）合成音频。"
                          "不需要 API Key，也不碰模型 —— 对标 slides-to-video 的 make audio")

    ap.add_argument("--chapter", type=int, default=1, help="章节号，默认 1")
    ap.add_argument("--pages", help="页码范围，如 1-10 或 3,5,8")
    ap.add_argument("--text-json", help="结构 JSON（配合 --images 使用，提供文字层）")

    ap.add_argument("--out", default="output",
                    help="输出目录，默认 <仓库根>/output")
    ap.add_argument("--work", default=None,
                    help="中间产物目录，默认 <仓库根>/.work/ch<章节号>")
    ap.add_argument("--renderer", default=None,
                    choices=("auto", "powerpoint", "wps", "libreoffice", "builtin"),
                    help="PPT 转图通道。auto（默认）按 PowerPoint → WPS → LibreOffice → 内置 PDF 转换 的顺序，"
                         "用不了或失败就自动换下一个；"
                         f"不给就看环境变量 {ta_ppt.RENDERER_ENV}")

    # 这四项不给就按「界面保存的配置 > 环境变量 > 内置默认值」取（见 providers.resolve）
    ap.add_argument("--api-key", default=None,
                    help=f"API Key。不给就用设置页保存的，再没有就读环境变量 {API_KEY_ENV}")
    ap.add_argument("--base-url", default=None,
                    help=f"服务地址。不给就用设置页保存的，再没有就是 {DEFAULT_BASE_URL}")
    ap.add_argument("--vision-model", default=None,
                    help=f"读图模型，内置默认 {DEFAULT_VISION_MODEL}")
    ap.add_argument("--text-model", default=None,
                    help=f"文本模型，内置默认 {DEFAULT_TEXT_MODEL}")
    ap.add_argument("--no-speech-normalize", action="store_true",
                    help="不生成朗读稿（讲稿里的算式、符号原样送语音合成）")
    ap.add_argument("--no-contract-retry", action="store_true",
                    help="输出不合规则时不重写（默认会带着违规原因让模型重写一次）")
    ap.add_argument("--budget-cny", type=float, default=None,
                    help="这次运行最多花多少元（按单价表估算）。到了就停，退出码 4；"
                         "已完成的页在缓存里，调高上限再跑会接着做")
    ap.add_argument("--run-id", default=None,
                    help="这次运行在成本账本里的编号（任务中心起的任务会自动带上）")
    ap.add_argument("--workers", type=int, default=4, help="并发数，默认 4")
    ap.add_argument("--max-tokens", type=int, default=0, dest="max_tokens_floor",
                    help="所有请求的 max_tokens 下限。用推理模型（如 deepseek-flash）"
                         "时必须给足，否则正文会被思考 token 挤空；建议 4000")
    ap.add_argument("--reasoning-effort", choices=REASONING_EFFORTS, default=None,
                    help="推理模型的思考档位 low/high/max。档位越低越省钱越快，"
                         "默认用服务端设置（实测 DeepSeek 是 high）")
    ap.add_argument("--thinking", choices=("auto", "on", "off"), default=None,
                    help="思考开关。off = 明确关掉思考（发 thinking.type=disabled）。"
                         "注意 --reasoning-effort low 关不掉思考：实测 deepseek-flash 下"
                         "输出 token 的 87%% 仍是思考，照价收费。auto = 不发这个字段。"
                         "不给就用设置页里这家服务商的设置，再没有就是 auto")

    ap.add_argument("--dry-run", action="store_true",
                    help="只抽取文字层，不调用模型（不需要 Key）；.pptx 与标准 .ppt 不启动 Office、不出图")
    ap.add_argument("--render", action="store_true",
                    help="和 --dry-run 一起用：把每页也渲染成图片（要启动 Office），仍然不调用模型。"
                         "导入课件后「渲染课件画面」用的就是它")
    ap.add_argument("--skip-vision", action="store_true",
                    help="完全不调用视觉模型，只用文字层（效果对比用）")
    ap.add_argument("--force-vision", action="store_true",
                    help="所有页面都调用视觉模型")
    ap.add_argument("--no-coherence", action="store_true",
                    help="跳过阶段③ 衔接优化（效果对比用）")
    ap.add_argument("--quiet", action="store_true", help="少打印")

    # ---- 断点续跑
    ap.add_argument("--no-resume", action="store_true",
                    help="忽略已有缓存，全部重新生成")
    ap.add_argument("--regen-pages",
                    help="只重跑这些页（丢弃它们的全部缓存），如 12,13 或 5-8")
    ap.add_argument("--retry-failed", action="store_true",
                    help="重试上次失败的页（默认不重试，避免反复烧 API）")

    # ---- 质量自检
    ap.add_argument("--quality-check", action="store_true",
                    help="生成后做质量自检，输出「待复核清单.md」")
    ap.add_argument("--quality-pages",
                    help="只对指定页做质量自检，如 1-10")

    # ---- 阶段④ 口播讲稿（语速预算）
    ap.add_argument("--no-script", action="store_true",
                    help="不生成口播讲稿（只出讲义，省一次逐页调用）")
    ap.add_argument("--section-minutes", type=float, default=None,
                    help=f"单个小节的目标上限（分钟），默认 {SECTION_TARGET_MINUTES:g}")
    ap.add_argument("--chapter-minutes", type=float, default=None,
                    help=f"整章目标时长（分钟），默认 {CHAPTER_TARGET_MINUTES:g}"
                         f"（一个 PPT 一堂课）。小节数多时它会压低单节预算")
    ap.add_argument("--section-level", type=int, default=None, choices=(1, 2, 3, 4),
                    help="按几级分组控时：1=章 2=节(4.1) 3=小节(4.1.1) 4=按知识点，"
                         "默认 2；已经生成过的章沿用上一次的设置")
    ap.add_argument("--speech-rate", type=float, default=None,
                    help=f"口播语速（字/分钟），默认 {CHARS_PER_MIN:g}；"
                         f"教师反馈讲超了就用实测值覆盖")
    ap.add_argument("--fill-to-budget", action="store_true",
                    help="讲得比预算短 15%% 以上的页让模型补写一次（默认不补：时长是上限，"
                         "补出来的多半是课件里没有的内容）")

    # ---- TTS（讲稿 → 逐页音频）
    ap.add_argument("--tts", action="store_true",
                    help="把讲稿逐页合成成音频（联网；默认千问语音合成，要阿里云百炼的 Key）")
    ap.add_argument("--voice", default="",
                    help=f"音色。不传就用「设置 → 模型服务 → 语音合成」那家的默认音色"
                         f"（阿里云百炼是千问「墨讲师」{DEFAULT_VOICE}，DeepSeek 是 stella）；"
                         f"qwen: 开头的是千问音色（见 lectio/tts_qwen.py 的 VOICES），stella / tide 是 DeepSeek 的女声 / 男声，"
                         f"这两种计费、不能调语速，音色和分配的那家要对得上；"
                         f"其余当 edge-tts 音色（免费，如 zh-CN-XiaoxiaoNeural），用 --list-voices 看全部候选")
    ap.add_argument("--list-voices", nargs="?", const="zh", default=None,
                    metavar="LOCALE",
                    help="列出可用音色（默认只看中文；传 all 看全部）。需要联网")
    ap.add_argument("--tts-rate", default=DEFAULT_TTS_RATE,
                    # 注意：argparse 会对 help 做 % 格式化，这里的 % 必须写成 %%
                    help="TTS 语速，如 +10%% / -5%%（默认 +0%%，即原速）")
    ap.add_argument("--tts-concurrency", type=int, default=DEFAULT_TTS_CONCURRENCY,
                    help=f"TTS 并发数，默认 {DEFAULT_TTS_CONCURRENCY}")
    ap.add_argument("--pronounce", action="store_true",
                    help="套用 assets/pronunciation.json 的缩写替换表"
                         "（H.264 → H two six four 之类，需人耳试听后决定）")

    # ---- 视频（逐页片段 + 拼接）
    ap.add_argument("--video", action="store_true",
                    help="合成音频后接着拼视频（需要 ffmpeg）")
    ap.add_argument("--then-video", action="store_true",
                    help="配合 --tts-only：音频做完接着拼视频（只重做变了的片段；还没有成片时跳过）")
    ap.add_argument("--video-only",
                    help="只拼视频：从已有产物目录读 audio/ 与 report.json 里的图片路径")
    ap.add_argument("--video-images",
                    help="配合 --video-only：渲染图目录（report.json 里没有图片路径时用）")
    ap.add_argument("--fps", type=int, default=DEFAULT_FPS,
                    help=f"视频帧率，默认 {DEFAULT_FPS}")
    ap.add_argument("--crf", type=int, default=DEFAULT_CRF,
                    help=f"x264 质量，越小越清晰越大，默认 {DEFAULT_CRF}")
    ap.add_argument("--video-encoder", choices=ta_video.ENCODER_CHOICES,
                    default=ta_video.DEFAULT_VIDEO_ENCODER,
                    help="视频编码器：libx264=CPU（默认）；auto=有 GPU 编码器且试编成功就用"
                         "（NVENC → QSV → AMF），否则退回 x264；nvenc/qsv/amf=点名，"
                         "试编不过同样退回 x264。换编码器会让片段全部重编")
    ap.add_argument("--subtitle-mode", choices=SUBTITLE_MODES, default=SUBTITLE_BURN,
                    help="字幕怎么加：burn=一步烧进画面（默认，学习通/微信等兼容，省二次封装且无双层叠字）；"
                         "both=烧进画面 + 另挂软字幕；soft=只挂软字幕，不重编码，"
                         "几秒钟但很多播放器不显示；none=不加。"
                         "字幕文件本身总会生成")
    ap.add_argument("--no-subtitles", action="store_true",
                    help="连字幕文件也不生成")
    ap.add_argument("--subtitle-style", default=DEFAULT_SUBTITLE_STYLE,
                    metavar="FORCE_STYLE",
                    help="烧字幕的样式（libass force_style），传 none 用默认样式。"
                         f"默认：{DEFAULT_SUBTITLE_STYLE}")
    ap.add_argument("--no-chapter-video", action="store_true",
                    help="只生成分页片段与知识点短视频，不合并整章 video.mp4")
    ap.add_argument("--title-bar", action="store_true",
                    help="在视频画面顶部叠加课程章节与当前知识点标题条")
    ap.add_argument("--min-kp-seconds", type=float, default=60.0,
                    help="知识点独立成片的最短秒数，不足时同节相邻合并，默认 60 秒")

    # ---- 单页片段导出
    ap.add_argument("--clip-only", metavar="DIR",
                    help="只导出单页讲解片段：读已有产物，不重新编码")
    ap.add_argument("--clip-pages", default="", metavar="PAGES",
                    help="要导出的页码，如 5,6,12 或 5-8；默认全部")

    return ap


def check_environment(quiet: bool = False) -> None:
    """启动时检查可选依赖，缺失就明确告知会降级成什么样。"""
    missing = ta_ppt.describe_missing()
    if missing and not quiet:
        print("环境检查：")
        for m in missing:
            print(f"  ! {m}")
        print("  安装：pip install -r 代码/backend/requirements.txt\n")


def _clip_pages(slides, audio, out_dir: Path) -> list[dict]:
    """把「幻灯片图片 + 该页音频 + 音频时长」配成片段清单。

    配对靠**页码**：`page_007.png` ↔ `page_007.mp3`，
    避免用列表下标配对时因为跳过空页而错位。
    """
    by_page = {p.page: p for p in audio.pages}
    rows: list[dict] = []
    for s in slides:
        got = by_page.get(s.index)
        if got is None or got.error or not got.path:
            continue
        rows.append({
            "page": s.index,
            "image": s.image_path,
            "audio": got.path,
            "seconds": got.seconds,
        })
    return rows


def _maybe_render_knowledge_videos(
    out_dir: Path,
    verbose: bool = True,
    min_seconds: float = 60.0,
) -> list[dict]:
    """合成视频片段后，若已有带页码的知识点或章节且支持微课切分，自动无损切出 `videos/kp_*.mp4`。"""
    render_fn = getattr(ta_video, "render_knowledge_videos", None)
    if not callable(render_fn):
        return []
    kp_data = ta_knowledge.load(out_dir)
    sections = (kp_data.get("sections") or []) if isinstance(kp_data, dict) else []
    has_paged_points = any(
        pt.get("pages")
        for sec in sections
        for pt in (sec.get("points") or [])
    )
    has_paged_sections = any(sec.get("pages") for sec in sections)
    if not (has_paged_points or has_paged_sections):
        return []
    try:
        params = inspect.signature(render_fn).parameters
        supports_min = "min_seconds" in params or any(
            p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()
        )
        items = (
            render_fn(out_dir, kp_data, min_seconds=min_seconds)
            if supports_min
            else render_fn(out_dir, kp_data)
        ) or []
    except Exception as e:
        print(f"   ⚠️ 知识点微课切分未完成：{e}", file=sys.stderr)
        return []
    if items:
        print(f"✅ 知识点微课：已切分 {len(items)} 段")
    return list(items)


def _run_video_only(args, verbose: bool) -> int:
    """只拼视频：读已有产物目录里的音频与图片，不需要 API Key。"""
    out_dir = paths.resolve_output(args.video_only)
    if not out_dir.is_dir():
        print(f"找不到产物目录：{out_dir}", file=sys.stderr)
        return 2

    manifest = out_dir / "audio" / "manifest.json"
    if not manifest.exists():
        print(f"目录里没有音频清单：{manifest}\n"
              f"   先跑一次 TTS（python -m backend.cli --tts-only \"{out_dir}\"）再回来。",
              file=sys.stderr)
        return 2
    items = json.loads(manifest.read_text(encoding="utf-8")).get("items", {})

    # 图片路径优先从 report.json 里读（生成时就记下了），没有再用 --video-images。
    # 记的是绝对路径：数据目录搬过家时换算到新位置（`paths.relocate`）
    images: dict[int, str] = {}
    report_path = out_dir / "report.json"
    if report_path.exists():
        for p in json.loads(report_path.read_text(encoding="utf-8")).get("pages", []):
            if p.get("image_path"):
                images[int(p["index"])] = paths.relocated_str(p["image_path"])
    if not images and args.video_images:
        img_dir = paths.resolve_input(args.video_images)
        for f in sorted(img_dir.glob("Slide*.png")) or sorted(img_dir.glob("*.png")):
            m = re.search(r"(\d+)", f.stem)
            if m:
                images[int(m.group(1))] = str(f)

    if not images:
        print("拿不到每页的图片路径。用 --video-images <渲染图目录> 指定，"
              "或确认 report.json 里有 image_path。", file=sys.stderr)
        return 2

    rows = []
    for key, entry in sorted(items.items(), key=lambda kv: int(kv[0])):
        page = int(key)
        audio_path = out_dir / "audio" / (entry.get("file") or f"page_{page:03d}.mp3")
        if page not in images or not audio_path.exists():
            continue
        rows.append({"page": page, "image": images[page], "audio": str(audio_path),
                     "seconds": float(entry.get("seconds") or 0.0),
                     "cues": entry.get("cues") or []})

    if not rows:
        print("没有可拼接的页面（音频与图片没配上）。", file=sys.stderr)
        return 2

    # 字幕：从 manifest 里的逐句时间重建，不用重新合成
    subs = None
    if not args.no_subtitles:
        if any(r["cues"] for r in rows):
            subs = _make_subtitles(rows, out_dir, out_dir.name, args, verbose)
        elif verbose:
            print("   提示：音频清单里没有逐句时间，跳过字幕。"
                  "重新跑一次 TTS 就会有（python -m backend.cli --tts-only ...）")

    merge_full = not getattr(args, "no_chapter_video", False)
    if verbose:
        print(f"章节：{out_dir.name}｜可拼接 {len(rows)} 页")
        step_label = "逐页片段 + 拼接" if merge_full else "逐页片段（跳过整章合并）"
        print(f"\n[视频] {step_label}（{describe_ffmpeg()}）...")
    try:
        report = ta_video.render_video(
            rows, out_dir, fps=args.fps, crf=args.crf,
            subtitle_mode=args.subtitle_mode,
            subtitle_dir=(subs["subtitle_dir"] if subs else None),
            all_srt=(subs["srt"] if subs else None),
            subtitle_style=args.subtitle_style,
            encoder=args.video_encoder,
            verbose=verbose,
            merge_full=merge_full,
            title_bar=getattr(args, "title_bar", False),
            chapter_title=out_dir.name)
    except RuntimeError as e:
        print(f"\n❌ {e}", file=sys.stderr)
        return 3

    if not merge_full:
        (out_dir / "video.mp4").unlink(missing_ok=True)
    written = ta_io.write_video(report, out_dir.name, out_dir)
    if report.output:
        print(f"\n✅ 视频完成：{written['video']}")
        print(f"   时长 {pacing.format_time(report.total_seconds)}，"
              f"{report.size_bytes / 1048576:.1f} MB，"
              f"片段 {len(report.clips)} 个（复用 {report.cached_clips} 个），"
              f"耗时 {report.seconds:.1f}s")
    else:
        ok_count = sum(1 for c in report.clips if not c.error and c.path)
        print(f"\n✅ 分页片段完成：共 {ok_count}/{len(report.clips)} 个"
              f"（复用 {report.cached_clips} 个，已跳过整章合并），"
              f"时长 {pacing.format_time(report.total_seconds)}，"
              f"耗时 {report.seconds:.1f}s")
    print(f"   视频清单：{written['video_md']}")
    if report.failed_pages:
        pages = "、".join(str(p) for p in report.failed_pages)
        print(f"   ⚠️ {len(report.failed_pages)} 页没做成片段：第 {pages} 页")
    if any(not c.error and c.path for c in report.clips):
        _maybe_render_knowledge_videos(
            out_dir, verbose, min_seconds=getattr(args, "min_kp_seconds", 60.0)
        )
    return 0


def _make_subtitles(audio_pages, out_dir: Path, title: str, args,
                    verbose: bool) -> dict:
    """写字幕文件，返回 write_subtitles 的结果（含 all.srt 路径）。"""
    result = ta_subtitle.write_subtitles(audio_pages, out_dir)
    md_path = Path(out_dir) / "字幕清单.md"
    md_path.write_text(
        ta_subtitle.render_markdown(result, title, audio_pages), encoding="utf-8")
    result["subtitle_md"] = md_path
    if verbose:
        print(f"   字幕：{result['srt']}（{result['count']} 条）")
    return result


def _run_clip_only(args, verbose: bool) -> int:
    """只导出单页讲解片段：不重新编码，读已有产物。"""
    out_dir = paths.resolve_output(args.clip_only)
    if not out_dir.is_dir():
        print(f"找不到产物目录：{out_dir}", file=sys.stderr)
        return 2

    manifest = out_dir / "audio" / "manifest.json"
    if not manifest.exists():
        print(f"目录里没有音频清单：{manifest}\n"
              f"   先跑一次 TTS 和视频，再来导单页片段。", file=sys.stderr)
        return 2
    items = json.loads(manifest.read_text(encoding="utf-8")).get("items", {})

    # 每页在成片里的起始时间 = 前面各页时长累加
    timeline: dict[int, tuple[float, float]] = {}
    cursor = 0.0
    for key in sorted(items, key=int):
        seconds = float(items[key].get("seconds") or 0.0)
        timeline[int(key)] = (cursor, seconds)
        cursor += seconds

    wanted = _parse_pages(args.clip_pages)
    if wanted:
        missing = [p for p in wanted if p not in timeline]
        if missing:
            print(f"这些页没有音频，导不出来：{missing}", file=sys.stderr)
        wanted = [p for p in wanted if p in timeline]
    else:
        wanted = sorted(timeline)
    if not wanted:
        print("没有可导出的页面。", file=sys.stderr)
        return 2

    clip_dir = out_dir / "单页片段"
    clip_dir.mkdir(parents=True, exist_ok=True)
    video_path = out_dir / "video.mp4"

    if verbose:
        print(f"章节：{out_dir.name}｜导出 {len(wanted)} 页讲解片段（不重新编码）")

    exports: list[ta_video.PageExport] = []
    for page in wanted:
        start, seconds = timeline[page]
        got = ta_video.export_page_clip(
            page=page, start=start, seconds=seconds,
            target=clip_dir / f"第{page:03d}页.mp4",
            video=video_path,
            clip=out_dir / "clips" / f"clip_{page:03d}.mp4",
            srt=(out_dir / "subtitle" / f"page_{page:03d}.srt"
                 if not args.no_subtitles else None),
        )
        exports.append(got)

    md_path = clip_dir / "清单.md"
    md_path.write_text(
        ta_video.render_clip_markdown(exports, out_dir.name, out_dir),
        encoding="utf-8")

    ok = [e for e in exports if not e.error]
    failed = [e for e in exports if e.error]
    print(f"\n✅ 导出完成：{len(ok)} 个片段 → {clip_dir}")
    if ok:
        total = sum(e.seconds for e in ok)
        print(f"   合计 {pacing.format_time(total)}，"
              f"共 {sum(e.size_bytes for e in ok) / 1048576:.1f} MB")
        for e in ok[:5]:
            print(f"   第 {e.page:>3} 页  {Path(e.path).name}  "
                  f"{pacing.format_time(e.seconds)}  "
                  f"{e.size_bytes / 1048576:.1f} MB  （{e.source}）")
        if len(ok) > 5:
            print(f"   …其余 {len(ok) - 5} 个见清单")
    print(f"   清单：{md_path}")
    if failed:
        pages = "、".join(str(e.page) for e in failed)
        print(f"   ⚠️ {len(failed)} 页失败：第 {pages} 页")
    return 0


def _parse_pages(text: str) -> list[int]:
    """解析 `--clip-pages 5,6,12` 或 `5-8`。"""
    out: list[int] = []
    for part in (text or "").replace("，", ",").split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            a, _, b = part.partition("-")
            try:
                out.extend(range(int(a), int(b) + 1))
            except ValueError:
                continue
        else:
            try:
                out.append(int(part))
            except ValueError:
                continue
    return sorted(set(out))


def _has_edge_tts() -> bool:
    try:
        import edge_tts  # noqa: F401
        return True
    except ImportError:
        return False


def _tts_synth(args, client: LLMClient | None, run_id: str, title: str):
    """按音色挑合成引擎：`qwen:` 开头走千问语音合成，`stella` / `tide` 走 DeepSeek 官方语音合成（都计费），其余走 edge-tts。

    计费的两家用「模型分配 → 语音合成」那家的 Key（`providers.tts_endpoint`），音色和那家对不上就报错，不偷偷换。
    没指定音色时用那家的默认音色，并写回 `args.voice`。

    返回 (合成函数或 None, 报错文字)。None 表示用 edge-tts（`run_tts` 的默认）。
    计费的花费记进 `client`（和模型调用同一本账、同一个费用上限）；
    只合成音频时没有现成的客户端，就新建一个只用来记账的。
    """
    endpoint = ta_providers.tts_endpoint()
    if not (args.voice or "").strip():
        # 没指定音色：用「模型分配 → 语音合成」那家的默认音色（音频清单里记的就是这个）
        if not endpoint["engine"]:
            return None, ta_providers.tts_problem(endpoint, "")
        if endpoint["engine"] == "openai":
            from lectio import tts_openai
            args.voice = (ta_providers.default_voice("openai")
                          or tts_openai.default_voice_for(str(endpoint.get("url") or ""), str(endpoint.get("model") or "")))
        else:
            args.voice = ta_providers.default_voice(endpoint["engine"]) or ta_tts.ENGINE_DEFAULT_VOICE[endpoint["engine"]]
    engine = ta_tts.engine_of(args.voice)
    if engine == "edge":
        if not _has_edge_tts():
            return None, "TTS 需要 edge-tts。安装：pip install edge-tts"
        return None, ""
    problem = ta_providers.tts_problem(endpoint, engine)
    if problem:
        return None, problem
    key, url = endpoint["key"], endpoint["url"]
    if client is None:
        def record(call: dict) -> None:
            ta_store.record_call(call, run_id=run_id, course=title)
        client = LLMClient(key, budget_cny=args.budget_cny, recorder=record)
    try:
        if engine == "qwen":
            from lectio import tts_qwen
            synth = tts_qwen.make_synth(key, url, before=client.check_budget, after=client.charge)
        elif engine == "openai":
            from lectio import tts_openai
            synth = tts_openai.make_synth(
                key, url,
                model=str(endpoint.get("model") or tts_openai.DEFAULT_MODEL),
                before=client.check_budget, after=client.charge,
            )
        else:
            from lectio import tts_deepseek
            synth = tts_deepseek.make_synth(key, url, before=client.check_budget, after=client.charge)
    except Exception as e:
        return None, str(e)
    return synth, ""


def _tts_label(args) -> str:
    engine = ta_tts.engine_of(args.voice)
    if engine == "qwen":
        from lectio import tts_qwen
        label = tts_qwen.voice_label(args.voice)
        if tts_qwen.is_legacy_voice(args.voice):
            return (f"音色 {label}，千问语音合成（{tts_qwen.LEGACY_MODEL_NAME}），"
                    f"每万计费字符 ¥{tts_qwen.LEGACY_CNY_PER_10K:g}，不能调语速")
        rate_val = tts_qwen.parse_rate(getattr(args, "tts_rate", ""))
        rate_txt = f"，语速 {rate_val:g}x" if rate_val is not None else ""
        return (f"音色 {label}，千问语音合成（{tts_qwen.MODEL_NAME}），"
                f"按 Token 计费（输入 ¥{tts_qwen.INPUT_CNY_PER_1M:g}/输出 ¥{tts_qwen.OUTPUT_CNY_PER_1M:g} 每百万）{rate_txt}")
    if engine == "openai":
        from lectio import tts_openai
        ep = ta_providers.tts_endpoint()
        model = str(ep.get("model") or tts_openai.DEFAULT_MODEL)
        label = tts_openai.voice_label(args.voice)
        rate_val = tts_openai.parse_rate(getattr(args, "tts_rate", ""))
        rate_txt = f"，语速 {rate_val:g}x" if rate_val is not None else ""
        return f"音色 {label}，OpenAI 兼容语音合成（{model}）{rate_txt}"
    if engine == "deepseek":
        from lectio import tts_deepseek
        return (f"音色 {tts_deepseek.VOICES.get(args.voice, args.voice)}，DeepSeek 官方语音合成，"
                f"每万计费字符 ¥{tts_deepseek.CNY_PER_10K:g}，不能调语速")
    return f"音色 {args.voice}，语速 {args.tts_rate}"


def _first_audio_error(report) -> str:
    for p in getattr(report, "pages", ()) or ():
        err = str(getattr(p, "error", "") or "").strip()
        if err:
            return err
    return ""


def _all_audio_failed(report) -> bool:
    pages = list(getattr(report, "pages", ()) or ())
    return bool(pages) and all(bool(getattr(p, "error", "")) or not getattr(p, "path", "") for p in pages)


def _run_tts_only(args, verbose: bool) -> int:
    """只做 TTS：读已有产物目录里的逐页讲稿，合成音频。

    对标 slides-to-video 的 `make audio`（speaker-note/ → audio/）。
    好处是音频这一步可以独立重跑，不用把四个生成阶段再走一遍，
    也不需要文本模型的 API Key（千问、DeepSeek 语音合成各要自家的 Key；edge-tts 音色不用）。
    """
    out_dir = paths.resolve_output(args.tts_only)
    if not out_dir.is_dir():
        print(f"找不到产物目录：{out_dir}", file=sys.stderr)
        return 2

    page_files = sorted((out_dir / "讲稿").glob("page_*.md"))
    if not page_files:
        print(f"目录里没有逐页讲稿：{out_dir / '讲稿' / 'page_*.md'}\n"
              f"   先跑一次生成（python -m backend.cli --ppt ... --chapter N）再回来。",
              file=sys.stderr)
        return 2

    run_id = args.run_id or f"cli-{time.strftime('%Y%m%d-%H%M%S')}"
    synth, problem = _tts_synth(args, None, run_id, out_dir.name)
    if problem:
        print(problem, file=sys.stderr)
        return 3

    # 朗读稿只在讲稿没动过时使用：教师改了某一页的讲稿，就念他改的那一版
    speech = ta_io.load_speech_texts(out_dir)
    slides = []
    for f in page_files:
        m = re.search(r"page_(\d+)\.md$", f.name)
        if not m:
            continue
        script = f.read_text(encoding="utf-8")
        item = speech.get(int(m.group(1))) or {}
        fresh = bool(item) and item.get("src") == ta_prompts.fingerprint(script)
        slides.append(Slide(index=int(m.group(1)), script=script,
                            script_tts=item["text"] if fresh else ""))

    title = out_dir.name
    inherit_pacing_args(args, out_dir, verbose)
    if verbose:
        print(f"章节：{title}｜逐页讲稿 {len(slides)} 页")
        print(f"\n[TTS] 逐页合成音频（{_tts_label(args)}）...")

    only = parse_page_spec(args.pages) if args.pages else None
    if only is not None:
        known = {s.index for s in slides}
        if not only & known:
            print(f"--pages {args.pages} 没有匹配到任何页。", file=sys.stderr)
            return 2
        if verbose:
            print(f"  只合成第 {'、'.join(str(p) for p in sorted(only & known))} 页，其余页沿用已有音频")

    # 若随后还要生成视频且不是单页无视频场景，在 TTS 期间后台并行预编码已完成页的 MP4 片段
    will_video = bool(getattr(args, "video", False)) or (
        bool(args.then_video)
        and ((out_dir / "video.mp4").exists() or (out_dir / "videos" / "manifest.json").exists())
    )
    clip_pipe = None
    if will_video:
        images_map: dict[int, str] = {}
        report_path = out_dir / "report.json"
        if report_path.exists():
            try:
                for p in json.loads(report_path.read_text(encoding="utf-8")).get("pages", []):
                    if p.get("image_path"):
                        images_map[int(p["index"])] = paths.relocated_str(p["image_path"])
            except Exception:
                pass
        if images_map:
            clip_pipe = ta_video.AsyncClipPipeline(
                out_dir,
                images_map,
                fps=args.fps,
                crf=args.crf,
                subtitle_mode=ta_video.SUBTITLE_NONE if args.no_subtitles else args.subtitle_mode,
                subtitle_style=args.subtitle_style,
                encoder=args.video_encoder,
                title_bar=getattr(args, "title_bar", False),
                chapter_title=title,
            )

    try:
        report = ta_tts.run_tts(
            slides, out_dir,
            voice=args.voice, rate=args.tts_rate,
            concurrency=args.tts_concurrency,
            pronounce=args.pronounce,
            assumed_speech_rate=args.speech_rate,
            synth=synth,
            verbose=verbose,
            only_pages=only,
            on_page_ready=(clip_pipe.submit if clip_pipe is not None else None))
    except BudgetExceeded as e:
        if clip_pipe is not None:
            clip_pipe.finish(cancel=True)
        print(f"\n⏹ {e}，已停。已合成的页记在音频清单里，调高上限再跑会接着合成。", file=sys.stderr)
        return EXIT_BUDGET
    except BaseException:
        if clip_pipe is not None:
            clip_pipe.finish(cancel=True)
        raise
    if clip_pipe is not None:
        clip_pipe.finish(cancel=bool(getattr(report, "aborted_reason", "")))
    written = ta_io.write_audio(report, title, out_dir)

    aborted_reason = str(getattr(report, "aborted_reason", "") or "")
    if aborted_reason:
        print(
            f"\n⏹ 音频合成提前停止（已完成 {len(report.pages) - len(report.failed_pages)}/{len(report.pages)} 页）：{aborted_reason}",
            file=sys.stderr,
        )
        print(f"   音频清单：{written['audio_md']}（已完成的页已保存，修复配置后重跑可续接）", file=sys.stderr)
        return 1

    if _all_audio_failed(report):
        first_err = _first_audio_error(report)
        err_suffix = f"：{first_err}" if first_err else ""
        print(f"\n❌ 音频合成全部失败（共 {len(report.pages)} 页）{err_suffix}", file=sys.stderr)
        print(f"   音频清单：{written['audio_md']}", file=sys.stderr)
        return 1

    subs = None
    if not args.no_subtitles:
        subs = _make_subtitles(report.pages, out_dir, title, args, verbose)

    print(f"\n✅ 音频完成：{len(report.pages)} 页，合计 "
          f"{pacing.format_time(report.total_seconds)}"
          f"（复用 {report.cached_pages} 页，耗时 {report.seconds:.1f}s）")
    print(f"   音频目录：{written['audio_dir']}/")
    print(f"   音频清单：{written['audio_md']}")
    if subs:
        print(f"   字幕清单：{subs['subtitle_md']}")
    hint = ta_tts.calibration_hint(report, args.speech_rate)
    if hint:
        print(f"   {hint}")
    if report.failed_pages:
        pages = "、".join(str(p) for p in report.failed_pages)
        first_err = _first_audio_error(report)
        err_suffix = f"；原因：{first_err}" if first_err else ""
        print(f"   ⚠️ {len(report.failed_pages)} 页失败：第 {pages} 页{err_suffix}（重跑同一条命令即可重试）")
        if only is not None and only & set(report.failed_pages):
            return 1                    # 点名要合成的页没成：让任务显示失败，别接着拼视频

    if getattr(args, "video", False):
        args.video_only = str(out_dir)
        return _run_video_only(args, verbose)

    if args.then_video:
        has_chapter_video = (out_dir / "video.mp4").exists()
        has_kp_manifest = (out_dir / "videos" / "manifest.json").exists()
        if not has_chapter_video and not has_kp_manifest:
            if verbose:
                print("\n还没有合成过视频，这次只更新了音频。")
            return 0
        if not has_chapter_video and has_kp_manifest:
            args.no_chapter_video = True
        args.video_only = str(out_dir)
        return _run_video_only(args, verbose)
    return 0


def inherit_pacing_args(args, out_dir: Path, verbose: bool = True) -> None:
    """没在命令行给的时长参数，沿用这门课上一次生成时的设置。

    踩过：老师在界面上按 40 分钟生成了讲稿、合成了音频，之后一次没带时长参数的续跑
    按默认的 90 分钟算预算，把 26 页讲稿判成过期并重写了——和已有的音频对不上。
    没有上一次（第一次生成）才用内置默认值；想改就显式给参数。
    """
    try:
        last = json.loads((Path(out_dir) / "pacing.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        last = {}
    spec = (("chapter_minutes", "chapter_minutes", CHAPTER_TARGET_MINUTES, float),
            ("section_minutes", "target_minutes_per_section", SECTION_TARGET_MINUTES, float),
            ("section_level", "section_level", DEFAULT_SECTION_LEVEL, int),
            ("speech_rate", "chars_per_min", CHARS_PER_MIN, float))
    inherited = []
    for attr, key, default, cast in spec:
        if getattr(args, attr, None) is not None:
            continue
        try:
            value = cast(last.get(key) or default)
        except (TypeError, ValueError):
            value = default
        setattr(args, attr, value)
        if value != default:
            inherited.append(f"{attr.replace('_', '-')} {value:g}")
    if inherited and verbose:
        print(f"  沿用上一次的时长设置：{'，'.join(inherited)}")


def default_work_dir(ppt: str | None, chapter: int) -> Path:
    """没给 --work 时中间产物放哪。规则在 `paths.default_work_dir`（本机服务导入课件时也用它）。"""
    return paths.default_work_dir(ppt, chapter)


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    verbose = not args.quiet

    # ---------------------------------------------------------- 只做 TTS
    # 对标 slides-to-video 的 `make audio`：读已有讲稿 → 出音频，
    # 不碰模型、不需要 API Key。
    if args.tts_only:
        return _run_tts_only(args, verbose)

    # ---------------------------------------------------------- 只拼视频
    if args.video_only:
        return _run_video_only(args, verbose)

    # ---------------------------------------------------------- 只导单页片段
    if args.clip_only:
        return _run_clip_only(args, verbose)

    # ---------------------------------------------------------- 看音色
    if args.list_voices is not None:
        if not _has_edge_tts():
            print("列音色需要 edge-tts。安装：pip install edge-tts", file=sys.stderr)
            return 3
        try:
            voices = ta_tts.list_voices(args.list_voices)
        except Exception as e:
            print(f"取音色列表失败（需要联网）：{e}", file=sys.stderr)
            return 3
        print(ta_tts.format_voices(voices))
        return 0

    if not args.ppt and not args.images:
        print("请用 --ppt / --images 指定输入；"
              "只想从已有讲稿做音频请用 --tts-only <产物目录>", file=sys.stderr)
        return 2

    check_environment(quiet=args.quiet)

    out_root = paths.resolve_output(args.out)
    work_dir = (paths.resolve_output(args.work) if args.work
                else default_work_dir(args.ppt, args.chapter))

    # ---------------------------------------------------------- 准备 slides
    title = ""
    fingerprint = None
    if args.images:
        images_dir = paths.resolve_input(args.images)
        if not images_dir.is_dir():
            print(f"找不到图片目录：{images_dir}", file=sys.stderr)
            return 2
        text_json = paths.resolve_input(args.text_json) if args.text_json else None
        slides = ta_io.slides_from_images(images_dir, text_json)
        title = images_dir.name
    else:
        ppt_path = paths.resolve_input(args.ppt)
        if not ppt_path.exists():
            print(f"找不到输入文件：{ppt_path}", file=sys.stderr)
            return 2

        if ppt_path.suffix.lower() == ".zip":
            real_ppt = ta_io.extract_chapter_from_zip(
                ppt_path, args.chapter, work_dir / "ppt")
            print(f"  源文件：{real_ppt.name}"
                  f"（{real_ppt.stat().st_size / 1048576:.1f} MB）")
        else:
            real_ppt = ppt_path

        fingerprint = source_fingerprint(real_ppt)

        # 文本预检遇到 .pptx 或 OLE2 .ppt 只读文字，不启动 Office、不渲染（渲染推迟到生成时，见 ppt.read_for_preflight）。
        # 以前预检会把图渲好、生成时直接复用，现在没有这份复用了，是有意的。
        # 仅非 OLE2 的老式 .ppt（或未装 python-pptx）预检才走转换 + 渲染。
        # `--dry-run --render`：不调模型，但要图（导入后让老师不生成也能翻看课件画面）
        text_only = bool(args.dry_run) and not args.render and ta_ppt.text_only_supported(real_ppt)
        t0 = time.time()
        try:
            slides, title = ta_io.slides_from_ppt(real_ppt, work_dir, renderer=args.renderer,
                                                  render=not text_only)
        except ta_ppt.RenderError as e:
            print(f"{e}\n也可以改用 --images 传入已渲染的图片。", file=sys.stderr)
            return 2
        if verbose:
            n_text = sum(1 for s in slides if s.raw_text)
            if text_only:
                n_img = sum(1 for s in slides if s.image_path)
                reuse = f"沿用已有渲染图 {n_img} 页；" if n_img else ""
                print(f"  读取：{len(slides)} 页（只读文字，未启动 Office）；文字层：{n_text} 页；"
                      f"{reuse}耗时 {time.time() - t0:.1f}s")
            else:
                engine = ta_ppt.RENDERER_LABELS.get(ta_ppt.rendered_by(work_dir) or "", "缓存")
                print(f"  渲染：{len(slides)} 页（{engine}）；文字层：{n_text} 页；"
                      f"耗时 {time.time() - t0:.1f}s")

    if not slides:
        print("没有拿到任何页面，检查输入路径或渲染引擎。", file=sys.stderr)
        return 2

    # ---------------------------------------------------------- 页码筛选
    # 以前这里直接把没选中的页从 slides 里删掉，于是：时长预算按"这几页就是整章"重算，
    # 合并讲义 / 讲稿 / report.json 被只含这几页的版本覆盖。实测只跑 3 页，整章产物就剩 3 页。
    # 现在只有 --dry-run（不写整章产物）还真的筛；生成时保留整章，没选中的页沿用缓存。
    only_pages: set[int] | None = None
    if args.pages:
        only_pages = parse_page_spec(args.pages)
        hit = [s for s in slides if s.index in only_pages]
        if not hit:
            print(f"--pages {args.pages} 没有匹配到任何页。", file=sys.stderr)
            return 2
        if args.dry_run:
            slides = hit
            if verbose:
                print(f"  按 --pages 筛选后：{len(slides)} 页")
        elif verbose:
            print(f"  本次只生成 {len(hit)} 页（--pages {args.pages}），"
                  f"其余 {len(slides) - len(hit)} 页沿用已有结果")

    # ---------------------------------------------------------- 分流统计
    stats = summarize(slides)
    if verbose:
        pct = stats["need_vision"] / stats["total"] * 100
        print(f"\n章节：{title}｜共 {stats['total']} 页")
        print(f"  需要看图的页：{stats['need_vision']} 页（{pct:.0f}%），"
              f"其中文字量 < {VISION_REQUIRED_CHARS} 字 {stats['need_vision'] - stats['with_figure']} 页、"
              f"字够多但有内容图 {stats['with_figure']} 页")
        print(f"  只用文本模型的页：{stats['text_only']} 页")

    # ---------------------------------------------------------- dry-run
    if args.dry_run:
        if args.render:
            _maybe_ai_classify_pages(slides, out_root / title, args=args, title=title, verbose=verbose)
        target = ta_io.write_text_only(slides, title, out_root / title)
        print(f"\n✅ 已写出：{target}")
        return 0

    # ---------------------------------------------------------- 页面清单
    # 渲染完就把页面清单写出来：讲义讲稿还在生成的时候，界面上已经能翻看课件；
    # 任务中途停了或失败了，页面和渲染图也还在。以前页面要等整次生成跑完、写出 report.json 才有，
    # 中途这一章在界面上是「暂无页面」。
    try:
        ta_io.write_preflight_pages(slides, out_root / title, title=title)
    except OSError as e:
        print(f"  ! 页面清单没写成（不影响生成）：{e}", file=sys.stderr)

    # ---------------------------------------------------------- 读图识别过的原文
    # 老师在「课件原文」页签让读图模型重新识别过的页：讲义、讲稿、质量检查拿识别结果当原文
    # （走不走读图仍按文字层判断，上面的分流统计不变）
    recognized = ta_source_text.apply(slides, out_root / title)
    if recognized and verbose:
        print(f"  原文用读图识别结果的页：{recognized} 页")

    # ---------------------------------------------------------- 检查 Key
    # 要合成音频：语音合成那家没配好就别先花钱生成讲义讲稿，开头就停
    if args.tts and ta_tts.engine_of(args.voice or ta_tts.DEFAULT_VOICE) != "edge":
        endpoint = ta_providers.tts_endpoint()
        voice_engine = ta_tts.engine_of(args.voice) if args.voice else endpoint["engine"]
        problem = ta_providers.tts_problem(endpoint, voice_engine)
        if problem:
            print(f"❌ {problem}", file=sys.stderr)
            return 3
    resolved = ta_providers.resolve(
        api_key=args.api_key, base_url=args.base_url,
        text_model=args.text_model, vision_model=args.vision_model,
        thinking=args.thinking)
    inherit_pacing_args(args, out_root / title, verbose)
    cfg = RunConfig(
        api_key=resolved.api_key,
        base_url=resolved.base_url,
        vision_model=resolved.vision_model,
        text_model=resolved.text_model,
        workers=args.workers,
        max_tokens_floor=args.max_tokens_floor,
        reasoning_effort=args.reasoning_effort or "",
        thinking=resolved.thinking,
        only_pages=only_pages,
        contract_retry=not args.no_contract_retry,
        speech_normalize=not args.no_speech_normalize,
        force_vision=args.force_vision,
        skip_vision=args.skip_vision,
        run_coherence=not args.no_coherence,
        quality_check=args.quality_check,
        resume=not args.no_resume,
        retry_failed=args.retry_failed,
        script=not args.no_script,
        section_minutes=args.section_minutes,
        chapter_minutes=args.chapter_minutes,
        section_level=args.section_level,
        speech_rate=args.speech_rate,
        fill_to_budget=args.fill_to_budget,
        out_dir=out_root / title,
    )

    if not cfg.api_key:
        print(f"\n❌ 没有 API Key。请在界面「设置 → 模型服务」里填，"
              f"或设置环境变量 {API_KEY_ENV}，或用 --api-key 传入。\n"
              f"   想先看文字层抽取效果可以加 --dry-run（不需要 Key）。", file=sys.stderr)
        return 3

    if verbose:
        print(f"\n{resolved.describe()}")

    # --pages 配 --no-resume：意思是"这几页重新生成"，不是"把整章缓存都扔掉"
    # （扔掉的话没选中的页就只剩 PPT 原文了）
    regen_pages = parse_page_spec(args.regen_pages) if args.regen_pages else set()
    if only_pages is not None and not cfg.resume:
        cfg.resume = True
        regen_pages |= only_pages

    # ---------------------------------------------------------- 缓存
    # `--no-resume` 只是**不读**旧缓存，结果照样要写回去。
    # 踩过：整章 `--no-resume` 重跑之后缓存还是更早那一版，下一次续跑（或只跑几页）
    # 把旧讲稿又写回了产物目录——评测对比时位置词从 1 页变回 5 页才发现。
    cache: Cache | None = Cache(work_dir, title=title)
    if not cfg.resume:
        cache.data["source"] = fingerprint
        cache.data["title"] = title
    else:
        reused = cache.load(fingerprint)
        if reused:
            s = cache.summary()
            if verbose:
                print(f"\n♻️  复用缓存（{cache.path}）")
                print(f"  已有初稿 {s['with_note']} 页 / 主题 {s['with_topic']} 页 / "
                      f"终稿 {s['with_final']} 页 / 讲稿 {s['with_script']} 页")
                if s["failed_pages"]:
                    pages = "、".join(str(p) for p in s["failed_pages"][:20])
                    print(f"  ⚠️ {len(s['failed_pages'])} 页上次失败（默认跳过，"
                          f"加 --retry-failed 重试）：第 {pages} 页")
        else:
            cache.data["source"] = fingerprint
            cache.data["title"] = title

        stale = cache.stale_prompt_pages(
            {stage: ta_prompts.stage_version(stage) for stage in ta_prompts.STAGE_PROMPTS})
        if stale and verbose:
            pages = sorted({p for group in stale.values() for p in group})
            spec = ",".join(str(p) for p in pages)
            print(f"  ℹ️ {len(pages)} 页是用旧版提示词生成的（提示词后来改过）。"
                  f"默认沿用；要按新提示词重做：--regen-pages {spec}")

        # 图文混排的页（字够多、页上有内容图）以前只按文字生成过讲义：这几页重做（读图），
        # 后面的主题、衔接、讲稿、音频跟着重做；别的页照旧复用。见 `figure_pages_to_redo`
        redo = figure_pages_to_redo(slides, cache, cfg, only_pages) - regen_pages
        if redo:
            cache.clear_pages(redo)
            if verbose:
                print(f"  🖼️ {len(redo)} 页有内容图，上次只按文字生成了讲义，这次读图重做："
                      f"第 {'、'.join(str(p) for p in sorted(redo))} 页")
            cache.save()

        # 指定页面重跑：丢弃它们的全部缓存
        if regen_pages:
            regen = regen_pages
            cleared = cache.clear_pages(regen)
            if verbose:
                print(f"  已丢弃 {cleared} 页缓存，将重新生成：{sorted(regen)}")
            cache.save()

        # 重试失败页：只清失败标记，不动已成功的产物
        if args.retry_failed:
            n = cache.clear_failures()
            if verbose:
                print(f"  已清除 {n} 页的失败标记，将重新尝试")
            cache.save()

    # ---------------------------------------------------------- 跑三阶段
    run_id = args.run_id or f"cli-{time.strftime('%Y%m%d-%H%M%S')}"

    def record(call: dict) -> None:
        ta_store.record_call(call, run_id=run_id, course=title)

    client = LLMClient(cfg.api_key, cfg.base_url,
                       timeout=cfg.timeout, max_retries=cfg.max_retries,
                       max_tokens_floor=cfg.max_tokens_floor,
                       reasoning_effort=cfg.reasoning_effort,
                       thinking=cfg.thinking,
                       vision_api_key=resolved.vision_api_key,
                       vision_base_url=resolved.vision_base_url,
                       budget_cny=args.budget_cny,
                       recorder=record)
    t_start = time.time()
    all_notes_cached = (
        cfg.resume
        and cache is not None
        and bool(slides)
        and all(bool((cache.get_page(s.index) or {}).get("note")) for s in slides)
    )
    if only_pages is None and not all_notes_cached:
        _maybe_ai_classify_pages(
            slides,
            out_root / title,
            args=args,
            title=title,
            verbose=verbose,
            client=client,
            model=cfg.text_model,
        )
    try:
        return _generate(args, cfg, client, slides, title, cache, out_root, verbose, t_start)
    except FatalStageError as e:
        if cache is not None:
            cache.save()
        print(f"\n❌ {e}\n"
              f"   已完成的页已保存在缓存中，请检查模型配置、余额或网络后重试。",
              file=sys.stderr)
        return 3
    except BudgetExceeded as e:
        if cache is not None:
            cache.save()
        print(f"\n⏹ {e}，已停。\n"
              f"   已完成的页都在缓存里：调高上限再跑一次会接着做，不会重复花钱。\n"
              f"   这次没有改写合并讲义与讲稿（半截的结果不覆盖上一次的完整产物）。",
              file=sys.stderr)
        return EXIT_BUDGET


#: 花到预算上限的退出码（任务中心据此把任务标成"到上限已停"而不是"失败"）
EXIT_BUDGET = 4


def _short_cli_err(exc: Exception) -> str:
    return " ".join(str(exc).split())[:120]


def _maybe_ai_classify_pages(
    slides: list,
    out_dir: Path,
    *,
    args,
    title: str,
    verbose: bool,
    client: LLMClient | None = None,
    model: str = "",
) -> None:
    """在渲染完成或生成开始前，用 1 次纯文本模型调用结合全章上下文精准分类页面（cover/toc/content/ending）。

    - 已有 AI 分类结果时直接跳过，不重复调用；
    - 未配置 API Key 或网络/解析异常时静默退回规则分类，绝不阻塞渲染与生成；
    - 绝不覆盖教师在界面上人工改过的页面分类（`manual` 优先级永远最高）。
    """
    text_pages = sum(1 for s in slides if str(getattr(s, "raw_text", "") or "").strip())
    if len(slides) < 2 or text_pages < 2 or pacing.has_ai_page_kinds(out_dir):
        pacing.apply_page_kind_overrides(slides, out_dir)
        return
    try:
        use_client = client
        use_model = model
        if use_client is None or not use_model:
            resolved = ta_providers.resolve(
                api_key=getattr(args, "api_key", "") or "",
                base_url=getattr(args, "base_url", "") or "",
                text_model=getattr(args, "text_model", "") or "",
                vision_model=getattr(args, "vision_model", "") or "",
                thinking="off",
            )
            if not resolved.api_key or not resolved.text_model:
                pacing.apply_page_kind_overrides(slides, out_dir)
                return
            run_id = getattr(args, "run_id", None) or f"classify-{time.strftime('%Y%m%d-%H%M%S')}"
            use_client = LLMClient(
                resolved.api_key,
                resolved.base_url,
                timeout=20,
                max_retries=1,
                thinking="off",
                budget_cny=None,
                recorder=lambda call: ta_store.record_call(call, run_id=run_id, course=title),
            )
            use_client.stage = "page_classify"
            use_model = resolved.text_model
        prev_stage = getattr(use_client, "stage", "")
        prev_thinking = getattr(use_client, "thinking", "auto")
        try:
            use_client.stage = "page_classify"
            use_client.thinking = "off"
            result = pacing.classify_deck_with_llm(slides, use_client, use_model, out_dir)
        finally:
            use_client.stage = prev_stage
            use_client.thinking = prev_thinking
        if verbose and result:
            non_content = sum(1 for v in result.values() if v != "content")
            print(f"  智能分类：识别出 {non_content} 页非正文（封面/目录过渡/小结）")
    except Exception as exc:  # noqa: BLE001
        pacing.apply_page_kind_overrides(slides, out_dir)
        if verbose:
            print(f"  ! 智能页面分类已回退规则模式：{_short_cli_err(exc)}", file=sys.stderr)


def figure_pages_to_redo(slides, cache, cfg, only_pages=None) -> set[int]:
    """缓存里按纯文字生成过讲义、现在认出有内容图该读图的页。

    条件：页上有内容图且字够多（字少的页以前就读图了）、有渲染图、这次分流要读图
    （`--skip-vision` 时不算），缓存里有讲义初稿且当时没读图。`--pages` 时只看选中的页，
    没选中的页清了缓存就只剩 PPT 原文了。
    """
    out: set[int] = set()
    for s in slides:
        if only_pages is not None and s.index not in only_pages:
            continue
        if not (s.has_figure and not s.text_scarce and s.image_path
                and cfg.vision_decision(s.raw_text, s.has_figure)):
            continue
        cached = cache.get_page(s.index)
        if cached.get("note") and not cached.get("used_vision"):
            out.add(s.index)
    return out


def _generate(args, cfg, client, slides, title, cache, out_root, verbose, t_start) -> int:
    """调模型生成 + 写产物。预算到顶时从这里抛 `BudgetExceeded`。"""
    stage_seconds = run_pipeline(slides, client, cfg, cache, verbose=verbose)

    # ---------------------------------------------------------- 质量自检
    quality = None
    if cfg.quality_check:
        if verbose:
            print("\n[质量自检] 对照文字层原文找疑点 ...")
        q_pages = (parse_page_spec(args.quality_pages) if args.quality_pages
                   else cfg.only_pages)
        quality = run_quality_check(slides, client, cfg, only_pages=q_pages,
                                    cache=cache, verbose=verbose)
        stage_seconds["quality_check"] = quality.seconds
        if verbose:
            print(f"  检查 {quality.checked} 页，发现 {len(quality.issues)} 条待复核项"
                  f"（涉及 {quality.pages_with_issues} 页），耗时 {quality.seconds:.1f}s")
            if quality.failed_pages:
                print(f"  ⚠️ {len(quality.failed_pages)} 页自检失败")

    total = time.time() - t_start

    # ---------------------------------------------------------- 时长审计
    out_dir = out_root / title
    pacing_report = None
    if cfg.script:
        kp_for_audit = None
        if cfg.section_level == 4:
            kp_for_audit = cfg.knowledge_points or ta_knowledge.load(out_dir)
        pacing_report = audit_pacing(
            slides, section_minutes=cfg.section_minutes, chars_per_min=cfg.speech_rate,
            level=cfg.section_level, chapter_minutes=cfg.chapter_minutes,
            knowledge_points=kp_for_audit)

    # ---------------------------------------------------------- 写出产物
    written = ta_io.write_notes(slides, title, out_dir)
    if pacing_report is not None:
        written.update(ta_io.write_scripts(slides, title, out_dir, pacing_report))
    if quality is not None:
        written.update(ta_io.write_quality(quality, title, out_dir))

    # ---------------------------------------------------------- TTS（讲稿 → 逐页音频，含后台并行预编视频）
    audio = None
    if args.tts:
        synth, problem = _tts_synth(args, client, args.run_id or "", title)
        if problem:
            print(f"\n❌ {problem}", file=sys.stderr)
            return 3
        if verbose:
            print(f"\n[TTS] 逐页合成音频（{_tts_label(args)}）...")
        clip_pipe = None
        if args.video:
            images_map = {
                int(s.index): str(s.image_path)
                for s in slides
                if getattr(s, "image_path", "")
            }
            if images_map:
                clip_pipe = ta_video.AsyncClipPipeline(
                    out_dir,
                    images_map,
                    fps=args.fps,
                    crf=args.crf,
                    subtitle_mode=ta_video.SUBTITLE_NONE if args.no_subtitles else args.subtitle_mode,
                    subtitle_style=args.subtitle_style,
                    encoder=args.video_encoder,
                    title_bar=getattr(args, "title_bar", False),
                    chapter_title=title,
                )
        try:
            audio = ta_tts.run_tts(
                slides, out_dir,
                voice=args.voice, rate=args.tts_rate,
                concurrency=args.tts_concurrency,
                pronounce=args.pronounce,
                assumed_speech_rate=args.speech_rate,
                synth=synth,
                verbose=verbose,
                on_page_ready=(clip_pipe.submit if clip_pipe is not None else None))
        except BudgetExceeded as e:
            if clip_pipe is not None:
                clip_pipe.finish(cancel=True)
            print(f"\n⏹ {e}，已停在合成音频这一步。讲义和讲稿已经写好；已合成的页记在音频清单里，"
                  f"调高上限后点「生成音频」会接着合成。", file=sys.stderr)
            return EXIT_BUDGET
        except BaseException:
            if clip_pipe is not None:
                clip_pipe.finish(cancel=True)
            raise
        if clip_pipe is not None:
            clip_pipe.finish(cancel=bool(getattr(audio, "aborted_reason", "")))
        written.update(ta_io.write_audio(audio, title, out_dir))
        stage_seconds["tts"] = audio.seconds
        if verbose:
            print(f"  完成 {len(audio.pages)} 页，音频合计 "
                  f"{pacing.format_time(audio.total_seconds)}"
                  f"（复用 {audio.cached_pages} 页，耗时 {audio.seconds:.1f}s）")
            hint = ta_tts.calibration_hint(audio, args.speech_rate)
            if hint:
                print(f"  {hint}")
            if audio.failed_pages:
                pages = "、".join(str(p) for p in audio.failed_pages)
                first_err = _first_audio_error(audio)
                err_suffix = f"；原因：{first_err}" if first_err else ""
                print(f"  ⚠️ {len(audio.failed_pages)} 页合成失败：第 {pages} 页{err_suffix}")
        audio_aborted = str(getattr(audio, "aborted_reason", "") or "")
        if audio_aborted:
            if cache is not None:
                cache.save()
            print(
                f"\n⏹ 音频合成提前停止（已完成 {len(audio.pages) - len(audio.failed_pages)}/{len(audio.pages)} 页）："
                f"{audio_aborted}；讲义、讲稿及已完成音频已保存，修复后重跑可续接。",
                file=sys.stderr,
            )
            return 3
        if _all_audio_failed(audio):
            first_err = _first_audio_error(audio)
            err_suffix = f"：{first_err}" if first_err else ""
            if cache is not None:
                cache.save()
            print(
                f"\n❌ 音频合成全部失败（共 {len(audio.pages)} 页）{err_suffix}；讲义与讲稿已保存，修复语音配置后可直接重跑「生成音频」。",
                file=sys.stderr,
            )
            return 3

    # ---------------------------------------------------------- 字幕 + 视频
    subs = None
    video = None
    if audio is not None and not args.no_subtitles:
        subs = _make_subtitles(audio.pages, out_dir, title, args, verbose)

    if args.video:
        if audio is None:
            print("\n❌ --video 需要音频，请同时加 --tts（或先跑 --tts-only）",
                  file=sys.stderr)
            return 2
        merge_full = not getattr(args, "no_chapter_video", False)
        if verbose:
            step_label = "逐页片段 + 拼接" if merge_full else "逐页片段（跳过整章合并）"
            print(f"\n[视频] {step_label}（{describe_ffmpeg()}）...")
        try:
            video = ta_video.render_video(
                _clip_pages(slides, audio, out_dir),
                out_dir, fps=args.fps, crf=args.crf,
                subtitle_mode=args.subtitle_mode,
                subtitle_dir=(subs["subtitle_dir"] if subs else None),
                all_srt=(subs["srt"] if subs else None),
                subtitle_style=args.subtitle_style,
                encoder=args.video_encoder,
                verbose=verbose,
                merge_full=merge_full,
                title_bar=getattr(args, "title_bar", False),
                chapter_title=title)
        except RuntimeError as e:
            print(f"\n❌ {e}", file=sys.stderr)
            return 3
        if not merge_full:
            (out_dir / "video.mp4").unlink(missing_ok=True)
        written.update(ta_io.write_video(video, title, out_dir))
        stage_seconds["video"] = video.seconds
        if verbose:
            if video.output:
                print(f"  完成 {len(video.clips)} 个片段 → "
                      f"{pacing.format_time(video.total_seconds)}，"
                      f"{video.size_bytes / 1048576:.1f} MB，耗时 {video.seconds:.1f}s")
            else:
                ok_count = sum(1 for c in video.clips if not c.error and c.path)
                print(f"  完成 {ok_count}/{len(video.clips)} 个分页片段（已跳过整章合并）→ "
                      f"{pacing.format_time(video.total_seconds)}，耗时 {video.seconds:.1f}s")
            if video.subtitle_error:
                print(f"  ⚠️ 字幕封装失败：{video.subtitle_error}")
            if video.failed_pages:
                pages = "、".join(str(p) for p in video.failed_pages)
                print(f"  ⚠️ {len(video.failed_pages)} 页没做成片段：第 {pages} 页")
        if any(not c.error and c.path for c in video.clips):
            _maybe_render_knowledge_videos(
                out_dir, verbose, min_seconds=getattr(args, "min_kp_seconds", 60.0)
            )

    cached_pages = 0
    if cache is not None:
        cache.save()
        cached_pages = cache.summary()["with_note"]

    report = RunReport(
        title=title,
        slides=len(slides),
        used_vision=sum(1 for s in slides if s.used_vision),
        total_seconds=total,
        stage_seconds=stage_seconds,
        calls=client.calls,
        pages=[s.to_dict() for s in slides],
        cached_pages=cached_pages,
        quality=quality.to_dict() if quality is not None else None,
        pacing=pacing_report.to_dict() if pacing_report is not None else None,
    )
    report_path = ta_io.write_report(report.to_dict(), out_dir)

    # ---------------------------------------------------------- 收尾
    print(f"\n✅ 完成，总耗时 {total:.1f}s（{report.seconds_per_slide}s/页）")
    print(f"   讲义：{written['notes_md']}")
    print(f"   分页：{written['notes_dir']}/")
    if pacing_report is not None:
        print(f"   讲稿：{written['scripts_md']}")
        print(f"   时长表：{written['timing_md']}")
        print(f"   TTS 稿：{written['tts_md']}")
        print(f"   {pacing.summary_line(pacing_report)}")
    if quality is not None:
        print(f"   待复核清单：{written['quality_md']}")
    if audio is not None:
        print(f"   音频：{written['audio_dir']}/（{len(audio.pages)} 页，"
              f"{pacing.format_time(audio.total_seconds)}）")
        print(f"   音频清单：{written['audio_md']}")
    print(f"   报告：{report_path}")
    print(f"   token：输入 {report.prompt_tokens}，输出 {report.completion_tokens}"
          + (f"（其中思考 {report.reasoning_tokens}）" if report.reasoning_tokens else ""))
    if client.cached_tokens:
        share = client.cached_tokens / max(1, report.prompt_tokens) * 100
        print(f"   前缀缓存：输入里有 {client.cached_tokens} token 命中缓存（{share:.0f}%）")
    # 成稿检查（script_check）记的是已经删掉/重写的句子，不算「仍不合规则」
    flagged = sum(1 for s in slides
                  if any(stage != SCRIPT_CHECK_STAGE and items
                         for stage, items in s.contract_issues.items()))
    checked = sum(1 for s in slides if s.contract_issues.get(SCRIPT_CHECK_STAGE))
    if flagged:
        print(f"   ⚠️ {flagged} 页重写后仍不合输出规则，见 report.json 的 contract_issues")
    if checked:
        print(f"   成稿检查删改了 {checked} 页的句子，待复核里能看到删了什么")
    unpriced = sum(1 for c in client.calls if not c.get("price_known"))
    print(f"   本次估算花费：¥{client.spent_cny:.4f}"
          + (f"（{unpriced} 次调用的模型不在单价表里，按默认价估）" if unpriced else ""))

    if report.failed:
        print(f"   ⚠️ {len(report.failed)} 页有错误，见 report.json")
    warn_if_all_failed(slides)

    return 0


if __name__ == "__main__":
    sys.exit(main())
