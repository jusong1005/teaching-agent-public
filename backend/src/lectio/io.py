"""课件的载入与产物写出。"""

from __future__ import annotations

import json
import zipfile
from pathlib import Path

from .config import VISION_REQUIRED_CHARS, needs_vision
from .models import Slide
from . import pacing
from .ppt import convert_and_render, detect_figures, pptx_for, read_for_preflight


# ---------------------------------------------------------------- 载入

def slides_from_images(
    images_dir: Path,
    text_json: Path | None = None,
    chapter_key: str | None = None,
) -> list[Slide]:
    """从已有的渲染图目录组装 Slide 列表。

    配合 `--text-json` 可以带上文字层，跳过 PPT 转换（不需要装 Office）。
    """
    imgs = sorted(images_dir.glob("*.png")) or sorted(images_dir.glob("*.jpg"))
    texts: list[str] = []

    if text_json and Path(text_json).exists():
        data = json.loads(Path(text_json).read_text(encoding="utf-8"))
        key = chapter_key or next(iter(data), None)
        if key and key in data:
            texts = [s.get("text", "") for s in data[key]["slides"]]

    return [
        Slide(index=i + 1, image_path=str(p),
              raw_text=texts[i] if i < len(texts) else "")
        for i, p in enumerate(imgs)
    ]


def _fix_zip_name(info: zipfile.ZipInfo) -> str:
    """修正 zip 里的中文文件名。

    说明：本项目的 ppt.zip 其实带 Info-ZIP Unicode Path 扩展字段，
    Python 3.12 的 zipfile 能直接解出正确中文名，不需要修正。
    这里保留兜底逻辑，用于处理其他来源、没有该扩展字段的 zip。
    """
    nm = info.filename
    if not (info.flag_bits & 0x800):
        try:
            nm = nm.encode("cp437").decode("gbk")
        except Exception:
            pass
    return nm


def extract_chapter_from_zip(zip_path: Path, chapter: int, out_dir: Path) -> Path:
    """从课件 zip 中取出指定章节的 .ppt。"""
    out_dir.mkdir(parents=True, exist_ok=True)

    with zipfile.ZipFile(zip_path) as z:
        entries: list[tuple[str, zipfile.ZipInfo]] = []
        for info in z.infolist():
            if info.is_dir():
                continue
            entries.append((_fix_zip_name(info), info))
        entries.sort(key=lambda x: x[0])

        target = next(
            ((nm, info) for nm, info in entries if f"第{chapter}章" in Path(nm).name),
            None,
        )
        if target is None:
            available = ", ".join(Path(nm).name for nm, _ in entries)
            raise SystemExit(
                f"在 {Path(zip_path).name} 中找不到第 {chapter} 章。\n现有条目：{available}")

        name, info = target
        max_chapter_bytes = 500 * 1024 * 1024
        if info.file_size > max_chapter_bytes:
            raise ValueError(f"章节课件「{Path(name).name}」解压后超过 500 MB 上限")
        ppt_path = out_dir / Path(name).name
        if not ppt_path.exists():
            written = 0
            tmp = ppt_path.with_suffix(ppt_path.suffix + ".tmp")
            try:
                with z.open(info) as src, tmp.open("wb") as dst:
                    while chunk := src.read(1024 * 1024):
                        written += len(chunk)
                        if written > max_chapter_bytes:
                            raise ValueError(f"章节课件「{Path(name).name}」解压体积超过 500 MB 上限")
                        dst.write(chunk)
                tmp.replace(ppt_path)
            except Exception:
                tmp.unlink(missing_ok=True)
                raise

    return ppt_path


def slides_from_ppt(ppt_path: Path, work_dir: Path,
                    renderer: str | None = None,
                    render: bool = True) -> tuple[list[Slide], str]:
    """转换 + 渲染 + 抽文字层，组装 Slide 列表。`renderer` 见 `ppt.convert_and_render`。

    `render=False`（文本预检）：`.pptx` 与 OLE2 `.ppt` 只读文字、不启动 Office，见 `ppt.read_for_preflight`；
    这时页数按文字层算，没有渲染图的页 `image_path` 为空串。
    """
    reader = convert_and_render if render else read_for_preflight
    pngs, texts = reader(ppt_path, work_dir, renderer=renderer)
    # 页上有没有内容图（只认得出 .pptx / 转换好的 pptx；PDF 和图片目录照旧只看字数）
    figures = detect_figures(pptx_for(ppt_path, work_dir), texts)
    slides = [
        Slide(index=i + 1, image_path=str(pngs[i]) if i < len(pngs) else "",
              raw_text=texts[i] if i < len(texts) else "",
              has_figure=figures[i] if i < len(figures) else False)
        for i in range(len(pngs) or len(texts))
    ]
    return slides, Path(ppt_path).stem


def filter_pages(slides: list[Slide], keep: set[int]) -> list[Slide]:
    return [s for s in slides if s.index in keep]


# ---------------------------------------------------------------- 写出

def write_preflight_pages(slides: list[Slide], out_dir: Path, title: str = "") -> Path:
    """写出预检页面清单 `pages.json`（保留原字段兼容，补齐 `section` 与 `raw_text`）。"""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    # 在局部轻量副本上按两级节号跑一次 assign_sections，不破坏调用方传入对象的已有 section
    inferred_sections: list[str] = []
    if slides:
        probes = [Slide(index=s.index, raw_text=s.raw_text or "") for s in slides]
        pacing.assign_sections(probes, 2)
        inferred_sections = [p.section for p in probes]

    total_pages = max((s.index for s in slides), default=len(slides))
    pages = []
    for i, s in enumerate(slides):
        page_type = (
            s.page_type
            if s.page_type in pacing.PAGE_CATEGORY_LABELS
            else pacing.classify_page_category(
                s.index, total_pages, s.raw_text or "", has_figure=s.has_figure
            )
        )
        pages.append(
            {
                "index": s.index,
                "chars": s.text_len,
                "section": s.section or (inferred_sections[i] if i < len(inferred_sections) else ""),
                "topic": _first_line(s.raw_text),
                "raw_text": s.raw_text or "",
                "image": s.image_path,
                "needsVision": needs_vision(s.text_len, s.has_figure),
                "hasFigure": s.has_figure,
                "pageType": page_type,
                "pageTypeLabel": pacing.PAGE_CATEGORY_LABELS.get(page_type, "正文纯文字页"),
            }
        )
    pages_path = out_dir / "pages.json"
    pages_path.write_text(
        json.dumps(
            {
                "title": title or out_dir.name,
                "kind": "text-only",
                "note": "--dry-run 的产物：只有文字层（.pptx / .ppt 预检不渲染，image 为空），讲义与讲稿还没生成",
                "pages": pages,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    return pages_path


def write_text_only(slides: list[Slide], title: str, out_dir: Path) -> Path:
    """`--dry-run` 的产物：只有文字层，不调模型。

    除了给人看的 `文字层.md`，还写一份 **`pages.json`**（机器读的页面清单）。
    为什么需要它：预检不生成 report.json，于是"这一门有几页、渲染图在哪"就无从得知——
    老师导入 PPT 预检完，界面显示 0 页、看不到任何一页。有了这份清单，
    产物目录自己就知道有哪些页（界面据此列出页面与渲染图）。

    `.pptx` / OLE2 `.ppt` 的预检不渲染（`ppt.read_for_preflight`），页面的 `image` 是空串：字段照旧写，
    `server.py` 据此给出 `hasImage: false`、`imageUrl: null`。
    """
    out_dir.mkdir(parents=True, exist_ok=True)

    lines = [
        f"# {title}（文字层抽取结果）\n",
        f"> 共 {len(slides)} 页；本文件只包含从 PPT 直接抽取的文字，未调用任何模型。\n",
        f"> 标记「图多字少·需视觉模型」的页面，文字量不足 {VISION_REQUIRED_CHARS} 字，"
        f"语义基本都在图里；标记「图文混排·需视觉模型」的页面字够多，但页上有设备照片、"
        f"结构图、流程图这类内容图，只看文字会漏掉。\n",
    ]
    for s in slides:
        tag = ("【图多字少·需视觉模型】" if s.text_scarce
               else "【图文混排·需视觉模型】" if s.has_figure else "")
        lines.append(f"\n---\n\n## 第 {s.index} 页 {tag}\n")
        lines.append(f"- 字符数：{s.text_len}" + ("" if s.image_path else "\n"))
        if s.image_path:
            lines.append(f"- 图片：`{Path(s.image_path).name}`\n")
        lines.append((s.raw_text or "（文字层为空）") + "\n")

    target = out_dir / "文字层.md"
    target.write_text("\n".join(lines), encoding="utf-8")
    write_preflight_pages(slides, out_dir, title=title)
    return target


def _first_line(text: str, limit: int = 40) -> str:
    """取原文第一行当"这一页讲什么"（给左栏用；没有就返回空串）。"""
    for line in (text or "").splitlines():
        clean = line.strip().lstrip("#-·•　 ")
        if len(clean) >= 2:
            return clean[:limit]
    return ""


def write_notes(slides: list[Slide], title: str, out_dir: Path) -> dict[str, Path]:
    """写出逐页讲义 + 合并稿。"""
    notes_dir = out_dir / "notes"
    notes_dir.mkdir(parents=True, exist_ok=True)

    merged = [f"# {title} 讲义\n", f"> 共 {len(slides)} 页\n"]
    for s in slides:
        body = s.body
        (notes_dir / f"page_{s.index:03d}.md").write_text(body, encoding="utf-8")
        merged.append(f"\n---\n\n## 第 {s.index} 页\n")
        if s.topic:
            merged.append(f"**主题**：{s.topic}\n")
        merged.append(body + "\n")

    merged_path = out_dir / "notes.md"
    merged_path.write_text("\n".join(merged), encoding="utf-8")

    return {"notes_md": merged_path, "notes_dir": notes_dir}


def write_audio(report, title: str, out_dir: Path) -> dict[str, Path]:
    """写出音频清单（音频文件本身由 `tts.run_tts` 写）。"""
    from .tts import render_markdown as render_audio_markdown   # 避免顶层循环依赖

    audio_dir = Path(out_dir) / "audio"
    audio_dir.mkdir(parents=True, exist_ok=True)

    md_path = Path(out_dir) / "音频清单.md"
    md_path.write_text(render_audio_markdown(report, title), encoding="utf-8")

    return {"audio_dir": audio_dir,
            "audio_manifest": audio_dir / "manifest.json",
            "audio_md": md_path}


def write_video(report, title: str, out_dir: Path) -> dict[str, Path]:
    """写出视频清单（视频文件本身由 `video.render_video` 写）。"""
    from .video import render_markdown as render_video_markdown   # 避免顶层循环依赖

    md_path = Path(out_dir) / "视频清单.md"
    md_path.write_text(render_video_markdown(report, title), encoding="utf-8")
    return {"video_md": md_path,
            "video": Path(report.output) if report.output else Path("")}


def write_report(report: dict, out_dir: Path) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    target = out_dir / "report.json"
    target.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return target


# ---------------------------------------------------------------- 讲稿

def write_scripts(
    slides: list[Slide],
    title: str,
    out_dir: Path,
    pacing_report,
) -> dict[str, Path]:
    """写出口播讲稿与时长表。

    三份产物对应三种用法：

    | 文件 | 给谁用 |
    | --- | --- |
    | `讲稿.md` / `讲稿/page_*.md` | 教师审校与口播朗读稿（自然标点断句，不含方括号标记） |
    | `讲稿/TTS稿.md` | 送语音合成：逐页分块便于对齐画面 |
    | `时长表.md` / `pacing.json` | 控时：每页字数、预算、预计时长，超了哪一页一眼可见 |

    `TTS稿.md` 里**保留 `## 第 N 页` 分块**——视频合成要按页切音频、
    按页对齐幻灯片，页码就是分块依据，所以不能写成一大段。
    """
    scripts_dir = out_dir / "讲稿"
    scripts_dir.mkdir(parents=True, exist_ok=True)

    merged = [
        f"# {title} 口播讲稿\n",
        f"> 共 {len(slides)} 页。这是一份**要念出来的话**（不是给人看的讲义）。\n",
        f"> 语速按 {pacing_report.chars_per_min:.0f} 字/分钟估算，"
        f"预计总时长 {pacing.format_time(pacing_report.total_seconds)}；"
        f"每一节目标不超过 {pacing_report.target_minutes:g} 分钟。\n",
        "> 送 TTS 的分块稿见 `讲稿/TTS稿.md`。\n",
    ]
    tts = [
        f"# {title} TTS 稿\n",
        "> 按 `## 第 N 页` 分块，供语音合成与音画对齐。\n",
    ]

    for s in slides:
        body = s.script_body
        (scripts_dir / f"page_{s.index:03d}.md").write_text(body, encoding="utf-8")

        merged.append(f"\n---\n\n## 第 {s.index} 页（节 {s.section or pacing.UNLABELED_SECTION}）\n")
        if s.topic:
            merged.append(f"**主题**：{s.topic}\n")
        merged.append(body + "\n")

        tts.append(f"\n---\n\n## 第 {s.index} 页\n")
        tts.append((pacing.strip_pause_marks(s.script_tts) or s.script_clean or body) + "\n")

    # 朗读稿单独存一份：`--tts-only` 只读这个目录，不读缓存
    speech = {str(s.index): {"src": s.script_tts_src, "text": s.script_tts}
              for s in slides if s.script_tts and s.script_tts_src}
    speech_path = scripts_dir / SPEECH_TEXT_FILE
    if speech:
        speech_path.write_text(json.dumps(speech, ensure_ascii=False, indent=2), encoding="utf-8")
    elif speech_path.exists():
        speech_path.unlink()

    merged_path = out_dir / "讲稿.md"
    merged_path.write_text("\n".join(merged), encoding="utf-8")
    tts_path = scripts_dir / "TTS稿.md"
    tts_path.write_text("\n".join(tts), encoding="utf-8")

    timing_md = out_dir / "时长表.md"
    timing_md.write_text(pacing.render_markdown(pacing_report, title), encoding="utf-8")

    timing_json = out_dir / "pacing.json"
    timing_json.write_text(
        json.dumps(pacing_report.to_dict(), ensure_ascii=False, indent=2),
        encoding="utf-8")

    return {
        "scripts_md": merged_path,
        "scripts_dir": scripts_dir,
        "tts_md": tts_path,
        "timing_md": timing_md,
        "pacing_json": timing_json,
    }


#: 朗读稿（页码 → 对应讲稿的指纹 + 正文），放在 `讲稿/` 目录里
SPEECH_TEXT_FILE = "朗读稿.json"


def load_speech_texts(out_dir: Path) -> dict[int, dict[str, str]]:
    """读 `讲稿/朗读稿.json`。没有或读不出来都返回空表。"""
    try:
        data = json.loads((Path(out_dir) / "讲稿" / SPEECH_TEXT_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    out: dict[int, dict[str, str]] = {}
    if isinstance(data, dict):
        for key, item in data.items():
            if str(key).isdigit() and isinstance(item, dict) and item.get("text"):
                out[int(key)] = {"src": str(item.get("src") or ""), "text": str(item["text"])}
    return out


# ---------------------------------------------------------------- 质量自检

def write_quality(quality, title: str, out_dir: Path) -> dict[str, Path]:
    """写出质量自检的两种格式：给人看的清单 + 给程序用的 JSON。"""
    from .quality import render_markdown      # 避免顶层循环依赖

    out_dir.mkdir(parents=True, exist_ok=True)

    md_path = out_dir / "待复核清单.md"
    md_path.write_text(render_markdown(quality, title), encoding="utf-8")

    json_path = out_dir / "quality.json"
    json_path.write_text(
        json.dumps(quality.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")

    return {"quality_md": md_path, "quality_json": json_path}
