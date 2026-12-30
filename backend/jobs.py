"""任务编排：把 CLI 跑起来、看得见进度、停得下来、花钱有上限。

为什么不是"把 CLI 包一层"就完事
--------------------------------
界面上要的四件事在 CLI 里各有各的缺口，所以这一层必须自己想清楚：

1. **进度**：`pipeline.StageRunner` 每完成一页会往 stderr 打 `进度 3/28`。
   够了——不为了界面好看去改流水线，直接解析这行，配合阶段标题给一条真实进度。
2. **暂停 / 继续**：CLI 没有暂停。但流水线有**逐页缓存 + 断点续跑**，
   所以"暂停"的诚实实现是：**停掉进程，已完成页都在缓存里**；
   "继续"就是用同样的参数再跑一次——缓存命中的页零调用、零花费。
   这比造一个假的 paused 状态可靠得多（进程都没了，哪来的暂停）。
3. **成本上限**：预算交给 CLI 自己守（`--budget-cny`）：它每次调用前查一遍累计花费，
   到了就停，退出码 4。这里只负责把预算传下去、把退出码 4 认成"到上限已停"。
   以前是这一层轮询 `report.json` 来熔断，而 `report.json` 要到运行**结束**才写，
   所以跑的过程中永远读到 0，上限形同虚设。
   界面上的"已花多少"读成本账本（`store.llm_calls`，每次调用即时写入）。
4. **安全**：argv **只由白名单拼**，不接受客户端传任意参数（这是个会被本地页面调用的接口）。

任务记录落在本机状态库里（`store.jobs`），服务重启后任务中心还查得到；
重启时还标着"在跑"的任务会被改成"已中断"（进程早没了）。
完整输出照旧在 `.work/jobs/<id>.log`。
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from lectio import paths
from lectio import store

#: 真正的子进程类。测试会把 `subprocess.Popen` 换成假函数，判断「是不是真进程」要用加载时这一份
_POPEN = subprocess.Popen

#: 支持的任务类型。`paid` 标出会不会调模型花钱（界面据此给不同的确认文案）。
KINDS: dict[str, dict[str, Any]] = {
    "dry-run": {
        "title": "文本预检",
        "paid": False,
        "needs": ["ppt"],
        "note": "提取每页文字，不调用模型；.pptx / 标准 .ppt 不出图，生成时再渲染",
    },
    # 把每页渲染成图片、写出页面清单，不调模型（CLI 的 `--dry-run --render`）。
    # 导入课件后自动排队跑（`server._queue_renders`）：老师不用生成就能翻看课件画面
    "render": {
        "title": "解析并渲染画面",
        "paid": False,
        "needs": ["ppt"],
        "note": "抽取课件文字并把每页渲染成图片，不调用模型、不花钱（PDF / 图片免 Office）",
    },
    "notes": {
        "title": "生成讲义与讲稿",
        "paid": True,
        "needs": ["ppt"],
        "note": "调用模型生成，按用量计费",
    },
    # 讲义 → 音频 → 视频一次跑完（就是 CLI 的 `--ppt … --tts --video`）。
    # 老师以前要等一步跑完再点下一步；已完成的页会复用（讲义续跑、音频与分页视频按内容复用），
    # 所以中断后再点一次只补没做完的。
    "full": {
        "title": "一键生成到视频",
        "paid": True,
        "needs": ["ppt"],
        "note": "依次生成讲义与讲稿、合成音频、合成视频，已完成的部分会复用；生成讲义按用量计费",
    },
    "media": {
        "title": "生成音视频",
        "paid": True,
        "needs": [],
        "note": "先按最新讲稿合成逐页音频（未改动页自动复用），再合成微课视频；语音合成按字数计费",
    },
    "tts": {
        "title": "合成音频",
        "paid": True,
        "needs": [],
        "note": "使用在线语音服务，需要联网",
    },
    "page": {
        "title": "重新合成单页",
        "paid": True,
        "needs": [],
        "note": "只重做指定页的音频，并更新视频中对应的片段",
    },
    "video": {
        "title": "合成视频",
        "paid": False,
        "needs": [],
        "note": "本机合成，需要已有音频",
    },
}

#: 源课件路径的记忆（课程目录名 → ppt 路径）。产物里没记源文件，所以就在这记一笔。
SOURCES_FILE = paths.DEFAULT_WORK_DIR / "job-sources.json"
JOBS_DIR = paths.DEFAULT_WORK_DIR / "jobs"

#: 单个课件文件（区别于课件包）。它的产物目录就是文件名，见 `course_of_file`
SLIDE_SUFFIXES = (".ppt", ".pptx", ".pdf")
#: 要读课件的任务类型
PPT_KINDS = ("dry-run", "render", "notes", "full")

#: 合成视频打的是「片段 x/y」，同样算进度（以前只认「进度」，视频任务一直显示无进度）
_PROGRESS_RE = re.compile(r"(?:进度|片段)\s+(\d+)\s*/\s*(\d+)")
#: 阶段标题来自 `pipeline.StageRunner(cache, n, "阶段①", ...)` —— stderr 里的原文就是「阶段①」这种
#: 「一键生成到视频」写完讲义还会接着打 `[知识点]`、`[TTS] …` 和 `[视频] …`：按日志行顺序追踪，
#: 并按任务类型映射到 0% → 98% 的跨阶段总进度（单调递增，不再每进一个子阶段就跌回 0%）。
_STAGE_RE = re.compile(r"阶段[①②③④⑤⑥⑦⑧⑨]|\[渲染\]|\[知识点\]|\[TTS\]|\[视频\]")
_STAGE_NAMES = {
    "[渲染]": "渲染画面",
    "[知识点]": "抽取知识点",
    "[TTS]": "合成音频",
    "[视频]": "合成视频",
}

#: 多阶段任务的跨阶段总进度区间 `(起始%, 结束%)`，按实测耗时权重分配；
#: 跳过缓存阶段时总进度自动前跳，遇到失败重试时单调不倒退，进程退出码 0 即完成。
_STAGE_RANGES: dict[str, dict[str, tuple[float, float]]] = {
    "full": {
        "渲染画面": (0.0, 5.0),
        "阶段①": (5.0, 25.0),
        "阶段②": (25.0, 31.0),
        "阶段③": (31.0, 38.0),
        "抽取知识点": (38.0, 41.0),
        "阶段④": (41.0, 54.0),
        "阶段⑤": (54.0, 58.0),
        "合成音频": (58.0, 82.0),
        "合成视频": (82.0, 98.0),
    },
    "notes": {
        "渲染画面": (0.0, 8.0),
        "阶段①": (8.0, 42.0),
        "阶段②": (42.0, 54.0),
        "阶段③": (54.0, 68.0),
        "抽取知识点": (68.0, 73.0),
        "阶段④": (73.0, 93.0),
        "阶段⑤": (93.0, 98.0),
    },
    "media": {
        "合成音频": (0.0, 60.0),
        "合成视频": (60.0, 98.0),
    },
    "page": {
        "合成音频": (0.0, 55.0),
        "合成视频": (55.0, 98.0),
    },
}


def _apply_progress_text(kind: str, current: dict[str, Any], text: str) -> dict[str, Any]:
    """按行顺序解析新增日志，更新当前阶段、当前阶段页数与跨阶段单调递增总百分比。"""
    if not text:
        return current
    prog = dict(current)
    stage_table = _STAGE_RANGES.get(kind)
    cur_stage = str(prog.get("stage") or "")
    cur_pct = float(prog.get("percent") or 0.0)
    changed = False

    for line in text.splitlines():
        stage_match = _STAGE_RE.search(line)
        if stage_match:
            next_stage = _STAGE_NAMES.get(stage_match.group(0), stage_match.group(0))
            if next_stage != cur_stage:
                cur_stage = next_stage
                prog["stage"] = cur_stage
                # 切入新阶段先清空上一阶段的 done/total，避免「合成音频 59/59」残留
                prog.pop("done", None)
                prog.pop("total", None)
                if stage_table and cur_stage in stage_table:
                    start_pct, _ = stage_table[cur_stage]
                    cur_pct = round(max(cur_pct, start_pct), 1)
                    prog["percent"] = cur_pct
                changed = True

        prog_match = _PROGRESS_RE.search(line)
        if prog_match:
            done = int(prog_match.group(1))
            total = int(prog_match.group(2))
            ratio = min(1.0, max(0.0, done / max(1, total)))
            stage_pct = round(ratio * 100.0, 1)
            if stage_table is not None:
                if cur_stage in stage_table:
                    start_pct, end_pct = stage_table[cur_stage]
                else:
                    start_pct, end_pct = cur_pct, 98.0
                overall = start_pct + (end_pct - start_pct) * ratio
                cur_pct = round(max(cur_pct, min(99.0, overall)), 1)
            else:
                cur_pct = round(max(cur_pct, stage_pct), 1)
            prog["done"] = done
            prog["total"] = total
            prog["stagePercent"] = stage_pct
            prog["percent"] = cur_pct
            changed = True

    return prog if changed else current
#: CLI 写完产物会打印绝对路径（`✅ 已写出：…\output\第5章…\文字层.md`）。
#: 用它反推"这个任务写到哪个产物目录了"——比让界面猜标题可靠。
_OUTPUT_RE = re.compile(r"output[\\/]([^\\/\r\n]+)[\\/][^\\/\r\n]+")
#: 页码范围只认 ASCII 数字、逗号、连字符（它会进命令行）
_PAGES_RE = re.compile(r"^[0-9]{1,4}([,-][0-9]{1,4}){0,60}$", re.ASCII)

#: 音色白名单：千问 3.1 语音合成音色（`qwen:` 开头）、DeepSeek 官方语音合成的两个音色，
#: 和 edge-tts 的音色名（`zh-CN-XiaoxiaoNeural`）。
#: 和 `lectio.tts_qwen.VOICES`、`lectio.tts.DEEPSEEK_VOICES` 同步；这里不导入 tts，免得任务中心启动时拉进 edge-tts。
QWEN_VOICES = (
    "qwen:longshu_v3.1",
    "qwen:longxiaochun_v3.1",
    "qwen:xunanchuan_v3.1",
    "qwen:longanhuan_v3.1",
    "qwen:longanlingxin_v3.1",
    "qwen:longcheng_v3.1",
    "qwen:longwan_v3.1",
    "qwen:longanyang_v3.1",
)
#: 兼容旧版 qwen3-tts-flash 音色（命令行或历史章节参数仍可调用）
LEGACY_QWEN_VOICES = ("qwen:Elias", "qwen:Maia", "qwen:Cherry", "qwen:Serena", "qwen:Neil", "qwen:Ethan", "qwen:Kai")
DEEPSEEK_VOICES = ("stella", "tide")

#: 会花钱的任务：按任务编号记账、带上费用上限（`--run-id` / `--budget-cny`）
COSTED_KINDS = ("notes", "full", "media", "tts", "page")
#: 耗资源/高并发的重型任务：限制同时执行的章数，超出后自动排队，避免多章同时拉起抢占渲染与打爆 API 限流
HEAVY_KINDS = ("notes", "full", "media", "tts", "video")
MIN_CONCURRENT_JOBS = 1
MAX_CONCURRENT_JOBS = 2
MAX_CONCURRENT_JOBS_LIMIT = 4
_VOICE_RE = re.compile(r"^[a-z]{2,3}-[A-Z]{2}(-[A-Za-z]+)?-[A-Za-z]+Neural$")
_OPENAI_VOICE_RE = re.compile(r"^openai:[A-Za-z0-9_.:/@-]{1,120}$")
_QWEN_CLONED_VOICE_RE = re.compile(
    r"^qwen:(?:qwen-audio-3\.1-tts-[a-z0-9_-]+|cosyvoice-[a-z0-9_-]+)-[A-Za-z0-9_-]{4,96}$"
)
VOICE_ERROR = "voice 只能是千问音色（含专属复刻音色）、通用兼容音色（openai:alloy / openai:tongtong 等）、stella、tide 或 edge-tts 音色名"


def valid_voice(voice: str) -> bool:
    return (
        voice in QWEN_VOICES
        or voice in LEGACY_QWEN_VOICES
        or bool(_QWEN_CLONED_VOICE_RE.match(voice))
        or voice in DEEPSEEK_VOICES
        or bool(_OPENAI_VOICE_RE.match(voice))
        or bool(_VOICE_RE.match(voice))
    )

#: CLI 花到预算上限时的退出码（`cli.EXIT_BUDGET`）
EXIT_BUDGET = 4


_SOURCES_LOCK = threading.Lock()


def _save_sources(sources: dict[str, str]) -> None:
    SOURCES_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = SOURCES_FILE.with_name(f"{SOURCES_FILE.name}.{uuid.uuid4().hex[:8]}.tmp")
    tmp.write_text(json.dumps(sources, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, SOURCES_FILE)


def _load_sources() -> dict[str, str]:
    if not SOURCES_FILE.exists():
        return {}
    try:
        return json.loads(SOURCES_FILE.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {}


def remember_source(course_id: str, ppt: str) -> None:
    with _SOURCES_LOCK:
        sources = _load_sources()
        sources[course_id] = ppt
        _save_sources(sources)


def known_source(course_id: str) -> str | None:
    """这门课上次生成用的课件。记的是绝对路径；数据目录搬过家时换算到新位置（`paths.relocate`）。"""
    with _SOURCES_LOCK:
        raw = _load_sources().get(course_id)
    return paths.relocated_str(raw) if raw else None


def course_of_file(ppt: str) -> str:
    """单个课件文件会生成到哪门课：CLI 拿文件名当课程标题（`io.slides_from_ppt`），
    产物目录就叫这个名字。课件包要等跑起来才知道是哪一章，返回空串。"""
    path = Path(ppt)
    return path.stem if path.suffix.lower() in SLIDE_SUFFIXES else ""


def forget_source(course_id: str) -> None:
    """删课时把「课程 → 源文件」的记录一起删掉，免得下次按旧路径去找已经移走的文件。"""
    with _SOURCES_LOCK:
        sources = _load_sources()
        if sources.pop(course_id, None) is not None:
            _save_sources(sources)


def cli_command() -> list[str]:
    """起 CLI 的命令前缀。

    源码运行是 `python -m backend.cli`（工作目录要在 `代码/`，见 `cli_cwd`）；
    安装版的本机服务和 CLI 打在同一个 exe 里（`backend/sidecar.py`），用子命令 `cli` 区分。
    """
    if paths.FROZEN:
        return [sys.executable, "cli"]
    return [sys.executable, "-m", "backend.cli"]


def cli_cwd() -> Path:
    """CLI 子进程的工作目录：源码运行时必须是 `代码/`，`-m backend.cli` 才找得到模块；
    安装版没有源码目录，放在数据目录。

    源码目录按本文件的位置找，不跟 `LECTIO_ROOT` 走：数据目录指到别处时（副本、搬过家），
    `paths.BACKEND_DIR` 会指向数据目录下并不存在的 `代码/backend`，起子进程直接报「目录名称无效」。
    """
    return paths.REPO_ROOT if paths.FROZEN else Path(__file__).resolve().parents[1]


def build_argv(kind: str, params: dict[str, Any]) -> tuple[list[str], str]:
    """把界面传来的参数拼成 CLI 命令。**只认白名单**，别的一律拒绝。

    返回 (argv, course_id)。course_id 用来挂进度与成本。
    """
    if kind not in KINDS:
        raise ValueError(f"不认识的任务类型：{kind}")

    # 客户端的值统一转成字符串再校验，避免 JSON 里塞奇怪的东西
    ppt = str(params.get("ppt") or "").strip()
    chapter = params.get("chapter")
    course_id = str(params.get("courseId") or "").strip()

    if kind in PPT_KINDS:
        if not ppt:
            remembered = known_source(course_id) if course_id else None
            if not remembered:
                raise ValueError("这个类型要指定课件路径（--ppt）")
            ppt = remembered
    # 章节号只对课件包有意义（zip 里按「第N章」挑）。单个 .ppt/.pptx 没有章可挑——
    # 以前这里一律要求章节号，而界面对单个文件不传它，于是"导入一个 PPT → 生成讲义"必定 400。
    is_zip = ppt.lower().endswith(".zip")
    if kind in ("notes", "full") and is_zip and chapter is None:
        raise ValueError("课件包要指定章节号（zip 里按「第N章」挑）")
    if chapter is not None and (isinstance(chapter, bool) or not isinstance(chapter, int)
                                or not (1 <= chapter <= 99)):
        raise ValueError("章节号必须是 1~99 的整数")
    if not is_zip:
        chapter = None
    # 导入后起的任务只给 --ppt。单个课件文件开跑之前就知道是哪门课：以前这里留空，
    # 任务中心一律「未关联课程」，要等跑完才从日志里反推。跑的这段时间课已经出现在列表上，
    # 编辑器查不到它用的课件，点「重新生成」就退回了 data/ppt.zip
    if not course_id and kind in PPT_KINDS:
        course_id = course_of_file(ppt)

    # 时长与语速：CLI 本来就有这几个开关，界面上「视频长短」就是它们
    chapter_minutes = _number(params, "chapterMinutes", 1, 600)
    section_minutes = _number(params, "sectionMinutes", 0.5, 120)
    min_kp_minutes = _number(params, "minKpMinutes", 0, 30)
    if min_kp_minutes is not None and section_minutes is not None and min_kp_minutes > section_minutes:
        raise ValueError("单知识点下限不能大于单知识点上限")
    min_kp_argv = ["--min-kp-seconds", _fmt(round(min_kp_minutes * 60, 2))] if min_kp_minutes is not None else []
    speech_rate = _number(params, "speechRate", 60, 600)
    # 按几级分组控时：2 = 节（4.1），3 = 小节（4.1.1），4 = 按知识点。不传就沿用这一章上一次的设置
    section_level = params.get("sectionLevel")
    if section_level not in (None, "") and (isinstance(section_level, bool) or section_level not in (2, 3, 4)):
        raise ValueError("sectionLevel 只能是 2、3 或 4")
    # 音色：千问的 qwen:Elias 这种，DeepSeek 的 stella / tide，或 edge-tts 的音色名（zh-CN-XiaoxiaoNeural 这种）
    voice = str(params.get("voice") or "").strip()
    if voice and not valid_voice(voice):
        raise ValueError(VOICE_ERROR)

    argv: list[str] = cli_command()

    if kind in ("dry-run", "render"):
        argv += ["--ppt", ppt, "--dry-run"]
        if kind == "render":
            argv.append("--render")
        if chapter is not None:
            argv += ["--chapter", str(chapter)]
        # 中间目录不在这里指定：CLI 的默认规则（`cli.default_work_dir`）对预检和生成是同一条，
        # 不会一个落 import/、一个落 ch1。.pptx 与 OLE2 .ppt 的预检现在只读文字、不出图（`ppt.read_for_preflight`），
        # 以前「预检渲染好的图，生成时直接复用」对它们不再成立（有意的）；仅非 OLE2 .ppt 预检转换渲染的结果仍会被生成复用。
    elif kind in ("notes", "full"):
        argv += ["--ppt", ppt]
        if chapter is not None:
            argv += ["--chapter", str(chapter)]
        # 时长与语速（界面上「视频长短」就是这三个数）
        if chapter_minutes is not None:
            argv += ["--chapter-minutes", _fmt(chapter_minutes)]
        if section_minutes is not None:
            argv += ["--section-minutes", _fmt(section_minutes)]
        if speech_rate is not None:
            argv += ["--speech-rate", _fmt(speech_rate)]
        if section_level in (2, 3, 4):
            argv += ["--section-level", str(section_level)]
        if params.get("qualityCheck", False):
            argv.append("--quality-check")
        if params.get("noResume"):
            argv.append("--no-resume")
        if params.get("retryFailed"):
            argv.append("--retry-failed")
        regen_pages = str(params.get("regenPages") or "").replace(" ", "")
        if regen_pages:
            if not _PAGES_RE.match(regen_pages):
                raise ValueError("重跑页码范围写成 3,5,8 或 1-10 这样")
            argv += ["--regen-pages", regen_pages]
        pages = str(params.get("pages") or "").replace(" ", "")
        if pages:
            if not _PAGES_RE.match(pages):
                raise ValueError("页码范围写成 3,5,8 或 1-10 这样")
            argv += ["--pages", pages]
        if kind == "full":
            argv += ["--tts", "--video"]
            if not params.get("mergeChapterVideo") and params.get("noChapterVideo", True):
                argv.append("--no-chapter-video")
            if params.get("titleBar"):
                argv.append("--title-bar")
            argv += min_kp_argv
            if voice:
                argv += ["--voice", voice]
    elif kind == "media":
        argv += ["--tts-only", _course_dir(course_id), "--video"]
        if not params.get("mergeChapterVideo") and params.get("noChapterVideo", True):
            argv.append("--no-chapter-video")
        if params.get("titleBar"):
            argv.append("--title-bar")
        argv += min_kp_argv
        if voice:
            argv += ["--voice", voice]
    elif kind == "tts":
        argv += ["--tts-only", _course_dir(course_id)]
        if voice:
            argv += ["--voice", voice]
    elif kind == "page":
        pages = str(params.get("pages") or "").replace(" ", "")
        if not pages or not _PAGES_RE.match(pages):
            raise ValueError("要指定页码，写成 3,5,8 或 1-10 这样")
        directory = _course_dir(course_id)
        course_path = Path(directory)
        has_course_files = any(
            (course_path / name).exists()
            for name in ("report.json", "讲稿", "notes.md", "notes", "audio", "pacing.json")
        )
        has_chapter_video = (course_path / "video.mp4").exists()
        has_kp_manifest = (course_path / "videos" / "manifest.json").exists()
        argv += ["--tts-only", directory, "--pages", pages]
        if has_chapter_video or has_kp_manifest or not has_course_files:
            argv.append("--then-video")
            argv += min_kp_argv
        if params.get("noChapterVideo") is True or (
            has_kp_manifest and not has_chapter_video and not params.get("mergeChapterVideo")
        ):
            argv.append("--no-chapter-video")
        if params.get("titleBar"):
            argv.append("--title-bar")
        if voice:
            argv += ["--voice", voice]
    elif kind == "video":
        directory = _course_dir(course_id)
        if not (Path(directory) / "audio" / "manifest.json").exists():
            raise ValueError("尚未合成音频，请先合成音频")
        argv += ["--video-only", directory]
        if not params.get("mergeChapterVideo") and params.get("noChapterVideo", True):
            argv.append("--no-chapter-video")
        if params.get("titleBar"):
            argv.append("--title-bar")
        argv += min_kp_argv
        regen_pages = str(params.get("regenPages") or "").replace(" ", "")
        if regen_pages:
            if not _PAGES_RE.match(regen_pages):
                raise ValueError("重跑页码范围写成 3,5,8 或 1-10 这样")
            argv += ["--regen-pages", regen_pages]

    return argv, course_id


def _number(params: dict[str, Any], key: str, low: float, high: float) -> float | None:
    """把界面传来的数字夹到合理区间；没传就是 None（不覆盖 CLI 默认值）。

    为什么不在前端夹：前端能改的东西都不该被信任，而且这几个数直接进命令行。
    """
    value = params.get(key)
    if value in (None, ""):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{key} 要是数字") from exc
    if not (low <= number <= high):
        raise ValueError(f"{key} 要在 {low}~{high} 之间")
    return number


def _fmt(number: float) -> str:
    """整数就写成 `45`，别写成 `45.0`（命令行与日志里好看，测试也稳）。"""
    return str(int(number)) if float(number).is_integer() else str(number)


def _safe_name(name: str) -> str:
    """目录名清洗：去掉路径分隔符与 Windows 不允许的字符（课件名里常见《》之类是允许的）。"""
    cleaned = re.sub(r'[\\/:*?"<>|]+', "_", name).strip(" .")
    return cleaned[:60] or "courseware"


def _course_dir(course_id: str) -> str:
    """课程目录名 → 绝对路径，且必须在 output/ 下（不接受任意路径）。"""
    if not course_id:
        raise ValueError("这个类型要指定课程")
    target = (paths.DEFAULT_OUT_DIR / course_id).resolve()
    try:
        target.relative_to(paths.DEFAULT_OUT_DIR.resolve())
    except ValueError as exc:
        raise ValueError("课程目录越界") from exc
    if not target.is_dir():
        raise ValueError(f"没有这门课：{course_id}")
    return str(target)


def run_cost(job_id: str) -> float:
    """这个任务到目前为止花了多少（读成本账本，CLI 每次调用完即时写入）。"""
    return float(store.run_usage(job_id)["cny"])


def run_tokens(job_id: str) -> tuple[int, int]:
    """这个任务到目前为止真实消耗的输入 / 输出 Token 数（读调用账本）。"""
    usage = store.run_usage(job_id)
    return int(usage.get("promptTokens") or 0), int(usage.get("completionTokens") or 0)


@dataclass
class Job:
    id: str
    kind: str
    course_id: str
    argv: list[str]
    log_path: Path
    budget_cny: float | None = None
    status: str = "running"          # running / done / failed / stopped / cost-capped
    returncode: int | None = None
    started_at: float = field(default_factory=time.time)
    #: 启动序号。Windows 的时钟粒度约 15 ms，同一瞬间起的两个任务 started_at 会相等，
    #: 只按时间排会顺序不定（测试偶发失败、界面上两条任务互换位置）。
    seq: int = 0
    ended_at: float | None = None
    progress: dict[str, Any] = field(default_factory=dict)
    cost_cny: float = 0.0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    note: str = ""
    _process: subprocess.Popen | None = None
    _stop_reason: str = ""

    @property
    def elapsed(self) -> float:
        if self.status == "queued":
            return 0.0
        return (self.ended_at or time.time()) - self.started_at

    @property
    def title(self) -> str:
        """任务名。只做某几页的「生成讲义与讲稿」把页码写上，免得在任务页里看着像整章重做。"""
        base = KINDS.get(self.kind, {}).get("title", self.kind)
        if self.kind == "notes" and "--pages" in self.argv:
            pages = self.argv[self.argv.index("--pages") + 1: self.argv.index("--pages") + 2]
            if pages:
                return f"{base}（第 {pages[0]} 页）"
        return base

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "kind": self.kind,
            "title": self.title,
            "paid": KINDS.get(self.kind, {}).get("paid", False),
            "courseId": self.course_id,
            "status": self.status,
            "returncode": self.returncode,
            "startedAt": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(self.started_at)),
            "elapsedSeconds": round(self.elapsed, 1),
            "progress": self.progress,
            "costCny": round(self.cost_cny, 4),
            "budgetCny": self.budget_cny,
            "promptTokens": self.prompt_tokens,
            "completionTokens": self.completion_tokens,
            "note": self.note,
            "command": " ".join(self.argv),
            "logPath": str(self.log_path),
        }

    def as_row(self) -> dict[str, Any]:
        """落库用。"""
        return {
            "id": self.id, "seq": self.seq, "kind": self.kind, "course_id": self.course_id,
            "argv": self.argv, "status": self.status, "returncode": self.returncode,
            "started_at": self.started_at, "ended_at": self.ended_at, "note": self.note,
            "budget_cny": self.budget_cny, "cost_cny": self.cost_cny,
            "progress": self.progress, "log_path": str(self.log_path),
        }

    @classmethod
    def from_row(cls, row: dict[str, Any]) -> "Job":
        argv = list(row.get("argv") or [])
        course_id = row.get("course_id") or ""
        if not course_id and row.get("kind") in PPT_KINDS and "--ppt" in argv[:-1]:
            # 旧版本导入后起的任务没记课程（任务中心显示「未关联课程」）：单个课件文件按文件名补上
            course_id = course_of_file(argv[argv.index("--ppt") + 1])
        prompt_tokens, completion_tokens = 0, 0
        if row.get("kind") in COSTED_KINDS:
            try:
                prompt_tokens, completion_tokens = run_tokens(row["id"])
            except Exception:
                pass
        return cls(
            id=row["id"], kind=row["kind"], course_id=course_id,
            # 日志路径是绝对路径：数据目录搬过家，老任务的日志在新位置（`paths.relocate`）
            argv=argv, log_path=paths.relocate(row.get("log_path") or ""),
            budget_cny=row.get("budget_cny"), status=row["status"],
            returncode=row.get("returncode"), started_at=row["started_at"],
            seq=row.get("seq") or 0, ended_at=row.get("ended_at"),
            progress=row.get("progress") or {}, cost_cny=row.get("cost_cny") or 0.0,
            prompt_tokens=prompt_tokens, completion_tokens=completion_tokens,
            note=row.get("note") or "",
        )


class JobRunner:
    """内存里管着正在跑的任务。单进程、单用户（桌面端），不需要分布式那套。"""

    def __init__(self, max_concurrent: int = MAX_CONCURRENT_JOBS) -> None:
        self._jobs: dict[str, Job] = {}
        self._queue: list[Job] = []
        self._lock = threading.Lock()
        self.max_concurrent = max(MIN_CONCURRENT_JOBS, min(MAX_CONCURRENT_JOBS_LIMIT, int(max_concurrent)))
        #: 是否把任务记录写进状态库。默认关：只有真正的服务进程才开（`server.main`），
        #: 测试与脚本里临时造的 runner 不该往库里写。
        self.persist = False

    def set_max_concurrent(self, limit: int) -> int:
        """动态更新批量重型任务并发上限；调大后立即拉起正在排队的任务。"""
        next_limit = max(MIN_CONCURRENT_JOBS, min(MAX_CONCURRENT_JOBS_LIMIT, int(limit)))
        with self._lock:
            prev = self.max_concurrent
            self.max_concurrent = next_limit
        if next_limit > prev:
            self._dispatch_next()
        return next_limit

    def enable_persistence(self) -> int:
        """开启落库，并把上次留下的任务记录读回来。返回被改判成"已中断"的任务数。

        上次还标着 running / queued 的任务：进程随服务一起没了，改成 interrupted。
        不改的话任务中心会永远显示一个"正在跑"的幽灵任务。
        """
        self.persist = True
        interrupted = 0
        with self._lock:
            for row in store.load_jobs():
                if row["id"] in self._jobs:
                    continue
                job = Job.from_row(row)
                if job.status in ("running", "queued"):
                    was_queued = job.status == "queued"
                    job.status = "interrupted"
                    job.ended_at = job.ended_at or time.time()
                    if was_queued:
                        job.started_at = job.ended_at
                    job.note = "服务重启，任务已中断。已完成的页面保留在缓存中，重新运行将继续。"
                    interrupted += 1
                    store.save_job(job.as_row())
                self._jobs[job.id] = job
        return interrupted

    def _save(self, job: Job) -> None:
        if not self.persist:
            return
        try:
            store.save_job(job.as_row())
        except Exception:                # 记录写不进去不该影响任务本身
            pass

    # ---------------------------------------------------------------- 查询

    def list(self, limit: int | None = 20) -> list[dict[str, Any]]:
        def _sort_key(j: Job) -> tuple[int, float, int]:
            # 进行中置顶（最新开始在前），排队中紧随其后（按入队先后，方便看下一章跑谁），已结束按时间倒序
            if j.status == "running":
                return (0, -j.started_at, -j.seq)
            if j.status == "queued":
                return (1, j.started_at, j.seq)
            return (2, -j.started_at, -j.seq)

        with self._lock:
            jobs = sorted(self._jobs.values(), key=_sort_key)
        if limit is None:
            picked = jobs
        else:
            # 进行中与排队中的任务全部保留，防止 20+ 章大课程批量排队时后续章节被硬截断而无法取消
            active = [j for j in jobs if j.status in ("running", "queued")]
            finished = [j for j in jobs if j.status not in ("running", "queued")]
            picked = active + finished[: max(0, limit - len(active))] if len(active) < limit else active
        return [j.as_dict() for j in picked]

    def get(self, job_id: str) -> Job | None:
        return self._jobs.get(job_id)

    # ---------------------------------------------------------------- 启动

    def start(
        self,
        kind: str,
        params: dict[str, Any],
        budget_cny: float | None = None,
    ) -> Job:
        argv, course_id = build_argv(kind, params)

        # 课程 → 源课件：开跑就记，跑的这段时间里编辑器和课程页靠它找到课件。
        # 单个课件文件只在课程名就是文件名时记（老师在某门课里换填一份别名的课件，产物会落到另一个目录）；
        # 课件包沿用以前的规则：预检时记，其余等跑完从日志里认出章节目录（`_remember_output`）
        ppt = str(params.get("ppt") or "").strip()
        if ppt and course_id and kind in PPT_KINDS:
            single = course_of_file(ppt)
            if (single and single == course_id) or (not single and kind in ("dry-run", "render")):
                remember_source(course_id, ppt)

        job_id = f"{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:4]}"
        JOBS_DIR.mkdir(parents=True, exist_ok=True)
        log_path = JOBS_DIR / f"{job_id}.log"
        if kind in COSTED_KINDS:
            # 账本按任务编号记账；预算由 CLI 自己守（到了就停，退出码 4）。
            # 合成音频（tts / page）以前不传：edge-tts 不花钱。换成 DeepSeek 语音合成后要计费，
            # 不传任务编号，任务页的「已花」一直是 0，费用上限也不起作用
            argv += ["--run-id", job_id]
            if budget_cny:
                argv += ["--budget-cny", _fmt(budget_cny)]
        job = Job(id=job_id, kind=kind, course_id=course_id, argv=argv, log_path=log_path, budget_cny=budget_cny)

        should_queue = False
        with self._lock:
            job.seq = len(self._jobs) + 1
            self._jobs[job_id] = job
            if kind in HEAVY_KINDS:
                running_heavy = sum(
                    1 for j in self._jobs.values()
                    if j is not job and j.kind in HEAVY_KINDS and j.status == "running"
                )
                if running_heavy >= self.max_concurrent:
                    should_queue = True
                    job.status = "queued"
                    job.note = "排队中，等待前序任务完成…"
                    job.progress = {"stage": "排队中"}
                    self._queue.append(job)

        if should_queue:
            self._save(job)
            return job

        self._launch(job)
        return job

    def _launch(self, job: Job) -> None:
        """真正拉起子进程并启动监控线程。"""
        cwd = cli_cwd()
        popen_kw: dict[str, Any] = {
            "cwd": str(cwd),
            "stdout": None,
            "stderr": subprocess.STDOUT,
            "stdin": subprocess.DEVNULL,
            "creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0),
        }
        if sys.platform != "win32":
            popen_kw["start_new_session"] = True
        with job.log_path.open("w", encoding="utf-8", errors="ignore") as handle:
            safe_cmd = [
                "***" if i > 0 and job.argv[i - 1] == "--api-key" else arg
                for i, arg in enumerate(job.argv)
            ]
            handle.write(f"$ {' '.join(safe_cmd)}\n\n")
            handle.flush()
            popen_kw["stdout"] = handle
            process = subprocess.Popen(job.argv, **popen_kw)  # noqa: S603 - argv 由白名单拼出来，不是 shell
        job._process = process
        self._save(job)
        threading.Thread(target=self._monitor, args=(job,), daemon=True).start()

    def _dispatch_next(self) -> None:
        """若有空槽且队列里还有等待中的重型任务，按先来后到拉起下一个。"""
        to_launch: list[Job] = []
        with self._lock:
            while self._queue:
                running_heavy = sum(
                    1 for j in self._jobs.values()
                    if j.kind in HEAVY_KINDS and j.status == "running"
                )
                if running_heavy >= self.max_concurrent:
                    break
                nxt = self._queue.pop(0)
                if nxt.status != "queued":
                    continue
                nxt.status = "running"
                nxt.started_at = time.time()
                nxt.note = ""
                nxt.progress = {}
                to_launch.append(nxt)
        for nxt in to_launch:
            try:
                self._launch(nxt)
            except Exception as exc:  # noqa: BLE001
                nxt.status = "failed"
                nxt.ended_at = time.time()
                nxt.note = f"排队任务启动失败：{exc}"
                self._save(nxt)

    # ---------------------------------------------------------------- 监控

    def _monitor(self, job: Job) -> None:
        last_cost_check = 0.0
        log_offset = 0
        costed = job.kind in COSTED_KINDS or bool(KINDS.get(job.kind, {}).get("paid"))
        try:
            while True:
                code = job._process.poll() if job._process else 0
                now = time.time()

                # 用量统计：每 2 秒读一次账本（单次查询取费用与 token）
                if costed and now - last_cost_check > 2:
                    last_cost_check = now
                    try:
                        usage = store.run_usage(job.id)
                        job.cost_cny = float(usage["cny"])
                        job.prompt_tokens = int(usage.get("promptTokens") or 0)
                        job.completion_tokens = int(usage.get("completionTokens") or 0)
                    except Exception:
                        pass

                # 增量读日志解析进度，避免大日志每 0.7s 全量读取扫描
                try:
                    with job.log_path.open("rb") as fh:
                        fh.seek(log_offset)
                        chunk = fh.read()
                        if chunk:
                            last_nl = chunk.rfind(b"\n")
                            if last_nl >= 0:
                                chunk = chunk[: last_nl + 1]
                                log_offset += len(chunk)
                            elif code is not None:
                                log_offset += len(chunk)
                            else:
                                chunk = b""
                    if chunk:
                        text = chunk.decode("utf-8", errors="ignore")
                        job.progress = _apply_progress_text(job.kind, job.progress, text)
                except OSError:
                    pass

                if code is not None:
                    break
                time.sleep(0.7)

            job.returncode = code
            job.ended_at = time.time()
            if costed:
                try:
                    usage = store.run_usage(job.id)
                    job.cost_cny = float(usage["cny"])
                    job.prompt_tokens = int(usage.get("promptTokens") or 0)
                    job.completion_tokens = int(usage.get("completionTokens") or 0)
                except Exception:
                    pass
            if job.status == "running":  # 不是手动停的
                if code == EXIT_BUDGET and job.budget_cny:
                    job.status = "cost-capped"
                    job.note = (
                        f"已用约 ¥{job.cost_cny:.3f}，达到费用上限 ¥{job.budget_cny:.2f}，任务已停止。"
                        "已完成的页面保留在缓存中，提高上限后重新运行将继续。"
                    )
                elif code == 0:
                    job.status = "done"
                    failed_pages = 0
                    try:
                        tail_text = job.log_path.read_text(encoding="utf-8", errors="replace")[-4000:]
                        m_fail = re.findall(r"⚠️\s*(\d+)\s*页有错误", tail_text)
                        if m_fail:
                            failed_pages = int(m_fail[-1])
                    except OSError:
                        pass
                    if failed_pages > 0:
                        job.note = f"已完成，但有 {failed_pages} 页生成失败（请检查模型配置后点击重试失败页）"
                    else:
                        job.note = job.note or "已完成"
                    # 成功了才记映射：失败的任务不该让"这个课件已生成过"变成真
                    if not job.course_id:
                        self._remember_output(job)
                else:
                    job.status = "failed"
                    job.note = job.note or f"退出码 {code}，详见日志"
        except Exception as exc:  # 监控线程绝不能把服务带崩
            job.status = "failed"
            job.note = f"任务监控异常：{exc}"
            job.ended_at = job.ended_at or time.time()
        finally:
            self._save(job)
            self._dispatch_next()

    def _terminate(self, job: Job) -> None:
        """结束任务进程，连同它起的子进程。

        合成视频时 CLI 会同时起几个 ffmpeg（逐页并行编码，最多 4 路）。只结束 Python 进程的话，
        这些 ffmpeg 会继续把手上那页编完，任务显示「已停止」，CPU 还满着。
        Windows 上用 `taskkill /T` 按这个任务自己的进程号结束整棵进程树，不按进程名杀。
        """
        process = job._process
        if not process:
            return
        # 只对真的子进程这么做（测试里的假进程没有真实进程号，不能拿去 taskkill）
        if sys.platform == "win32" and isinstance(process, _POPEN) and process.poll() is None:
            try:
                subprocess.run(
                    ["taskkill", "/F", "/T", "/PID", str(process.pid)],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
                    timeout=15, check=False,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
            except Exception:
                pass
        elif sys.platform != "win32" and isinstance(process, _POPEN) and process.poll() is None:
            try:
                import signal
                os.killpg(os.getpgid(process.pid), signal.SIGTERM)
            except Exception:
                pass
        try:
            process.terminate()
        except Exception:
            pass

    def _remember_output(self, job: Job) -> None:
        """任务成功后，从日志里认出产物目录，把「课程 → 源课件」记下来。

        为什么这么做：界面要判断"导入的这个 PPT 生成过没有"（`/api/imported` 的 `generated`），
        靠的就是这份映射。而导入后起的任务只给了 `--ppt`（还不知道产物目录叫什么名字），
        所以让它跑完自己从日志里的 `✅ 已写出：…\\output\\<目录>\\…` 反推。
        """
        if "--ppt" not in job.argv:
            return
        ppt = job.argv[job.argv.index("--ppt") + 1]
        if not ppt:
            return
        try:
            text = job.log_path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            return
        names = [m for m in _OUTPUT_RE.findall(text) if m not in ("jobs-work", "imported")]
        if not names:
            return
        # 取最后一个：一次任务只写一个产物目录，最后写出的那个就是它
        remember_source(names[-1], ppt)

    # ---------------------------------------------------------------- 停止

    def stop(self, job_id: str, reason: str = "manual") -> Job | None:
        job = self._jobs.get(job_id)
        if not job or job.status not in ("running", "queued"):
            return job
        if job.status == "queued":
            with self._lock:
                self._queue = [j for j in self._queue if j.id != job_id]
                now = time.time()
                job.status = "stopped"
                job._stop_reason = reason
                job.started_at = now
                job.ended_at = now
                job.note = "已取消排队。"
            self._save(job)
            return job
        job.status = "stopped"
        job._stop_reason = reason
        job.note = (
            "任务已停止。已完成的页面保留在缓存中，重新运行将继续。"
        )
        self._terminate(job)
        self._save(job)
        self._dispatch_next()
        return job

    def stop_all(self, reason: str = "manual") -> list[Job]:
        """原子停止全部排队与运行中的任务：先清空等待队列，再终止运行中进程，绝不触发后续排队任务起跑。"""
        now = time.time()
        stopped: list[Job] = []
        running_to_kill: list[Job] = []
        with self._lock:
            queued_jobs = list(self._queue)
            self._queue.clear()
            for job in queued_jobs:
                if job.status == "queued":
                    job.status = "stopped"
                    job._stop_reason = reason
                    job.started_at = now
                    job.ended_at = now
                    job.note = "已取消排队。"
                    stopped.append(job)
            for job in self._jobs.values():
                if job.status == "queued":
                    job.status = "stopped"
                    job._stop_reason = reason
                    job.started_at = now
                    job.ended_at = now
                    job.note = "已取消排队。"
                    stopped.append(job)
                elif job.status == "running":
                    job.status = "stopped"
                    job._stop_reason = reason
                    job.note = "任务已停止。已完成的页面保留在缓存中，重新运行将继续。"
                    stopped.append(job)
                    running_to_kill.append(job)
        for job in running_to_kill:
            self._terminate(job)
        for job in stopped:
            self._save(job)
        return stopped

    def retry(self, job_id: str) -> Job:
        """基于已结束（失败/停止/中断）任务的原参数重新发起一次任务，并默认保留断点续传避免重复计费。"""
        old = self._jobs.get(job_id)
        if old is None:
            raise KeyError(job_id)
        if old.status in ("running", "queued"):
            raise ValueError("该任务正在运行或排队中，无需重试")
        if not old.argv:
            raise ValueError("该任务缺少启动参数，无法直接重试")

        new_id = f"{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:4]}"
        JOBS_DIR.mkdir(parents=True, exist_ok=True)
        log_path = JOBS_DIR / f"{new_id}.log"

        argv: list[str] = []
        skip_next = False
        has_run_id = False
        for i, tok in enumerate(old.argv):
            if skip_next:
                skip_next = False
                continue
            if tok == "--no-resume":
                # 重试默认复用已完成页面，避免整章重算重复扣费
                continue
            if tok == "--run-id":
                argv += ["--run-id", new_id]
                has_run_id = True
                skip_next = True
                continue
            argv.append(tok)
        if old.kind in COSTED_KINDS and not has_run_id:
            argv += ["--run-id", new_id]

        job = Job(
            id=new_id,
            kind=old.kind,
            course_id=old.course_id,
            argv=argv,
            log_path=log_path,
            budget_cny=old.budget_cny,
        )
        should_queue = False
        with self._lock:
            job.seq = max((j.seq for j in self._jobs.values()), default=0) + 1
            self._jobs[new_id] = job
            if old.kind in HEAVY_KINDS:
                running_heavy = sum(
                    1 for j in self._jobs.values()
                    if j is not job and j.kind in HEAVY_KINDS and j.status == "running"
                )
                if running_heavy >= self.max_concurrent:
                    should_queue = True
                    job.status = "queued"
                    job.note = "排队中，等待前序任务完成…"
                    job.progress = {"stage": "排队中"}
                    self._queue.append(job)

        if should_queue:
            self._save(job)
            return job

        self._launch(job)
        return job

    def clear_finished(self) -> int:
        """清理所有已结束（成功/失败/已停止/已中断）的历史任务，保留进行中与排队中的任务。"""
        with self._lock:
            finished_ids = [
                jid for jid, j in self._jobs.items()
                if j.status not in ("running", "queued")
            ]
            for jid in finished_ids:
                self._jobs.pop(jid, None)
        if self.persist and finished_ids:
            try:
                store.delete_jobs(finished_ids)
            except Exception:
                pass
        return len(finished_ids)

    def tail_log(self, job_id: str, lines: int = 40) -> list[str]:
        job = self._jobs.get(job_id)
        if not job or not job.log_path.exists():
            return []
        text = job.log_path.read_text(encoding="utf-8", errors="ignore")
        return text.splitlines()[-lines:]


#: 进程内单例（Flask 单进程跑，够用）
runner = JobRunner()
