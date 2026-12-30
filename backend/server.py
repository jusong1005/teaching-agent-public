"""本机 API 服务：把已有的**产物目录**与流水线状态暴露给前端。

设计约束（为什么是这样写的）
----------------------------
1. **不重复实现流水线**：所有路径都走 `lectio.paths`，和 `python -m backend.cli` 完全一致，
   所以 API 看到的目录与 CLI 读写的目录是同一个（`output/` 与 `.work/`）。
2. **只读为主**：这一版只暴露"看"的接口（课程库、时长账、逐页讲义/讲稿、图片/音频文件），
   生成类动作仍然由 CLI 跑（前端会把命令给你）。写接口等真实需求再补，避免两套状态。
3. **零新增依赖**：Flask 已在环境里（FastAPI/uvicorn 没装）；引擎探测用 winreg，不启动 COM。
4. **数据是现成的**：`output/<标题>/report.json` 里有逐页 `raw_text / note / note_final / script /
   script_clean / section / char_budget / seconds / used_vision / error`，
   `pacing.json` 里有 `pages[] / sections[] / chapter_minutes / chars_per_min / chapter_over ...`——
   前端要展示的东西基本都在里面，API 只做整理。

启动：
    python -m backend.server                 # 127.0.0.1:8765
    python -m backend.server --port 9000     # 换端口（前端用 VITE_API_BASE 指过来）

桌面端约定（sidecar 契约）
--------------------------
这个进程是**桌面壳的子进程**，不是公网服务。所以：

* 默认只监听 `127.0.0.1`；监听别的地址会打印告警（课件产物不该暴露到局域网）；
* 端口默认固定 `8765`；壳启动前先探测 `/api/health`，**已有实例就直接复用**，不重复起；
* `/api/health` 回 `version` / `pid` / `startedAt`，壳用它确认"对端是不是我拉起的那个进程"；
  壳起的进程还带 `shellPid`（环境变量 `LECTIO_SHELL_PID`）：起它的壳已经不在了，
  就是上次崩溃留下的孤儿，壳会先结束它再起新的；命令行起的没有这个字段，照旧复用；
* 不往磁盘写任何状态（只读服务），壳杀掉进程即可，没有清理工作。

> ⚠️ Windows 上 `SO_REUSEADDR` 允许**两个进程同时绑同一端口**，第二个会静默服务旧代码
> （踩过：改了字段名却一直读到老结果）。所以单实例守卫不能省。
"""

from __future__ import annotations

import argparse
import hmac
import json
import math
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
import zipfile
from pathlib import Path
from typing import Any

# 允许直接 `python backend/server.py` 或 `python -m backend.server` 运行：
# 把 src/ 与本目录（backend/，jobs.py 在这儿）都加进 sys.path
_BACKEND_DIR = Path(__file__).resolve().parent
_SRC = _BACKEND_DIR / "src"
for _path in (_SRC, _BACKEND_DIR):
    if _path.is_dir() and str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from flask import Flask, Response, abort, jsonify, request, send_file  # noqa: E402
from werkzeug.exceptions import HTTPException  # noqa: E402

from lectio import cost as cost_mod  # noqa: E402
from lectio import io as ta_io  # noqa: E402
from lectio import __version__  # noqa: E402
from lectio import knowledge  # noqa: E402
from lectio import paths  # noqa: E402
from lectio import pacing as pacing_mod  # noqa: E402
from lectio import providers as providers_mod  # noqa: E402
from lectio import prompts as prompts_mod  # noqa: E402
from lectio import secretbox  # noqa: E402
from lectio import source_text as source_text_mod  # noqa: E402
from lectio import store  # noqa: E402
from lectio import speech_rate  # noqa: E402
from lectio.textutil import parse_page_spec  # noqa: E402
from lectio.video import find_ffmpeg  # noqa: E402

import catalog  # noqa: E402
from jobs import KINDS, PPT_KINDS, VOICE_ERROR, build_argv, forget_source, known_source, runner, valid_voice  # noqa: E402
from jobs import _load_sources as _job_sources  # noqa: E402

# ---------------------------------------------------------------- 常量

#: 与 lectio.__version__ / pyproject.toml 保持单一来源（桌面壳用它判断要不要提示"后端要重启"）
SERVICE = "lectio"
DEFAULT_PORT = 8765
STARTED_AT = time.time()

#: 定价表已抽到 `lectio.cost`（单一来源，任务层的成本熔断也用它）

VIDEO_NAME = "video.mp4"

#: 导入的课件放这儿（老师从界面选的本地 PPT）
IMPORT_DIR = paths.DATA_DIR / "imported"
#: 课件本身：老式 .ppt 走 COM / LibreOffice 转换，.pptx 直接读，.pdf 免 Office 直通
SLIDE_EXTS = (".ppt", ".pptx", ".pdf")
#: 直接导入的幻灯片图片（导入时自动按自然顺序打包成 .pdf 并预填 PNG 缓存，免 Office 渲染）
IMAGE_EXTS = (".png", ".jpg", ".jpeg", ".webp", ".bmp")
#: 课件压缩包（导入时拆成一章一份，见 `_expand_zip`）：zip 用 Python 自带的，其余用系统自带的 tar
ARCHIVE_EXTS = (".zip", ".7z", ".rar", ".tar", ".tar.gz", ".tgz", ".tar.bz2", ".tbz2", ".tar.xz", ".txz")
#: 「待生成」里列哪些文件。压缩包导入时就拆开了，只有旧版本留下、被课程当作源文件用过的 zip 还在
ALLOWED_IMPORT = {".ppt", ".pptx", ".pdf", ".zip"}
#: 导入时报给老师的格式说明
IMPORT_FORMATS = ".ppt / .pptx / .pdf、幻灯片图片（.png / .jpg / .webp），或课件压缩包（.zip / .7z / .rar / .tar.gz）"
#: 上传上限（MB）。127 MB 的整包课件是常见量级，留足余量但不至于把磁盘写满
MAX_IMPORT_MB = 400

app = Flask(__name__)
app.json.ensure_ascii = False
app.config["MAX_CONTENT_LENGTH"] = (MAX_IMPORT_MB + 16) * 1024 * 1024
_COURSE_OP_LOCK = threading.Lock()

_REQ_LOG: list[dict[str, Any]] = []


# ---------------------------------------------------------------- 小工具


def _read_json(path: Path) -> dict[str, Any] | None:
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return None


def _same_file_content(a: Path, b: Path) -> bool:
    """判断两个文件大小与字节内容是否完全一致（流式分块比对，不占大内存）。"""
    try:
        if not (a.is_file() and b.is_file()):
            return False
        if a.resolve() == b.resolve():
            return True
        if a.stat().st_size != b.stat().st_size:
            return False
        with a.open("rb") as fa, b.open("rb") as fb:
            while True:
                ca = fa.read(1024 * 1024)
                cb = fb.read(1024 * 1024)
                if ca != cb:
                    return False
                if not ca:
                    return True
    except OSError:
        return False


def _unique_path(target: Path) -> Path:
    """同名文件不覆盖：`第5章.ppt` 已存在就写 `第5章-2.ppt`。老师重复导入同一个文件很常见。"""
    if not target.exists():
        return target
    for n in range(2, 100):
        candidate = target.with_name(f"{target.stem}-{n}{target.suffix}")
        if not candidate.exists():
            return candidate
    raise RuntimeError(f"同名文件太多：{target.name}")


def _zip_chapters(zip_path: Path) -> list[dict[str, Any]]:
    """看一眼压缩包里有哪些章（**只读名单，不解压**）。"""
    import zipfile

    out: list[dict[str, Any]] = []
    try:
        with zipfile.ZipFile(zip_path) as zf:
            for info in zf.infolist():
                name = Path(info.filename).name
                if name.startswith("~$") or not name.lower().endswith((".ppt", ".pptx")):
                    continue
                out.append(
                    {
                        "name": name,
                        "bytes": info.file_size,
                        "mb": round(info.file_size / 1024 / 1024, 3),
                    }
                )
    except (zipfile.BadZipFile, OSError):
        return []
    out.sort(key=lambda item: _chapter_sort_key(item["name"]))
    return out


#: 解压课件包时整包的上限（防止「压缩炸弹」把磁盘写满）；单个 PPT 的上限同 MAX_IMPORT_MB
MAX_ZIP_TOTAL_MB = 4000


def _archive_ext(name: str) -> str:
    """是压缩包就返回它的扩展名（`.tar.gz` 这类双扩展名整体返回），不是返回空串。"""
    lower = name.lower()
    return next((ext for ext in sorted(ARCHIVE_EXTS, key=len, reverse=True) if lower.endswith(ext)), "")


def _is_slide_name(path: str) -> bool:
    """压缩包里的这一项是不是要的课件：只要 .ppt / .pptx / .pdf，跳过 Office 临时文件和 macOS 的杂项。"""
    raw = path.replace("\\", "/")
    name = raw.rsplit("/", 1)[-1]
    return (name.lower().endswith(SLIDE_EXTS) and not name.startswith(("~$", "._"))
            and "__MACOSX/" not in f"{raw}/")


def _is_image_name(path: str) -> bool:
    """是不是可导入的幻灯片图片（跳过 macOS 杂项与隐藏文件）。"""
    raw = path.replace("\\", "/")
    name = raw.rsplit("/", 1)[-1]
    return (name.lower().endswith(IMAGE_EXTS) and not name.startswith(("~$", "._", "."))
            and "__MACOSX/" not in f"{raw}/")


_CN_CHAPTER_ORDER_RE = re.compile(r"第\s*([一二三四五六七八九十百\d]+)\s*[章讲课节单元篇部分]")


def _natural_key(name: str) -> list[tuple[int, Any]]:
    """自然排序键：让 `Slide2.png` 排在 `Slide10.png` 前面。"""
    return [(0, int(tok)) if tok.isdigit() else (1, tok.lower()) for tok in re.split(r"(\d+)", name)]


def _chapter_sort_key(name: str) -> tuple[int, int, list[tuple[int, Any]]]:
    """章节自然排序键：支持 `第1讲..第10讲`、`第一章..第十章` 以及普通数字前缀。"""
    from lectio.pacing import parse_cn_ordinal

    m = _CN_CHAPTER_ORDER_RE.search(name or "")
    if m:
        tok = m.group(1)
        num = int(tok) if tok.isdigit() else parse_cn_ordinal(tok)
        if num is not None:
            return (0, num, _natural_key(name))
    return (1, 0, _natural_key(name))


def _sanitize_chapter_name(raw: str, fallback: str = "图片课件") -> str:
    cleaned = re.sub(r'[\\/:*?"<>|\r\n]+', " ", (raw or "").strip()).strip(". ")
    return (cleaned[:60].strip() or fallback)


def _pack_images_to_pdf(image_items: list[tuple[str, bytes]], chapter_name: str) -> Path:
    """把多张幻灯片图片按自然顺序打包为免 Office 的 .pdf 课件，并预置高清 PNG 缓存与 pages.json。"""
    import io
    import shutil

    try:
        from PIL import Image
    except ImportError:
        abort(500, description="缺少 Pillow 依赖，无法导入图片课件")

    from lectio import ppt as ta_ppt
    from lectio.config import RENDER_HEIGHT, RENDER_WIDTH
    from lectio.models import Slide

    ordered = sorted(image_items, key=lambda pair: _natural_key(pair[0]))
    if not ordered:
        abort(400, description="没有收到有效的图片文件")

    IMPORT_DIR.mkdir(parents=True, exist_ok=True)
    stem = _sanitize_chapter_name(chapter_name)
    target = _unique_path(IMPORT_DIR / f"{stem}.pdf")
    work_dir = paths.default_work_dir(target)
    png_dir = work_dir / "png"
    shutil.rmtree(png_dir, ignore_errors=True)
    png_dir.mkdir(parents=True, exist_ok=True)

    rgb_pages: list[Any] = []
    png_paths: list[Path] = []
    try:
        for idx, (fname, raw) in enumerate(ordered, 1):
            try:
                with Image.open(io.BytesIO(raw)) as im:
                    if im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info):
                        rgba = im.convert("RGBA")
                        canvas = Image.new("RGB", rgba.size, (255, 255, 255))
                        canvas.paste(rgba, mask=rgba.split()[-1])
                        rgb = canvas
                    else:
                        rgb = im.convert("RGB")
            except Exception as exc:
                abort(400, description=f"图片「{fname}」无法读取：{_short(str(exc), 80)}")

            # 超过标准画幅时等比缩放，避免 4K 原图撑爆 PDF 与视频编码内存
            if rgb.width > RENDER_WIDTH or rgb.height > RENDER_HEIGHT:
                w, h = ta_ppt._fit(rgb.width, rgb.height, RENDER_WIDTH, RENDER_HEIGHT)
                rgb = rgb.resize((w, h), Image.LANCZOS)

            png_path = png_dir / f"Slide{idx:03d}.png"
            rgb.save(png_path, format="PNG")
            png_paths.append(png_path)
            rgb_pages.append(rgb)

        rgb_pages[0].save(
            target,
            "PDF",
            resolution=150.0,
            save_all=True,
            append_images=rgb_pages[1:],
        )
        ta_ppt._write_marker(
            work_dir,
            {**ta_ppt._source_fingerprint(target), "slides": len(png_paths), "renderer": "pdfium"},
        )
        out_dir = paths.DEFAULT_OUT_DIR / target.stem
        slides = [Slide(index=i, image_path=str(p), raw_text="") for i, p in enumerate(png_paths, 1)]
        ta_io.write_text_only(slides, target.stem, out_dir)
    except HTTPException:
        shutil.rmtree(png_dir, ignore_errors=True)
        target.unlink(missing_ok=True)
        raise
    except Exception as exc:
        shutil.rmtree(png_dir, ignore_errors=True)
        target.unlink(missing_ok=True)
        abort(500, description=f"图片打包课件失败：{_short(str(exc), 120)}")
    finally:
        for im in rgb_pages:
            try:
                im.close()
            except Exception:
                pass

    return target


def _place_slide(name: str, size: int, write) -> Path:
    """把压缩包里的一个 PPT 放进 `data/imported/`。同名、同样大小的已经在了（同一个包导入两次）就直接用它。"""
    same = IMPORT_DIR / name
    if same.is_file() and same.stat().st_size == size:
        return same
    target = _unique_path(same)
    try:
        write(target)
    except Exception:
        target.unlink(missing_ok=True)
        raise
    return target


def _check_sizes(members: list[tuple[str, int]]) -> None:
    limit = MAX_IMPORT_MB * 1024 * 1024
    for name, size in members:
        if size > limit:
            abort(413, description=f"压缩包里的「{name}」超过 {MAX_IMPORT_MB} MB")
    if sum(size for _, size in members) > MAX_ZIP_TOTAL_MB * 1024 * 1024:
        abort(413, description=f"压缩包解压后超过 {MAX_ZIP_TOTAL_MB} MB")


def _dedup_archive_pdfs(items: list[Any], name_of) -> tuple[list[Any], int]:
    """同一压缩包内若同时包含同名 `.pptx`/`.ppt` 与 `.pdf`，优先保留 PPT、跳过同名 PDF 副本。"""
    ppt_stems = {
        Path(name_of(item)).stem.strip().lower()
        for item in items
        if Path(name_of(item)).suffix.lower() in (".ppt", ".pptx")
    }
    if not ppt_stems:
        return items, 0
    kept: list[Any] = []
    skipped = 0
    for item in items:
        p = Path(name_of(item))
        if p.suffix.lower() == ".pdf" and p.stem.strip().lower() in ppt_stems:
            skipped += 1
            continue
        kept.append(item)
    return kept, skipped


def _slides_from_zip(archive: Path) -> tuple[list[Path], int]:
    """zip 用 Python 自带的 zipfile：中文文件名的编码问题沿用 `io._fix_zip_name` 的兜底。"""
    import shutil

    from lectio.io import _fix_zip_name

    with zipfile.ZipFile(archive) as zf:
        raw_members = [(_fix_zip_name(info).replace("\\", "/").rsplit("/", 1)[-1], info)
                       for info in zf.infolist()
                       if not info.is_dir() and _is_slide_name(_fix_zip_name(info))]
        members, skipped_pdfs = _dedup_archive_pdfs(raw_members, lambda m: m[0])
        _check_sizes([(name, info.file_size) for name, info in members])

        def writer(info):
            def write(target: Path) -> None:
                limit = MAX_IMPORT_MB * 1024 * 1024
                written = 0
                with zf.open(info) as src, open(target, "wb") as dst:
                    while chunk := src.read(1024 * 1024):
                        written += len(chunk)
                        if written > limit:
                            abort(413, description=f"压缩包里的「{info.filename}」超过 {MAX_IMPORT_MB} MB")
                        dst.write(chunk)
            return write

        return (
            [_place_slide(name, info.file_size, writer(info))
             for name, info in sorted(members, key=lambda m: _chapter_sort_key(m[0]))],
            skipped_pdfs,
        )


def _tar_exe() -> str | None:
    """系统自带的 tar（bsdtar / libarchive）：Windows 10 1803 起就在 System32 里，能解 7z、rar、tar.gz……

    优先用 System32 那个：PATH 里排在前面的可能是 Git 带的 GNU tar，它不认 7z / rar。
    """
    import shutil

    root = os.environ.get("SystemRoot")
    if root and (Path(root) / "System32" / "tar.exe").is_file():
        return str(Path(root) / "System32" / "tar.exe")
    return shutil.which("bsdtar") or shutil.which("tar")


def _slides_with_tar(archive: Path) -> tuple[list[Path], int]:
    """7z / rar / tar.* 交给系统 tar：**只解出 PPT**（`--include`），其他文件根本不落盘。"""
    import shutil
    import subprocess

    tar = _tar_exe()
    if not tar:
        abort(400, description="本机没有可用的解压工具，请先把课件解压出来再导入 PPT，或改用 .zip")
    staging = IMPORT_DIR / f".unpack-{time.time_ns()}"
    staging.mkdir(parents=True)
    try:
        cmd = [tar, "-xf", str(archive), "-C", str(staging)]
        for ext in SLIDE_EXTS:                       # 模式区分大小写：常见的三种写法都带上
            for variant in {ext, ext.upper(), ext.capitalize()}:
                cmd += ["--include", f"*{variant}"]
        # 某个模式在包里一个都没匹配到时 tar 也会返回非 0，所以不看返回码，看解出了什么
        done = subprocess.run(cmd, capture_output=True, timeout=900,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        staging_resolved = staging.resolve()
        found = []
        for p in sorted(staging.rglob("*"), key=lambda x: _chapter_sort_key(x.name)):
            if p.is_symlink() or not p.is_file():
                continue
            try:
                p.resolve().relative_to(staging_resolved)
            except (OSError, ValueError):
                continue
            if _is_slide_name(str(p.relative_to(staging))):
                found.append(p)
        if not found and done.returncode != 0:
            detail = done.stderr.decode("utf-8", errors="replace").strip().splitlines()
            reason = next((line for line in detail if "Not found in archive" not in line), "")
            if reason:
                abort(400, description=f"压缩包打不开：{_short(reason, 120)}")
        found, skipped_pdfs = _dedup_archive_pdfs(found, lambda p: p.name)
        _check_sizes([(p.name, p.stat().st_size) for p in found])
        return (
            [_place_slide(p.name, p.stat().st_size,
                          lambda target, p=p: shutil.move(str(p), str(target)))
             for p in found],
            skipped_pdfs,
        )
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def _images_from_zip(archive: Path, chapter_name: str) -> list[Path]:
    """压缩包里没有 PPT/PDF 时，若装着幻灯片图片（png/jpg/webp），按自然顺序合成一份免 Office 的 PDF 课件。"""
    from lectio.io import _fix_zip_name

    with zipfile.ZipFile(archive) as zf:
        members = [(_fix_zip_name(info).replace("\\", "/").rsplit("/", 1)[-1], info)
                   for info in zf.infolist()
                   if not info.is_dir() and _is_image_name(_fix_zip_name(info))]
        if not members:
            return []
        _check_sizes([(name, info.file_size) for name, info in members])
        limit = MAX_IMPORT_MB * 1024 * 1024
        items = []
        total = 0
        for name, info in members:
            with zf.open(info) as src:
                raw = src.read(limit - total + 1)
            total += len(raw)
            if total > limit:
                abort(413, description=f"压缩包内图片总大小超过 {MAX_IMPORT_MB} MB")
            items.append((name, raw))
    return [_pack_images_to_pdf(items, chapter_name)]


def _safe_unlink(path: Path) -> None:
    """安全删除临时文件：清掉 Windows 只读属性并做短暂重试，不让清理失败打断已完成的导入。"""
    import stat

    for attempt in range(3):
        try:
            if not path.exists():
                return
            try:
                os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
            except OSError:
                pass
            path.unlink(missing_ok=True)
            return
        except OSError:
            if attempt < 2:
                time.sleep(0.15)


def _expand_zip_with_stats(archive: Path, source_name: str = "") -> tuple[list[Path], int]:
    """把导入的课件包拆开：里面每个 PPT/PDF 解压成 `data/imported/` 下的一份独立课件，然后删掉这份压缩包。

    若压缩包内同时包含同名 `.pptx`/`.ppt` 与 `.pdf`，自动保留 PPT、跳过同名 PDF 并返回跳过计数；
    若压缩包里没有 PPT/PDF 但包含幻灯片图片（png/jpg/webp），则按自然顺序自动打包成一份免 Office 的 PDF 课件。
    """
    skipped_pdfs = 0
    try:
        if _archive_ext(archive.name) == ".zip":
            extracted, skipped_pdfs = _slides_from_zip(archive)
            if not extracted:
                base = source_name or archive.name
                ext = _archive_ext(base)
                stem = base[: -len(ext)] if ext else Path(base).stem
                extracted = _images_from_zip(archive, stem)
        else:
            extracted, skipped_pdfs = _slides_with_tar(archive)
    except zipfile.BadZipFile:
        _safe_unlink(archive)
        abort(400, description="压缩包打不开（文件可能损坏或不是 zip）")
    except (RuntimeError, NotImplementedError) as exc:
        _safe_unlink(archive)
        msg = str(exc)
        if "encrypted" in msg.lower() or "password" in msg.lower():
            abort(400, description="压缩包已加密，请先在本地解压后再导入课件")
        abort(400, description=f"压缩包解压失败（可能使用了暂不支持的压缩方式，请先解压后再导入）：{_short(msg, 80)}")
    except HTTPException:
        _safe_unlink(archive)
        raise
    _safe_unlink(archive)
    if not extracted:
        abort(400, description="压缩包里没有 .ppt / .pptx / .pdf 或幻灯片图片")
    return extracted, skipped_pdfs


def _expand_zip(archive: Path, source_name: str = "") -> list[Path]:
    extracted, _ = _expand_zip_with_stats(archive, source_name)
    return extracted


def _expand_leftover_zips() -> None:
    """旧版本导入的 zip 原样留在 `data/imported/`：启动时拆开。

    已经被某门课当作源文件用过的 zip 不动（那门课「重新生成」还要按它找章节）。
    """
    if not IMPORT_DIR.is_dir():
        return
    used = {str((Path(v) if Path(v).is_absolute() else paths.REPO_ROOT / v).resolve())
            for v in _job_sources().values() if v}
    for item in IMPORT_DIR.glob("*.zip"):
        if str(item.resolve()) in used:
            continue
        try:
            _expand_zip(item)
        except Exception as e:                      # 坏包、被占用：留着，老师可以手动移除
            print(f"[导入] 拆开旧课件包失败：{item.name}：{e}", file=sys.stderr)


def _text_chars(path: Path) -> int:
    if not path.exists():
        return 0
    return len(re.sub(r"\s", "", path.read_text(encoding="utf-8", errors="ignore")))


def _count_files(directory: Path, pattern: str) -> int:
    return len(list(directory.glob(pattern))) if directory.is_dir() else 0


def _powerpoint_version() -> str | None:
    """PowerPoint 版本（读注册表，**不启动 COM**）。实现在 `lectio.ppt`，这里留个桩方便测试替换。"""
    from lectio import ppt as ppt_mod

    return ppt_mod.powerpoint_version()


def _soffice_path() -> str | None:
    from lectio import ppt as ppt_mod

    return ppt_mod.find_soffice()


def _wps_info() -> tuple[str, str] | None:
    from lectio import ppt as ppt_mod

    return ppt_mod.wps_info()


def _engines() -> tuple[list[dict[str, Any]], str | None, str]:
    """三个渲染引擎的探测结果 + 现在会用哪个 + 要求的是什么（auto / 指定）。

    「能用」和 `ppt.renderer_problems` 同一套口径，但 PowerPoint 版本、WPS 与 soffice 路径走上面三个桩
    （测试里不打真实注册表）。不能用时 `reason` 说缺了什么，界面直接显示它。
    """
    from lectio import ppt as ppt_mod

    powerpoint = _powerpoint_version()
    soffice = _soffice_path()
    wps = _wps_info()
    pywin32 = [] if ppt_mod.has_pywin32() else ["缺少 pywin32"]
    pp_missing = pywin32 + ([] if powerpoint else ["未检测到 PowerPoint"])
    wps_missing = pywin32 + ([] if wps else ["未检测到 WPS"])
    lo_missing = (([] if soffice else ["未安装 LibreOffice"])
                  + ([] if ppt_mod.has_pypdfium2() else ["缺少 pypdfium2"])
                  + ([] if ppt_mod.has_pillow() else ["缺少 Pillow"]))
    builtin_missing = (([] if ppt_mod.has_python_pptx() else ["缺少 python-pptx"])
                       + ([] if ppt_mod.has_pypdfium2() else ["缺少 pypdfium2"])
                       + ([] if ppt_mod.has_pillow() else ["缺少 Pillow"]))
    engines = [
        {
            "id": "powerpoint",
            "name": "PowerPoint COM",
            "available": not pp_missing,
            "version": powerpoint or "未检测到",
            "reason": "、".join(pp_missing),
            "note": "保真度最高，装了 Office 时优先导出 PDF 再转图片",
        },
        {
            "id": "wps",
            "name": "WPS 演示",
            "available": not wps_missing,
            "version": wps[1] if wps else "未检测到",
            "reason": "、".join(wps_missing),
            "note": "没装 Office、装了 WPS 时导出 PDF 再转图片",
        },
        {
            "id": "libreoffice",
            "name": "LibreOffice",
            "available": not lo_missing,
            "version": soffice or "未安装",
            "reason": "、".join(lo_missing),
            "note": "装有 LibreOffice 时转 PDF 再逐页出图",
        },
        {
            "id": "builtin",
            "name": "内置 PDF 转换",
            "available": not builtin_missing,
            "version": "内置",
            "reason": "、".join(builtin_missing),
            "note": "免安装外部软件，直接将 PPT 转为 PDF 再逐页生成图片",
        },
    ]
    try:
        requested = ppt_mod.requested_renderer()
    except ppt_mod.RenderError:
        requested = "auto"
    usable = [e["id"] for e in engines if e["available"]]
    active = (requested if requested in usable else None) if requested != "auto" else (usable[0] if usable else None)
    for e in engines:
        e["active"] = e["id"] == active
    return engines, active, requested


def _cost_estimate(report: dict[str, Any]) -> dict[str, Any]:
    """按 `calls[]` 里的模型分别估算成本（实现搬到 `lectio.cost`，这里只转发）。"""
    return cost_mod.estimate_cost(report)


def _course_cost(course: str, report: dict[str, Any], usage: dict[str, Any] | None = None) -> dict[str, Any]:
    """这门课花了多少：优先读成本账本（**所有运行累计**），没有记录再退回 report.json。

    `report.json` 只记最后一次运行：整章跑完后再点一次生成，全部命中缓存，
    它里面的 token 就从九万变成几百，界面上的成本跟着"变便宜"。账本是每次调用即时追加的。
    账本上线之前生成的课没有账本记录，那些仍按 report.json 估，`source` 字段标明出处。
    """
    usage = usage if usage is not None else store.course_usage(course)
    if not usage.get("calls"):
        return {**cost_mod.estimate_cost(report), "source": "report", "runs": 0, "unpricedCalls": 0}
    return {
        "cny": usage["cny"],
        "estimated": True,
        "recorded": True,
        "byModel": usage["byModel"],
        "promptTokens": usage["promptTokens"],
        "completionTokens": usage["completionTokens"],
        "reasoningTokens": usage["reasoningTokens"],
        "pricing": cost_mod.PRICING,
        "source": "ledger",
        "runs": usage["runs"],
        "calls": usage["calls"],
        "unpricedCalls": usage["unpricedCalls"],
    }


# ---------------------------------------------------------------- 课程库


def _course_dirs() -> list[Path]:
    root = paths.DEFAULT_OUT_DIR
    if not root.is_dir():
        return []
    dirs = [p for p in root.iterdir() if p.is_dir()]
    # 有 report.json 的排前面（那才是跑完流水线的章），再按修改时间倒序
    dirs.sort(key=lambda p: ((p / "report.json").exists(), p.stat().st_mtime), reverse=True)
    return dirs


def _pages_of(report: dict[str, Any]) -> list[dict[str, Any]]:
    """逐页明细在 `pages`；`slides` 是**数量**而不是列表（踩过：直接 len(slides) 会 TypeError）。"""
    pages = report.get("pages")
    if isinstance(pages, list):
        return pages
    slides = report.get("slides")
    return slides if isinstance(slides, list) else []


def _review_flags(directory: Path, report: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """质量自检产出的 `待复核清单.md` → 结构化条目（这是真实的"需要留意的页"）。

    格式：
        ### 第 9 页
        - **编造**
          - 讲义：…
    """
    path = directory / "待复核清单.md"
    flags: list[dict[str, Any]] = []
    if path.exists():
        page = 0
        kind = ""
        for raw in path.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = raw.rstrip()
            page_match = re.match(r"^###\s*第\s*(\d+)\s*页", line)
            if page_match:
                page = int(page_match.group(1))
                kind = ""
                continue
            kind_match = re.match(r"^\s*-\s*\*\*(.+?)\*\*\s*$", line)
            if kind_match and page:
                kind = kind_match.group(1)
                flags.append({"page": page, "kind": kind, "detail": ""})
                continue
            detail_match = re.match(r"^\s*-\s*(讲义|PPT 原文|PPT原文)[:：]\s*(.*)$", line)
            if detail_match and flags and page and kind:
                label, text = detail_match.group(1), detail_match.group(2).strip()
                if text and text != "无":
                    flags[-1]["detail"] = (flags[-1]["detail"] + f" {label}：{text}").strip()
    flags.extend(_contract_flags(directory, report=report))
    flags.sort(key=lambda f: int(f["page"]))
    for flag in flags:
        flag["id"] = _flag_id(flag)
    return flags


REVIEW_STATE_FILE = "复核记录.json"


def _flag_id(flag: dict[str, Any]) -> str:
    """条目的身份 = 页码 + 类型 + 内容。重新生成后内容变了就是一条新的，要重新看。"""
    import hashlib
    raw = f"{flag.get('page')}|{flag.get('kind')}|{flag.get('detail')}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:12]


def _resolved_ids(directory: Path) -> dict[str, str]:
    data = _read_json(directory / REVIEW_STATE_FILE) or {}
    items = data.get("resolved") if isinstance(data, dict) else None
    return {str(k): str(v) for k, v in items.items()} if isinstance(items, dict) else {}


def _open_flags(directory: Path) -> list[dict[str, Any]]:
    """还没复核的条目（界面上的数量、徽标都只算这些）。"""
    done = _resolved_ids(directory)
    return [f for f in _review_flags(directory) if f["id"] not in done]


def _resolved_flags(directory: Path) -> list[dict[str, Any]]:
    done = _resolved_ids(directory)
    return [{**f, "resolvedAt": done[f["id"]]} for f in _review_flags(directory) if f["id"] in done]


#: 输出规则的违规条目按阶段记（见 contracts.py），界面上用老师看得懂的名字
_CONTRACT_STAGE_LABELS = {
    "stage1_notes": "讲义",
    "stage3_coherence": "讲义",
    "stage4_scripts": "讲稿",
    "script_check": "讲稿成稿检查",
    "tts_normalize": "朗读稿",
    "stage5_speech": "朗读稿",
}
CONTRACT_KIND = "措辞"


def _stage_seconds_view(raw: Any) -> dict[str, Any]:
    """阶段耗时兼容：同时识别 `tts_normalize` 与 `stage5_speech`。"""
    if not isinstance(raw, dict):
        return {}
    out = dict(raw)
    if "stage5_speech" in out and "tts_normalize" not in out:
        out["tts_normalize"] = out["stage5_speech"]
    elif "tts_normalize" in out and "stage5_speech" not in out:
        out["stage5_speech"] = out["tts_normalize"]
    return out


_PAUSE_OVERFLOW_RE = re.compile(r"^停顿标记有\s*\d+\s*个")


def _contract_flags(directory: Path, report: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """重写一次后仍不合输出规则的页（`report.json` 的 `contract_issues`）→ 待复核条目。

    跳过 `script_check`（成稿检查已自动删句/重写）和停顿标记超限（次要格式项，新生成已自动收敛）。
    """
    report = report if report is not None else (_read_json(directory / "report.json") or {})
    flags: list[dict[str, Any]] = []
    for slide in _pages_of(report):
        issues = slide.get("contract_issues")
        if not isinstance(issues, dict):
            continue
        for stage, items in issues.items():
            if stage == "script_check":
                continue
            label = _CONTRACT_STAGE_LABELS.get(stage, "")
            for item in items or []:
                text = _short(str(item), 200)
                if not text or _PAUSE_OVERFLOW_RE.match(text):
                    continue
                flags.append({
                    "page": int(slide.get("index") or 0),
                    "kind": CONTRACT_KIND,
                    "detail": f"{label}：{text}" if label else text,
                })
    return [f for f in flags if f["page"]]


def _short(text: str, limit: int = 120) -> str:
    text = re.sub(r"\s+", " ", str(text)).strip()
    return text[:limit]


def _preflight_pages(directory: Path) -> list[dict[str, Any]]:
    """读 `pages.json`（`--dry-run` 写的页面清单）。

    为什么需要：预检不生成 report.json，所以"这一门有几页、渲染图在哪"没人知道——
    老师导入 PPT 预检完，界面显示 0 页、一页都看不到。这份清单让产物目录自己知道有哪些页。
    """
    data = _read_json(directory / "pages.json") or {}
    return data.get("pages") or []


def _shortfall_seconds(pacing: dict[str, Any]) -> float:
    """离整章目标还差多少秒。

    老版本写的 pacing.json 没有 `shortfall_seconds`。以前缺字段就当 0，于是 54 分钟的课
    对着 90 分钟的目标也显示「达标」。缺字段时按「目标 − 实际」现算（与 pacing.py 同一口径）。
    """
    if pacing.get("shortfall_seconds") is not None:
        return float(pacing.get("shortfall_seconds") or 0)
    minutes = float(pacing.get("chapter_minutes") or 0)
    total = float(pacing.get("total_seconds") or 0)
    if not minutes or not total:
        return 0.0
    return max(0.0, minutes * 60 - total)


def _course_summary(directory: Path, usage_map: dict[str, dict[str, Any]] | None = None) -> dict[str, Any]:
    report = _read_json(directory / "report.json") or {}
    pacing = _read_json(directory / "pacing.json") or {}
    pages_raw = _pages_of(report)
    pacing_pages = pacing.get("pages") or []
    preflight = _preflight_pages(directory) if not pages_raw else []
    video = directory / VIDEO_NAME
    subtitle = directory / "subtitle" / "all.srt"

    notes_dir_count = _count_files(directory / "notes", "page_*.md")
    audio_count = _count_files(directory / "audio", "page_*.mp3")
    page_count = (
        (report.get("slides") if isinstance(report.get("slides"), int) else 0)
        or len(pages_raw)
        or len(pacing_pages)
        or len(preflight)
        or notes_dir_count
    )

    # 视频时长看 pacing.total_seconds；report.total_seconds 是**跑流水线花的时间**（可能只有 0.1 秒）
    seconds = float(pacing.get("total_seconds") or 0)
    if not seconds:
        seconds = sum(float(p.get("seconds") or 0) for p in pacing_pages) or float(report.get("total_seconds") or 0)

    all_flags = _review_flags(directory, report=report)
    done_flags = _resolved_ids(directory)
    flags = [f for f in all_flags if f["id"] not in done_flags]
    resolved_flags = [{**f, "resolvedAt": done_flags[f["id"]]} for f in all_flags if f["id"] in done_flags]
    declared_rate = float(pacing.get("chars_per_min") or 0) or None
    kp_manifest = _read_json(directory / "videos" / "manifest.json") or {}
    raw_min_sec = kp_manifest.get("minSeconds") if isinstance(kp_manifest, dict) else None
    min_kp_minutes = round(float(raw_min_sec) / 60.0, 2) if isinstance(raw_min_sec, (int, float)) else None
    shortfall_sec = _shortfall_seconds(pacing)

    return {
        "id": directory.name,
        "title": report.get("title") or directory.name,
        "pages": int(page_count),
        "seconds": round(seconds, 1),
        "time": pacing.get("total_time") or _mmss(seconds),
        "processingSeconds": round(float(report.get("total_seconds") or 0), 1),
        "chars": int(pacing.get("total_chars") or sum(int(s.get("text_len") or 0) for s in pages_raw)),
        "targetMinutes": float(pacing.get("chapter_minutes") or 90),
        "sectionMinutes": float(pacing.get("target_minutes_per_section") or 10),
        "minKpMinutes": min_kp_minutes,
        "effectiveSectionMinutes": float(pacing.get("effective_section_minutes") or 0),
        "sectionLimitBinding": bool(pacing.get("section_limit_binding")),
        "charsPerMin": float(pacing.get("chars_per_min") or 0),
        # 语速口径：声明值 vs 现行标准（便宜，不读音频；实测要调 /speech-rate）
        # 判"换过口径"用 5% 容差：243 与 244 是同一口径的重复测量差（实测 244.9），
        # 而 165 是老版本（学术讲授语速 + 12% 余量），差 32% —— 那才是真的换过。
        "speechRateDeclared": declared_rate,
        "speechRateStandard": speech_rate.STANDARD_CHARS_PER_MIN,
        "speechRateOutdated": bool(
            declared_rate and abs(declared_rate - speech_rate.STANDARD_CHARS_PER_MIN) / speech_rate.STANDARD_CHARS_PER_MIN > 0.05
        ),
        "hasAudio": audio_count > 0,
        # 现有音频用的音色（音频清单里记的）；编辑器里选的不一样时提示「现有音频是……」
        "audioVoice": str((_read_json(directory / "audio" / "manifest.json") or {}).get("voice") or ""),
        "audioStalePages": _stale_audio_pages(directory, pages_raw),
        "sectionLevel": int(pacing.get("section_level") or pacing_mod.LEGACY_SECTION_LEVEL),
        "chapterOver": bool(pacing.get("chapter_over")),
        # 整章时长有没有参与限制：按知识点分段的章不参与（老的 pacing.json 没这个字段，那时都参与）
        "chapterLimited": bool(pacing.get("chapter_limited", True)),
        "chapterShort": bool(pacing.get("chapter_short")),
        # 不注水的话内容够讲多少分钟（老产物没有这个字段就是 0，界面不显示）
        "contentMinutes": float(pacing.get("content_minutes") or 0),
        "contentLimited": bool(pacing.get("content_limited")),
        "shortfallSeconds": round(shortfall_sec, 1),
        "shortfallTime": pacing.get("shortfall_time") or (
            pacing_mod.format_time(shortfall_sec) if shortfall_sec else ""),
        "overPages": int(pacing.get("over_page_count") or len(pacing.get("over_pages") or [])),
        # 超出 10% 以上（与生成流程「需要压缩」同一口径）：界面只标这些
        "severePages": sum(1 for p in (pacing.get("pages") or []) if p.get("severe")),
        "underPages": int(pacing.get("under_page_count") or len(pacing.get("under_pages") or [])),
        "overSections": pacing.get("over_sections") or [],
        "underSections": pacing.get("under_sections") or [],
        "failedPages": len(report.get("failed") or []) or sum(1 for s in pages_raw if s.get("error")),
        "usedVision": int(report.get("used_vision") or 0) if isinstance(report.get("used_vision"), int) else sum(1 for s in pages_raw if s.get("used_vision")),
        "reviewFlags": flags,
        "reviewResolved": resolved_flags,
        "reviewPages": sorted({f["page"] for f in flags}),
        "artifacts": {
            "notes": (directory / "notes.md").exists() or notes_dir_count > 0,
            "notesDir": notes_dir_count,
            "speech": (directory / "讲稿.md").exists() or (directory / "讲义.md").exists(),
            "speechDir": _count_files(directory / "讲稿", "page_*.md"),
            "audio": audio_count,
            "audioManifest": (directory / "audio" / "manifest.json").exists(),
            "subtitles": _count_files(directory / "subtitle", "page_*.json"),
            "srt": subtitle.exists(),
            "pacing": (directory / "pacing.json").exists(),
            "clips": _count_files(directory / "clips", "clip_*.mp4"),
            "knowledgeVideos": _count_files(directory / "videos", "kp_*.mp4"),
            "knowledgeVideosMb": round(sum(p.stat().st_size for p in (directory / "videos").glob("kp_*.mp4")) / 1024 / 1024, 1) if (directory / "videos").is_dir() else 0,
            "video": video.exists(),
            "videoMb": round(video.stat().st_size / 1024 / 1024, 1) if video.exists() else 0,
            "reviewList": (directory / "待复核清单.md").exists(),
        },
        "cost": _course_cost(
            directory.name, report,
            usage=(usage_map.get(directory.name, {}) if usage_map is not None else None),
        ),
        "modifiedAt": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(directory.stat().st_mtime)),
        # 只预检过（有 pages.json / 文字层，但还没生成讲义与讲稿）
        "preflightOnly": bool(preflight) and not (directory / "notes.md").exists(),
        "textOnly": bool(preflight),
    }


def _mmss(seconds: float) -> str:
    total = max(0, int(round(seconds)))
    return f"{total // 60}:{total % 60:02d}"


def _knowledge_videos(directory: Path) -> list[dict[str, Any]]:
    """读取 `videos/manifest.json`，转换为前端可直接消费的知识点微课列表（仅保留文件实际存在的项）。"""
    manifest = _read_json(directory / "videos" / "manifest.json")
    if isinstance(manifest, list):
        items = manifest
    elif isinstance(manifest, dict):
        items = manifest.get("items") or []
    else:
        return []
    out: list[dict[str, Any]] = []
    for idx, item in enumerate(items, 1):
        if not isinstance(item, dict):
            continue
        fname = Path(str(item.get("file") or "")).name
        if not fname:
            continue
        target = directory / "videos" / fname
        if not target.is_file():
            continue
        raw_size = item.get("sizeBytes") if "sizeBytes" in item else item.get("size_bytes")
        size_bytes = float(raw_size) if raw_size is not None else float(target.stat().st_size)
        entry: dict[str, Any] = {
            "index": int(item.get("index") if item.get("index") is not None else idx),
            "section": str(item.get("section") or ""),
            "title": str(item.get("title") or ""),
            "pages": list(item.get("pages") or []),
            "seconds": item.get("seconds", 0) or 0,
            "sizeMb": round(size_bytes / 1024 / 1024, 1),
            "videoUrl": f"/files/out/{directory.name}/videos/{fname}",
        }
        if isinstance(item.get("points"), list):
            entry["points"] = [str(p) for p in item["points"] if str(p).strip()]
        out.append(entry)
    return out


def _course_detail(directory: Path) -> dict[str, Any]:
    summary = _course_summary(directory)
    report = _read_json(directory / "report.json") or {}
    pacing = _read_json(directory / "pacing.json") or {}
    slides = {int(s.get("index") or 0): s for s in _pages_of(report)}
    pacing_pages = {int(p.get("page") or 0): p for p in (pacing.get("pages") or [])}
    # 一页可能同时有「编造」和「遗漏」等多条复核项，所以按页**聚合成列表**，
    # 不能用 {页: 单条}——那样后一条会把前一条覆盖掉（测试抓到的 bug）。
    flags: dict[int, list[dict[str, str]]] = {}
    for flag in summary.get("reviewFlags") or []:
        flags.setdefault(int(flag["page"]), []).append(
            {"id": flag["id"], "kind": flag["kind"], "detail": flag["detail"]})

    subtitles = _subtitles_by_page(directory)
    preflight = {int(p.get("index") or 0): p for p in _preflight_pages(directory)}
    kdata = knowledge.load(directory)
    raw_layer = dict(knowledge.page_texts(directory)) if not slides else {}
    all_indices = sorted(set(slides) | set(pacing_pages) | set(preflight))
    total_pages = max(all_indices) if all_indices else 0
    manual_kinds, ai_kinds = pacing_mod.load_page_kind_state(directory)
    kind_overrides = {**ai_kinds, **manual_kinds}
    page_kinds: dict[int, str] = {}
    pages: list[dict[str, Any]] = []
    # 预检过的产物：只有渲染图与文字层（report.json / pacing.json 都没有），
    # 但**页面必须能看**——老师导入 PPT 第一件事就是想翻一遍页面。
    for index in all_indices:
        slide = slides.get(index, {})
        pace = pacing_pages.get(index, {})
        pre = preflight.get(index, {})
        raw_txt = str(slide.get("raw_text") or pre.get("rawText") or raw_layer.get(index) or "")
        pkind = kind_overrides.get(index) or pacing_mod.classify_slide(index, total_pages, raw_txt)
        page_kinds[index] = pkind
        pages.append(
            {
                "index": index,
                "section": pace.get("section") or slide.get("section") or pre.get("section") or "",
                "pageKind": pkind,
                "pageKindLabel": pacing_mod.PAGE_KIND_LABELS.get(pkind, "正文页"),
                "pageKindEdited": index in manual_kinds,
                "topic": _short(slide.get("topic") or pre.get("topic") or "", 80),
                "chars": int(pace.get("chars") or slide.get("text_len") or 0),
                # 注意字段名不同：report.pages 用 char_budget，pacing.pages 用 budget
                "budget": int(pace.get("budget") or slide.get("char_budget") or 0),
                "seconds": round(float(pace.get("seconds") or slide.get("seconds") or 0), 1),
                "pauses": int(pace.get("pauses") or 0),
                "over": bool(pace.get("over")),
                "severe": bool(pace.get("severe")),
                "under": bool(pace.get("under")),
                "expanded": bool(pace.get("expanded") or slide.get("expanded")),
                "usedVision": bool(slide.get("used_vision")),
                "compressed": bool(slide.get("compressed")),
                "error": str(slide.get("error") or ""),
                "hasImage": bool(slide.get("image_path") or pre.get("image")),
                "imageUrl": _image_url(slide.get("image_path") or pre.get("image")),
                "audioUrl": _audio_url(directory, index),
                "hasClip": (directory / "clips" / f"clip_{index:03d}.mp4").exists(),
                "notesChars": _text_chars(directory / "notes" / f"page_{index:03d}.md"),
                "speechChars": len(re.sub(r"\s", "", str(slide.get("script") or ""))),
                "subtitles": len(subtitles.get(index, [])),
                "review": flags.get(index) or None,
                # 只有文字层（预检）：这一页还没有讲义与讲稿，界面据此显示"待生成"
                "textChars": int(pre.get("chars") or 0),
                "needsVision": bool(pre.get("needsVision")),
                "preflightOnly": bool(pre) and not slide,
            }
        )

    sec_titles = {
        str(s.get("number") or "").strip(): str(s.get("title") or "").strip()
        for s in (kdata.get("sections") or [])
        if str(s.get("number") or "").strip() and str(s.get("title") or "").strip()
    }
    raw_sections = pacing.get("sections") or []
    sec_level = int(pacing.get("section_level") or summary.get("sectionLevel") or 2)
    enriched_sections: list[dict[str, Any]] = []
    for sec in raw_sections:
        if not isinstance(sec, dict):
            continue
        sec_key = str(sec.get("section") or "").strip()
        sec_pages = [int(p) for p in (sec.get("pages") or []) if isinstance(p, (int, float)) or str(p).isdigit()]
        sec_kinds = [page_kinds.get(p, "content") for p in sec_pages]
        if sec_key == pacing_mod.UNLABELED_SECTION:
            label = pacing_mod.summarize_kinds_label(sec_kinds)
        elif re.fullmatch(r"\d{1,2}(?:\.\d{1,2}){1,3}", sec_key):
            if sec_level == pacing_mod.SECTION_LEVEL_KP and sec_kinds and all(k in pacing_mod.NON_CONTENT_KINDS for k in sec_kinds):
                label = pacing_mod.summarize_kinds_label(sec_kinds)
            elif sec_key in sec_titles:
                label = sec_titles[sec_key]
            elif sec_kinds and any(k in pacing_mod.NON_CONTENT_KINDS for k in sec_kinds):
                label = pacing_mod.summarize_kinds_label(sec_kinds)
            else:
                label = "目录/过渡页"
        elif sec_key in sec_titles:
            label = sec_titles[sec_key]
        else:
            stripped = re.sub(
                r"^(?:\d{1,2}(?:\.\d{1,2}){1,3}|[一二三四五六七八九十]{1,3}[、．.]|第[一二三四五六七八九十\d]{1,3}(?:部分|模块|单元|[节篇]))[ \t、：:．\-—–]*",
                "",
                sec_key,
            ).strip()
            label = stripped or sec_key
        enriched_sections.append({**sec, "label": label})

    return {
        **summary,
        "sections": enriched_sections,
        "overPagesList": pacing.get("over_pages") or [],
        "underPagesList": pacing.get("under_pages") or [],
        "stageSeconds": _stage_seconds_view(report.get("stage_seconds")),
        # 整章视频里每页的起点（播放器据此在「整章」与「逐页」之间对应）
        "timeline": _timeline(directory),
        "burnedSubtitles": _burned_subtitles(directory),
        # 注意别覆盖 summary 里的 pages（那是**页数**）；逐页数组叫 pageRows
        "pageRows": pages,
        # 按知识点划分的页码（节 → 知识点 → 页），老师改过的以 知识点.json 为准
        "knowledge": kdata,
        "knowledgeVideos": _knowledge_videos(directory),
        "directory": str(directory),
    }


def _first_line(text: str) -> str:
    for line in str(text).splitlines():
        line = line.strip()
        if line:
            return line[:60]
    return ""


def _image_url(image_path: Any) -> str | None:
    """report.json 里的 image_path 指向 `.work/ch5/png/Slide001.png`，映射成 /files/work/... 。

    记的是绝对路径：数据目录搬过家（设置里改了位置）之后先换算到新位置，否则所有页面的图都没了。
    """
    if not image_path:
        return None
    path = paths.relocate(str(image_path))
    try:
        rel = path.resolve().relative_to(paths.REPO_ROOT.resolve())
    except ValueError:
        return None
    parts = rel.parts
    if not parts:
        return None
    root = {"output": "out", ".work": "work", "data": "data"}.get(parts[0])
    if not root:
        return None
    return "/files/" + root + "/" + "/".join(parts[1:])


def _image_path(image_path: Any) -> str:
    """渲染图在磁盘上的位置（「在文件夹中打开」用）；仅允许工作区内的有效路径。"""
    if not image_path:
        return ""
    moved = paths.relocate_within_root(str(image_path))
    return str(moved) if moved is not None else ""


def _audio_url(directory: Path, index: int) -> str | None:
    name = f"page_{index:03d}.mp3"
    if (directory / "audio" / name).exists():
        return f"/files/out/{directory.name}/audio/{name}"
    return None


# ---------------------------------------------------------------- 讲义写回

def _course_dir_or_404(course_id: str) -> Path:
    """课程名 → 产物目录，**必须是 `output/` 的直接子目录**。

    以前各路由直接拼 `DEFAULT_OUT_DIR / course_id`，而路由是 `<path:course_id>`，
    传 `../别的目录` 就能读写 output 之外的地方（写讲义接口实测能在任意已存在目录下
    写出 `notes/page_NNN.md`）。课程目录只有一层，所以这里直接要求
    「解析后的父目录就是 output」，越界一律按"没有这门课"处理，不泄露目录是否存在。
    """
    root = paths.DEFAULT_OUT_DIR.resolve()
    try:
        directory = (root / course_id).resolve()
    except (OSError, ValueError):
        abort(404, description="没有这门课")
    if directory.parent != root or not directory.is_dir():
        abort(404, description=f"没有这门课：{course_id}")
    return directory


def _notes_path(directory: Path, index: int) -> Path:
    """讲义文件路径**只由这里拼**，不接受客户端传来的路径（避免越界写）。"""
    return directory / "notes" / f"page_{int(index):03d}.md"


def _backup_dir(directory: Path) -> Path:
    return paths.DEFAULT_WORK_DIR / "notes-backup" / directory.name


def _backups(directory: Path, index: int) -> list[Path]:
    folder = _backup_dir(directory)
    if not folder.is_dir():
        return []
    files = sorted(folder.glob(f"page_{int(index):03d}.*.md"), reverse=True)
    return files


def _describe_backup(path: Path) -> dict[str, Any]:
    stat = path.stat()
    try:
        text = path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        text = ""
    return {
        "name": path.name,
        "chars": _text_chars(path),
        "kb": round(stat.st_size / 1024, 2),
        "at": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(stat.st_mtime)),
        "text": text,
    }


def _backup_notes(directory: Path, index: int, previous: str) -> Path | None:
    """把**改动前**的内容存一份，文件名带时间戳。"""
    if not previous:
        return None
    folder = _backup_dir(directory)
    folder.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    target = folder / f"page_{int(index):03d}.{stamp}.md"
    suffix = 1
    while target.exists():  # 同一秒内连写两次也不覆盖
        target = folder / f"page_{int(index):03d}.{stamp}-{suffix}.md"
        suffix += 1
    target.write_text(previous, encoding="utf-8")
    return target


def _atomic_write(target: Path, text: str) -> None:
    """写唯一临时文件再 os.replace —— 断在半路或并发写都不会留下半个讲义。"""
    tmp = target.with_name(f"{target.name}.{uuid.uuid4().hex[:8]}.tmp")
    try:
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, target)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise


def _notes_stats(
    directory: Path,
    index: int,
    text: str,
    previous: str,
    backup: Path | None,
) -> dict[str, Any]:
    """用**真实 pacing 模块**重算这一页的字数与时长，并和 pacing.json 里的预算比。

    这样界面上的"超预算 / 讲不够"与后端流水线的口径完全一致——
    不是前端自己再写一套公式。
    """
    from lectio import pacing as pacing_mod

    pacing_json = _read_json(directory / "pacing.json") or {}
    chars_per_min = float(pacing_json.get("chars_per_min") or pacing_mod.CHARS_PER_MIN)
    pace = next((p for p in (pacing_json.get("pages") or []) if int(p.get("page") or 0) == index), {})
    budget = int(pace.get("budget") or 0)

    chars = pacing_mod.count_spoken_chars(text)
    pauses = pacing_mod.count_pauses(text)
    seconds = round(pacing_mod.estimate_seconds(text, chars_per_min), 1)
    before_chars = pacing_mod.count_spoken_chars(previous)

    return {
        "index": index,
        "chars": chars,
        "charsDelta": chars - before_chars,
        "pauses": pauses,
        "seconds": seconds,
        "charsPerMin": chars_per_min,
        "budget": budget,
        "over": bool(budget) and chars > budget,
        "severe": bool(budget) and chars > budget * pacing_mod.OVERRUN_TOLERANCE,
        "under": bool(budget) and chars < budget * pacing_mod.MIN_FILL_RATIO,
        "backup": backup.name if backup else None,
        # 讲义是源：改了它，下游全都要重跑（与前端那条老化链路同一套说法）
        "staleDownstream": ["speech", "audio", "subtitles", "clips", "video"],
        "note": "report.json / pacing.json 不动；下次跑 CLI 会自己重算",
    }


def _timeline(directory: Path) -> list[dict[str, Any]]:
    """整章视频里每一页从第几秒开始：`[{page, start, seconds}]`，按页码排。

    成片就是把逐页片段按页码顺序拼起来的，所以起点 = 前面各页时长之和。
    时长优先取片段清单（`clips/index.json`，拼成片用的就是它），没有就取音频清单。
    两样都没有返回空列表（界面就不做整章与逐页之间的对应）。
    """
    seconds: dict[int, float] = {}
    for source in (directory / "clips" / "index.json", directory / "audio" / "manifest.json"):
        data = _read_json(source) or {}
        items = data.get("items") if isinstance(data, dict) else None
        if isinstance(items, dict) and items:
            for key, item in items.items():
                try:
                    seconds[int(key)] = float((item or {}).get("seconds") or 0)
                except (TypeError, ValueError):
                    continue
            break
    timeline: list[dict[str, Any]] = []
    start = 0.0
    for page in sorted(seconds):
        timeline.append({"page": page, "start": round(start, 3), "seconds": round(seconds[page], 3)})
        start += seconds[page]
    return timeline


def _burned_subtitles(directory: Path) -> bool:
    """字幕是不是已经烧进了画面（片段与成片都是）。是的话播放器就不该再叠一层。"""
    data = _read_json(directory / "clips" / "index.json") or {}
    return str(data.get("subtitle_mode") or "").lower() in ("burn", "both")


def _subtitles_by_page(directory: Path) -> dict[int, list[dict[str, Any]]]:
    """字幕逐句时间轴，**按页内时间**（每页从 0 秒起）。

    逐页片段与逐页音频都从 0 秒开始，所以界面要的是页内时间；放整章视频时
    再加上这一页在成片里的起点（`_timeline`）。

    来源优先级：
    1. 逐页 `subtitle/page_NNN.json`（一个 cue 数组，本来就是页内时间）；
    2. 整章 `subtitle/cues.json`（`{"items": [{page, start, end, text}]}`，**成片时间**）
       ——按 `_timeline` 的起点减回页内时间。以前直接把它当页内时间用，
       第 2 页起字幕全部对不上（第 3 页的第一句显示成 1:56，片段却从 0:00 开始）。
    """
    grouped: dict[int, list[dict[str, Any]]] = {}
    subtitle_dir = directory / "subtitle"
    if subtitle_dir.is_dir():
        for file in sorted(subtitle_dir.glob("page_*.json")):
            match = re.search(r"(\d+)", file.name)
            if not match:
                continue
            cues = _read_json(file)
            if isinstance(cues, list):
                grouped[int(match.group(1))] = cues
    if grouped:
        return grouped

    data = _read_json(directory / "subtitle" / "cues.json")
    items = None
    if isinstance(data, dict) and isinstance(data.get("items"), list):
        items = data["items"]
    elif isinstance(data, list):
        items = data
    if items:
        offsets = {t["page"]: t["start"] for t in _timeline(directory)}
        for cue in items:
            index = int(cue.get("page") or 0)
            if not index:
                continue
            shift = offsets.get(index, 0.0)
            grouped.setdefault(index, []).append({
                **cue,
                "start": round(max(0.0, float(cue.get("start") or 0) - shift), 3),
                "end": round(max(0.0, float(cue.get("end") or 0) - shift), 3),
            })
    return grouped


def _spoken_text(directory: Path, page: dict[str, Any]) -> str:
    """这一页最后送去合成的文字（朗读稿 → 去标记 → 本章读音 → 符号读法），编辑器「朗读稿」显示它。

    以前显示的是模型改过算式的那一版朗读稿，本章读音表、停顿怎么换都看不出来。
    """
    from lectio import tts as tts_mod
    from lectio.models import Slide

    if not (page.get("script") or page.get("script_clean")):
        return ""
    fields = set(Slide.__dataclass_fields__)
    slide = Slide(**{k: v for k, v in page.items() if k in fields})
    if not slide.script_tts:
        saved = ta_io.load_speech_texts(directory).get(int(page.get("index") or 0), {})
        if saved.get("src") and saved["src"] == prompts_mod.fingerprint(slide.script_body):
            slide.script_tts = saved.get("text", "")
    return tts_mod.speech_text(slide, tts_mod.load_course_readings(directory))


def _fallback_raw_text(directory: Path, index: int, slide: dict[str, Any], pre: dict[str, Any]) -> str:
    """获取单页原文：优先 `report.json`，回退预检 `pages.json`，再回退解析 `文字层.md`。"""
    raw = str(slide.get("raw_text") or "")
    if raw:
        return raw
    raw = str(pre.get("raw_text") or pre.get("rawText") or "")
    if raw:
        return raw
    return dict(knowledge._pages_from_text_layer(directory)).get(index, "")


def _page_detail(directory: Path, index: int) -> dict[str, Any]:
    report = _read_json(directory / "report.json") or {}
    slide = next((s for s in _pages_of(report) if int(s.get("index") or 0) == index), None)
    pacing = _read_json(directory / "pacing.json") or {}
    pace = next((p for p in (pacing.get("pages") or []) if int(p.get("page") or 0) == index), None)
    # 预检过的产物只有 pages.json（没有 report/pacing），但页面照样要能打开
    pre = next((p for p in _preflight_pages(directory) if int(p.get("index") or 0) == index), None)
    if slide is None and pace is None and pre is None:
        abort(404, description=f"没有第 {index} 页")

    slide = slide or {}
    pace = pace or {}
    pre = pre or {}
    # 课件原文：读图识别过（且文字层没变）用识别结果，否则是文字层
    layer_text = _fallback_raw_text(directory, index, slide, pre)
    recognized = source_text_mod.text_of(directory, index, layer_text)
    notes_file = directory / "notes" / f"page_{index:03d}.md"
    speech_file = directory / "讲稿" / f"page_{index:03d}.md"
    cues = _subtitles_by_page(directory).get(index, [])
    placed = next((t for t in _timeline(directory) if t["page"] == index), None)
    # 同样按页聚合：一页可能有多条复核项
    reviews = [
        {"id": f["id"], "kind": f["kind"], "detail": f["detail"]}
        for f in _open_flags(directory)
        if int(f["page"]) == index
    ]
    manual_kinds, ai_kinds = pacing_mod.load_page_kind_state(directory)
    kind_overrides = {**ai_kinds, **manual_kinds}
    total_pages = max(
        [int(s.get("index") or 0) for s in _pages_of(report)]
        + [int(p.get("index") or 0) for p in _preflight_pages(directory)]
        + [index]
    )
    pkind = kind_overrides.get(index) or pacing_mod.classify_slide(index, total_pages, layer_text)

    return {
        "index": index,
        "courseId": directory.name,
        "section": pace.get("section") or slide.get("section") or pre.get("section") or "",
        "pageKind": pkind,
        "pageKindLabel": pacing_mod.PAGE_KIND_LABELS.get(pkind, "正文页"),
        "pageKindEdited": index in manual_kinds,
        "topic": slide.get("topic") or pre.get("topic") or "",
        "rawText": recognized or layer_text,
        # 原文从哪来：vision = 读图模型识别的，layer = 程序从课件文字层抽的
        "rawSource": "vision" if recognized else "layer",
        "note": slide.get("note") or "",
        "noteFinal": slide.get("note_final") or "",
        "noteFile": notes_file.read_text(encoding="utf-8", errors="ignore") if notes_file.exists() else "",
        "script": slide.get("script") or "",
        "scriptClean": slide.get("script_clean") or "",
        "speechFile": speech_file.read_text(encoding="utf-8", errors="ignore") if speech_file.exists() else "",
        "speechText": _spoken_text(directory, slide),
        "chars": int(pace.get("chars") or slide.get("text_len") or 0),
        "budget": int(pace.get("budget") or slide.get("char_budget") or 0),
        "seconds": round(float(pace.get("seconds") or slide.get("seconds") or 0), 1),
        "over": bool(pace.get("over")),
        "severe": bool(pace.get("severe")),
        "under": bool(pace.get("under")),
        "pauses": int(pace.get("pauses") or 0),
        "usedVision": bool(slide.get("used_vision")),
        "compressed": bool(slide.get("compressed")),
        "expanded": bool(pace.get("expanded") or slide.get("expanded")),
        "error": str(slide.get("error") or ""),
        "review": reviews or None,
        "imageUrl": _image_url(slide.get("image_path") or pre.get("image")),
        "imagePath": _image_path(slide.get("image_path") or pre.get("image")),
        # 只有文字层（预检）：页面能看，讲义与讲稿还没有
        "textChars": int(pre.get("chars") or 0),
        "needsVision": bool(pre.get("needsVision")),
        "preflightOnly": bool(pre) and not slide,
        "audioUrl": _audio_url(directory, index),
        "clipUrl": (
            f"/files/out/{directory.name}/clips/clip_{index:03d}.mp4"
            if (directory / "clips" / f"clip_{index:03d}.mp4").exists()
            else None
        ),
        # 页内时间（从 0 秒起）；放整章视频时加上 offset
        "cues": cues,
        "subtitles": len(cues),
        "offset": placed["start"] if placed else None,
        "mediaSeconds": placed["seconds"] if placed else None,
        "burnedSubtitles": _burned_subtitles(directory),
        "notesChars": _text_chars(notes_file),
    }


def _source_info() -> dict[str, Any]:
    """原始课件：`data/ppt.zip` 里有哪些章（zip 不在就如实说没有）。"""
    zip_path = paths.COURSEWARE_ZIP
    if not zip_path.exists():
        return {"zip": None, "present": False, "chapters": []}
    try:
        with zipfile.ZipFile(zip_path) as archive:
            chapters = [
                {"name": Path(info.filename).name, "mb": round(info.file_size / 1024 / 1024, 1)}
                for info in archive.infolist()
                if not info.is_dir() and info.filename.lower().endswith((".ppt", ".pptx"))
            ]
            # 按「第N章」排序，方便前端直接当章节列表用
            def order(item: dict[str, Any]) -> tuple[int, str]:
                match = re.search(r"第\s*(\d+)\s*章", item["name"])
                return (int(match.group(1)) if match else 999, item["name"])

            chapters.sort(key=order)
    except (zipfile.BadZipFile, OSError) as exc:
        return {"zip": str(zip_path), "present": True, "error": str(exc), "chapters": []}
    return {
        "zip": str(zip_path),
        "present": True,
        "mb": round(zip_path.stat().st_size / 1024 / 1024, 1),
        "chapters": chapters,
    }


# ---------------------------------------------------------------- 路由


#: 允许跨域读写本机 API 的来源。默认只有开发期的 Vite 与将来的 Tauri 壳。
#: 以前是 `*`：老师开着服务时打开任意网页，那个网页就能读课件渲染图、起花钱的任务、改讲义。
#: 要加来源（比如换了前端端口）用环境变量 `LECTIO_ORIGINS`，逗号分隔。
DEFAULT_ORIGINS = (
    "http://localhost:5173",
    "http://127.0.0.1:5173",
    "http://localhost:4173",
    "http://127.0.0.1:4173",
    "tauri://localhost",
    "http://tauri.localhost",
    "https://tauri.localhost",
)
_PACKAGED_ORIGINS = (
    "tauri://localhost",
    "http://tauri.localhost",
    "https://tauri.localhost",
)
#: 桌面壳通过环境变量注入的实例共享令牌；设置后除最小 `/api/health` 与预检外一律强制校验
API_TOKEN_ENV = "LECTIO_API_TOKEN"
API_TOKEN_HEADER = "X-Lectio-Token"


def _expected_api_token() -> str:
    return os.environ.get(API_TOKEN_ENV, "").strip()


def _request_authenticated() -> bool:
    expected = _expected_api_token()
    if not expected:
        return True
    got = (request.headers.get(API_TOKEN_HEADER) or "").strip()
    if not got and request.method == "GET" and (
        request.path.startswith("/files/")
        or "/export" in request.path
        or "/download/" in request.path
    ):
        got = (request.args.get("token") or "").strip()
    return bool(got) and hmac.compare_digest(got, expected)


def allowed_origins() -> set[str]:
    base = _PACKAGED_ORIGINS if paths.FROZEN else DEFAULT_ORIGINS
    extra = os.environ.get("LECTIO_ORIGINS", "")
    return set(base) | {o.strip().rstrip("/") for o in extra.split(",") if o.strip()}


def _host_name(host: str) -> str:
    """`127.0.0.1:8765` → `127.0.0.1`；`[::1]:8765` → `::1`。"""
    host = (host or "").strip().lower()
    if host.startswith("["):
        return host[1:].split("]", 1)[0]
    return host.rsplit(":", 1)[0] if ":" in host else host


@app.before_request
def _guard():
    """三道门，都在进路由之前：回环 Host、Origin 白名单、实例令牌（若已配置）。"""
    if app.config.get("LOOPBACK_ONLY", True) and not _loopback(_host_name(request.host)):
        abort(403, description="只接受发往本机回环地址的请求")
    origin = request.headers.get("Origin")
    if origin and origin.rstrip("/") not in allowed_origins():
        abort(403, description="请求来源不在允许列表里")
    if request.method != "OPTIONS" and request.path != "/api/health" and not _request_authenticated():
        abort(401, description="缺少或无效的本机访问令牌")


@app.after_request
def _cors(response):
    origin = request.headers.get("Origin")
    if origin and origin.rstrip("/") in allowed_origins():
        response.headers["Access-Control-Allow-Origin"] = origin
        response.headers["Access-Control-Allow-Headers"] = f"Content-Type, {API_TOKEN_HEADER}"
        response.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
    response.headers["Vary"] = "Origin"
    response.headers["Cache-Control"] = "no-store"
    return response


def _shell_pid() -> int | None:
    """起这个进程的桌面壳的 pid（壳用 `LECTIO_SHELL_PID` 传进来）；命令行起的是 None。"""
    raw = os.environ.get("LECTIO_SHELL_PID", "").strip()
    return int(raw) if raw.isdigit() else None


def _workspace_diagnostics() -> dict[str, Any]:
    """返回桌面端排查数据目录问题所需的轻量统计。"""
    imported_files = 0
    if IMPORT_DIR.is_dir():
        try:
            imported_files = sum(
                1 for item in IMPORT_DIR.iterdir()
                if item.is_file() and item.suffix.lower() in SLIDE_EXTS
            )
        except OSError:
            imported_files = 0
    generated_chapters = 0
    try:
        generated_chapters = len(_course_dirs())
    except OSError:
        pass
    try:
        source_mappings = len(_job_sources())
    except Exception:
        source_mappings = 0
    try:
        catalog_data = catalog.listing(_chapter_ids())
        catalog_courses = len(catalog_data.get("courses") or [])
        catalog_chapters = sum(len(item.get("chapters") or []) for item in catalog_data.get("courses") or [])
    except Exception:
        catalog_courses = 0
        catalog_chapters = 0
    return {
        "importedFiles": imported_files,
        "generatedChapters": generated_chapters,
        "sourceMappings": source_mappings,
        "catalogCourses": catalog_courses,
        "catalogChapters": catalog_chapters,
    }


@app.get("/api/health")
def health():
    if request.args.get("lite") == "1" or (_expected_api_token() and not _request_authenticated()):
        return jsonify({
            "ok": True,
            "service": SERVICE,
            "version": __version__,
            "packaged": paths.FROZEN,
        })
    engines, active, requested = _engines()
    ffmpeg = find_ffmpeg()
    courses = _course_dirs()
    from lectio import ppt as ppt_mod

    return jsonify(
        {
            "ok": True,
            "service": SERVICE,
            "version": __version__,
            "pid": os.getpid(),
            "shellPid": _shell_pid(),
            "packaged": paths.FROZEN,
            "startedAt": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(STARTED_AT)),
            "uptimeSeconds": round(time.time() - STARTED_AT, 1),
            "python": sys.version.split()[0],
            "platform": sys.platform,
            "repoRoot": str(paths.REPO_ROOT),
            "roots": {
                "data": str(paths.DATA_DIR),
                "output": str(paths.DEFAULT_OUT_DIR),
                "work": str(paths.DEFAULT_WORK_DIR),
                "state": str(paths.STATE_DIR),
            },
            "workspace": _workspace_diagnostics(),
            "engines": engines,
            "renderer": {"requested": requested, "active": active},
            "deps": ppt_mod.check_dependencies(),
            "ffmpeg": ffmpeg or "未找到（imageio-ffmpeg 提供）",
            "courseCount": len(courses),
            "zipPresent": paths.COURSEWARE_ZIP.exists(),
            "requests": _REQ_LOG[-20:],
        }
    )


@app.get("/api/imported")
def imported():
    """列出**已导入但可能还没生成**的课件（`data/imported/`）。

    为什么要这个：课程页列的是 `output/` 里跑出来的产物，
    所以"刚导入、还没生成"的课件在刷新前后都看不到——老师会以为导入没成功。
    这里把它列出来，并标出有没有生成过（靠 `.work/job-sources.json` 里记的 课程→源文件 映射）。
    """
    if not IMPORT_DIR.exists():
        return jsonify({"directory": str(IMPORT_DIR), "files": []})

    # 一次读完源映射，避免按课程数 N 次重复读盘解析 job-sources.json
    sources_map = _job_sources()
    source_of: dict[str, str] = {}
    course_names: set[str] = set()
    for course_dir in _course_dirs():
        course_names.add(course_dir.name)
        raw_src = sources_map.get(course_dir.name)
        source = paths.relocated_str(raw_src) if raw_src else ""
        if source:
            source_of[str(Path(source).resolve())] = course_dir.name

    files = []
    for item in sorted(IMPORT_DIR.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True):
        if not item.is_file() or item.suffix.lower() not in ALLOWED_IMPORT:
            continue
        key = str(item.resolve())
        # 课件包拆出来的章：这一章以前从别的地方（比如 data/ppt.zip）生成过，同名的课就在
        if key not in source_of and item.suffix.lower() != ".zip" and item.stem in course_names:
            source_of[key] = item.stem
        files.append(
            {
                "name": item.name,
                "path": key,
                "sizeBytes": item.stat().st_size,
                "sizeMb": round(item.stat().st_size / 1024 / 1024, 3),
                "modifiedAt": time.strftime("%Y-%m-%d %H:%M", time.localtime(item.stat().st_mtime)),
                "kind": "zip" if item.suffix.lower() == ".zip" else "ppt",
                "courseId": source_of.get(key),
                "generated": key in source_of,
            }
        )
    return jsonify({"directory": str(IMPORT_DIR), "files": files})


@app.get("/api/source")
def source():
    return jsonify(_source_info())


@app.post("/api/import")
def import_courseware():
    """收一个本地课件（.ppt / .pptx，或装着 PPT 的压缩包），存到 `data/imported/` 并返回路径。

    为什么是"上传"而不是"填路径"：界面在浏览器里，`<input type=file>` 只给文件名、
    **拿不到完整路径**；而服务就在本机，把文件收下来最省事，老师也不用去找路径。
    收下来的文件随后就用 `--ppt <绝对路径>` 起任务（`resolve_input` 认绝对路径）。

    只做三件检查，够用又不啰嗦：扩展名白名单、单文件上限、同名不覆盖。
    """
    file = request.files.get("file")
    if not file or not file.filename:
        abort(400, description="没有收到文件（表单字段名是 file）")

    name = Path(file.filename).name  # 去掉客户端可能带的目录部分
    target = _import_target(name, "收到的是")
    limit_bytes = MAX_IMPORT_MB * 1024 * 1024
    size_bytes = 0
    try:
        with target.open("wb") as dst:
            while chunk := file.stream.read(1024 * 1024):
                size_bytes += len(chunk)
                if size_bytes > limit_bytes:
                    size_mb = round(size_bytes / 1024 / 1024, 2)
                    abort(413, description=f"文件 {size_mb} MB，超过上限 {MAX_IMPORT_MB} MB")
                dst.write(chunk)
    except Exception:
        _safe_unlink(target)
        raise

    # 重复上传内容完全一致的同名课件：直接复用已有文件，不留无意义的 `-2` 副本
    if name.lower().endswith(SLIDE_EXTS) and target.name != name:
        existing = IMPORT_DIR / name
        if _same_file_content(target, existing):
            _safe_unlink(target)
            target = existing

    return _import_response(target, name, *_import_destination(request.form))


@app.post("/api/import/images")
def import_courseware_images():
    """直接导入一组幻灯片图片（.png / .jpg / .jpeg / .webp），自动按自然顺序打包成免 Office 的 .pdf 课件。"""
    files = request.files.getlist("files") or request.files.getlist("file")
    files = [f for f in files if f and f.filename]
    if not files:
        abort(400, description="没有收到图片文件（表单字段名是 files）")
    if len(files) > 500:
        abort(400, description="单次最多导入 500 张图片")

    items: list[tuple[str, bytes]] = []
    total_bytes = 0
    limit = MAX_IMPORT_MB * 1024 * 1024
    for f in files:
        fname = Path(f.filename).name
        if not fname.lower().endswith(IMAGE_EXTS):
            abort(400, description=f"仅支持 .png / .jpg / .jpeg / .webp 图片，收到的是「{fname}」")
        raw = f.stream.read(limit - total_bytes + 1)
        total_bytes += len(raw)
        if total_bytes > limit:
            abort(413, description=f"图片总大小超过上限 {MAX_IMPORT_MB} MB")
        items.append((fname, raw))

    chapter_name = str(request.form.get("chapterName") or "").strip()
    if not chapter_name:
        first_stem = Path(sorted(items, key=lambda pair: _natural_key(pair[0]))[0][0]).stem
        stripped = re.sub(r"[-_\s]*\d+$", "", first_stem).strip()
        chapter_name = stripped or first_stem or "图片课件"

    target = _pack_images_to_pdf(items, chapter_name)
    course_id, new_course = _import_destination(request.form)
    chapter_ids = _prepare_catalog_chapters([target.stem], course_id, new_course)
    actual = _imported_file_for_chapter(chapter_ids[0]) or target
    payload = _imported_payload(actual)
    payload["chapterId"] = chapter_ids[0]
    payload["catalogCourse"] = _file_into_catalog(chapter_ids, course_id, new_course, prepared=True)
    return jsonify(payload), 201


def _import_target(name: str, verb: str) -> Path:
    """导入的文件先落在哪：PPT 直接是最终位置（同名不覆盖）；
    压缩包放一个临时名字（拆完就删，也免得 `课件.tar.gz` 被同名规则改成 `课件.tar-2.gz` 认不出格式）。"""
    if name.lower().endswith(SLIDE_EXTS):
        IMPORT_DIR.mkdir(parents=True, exist_ok=True)
        return _unique_path(IMPORT_DIR / name)
    ext = _archive_ext(name)
    if not ext:
        suffix = Path(name).suffix.lower()
        abort(400, description=f"只收 {IMPORT_FORMATS}，{verb}「{suffix or '没有扩展名'}」")
    IMPORT_DIR.mkdir(parents=True, exist_ok=True)
    return IMPORT_DIR / f".incoming-{time.time_ns()}{ext}"


def _imported_payload(target: Path) -> dict[str, Any]:
    size_bytes = target.stat().st_size
    kind = "zip" if target.suffix.lower() == ".zip" else "ppt"
    payload: dict[str, Any] = {
        "path": str(target),
        "name": target.name,
        "sizeBytes": size_bytes,
        "sizeMb": round(size_bytes / 1024 / 1024, 3),
        "kind": kind,
        "directory": str(IMPORT_DIR),
    }
    if kind == "zip":
        payload["chapters"] = _zip_chapters(target)
    return payload


def _imported_file_for_chapter(chapter_id: str) -> Path | None:
    """按章节 ID 找到导入目录或历史源映射中的课件。

    章节 ID 目前仍然是文件名 stem。这里集中做一次解析，方便重复课件隔离时
    创建新的源文件而不让调用方继续假设原文件名一定存在。
    """
    found = _imported_source(chapter_id)
    if found and found.is_file():
        return found
    if not IMPORT_DIR.is_dir():
        return None
    try:
        for item in IMPORT_DIR.iterdir():
            if item.is_file() and item.stem == chapter_id and item.suffix.lower() in SLIDE_EXTS:
                return item
    except OSError:
        return None
    return None


def _clone_imported_chapter(chapter_id: str) -> str:
    """为跨课程复用的源课件创建独立副本并返回新章节 ID。

    章节产物不会复制。新章节会按普通待生成课件重新建立页面缓存和产物，
    这样两个课程后续重新生成、删除或清理时不会共用任何输出目录。
    """
    import shutil

    source = _imported_file_for_chapter(chapter_id)
    if source is None:
        abort(409, description=f"章节「{chapter_id}」的源课件不在当前工作区，无法建立独立副本")
    IMPORT_DIR.mkdir(parents=True, exist_ok=True)
    target = _unique_path(IMPORT_DIR / f"{source.stem}-副本{source.suffix}")
    try:
        shutil.copyfile(source, target)
    except OSError as exc:
        target.unlink(missing_ok=True)
        raise RuntimeError(f"复制重复课件失败：{source.name}：{_short(str(exc), 120)}") from exc
    return target.stem


def _prepare_catalog_chapters(chapters: list[str], course_id: str, new_course: str) -> list[str]:
    """为导入目标准备章节 ID。

    同一份课件已经属于另一门课程时，导入到新课程必须复制源文件，不能把旧章节
    从原课程挪走。未归类课件仍可直接归入课程，同一门课程重复导入也保持幂等。
    """
    if not chapters:
        return []
    existing_courses = catalog.listing(()).get("courses", [])
    known_courses = {c["id"] for c in existing_courses}
    owner_names = {c["id"]: str(c.get("name") or "") for c in existing_courses}
    target_exists = bool(course_id and course_id in known_courses)
    prepared: list[str] = []
    for chapter_id in chapters:
        owner = catalog.course_of_chapter(chapter_id)
        if not owner:
            needs_copy = False
        elif target_exists:
            needs_copy = owner != course_id
        elif new_course:
            # 同一个压缩包重复导入时，沿用既有的同名课程和课件，保持导入接口幂等。
            # 目标新课程名与原归属课程不同，才为已归属章节复制独立源文件。
            needs_copy = owner_names.get(owner) != new_course
        else:
            # 已归属某门课程的课件再次导入到「未归类」时，同样建立独立副本避免串课。
            needs_copy = True
        prepared.append(_clone_imported_chapter(chapter_id) if needs_copy else chapter_id)
    return prepared


def _read_pages_on_import(target: Path) -> bool:
    """导入后马上读一遍课件的文字层，写出页面清单（`pages.json` + `文字层.md`）：这一章立刻能翻看。

    和文本预检是同一件事（`ppt.read_for_preflight`）：不启动 Office、不调模型，页面先只有文字，
    画面等「渲染课件画面」（`_queue_renders`）或生成时再有。以前导入只是把文件放好，
    不预检、不生成就一页都看不到。

    要先经 Office 转换才能读的课件、已经有页面清单或生成过的章不动。读不出来不影响导入。
    """
    from lectio import ppt as ta_ppt

    out_dir = paths.DEFAULT_OUT_DIR / target.stem
    if (out_dir / "pages.json").exists() or (out_dir / "report.json").exists():
        return False
    try:
        if not ta_ppt.text_only_supported(target):
            return False
        slides, title = ta_io.slides_from_ppt(target, paths.default_work_dir(target), render=False)
        if not slides:
            return False
        ta_io.write_text_only(slides, title, out_dir)
    except Exception as e:  # noqa: BLE001  课件坏成什么样都有，读不出来就留给预检 / 生成去报
        print(f"[导入] 读不出页面：{target.name}：{_short(str(e), 120)}", file=sys.stderr)
        return False
    return True


def _read_pages_of_leftover_imports() -> None:
    """旧版本导入、一直没预检也没生成的课件：启动时补读一遍页面清单（后台线程里跑）。"""
    if not IMPORT_DIR.is_dir():
        return
    for item in sorted(IMPORT_DIR.iterdir()):
        if item.is_file() and item.suffix.lower() in SLIDE_EXTS:
            _read_pages_on_import(item)


def _has_page_images(course_id: str) -> bool:
    """这一章的页面是不是都有渲染图了（生成过，或者渲染过）。"""
    directory = paths.DEFAULT_OUT_DIR / course_id
    report = _read_json(directory / "report.json") or {}
    rows = [r.get("image_path") for r in _pages_of(report)] or [r.get("image") for r in _preflight_pages(directory)]
    return bool(rows) and all(r and Path(_image_path(r)).is_file() for r in rows)


#: 等着渲染画面的课件（`_queue_renders` 放进来，`_render_loop` 一份一份跑）
_render_pending: list[Path] = []
#: 正在渲染（或正要起任务）的那一份
_render_current: Path | None = None
_render_lock = threading.Lock()
_render_worker: threading.Thread | None = None


def _pending_renders() -> int:
    """还有几份课件等着渲染或正在渲染。界面据此继续盯任务列表（两份之间有一小段没有任务在跑）。"""
    with _render_lock:
        return len(_render_pending) + (1 if _render_current is not None else 0)


def _pending_render_courses() -> list[str]:
    """正在渲染或排队等待渲染画面的章节 ID 列表，供前端精确显示对应章的自动渲染状态。"""
    with _render_lock:
        items: list[str] = []
        if _render_current is not None:
            items.append(_render_current.stem)
        for p in _render_pending:
            if p.stem not in items:
                items.append(p.stem)
        return items


def _drop_pending_render(course_id: str) -> None:
    """把指定章从自动渲染排队列表里移除（用户已手动发起生成，生成自己会渲染）。"""
    with _render_lock:
        _render_pending[:] = [p for p in _render_pending if p.stem != course_id]


def _running_jobs(course_id: str) -> list[dict[str, Any]]:
    if not course_id:
        return []
    try:
        items = runner.list(limit=None)
    except TypeError:
        items = runner.list(limit=50)
    return [j for j in items if j.get("status") in ("running", "queued") and j.get("courseId") == course_id]


def _preempt_render_job(course_id: str) -> bool:
    """仅当该章目前只在跑自动渲染画面任务（render）时，主动停止并接管，让生成任务无缝启动不报 409。"""
    _drop_pending_render(course_id)
    running = _running_jobs(course_id)
    if not running or not all(j.get("kind") == "render" for j in running):
        return False
    for j in running:
        runner.stop(j["id"], reason="superseded")
    return True


def _queue_renders(files: list[Path]) -> int:
    """把课件排进渲染队列，返回排进去几份。

    **一次只渲染一份**：几份课件同时拉起 PowerPoint 会互相抢。每一份是一个 `render` 任务
    （任务页看得到、能停，这门课同时不能再起别的任务）。
    """
    global _render_worker
    with _render_lock:
        fresh = [f for f in files if f not in _render_pending]
        _render_pending.extend(fresh)
        if fresh and (_render_worker is None or not _render_worker.is_alive()):
            _render_worker = threading.Thread(target=_render_loop, daemon=True)
            _render_worker.start()
    return len(fresh)


def _render_loop() -> None:
    global _render_current
    while True:
        with _render_lock:
            if not _render_pending:
                _render_current = None
                return
            target = _render_current = _render_pending.pop(0)
        course_id = target.stem
        # 文件被移走了、画面已经有了、这门课正在跑别的任务（生成自己会渲染）：跳过
        if not target.is_file() or _has_page_images(course_id) or _course_busy(course_id):
            continue
        try:
            job = runner.start("render", {"ppt": str(target)})
        except Exception as e:  # noqa: BLE001
            print(f"[渲染] 没起成：{target.name}：{_short(str(e), 120)}", file=sys.stderr)
            continue
        while True:
            current = runner.get(job.id)
            if current is None or current.status != "running":
                break
            time.sleep(1)


def _import_response(target: Path, name: str, course_id: str = "", new_course: str = ""):
    """导入接口的统一回包。压缩包会先拆成一章一份（见 `_expand_zip`），回包里列出拆出来的课件。

    `course_id` / `new_course`：导进哪门课程（见 `_file_into_catalog`）。压缩包两个都没给时，
    按包名新建一门课程，包里的每个 PPT 是其中一章：老师打一个包通常就是一门课。
    """
    if not _archive_ext(target.name):
        chapter_ids = _prepare_catalog_chapters([target.stem], course_id, new_course)
        actual = _imported_file_for_chapter(chapter_ids[0]) or target
        _read_pages_on_import(actual)
        payload = _imported_payload(actual)
        payload["chapterId"] = chapter_ids[0]
        payload["catalogCourse"] = _file_into_catalog(
            chapter_ids, course_id, new_course, prepared=True
        )
        return jsonify(payload), 201
    size_bytes = target.stat().st_size
    expanded, skipped_pdfs = _expand_zip_with_stats(target, name)
    archive_name = name[: -len(_archive_ext(name))] if _archive_ext(name) else Path(name).stem
    destination_name = new_course or (archive_name.strip() or "未命名课程")[: catalog.NAME_LIMIT]
    chapter_ids = _prepare_catalog_chapters([p.stem for p in expanded], course_id, destination_name)
    actual_files = [_imported_file_for_chapter(chapter_id) or p
                    for chapter_id, p in zip(chapter_ids, expanded)]
    for item in actual_files:
        _read_pages_on_import(item)
    files = [_imported_payload(p) for p in actual_files]
    for payload, chapter_id in zip(files, chapter_ids):
        payload["chapterId"] = chapter_id
    placed = _file_into_catalog(chapter_ids, course_id, destination_name, prepared=True)
    resp_body: dict[str, Any] = {
        "path": files[0]["path"],
        "name": name,
        "sizeBytes": size_bytes,
        "sizeMb": round(size_bytes / 1024 / 1024, 3),
        "kind": "zip",
        "directory": str(IMPORT_DIR),
        "files": files,
        "catalogCourse": placed,
    }
    if skipped_pdfs > 0:
        resp_body["skippedDuplicatePdfs"] = skipped_pdfs
    return jsonify(resp_body), 201


def _import_destination(values) -> tuple[str, str]:
    """表单或 JSON 里的 `courseId` / `newCourse`。"""
    return str(values.get("courseId") or "").strip(), str(values.get("newCourse") or "").strip()


@app.post("/api/import/local")
def import_local_courseware():
    """按**本机路径**导入课件：桌面壳里把 PPT 拖进窗口时用（壳能拿到完整路径，浏览器拿不到）。

    `{"path": "D:/课件/第1章.ppt"}` → 复制一份到 `data/imported/`（不移动、不改原文件）。
    检查与上传接口一样：扩展名白名单、单文件上限、同名不覆盖；另外要求是绝对路径、确实是文件。
    这个服务只接受回环地址上白名单来源的请求，所以「读本机文件」不会被外部网页利用。
    """
    import shutil

    body = request.get_json(silent=True) or {}
    raw = str(body.get("path") or "").strip()
    source = Path(raw)
    if not raw or not source.is_absolute():
        abort(400, description="要给课件的完整路径")
    if not source.is_file():
        abort(404, description=f"找不到文件：{raw}")
    if source.name.lower().endswith(IMAGE_EXTS):
        size_bytes = source.stat().st_size
        if size_bytes > MAX_IMPORT_MB * 1024 * 1024:
            abort(413, description=f"文件 {round(size_bytes / 1024 / 1024, 2)} MB，超过上限 {MAX_IMPORT_MB} MB")
        try:
            content = source.read_bytes()
        except OSError as e:
            abort(409, description=f"读取失败，文件可能正被占用：{_short(str(e), 100)}")
        chapter_name = str(body.get("chapterName") or "").strip() or source.stem
        target = _pack_images_to_pdf([(source.name, content)], chapter_name)
        course_id, new_course = _import_destination(body)
        chapter_ids = _prepare_catalog_chapters([target.stem], course_id, new_course)
        actual = _imported_file_for_chapter(chapter_ids[0]) or target
        payload = _imported_payload(actual)
        payload["chapterId"] = chapter_ids[0]
        payload["catalogCourse"] = _file_into_catalog(chapter_ids, course_id, new_course, prepared=True)
        return jsonify(payload), 201
    if not (source.name.lower().endswith(SLIDE_EXTS) or _archive_ext(source.name)):
        suffix = source.suffix.lower()
        abort(400, description=f"只收 {IMPORT_FORMATS}，拖进来的是「{suffix or '没有扩展名'}」")
    size_bytes = source.stat().st_size
    if size_bytes > MAX_IMPORT_MB * 1024 * 1024:
        abort(413, description=f"文件 {round(size_bytes / 1024 / 1024, 2)} MB，超过上限 {MAX_IMPORT_MB} MB")
    if source.name.lower().endswith(SLIDE_EXTS):
        existing = IMPORT_DIR / source.name
        if _same_file_content(source, existing):
            return _import_response(existing, source.name, *_import_destination(body))
    target = _import_target(source.name, "拖进来的是")
    try:
        # 用 copyfile 而非 copy2：避免把外部文件的只读属性复制到工作区，导致 Windows 清理临时 zip 时报 WinError 5
        shutil.copyfile(source, target)
    except OSError as e:
        _safe_unlink(target)
        abort(409, description=f"复制失败，文件可能正被占用：{_short(str(e), 100)}")
    return _import_response(target, source.name, *_import_destination(body))


@app.post("/api/import/local-images")
def import_local_images():
    """按**本机路径列表**批量导入一组幻灯片图片：桌面壳拖入多张图片时使用，自然序打包为免 Office 的 .pdf 课件。"""
    body = request.get_json(silent=True) or {}
    raw_paths = body.get("paths")
    if not isinstance(raw_paths, list) or not raw_paths:
        abort(400, description="没有收到图片路径列表（paths）")
    if len(raw_paths) > 500:
        abort(400, description="单次最多导入 500 张图片")

    items: list[tuple[str, bytes]] = []
    total_bytes = 0
    limit = MAX_IMPORT_MB * 1024 * 1024
    for raw in raw_paths:
        p = Path(str(raw or "").strip())
        if not str(raw or "").strip() or not p.is_absolute():
            abort(400, description="要给图片的完整路径")
        if not p.is_file():
            abort(404, description=f"找不到文件：{p}")
        if not p.name.lower().endswith(IMAGE_EXTS):
            abort(400, description=f"仅支持 .png / .jpg / .jpeg / .webp / .bmp 图片，收到的是「{p.name}」")
        size_bytes = p.stat().st_size
        total_bytes += size_bytes
        if total_bytes > limit:
            abort(413, description=f"图片总大小超过上限 {MAX_IMPORT_MB} MB")
        try:
            items.append((p.name, p.read_bytes()))
        except OSError as e:
            abort(409, description=f"读取失败，文件可能正被占用：{_short(str(e), 100)}")

    chapter_name = str(body.get("chapterName") or "").strip()
    if not chapter_name:
        first_stem = Path(sorted(items, key=lambda pair: _natural_key(pair[0]))[0][0]).stem
        stripped = re.sub(r"[-_\s]*\d+$", "", first_stem).strip()
        chapter_name = stripped or first_stem or "图片课件"

    target = _pack_images_to_pdf(items, chapter_name)
    course_id, new_course = _import_destination(body)
    chapter_ids = _prepare_catalog_chapters([target.stem], course_id, new_course)
    actual = _imported_file_for_chapter(chapter_ids[0]) or target
    payload = _imported_payload(actual)
    payload["chapterId"] = chapter_ids[0]
    payload["catalogCourse"] = _file_into_catalog(chapter_ids, course_id, new_course, prepared=True)
    return jsonify(payload), 201


@app.get("/api/courses")
def courses():
    dirs = _course_dirs()
    usage_map = store.course_usage_many()
    return jsonify(
        {
            "root": str(paths.DEFAULT_OUT_DIR),
            "count": len(dirs),
            "courses": [_course_summary(d, usage_map=usage_map) for d in dirs],
        }
    )


@app.get("/api/courses/<path:course_id>")
def course_detail(course_id: str):
    directory = _course_dir_or_404(course_id)
    return jsonify(_course_detail(directory))


@app.get("/api/courses/<path:course_id>/pages/<int:index>")
def page_detail(course_id: str, index: int):
    directory = _course_dir_or_404(course_id)
    return jsonify(_page_detail(directory, index))


@app.post("/api/courses/<path:course_id>/pages/<int:index>/kind")
def page_set_kind(course_id: str, index: int):
    """人工修改单页页面分类（封面页 / 目录/过渡页 / 正文页 / 小结/致谢页），持久化并即时重算字数上限。"""
    from lectio.models import Slide
    from lectio.pipeline import audit_pacing

    directory = _course_dir_or_404(course_id)
    body = request.get_json(silent=True) or {}
    if not isinstance(body, dict):
        abort(400, description="参数格式不对")
    kind = str(body.get("pageKind") or "").strip()
    if kind and kind not in pacing_mod.PAGE_KIND_LABELS:
        abort(400, description="pageKind 只能是 cover / toc / content / ending 或空串")

    # 确认该页存在
    report = _read_json(directory / "report.json") or {}
    report_pages = _pages_of(report)
    pre_pages = _preflight_pages(directory)
    if not any(int(p.get("index") or 0) == index for p in report_pages) and not any(
        int(p.get("index") or 0) == index for p in pre_pages
    ):
        abort(404, description=f"没有第 {index} 页")

    overrides = pacing_mod.save_page_kind_override(directory, index, kind)

    # 同步更新预检 pages.json 的 pageType / pageTypeLabel
    pre_item = next((p for p in pre_pages if int(p.get("index") or 0) == index), None)
    if pre_item is not None:
        raw_t = str(pre_item.get("rawText") or "")
        new_cat = (
            pacing_mod.coarse_kind_to_category(kind, raw_t, has_figure=bool(pre_item.get("hasFigure")))
            if kind
            else pacing_mod.classify_page_category(index, len(pre_pages), raw_t, has_figure=bool(pre_item.get("hasFigure")))
        )
        _rewrite_page(
            directory / "pages.json",
            index,
            lambda row: row.update(
                pageType=new_cat,
                pageTypeLabel=pacing_mod.PAGE_CATEGORY_LABELS.get(new_cat, "正文纯文字页"),
            ),
        )

    # 若已有 report.json，则即时按新页面分类重算字数预算与超预算标记
    updated_pace: dict[str, Any] = {}
    if report_pages:
        fields = set(Slide.__dataclass_fields__)
        slides = []
        for raw in report_pages:
            s = Slide(**{k: v for k, v in raw.items() if k in fields})
            if s.index == index and not kind:
                s.page_type = ""
            slides.append(s)
        pacing_mod.apply_page_kind_overrides(slides, directory)
        old = report.get("pacing") or _read_json(directory / "pacing.json") or {}
        sec_level = int(old.get("section_level") or pacing_mod.LEGACY_SECTION_LEVEL)
        audit = audit_pacing(
            slides,
            section_minutes=float(old.get("target_minutes_per_section") or pacing_mod.SECTION_TARGET_MINUTES),
            chars_per_min=float(old.get("chars_per_min") or pacing_mod.CHARS_PER_MIN),
            level=sec_level,
            chapter_minutes=float(old.get("chapter_minutes") or pacing_mod.CHAPTER_TARGET_MINUTES),
            knowledge_points=knowledge.load(directory) if sec_level == 4 else None,
        )
        title = str(report.get("title") or directory.name)
        audit_dict = audit.to_dict()
        _atomic_write(directory / "pacing.json", json.dumps(audit_dict, ensure_ascii=False, indent=2))
        if (directory / "时长表.md").exists():
            _atomic_write(directory / "时长表.md", pacing_mod.format_table(audit, title))
        report["pages"] = [s.to_dict() for s in slides]
        report["pacing"] = audit_dict
        _atomic_write(directory / "report.json", json.dumps(report, ensure_ascii=False, indent=2))
        updated_pace = next(
            (p for p in audit_dict.get("pages") or [] if int(p.get("page") or 0) == index),
            {},
        )

    detail = _page_detail(directory, index)
    return jsonify(
        {
            "ok": True,
            "index": index,
            "pageKind": detail["pageKind"],
            "pageKindLabel": detail["pageKindLabel"],
            "pageKindEdited": index in overrides,
            "budget": int(updated_pace.get("budget") or detail.get("budget") or 0),
            "over": bool(updated_pace.get("over") if updated_pace else detail.get("over")),
            "severe": bool(updated_pace.get("severe") if updated_pace else detail.get("severe")),
            "under": bool(updated_pace.get("under") if updated_pace else detail.get("under")),
        }
    )


#: 已取消服务端 API 预算硬上限（None = 不限制），保留常量名兼容旧引用
RECOGNIZE_BUDGET_CNY: float | None = None


def _vision_client(course: str):
    """读图识别原文用的客户端（读图可能走另一家服务商）。没有 Key 时返回 (None, None)。"""
    from lectio.llm import LLMClient

    resolved = providers_mod.resolve()
    if not (resolved.api_key or resolved.vision_api_key):
        return None, None
    run_id = "recognize-" + time.strftime("%Y%m%d-%H%M%S")
    client = LLMClient(resolved.api_key, resolved.base_url, thinking=resolved.thinking,
                       vision_api_key=resolved.vision_api_key,
                       vision_base_url=resolved.vision_base_url,
                       budget_cny=None,
                       recorder=lambda call: store.record_call(call, run_id=run_id, course=course))
    client.stage = "source_recognize"
    return client, resolved


def _rewrite_page(path: Path, index: int, change) -> None:
    """改 `report.json` / `pages.json` 里某一页的记录（原子替换）。文件不在、没有这一页就什么都不做。"""
    data = _read_json(path)
    if not data:
        return
    row = next((p for p in _pages_of(data)
                if isinstance(p, dict) and int(p.get("index") or 0) == index), None)
    if row is None:
        return
    change(row)
    _atomic_write(path, json.dumps(data, ensure_ascii=False, indent=2))


def _extract_layer(course_id: str, body: dict[str, Any]) -> list[str]:
    """不启动 Office，把这一章课件每页的文字层重新读一遍。读不了就直接回 409 说明原因。"""
    import tempfile

    from lectio import ppt as ta_ppt

    raw = str(body.get("ppt") or "").strip() or known_source(course_id) or ""
    if not raw:
        abort(409, description="找不到这一章的课件文件，请重新导入课件")
    source = paths.resolve_input(raw)
    if source.suffix.lower() not in (".ppt", ".pptx", ".zip") or not source.is_file():
        abort(409, description=f"课件文件不在了：{source.name}")
    with tempfile.TemporaryDirectory(prefix="lectio_raw_") as tmp:
        real = source
        if source.suffix.lower() == ".zip":
            named = re.search("第 *([0-9]+) *章", course_id)
            try:
                chapter = int(body.get("chapter") or (named.group(1) if named else 1))
            except (TypeError, ValueError):
                chapter = 1
            try:
                real = ta_io.extract_chapter_from_zip(source, chapter, Path(tmp))
            except SystemExit as e:
                abort(409, description=_short(str(e), 160))
            except (OSError, zipfile.BadZipFile) as e:
                abort(409, description=f"课件包打不开：{_short(str(e), 100)}")
        if not ta_ppt.text_only_supported(real):
            abort(409, description="这份课件要先经 Office 转换才能读出文字，请用「生成讲义与讲稿」重新生成")
        try:
            if real.suffix.lower() == ".ppt":
                return ta_ppt.extract_text_via_ole_ppt(real)
            return ta_ppt.extract_text_via_pptx(real)
        except Exception as e:  # noqa: BLE001  课件坏成什么样都有，统一说读不出来
            abort(409, description=f"课件读不出来：{_short(str(e), 120)}")


@app.post("/api/courses/<path:course_id>/pages/<int:index>/raw-text")
def refresh_raw_text(course_id: str, index: int):
    """「重新识别本页」：重新取这一页的课件原文，返回这一页的详情（同 `GET .../pages/<n>`）。

    请求体 `{"mode": "extract" | "vision", "ppt"?, "chapter"?}`：
    - `extract`：从课件文件重新读文字层（不花钱，不启动 Office），并撤掉这一页的读图识别结果。
      课件不给就用这一章上次生成用的那份；课件包按 `chapter`（不给就从章名里认）取章；
    - `vision`：把这一页的渲染图交给读图模型转写（按用量计费，回包带 `costCny`），
      结果存进 `原文识别.json`（`lectio/source_text.py`）。

    只换原文，讲义与讲稿不动；要让它们跟上，再点「重新生成本页」。这门课有任务在跑时回 409。
    """
    from lectio.config import needs_vision
    from lectio.llm import BudgetExceeded

    directory = _course_dir_or_404(course_id)
    body = request.get_json(silent=True) or {}
    mode = str(body.get("mode") or "").strip()
    if mode not in ("extract", "vision"):
        abort(400, description="mode 只能是 extract / vision")
    report = _read_json(directory / "report.json") or {}
    slide = next((s for s in _pages_of(report) if int(s.get("index") or 0) == index), None)
    pre = next((p for p in _preflight_pages(directory) if int(p.get("index") or 0) == index), None)
    if slide is None and pre is None:
        abort(404, description=f"没有第 {index} 页")
    if _course_busy(directory.name):
        abort(409, description=_busy_reason(directory.name))
    slide, pre = slide or {}, pre or {}

    if mode == "vision":
        shot = _image_path(slide.get("image_path") or pre.get("image"))
        if not shot or not Path(shot).is_file():
            abort(409, description="这一页还没有渲染图，请先渲染画面")
        client, resolved = _vision_client(str(report.get("title") or directory.name))
        if client is None:
            abort(409, description="尚未配置模型服务商")
        try:
            text = source_text_mod.recognize(client, resolved.vision_model, shot)
        except BudgetExceeded as e:
            abort(409, description=f"超出预算：{e}")
        except (RuntimeError, OSError, ValueError) as e:
            abort(502, description=f"识别失败：{_short(str(e), 160)}")
        if not text:
            abort(409, description="读图模型没有在这一页上认出文字，原文没有改动")
        try:
            source_text_mod.save(directory, index, text, resolved.vision_model,
                                 _fallback_raw_text(directory, index, slide, pre))
            _rewrite_page(directory / "report.json", index,
                          lambda row: row.update(recognized_text=text))
        except OSError as e:
            abort(409, description=f"保存失败，文件可能正被占用：{_short(str(e), 100)}")
        return jsonify({**_page_detail(directory, index), "costCny": round(client.spent_cny, 4)})

    texts = _extract_layer(course_id, body)
    total = len(_pages_of(report)) or len(_preflight_pages(directory))
    if len(texts) != total:
        abort(409, description=f"课件文件现在是 {len(texts)} 页，这一章是 {total} 页，对不上。"
                               "课件换过的话请重新生成讲义与讲稿")
    text = texts[index - 1] if 1 <= index <= len(texts) else ""
    chars = len(text.strip())

    def in_report(row: dict[str, Any]) -> None:
        row["raw_text"] = text
        row["text_len"] = chars
        row.pop("recognized_text", None)

    def in_preflight(row: dict[str, Any]) -> None:
        row["raw_text"] = text
        row["chars"] = chars
        row["needsVision"] = needs_vision(chars, bool(row.get("hasFigure")))

    try:
        source_text_mod.clear(directory, index)
        _rewrite_page(directory / "report.json", index, in_report)
        _rewrite_page(directory / "pages.json", index, in_preflight)
    except OSError as e:
        abort(409, description=f"保存失败，文件可能正被占用：{_short(str(e), 100)}")
    return jsonify({**_page_detail(directory, index), "costCny": 0})


def _course_scope_dirs(course_id: str, directory: Path, scope: str) -> tuple[str, list[tuple[str, Path]]]:
    """按 `scope` 返回 `(导出的根名称, [(章名, 产物目录), ...])`。"""
    title = directory.name
    if scope == "course":
        listing = catalog.listing(_chapter_ids())
        group = next(
            (g for g in listing.get("courses", [])
             if course_id in (g.get("chapters") or [])),
            None,
        )
        if group:
            root_title = str(group.get("name") or title)
            dirs = [
                (cid, paths.DEFAULT_OUT_DIR / cid)
                for cid in (group.get("chapters") or [])
                if (paths.DEFAULT_OUT_DIR / cid).is_dir()
            ]
            if dirs:
                return root_title, dirs
        unassigned = listing.get("unassigned") or []
        if course_id in unassigned:
            dirs = [
                (cid, paths.DEFAULT_OUT_DIR / cid)
                for cid in unassigned
                if (paths.DEFAULT_OUT_DIR / cid).is_dir()
            ]
            if dirs:
                return "未归类", dirs
    return title, [(title, directory)]


@app.get("/api/courses/<path:course_id>/export/knowledge")
def export_knowledge(course_id: str):
    """导出知识图谱。`?format=xmind|xlsx|docx|txt`（默认 xmind），`?scope=chapter|course`（默认 chapter）。"""
    import io as _io

    fmt = str(request.args.get("format") or "xmind").strip().lower()
    scope = str(request.args.get("scope") or "chapter").strip().lower()
    allowed = {**knowledge.EXPORT_FORMATS, "docx": knowledge.DOCX_MIME, "txt": "text/plain; charset=utf-8"}
    if fmt not in allowed:
        abort(400, description="format 只能是 xmind / xlsx / docx / txt")
    if scope not in ("chapter", "course"):
        abort(400, description="scope 只能是 chapter / course")

    directory = _course_dir_or_404(course_id)
    root_title, chapter_dirs = _course_scope_dirs(course_id, directory, scope)
    chapters = [knowledge.chapter_payload(cdir, cid) for cid, cdir in chapter_dirs]

    try:
        if fmt == "xmind":
            data = knowledge.build_xmind(root_title, chapters)
        elif fmt == "docx":
            data = knowledge.build_docx(root_title, chapters)
        elif fmt == "txt":
            data = knowledge.build_chaoxing_tree_txt(chapters)
        else:
            data = knowledge.build_xlsx(root_title, chapters)
    except ValueError as e:
        abort(409, description=str(e))

    safe = re.sub(r'[\\/:*?"<>|]+', "_", root_title).strip() or "课程"
    suffix = "四维知识图谱汇总" if fmt == "docx" else ("学习通章节目录" if fmt == "txt" else "知识图谱")
    response = send_file(_io.BytesIO(data), mimetype=allowed[fmt])
    return _as_download(response, f"{safe}-{suffix}.{fmt}", f"knowledge.{fmt}")


@app.get("/api/courses/<path:course_id>/knowledge")
def course_knowledge(course_id: str):
    """一章的知识点与页码：`{pages, source, model, generatedAt, sections, loose, problemMap, abilityTargets}`。"""
    return jsonify(knowledge.load(_course_dir_or_404(course_id)))


#: 已取消知识点抽取 API 预算限制
KNOWLEDGE_BUDGET_CNY: float | None = None


@app.post("/api/courses/<path:course_id>/knowledge/generate")
def generate_knowledge(course_id: str):
    """让模型按节从讲义里抽知识点（知识图谱的知识点），写出每个知识点对应的页码。覆盖原来的 `知识点.json`。"""
    from lectio.llm import BudgetExceeded

    directory = _course_dir_or_404(course_id)
    title, pages = _note_pages(directory)
    if not pages:
        abort(409, description="这一章还没有讲义")
    client, resolved = _task_client(title, KNOWLEDGE_BUDGET_CNY, "knowledge")
    if client is None:
        abort(409, description="尚未配置模型服务商")
    try:
        result = knowledge.generate(client, resolved.text_model, directory, pages)
    except BudgetExceeded as e:
        abort(409, description=f"超出预算：{e}")
    except RuntimeError as e:
        abort(502, description=f"抽取失败：{_short(str(e), 160)}")
    return jsonify({**result, "costCny": round(client.spent_cny, 4)})


@app.post("/api/courses/<path:course_id>/knowledge/enrich")
def enrich_knowledge(course_id: str):
    """为本章已有知识点生成四维图谱属性（重点/难点/考点/思政、分类、教学目标、先修/关联）与问题图谱、能力目标。"""
    from lectio.llm import BudgetExceeded

    directory = _course_dir_or_404(course_id)
    title, pages = _note_pages(directory)
    if not pages:
        abort(409, description="这一章还没有讲义")
    client, resolved = _task_client(title, KNOWLEDGE_BUDGET_CNY, "knowledge")
    if client is None:
        abort(409, description="尚未配置模型服务商")
    try:
        result = knowledge.enrich(client, resolved.text_model, directory, pages)
    except ValueError as e:
        abort(409, description=str(e))
    except BudgetExceeded as e:
        abort(409, description=f"超出预算：{e}")
    except RuntimeError as e:
        abort(502, description=f"生成四维属性失败：{_short(str(e), 160)}")
    return jsonify({**result, "costCny": round(client.spent_cny, 4)})


@app.post("/api/courses/<path:course_id>/knowledge")
def save_knowledge(course_id: str):
    """老师改过的知识点写进产物目录的 `知识点.json`（支持 `sections`、`problemMap`、`abilityTargets`）；`{reset: true}` 删掉它。"""
    directory = _course_dir_or_404(course_id)
    body = request.get_json(silent=True) or {}
    if body.get("reset"):
        return jsonify(knowledge.reset(directory))
    sections = body.get("sections")
    has_pm = "problemMap" in body
    has_ab = "abilityTargets" in body
    if sections is None and not has_pm and not has_ab:
        abort(400, description="缺少 sections")
    if sections is not None and not isinstance(sections, list):
        abort(400, description="sections 必须是列表")
    if sections is None:
        sections = knowledge.load(directory)["sections"]
    try:
        return jsonify(knowledge.save(
            directory,
            sections,
            problem_map=body.get("problemMap") if has_pm else None,
            ability_targets=body.get("abilityTargets") if has_ab else None,
        ))
    except OSError as e:
        abort(409, description=f"保存失败，文件可能正被占用：{_short(str(e), 100)}")


# ---------------------------------------------------------------- 教学配套（讨论话题 + 章节导学）

COMPANION_BUDGET_CNY: float | None = None


@app.get("/api/courses/<path:course_id>/companion")
def course_companion(course_id: str):
    """读取本章教学配套（讨论话题 + 章节导学）。"""
    from lectio import companion as comp

    directory = _course_dir_or_404(course_id)
    _, pages = _note_pages(directory)
    return jsonify({**comp.load(directory), "hasNotes": bool(pages)})


@app.post("/api/courses/<path:course_id>/companion")
def save_companion(course_id: str):
    """保存老师编辑后的讨论话题或章节导学。"""
    from lectio import companion as comp

    directory = _course_dir_or_404(course_id)
    body = request.get_json(silent=True) or {}
    if "topics" not in body and "guide" not in body:
        abort(400, description="缺少 topics 或 guide")
    try:
        saved = comp.save(
            directory,
            topics=body.get("topics") if "topics" in body else None,
            guide=body.get("guide") if "guide" in body else None,
        )
    except OSError as e:
        abort(409, description=f"保存失败，文件可能正被占用：{_short(str(e), 100)}")
    _, pages = _note_pages(directory)
    return jsonify({**saved, "hasNotes": bool(pages)})


@app.post("/api/courses/<path:course_id>/companion/topics/generate")
def generate_companion_topics(course_id: str):
    """调用模型生成本章讨论话题。"""
    from lectio import companion as comp
    from lectio.llm import BudgetExceeded

    directory = _course_dir_or_404(course_id)
    title, pages = _note_pages(directory)
    if not pages:
        abort(409, description="这一章还没有讲义")
    body = request.get_json(silent=True) or {}
    count = int(body.get("count") or 3)
    replace = bool(body.get("replace"))
    client, resolved = _task_client(title, COMPANION_BUDGET_CNY, "companion")
    if client is None:
        abort(409, description="尚未配置模型服务商")
    try:
        res = comp.generate_topics(
            client, resolved.text_model, directory, title, pages, count=count, replace=replace,
        )
    except BudgetExceeded as e:
        abort(409, description=f"超出预算：{e}")
    except RuntimeError as e:
        abort(502, description=f"生成讨论话题失败：{_short(str(e), 160)}")
    return jsonify({**res["companion"], "hasNotes": True, "added": res["added"], "costCny": round(client.spent_cny, 4)})


@app.post("/api/courses/<path:course_id>/companion/guide/generate")
def generate_companion_guide(course_id: str):
    """调用模型生成本章章节导学。"""
    from lectio import companion as comp
    from lectio.llm import BudgetExceeded

    directory = _course_dir_or_404(course_id)
    title, pages = _note_pages(directory)
    if not pages:
        abort(409, description="这一章还没有讲义")
    client, resolved = _task_client(title, COMPANION_BUDGET_CNY, "companion")
    if client is None:
        abort(409, description="尚未配置模型服务商")
    try:
        res = comp.generate_guide(client, resolved.text_model, directory, title, pages)
    except BudgetExceeded as e:
        abort(409, description=f"超出预算：{e}")
    except RuntimeError as e:
        abort(502, description=f"生成章节导学失败：{_short(str(e), 160)}")
    return jsonify({**res["companion"], "hasNotes": True, "costCny": round(client.spent_cny, 4)})


@app.get("/api/courses/<path:course_id>/companion/export")
def export_companion(course_id: str):
    """导出讨论话题或章节导学（?kind=topics|guide&format=docx|md|html&scope=chapter|course）。"""
    import io as _io
    from lectio import companion as comp

    kind = str(request.args.get("kind") or "guide").strip().lower()
    fmt = str(request.args.get("format") or "docx").strip().lower()
    scope = str(request.args.get("scope") or "chapter").strip().lower()
    if kind not in ("topics", "guide"):
        abort(400, description="kind 只能是 topics / guide")
    if fmt not in ("docx", "md", "html"):
        abort(400, description="format 只能是 docx / md / html")
    if kind == "topics" and fmt == "html":
        abort(400, description="讨论话题支持导出 docx / md")
    if scope not in ("chapter", "course"):
        abort(400, description="scope 只能是 chapter / course")

    directory = _course_dir_or_404(course_id)
    root_title, chapter_dirs = _course_scope_dirs(course_id, directory, scope)
    chapters = [(cid, comp.load(cdir)) for cid, cdir in chapter_dirs]

    try:
        if kind == "topics":
            if fmt == "docx":
                data = comp.export_topics_docx(root_title, chapters)
                mime = knowledge.DOCX_MIME
            else:
                data = comp.export_topics_md(chapters).encode("utf-8")
                mime = "text/markdown; charset=utf-8"
            label = "讨论话题"
        else:
            if fmt == "docx":
                data = comp.export_guide_docx(root_title, chapters)
                mime = knowledge.DOCX_MIME
            elif fmt == "html":
                data = comp.export_guide_html(chapters).encode("utf-8")
                mime = "text/html; charset=utf-8"
            else:
                data = comp.export_guide_md(chapters).encode("utf-8")
                mime = "text/markdown; charset=utf-8"
            label = "章节导学"
    except ValueError as e:
        abort(409, description=str(e))

    safe = re.sub(r'[\\/:*?"<>|]+', "_", root_title).strip() or "课程"
    response = send_file(_io.BytesIO(data), mimetype=mime)
    return _as_download(response, f"{safe}-{label}.{fmt}", f"companion-{kind}.{fmt}")


# ---------------------------------------------------------------- 课程清单（一门课程装几章课件）
# 这一节里「课程」是大课程，「章」是一个 PPT（也就是上面接口里的 course_id）。见 catalog.py。


def _chapter_ids() -> set[str]:
    """现有的章：生成过的（产物目录）加上导入了还没生成的（`data/imported/` 里的 PPT）。"""
    ids = {d.name for d in _course_dirs()}
    if IMPORT_DIR.is_dir():
        ids |= {p.stem for p in IMPORT_DIR.iterdir() if p.is_file() and p.suffix.lower() in SLIDE_EXTS}
    return ids


def _catalog_payload():
    return jsonify(catalog.listing(_chapter_ids()))


def _catalog_course_or_404(course_id: str) -> None:
    if not any(c["id"] == course_id for c in catalog.listing(())["courses"]):
        abort(404, description="没有这门课程")


@app.get("/api/catalog")
def catalog_list():
    return _catalog_payload()


@app.post("/api/catalog/courses")
def catalog_create():
    body = request.get_json(silent=True) or {}
    chapters = [str(c) for c in body.get("chapters") or [] if str(c) in _chapter_ids()]
    try:
        course = catalog.create(body.get("name"), chapters)
    except ValueError as e:
        abort(400, description=str(e))
    return jsonify({"course": course, **catalog.listing(_chapter_ids())}), 201


@app.post("/api/catalog/courses/<course_id>")
def catalog_rename(course_id: str):
    body = request.get_json(silent=True) or {}
    try:
        catalog.rename(course_id, body.get("name"))
    except KeyError:
        abort(404, description="没有这门课程")
    except ValueError as e:
        abort(400, description=str(e))
    return _catalog_payload()


@app.post("/api/catalog/courses/<course_id>/delete")
def catalog_delete(course_id: str):
    """只删课程这个分组，里面的章回到「未归类」，讲义、音频、视频都不动。"""
    try:
        catalog.remove(course_id)
    except KeyError:
        abort(404, description="没有这门课程")
    return _catalog_payload()


@app.post("/api/catalog/assign")
def catalog_assign():
    """`{"chapters": [...], "courseId": "…"}` 把章移进某门课；courseId 为空 = 移到未归类。"""
    body = request.get_json(silent=True) or {}
    known = _chapter_ids()
    chapters = [str(c) for c in body.get("chapters") or []]
    missing = [c for c in chapters if c not in known]
    if not chapters or missing:
        abort(404, description=f"没有这一章：{missing[0]}" if missing else "没有要移动的章")
    target = str(body.get("courseId") or "") or None
    if target:
        _catalog_course_or_404(target)
    catalog.assign(chapters, target)
    return _catalog_payload()


def _file_into_catalog(
    chapters: list[str], course_id: str, new_course: str, *, prepared: bool = False
) -> dict[str, Any] | None:
    """导入完把章放进课程：指定了课程就放进去，给了新课程名就新建一门。都没给就不动（未归类）。"""
    if not chapters:
        return None
    if not prepared:
        chapters = _prepare_catalog_chapters(chapters, course_id, new_course)
    if course_id:
        try:
            catalog.assign(chapters, course_id)
            return next((c for c in catalog.listing(()).get("courses", []) if c["id"] == course_id), None)
        except KeyError:
            pass                                    # 课程刚被删了：退回新建或未归类
    if new_course:
        try:
            return catalog.create(new_course, chapters)
        except ValueError:
            return None
    return None


@app.get("/api/jobs/kinds")
def job_kinds():
    """可发起的任务类型（界面按这个渲染按钮，别写死在两处）。"""
    sources_map = _job_sources()
    return jsonify(
        {
            "kinds": [
                {"id": key, **value} for key, value in KINDS.items()
            ],
            "sources": {d.name: _run_source(d.name, sources_map) for d in _course_dirs()},
        }
    )


@app.get("/api/jobs")
def jobs_list():
    return jsonify({
        "jobs": runner.list(limit=100),
        "pendingRenders": _pending_renders(),
        "pendingRenderCourses": _pending_render_courses(),
    })


@app.post("/api/jobs/stop-all")
def jobs_stop_all():
    """一键停止全部运行中与排队中的任务，同时清空尚未开始的后台自动渲染队列。"""
    with _render_lock:
        _render_pending.clear()
    stopped = runner.stop_all(reason="manual")
    return jsonify({
        "ok": True,
        "stopped": len(stopped),
        "jobs": runner.list(limit=100),
    })


@app.post("/api/jobs/clear")
def jobs_clear_finished():
    """清理已结束的历史任务记录（保留进行中与排队中任务）。"""
    cleared = runner.clear_finished()
    return jsonify({
        "ok": True,
        "cleared": cleared,
        "jobs": runner.list(limit=100),
    })


@app.post("/api/jobs/<job_id>/retry")
def job_retry(job_id: str):
    """按原任务参数重试失败或已停止的任务（默认断点续传复用已完成页）。"""
    try:
        job = runner.retry(job_id)
    except KeyError:
        abort(404, description=f"没有这个任务：{job_id}")
    except ValueError as exc:
        abort(400, description=str(exc))
    return jsonify(job.as_dict()), 202


@app.get("/api/jobs/<job_id>")
def job_detail(job_id: str):
    job = runner.get(job_id)
    if not job:
        abort(404, description=f"没有这个任务：{job_id}")
    return jsonify({**job.as_dict(), "log": runner.tail_log(job_id, 40)})


@app.post("/api/jobs")
def jobs_start():
    """发起一个真实任务（跑 CLI 子进程）。

    请求体：`{kind, courseId?, ppt?, chapter?, qualityCheck?, budgetCny?, pages?, regenPages?}`。
    参数只走白名单（见 `jobs.build_argv`），不接受任意命令。
    只重做某一页的讲义与讲稿：`kind: "notes"` 加 `pages` 和 `regenPages`（都写这一页的页码），
    开跑前这一页现有的讲义、讲稿会先存进历史版本。
    """
    body = request.get_json(silent=True) or {}
    kind = str(body.get("kind") or "")
    budget = body.get("budgetCny")
    if budget is not None:
        if isinstance(budget, bool):
            abort(400, description="budgetCny 要是数字")
        try:
            budget = float(budget)
        except (TypeError, ValueError):
            abort(400, description="budgetCny 要是数字")
        if not math.isfinite(budget) or budget <= 0 or budget > 10000:
            abort(400, description="budgetCny 要是 0 到 10000 之间的有限数字")

    # 同一门课同时只跑一个任务（加锁消除查忙与启动间的 TOCTOU 竞态）
    try:
        _, course_id = build_argv(kind, body)
    except ValueError as exc:
        abort(400, description=str(exc))
    with _COURSE_OP_LOCK:
        if course_id and kind in ("notes", "full"):
            _drop_pending_render(course_id)
        if course_id and _course_busy(course_id):
            if not (kind in ("notes", "full") and _preempt_render_job(course_id)):
                abort(409, description=_busy_reason(course_id))

        # 点名重做某几页：先把这几页现有的讲义、讲稿存进历史版本（流水线覆盖时不留旧版本）
        if kind in ("notes", "full") and body.get("regenPages"):
            _backup_before_regen(course_id, str(body.get("regenPages")))

        try:
            # 服务端已取消 API 预算硬限制（保留上方参数校验以兼容历史调用方）
            job = runner.start(kind, body, budget_cny=None)
        except ValueError as exc:
            abort(400, description=str(exc))
    return jsonify(job.as_dict()), 201


def _batch_chapter_ids(body: dict[str, Any]) -> tuple[str, list[str]]:
    """Resolve the chapters targeted by a course-level generation request.

    The job system still treats one PPT as one course id.  A catalog course is
    only a grouping, so batch generation expands that grouping into the
    chapter ids before creating the ordinary child jobs.  ``chapterIds`` is
    accepted as an explicit fallback for callers that already have a resolved
    selection, while normal UI calls use ``groupId``.
    """
    group_id = str(body.get("groupId") or "").strip()
    explicit = body.get("chapterIds")
    if explicit is not None:
        if not isinstance(explicit, list):
            raise ValueError("chapterIds 要是列表")
        chapter_ids = [str(item).strip() for item in explicit if str(item).strip()]
        if not chapter_ids:
            raise ValueError("没有可生成的章节")
        known = _chapter_ids()
        missing = [item for item in chapter_ids if item not in known]
        if missing:
            raise ValueError(f"没有这一章：{missing[0]}")
        return group_id, list(dict.fromkeys(chapter_ids))

    if not group_id:
        raise ValueError("批量生成要指定课程")
    payload = catalog.listing(_chapter_ids())
    if group_id == "__unassigned":
        chapter_ids = list(payload.get("unassigned") or [])
    else:
        match = next((item for item in payload.get("courses") or [] if item.get("id") == group_id), None)
        if match is None:
            raise ValueError("没有这门课程")
        chapter_ids = list(match.get("chapters") or [])
    if not chapter_ids:
        raise ValueError("这门课程没有可生成的章节")
    return group_id, chapter_ids


def _batch_child_params(kind: str, body: dict[str, Any], chapter_id: str) -> dict[str, Any]:
    """Build one normal job payload from a batch request.

    For notes/full jobs the source is resolved per chapter.  This matters for
    a multi-file course and also avoids accidentally sending the first chapter
    source to every child.  A zip source receives the chapter number parsed
    from its title when the caller did not provide one.
    """
    child = {key: value for key, value in body.items() if key not in {"groupId", "chapterIds"}}
    child["kind"] = kind
    child["courseId"] = chapter_id
    if kind in PPT_KINDS:
        requested = str(child.get("ppt") or "").strip()
        # A manually entered single-file path belongs to the current chapter,
        # not every chapter in the group.  A zip is intentionally shared and
        # selected by chapter number.  Otherwise resolve each chapter's own
        # remembered/imported source.
        # Prefer a chapter's remembered/imported source. The UI may include
        # the legacy global data/ppt.zip as a fallback, but that archive must
        # not replace the individual files already assigned to this course.
        source = _run_source(chapter_id) or ""
        if not source and requested.lower().endswith(".zip"):
            source = requested
        if not source and requested and Path(requested).stem == chapter_id:
            source = requested
        if not source:
            raise ValueError(f"章节「{chapter_id}」没有找到源课件")
        child["ppt"] = source
        if source.lower().endswith(".zip") and child.get("chapter") is None:
            number = catalog.chapter_number(chapter_id)
            if number is None:
                raise ValueError(f"课件包章节「{chapter_id}」无法识别章号")
            child["chapter"] = number
    return child


@app.post("/api/jobs/batch")
def jobs_batch_start():
    """Start one ordinary child job for every chapter in a catalog course.

    The response contains the child jobs so the existing task list and
    polling UI can render progress without a second batch-specific store.
    Children keep their chapter ids and therefore keep all existing output,
    source mapping, and stop/retry behavior.
    """
    body = request.get_json(silent=True) or {}
    kind = str(body.get("kind") or "")
    if kind not in KINDS:
        abort(400, description=f"不认识的任务类型：{kind}")
    try:
        group_id, chapter_ids = _batch_chapter_ids(body)
        children = [_batch_child_params(kind, body, chapter_id) for chapter_id in chapter_ids]
        # Validate every child before starting any of them.  This keeps a bad
        # source or malformed parameter from producing a half-started batch.
        for child in children:
            build_argv(kind, child)
    except ValueError as exc:
        abort(400, description=str(exc))

    budget = body.get("budgetCny")
    if budget is not None:
        if isinstance(budget, bool):
            abort(400, description="budgetCny 要是数字")
        try:
            budget = float(budget)
        except (TypeError, ValueError):
            abort(400, description="budgetCny 要是数字")
        if not math.isfinite(budget) or budget <= 0 or budget > 10000:
            abort(400, description="budgetCny 要是 0 到 10000 之间的有限数字")

    with _COURSE_OP_LOCK:
        busy = None
        for chapter_id in chapter_ids:
            if not _course_busy(chapter_id):
                continue
            # 先确认没有非自动渲染的真实任务在跑，避免前面停了某章渲染、后面又因另一章冲突整批拒掉。
            running = _running_jobs(chapter_id)
            if kind in ("notes", "full") and running and all(j.get("kind") == "render" for j in running):
                continue
            busy = chapter_id
            break
        if busy:
            abort(409, description=_busy_reason(busy))
        jobs = []
        try:
            for child in children:
                chapter_id = str(child["courseId"])
                if kind in ("notes", "full"):
                    _drop_pending_render(chapter_id)
                    # A render queued for this chapter is an implementation
                    # detail of import.  Batch generation can safely replace
                    # it because the CLI will render as part of notes/full.
                    _preempt_render_job(chapter_id)
                if kind in ("notes", "full") and child.get("regenPages"):
                    _backup_before_regen(chapter_id, str(child.get("regenPages")))
                jobs.append(runner.start(kind, child, budget_cny=None))
        except ValueError as exc:
            # Validation above should make this unreachable, but return a
            # useful client error if a source disappears between validation
            # and launch.  Already-started children remain visible and can be
            # stopped individually from the task list.
            abort(400, description=str(exc))

    batch_id = f"batch-{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}"
    return jsonify(
        {
            "batchId": batch_id,
            "groupId": group_id,
            "kind": kind,
            "total": len(jobs),
            "jobs": [job.as_dict() for job in jobs],
        }
    ), 201


# ---------------------------------------------------------------- 设置：模型服务商
#
# Key 的规矩：**只进不出**。界面提交一次，这里加密入库；之后任何接口都只回尾号。


@app.get("/api/settings/providers")
def settings_providers():
    return jsonify(providers_mod.public_view())


@app.post("/api/settings/providers")
def settings_providers_save():
    """保存服务商的非机密信息（地址、模型、思考开关、谁管文本谁管读图）。不碰 Key。"""
    body = request.get_json(silent=True) or {}
    items = body.get("providers")
    if not isinstance(items, list) or not all(isinstance(i, dict) for i in items):
        abort(400, description="providers 要是列表")
    roles = body.get("roles")
    if roles is not None and not isinstance(roles, dict):
        abort(400, description="roles 要是对象")
    try:
        return jsonify(providers_mod.sync(items, roles))
    except ValueError as exc:
        abort(400, description=str(exc))


@app.post("/api/settings/providers/<provider_id>/key")
def settings_provider_key(provider_id: str):
    """存（或清掉）一家服务商的 Key。请求体 `{apiKey}`，空串 = 清掉。响应里没有 Key。"""
    body = request.get_json(silent=True) or {}
    api_key = body.get("apiKey")
    if not isinstance(api_key, str):
        abort(400, description="apiKey 要是字符串")
    if len(api_key) > 512:
        abort(400, description="apiKey 太长")
    try:
        return jsonify(providers_mod.set_key(provider_id, api_key))
    except KeyError:
        abort(404, description=f"没有这家服务商：{provider_id}（先保存服务商再填 Key）")
    except ValueError as exc:
        abort(400, description=str(exc))
    except secretbox.SecretStoreUnavailable as exc:
        abort(501, description=str(exc))


@app.post("/api/settings/providers/<provider_id>/test")
def settings_provider_test(provider_id: str):
    """用已存的 Key **真发一次**最小请求，告诉界面这家到底通不通。

    支持可选请求体 `{ "scope": "all" | "llm" | "text" | "vision" | "tts" }`，
    使「文本与视觉」和「语音合成」模块只测试各自负责的链路，互不干扰。
    """
    body = request.get_json(silent=True) or {}
    scope = str(body.get("scope") or "all").strip().lower()
    try:
        result = providers_mod.test(provider_id, scope=scope)
    except KeyError:
        abort(404, description=f"没有这家服务商：{provider_id}")
    except ValueError as exc:
        abort(400, description=str(exc))
    return jsonify(result)


@app.get("/api/settings/providers/<provider_id>/models")
def settings_provider_models(provider_id: str):
    """用已存的 Key 向服务商 `GET <baseUrl>/models` 拉取该 Key 下全部可用模型清单。"""
    try:
        result = providers_mod.list_models(provider_id)
    except KeyError:
        abort(404, description=f"没有这家服务商：{provider_id}")
    return jsonify(result)


@app.post("/api/jobs/<job_id>/stop")
def job_stop(job_id: str):
    job = runner.stop(job_id)
    if not job:
        abort(404, description=f"没有这个任务：{job_id}")
    return jsonify(job.as_dict())


@app.get("/api/courses/<path:course_id>/speech-rate")
def course_speech_rate(course_id: str):
    """用**真实音频**量这门课的实测口播语速（只读，不联网）。

    回答的是"预算里的 244 字/分钟到底准不准"：拿 `audio/*.mp3` 的真实时长
    与讲稿字数对账，并指出声明值是偏快还是偏慢。
    """
    directory = _course_dir_or_404(course_id)
    return jsonify(speech_rate.calibrate(directory).as_dict())


@app.get("/api/courses/<path:course_id>/pages/<int:index>/notes/history")
def notes_history(course_id: str, index: int):
    """这一页讲义的历史版本（每次写回都会先备份一份）。"""
    directory = _course_dir_or_404(course_id)
    return jsonify(
        {
            "courseId": course_id,
            "index": index,
            "current": _notes_path(directory, index).exists(),
            "revisions": [_describe_backup(p) for p in _backups(directory, index)],
        }
    )


@app.post("/api/courses/<path:course_id>/pages/<int:index>/notes")
def write_notes(course_id: str, index: int):
    """**唯一会写盘的接口**：把老师改过的讲义写回 `notes/page_NNN.md`。

    三条安全约定：
      1. 只写 `output/<课>/notes/page_NNN.md`，路径自己拼、不接受客户端给的路径；
      2. 先备份当前版本到 `.work/notes-backup/<课>/`，再**原子替换**（写 .tmp 后 os.replace），
         中途断电也不会留半个文件；
      3. 不碰 `report.json` / `pacing.json`——那两个是流水线产物，下次跑 CLI 会自己重算。
         接口把"这一改动会让什么失效"如实回给前端（staleDownstream）。

    请求体：`{"text": "…"}` 或 `{"restore": "page_009.20261108-101500.md"}`（从备份还原）。
    """
    directory = _course_dir_or_404(course_id)
    if _course_busy(directory.name):
        abort(409, description="这门课有任务正在运行，结束后再保存")

    body = request.get_json(silent=True) or {}
    restore = str(body.get("restore") or "").strip()
    target = _notes_path(directory, index)
    texts_dir = directory / "notes"
    texts_dir.mkdir(parents=True, exist_ok=True)

    # 还原：把备份内容当作新文本走同一条写回路径（所以也会先备份当前版本）
    if restore:
        backup = _backup_dir(directory) / Path(restore).name
        if not backup.name.startswith(f"page_{index:03d}.") or not backup.is_file():
            abort(404, description=f"没有这个备份：{restore}")
        text = backup.read_text(encoding="utf-8", errors="ignore")
        source = f"restore:{backup.name}"
    else:
        if "text" not in body:
            abort(400, description="请求体要带 text（或 restore）")
        text = str(body["text"])
        source = "edit"

    previous = target.read_text(encoding="utf-8", errors="ignore") if target.exists() else ""
    if previous == text:
        # 内容没变就不再产生一个备份（老师的"保存"常常是手滑）
        return jsonify({"ok": True, "unchanged": True, **_notes_stats(directory, index, text, previous, None)})

    backup_path = _backup_notes(directory, index, previous) if target.exists() else None
    _atomic_write(target, text)
    _apply_note_edit(directory, index, text)

    result = {"ok": True, "unchanged": False, "source": source,
              **_notes_stats(directory, index, text, previous, backup_path)}
    if body.get("syncScript"):
        result["scriptSync"] = _sync_script_from_notes(directory, index)
    return jsonify(result)


# ---------------------------------------------------------------- 删除课程

TRASH_DIR = "trash"


def _trash_target(name: str) -> Path:
    trash = paths.DEFAULT_WORK_DIR / TRASH_DIR
    trash.mkdir(parents=True, exist_ok=True)
    target = trash / f"{name}.{time.strftime('%Y%m%d-%H%M%S')}"
    suffix = 1
    while target.exists():
        target = trash / f"{name}.{time.strftime('%Y%m%d-%H%M%S')}-{suffix}"
        suffix += 1
    return target


def _run_source(course_id: str, sources_map: dict[str, str] | None = None) -> str | None:
    """这门课「重新生成」用哪份课件：起任务时记下的那份；没记（旧版本导入的课没有开跑就记的规则）
    就用 `data/imported/` 里和课程同名的那份。都没有返回 None，界面据此提示重新导入，不起注定失败的任务。"""
    if sources_map is not None:
        raw = sources_map.get(course_id)
        remembered = paths.relocated_str(raw) if raw else None
    else:
        remembered = known_source(course_id)
    if remembered:
        return remembered
    found = _imported_source(course_id, sources_map)
    return str(found) if found else None


def _imported_sources(course_id: str, sources_map: dict[str, str] | None = None) -> list[Path]:
    """返回这门课在 `data/imported/` 下对应的全部源课件文件（含同名 `.pptx`/`.ppt`/`.pdf` 伴生文件）。

    只认 `data/imported/` 里的文件——`data/ppt.zip` 这类原始课件包永远不碰。
    """
    root = IMPORT_DIR.resolve()
    candidates: list[Path] = []
    if sources_map is not None:
        raw = sources_map.get(course_id)
        source = paths.relocated_str(raw) if raw else None
    else:
        source = known_source(course_id)
    if source:
        path = Path(source)
        candidates.append(path if path.is_absolute() else paths.REPO_ROOT / path)
    candidates += [IMPORT_DIR / f"{course_id}{ext}" for ext in (".pptx", ".ppt", ".pdf")]
    # 兼容大小写后缀（如 .PPTX / .PDF）
    if IMPORT_DIR.is_dir():
        try:
            for item in IMPORT_DIR.iterdir():
                if item.is_file() and item.stem == course_id and item.suffix.lower() in (".pptx", ".ppt", ".pdf"):
                    candidates.append(item)
        except OSError:
            pass
    out: list[Path] = []
    seen: set[str] = set()
    for path in candidates:
        try:
            resolved = path.resolve()
            resolved.relative_to(root)
        except (OSError, ValueError):
            continue
        if resolved.is_file() and resolved.parent == root:
            key = os.path.normcase(str(resolved))
            if key not in seen:
                seen.add(key)
                out.append(resolved)
    return out


def _imported_source(course_id: str, sources_map: dict[str, str] | None = None) -> Path | None:
    """这门课是不是从「导入本地课件」来的；是的话返回 `data/imported/` 里那份主源文件。"""
    found = _imported_sources(course_id, sources_map)
    return found[0] if found else None


# ---------------------------------------------------------------- 生成参数（每门课记住）

#: 编辑器里「目标时长 / 单节上限 / 语速 / 费用上限 / 质量检查」的允许范围（与 jobs.build_argv 一致）
_RUN_SETTING_RANGES = {
    "targetMinutes": (1, 600),
    "sectionMinutes": (0.5, 120),
    "minKpMinutes": (0, 30),
    "speechRate": (60, 600),
    "budgetCny": (0.1, 50),
}


def _run_settings_key(course: str) -> str:
    return f"run_settings:{course}"


@app.get("/api/courses/<path:course_id>/run-settings")
def get_run_settings(course_id: str):
    """这门课上次在编辑器里填的生成参数；没填过返回空对象（界面就用产物里的值或默认值）。

    以前这几个数只在页面内存里：改完一刷新就回到默认，老师以为「不能保存」。
    """
    directory = _course_dir_or_404(course_id)
    saved = store.get_setting(_run_settings_key(directory.name), {}) or {}
    return jsonify(saved if isinstance(saved, dict) else {})


@app.post("/api/courses/<path:course_id>/run-settings")
def save_run_settings(course_id: str):
    """保存生成参数。只收白名单里的键，数字夹在允许范围内（越界直接 400，不悄悄改值）。"""
    directory = _course_dir_or_404(course_id)
    body = request.get_json(silent=True) or {}
    clean: dict[str, Any] = {}
    for key, (low, high) in _RUN_SETTING_RANGES.items():
        value = body.get(key)
        if value in (None, ""):
            continue
        if isinstance(value, bool):
            abort(400, description=f"{key} 要是数字")
        try:
            number = float(value)
        except (TypeError, ValueError):
            abort(400, description=f"{key} 要是数字")
        if not (low <= number <= high):
            abort(400, description=f"{key} 要在 {low:g}~{high:g} 之间")
        clean[key] = number
    if "minKpMinutes" in clean and "sectionMinutes" in clean and clean["minKpMinutes"] > clean["sectionMinutes"]:
        abort(400, description="单知识点下限不能大于单知识点上限")
    if "qualityCheck" in body:
        clean["qualityCheck"] = bool(body.get("qualityCheck"))
    if "titleBar" in body:
        clean["titleBar"] = bool(body.get("titleBar"))
    level = body.get("sectionLevel")
    if level not in (None, ""):
        if isinstance(level, bool) or level not in (2, 3, 4):
            abort(400, description="sectionLevel 只能是 2、3 或 4")
        clean["sectionLevel"] = level
    voice = str(body.get("voice") or "").strip()
    if voice:
        if not valid_voice(voice):
            abort(400, description=VOICE_ERROR)
        clean["voice"] = voice
    clean["savedAt"] = time.strftime("%Y-%m-%d %H:%M:%S")
    store.set_setting(_run_settings_key(directory.name), clean)
    return jsonify(clean)


# ---------------------------------------------------------------- 读音（合成音频前让老师确认）

#: 试听一次最多念多少字：只用来听一个词或一句话怎么读
PREVIEW_MAX_CHARS = 120


def _readings_payload(directory: Path) -> dict[str, Any]:
    """本章讲稿里容易读错的写法（英文缩写、数字带单位或符号），连同老师已经定下的读法。"""
    from lectio import tts as tts_mod
    from lectio.models import Slide

    report = _read_json(directory / "report.json") or {}
    fields = set(Slide.__dataclass_fields__)
    pages = []
    for raw in _pages_of(report):
        if raw.get("script") or raw.get("script_clean"):
            slide = Slide(**{k: v for k, v in raw.items() if k in fields})
            pages.append((slide.index, tts_mod.prepare_speech_text(slide.script_tts or slide.script_body)))
    table = tts_mod.load_course_readings(directory)
    items = tts_mod.scan_readings(pages)
    seen = {item["term"] for item in items}
    for item in items:
        item["reading"] = table.get(item["term"], "")
    # 老师自己加的词（讲稿里没扫到，比如多音字）也列出来
    extra = [{"term": t, "kind": "自定义", "pages": [p for p, text in pages if t in text],
              "count": sum(text.count(t) for _, text in pages), "reading": r}
             for t, r in table.items() if t not in seen]
    return {"courseId": directory.name, "items": items + extra}


@app.get("/api/courses/<path:course_id>/readings")
def get_readings(course_id: str):
    return jsonify(_readings_payload(_course_dir_or_404(course_id)))


@app.post("/api/courses/<path:course_id>/readings")
def save_readings(course_id: str):
    """保存本章读音表（`{items: [{term, reading}]}`，读法留空就是按原样读）。

    返回最新的列表，外加 `staleAudio`：已经有音频、读法变了要重新合成的页。
    """
    from lectio import tts as tts_mod

    directory = _course_dir_or_404(course_id)
    body = request.get_json(silent=True) or {}
    items = body.get("items")
    if not isinstance(items, list):
        abort(400, description="items 要是列表")
    table: dict[str, str] = {}
    for item in items:
        if not isinstance(item, dict):
            abort(400, description="items 里每一项要有 term 和 reading")
        term = str(item.get("term") or "").strip()[:40]
        reading = str(item.get("reading") or "").strip()[:80]
        if term and reading:
            table[term] = reading
    if _course_busy(directory.name):
        abort(409, description=_busy_reason(directory.name))
    tts_mod.save_course_readings(directory, table)
    payload = _readings_payload(directory)
    report = _read_json(directory / "report.json") or {}
    from lectio.models import Slide
    fields = set(Slide.__dataclass_fields__)
    stale = []
    for raw in _pages_of(report):
        index = int(raw.get("index") or 0)
        if (directory / "audio" / f"page_{index:03d}.mp3").exists():
            if not _audio_current(directory, Slide(**{k: v for k, v in raw.items() if k in fields})):
                stale.append(index)
    return jsonify({**payload, "staleAudio": stale})


@app.post("/api/tts/preview")
@app.post("/tts/preview")
def tts_preview():
    """试听音色或短句，返回 MP3（`audio/mpeg`）。

    调用 `tts.preview_voice(voice, text)`：`ValueError` 返回 `400`，其他合成异常返回 `502` JSON。
    """
    from lectio import tts as tts_mod

    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        body = {}
    voice = str(body.get("voice") or "").strip()
    raw_text = str(body.get("text") or "")
    if "text" in body and not raw_text.strip() and not voice:
        abort(400, description="没有要念的字")
    if not voice:
        ep = providers_mod.tts_endpoint()
        problem = providers_mod.tts_problem(ep, str(ep.get("engine") or "qwen"))
        if problem:
            abort(400, description=problem)
        eng = str(ep["engine"])
        voice = providers_mod.default_voice(eng) or tts_mod.ENGINE_DEFAULT_VOICE[eng]
    cleaned = tts_mod.apply_symbol_readings(raw_text).strip()
    if len(cleaned) > PREVIEW_MAX_CHARS:
        abort(400, description=f"试听最多 {PREVIEW_MAX_CHARS} 字")

    preview_fn = getattr(tts_mod, "preview_voice", None)
    if not callable(preview_fn):
        abort(501, description="当前版本未启用音色试听")
    try:
        audio = preview_fn(voice, raw_text)
    except HTTPException:
        raise
    except ValueError as e:
        abort(400, description=str(e) or "音色或试听文本无效")
    except Exception as e:                                  # 断网、语音服务抽风
        abort(502, description=f"试听失败：{_short(str(e), 120) or '语音服务没有返回'}")
    if not isinstance(audio, (bytes, bytearray)) or not audio:
        abort(502, description="试听服务返回了空音频")
    response = Response(bytes(audio), mimetype="audio/mpeg")
    response.headers["X-Lectio-TTS-Voice"] = voice
    response.headers["X-Lectio-TTS-Bytes"] = str(len(audio))
    response.headers["Cache-Control"] = "no-store"
    return response


@app.get("/api/voices/clones")
def voices_clones_list():
    """查询本地已登记的专属复刻音色；带 `?sync=1` 时从当前阿里云百炼空间拉取已有复刻音色并同步。"""
    from lectio import voice_clone

    sync = str(request.args.get("sync") or "").strip().lower() in ("1", "true", "yes")
    if not sync:
        return jsonify({"voices": voice_clone.list_local(), "providers": providers_mod.public_view()})
    try:
        return jsonify(voice_clone.sync_remote_voices())
    except ValueError as exc:
        abort(400, description=str(exc))
    except Exception as exc:
        abort(502, description=_short(str(exc), 180) or "同步云端音色失败")


_VOICE_SAMPLE_MIMES = {
    ".wav": "audio/wav",
    ".mp3": "audio/mpeg",
    ".m4a": "audio/mp4",
    ".aac": "audio/aac",
    ".ogg": "audio/ogg",
    ".opus": "audio/ogg",
    ".flac": "audio/flac",
    ".webm": "audio/webm",
    ".mp4": "video/mp4",
    ".mov": "video/quicktime",
}


@app.post("/api/voices/clones/local-sample")
def voices_clones_local_sample():
    """按本机绝对路径读取音频样本（桌面壳在「复刻我的声音」弹窗内拖入本地音频时使用）。

    仅接受回环白名单来源请求，严格限制音频扩展名白名单与单文件 20 MB 上限。
    """
    from lectio import voice_clone

    body = request.get_json(silent=True) or {}
    raw = str(body.get("path") or "").strip() if isinstance(body, dict) else ""
    source = Path(raw)
    if not raw or not source.is_absolute():
        abort(400, description="需要音频文件的完整路径")
    if not source.is_file():
        abort(404, description=f"找不到音频文件：{source.name or raw}")
    ext = source.suffix.lower()
    if ext not in voice_clone._ALLOWED_EXTS:
        abort(400, description="不支持的音频格式，请使用 WAV / MP3 / M4A / AAC / OGG / FLAC / WebM / MP4 音频文件")
    size_bytes = source.stat().st_size
    if size_bytes <= 0:
        abort(400, description="音频文件为空，请重新选择")
    if size_bytes > voice_clone.MAX_UPLOAD_BYTES:
        mb = voice_clone.MAX_UPLOAD_BYTES // (1024 * 1024)
        abort(413, description=f"音频文件过大（超过 {mb} MB），请截取 10～20 秒左右的清晰人声片段")
    try:
        raw_bytes = source.read_bytes()
    except OSError as exc:
        abort(409, description=f"读取音频失败，文件可能正被占用：{_short(str(exc), 100)}")
    mime = _VOICE_SAMPLE_MIMES.get(ext, "application/octet-stream")
    return Response(raw_bytes, mimetype=mime)


@app.post("/api/voices/clones")
def voices_clones_create():
    """上传录音或本地音频样本，调用阿里云百炼声音复刻创建专属音色（multipart: file, name?, setDefault?）。"""
    from lectio import voice_clone

    upload = request.files.get("file")
    if upload is None:
        abort(400, description="请先录音或上传参考音频文件")
    raw_bytes = upload.read(voice_clone.MAX_UPLOAD_BYTES + 1)
    if len(raw_bytes) > voice_clone.MAX_UPLOAD_BYTES:
        mb = voice_clone.MAX_UPLOAD_BYTES // (1024 * 1024)
        abort(413, description=f"音频文件过大（超过 {mb} MB），请上传 10～20 秒左右的清晰语音片段")
    name = str(request.form.get("name") or "").strip()
    raw_default = str(request.form.get("setDefault") or "").strip().lower()
    set_default = raw_default in ("1", "true", "yes")
    try:
        result = voice_clone.create_cloned_voice(
            raw_bytes,
            upload.filename or "recording.webm",
            name,
            set_default=set_default,
        )
    except ValueError as exc:
        abort(400, description=str(exc))
    except Exception as exc:
        abort(502, description=_short(str(exc), 200) or "声音复刻失败")
    return jsonify(result), 201


@app.post("/api/voices/clones/<path:voice_id>/rename")
def voices_clones_rename(voice_id: str):
    """重命名专属复刻音色的本地展示名称：`{"name": "张老师授课声"}`。"""
    from lectio import voice_clone

    body = request.get_json(silent=True) or {}
    name = body.get("name") if isinstance(body, dict) else None
    if not isinstance(name, str) or not name.strip():
        abort(400, description="请填写新的音色名称")
    try:
        return jsonify(voice_clone.rename_cloned_voice(voice_id, name))
    except KeyError:
        abort(404, description="未找到该复刻音色")
    except ValueError as exc:
        abort(400, description=str(exc))


@app.post("/api/voices/clones/<path:voice_id>/delete")
def voices_clones_delete(voice_id: str):
    """删除专属复刻音色（同步删除百炼云端记录与本地登记；若为默认音色则自动回退内置默认）。"""
    from lectio import voice_clone

    try:
        return jsonify(voice_clone.delete_cloned_voice(voice_id))
    except KeyError:
        abort(404, description="未找到该复刻音色")
    except ValueError as exc:
        abort(400, description=str(exc))
    except Exception as exc:
        abort(502, description=_short(str(exc), 180) or "删除云端音色失败")


#: 删课时一起移走的导入源文件放在回收目录的这个子目录里
IMPORTED_SOURCE_DIR = "导入的课件"


def _path_key(path: Path) -> str:
    """用于比较源文件引用的规范化路径。"""
    try:
        return os.path.normcase(str(path.resolve()))
    except OSError:
        return os.path.normcase(str(path))


def _delete_chapter_artifacts(
    chapter_id: str, *, protected_sources: set[str] | None = None
) -> dict[str, Any]:
    """把一个章节的产物和独占源文件移入同一个回收目录。"""
    import shutil

    directory = paths.DEFAULT_OUT_DIR / chapter_id
    sources = _imported_sources(chapter_id)
    target = _trash_target(chapter_id)
    moved_output = False
    if directory.is_dir():
        shutil.move(str(directory), str(target))
        moved_output = True
    elif directory.exists():
        raise OSError(f"产物路径不是目录：{directory}")

    protected = protected_sources or set()
    removed_sources: list[str] = []
    if sources:
        target.mkdir(parents=True, exist_ok=True)
        import_dir = target / IMPORTED_SOURCE_DIR
        import_dir.mkdir(parents=True, exist_ok=True)
        for source in sources:
            if _path_key(source) in protected:
                continue
            try:
                shutil.move(str(source), str(import_dir / source.name))
                removed_sources.append(source.name)
            except OSError:
                # 产物已经进入回收站，保留源文件比造成数据丢失更安全。
                pass

    forget_source(chapter_id)
    catalog.forget_chapter(chapter_id)
    try:
        store.set_setting(_run_settings_key(chapter_id), {})
    except Exception:
        pass
    return {
        "id": chapter_id,
        "movedTo": str(target),
        "movedOutput": moved_output,
        "removedSource": removed_sources[0] if removed_sources else None,
        "removedSources": removed_sources,
        "protectedSources": [source.name for source in sources if _path_key(source) in protected],
    }


def _protected_sources_for(exclude_chapters: set[str]) -> set[str]:
    """收集未被本次删除的其它章节仍在引用的导入源文件路径，避免误删共享源文件。"""
    protected: set[str] = set()
    for other_id in _chapter_ids() - exclude_chapters:
        for source in _imported_sources(other_id):
            protected.add(_path_key(source))
    return protected


@app.post("/api/courses/<path:course_id>/delete")
def delete_course(course_id: str):
    """把一章移进 `.work/trash/`，并连同独占的导入源文件一起移走。"""
    directory = _course_dir_or_404(course_id)
    if _course_busy(directory.name):
        running = _running_jobs(directory.name)
        if not (running and all(j.get("kind") == "render" for j in running) and _preempt_render_job(directory.name)):
            abort(409, description="这门课有任务正在运行，结束后再删除")
    _drop_pending_render(directory.name)
    protected_sources = _protected_sources_for({directory.name})
    try:
        result = _delete_chapter_artifacts(directory.name, protected_sources=protected_sources)
    except OSError as exc:
        abort(409, description=f"删除失败，文件可能正被占用：{_short(str(exc), 100)}")
    return jsonify({"ok": True, **result})


@app.post("/api/catalog/courses/<course_id>/delete-cascade")
def catalog_delete_cascade(course_id: str):
    """删除课程分组以及其中全部章节和产物，文件进入回收目录。"""
    listing = catalog.listing(_chapter_ids())
    course = next((item for item in listing.get("courses", []) if item.get("id") == course_id), None)
    if course is None:
        abort(404, description="没有这门课程")
    chapter_ids = [str(chapter_id) for chapter_id in course.get("chapters") or []]
    # 先整体检查是否有非自动渲染任务在运行，避免停了某章渲染又因另一章阻塞而失败。
    for chapter_id in chapter_ids:
        if not _course_busy(chapter_id):
            continue
        running = _running_jobs(chapter_id)
        if running and all(j.get("kind") == "render" for j in running):
            continue
        abort(409, description=f"章节「{chapter_id}」有任务正在运行，结束后再删除")

    for chapter_id in chapter_ids:
        _preempt_render_job(chapter_id)

    # 同一个源文件可能被旧版本的源映射重复引用。只有没有被课程外章节
    # 引用的文件才会随本次级联删除移走。
    protected_sources = _protected_sources_for(set(chapter_ids))

    deleted: list[dict[str, Any]] = []
    failures: list[dict[str, str]] = []
    for chapter_id in chapter_ids:
        _drop_pending_render(chapter_id)
        try:
            deleted.append(_delete_chapter_artifacts(chapter_id, protected_sources=protected_sources))
        except OSError as exc:
            failures.append({"id": chapter_id, "reason": _short(str(exc), 160)})

    if failures:
        return jsonify({
            "ok": False,
            "courseId": course_id,
            "deleted": deleted,
            "failed": failures,
            "catalog": catalog.listing(_chapter_ids()),
        }), 409

    catalog.remove(course_id)
    # 同步将课程关联的试卷文件移入回收目录，避免删除课程后残留孤儿试卷数据。
    try:
        from lectio import exams as exams_mod

        exam_file = exams_mod.course_exam_file(course_id)
        if exam_file.is_file():
            import shutil

            trash_exams = _trash_target(f"{course_id}-exams")
            trash_exams.mkdir(parents=True, exist_ok=True)
            shutil.move(str(exam_file), str(trash_exams / exam_file.name))
    except OSError:
        pass
    return jsonify({
        "ok": True,
        "courseId": course_id,
        "deleted": deleted,
        "failed": [],
        "catalog": catalog.listing(_chapter_ids()),
    })


@app.post("/api/imported/delete")
def delete_imported():
    """移除一份「已导入、还没生成」的课件（移进 `.work/trash/`，不是直接删）。"""
    import shutil

    body = request.get_json(silent=True) or {}
    name = Path(str(body.get("name") or "")).name      # 只认文件名，不认路径
    source = (IMPORT_DIR / name) if name else None
    if source is None or not source.is_file() or source.resolve().parent != IMPORT_DIR.resolve():
        abort(404, description="没有这份导入的课件")
    if _course_busy(source.stem):
        abort(409, description="这份课件有任务正在运行，结束后再移除")
    target = _trash_target(source.stem)
    target.mkdir(parents=True)
    # 同一章节同时导入了同名 `.pptx` 与 `.pdf` 时，前端按章名去重展示为 1 项；移除时一并移走同名伴生文件，避免删完又冒出来
    siblings = [source]
    seen_paths = {os.path.normcase(str(source.resolve()))}
    for sib in _imported_sources(source.stem):
        key = os.path.normcase(str(sib.resolve()))
        if key not in seen_paths:
            seen_paths.add(key)
            siblings.append(sib)
    removed_names: list[str] = []
    try:
        shutil.move(str(source), str(target / source.name))
        removed_names.append(source.name)
    except OSError as e:
        abort(409, description=f"移除失败，文件可能正被占用：{_short(str(e), 100)}")
    for sib in siblings[1:]:
        try:
            shutil.move(str(sib), str(target / sib.name))
            removed_names.append(sib.name)
        except OSError:
            pass
    # 同名的课已经不在了（比如删课时还没有「源文件一起移走」这一步）：旧记录也一起清掉
    if known_source(source.stem) and not (paths.DEFAULT_OUT_DIR / source.stem).exists():
        forget_source(source.stem)
    if source.stem not in _chapter_ids():
        catalog.forget_chapter(source.stem)
    return jsonify({"ok": True, "name": name, "removedNames": removed_names, "movedTo": str(target)})


@app.post("/api/imported/render")
def imported_render():
    """把导入的课件排队渲染成图片：渲完课件页就有幻灯片画面，不用先生成讲义。

    请求体 `{"paths": ["…/data/imported/第1章.ppt", …]}`，只认 `data/imported/` 里的 `.ppt` / `.pptx`。
    一次只渲染一份（`_queue_renders`），每份是一个 `render` 任务，不调模型、不花钱。
    已经有画面的、正在跑任务的章跳过。没有可用的渲染引擎时不排队，回 `queued: 0` 和 `reason`。
    """
    body = request.get_json(silent=True) or {}
    raw = body.get("paths")
    if not isinstance(raw, list) or not raw:
        abort(400, description="要传 paths")
    root = IMPORT_DIR.resolve()
    files: list[Path] = []
    for item in raw[:200]:
        try:
            path = Path(str(item)).resolve()
        except (OSError, ValueError):
            continue
        if (path.parent == root and path.suffix.lower() in SLIDE_EXTS and path.is_file()
                and not _has_page_images(path.stem)):
            files.append(path)
    _, active, _ = _engines()
    if not active:
        from lectio import ppt as ppt_mod

        pdf_files = [p for p in files if p.suffix.lower() == ".pdf"]
        if pdf_files and ppt_mod.has_pypdfium2() and ppt_mod.has_pillow():
            return jsonify({"queued": _queue_renders(pdf_files), "reason": ""})
        return jsonify({"queued": 0, "reason": "没有可用的渲染引擎（PowerPoint / WPS / LibreOffice）"})
    return jsonify({"queued": _queue_renders(files), "reason": ""})


# ---------------------------------------------------------------- 导出

@app.get("/api/courses/<path:course_id>/export/<kind>")
def export_course(course_id: str, kind: str):
    """导出整门课的讲义或讲稿。`kind` = notes / script，`?format=docx|md`（默认 docx）。"""
    import io as _io
    from lectio import export as export_mod

    directory = _course_dir_or_404(course_id)
    fmt = str(request.args.get("format") or "docx").lower()
    try:
        name, data, mime = export_mod.export(directory, kind, fmt)
    except ValueError as e:
        abort(400, description=str(e))
    except LookupError as e:
        abort(404, description=str(e))
    response = send_file(_io.BytesIO(data), mimetype=mime)
    return _as_download(response, name, f"{kind}.{fmt}")


def _as_download(response: Response, name: str, fallback: str) -> Response:
    """设成附件下载。文件名给两份：UTF-8 的真名 + 纯 ASCII 的退路。

    Werkzeug 自动生成的 ASCII 退路是把中文全删掉，「样例-第1章渲染图 讲义.docx」
    会变成 `-1 .docx`。这里退路用有意义的英文名（notes.docx / video.mp4…），
    现代浏览器都认 `filename*`，看到的仍是中文名。
    """
    from urllib.parse import quote

    ascii_fallback = re.sub(r"[^A-Za-z0-9._-]+", "_", str(fallback or "")).strip("._")
    if not ascii_fallback or not ascii_fallback.isascii():
        suffix = Path(str(name or "")).suffix
        safe_suffix = suffix if suffix.isascii() and re.match(r"^\.[A-Za-z0-9]{1,8}$", suffix) else ""
        ascii_fallback = f"download{safe_suffix}"
    response.headers["Content-Disposition"] = (
        f"attachment; filename=\"{ascii_fallback}\"; filename*=UTF-8''{quote(name)}")
    return response


#: 成片之外的产物打包下载：kind → (子目录, 文件通配, 包名后缀, ASCII 退路名)
_BUNDLES = {
    "audio": ("audio", "page_*.mp3", "音频", "audio.zip"),
    "clips": ("clips", "clip_*.mp4", "分页视频", "clips.zip"),
}
#: 单个文件直接下载：kind → (相对路径, 文件名后缀, ASCII 退路名, MIME)
_SINGLE_FILES = {
    "video": ("video.mp4", "视频.mp4", "video.mp4", "video/mp4"),
    "srt": ("subtitle/all.srt", "字幕.srt", "subtitles.srt", "application/x-subrip"),
    "vtt": ("subtitle/all.vtt", "字幕.vtt", "subtitles.vtt", "text/vtt"),
}


#: 分段视频打包下载：kind → (切分模式, 包名后缀, ASCII 退路名)
_GROUPED_VIDEO_BUNDLES = {
    "videos-by-section": ("section", "按节视频", "videos-by-section.zip"),
    "videos-by-point": ("point", "按知识点视频", "videos-by-point.zip"),
}


@app.get("/api/courses/<path:course_id>/download/<kind>")
def download_media(course_id: str, kind: str):
    """下载音频、字幕、分页视频、整章视频，或按节 / 按知识点无损切分的视频包。

    - `video` / `srt` / `vtt`：直接发文件（整章视频 200 多 MB，走 send_file 的流式发送）；
    - `audio` / `clips` / `videos-by-section` / `videos-by-point`：打包成 zip（只存不压 `ZIP_STORED`），
      写入匿名临时文件再流式发送，发完删掉。
    """
    import tempfile

    directory = _course_dir_or_404(course_id)
    title = directory.name
    if kind in _SINGLE_FILES:
        rel, suffix, fallback, mime = _SINGLE_FILES[kind]
        target = directory / rel
        if not target.is_file():
            abort(404, description="这门课还没有这个文件")
        return _as_download(send_file(target, mimetype=mime, conditional=True), f"{title} {suffix}", fallback)

    if kind in _GROUPED_VIDEO_BUNDLES:
        from lectio import video as video_mod

        mode, label, fallback = _GROUPED_VIDEO_BUNDLES[kind]
        handle = tempfile.TemporaryFile()
        try:
            with tempfile.TemporaryDirectory(prefix="lectio_vsplit_") as tmp_dir:
                try:
                    video_mod.export_grouped_videos(directory, Path(tmp_dir), mode=mode)
                except ValueError as e:
                    abort(409, description=str(e))
                except LookupError as e:
                    abort(404, description=str(e))
                except RuntimeError as e:
                    abort(500, description=str(e))
                root_tmp = Path(tmp_dir)
                with zipfile.ZipFile(handle, "w", compression=zipfile.ZIP_STORED) as archive:
                    for item in sorted(root_tmp.rglob("*")):
                        if item.is_file():
                            rel = item.relative_to(root_tmp).as_posix()
                            archive.write(item, arcname=f"{title} {label}/{rel}")
            size = handle.tell()
            handle.seek(0)
            response = send_file(handle, mimetype="application/zip")
        except Exception:
            handle.close()
            raise
        response.headers["Content-Length"] = str(size)
        response.call_on_close(handle.close)
        return _as_download(response, f"{title} {label}.zip", fallback)

    if kind not in _BUNDLES:
        abort(400, description="kind 只能是 video / srt / vtt / audio / clips / videos-by-section / videos-by-point")

    folder, pattern, label, fallback = _BUNDLES[kind]
    files = sorted((directory / folder).glob(pattern))
    if not files:
        abort(404, description=f"这门课还没有{label}")
    # 匿名临时文件：Windows 上是「关闭即删除」，其他系统创建后就没有文件名——
    # 发完（或客户端中途断开）都不会在磁盘上留下几百 MB 的 zip。
    # （先写具名临时文件、发完再删的办法在 Windows 上删不掉：发送期间文件还开着。）
    handle = tempfile.TemporaryFile()
    try:
        with zipfile.ZipFile(handle, "w", compression=zipfile.ZIP_STORED) as archive:
            for file in files:
                archive.write(file, arcname=f"{title} {label}/{file.name}")
        size = handle.tell()
        handle.seek(0)
        response = send_file(handle, mimetype="application/zip")
    except Exception:
        handle.close()
        raise
    response.headers["Content-Length"] = str(size)
    response.call_on_close(handle.close)
    return _as_download(response, f"{title} {label}.zip", fallback)


@app.get("/api/courses/<path:course_id>/download/kp/<path:filename>")
def download_knowledge_video(course_id: str, filename: str):
    """下载单段知识点微课 MP4（显式返回 `Content-Disposition: attachment`，避免跨域 `<a download>` 被忽略导致浏览器直接全屏播放）。"""
    directory = _course_dir_or_404(course_id)
    videos_dir = (directory / "videos").resolve()
    target = (videos_dir / filename).resolve()
    try:
        target.relative_to(videos_dir)
    except ValueError:
        abort(403, description="路径越界")
    if not target.is_file():
        abort(404, description=f"微课视频不存在：{filename}")

    raw_name = str(request.args.get("name") or "").strip()
    safe_name = re.sub(r'[\\/:*?"<>|\r\n\t]+', "_", raw_name).strip(" .")
    if safe_name:
        download_name = safe_name if safe_name.lower().endswith(".mp4") else f"{safe_name}.mp4"
    else:
        download_name = f"{directory.name}-{target.name}"
    return _as_download(send_file(target, mimetype="video/mp4", conditional=True), download_name, "micro-video.mp4")


@app.get("/api/courses/<path:course_id>/export/videos.zip")
@app.get("/courses/<path:course_id>/export/videos.zip")
def export_knowledge_videos_zip(course_id: str):
    """打包下载已切分好的知识点微课短视频（`videos/kp_*.mp4`，`ZIP_STORED` 只存不压）。"""
    import tempfile

    directory = _course_dir_or_404(course_id)
    videos_dir = directory / "videos"
    valid_entries: list[tuple[dict[str, Any], Path]] = []
    for item in _knowledge_videos(directory):
        fname = Path(str(item.get("videoUrl") or "")).name
        if not (fname.startswith("kp_") and fname.endswith(".mp4")):
            continue
        target = videos_dir / fname
        if target.is_file():
            valid_entries.append((item, target))
    if not valid_entries:
        abort(409, description="尚未生成知识点微课视频")

    safe_course = re.sub(r'[\\/:*?"<>|\r\n\t]+', "_", directory.name).strip(" .") or "课程"
    handle = tempfile.TemporaryFile()
    try:
        with zipfile.ZipFile(handle, "w", compression=zipfile.ZIP_STORED) as archive:
            for i, (item, target) in enumerate(valid_entries, 1):
                idx = int(item.get("index") or i)
                sec_clean = re.sub(
                    r'[\\/:*?"<>|\r\n\t]+', "_", str(item.get("section") or "").strip()
                ).strip(" .")
                sec_part = f"{sec_clean}_" if sec_clean else ""
                safe_title = (
                    re.sub(r'[\\/:*?"<>|\r\n\t]+', "_", str(item.get("title") or "").strip())
                    .strip(" .")[:60]
                    .strip(" .")
                    or "未命名"
                )
                archive.write(target, arcname=f"{idx:02d}_{sec_part}{safe_title}.mp4")
        size = handle.tell()
        handle.seek(0)
        response = send_file(handle, mimetype="application/zip")
    except Exception:
        handle.close()
        raise
    response.headers["Content-Length"] = str(size)
    response.call_on_close(handle.close)
    return _as_download(response, f"{safe_course}-知识点微课视频包.zip", "knowledge-videos.zip")


# ---------------------------------------------------------------- 复核记录

@app.post("/api/courses/<path:course_id>/review")
def mark_review(course_id: str):
    """把一条待复核标成已复核（或撤销）。请求体：`{"id": "…", "resolved": true}`。

    记在产物目录的 `复核记录.json` 里，只存条目 id 和时间；
    讲义重新生成后内容变了，id 跟着变，那一条会重新出现在待复核里。
    """
    directory = _course_dir_or_404(course_id)
    body = request.get_json(silent=True) or {}
    flag_id = str(body.get("id") or "").strip()
    known = {f["id"] for f in _review_flags(directory)}
    if flag_id not in known:
        abort(404, description="没有这条待复核")
    done = {k: v for k, v in _resolved_ids(directory).items() if k in known}   # 顺手清掉已失效的
    if body.get("resolved", True):
        done[flag_id] = time.strftime("%Y-%m-%d %H:%M:%S")
    else:
        done.pop(flag_id, None)
    _atomic_write(directory / REVIEW_STATE_FILE,
                  json.dumps({"resolved": done}, ensure_ascii=False, indent=2))
    return jsonify({"ok": True, "open": len(_open_flags(directory)), "resolved": len(done)})


# ---------------------------------------------------------------- 讲稿写回

SCRIPT_BACKUP_DIR = "script-backup"


def _script_path(directory: Path, index: int) -> Path:
    """逐页讲稿的路径只由这里拼（`--tts-only` 读的就是这个文件）。"""
    return directory / "讲稿" / f"page_{int(index):03d}.md"


def _script_backup_dir(directory: Path) -> Path:
    return paths.DEFAULT_WORK_DIR / SCRIPT_BACKUP_DIR / directory.name


def _script_backups(directory: Path, index: int) -> list[Path]:
    folder = _script_backup_dir(directory)
    if not folder.is_dir():
        return []
    return sorted(folder.glob(f"page_{int(index):03d}.*.md"), reverse=True)


def _backup_script(directory: Path, index: int, previous: str) -> Path | None:
    if not previous:
        return None
    folder = _script_backup_dir(directory)
    folder.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    target = folder / f"page_{int(index):03d}.{stamp}.md"
    suffix = 1
    while target.exists():
        target = folder / f"page_{int(index):03d}.{stamp}-{suffix}.md"
        suffix += 1
    target.write_text(previous, encoding="utf-8")
    return target


def _backup_before_regen(course_id: str, spec: str) -> list[int]:
    """点名重做某几页（任务参数 `regenPages`）之前，把这几页现有的讲义和讲稿各存一份。返回存了的页码。

    流水线重写产物时不留旧版本，老师手改过的讲义、讲稿会被直接盖掉；存了以后编辑器的「历史版本」里能还原。
    页码写法已经过 `build_argv` 校验。课程目录不存在（这一章还没生成过）就没有东西可存。
    """
    spec = (spec or "").replace(" ", "")
    if not spec or not course_id:
        return []
    root = paths.DEFAULT_OUT_DIR.resolve()
    try:
        directory = (root / course_id).resolve()
    except (OSError, ValueError):
        return []
    if directory.parent != root or not directory.is_dir():
        return []
    saved: list[int] = []
    for index in sorted(parse_page_spec(spec)):
        kept = False
        for path_of, backup in ((_notes_path, _backup_notes), (_script_path, _backup_script)):
            target = path_of(directory, index)
            if target.is_file():
                kept = bool(backup(directory, index, target.read_text(encoding="utf-8", errors="ignore"))) or kept
        if kept:
            saved.append(index)
    return saved


def _cache_files_for(title: str) -> list[Path]:
    """这门课的逐页缓存（`.work/**/state.json`，按里面记的标题认）。

    讲稿改完必须同步进缓存：不然下一次续跑命中的还是旧讲稿，会把老师的改动盖掉。
    """
    root = paths.DEFAULT_WORK_DIR
    found = []
    for path in [*root.glob("*/state.json"), *root.glob("import/*/state.json")]:
        data = _read_json(path) or {}
        if data.get("title") == title:
            found.append(path)
    return found


def _course_busy(course_id: str) -> bool:
    return bool(_running_jobs(course_id))


def _busy_reason(course_id: str) -> str:
    """「这门课正在运行『合成音频』」——说清是哪个任务，老师才知道该等什么。只管这门课自己的任务。"""
    running = _running_jobs(course_id)
    first = running[0] if running else {}
    title = first.get("title") or "任务"
    if first.get("status") == "queued":
        return f"这门课的「{title}」正在排队中，请等待完成或先取消排队"
    return f"这门课正在运行「{title}」，结束后再试"


#: 作废的朗读稿存档（讲稿指纹 → 朗读稿），放在讲稿备份目录里。
#: 老师改了讲稿，这一页的朗读稿就不能再用；但老师常常又把讲稿还原回去——
#: 那时朗读稿也该跟着回来，否则「重新合成」念的是没改写算式的原稿，音频也对不上了。
SPEECH_ARCHIVE_FILE = "speech-archive.json"


def _speech_archive(directory: Path) -> dict[str, str]:
    data = _read_json(_script_backup_dir(directory) / SPEECH_ARCHIVE_FILE)
    return {str(k): str(v) for k, v in data.items() if v} if isinstance(data, dict) else {}


def _save_speech_archive(directory: Path, archive: dict[str, str]) -> None:
    folder = _script_backup_dir(directory)
    folder.mkdir(parents=True, exist_ok=True)
    _atomic_write(folder / SPEECH_ARCHIVE_FILE, json.dumps(archive, ensure_ascii=False, indent=1))


_STALE_AUDIO_CACHE: dict[str, tuple[tuple[Any, ...], int]] = {}
_STALE_AUDIO_LOCK = threading.Lock()


def _file_sig(path: Path) -> tuple[int, int] | None:
    try:
        st = path.stat()
        return (st.st_mtime_ns, st.st_size)
    except OSError:
        return None


def _stale_audio_pages(directory: Path, pages_raw: list[dict[str, Any]]) -> int:
    """统计有多少页讲稿已相对现有音频过期（音频存在时才统计；用于「重新生成视频」前提醒）。

    用单次 `os.scandir` 元数据指纹做内存缓存，并仅在默认口播指纹不匹配时才惰性加载全局读音表，
    避免多章大课在 `/api/courses` 启动时逐页重复开盘与正则替换导致响应超时。
    """
    audio_dir = directory / "audio"
    manifest_path = audio_dir / "manifest.json"
    manifest_sig = _file_sig(manifest_path)
    if manifest_sig is None or not pages_raw:
        return 0
    from lectio import tts as tts_mod
    from lectio.models import Slide

    script_dir = directory / "讲稿"
    mp3_names: set[str] = set()
    try:
        with os.scandir(audio_dir) as it:
            for entry in it:
                if entry.name.endswith(".mp3") and entry.is_file():
                    mp3_names.add(entry.name)
    except OSError:
        return 0

    script_meta: dict[str, tuple[int, int]] = {}
    try:
        if script_dir.is_dir():
            with os.scandir(script_dir) as it:
                for entry in it:
                    if entry.name.endswith(".md") and entry.is_file():
                        st = entry.stat()
                        script_meta[entry.name] = (st.st_mtime_ns, st.st_size)
    except OSError:
        pass

    readings_sig = _file_sig(directory / tts_mod.COURSE_READINGS_FILE)
    pron_sig = _file_sig(paths.ASSETS_DIR / tts_mod.PRONUNCIATION_FILE)
    pages_sig = hash(
        tuple(
            (
                int(r.get("index") or 0),
                str(r.get("script") or ""),
                str(r.get("script_tts") or ""),
            )
            for r in pages_raw
            if isinstance(r, dict)
        )
    )
    cache_key = str(directory)
    fingerprint = (
        manifest_sig,
        readings_sig,
        pron_sig,
        len(mp3_names),
        tuple(sorted(mp3_names)),
        tuple(sorted(script_meta.items())),
        pages_sig,
    )
    with _STALE_AUDIO_LOCK:
        cached = _STALE_AUDIO_CACHE.get(cache_key)
        if cached is not None and cached[0] == fingerprint:
            return cached[1]

    items = tts_mod._load_manifest(manifest_path)
    if not items:
        return 0
    fields = set(Slide.__dataclass_fields__)
    course_table = tts_mod.load_course_readings(directory)
    pron_table: dict[str, str] | None = None
    stale = 0
    for raw in pages_raw:
        if not isinstance(raw, dict):
            continue
        index = int(raw.get("index") or 0)
        if index <= 0:
            continue
        slide = Slide(**{k: v for k, v in raw.items() if k in fields})
        script_name = f"page_{index:03d}.md"
        if script_name in script_meta:
            on_disk = script_dir / script_name
            try:
                disk_body = on_disk.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                disk_body = slide.script_body
            if disk_body != slide.script_body:
                slide.script = disk_body
                slide.script_tts = ""
        text_default = tts_mod.speech_text(slide, course_table)
        if not text_default:
            continue
        mp3_name = f"page_{index:03d}.mp3"
        entry = items.get(str(index))
        entry_hash = entry.get("hash") if isinstance(entry, dict) else ""
        if mp3_name not in mp3_names or not entry_hash:
            stale += 1
            continue
        voice, rate = str(entry.get("voice") or ""), str(entry.get("rate") or "")
        if tts_mod.content_hash(text_default, voice, rate) == entry_hash:
            continue
        if pron_table is None:
            pron_table = tts_mod.load_pronunciation()
        if pron_table:
            text_pron = tts_mod.speech_text(slide, course_table, pron_table)
            if tts_mod.content_hash(text_pron, voice, rate) == entry_hash:
                continue
        stale += 1

    with _STALE_AUDIO_LOCK:
        if len(_STALE_AUDIO_CACHE) >= 256:
            _STALE_AUDIO_CACHE.clear()
        _STALE_AUDIO_CACHE[cache_key] = (fingerprint, stale)
    return stale


def _audio_current(directory: Path, slide: Any) -> bool:
    """这一页现有的音频是不是正好按现在的讲稿（或朗读稿）合成的。

    和合成音频用同一个内容指纹（见 `tts.run_tts`）：念的文字、音色、语速都一样才算。
    讲稿改了又还原回去时，指纹对得上，就不用再提示「音频需重新合成」。
    """
    from lectio import tts as tts_mod

    audio = directory / "audio"
    if not (audio / f"page_{int(slide.index):03d}.mp3").exists():
        return False
    entry = tts_mod._load_manifest(audio / "manifest.json").get(str(slide.index))
    if not isinstance(entry, dict) or not entry.get("hash"):
        return False
    course_table = tts_mod.load_course_readings(directory)     # 本章读音表总是生效
    candidates = [tts_mod.speech_text(slide, course_table)]
    table = tts_mod.load_pronunciation()            # 开过全局「读音表」时指纹是按替换后的文字算的
    if table:
        candidates.append(tts_mod.speech_text(slide, course_table, table))
    voice, rate = str(entry.get("voice") or ""), str(entry.get("rate") or "")
    return any(tts_mod.content_hash(t, voice, rate) == entry["hash"] for t in candidates)


def _apply_script_edit(directory: Path, index: int, text: str) -> dict[str, Any]:
    """把一页讲稿的改动落到所有读它的地方，并重算时长。

    一次保存要改这些东西，少一处界面和下游就会对不上：
      - `讲稿/page_NNN.md`、`讲稿.md`、`讲稿/TTS稿.md`（合成音频读前者）；
      - `report.json` 的这一页（界面读它），连同 `pacing`；
      - `pacing.json`、`时长表.md`（字数、预计时长、超预算标记）；
      - 逐页缓存 `state.json`（下次续跑读它）。
    朗读稿跟着旧讲稿走，这一页的作废（存进存档：改回那一版讲稿时再拿回来）；
    输出规则的旧标记也一并清掉。
    """
    from lectio import io as io_mod
    from lectio import pacing as pacing_mod
    from lectio.models import Slide

    report = _read_json(directory / "report.json") or {}
    pages = _pages_of(report)
    if not any(int(p.get("index") or 0) == index for p in pages):
        abort(404, description=f"没有第 {index} 页")

    fields = set(Slide.__dataclass_fields__)
    archive = _speech_archive(directory)
    archived = len(archive)
    slides = []
    for raw in pages:
        slide = Slide(**{k: v for k, v in raw.items() if k in fields})
        # 逐页文件是准的：有人直接改过文件的话，以文件为准
        on_disk = _script_path(directory, slide.index)
        if on_disk.exists():
            body = on_disk.read_text(encoding="utf-8", errors="ignore")
            if body != slide.script_body:
                slide.script, slide.script_clean = body, pacing_mod.strip_pause_marks(body)
                slide.script_tts, slide.script_tts_src = "", ""
        if slide.index == index:
            if slide.script_tts and slide.script_tts_src:
                archive[slide.script_tts_src] = slide.script_tts
            slide.script, slide.script_clean = text, pacing_mod.strip_pause_marks(text)
            # 改回了以前的某一版讲稿：那一版的朗读稿还在存档里，就接着用
            src = prompts_mod.fingerprint(text)
            slide.script_tts, slide.script_tts_src = (archive[src], src) if src in archive else ("", "")
            slide.compressed = slide.expanded = False
            for stage in ("stage4_scripts", "stage5_speech", "tts_normalize"):
                slide.contract_issues.pop(stage, None)
        slides.append(slide)

    from lectio.pipeline import audit_pacing

    pacing_mod.apply_page_kind_overrides(slides, directory)
    old = report.get("pacing") or _read_json(directory / "pacing.json") or {}
    sec_level = int(old.get("section_level") or pacing_mod.LEGACY_SECTION_LEVEL)
    audit = audit_pacing(
        slides,
        section_minutes=float(old.get("target_minutes_per_section") or pacing_mod.SECTION_TARGET_MINUTES),
        chars_per_min=float(old.get("chars_per_min") or pacing_mod.CHARS_PER_MIN),
        level=sec_level,
        chapter_minutes=float(old.get("chapter_minutes") or pacing_mod.CHAPTER_TARGET_MINUTES),
        knowledge_points=knowledge.load(directory) if sec_level == 4 else None,
    )
    title = str(report.get("title") or directory.name)
    io_mod.write_scripts(slides, title, directory, audit)
    if len(archive) != archived:
        _save_speech_archive(directory, archive)

    report["pages"] = [s.to_dict() for s in slides]
    report["pacing"] = audit.to_dict()
    _atomic_write(directory / "report.json", json.dumps(report, ensure_ascii=False, indent=2))

    edited = next(s for s in slides if s.index == index)
    for cache_path in _cache_files_for(title):
        state = _read_json(cache_path) or {}
        page = (state.get("pages") or {}).get(str(index))
        if isinstance(page, dict):
            page.update(script=edited.script, script_clean=edited.script_clean,
                        script_tts=edited.script_tts, script_tts_src=edited.script_tts_src,
                        compressed=False, expanded=False,
                        contract_issues=dict(edited.contract_issues))
            _atomic_write(cache_path, json.dumps(state, ensure_ascii=False, indent=2))

    pace = next((p for p in audit.to_dict().get("pages") or [] if int(p.get("page") or 0) == index), {})
    has_audio = (directory / "audio" / f"page_{index:03d}.mp3").exists()
    current = has_audio and _audio_current(directory, edited)
    return {
        "index": index,
        "chars": int(pace.get("chars") or 0),
        "budget": int(pace.get("budget") or 0),
        "pauses": int(pace.get("pauses") or 0),
        "seconds": round(float(pace.get("seconds") or 0), 1),
        "over": bool(pace.get("over")),
        "severe": bool(pace.get("severe")),
        "under": bool(pace.get("under")),
        "totalTime": audit.to_dict().get("total_time") or "",
        "hasAudio": has_audio,
        # 有音频但不是按现在这版讲稿合成的 → 要重新合成（讲稿改了又还原回去时是 False）
        "audioStale": has_audio and not current,
        # 音频、字幕、视频是按旧讲稿做的（音频正好对得上时，字幕和片段也是按这版讲稿做的）
        "staleDownstream": [] if current else ["audio", "subtitles", "clips", "video"],
    }


def _apply_note_edit(directory: Path, index: int, text: str) -> None:
    """讲义改完，同步进 `report.json` 和逐页缓存。

    以前只写 `notes/page_NNN.md`：缓存里还是旧讲义，下一次续跑会把老师的改动盖掉，
    重新生成讲稿时用的也是旧讲义。
    """
    report = _read_json(directory / "report.json") or {}
    pages = _pages_of(report)
    hit = next((p for p in pages if int(p.get("index") or 0) == index), None)
    if hit is None:
        return
    hit["note_final"] = text
    for stage in ("stage1_notes", "stage3_coherence"):
        if isinstance(hit.get("contract_issues"), dict):
            hit["contract_issues"].pop(stage, None)
    _atomic_write(directory / "report.json", json.dumps(report, ensure_ascii=False, indent=2))

    for cache_path in _cache_files_for(str(report.get("title") or directory.name)):
        state = _read_json(cache_path) or {}
        page = (state.get("pages") or {}).get(str(index))
        if isinstance(page, dict):
            page["note_final"] = text
            _atomic_write(cache_path, json.dumps(state, ensure_ascii=False, indent=2))


#: 已取消单页同步讲稿 API 预算限制
SYNC_BUDGET_CNY: float | None = None


def _sync_client(course: str):
    """按界面保存的服务商配置起一个客户端。没有 Key 时返回 (None, None)。"""
    from lectio.llm import LLMClient

    resolved = providers_mod.resolve()
    if not resolved.api_key:
        return None, None
    run_id = "edit-" + time.strftime("%Y%m%d-%H%M%S")
    client = LLMClient(resolved.api_key, resolved.base_url, thinking=resolved.thinking,
                       budget_cny=None,
                       recorder=lambda call: store.record_call(call, run_id=run_id, course=course))
    return client, resolved


def _sync_script_from_notes(directory: Path, index: int) -> dict[str, Any]:
    """讲义改了之后，按新讲义把**这一页**的讲稿重写一遍（一次模型调用，几秒钟）。

    只重写这一页：字数预算仍按整章算，前一页的结尾照常用来衔接。
    旧讲稿先备份，所以老师手改过的讲稿也能从历史版本找回来。
    任何一步不成都不影响讲义的保存，只是如实告诉界面讲稿没有同步、为什么。
    """
    from lectio import pacing as pacing_mod
    from lectio.config import RunConfig
    from lectio.llm import BudgetExceeded
    from lectio.models import Slide
    from lectio.pipeline import stage4_scripts

    def failed(reason: str) -> dict[str, Any]:
        return {"synced": False, "reason": reason}

    if _course_busy(directory.name):
        return failed(_busy_reason(directory.name) + "（讲义已保存；任务结束后勾着「同步更新讲稿」再保存一次即可）")
    report = _read_json(directory / "report.json") or {}
    pages = _pages_of(report)
    if not any(int(p.get("index") or 0) == index and (p.get("script") or "").strip() for p in pages):
        return failed("这一页还没有讲稿")
    client, resolved = _sync_client(str(report.get("title") or directory.name))
    if client is None:
        return failed("尚未配置模型服务商")

    fields = set(Slide.__dataclass_fields__)
    slides = [Slide(**{k: v for k, v in raw.items() if k in fields}) for raw in pages]
    source_text_mod.apply(slides, directory)
    pacing_mod.apply_page_kind_overrides(slides, directory)
    target = next(s for s in slides if s.index == index)
    old_script = target.script
    target.script, target.script_clean, target.error = "", "", ""

    old = report.get("pacing") or _read_json(directory / "pacing.json") or {}
    sec_level = int(old.get("section_level") or pacing_mod.LEGACY_SECTION_LEVEL)
    cfg = RunConfig(
        api_key=resolved.api_key, base_url=resolved.base_url, text_model=resolved.text_model,
        thinking=resolved.thinking, workers=1, only_pages={index},
        section_minutes=float(old.get("target_minutes_per_section") or pacing_mod.SECTION_TARGET_MINUTES),
        chapter_minutes=float(old.get("chapter_minutes") or pacing_mod.CHAPTER_TARGET_MINUTES),
        section_level=sec_level,
        speech_rate=float(old.get("chars_per_min") or pacing_mod.CHARS_PER_MIN),
        out_dir=directory,
        knowledge_points=knowledge.load(directory) if sec_level == 4 else None)
    try:
        stage4_scripts(slides, client, cfg, None, verbose=False)
    except BudgetExceeded:
        return failed("超出单次同步的费用上限")
    except Exception as e:                                  # 网络、限流等：讲义已保存，讲稿保持原样
        return failed(_short(str(e), 120) or "模型调用失败")
    if not target.script.strip():
        return failed(_short(target.error, 120) or "模型没有返回讲稿")

    path = _script_path(directory, index)
    previous = path.read_text(encoding="utf-8", errors="ignore") if path.exists() else old_script
    backup = _backup_script(directory, index, previous)
    stats = _apply_script_edit(directory, index, target.script.strip())
    return {"synced": True, "backup": backup.name if backup else None,
            "costCny": round(client.spent_cny, 4), **stats}


@app.get("/api/courses/<path:course_id>/pages/<int:index>/script/history")
def script_history(course_id: str, index: int):
    """这一页讲稿的历史版本（每次保存前都会备份一份）。"""
    directory = _course_dir_or_404(course_id)
    return jsonify({
        "courseId": course_id,
        "index": index,
        "current": _script_path(directory, index).exists(),
        "revisions": [_describe_backup(p) for p in _script_backups(directory, index)],
    })


@app.post("/api/courses/<path:course_id>/pages/<int:index>/script")
def write_script(course_id: str, index: int):
    """保存老师改过的讲稿。请求体：`{"text": "…"}` 或 `{"restore": "<备份文件名>"}`。

    这门课有任务在跑时不让改（任务结束时会整份重写产物，改动会丢）。
    """
    directory = _course_dir_or_404(course_id)
    if not (directory / "report.json").exists():
        abort(409, description="这门课还没有生成讲稿")
    if _course_busy(directory.name):
        abort(409, description="这门课有任务正在运行，结束后再保存")

    body = request.get_json(silent=True) or {}
    restore = str(body.get("restore") or "").strip()
    if restore:
        backup = _script_backup_dir(directory) / Path(restore).name
        if not backup.name.startswith(f"page_{index:03d}.") or not backup.is_file():
            abort(404, description=f"没有这个备份：{restore}")
        text = backup.read_text(encoding="utf-8", errors="ignore")
    else:
        if "text" not in body:
            abort(400, description="请求体要带 text（或 restore）")
        text = str(body["text"])
    text = text.replace("\r\n", "\n").strip()
    if not text:
        abort(400, description="讲稿不能为空")

    target = _script_path(directory, index)
    previous = target.read_text(encoding="utf-8", errors="ignore") if target.exists() else ""
    if previous.replace("\r\n", "\n").strip() == text:
        return jsonify({"ok": True, "unchanged": True, "index": index})

    backup_path = _backup_script(directory, index, previous)
    stats = _apply_script_edit(directory, index, text)
    return jsonify({"ok": True, "unchanged": False,
                    "backup": backup_path.name if backup_path else None, **stats})


# ---------------------------------------------------------------- 习题

#: 已取消习题生成与关联 API 预算限制
EXERCISE_BUDGET_CNY: float | None = None
EXERCISE_LINK_BUDGET_CNY: float | None = None


def _note_pages(directory: Path):
    """优先读取逐页口播讲稿；缺失页兜底读讲义，兼容老课程与单测。"""
    from lectio import export as export_mod

    title, script_pages = export_mod.collect(directory, "script")
    notes_title, note_pages = export_mod.collect(directory, "notes")
    by_idx = {p.index: p for p in note_pages}
    for p in script_pages:
        by_idx[p.index] = p
    merged = [by_idx[k] for k in sorted(by_idx)]
    return title or notes_title, merged


@app.post("/api/settings/task-thinking")
def settings_task_thinking():
    """出题的思考设置：`{"exercise": "inherit|off|auto|on"}`。"""
    body = request.get_json(silent=True) or {}
    if not isinstance(body, dict) or not body:
        abort(400, description="要传 exercise")
    try:
        return jsonify(providers_mod.set_task_thinking(body))
    except ValueError as exc:
        abort(400, description=str(exc))


@app.post("/api/settings/default-voice")
def settings_default_voice():
    """默认音色设置：`{"voice": "qwen:Maia"}`（按语音合成引擎分别保存）。"""
    body = request.get_json(silent=True) or {}
    voice = body.get("voice") if isinstance(body, dict) else None
    if not isinstance(voice, str) or not voice.strip():
        abort(400, description="要传 voice")
    try:
        return jsonify(providers_mod.set_default_voice(voice))
    except ValueError as exc:
        abort(400, description=str(exc))


@app.post("/api/settings/script-style")
def settings_script_style():
    """统一讲稿风格与自定义提示词：`{"preset": "natural|concise|conversational", "customPrompt": "..."}`。"""
    body = request.get_json(silent=True) or {}
    if not isinstance(body, dict):
        abort(400, description="参数格式不对")
    preset = body.get("preset", providers_mod.SCRIPT_STYLE_DEFAULT_PRESET)
    custom = body.get("customPrompt", "")
    if not isinstance(preset, str) or not isinstance(custom, str):
        abort(400, description="preset 与 customPrompt 要是字符串")
    try:
        return jsonify(providers_mod.set_script_style(preset, custom))
    except ValueError as exc:
        abort(400, description=str(exc))


@app.post("/api/settings/exercise-style")
def settings_exercise_style():
    """默认出题风格与自定义命题要求：`{"preset": "standard|practical|graduate|diagnostic", "customPrompt": "..."}`。"""
    body = request.get_json(silent=True) or {}
    if not isinstance(body, dict):
        abort(400, description="参数格式不对")
    preset = body.get("preset", providers_mod.EXERCISE_STYLE_DEFAULT_PRESET)
    custom = body.get("customPrompt", "")
    if not isinstance(preset, str) or not isinstance(custom, str):
        abort(400, description="preset 与 customPrompt 要是字符串")
    try:
        return jsonify(providers_mod.set_exercise_style(preset, custom))
    except ValueError as exc:
        abort(400, description=str(exc))


@app.post("/api/settings/batch-concurrency")
def settings_batch_concurrency():
    """批量生成并发章数：`{"concurrency": 1..4}`，保存后立即作用于排队中的任务。"""
    body = request.get_json(silent=True) or {}
    if not isinstance(body, dict):
        abort(400, description="参数格式不对")
    val = body.get("concurrency")
    if isinstance(val, bool) or not isinstance(val, int):
        abort(400, description="concurrency 要是 1～4 的整数")
    try:
        view = providers_mod.set_batch_concurrency(val)
    except ValueError as exc:
        abort(400, description=str(exc))
    runner.set_max_concurrent(val)
    return jsonify(view)


@app.post("/api/settings/setup-done")
def settings_setup_done():
    """记录当前数据目录已完成或跳过初始设置：`{"done": true}`。"""
    body = request.get_json(silent=True) or {}
    if not isinstance(body, dict):
        abort(400, description="参数格式不对")
    done = body.get("done", True)
    if not isinstance(done, bool):
        abort(400, description="done 要是布尔值")
    return jsonify(providers_mod.set_setup_done(done))


def _task_client(course: str, budget: float | None, prefix: str, provider_id: str = "", model: str = ""):
    """出题（prefix=exercise）或 AI 助手用的客户端，支持临时切换服务商/模型。"""
    from lectio.llm import LLMClient

    if (provider_id or "").strip() or (model or "").strip():
        resolved = providers_mod.resolve_override(provider_id, model)
    else:
        resolved = providers_mod.resolve()
    if not resolved.api_key:
        return None, None
    run_id = f"{prefix}-" + time.strftime("%Y%m%d-%H%M%S")
    thinking = providers_mod.task_thinking(prefix, resolved.thinking)
    # 取消服务端 API 预算硬拦截（budget 参数仅保留签名字面兼容）
    client = LLMClient(resolved.api_key, resolved.base_url, thinking=thinking, budget_cny=None,
                       recorder=lambda call: store.record_call(call, run_id=run_id, course=course))
    return client, resolved


def _resolve_assistant_client(course: str, budget: float | None, prefix: str, body: dict[str, Any]):
    """从请求体解析可选的 `providerId` / `model` / `thinking`，返回 `(client, resolved)`，异常时统一转 HTTP 400/409。"""
    pid = str(body.get("providerId") or "").strip() if isinstance(body, dict) else ""
    mdl = str(body.get("model") or "").strip() if isinstance(body, dict) else ""
    thinking = str(body.get("thinking") or "").strip().lower() if isinstance(body, dict) else ""
    try:
        client, resolved = _task_client(course, budget, prefix, provider_id=pid, model=mdl)
    except ValueError as exc:
        abort(400, description=str(exc))
    if client is None or resolved is None:
        abort(409, description="尚未配置模型服务商或 API Key")
    if thinking in ("on", "off"):
        client.thinking = thinking
    return client, resolved


def _exercise_payload(directory: Path) -> dict[str, Any]:
    from lectio import exercises as ex

    data = ex.load(directory)
    _, pages = _note_pages(directory)
    catalog = ex.point_catalog(knowledge.load(directory))
    return {"questions": ex.with_graph_points(data["questions"], catalog), "summary": data["summary"],
            "pages": [p.index for p in pages]}


@app.get("/api/courses/<path:course_id>/exercises")
def exercises_list(course_id: str):
    return jsonify(_exercise_payload(_course_dir_or_404(course_id)))


def _filter_knowledge_by_points(kdata: dict[str, Any], wanted_names: list[str], ex_mod: Any) -> tuple[dict[str, Any], set[int], list[str]]:
    """从 `knowledge.load()` 中筛选匹配指定名称列表的知识点及它们的并集页码。"""
    exact = {n.strip() for n in wanted_names if n.strip()}
    loose_keys = {ex_mod._loose_key(n) for n in exact if ex_mod._loose_key(n)}
    stem_keys = {ex_mod.stem_key(n) for n in exact if ex_mod.stem_key(n)}

    filtered_sections: list[dict[str, Any]] = []
    union_pages: set[int] = set()
    matched_titles: list[str] = []

    for sec in kdata.get("sections") or []:
        if not isinstance(sec, dict):
            continue
        sec_num = str(sec.get("number") or "").strip()
        kept_points: list[dict[str, Any]] = []
        for pt in sec.get("points") or []:
            if not isinstance(pt, dict):
                continue
            pt_title = str(pt.get("title") or "").strip()
            if not pt_title:
                continue
            prefixed = f"{sec_num} {pt_title}".strip() if sec_num else pt_title
            if (
                pt_title in exact
                or prefixed in exact
                or ex_mod._loose_key(pt_title) in loose_keys
                or ex_mod._loose_key(prefixed) in loose_keys
                or ex_mod.stem_key(pt_title) in stem_keys
            ):
                kept_points.append(pt)
                if pt_title not in matched_titles:
                    matched_titles.append(pt_title)
                for pg in pt.get("pages") or []:
                    try:
                        pg_no = int(pg)
                    except (TypeError, ValueError):
                        continue
                    if pg_no > 0:
                        union_pages.add(pg_no)
        if kept_points:
            sec_pages = sorted({p for pt in kept_points for p in (pt.get("pages") or []) if int(p) > 0})
            filtered_sections.append({**sec, "pages": sec_pages, "points": kept_points})

    source = kdata.get("source")
    filtered = {
        **kdata,
        "source": source if source and source != "auto" else "model",
        "sections": filtered_sections,
    }
    return filtered, union_pages, matched_titles


def _parse_quota_int(val: Any) -> int:
    """将题量字段解析为严格整数（空值视为 0，布尔值/小数/非法字符抛 ValueError）。"""
    if val is None or val == "":
        return 0
    if isinstance(val, bool):
        raise ValueError("not int")
    if isinstance(val, int):
        return val
    if isinstance(val, str):
        s = val.strip()
        if not s:
            return 0
        if re.fullmatch(r"[+-]?\d+", s):
            return int(s)
    raise ValueError("not int")


def _prepare_exercises_generate(course_id: str, body: dict[str, Any]):
    """校验出题请求并返回可执行的 `(execute_fn, meta)`，供同步 JSON 与 SSE 流式进度接口共用。"""
    from types import SimpleNamespace
    from lectio import exercises as ex

    directory = _course_dir_or_404(course_id)
    title, pages = _note_pages(directory)
    if not pages:
        abort(409, description="这门课还没有讲义")

    req_preset = body.get("stylePreset") if "stylePreset" in body else None
    req_custom = body.get("customPrompt") if "customPrompt" in body else None
    if req_preset is not None and not isinstance(req_preset, str):
        abort(400, description="stylePreset 要是字符串")
    if req_custom is not None and not isinstance(req_custom, str):
        abort(400, description="customPrompt 要是字符串")
    try:
        effective_custom_prompt = providers_mod.exercise_style_block(
            preset=req_preset,
            custom_prompt=req_custom,
        )
    except ValueError as exc:
        abort(400, description=str(exc))

    raw_difficulty = body.get("difficulty")
    if raw_difficulty is not None and str(raw_difficulty).strip():
        norm_diff = ex._xuexitong_difficulty(raw_difficulty)
        if not norm_diff:
            abort(400, description="difficulty 仅支持 易 / 中 / 难")
        diff_note = f'【目标难易度】本次生成题目整体以「{norm_diff}」难度为主，并在每题 JSON 的 difficulty 字段如实标注 "易"、"中" 或 "难"。'
        effective_custom_prompt = (
            f"{effective_custom_prompt}\n\n{diff_note}" if effective_custom_prompt else diff_note
        )

    raw_mentions = body.get("mentions")
    if raw_mentions is not None:
        if not isinstance(raw_mentions, list):
            abort(400, description="mentions 要是列表")
        if raw_mentions:
            from lectio import assistant as assistant_mod

            _, chapter_dirs = _assistant_chapter_dirs("", course_id)
            chapter_map = {name: path for name, path in chapter_dirs}
            assembled = assistant_mod.assemble_context(
                raw_mentions,
                chapter_map,
                active_chapter_id=course_id,
                max_chars=4500,
            )
            ctx_text = (assembled.get("contextText") or "").strip()
            if ctx_text:
                ref_block = "【教师 @ 引用的参考内容（请结合这些课件页/知识点/已有习题命题或出变式）】\n" + ctx_text
                effective_custom_prompt = (
                    f"{effective_custom_prompt}\n\n{ref_block}" if effective_custom_prompt else ref_block
                )

    raw_quotas = body.get("pointQuotas")
    if raw_quotas is not None:
        if not isinstance(raw_quotas, list):
            abort(400, description="pointQuotas 要是列表")
        if not raw_quotas:
            abort(400, description="请至少选择一个知识点并设置题量")

        parsed_quotas: list[dict[str, Any]] = []
        for item in raw_quotas:
            if not isinstance(item, dict):
                abort(400, description="pointQuotas 每项必须是对象")
            pt_title = str(item.get("title") or "").strip()
            pt_section = str(item.get("section") or "").strip()
            item_counts: dict[str, int] = {}
            for k in ex.TYPE_LABELS:
                try:
                    val = _parse_quota_int(item.get(k))
                except ValueError:
                    abort(400, description="题量要填整数")
                if val < 0 or val > ex.MAX_PER_POINT_TYPE:
                    abort(400, description=f"每个知识点单题型需为 0 到 {ex.MAX_PER_POINT_TYPE} 之间的整数")
                item_counts[k] = val
            if sum(item_counts.values()) == 0:
                continue
            if not pt_title:
                abort(400, description="知识点名称不能为空")
            parsed_quotas.append({"title": pt_title, "section": pt_section, **item_counts})

        if not parsed_quotas:
            abort(400, description="请至少为一个知识点设置大于 0 的题量")

        total_wanted = sum(
            sum(int(q.get(k) or 0) for k in ex.TYPE_LABELS) for q in parsed_quotas
        )
        if total_wanted > ex.MAX_QUOTA_TOTAL:
            abort(400, description=f"单次最多生成 {ex.MAX_QUOTA_TOTAL} 道题，请减少知识点或每点题量")

        kdata = knowledge.load(directory)
        catalog = ex.point_catalog(kdata)
        non_empty_page_nums = {
            int(p.index) for p in pages if (getattr(p, "text", "") or "").strip()
        }
        resolved_quotas: list[dict[str, Any]] = []
        merged_by_key: dict[tuple[str, str], dict[str, Any]] = {}
        for pq in parsed_quotas:
            matched = ex.match_catalog_point(catalog, pq["title"], pq["section"])
            if matched is not None:
                r_title = matched["title"]
                r_section = matched["section"]
                r_pages = list(matched.get("pages") or [])
            else:
                r_title = pq["title"]
                r_section = pq["section"]
                r_pages = []
            m_key = (r_section, r_title)
            if m_key in merged_by_key:
                prev = merged_by_key[m_key]
                for k in ex.TYPE_LABELS:
                    if prev[k] + pq[k] > ex.MAX_PER_POINT_TYPE:
                        abort(400, description=f"每个知识点单题型需为 0 到 {ex.MAX_PER_POINT_TYPE} 之间的整数")
                    prev[k] += pq[k]
            else:
                entry = {
                    "title": r_title,
                    "section": r_section,
                    "pages": r_pages,
                    **{k: pq[k] for k in ex.TYPE_LABELS},
                }
                merged_by_key[m_key] = entry
                resolved_quotas.append(entry)

        has_valid_kp = bool(catalog) and any(
            any(int(pg) in non_empty_page_nums for pg in rq["pages"])
            for rq in resolved_quotas
        )
        if not has_valid_kp:
            abort(400, description="所选知识点未找到或尚未关联讲义页码")

        client, resolved = _task_client(title, EXERCISE_BUDGET_CNY, "exercise")
        if client is None:
            abort(409, description="尚未配置模型服务商")

        def run_quotas(on_progress: Any = None) -> dict[str, Any]:
            data = ex.load(directory)
            result = ex.generate_by_point_quotas(
                client,
                resolved.text_model,
                pages,
                resolved_quotas,
                existing=data["questions"],
                knowledge=kdata,
                custom_prompt=effective_custom_prompt,
                on_progress=on_progress,
            )
            if result["questions"]:
                data["questions"] = [*result["questions"], *data["questions"]]
                data["summary"] = data["summary"] or result["summary"]
                ex.save(directory, data)
            return {
                **_exercise_payload(directory),
                "added": len(result["questions"]),
                "addedIds": [str(q.get("id") or "") for q in result["questions"] if q.get("id")],
                "notes": result["notes"],
                "costCny": round(client.spent_cny, 4),
            }

        return run_quotas, total_wanted

    raw_points = body.get("points")
    if raw_points is not None and not isinstance(raw_points, list):
        abort(400, description="points 要是知识点名称列表")
    wanted_points = [str(p).strip() for p in (raw_points or []) if str(p).strip()]

    try:
        first = int(body.get("pageFrom") or pages[0].index)
        last = int(body.get("pageTo") or pages[-1].index)
        counts = {k: int(body.get(k) or 0) for k in ex.TYPE_LABELS}
    except (TypeError, ValueError):
        abort(400, description="页码和题量要填数字")
    if any(n < 0 or n > ex.MAX_PER_TYPE for n in counts.values()) or not sum(counts.values()):
        abort(400, description=f"每个题型 0 到 {ex.MAX_PER_TYPE} 道，至少出一道")

    kdata = knowledge.load(directory)
    if wanted_points:
        kdata_for_gen, point_pages, matched_titles = _filter_knowledge_by_points(kdata, wanted_points, ex)
        if not matched_titles:
            abort(400, description="未找到指定的知识点，请先生成或确认本章知识点")
        if not point_pages:
            abort(400, description="所选知识点尚未关联讲义页码")
        has_explicit_range = body.get("pageFrom") not in (None, "") or body.get("pageTo") not in (None, "")
        scope = [
            p for p in pages
            if p.index in point_pages and (not has_explicit_range or first <= p.index <= last)
        ]
        if not scope:
            abort(400, description="所选知识点对应的页码范围里没有讲义")
        focus_line = f"【命题聚焦要求】本次仅围绕以下指定知识点命题：{'、'.join(matched_titles)}。\n"
        scope = [
            SimpleNamespace(index=scope[0].index, text=focus_line + (scope[0].text or "")),
            *scope[1:],
        ]
    else:
        kdata_for_gen = kdata
        scope = [p for p in pages if first <= p.index <= last]
        if not scope:
            abort(400, description="这个页码范围里没有讲义")

    client, resolved = _task_client(title, EXERCISE_BUDGET_CNY, "exercise")
    if client is None:
        abort(409, description="尚未配置模型服务商")

    total_wanted = sum(counts.values())

    def run_chapter(on_progress: Any = None) -> dict[str, Any]:
        data = ex.load(directory)
        result = ex.generate(
            client,
            resolved.text_model,
            scope,
            counts,
            existing=data["questions"],
            knowledge=kdata_for_gen,
            custom_prompt=effective_custom_prompt,
            on_progress=on_progress,
        )
        if result["questions"]:
            data["questions"] = [*result["questions"], *data["questions"]]
            data["summary"] = data["summary"] or result["summary"]
            ex.save(directory, data)
        return {
            **_exercise_payload(directory),
            "added": len(result["questions"]),
            "addedIds": [str(q.get("id") or "") for q in result["questions"] if q.get("id")],
            "notes": result["notes"],
            "costCny": round(client.spent_cny, 4),
        }

    return run_chapter, total_wanted


@app.post("/api/courses/<path:course_id>/exercises/generate")
@app.post("/courses/<path:course_id>/exercises/generate")
def exercises_generate(course_id: str):
    """按题型题量出题，追加到这门课的习题里（默认未审核）。"""
    body = request.get_json(silent=True) or {}
    run_fn, _ = _prepare_exercises_generate(course_id, body)
    return jsonify(run_fn())


@app.post("/api/courses/<path:course_id>/exercises/generate/stream")
def exercises_generate_stream(course_id: str):
    """SSE 实时推送出题进度（progress / done / error），供前端展示真实进度条。"""
    import queue as _queue
    import threading as _threading

    body = request.get_json(silent=True) or {}
    run_fn, total_wanted = _prepare_exercises_generate(course_id, body)

    def _sse(event: str, payload: dict[str, Any]) -> str:
        return f"event: {event}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"

    def stream():
        ev_queue: _queue.Queue[tuple[str, dict[str, Any]]] = _queue.Queue()
        ev_queue.put((
            "progress",
            {
                "percent": 4,
                "stage": f"已提交模型，准备生成 {total_wanted} 道习题…",
                "done": 0,
                "total": total_wanted,
                "completedBatches": 0,
                "totalBatches": 0,
            },
        ))

        def worker() -> None:
            try:
                result = run_fn(lambda info: ev_queue.put(("progress", info)))
                ev_queue.put(("done", result))
            except Exception as exc:
                ev_queue.put(("error", {"error": str(exc) or "出题失败"}))

        t = _threading.Thread(target=worker, daemon=True)
        t.start()
        while True:
            try:
                evt, payload = ev_queue.get(timeout=2.0)
            except _queue.Empty:
                if not t.is_alive():
                    break
                yield ": keepalive\n\n"
                continue
            yield _sse(evt, payload)
            if evt in ("done", "error"):
                break

    return Response(
        stream_with_context(stream()),
        mimetype="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.post("/api/courses/<path:course_id>/exercises/review-all")
def exercises_review_all(course_id: str):
    from lectio import exercises as ex

    directory = _course_dir_or_404(course_id)
    body = request.get_json(silent=True) or {}
    reviewed = bool(body.get("reviewed", True))
    raw_ids = body.get("ids")
    target_ids = {str(x).strip() for x in raw_ids if str(x).strip()} if isinstance(raw_ids, list) else None
    data = ex.load(directory)
    for q in data["questions"]:
        if target_ids is None or str(q.get("id") or "") in target_ids:
            q["reviewed"] = reviewed
    ex.save(directory, data)
    return jsonify(_exercise_payload(directory))


@app.post("/api/courses/<path:course_id>/exercises/link-knowledge")
def exercises_link_knowledge(course_id: str):
    """让模型给本章已有的习题挑知识点（只能从知识点清单里选），只改各题的 `knowledge_points`。

    返回和 `GET .../exercises` 同样的习题列表，外加 `linked`（改了几道）、`notes`、`costCny`。
    """
    from lectio import exercises as ex
    from lectio.llm import BudgetExceeded

    directory = _course_dir_or_404(course_id)
    if not ex.point_catalog(knowledge.load(directory)):
        abort(409, description="先生成知识点")
    if not ex.load(directory)["questions"]:
        abort(409, description="这一章还没有习题")
    title, _ = _note_pages(directory)
    client, resolved = _task_client(title, EXERCISE_LINK_BUDGET_CNY, "exercise")
    if client is None:
        abort(409, description="尚未配置模型服务商")
    try:
        result = ex.link_knowledge(client, resolved.text_model, directory)
    except BudgetExceeded as e:
        abort(409, description=f"超出预算：{e}")
    except ValueError as e:
        abort(409, description=str(e))
    except OSError as e:
        abort(409, description=f"保存失败，文件可能正被占用：{_short(str(e), 100)}")
    except RuntimeError as e:
        abort(502, description=f"关联失败：{_short(str(e), 160)}")
    return jsonify({**_exercise_payload(directory), "linked": result["linked"],
                    "notes": result["notes"], "costCny": round(client.spent_cny, 4)})


@app.get("/api/courses/<path:course_id>/exercises/validate")
def exercises_validate(course_id: str):
    """导出学习通前的确定性格式校验（?scope=chapter|course）。"""
    from lectio import exercises as ex

    scope = str(request.args.get("scope") or "chapter").strip().lower()
    if scope not in ("chapter", "course"):
        abort(400, description="scope 只能是 chapter / course")
    directory = _course_dir_or_404(course_id)
    _, chapter_dirs = _course_scope_dirs(course_id, directory, scope)
    picked: list[dict[str, Any]] = []
    for _, cdir in chapter_dirs:
        qs = [q for q in ex.load(cdir)["questions"] if q.get("reviewed")]
        if qs:
            picked.extend(ex.with_graph_points(qs, ex.point_catalog(knowledge.load(cdir))))
    return jsonify(ex.validate_xuexitong_export(picked))


@app.get("/api/courses/<path:course_id>/exercises/export")
def exercises_export(course_id: str):
    """导出已审核的题。

    - `?format=xuexitong|txt|generic`（默认 `xuexitong` 官方 19 列模板）
    - `?scope=chapter|course`（默认 `chapter`，传 `course` 时合并所属课程全部章，各自保留章目录名）
    """
    import io as _io
    from lectio import exercises as ex

    fmt = str(request.args.get("format") or "xuexitong").strip().lower()
    scope = str(request.args.get("scope") or "chapter").strip().lower()
    if fmt not in ("xuexitong", "docx", "txt", "generic"):
        abort(400, description="format 只能是 xuexitong / docx / txt / generic")
    if scope not in ("chapter", "course"):
        abort(400, description="scope 只能是 chapter / course")

    directory = _course_dir_or_404(course_id)
    root_title, chapter_dirs = _course_scope_dirs(course_id, directory, scope)

    all_rows: list[list[str]] = []
    all_questions: list[dict[str, Any]] = []
    for cid, cdir in chapter_dirs:
        qs = [q for q in ex.load(cdir)["questions"] if q.get("reviewed")]
        if not qs:
            continue
        qs = ex.with_graph_points(qs, ex.point_catalog(knowledge.load(cdir)))
        all_questions.extend(qs)
        if fmt == "xuexitong":
            rows = ex.export_xuexitong_rows(qs, catalog_name=cid)
            all_rows.extend(rows if not all_rows else rows[1:])
        elif fmt == "generic":
            rows = ex.export_rows(qs)
            all_rows.extend(rows if not all_rows else rows[1:])

    if not all_questions:
        abort(409, description="没有已审核的题")

    safe = re.sub(r'[\\/:*?"<>|]+', "_", root_title).strip() or "课程"
    if fmt == "docx":
        data = ex.export_xuexitong_docx(all_questions)
        response = send_file(
            _io.BytesIO(data),
            mimetype="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        )
        return _as_download(response, f"{safe}-学习通Word导入.docx", "exercises-xuexitong.docx")
    if fmt == "txt":
        data = ex.export_xuexitong_txt(all_questions).encode("utf-8")
        response = send_file(_io.BytesIO(data), mimetype="text/plain; charset=utf-8")
        return _as_download(response, f"{safe}-学习通智能导入.txt", "exercises-smart.txt")
    if fmt == "generic":
        data = ex.build_xlsx(all_rows)
        response = send_file(_io.BytesIO(data),
                             mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        return _as_download(response, f"{safe}-习题.xlsx", "exercises.xlsx")

    data = ex.build_xlsx(all_rows, widths=ex.XUEXITONG_WIDTHS, header_fill="D9EAD3")
    response = send_file(_io.BytesIO(data),
                         mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    return _as_download(response, f"{safe}-学习通题库.xlsx", "exercises-xuexitong.xlsx")


@app.get("/api/exercises/export.xlsx")
@app.get("/exercises/export.xlsx")
def exercises_export_all():
    """跨章汇总导出全部章节（或指定课程分组 `?group=...` 下的全部章节）的习题为一个 `.xlsx`。"""
    import io as _io
    from lectio import exercises as ex

    group_param = str(request.args.get("group") or "").strip()
    fmt = str(request.args.get("format") or "xuexitong").strip().lower()
    if fmt not in ("xuexitong", "generic"):
        abort(400, description="format 只能是 xuexitong / generic")

    all_dirs = _course_dirs()
    by_name = {d.name: d for d in all_dirs}
    cat = catalog.listing(_chapter_ids())

    if not group_param or group_param in ("all", "__all", "全部"):
        root_title = "全部课程"
        chapter_dirs = [(d.name, d) for d in all_dirs]
    elif group_param in ("__unassigned", "unassigned", "未归类"):
        root_title = "未归类"
        unassigned = set(cat.get("unassigned") or [])
        chapter_dirs = [(d.name, d) for d in all_dirs if d.name in unassigned]
    else:
        matched_group = next(
            (g for g in (cat.get("courses") or []) if g.get("id") == group_param or g.get("name") == group_param),
            None,
        )
        if matched_group is not None:
            root_title = str(matched_group.get("name") or group_param)
            chapter_dirs = [
                (cid, by_name[cid])
                for cid in (matched_group.get("chapters") or [])
                if cid in by_name
            ]
        elif group_param in by_name:
            root_title = group_param
            chapter_dirs = [(group_param, by_name[group_param])]
        else:
            abort(404, description=f"没有这个课程分组：{group_param}")

    chapter_loaded: list[tuple[str, Path, list[dict[str, Any]]]] = []
    any_reviewed = False
    for cid, cdir in chapter_dirs:
        qs = ex.load(cdir)["questions"]
        if not qs:
            continue
        if any(q.get("reviewed") for q in qs):
            any_reviewed = True
        chapter_loaded.append((cid, cdir, qs))

    if not chapter_loaded:
        abort(409, description="没有可导出的习题")

    all_rows: list[list[str]] = []
    for cid, cdir, qs in chapter_loaded:
        picked = [q for q in qs if q.get("reviewed")] if any_reviewed else list(qs)
        if not picked:
            continue
        picked = ex.with_graph_points(picked, ex.point_catalog(knowledge.load(cdir)))
        if fmt == "generic":
            rows = ex.export_rows(picked)
        else:
            rows = ex.export_xuexitong_rows(picked, catalog_name=cid)
        all_rows.extend(rows if not all_rows else rows[1:])

    if not all_rows:
        abort(409, description="没有可导出的习题")

    safe = re.sub(r'[\\/:*?"<>|]+', "_", root_title).strip() or "习题汇总"
    if fmt == "generic":
        data = ex.build_xlsx(all_rows)
        filename = f"{safe}-习题汇总.xlsx"
    else:
        data = ex.build_xlsx(all_rows, widths=ex.XUEXITONG_WIDTHS, header_fill="D9EAD3")
        filename = f"{safe}-学习通题库汇总.xlsx"
    response = send_file(
        _io.BytesIO(data),
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    return _as_download(response, filename, "exercises-all.xlsx")


@app.post("/api/exercises/batch-delete")
def exercises_batch_delete():
    """批量删除多道习题（支持跨章节 `items: [{chapterId, id}]`）。"""
    from lectio import exercises as ex

    body = request.get_json(silent=True) or {}
    items = body.get("items") if isinstance(body, dict) else None
    if not isinstance(items, list) or not items:
        abort(400, description="请选择要删除的习题")
    by_chapter: dict[str, set[str]] = {}
    for it in items:
        if not isinstance(it, dict):
            continue
        cid = str(it.get("chapterId") or "").strip()
        qid = str(it.get("id") or "").strip()
        if cid and qid:
            by_chapter.setdefault(cid, set()).add(qid)
    if not by_chapter:
        abort(400, description="缺少有效的习题标识")
    deleted = 0
    for cid, qids in by_chapter.items():
        directory = _course_dir_or_404(cid)
        data = ex.load(directory)
        before = len(data["questions"])
        data["questions"] = [q for q in data["questions"] if str(q.get("id") or "") not in qids]
        diff = before - len(data["questions"])
        if diff > 0:
            ex.save(directory, data)
            deleted += diff
    return jsonify({"ok": True, "deleted": deleted})


@app.post("/api/exercises/batch-review")
def exercises_batch_review():
    """批量标记或取消标记多道习题的审核状态（支持跨章节 `items: [{chapterId, id}]`）。"""
    from lectio import exercises as ex

    body = request.get_json(silent=True) or {}
    items = body.get("items") if isinstance(body, dict) else None
    if not isinstance(items, list) or not items:
        abort(400, description="请选择要操作的习题")
    reviewed = bool(body.get("reviewed", True))
    by_chapter: dict[str, set[str]] = {}
    for it in items:
        if not isinstance(it, dict):
            continue
        cid = str(it.get("chapterId") or "").strip()
        qid = str(it.get("id") or "").strip()
        if cid and qid:
            by_chapter.setdefault(cid, set()).add(qid)
    if not by_chapter:
        abort(400, description="缺少有效的习题标识")
    updated = 0
    for cid, qids in by_chapter.items():
        directory = _course_dir_or_404(cid)
        data = ex.load(directory)
        changed = False
        for q in data["questions"]:
            if str(q.get("id") or "") in qids and bool(q.get("reviewed")) != reviewed:
                q["reviewed"] = reviewed
                updated += 1
                changed = True
        if changed:
            ex.save(directory, data)
    return jsonify({"ok": True, "updated": updated, "reviewed": reviewed})


@app.post("/api/courses/<path:course_id>/exercises/<qid>")
def exercises_update(course_id: str, qid: str):
    """改一道题，或只改审核状态。`{"delete": true}` 是删除。"""
    from lectio import exercises as ex

    directory = _course_dir_or_404(course_id)
    body = request.get_json(silent=True) or {}
    data = ex.load(directory)
    question = next((q for q in data["questions"] if q.get("id") == qid), None)
    if question is None:
        abort(404, description="没有这道题")
    if body.get("delete"):
        data["questions"] = [q for q in data["questions"] if q.get("id") != qid]
    else:
        _, pages = _note_pages(directory)
        reason = ex.apply_edit(question, body, {p.index for p in pages})
        if reason:
            abort(400, description=reason)
    ex.save(directory, data)
    return jsonify(_exercise_payload(directory))


def _ai_edit_one_question(
    client: Any,
    model: str,
    ex: Any,
    stored: dict[str, Any],
    instruction: str,
    valid_pages: set[int],
    page_text_map: dict[int, str],
    fallback_page_text: str = "",
    current: dict[str, Any] | None = None,
) -> tuple[dict[str, Any] | None, str]:
    """调用大模型按教师要求改写单道习题，返回 `(normalized_question, error_reason)`。"""
    kind = str(stored.get("type") or "single")
    cur = current if isinstance(current, dict) else {}
    cur_q = {
        "type": kind,
        "question": str(cur.get("question") or stored.get("question") or "").strip(),
        "options": cur.get("options") if isinstance(cur.get("options"), dict) else (stored.get("options") or {}),
        "answer": cur.get("answer") if cur.get("answer") not in (None, "") else stored.get("answer"),
        "explanation": str(cur.get("explanation") or stored.get("explanation") or "").strip(),
        "difficulty": ex._xuexitong_difficulty(cur.get("difficulty") or stored.get("difficulty")) or "中",
        "page": int(cur.get("page") or stored.get("page") or 0),
        "knowledge_points": stored.get("knowledge_points") or [],
    }
    page_text = page_text_map.get(cur_q["page"], "") or fallback_page_text

    kind_label = ex.TYPE_LABELS.get(kind, kind)
    fmt_hint = {
        "single": '{"question":"题干","options":{"a":"...","b":"...","c":"...","d":"..."},"answer":"a","difficulty":"易|中|难","explanation":"解析"}',
        "multiple": '{"question":"题干","options":{"a":"...","b":"...","c":"...","d":"..."},"answer":["a","c"],"difficulty":"易|中|难","explanation":"解析"}',
        "judge": '{"question":"陈述句题干","answer":"a","difficulty":"易|中|难","explanation":"解析"}（a=正确，b=错误）',
        "blank": '{"question":"含 ____ 空位的题干","answer":["空1答案"],"difficulty":"易|中|难","explanation":"解析"}',
        "short": '{"question":"简答题干","answer":"参考答案与要点","difficulty":"易|中|难","explanation":"解析"}',
    }.get(kind, '{"question":"题干","answer":"答案","difficulty":"易|中|难","explanation":"解析"}')

    system_msg = (
        "你是高校课程命题专家，请严格按教师要求修改下面这道已有习题，保持题型不变（"
        f"{kind_label}），确保事实准确、题干自洽且不出现「第X页/讲义/PPT」等字样。\n"
        f"只输出一个合法 JSON 对象，不要输出任何额外说明或 Markdown 代码块，格式：{fmt_hint}"
    )
    user_parts = [
        f"【当前原题（{kind_label}）】\n{json.dumps(cur_q, ensure_ascii=False)}",
        f"【教师修改要求】\n{instruction}",
    ]
    if page_text:
        user_parts.append(f"【对应课件讲稿参考】\n{page_text[:2000]}")
    messages = [
        {"role": "system", "content": system_msg},
        {"role": "user", "content": "\n\n".join(user_parts)},
    ]

    raw_reply = client.chat(model, messages, temperature=0.4, max_tokens=1600)
    parsed = ex._extract_json(raw_reply)
    if isinstance(parsed, dict) and "question" not in parsed and isinstance(parsed.get("questions"), list) and parsed["questions"]:
        parsed = parsed["questions"][0]
    if isinstance(parsed, dict):
        parsed.setdefault("page", cur_q["page"] or (min(valid_pages) if valid_pages else 1))
        parsed.setdefault("knowledge_points", cur_q["knowledge_points"])
        parsed.setdefault("difficulty", cur_q["difficulty"] or "中")
    return ex.normalize_question(parsed, kind, valid_pages, strict_explanation=False)


@app.post("/api/exercises/batch-ai-edit")
def exercises_batch_ai_edit():
    """批量用 AI 修改多道已有习题（支持跨章节 `items: [{chapterId, id}]`），校验通过的直接落盘。"""
    from concurrent import futures

    from lectio import exercises as ex
    from lectio.llm import ApiError as LLMApiError

    body = request.get_json(silent=True) or {}
    if not isinstance(body, dict):
        abort(400, description="参数格式不对")
    items = body.get("items")
    if not isinstance(items, list) or not items:
        abort(400, description="请先选择要修改的习题")
    if len(items) > 30:
        abort(400, description="单次批量 AI 编辑最多支持 30 道题，请分批操作")
    instruction = str(body.get("instruction") or "").strip()
    if not instruction:
        abort(400, description="请输入修改要求")
    if len(instruction) > 600:
        abort(400, description="修改要求最多 600 字")

    by_chapter: dict[str, list[str]] = {}
    for it in items:
        if not isinstance(it, dict):
            continue
        cid = str(it.get("chapterId") or "").strip()
        qid = str(it.get("id") or "").strip()
        if cid and qid:
            qlist = by_chapter.setdefault(cid, [])
            if qid not in qlist:
                qlist.append(qid)
    if not by_chapter:
        abort(400, description="缺少有效的习题标识")

    first_cid = next(iter(by_chapter))
    client, resolved = _resolve_assistant_client(first_cid, None, "exercise_edit", body)
    client.stage = "exercise_batch_ai_edit"

    chapter_ctx: dict[str, tuple[Path, dict[str, Any], set[int], dict[int, str], str]] = {}
    tasks: list[tuple[str, str, dict[str, Any]]] = []
    for cid, qids in by_chapter.items():
        directory = _course_dir_or_404(cid)
        data = ex.load(directory)
        _, pages = _note_pages(directory)
        valid_pages = {p.index for p in pages}
        page_text_map = {p.index: p.text for p in pages}
        fallback_text = pages[0].text if pages else ""
        chapter_ctx[cid] = (directory, data, valid_pages, page_text_map, fallback_text)
        by_id = {str(q.get("id") or ""): q for q in data["questions"]}
        for qid in qids:
            stored = by_id.get(qid)
            if stored is not None:
                tasks.append((cid, qid, stored))

    if not tasks:
        abort(404, description="未找到所选习题")

    def work(item: tuple[str, str, dict[str, Any]]) -> tuple[str, str, dict[str, Any] | None, str]:
        cid, qid, stored = item
        _, _, valid_pages, page_text_map, fallback_text = chapter_ctx[cid]
        try:
            normalized, reason = _ai_edit_one_question(
                client,
                resolved.text_model,
                ex,
                stored,
                instruction,
                valid_pages,
                page_text_map,
                fallback_text,
            )
            return cid, qid, normalized, reason or ""
        except (LLMApiError, ValueError, Exception) as exc:  # noqa: BLE001
            return cid, qid, None, _short(str(exc), 120)

    updated = 0
    failed = 0
    errors: list[str] = []
    dirty_chapters: set[str] = set()

    with futures.ThreadPoolExecutor(max_workers=min(4, len(tasks))) as pool:
        for cid, qid, normalized, reason in pool.map(work, tasks):
            if normalized is None:
                failed += 1
                if reason and len(errors) < 5:
                    errors.append(reason)
                continue
            _, data, valid_pages, _, _ = chapter_ctx[cid]
            target = next((q for q in data["questions"] if str(q.get("id") or "") == qid), None)
            if target is None:
                failed += 1
                continue
            patch_body = {
                "question": normalized["question"],
                "options": normalized.get("options") or {},
                "answer": normalized["answer"],
                "explanation": normalized.get("explanation") or "",
                "difficulty": normalized.get("difficulty") or target.get("difficulty") or "中",
            }
            err = ex.apply_edit(target, patch_body, valid_pages)
            if err:
                failed += 1
                if len(errors) < 5:
                    errors.append(err)
                continue
            updated += 1
            dirty_chapters.add(cid)

    for cid in dirty_chapters:
        directory, data, _, _, _ = chapter_ctx[cid]
        ex.save(directory, data)

    if updated == 0 and failed > 0:
        abort(502, description=f"批量 AI 修改失败：{errors[0] if errors else '请重试'}")

    return jsonify({"ok": True, "updated": updated, "failed": failed, "errors": errors})


@app.post("/api/courses/<path:course_id>/exercises/<qid>/ai-edit")
def exercises_ai_edit(course_id: str, qid: str):
    """按教师的自然语言要求用 AI 修改一道已有习题（仅返回改写结果，不直接落盘）。"""
    from lectio import exercises as ex
    from lectio.llm import ApiError as LLMApiError
    from lectio.llm import BudgetExceeded

    directory = _course_dir_or_404(course_id)
    body = request.get_json(silent=True) or {}
    if not isinstance(body, dict):
        abort(400, description="参数格式不对")
    instruction = str(body.get("instruction") or "").strip()
    if not instruction:
        abort(400, description="请输入修改要求")
    if len(instruction) > 600:
        abort(400, description="修改要求最多 600 字")

    data = ex.load(directory)
    stored = next((q for q in data["questions"] if q.get("id") == qid), None)
    if stored is None:
        abort(404, description="没有这道题")

    _, pages = _note_pages(directory)
    valid_pages = {p.index for p in pages}
    page_text_map = {p.index: p.text for p in pages}
    fallback_text = pages[0].text if pages else ""

    client, resolved = _resolve_assistant_client(course_id, None, "exercise_edit", body)
    client.stage = "exercise_ai_edit"

    try:
        normalized, reason = _ai_edit_one_question(
            client,
            resolved.text_model,
            ex,
            stored,
            instruction,
            valid_pages,
            page_text_map,
            fallback_text,
            current=body.get("current") if isinstance(body.get("current"), dict) else None,
        )
    except BudgetExceeded:
        abort(429, description="本次改题触发安全预算上限")
    except LLMApiError as exc:
        abort(502, description=f"模型调用失败：{_short(str(exc), 160)}")
    except ValueError:
        abort(502, description="模型返回格式无法解析，请重试")

    if normalized is None:
        abort(422, description=f"AI 改写结果未通过格式校验：{reason}")

    return jsonify({"ok": True, "question": normalized})


# ---------------------------------------------------------------- 试卷（课程级）


def _group_chapter_dirs(group_id: str) -> tuple[str, list[tuple[str, Path]]]:
    """按课程分组 ID（或 `__unassigned`）取出该课程下已有产物目录的各章 `(章名, 目录)`。"""
    all_dirs = _course_dirs()
    by_name = {d.name: d for d in all_dirs}
    cat = catalog.listing(_chapter_ids())
    raw = str(group_id or "").strip()
    if raw in ("__unassigned", "_unassigned", "unassigned", "未归类"):
        unassigned = [cid for cid in (cat.get("unassigned") or []) if cid in by_name]
        return "未归类", [(cid, by_name[cid]) for cid in unassigned]
    matched = next(
        (g for g in (cat.get("courses") or []) if g.get("id") == raw or g.get("name") == raw),
        None,
    )
    if matched is None:
        abort(404, description="未找到该课程")
    cids = [cid for cid in (matched.get("chapters") or []) if cid in by_name]
    return str(matched.get("name") or raw), [(cid, by_name[cid]) for cid in cids]


@app.get("/api/catalog/courses/<group_id>/exams")
def course_exams_list(group_id: str):
    """课程下全部试卷及题库库存统计。"""
    from lectio import exams as exams_mod

    course_name, chapter_dirs = _group_chapter_dirs(group_id)
    _, inventory = exams_mod.load_course_pool(chapter_dirs)
    return jsonify({
        "courseId": group_id,
        "courseName": course_name,
        "exams": exams_mod.load_exams(group_id),
        "inventory": inventory,
    })


@app.post("/api/catalog/courses/<group_id>/exams/gaps")
def course_exams_gaps(group_id: str):
    """按给定蓝图测算各题型题库库存与缺口。"""
    from lectio import exams as exams_mod

    _, chapter_dirs = _group_chapter_dirs(group_id)
    body = request.get_json(silent=True) or {}
    if not isinstance(body, dict):
        abort(400, description="参数格式不对")
    try:
        sections = exams_mod.normalize_sections(body.get("sections"))
    except ValueError as e:
        abort(400, description=str(e))
    chapters = [str(c).strip() for c in (body.get("chapters") or []) if str(c).strip()]
    if not chapters:
        chapters = [cid for cid, _ in chapter_dirs]
    pool, _ = exams_mod.load_course_pool(chapter_dirs)
    return jsonify(exams_mod.blueprint_gaps(
        pool,
        sections,
        chapters,
        ab_mode=bool(body.get("abMode")),
        max_overlap_rate=float(body.get("maxOverlapRate") or 0.0),
        include_unreviewed=bool(body.get("includeUnreviewed")),
        multiplier=max(1, min(5, int(body.get("multiplier") or 1))),
    ))


@app.post("/api/catalog/courses/<group_id>/exams/generate")
def course_exams_generate(group_id: str):
    """按组卷蓝图从课程题库分层抽题，生成单卷或 A/B 卷并保存。"""
    from lectio import exams as exams_mod

    course_name, chapter_dirs = _group_chapter_dirs(group_id)
    body = request.get_json(silent=True) or {}
    if not isinstance(body, dict):
        abort(400, description="参数格式不对")
    pool, inventory = exams_mod.load_course_pool(chapter_dirs)
    chapters = [str(c).strip() for c in (body.get("chapters") or []) if str(c).strip()]
    if not chapters:
        chapters = [cid for cid, _ in chapter_dirs]
    raw_weights = body.get("chapterWeights")
    weights = {str(k): float(v) for k, v in raw_weights.items()} if isinstance(raw_weights, dict) else None
    try:
        exam = exams_mod.generate_exam(
            pool,
            title=str(body.get("title") or f"{course_name} 期末考试"),
            subtitle=str(body.get("subtitle") or ""),
            exam_mode=str(body.get("examMode") or "闭卷"),
            duration_minutes=int(body.get("durationMinutes") or 90),
            total_score=float(body.get("totalScore") or 100),
            ab_mode=bool(body.get("abMode")),
            max_overlap_rate=float(body.get("maxOverlapRate") or 0.0),
            include_unreviewed=bool(body.get("includeUnreviewed")),
            chapters=chapters,
            chapter_weights=weights,
            sections=body.get("sections") or [],
            total_course_kps=int(inventory.get("knowledgePoints") or 0),
        )
    except (ValueError, TypeError) as e:
        abort(400, description=str(e))

    items = exams_mod.load_exams(group_id)
    items.insert(0, exam)
    exams_mod.save_exams(group_id, items)
    return jsonify({"exam": exam, "exams": items, "inventory": inventory})


@app.post("/api/catalog/courses/<group_id>/exams/fill-gaps")
def course_exams_fill_gaps(group_id: str):
    """按组卷蓝图缺口（或 N 倍题库备考倍数）跨章批量补出新题（默认未审核）。"""
    from lectio import exams as exams_mod
    from lectio import exercises as ex
    from lectio.llm import BudgetExceeded

    course_name, chapter_dirs = _group_chapter_dirs(group_id)
    body = request.get_json(silent=True) or {}
    if not isinstance(body, dict):
        abort(400, description="参数格式不对")
    try:
        sections = exams_mod.normalize_sections(body.get("sections"))
    except ValueError as e:
        abort(400, description=str(e))
    if not sections:
        abort(400, description="请先配置题型与题量")

    selected = [str(c).strip() for c in (body.get("chapters") or []) if str(c).strip()]
    by_id = dict(chapter_dirs)
    target_cids = [cid for cid in (selected or [c for c, _ in chapter_dirs]) if cid in by_id]
    usable_chapters: list[tuple[str, Path, list[Any]]] = []
    for cid in target_cids:
        _, note_pages = _note_pages(by_id[cid])
        if note_pages:
            usable_chapters.append((cid, by_id[cid], note_pages))
    if not usable_chapters:
        abort(409, description="所选章节还没有已生成的讲义，无法补题")

    pool, _ = exams_mod.load_course_pool(chapter_dirs)
    multiplier = max(1, min(5, int(body.get("multiplier") or 1)))
    gaps = exams_mod.blueprint_gaps(
        pool,
        sections,
        [cid for cid, _, _ in usable_chapters],
        ab_mode=bool(body.get("abMode")),
        max_overlap_rate=float(body.get("maxOverlapRate") or 0.0),
        include_unreviewed=bool(body.get("includeUnreviewed")),
        multiplier=multiplier,
    )
    if gaps["totalShortage"] <= 0:
        _, inv = exams_mod.load_course_pool(chapter_dirs)
        return jsonify({
            "added": 0, "byChapter": {}, "addedIdsByChapter": {},
            "notes": ["当前题库已满足所需题量"], "costCny": 0.0, "inventory": inv,
        })

    raw_shortage = int(gaps["totalShortage"])
    total_need = min(120, raw_shortage)
    client, resolved = _task_client(course_name, EXERCISE_BUDGET_CNY, "exercise")
    if client is None:
        abort(409, description="尚未配置模型服务商")

    # 按 chapterWeights（缺省时均匀）分摊各题型缺口，并使用最大余数法保证总数对齐且不静默丢题
    raw_weights = body.get("chapterWeights")
    ch_weights: list[float] = []
    if isinstance(raw_weights, dict):
        for cid, _, _ in usable_chapters:
            try:
                w = float(raw_weights.get(cid, 0) or 0)
            except (TypeError, ValueError):
                w = 0.0
            ch_weights.append(max(0.0, w))
    if not ch_weights or sum(ch_weights) <= 0:
        ch_weights = [1.0] * len(usable_chapters)
    w_sum = sum(ch_weights)

    plan: dict[str, dict[str, int]] = {cid: {k: 0 for k in ex.TYPE_LABELS} for cid, _, _ in usable_chapters}
    remaining_budget = total_need
    for row in gaps["byType"]:
        short = min(int(row["shortage"]), remaining_budget)
        qtype = row["type"]
        if short <= 0:
            continue
        remaining_budget -= short
        exact = [short * (w / w_sum) for w in ch_weights]
        floors = [int(v) for v in exact]
        rem = short - sum(floors)
        order = sorted(range(len(usable_chapters)), key=lambda i: (exact[i] - floors[i], ch_weights[i]), reverse=True)
        for i in order[:rem]:
            floors[i] += 1
        for idx, (cid, _, _) in enumerate(usable_chapters):
            plan[cid][qtype] = floors[idx]

    total_added = 0
    by_chapter: dict[str, int] = {}
    added_ids_by_chapter: dict[str, list[str]] = {}
    notes: list[str] = []
    if raw_shortage > total_need:
        notes.append(f"单次最多补齐 {total_need} 道题（总缺口 {raw_shortage} 道），剩余缺口可再次补齐")
    generated_so_far: list[dict[str, Any]] = []
    default_exercise_prompt = providers_mod.exercise_style_block()
    for cid, cdir, note_pages in usable_chapters:
        pending_counts = {k: v for k, v in plan[cid].items() if v > 0}
        if not pending_counts:
            continue
        data = ex.load(cdir)
        kdata = knowledge.load(cdir)
        hit_budget = False
        # 单章单题型超过 MAX_PER_TYPE 时自动分批生成，不再静默截断丢题
        while any(v > 0 for v in pending_counts.values()):
            chunk = {k: min(ex.MAX_PER_TYPE, v) for k, v in pending_counts.items() if v > 0}
            for k, v in chunk.items():
                pending_counts[k] -= v
            try:
                result = ex.generate(client, resolved.text_model, note_pages, chunk,
                                     existing=[*data["questions"], *generated_so_far], knowledge=kdata,
                                     custom_prompt=default_exercise_prompt)
            except BudgetExceeded as e:
                notes.append(f"{cid}：{e}")
                hit_budget = True
                break
            if result["questions"]:
                generated_so_far.extend(result["questions"])
                data["questions"] = [*result["questions"], *data["questions"]]
                data["summary"] = data["summary"] or result["summary"]
                ex.save(cdir, data)
                added = len(result["questions"])
                total_added += added
                by_chapter[cid] = by_chapter.get(cid, 0) + added
                added_ids_by_chapter.setdefault(cid, []).extend(
                    str(q.get("id") or "") for q in result["questions"] if q.get("id")
                )
            notes.extend(f"{cid}：{n}" for n in (result.get("notes") or []))
        if hit_budget:
            break

    _, inv = exams_mod.load_course_pool(chapter_dirs)
    return jsonify({
        "added": total_added,
        "byChapter": by_chapter,
        "addedIdsByChapter": added_ids_by_chapter,
        "notes": notes,
        "costCny": round(client.spent_cny, 4),
        "inventory": inv,
    })


@app.post("/api/catalog/courses/<group_id>/exams/<exam_id>")
def course_exam_update(group_id: str, exam_id: str):
    """修改试卷（改卷头、换题、调序、改分值、增删题目）或删除试卷（`{"delete": true}`）。"""
    from lectio import exams as exams_mod

    _, chapter_dirs = _group_chapter_dirs(group_id)
    body = request.get_json(silent=True) or {}
    if not isinstance(body, dict):
        abort(400, description="参数格式不对")
    items = exams_mod.load_exams(group_id)
    idx = next((i for i, e in enumerate(items) if e.get("id") == exam_id), -1)
    if idx < 0:
        abort(404, description="未找到该试卷")
    if body.get("delete"):
        items.pop(idx)
        exams_mod.save_exams(group_id, items)
        return jsonify({"deleted": True, "exams": items})

    pool, inventory = exams_mod.load_course_pool(chapter_dirs)
    try:
        updated = exams_mod.apply_exam_patch(
            items[idx], body, pool, total_course_kps=int(inventory.get("knowledgePoints") or 0),
        )
    except (ValueError, TypeError) as e:
        abort(400, description=str(e))
    items[idx] = updated
    exams_mod.save_exams(group_id, items)
    return jsonify({"exam": updated, "exams": items})


@app.get("/api/catalog/courses/<group_id>/exams/<exam_id>/candidates")
def course_exam_candidates(group_id: str, exam_id: str):
    """取某道题的可替换候选题列表。"""
    from lectio import exams as exams_mod

    _, chapter_dirs = _group_chapter_dirs(group_id)
    items = exams_mod.load_exams(group_id)
    exam = next((e for e in items if e.get("id") == exam_id), None)
    if exam is None:
        abort(404, description="未找到该试卷")
    variant = str(request.args.get("variant") or "A").strip().upper()
    uid = str(request.args.get("uid") or "").strip()
    qtype = str(request.args.get("type") or "").strip().lower()
    pool, _ = exams_mod.load_course_pool(chapter_dirs)
    try:
        if uid:
            candidates = exams_mod.replacement_candidates(exam, variant, uid, pool)
        else:
            candidates = exams_mod.addition_candidates(exam, variant, pool, qtype=qtype)
    except ValueError as e:
        abort(400, description=str(e))
    return jsonify({"candidates": candidates})


@app.get("/api/catalog/courses/<group_id>/exams/<exam_id>/export")
def course_exam_export(group_id: str, exam_id: str):
    """导出试卷：student / teacher / blueprint / xuexitong-xlsx / xuexitong-txt / bundle。"""
    import io as _io
    from lectio import exams as exams_mod

    _group_chapter_dirs(group_id)
    items = exams_mod.load_exams(group_id)
    exam = next((e for e in items if e.get("id") == exam_id), None)
    if exam is None:
        abort(404, description="未找到该试卷")

    kind = str(request.args.get("kind") or "student").strip().lower()
    variant = str(request.args.get("variant") or "A").strip().upper()
    base = exams_mod.safe_exam_filename(str(exam.get("title") or "试卷"))
    v_label = ((exam.get("variants") or {}).get(variant) or {}).get("label") or f"{variant}卷"
    v_tag = f"-{v_label}" if exam.get("abMode") else ""

    docx_mime = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    xlsx_mime = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

    try:
        if kind == "student":
            data = exams_mod.export_docx_student(exam, variant)
            return _as_download(send_file(_io.BytesIO(data), mimetype=docx_mime), f"{base}{v_tag}-学生卷.docx", "exam-student.docx")
        if kind == "teacher":
            data = exams_mod.export_docx_teacher(exam, variant)
            return _as_download(send_file(_io.BytesIO(data), mimetype=docx_mime), f"{base}{v_tag}-答案解析卷.docx", "exam-teacher.docx")
        if kind == "blueprint":
            data = exams_mod.export_blueprint_xlsx(exam)
            return _as_download(send_file(_io.BytesIO(data), mimetype=xlsx_mime), f"{base}-命题双向细目表.xlsx", "exam-blueprint.xlsx")
        if kind == "xuexitong-xlsx":
            data = exams_mod.export_xuexitong_paper_xlsx(exam, variant)
            return _as_download(send_file(_io.BytesIO(data), mimetype=xlsx_mime), f"{base}{v_tag}-学习通导入.xlsx", "exam-xuexitong.xlsx")
        if kind == "xuexitong-docx":
            data = exams_mod.export_xuexitong_paper_docx(exam, variant)
            return _as_download(send_file(_io.BytesIO(data), mimetype=docx_mime), f"{base}{v_tag}-学习通Word导入.docx", "exam-xuexitong.docx")
        if kind == "xuexitong-txt":
            data = exams_mod.export_xuexitong_paper_txt(exam, variant).encode("utf-8")
            return _as_download(send_file(_io.BytesIO(data), mimetype="text/plain; charset=utf-8"), f"{base}{v_tag}-学习通智能导入.txt", "exam-xuexitong.txt")
        if kind == "bundle":
            data = exams_mod.export_archive_zip(exam)
            return _as_download(send_file(_io.BytesIO(data), mimetype="application/zip"), f"{base}-试卷归档包.zip", "exam-bundle.zip")
    except LookupError as e:
        abort(409, description=str(e))
    abort(400, description="kind 只能是 student / teacher / blueprint / xuexitong-xlsx / xuexitong-docx / xuexitong-txt / bundle")


# ---------------------------------------------------------------- AI 备课共创助手（@ 引用上下文）


ASSISTANT_CHAT_BUDGET_CNY: float | None = None
ASSISTANT_EXERCISE_BUDGET_CNY: float | None = None
ASSISTANT_REWRITE_BUDGET_CNY: float | None = None
ASSISTANT_INLINE_BUDGET_CNY: float | None = None
ASSISTANT_GRAPH_BUDGET_CNY: float | None = None


def _assistant_chapter_dirs(group_id: str, chapter_id: str) -> tuple[str, list[tuple[str, Path]]]:
    """按课程分组与当前章节收集可引用的产物目录列表 `(章名, 目录)`。"""
    gid = str(group_id or "").strip()
    cid = str(chapter_id or "").strip()
    course_name = ""
    chapter_dirs: list[tuple[str, Path]] = []
    if gid:
        try:
            course_name, chapter_dirs = _group_chapter_dirs(gid)
        except HTTPException:
            chapter_dirs = []
    if not chapter_dirs:
        chapter_dirs = [(d.name, d) for d in _course_dirs()]
    if cid and not any(name == cid for name, _ in chapter_dirs):
        root = paths.DEFAULT_OUT_DIR.resolve()
        try:
            cand = (root / cid).resolve()
            if cand.parent == root and cand.is_dir():
                chapter_dirs.insert(0, (cand.name, cand))
        except (OSError, ValueError):
            pass
    if not course_name:
        course_name = cid or (chapter_dirs[0][0] if chapter_dirs else "当前课程")
    return course_name, chapter_dirs


@app.get("/api/assistant/mentions")
def assistant_mentions():
    """列出当前课程下可 `@` 引用的知识点、幻灯片页、章节与已有习题。"""
    from lectio import assistant as assistant_mod

    group_id = str(request.args.get("group") or "").strip()
    chapter_id = str(request.args.get("chapter") or "").strip()
    course_name, chapter_dirs = _assistant_chapter_dirs(group_id, chapter_id)
    catalog_data = assistant_mod.build_mention_catalog(chapter_dirs, active_chapter_id=chapter_id)
    return jsonify({"courseName": course_name, **catalog_data})


@app.get("/api/assistant/sessions")
def assistant_sessions():
    """列出 AI 历史会话目录（支持按单章 PPT 与模式筛选）。"""
    chapter_id = str(request.args.get("chapter") or "").strip()
    mode = str(request.args.get("mode") or "").strip()
    return jsonify({"sessions": store.list_assistant_sessions(chapter_id=chapter_id, mode=mode)})


@app.post("/api/assistant/sessions/delete")
def assistant_sessions_delete():
    """批量删除多条 AI 历史会话。"""
    body = request.get_json(silent=True) or {}
    scopes = body.get("scopes") if isinstance(body, dict) else None
    if not isinstance(scopes, list) or not scopes:
        abort(400, description="请选择要删除的历史记录")
    deleted = store.delete_assistant_scopes([str(s) for s in scopes])
    return jsonify({"ok": True, "deleted": deleted})


@app.post("/api/assistant/sessions/meta")
def assistant_sessions_meta():
    """更新单条 AI 会话的重命名标题或置顶状态。"""
    body = request.get_json(silent=True) or {}
    scope = str(body.get("scope") or "").strip() if isinstance(body, dict) else ""
    if not scope:
        abort(400, description="缺少会话标识")
    title = body.get("title") if "title" in body else None
    pinned = body.get("pinned") if "pinned" in body else None
    meta = store.update_assistant_session_meta(
        scope,
        title=str(title) if title is not None else None,
        pinned=bool(pinned) if pinned is not None else None,
    )
    return jsonify({"ok": True, "meta": meta})


@app.get("/api/assistant/sessions/export")
def assistant_sessions_export():
    """导出指定 AI 会话为 Markdown 文件。"""
    from urllib.parse import quote

    scope = str(request.args.get("scope") or "").strip()
    if not scope:
        abort(400, description="缺少会话标识")
    messages = store.list_assistant_messages(scope)
    if not messages:
        abort(404, description="该对话暂无可导出的消息")
    meta = store.get_assistant_session_meta(scope)
    title = meta.get("title") or ""
    if not title:
        for m in messages:
            if m.get("role") == "user" and str(m.get("content") or "").strip():
                title = " ".join(str(m["content"]).split())[:28]
                break
    title = title or "AI对话记录"
    lines = [f"# {title}", ""]
    for m in messages:
        role_label = "提问" if m.get("role") == "user" else "AI 回答"
        content = str(m.get("content") or "").strip()
        if not content:
            continue
        lines.append(f"## {role_label}")
        lines.append("")
        lines.append(content)
        lines.append("")
    md = "\n".join(lines).rstrip() + "\n"
    safe_name = re.sub(r'[\\/:*?"<>|\r\n]+', "_", title).strip(" .") or "chat"
    filename = f"{safe_name}.md"
    resp = Response(md, mimetype="text/markdown; charset=utf-8")
    resp.headers["Content-Disposition"] = f"attachment; filename=\"chat.md\"; filename*=UTF-8''{quote(filename)}"
    return resp


@app.post("/api/assistant/messages/delete")
def assistant_messages_delete():
    """按消息 ID 批量删除当前会话中选定的单条/多条对话。"""
    body = request.get_json(silent=True) or {}
    ids = body.get("ids") if isinstance(body, dict) else None
    if not isinstance(ids, list) or not ids:
        abort(400, description="请选择要删除的对话消息")
    deleted = store.delete_assistant_messages([str(mid) for mid in ids])
    return jsonify({"ok": True, "deleted": deleted})


@app.get("/api/assistant/history")
def assistant_history():
    """读取指定课程作用域的 AI 备课助手对话历史。"""
    scope = str(request.args.get("scope") or "__global").strip() or "__global"
    return jsonify({"scope": scope, "messages": store.list_assistant_messages(scope)})


@app.post("/api/assistant/history/clear")
def assistant_history_clear():
    """清空指定课程作用域的 AI 备课助手对话历史。"""
    body = request.get_json(silent=True) or {}
    scope = str(body.get("scope") or "__global").strip() or "__global"
    deleted = store.clear_assistant_messages(scope)
    return jsonify({"ok": True, "scope": scope, "deleted": deleted})


@app.post("/api/assistant/chat")
def assistant_chat():
    """流式 AI 备课自由对话（SSE）：支持 `@知识点 / @页码 / @章节 / @习题` 精准上下文引用。"""
    from flask import stream_with_context
    from lectio import assistant as assistant_mod
    from lectio.llm import ApiError as LLMApiError
    from lectio.llm import BudgetExceeded

    body = request.get_json(silent=True) or {}
    if not isinstance(body, dict):
        abort(400, description="参数格式不对")
    prompt = str(body.get("prompt") or "").strip()
    if not prompt:
        abort(400, description="请输入提问或教学指令")
    if len(prompt) > 4000:
        abort(400, description="单次提问最多 4000 字")

    scope = str(body.get("scope") or body.get("groupId") or body.get("chapterId") or "__global").strip()
    group_id = str(body.get("groupId") or "").strip()
    chapter_id = str(body.get("chapterId") or "").strip()
    mentions = body.get("mentions") if isinstance(body.get("mentions"), list) else []

    course_name, chapter_dirs = _assistant_chapter_dirs(group_id, chapter_id)
    chapter_map = {name: path for name, path in chapter_dirs}

    client, resolved = _resolve_assistant_client(course_name, ASSISTANT_CHAT_BUDGET_CNY, "assistant", body)
    client.stage = "assistant_chat"

    assembled = assistant_mod.assemble_context(mentions, chapter_map, active_chapter_id=chapter_id)
    prior_history = store.list_assistant_messages(scope, limit=12)
    messages = assistant_mod.build_chat_messages(
        prompt,
        assembled["contextText"],
        history=prior_history,
        course_name=course_name,
    )
    user_msg = store.add_assistant_message(
        scope,
        "user",
        prompt,
        mode="ask",
        mentions=mentions[: assistant_mod.MAX_MENTIONS],
        sources=assembled["sources"],
    )

    def _sse(event: str, payload: dict[str, Any]) -> str:
        return f"event: {event}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"

    def generate_stream():
        yield _sse("meta", {
            "userMessage": user_msg,
            "sources": assembled["sources"],
            "model": resolved.text_model,
        })
        chunks: list[str] = []
        try:
            max_out = 8192 if getattr(client, "thinking", "") == "on" else 4096
            if hasattr(client, "chat_stream_parts"):
                stream_iter = client.chat_stream_parts(resolved.text_model, messages, temperature=0.4, max_tokens=max_out)
            else:
                stream_iter = (
                    ("content", p)
                    for p in client.chat_stream(resolved.text_model, messages, temperature=0.4, max_tokens=max_out)
                )
            for kind, piece in stream_iter:
                if kind == "reasoning":
                    yield _sse("reasoning", {"text": piece})
                else:
                    chunks.append(piece)
                    yield _sse("delta", {"text": piece})
            full_text = "".join(chunks).strip()
            assistant_msg = store.add_assistant_message(
                scope,
                "assistant",
                full_text,
                mode="ask",
                sources=assembled["sources"],
                cost_cny=round(client.spent_cny, 4),
            )
            yield _sse("done", {
                "message": assistant_msg,
                "costCny": round(client.spent_cny, 4),
            })
        except GeneratorExit:
            # 客户端点击「停止」断开流式连接时，把已生成出来的半截回答落库，防止刷新或切会话后丢失
            partial = "".join(chunks).strip()
            if partial:
                try:
                    store.add_assistant_message(
                        scope,
                        "assistant",
                        partial + "\n\n（已停止生成）",
                        mode="ask",
                        sources=assembled["sources"],
                        cost_cny=round(client.spent_cny, 4),
                    )
                except Exception:
                    pass
            raise
        except (BudgetExceeded, LLMApiError, Exception) as exc:
            partial = "".join(chunks).strip()
            if partial:
                store.add_assistant_message(
                    scope,
                    "assistant",
                    partial + f"\n\n（生成中断：{exc}）",
                    mode="ask",
                    sources=assembled["sources"],
                    cost_cny=round(client.spent_cny, 4),
                )
            yield _sse("error", {"error": str(exc)})

    return Response(
        stream_with_context(generate_stream()),
        mimetype="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.post("/api/assistant/exercises")
def assistant_generate_exercises():
    """基于 `@` 引用的知识点/页码与自由自然语言指令生成结构化草稿题（暂不写盘，支持勾选入库）。"""
    from lectio import assistant as assistant_mod
    from lectio.llm import BudgetExceeded

    body = request.get_json(silent=True) or {}
    if not isinstance(body, dict):
        abort(400, description="参数格式不对")
    prompt = str(body.get("prompt") or "").strip()
    if not prompt:
        abort(400, description="请写下你的出题要求（如「面向研究生生成 5 道更难的题」）")
    if len(prompt) > 4000:
        abort(400, description="指令最多 4000 字")

    scope = str(body.get("scope") or body.get("groupId") or body.get("chapterId") or "__global").strip()
    group_id = str(body.get("groupId") or "").strip()
    chapter_id = str(body.get("chapterId") or "").strip()
    mentions = body.get("mentions") if isinstance(body.get("mentions"), list) else []
    explicit_counts = body.get("counts") if isinstance(body.get("counts"), dict) else None
    req_preset = body.get("stylePreset") if "stylePreset" in body else None
    req_custom = body.get("customPrompt") if "customPrompt" in body else None

    if req_preset is not None and not isinstance(req_preset, str):
        abort(400, description="stylePreset 要是字符串")
    if req_custom is not None and not isinstance(req_custom, str):
        abort(400, description="customPrompt 要是字符串")

    course_name, chapter_dirs = _assistant_chapter_dirs(group_id, chapter_id)
    chapter_map = {name: path for name, path in chapter_dirs}

    client, resolved = _resolve_assistant_client(course_name, ASSISTANT_EXERCISE_BUDGET_CNY, "exercise", body)

    assembled = assistant_mod.assemble_context(mentions, chapter_map, active_chapter_id=chapter_id)
    try:
        result = assistant_mod.generate_exercise_drafts(
            client,
            resolved.text_model,
            prompt,
            assembled,
            chapter_map,
            style_preset=req_preset,
            custom_prompt=req_custom,
            explicit_counts=explicit_counts,
        )
    except ValueError as exc:
        abort(400, description=str(exc))
    except BudgetExceeded as exc:
        abort(402, description=str(exc))
    except RuntimeError as exc:
        abort(409, description=str(exc))

    drafts = result["questions"]
    focus_names = [s["label"] for s in result["sources"] if s.get("kind") == "point"]
    focus_desc = f"围绕「{'、'.join(focus_names[:3])}{'等' if len(focus_names) > 3 else ''}」" if focus_names else f"基于《{result['targetChapterTitle']}》"
    if drafts:
        summary_text = f"已{focus_desc}生成 {len(drafts)} 道草稿题，可勾选后一键加入《{result['targetChapterTitle']}》题库。"
    else:
        reason = "；".join(result["notes"]) if result["notes"] else "模型未返回符合质检规范的题目，请调整指令后重试。"
        summary_text = f"本次未能生成合格草稿题：{reason}"

    user_msg = store.add_assistant_message(
        scope,
        "user",
        prompt,
        mode="exercise",
        mentions=mentions[: assistant_mod.MAX_MENTIONS],
        sources=result["sources"],
    )
    assistant_msg = store.add_assistant_message(
        scope,
        "assistant",
        summary_text,
        mode="exercise",
        sources=result["sources"],
        drafts=drafts,
        cost_cny=round(client.spent_cny, 4),
    )

    return jsonify({
        "userMessage": user_msg,
        "assistantMessage": assistant_msg,
        "questions": drafts,
        "notes": result["notes"],
        "counts": result["counts"],
        "targetChapterId": result["targetChapterId"],
        "targetChapterTitle": result["targetChapterTitle"],
        "sources": result["sources"],
        "costCny": round(client.spent_cny, 4),
    })


@app.post("/api/courses/<path:course_id>/exercises/import-draft")
def exercises_import_draft(course_id: str):
    """把 AI 备课助手生成的草稿题一键写入本章 `习题.json`（默认未审核、自动去重并挂接知识图谱）。"""
    import uuid
    from lectio import exercises as ex

    directory = _course_dir_or_404(course_id)
    body = request.get_json(silent=True) or {}
    raw_list = body.get("questions")
    if not isinstance(raw_list, list) or not raw_list:
        abort(400, description="请至少选择 1 道要加入题库的题目")

    _, pages = _note_pages(directory)
    valid_pages = {int(p.index) for p in pages}
    kdata = knowledge.load(directory)
    catalog_pts = ex.point_catalog(kdata)
    data = ex.load(directory)
    existing = data["questions"]
    seen_pool: list[tuple[str, str]] = [
        (str(q.get("question") or ""), str(q.get("type") or ""))
        for q in existing
        if isinstance(q, dict) and str(q.get("question") or "").strip()
    ]

    now = time.strftime("%Y-%m-%d %H:%M:%S")
    to_add: list[dict[str, Any]] = []
    imported_draft_ids: list[str] = []
    skipped_duplicates = 0
    rejected_reasons: list[str] = []

    for raw in raw_list[:50]:
        if not isinstance(raw, dict):
            continue
        draft_id = str(raw.get("draftId") or "").strip()
        qtype = str(raw.get("type") or "single").strip().lower()
        if qtype not in ex.TYPE_LABELS:
            rejected_reasons.append(f"不支持的题型：{qtype}")
            continue
        # normalize_question 期望 page_number / page
        candidate = dict(raw)
        if "page_number" not in candidate and candidate.get("page"):
            candidate["page_number"] = candidate["page"]
        norm, err = ex.normalize_question(candidate, qtype, valid_pages, strict_explanation=False)
        if norm is None:
            rejected_reasons.append(err or "格式不符合要求")
            continue
        if ex._is_duplicate_in_pool(norm["question"], qtype, seen_pool):
            skipped_duplicates += 1
            if draft_id:
                imported_draft_ids.append(draft_id)
            continue
        seen_pool.append((norm["question"], qtype))
        if catalog_pts:
            norm["knowledge_points"], _ = ex.check_points(norm["knowledge_points"], norm["page"], catalog_pts)
        to_add.append({"id": uuid.uuid4().hex[:10], **norm, "reviewed": False, "created_at": now})
        if draft_id:
            imported_draft_ids.append(draft_id)

    if to_add:
        data["questions"] = [*to_add, *existing]
        ex.save(directory, data)

    msg_id = str(body.get("messageId") or "").strip()
    if msg_id and imported_draft_ids:
        store.mark_assistant_drafts_imported(msg_id, imported_draft_ids)

    return jsonify({
        **_exercise_payload(directory),
        "added": len(to_add),
        "addedIds": [q["id"] for q in to_add],
        "skippedDuplicates": skipped_duplicates,
        "importedDraftIds": imported_draft_ids,
        "rejected": rejected_reasons,
    })


@app.post("/api/assistant/rewrite")
def assistant_rewrite():
    """基于 `@` 引用的知识点或页码，按教师指令生成逐页口播讲稿/讲义改写草稿（预览后再写盘）。"""
    from lectio import assistant as assistant_mod
    from lectio.llm import BudgetExceeded

    body = request.get_json(silent=True) or {}
    if not isinstance(body, dict):
        abort(400, description="参数格式不对")
    prompt = str(body.get("prompt") or "").strip()
    if not prompt:
        abort(400, description="请写下具体的改写要求（如「讲得更详细并补一个类比」）")
    if len(prompt) > 4000:
        abort(400, description="指令最多 4000 字")

    target = str(body.get("target") or "script").strip().lower()
    if target not in ("script", "notes"):
        abort(400, description="target 只能是 script 或 notes")

    scope = str(body.get("scope") or body.get("groupId") or body.get("chapterId") or "__global").strip()
    group_id = str(body.get("groupId") or "").strip()
    chapter_id = str(body.get("chapterId") or "").strip()
    mentions = body.get("mentions") if isinstance(body.get("mentions"), list) else []
    try:
        active_page = int(body.get("activePage") or 0)
    except (TypeError, ValueError):
        active_page = 0

    course_name, chapter_dirs = _assistant_chapter_dirs(group_id, chapter_id)
    chapter_map = {name: path for name, path in chapter_dirs}

    client, resolved = _resolve_assistant_client(course_name, ASSISTANT_REWRITE_BUDGET_CNY, "assistant", body)
    client.stage = "assistant_rewrite"

    assembled = assistant_mod.assemble_context(mentions, chapter_map, active_chapter_id=chapter_id)
    try:
        result = assistant_mod.generate_script_rewrites(
            client,
            resolved.text_model,
            prompt,
            assembled,
            chapter_map,
            target=target,
            active_chapter_id=chapter_id,
            active_page=active_page,
        )
    except ValueError as exc:
        abort(400, description=str(exc))
    except BudgetExceeded as exc:
        abort(402, description=str(exc))
    except RuntimeError as exc:
        abort(409, description=str(exc))

    items = result["items"]
    tgt_label = "口播讲稿" if target == "script" else "课件讲义"
    page_nums = "、".join(f"第{it['page']}页" for it in items[:5])
    more = f"等 {len(items)} 页" if len(items) > 5 else f"（共 {len(items)} 页）"
    summary_text = f"已生成 {page_nums}{more}的{tgt_label}改写方案，对比确认后可一键写回对应页面（写回前会自动备份原稿）。"
    if result.get("truncated"):
        summary_text += f"（单次最多改写 {assistant_mod.MAX_REWRITE_PAGES} 页，本次已优先处理前 {assistant_mod.MAX_REWRITE_PAGES} 页）"

    user_msg = store.add_assistant_message(
        scope,
        "user",
        prompt,
        mode="rewrite",
        mentions=mentions[: assistant_mod.MAX_MENTIONS],
        sources=result["sources"],
    )
    assistant_msg = store.add_assistant_message(
        scope,
        "assistant",
        summary_text,
        mode="rewrite",
        sources=result["sources"],
        drafts=items,
        cost_cny=round(client.spent_cny, 4),
    )

    return jsonify({
        "userMessage": user_msg,
        "assistantMessage": assistant_msg,
        "items": items,
        "target": target,
        "truncated": bool(result.get("truncated")),
        "sources": result["sources"],
        "model": resolved.text_model,
        "costCny": round(client.spent_cny, 4),
    })


@app.post("/api/assistant/rewrite/apply")
def assistant_rewrite_apply():
    """将老师预览确认后的讲稿/讲义改写草稿安全写回磁盘（写回前自动备份原版本）。"""
    body = request.get_json(silent=True) or {}
    if not isinstance(body, dict):
        abort(400, description="参数格式不对")
    raw_items = body.get("items")
    if not isinstance(raw_items, list) or not raw_items:
        abort(400, description="请至少选择 1 页要应用的改写内容")

    sync_script = bool(body.get("syncScript", False))
    applied: list[dict[str, Any]] = []
    applied_draft_ids: list[str] = []
    skipped: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []

    for raw in raw_items[:20]:
        if not isinstance(raw, dict):
            continue
        draft_id = str(raw.get("draftId") or "").strip()
        cid = str(raw.get("chapterId") or "").strip()
        target = str(raw.get("target") or "script").strip().lower()
        try:
            page = int(raw.get("page") or 0)
        except (TypeError, ValueError):
            page = 0
        text = str(raw.get("text") or raw.get("after") or "").replace("\r\n", "\n").strip()

        if not cid or page <= 0 or target not in ("script", "notes") or not text:
            errors.append({"draftId": draft_id, "chapterId": cid, "page": page, "error": "参数不完整或正文为空"})
            continue

        try:
            directory = _course_dir_or_404(cid)
        except HTTPException as exc:
            errors.append({"draftId": draft_id, "chapterId": cid, "page": page, "error": str(exc.description or "未找到章节")})
            continue

        if _course_busy(directory.name):
            errors.append({"draftId": draft_id, "chapterId": cid, "page": page, "error": _busy_reason(directory.name)})
            continue

        if target == "script":
            if not (directory / "report.json").exists():
                errors.append({"draftId": draft_id, "chapterId": cid, "page": page, "error": "该章尚未生成讲稿"})
                continue
            target_path = _script_path(directory, page)
            previous = target_path.read_text(encoding="utf-8", errors="ignore") if target_path.exists() else ""
            if previous.replace("\r\n", "\n").strip() == text:
                skipped.append({"draftId": draft_id, "chapterId": cid, "page": page, "reason": "内容无变化"})
                if draft_id:
                    applied_draft_ids.append(draft_id)
                continue
            try:
                backup_path = _backup_script(directory, page, previous)
                stats = _apply_script_edit(directory, page, text)
            except HTTPException as exc:
                errors.append({"draftId": draft_id, "chapterId": cid, "page": page, "error": str(exc.description or "写回失败")})
                continue
            except OSError as exc:
                errors.append({"draftId": draft_id, "chapterId": cid, "page": page, "error": f"写盘失败：{_short(str(exc), 80)}"})
                continue
            applied.append({
                "draftId": draft_id,
                "chapterId": cid,
                "page": page,
                "target": "script",
                "backup": backup_path.name if backup_path else None,
                "chars": stats.get("chars", len(text)),
                "seconds": stats.get("seconds", 0),
                "audioStale": bool(stats.get("audioStale")),
            })
            if draft_id:
                applied_draft_ids.append(draft_id)
        else:
            texts_dir = directory / "notes"
            texts_dir.mkdir(parents=True, exist_ok=True)
            target_path = _notes_path(directory, page)
            previous = target_path.read_text(encoding="utf-8", errors="ignore") if target_path.exists() else ""
            if previous.replace("\r\n", "\n").strip() == text:
                skipped.append({"draftId": draft_id, "chapterId": cid, "page": page, "reason": "内容无变化"})
                if draft_id:
                    applied_draft_ids.append(draft_id)
                continue
            try:
                backup_path = _backup_notes(directory, page, previous) if target_path.exists() else None
                _atomic_write(target_path, text)
                _apply_note_edit(directory, page, text)
            except OSError as exc:
                errors.append({"draftId": draft_id, "chapterId": cid, "page": page, "error": f"写盘失败：{_short(str(exc), 80)}"})
                continue
            entry: dict[str, Any] = {
                "draftId": draft_id,
                "chapterId": cid,
                "page": page,
                "target": "notes",
                "backup": backup_path.name if backup_path else None,
                "chars": len(text),
            }
            if sync_script:
                entry["scriptSync"] = _sync_script_from_notes(directory, page)
            applied.append(entry)
            if draft_id:
                applied_draft_ids.append(draft_id)

    msg_id = str(body.get("messageId") or "").strip()
    if msg_id and applied_draft_ids:
        store.mark_assistant_drafts_applied(msg_id, applied_draft_ids)

    return jsonify({
        "ok": True,
        "applied": applied,
        "appliedCount": len(applied),
        "appliedDraftIds": applied_draft_ids,
        "skipped": skipped,
        "errors": errors,
    })


@app.post("/api/assistant/inline-edit")
def assistant_inline_edit():
    """课件编辑器划词局部 AI 精修：仅改写选中的片段并返回替换文本，由老师确认后替换。"""
    from lectio import assistant as assistant_mod
    from lectio.llm import BudgetExceeded

    body = request.get_json(silent=True) or {}
    if not isinstance(body, dict):
        abort(400, description="参数格式不对")

    chapter_id = str(body.get("chapterId") or "").strip()
    target = str(body.get("target") or "notes").strip().lower()
    selected_text = str(body.get("selectedText") or "")
    full_text = str(body.get("fullText") or "")
    instruction = str(body.get("instruction") or "").strip()
    if target not in ("notes", "script"):
        abort(400, description="target 只能是 notes 或 script")
    if not selected_text.strip():
        abort(400, description="请先选中一段要修改的文字")
    if not instruction:
        abort(400, description="请输入修改指令")
    try:
        page = int(body.get("page") or 0)
    except (TypeError, ValueError):
        page = 0

    client, resolved = _resolve_assistant_client(
        chapter_id or "局部精修",
        ASSISTANT_INLINE_BUDGET_CNY,
        "assistant",
        body,
    )
    client.stage = "assistant_inline"
    try:
        replacement = assistant_mod.inline_edit_text(
            client,
            resolved.text_model,
            target=target,
            selected_text=selected_text,
            full_text=full_text,
            instruction=instruction,
            chapter_title=chapter_id,
            page=page,
        )
    except ValueError as exc:
        abort(400, description=str(exc))
    except BudgetExceeded as exc:
        abort(402, description=str(exc))
    except RuntimeError as exc:
        abort(502, description=f"局部精修失败：{_short(str(exc), 160)}")

    return jsonify({
        "replacement": replacement,
        "model": resolved.text_model,
        "costCny": round(client.spent_cny, 4),
    })


@app.post("/api/courses/<path:course_id>/knowledge/ai-edit")
def knowledge_ai_edit(course_id: str):
    """知识图谱节点 AI 修改 / 拆分 / 拓展（返回修改前后对比预览与 nextSections，不直接落盘）。"""
    from lectio import assistant as assistant_mod
    from lectio.llm import BudgetExceeded

    directory = _course_dir_or_404(course_id)
    body = request.get_json(silent=True) or {}
    if not isinstance(body, dict):
        abort(400, description="参数格式不对")

    node_kind = str(body.get("nodeKind") or "point").strip().lower()
    instruction = str(body.get("instruction") or "").strip()
    if node_kind not in ("point", "section"):
        abort(400, description="nodeKind 只能是 point 或 section")
    if not instruction:
        abort(400, description="请输入修改或拓展要求")
    try:
        section_index = int(body.get("sectionIndex"))
    except (TypeError, ValueError):
        abort(400, description="sectionIndex 必须是整数")
    point_index: int | None = None
    if node_kind == "point":
        try:
            point_index = int(body.get("pointIndex"))
        except (TypeError, ValueError):
            abort(400, description="pointIndex 必须是整数")

    client, resolved = _resolve_assistant_client(
        directory.name,
        ASSISTANT_GRAPH_BUDGET_CNY,
        "assistant",
        body,
    )
    client.stage = "knowledge_ai_edit"
    try:
        preview = assistant_mod.ai_edit_knowledge_node(
            client,
            resolved.text_model,
            directory=directory,
            node_kind=node_kind,
            section_index=section_index,
            point_index=point_index,
            instruction=instruction,
        )
    except ValueError as exc:
        abort(400, description=str(exc))
    except BudgetExceeded as exc:
        abort(402, description=str(exc))
    except RuntimeError as exc:
        abort(502, description=f"AI 修改知识节点失败：{_short(str(exc), 160)}")

    return jsonify({
        **preview,
        "model": resolved.text_model,
        "costCny": round(client.spent_cny, 4),
    })


@app.get("/api/assistant/templates")
def assistant_templates_list():
    """列出个人自定义提示词模板与系统内置模板。"""
    from lectio import assistant as assistant_mod

    return jsonify({"templates": assistant_mod.list_prompt_templates()})


@app.post("/api/assistant/templates")
def assistant_templates_save():
    """新建或更新一条个人提示词模板。"""
    from lectio import assistant as assistant_mod

    body = request.get_json(silent=True) or {}
    try:
        return jsonify(assistant_mod.save_prompt_template(body))
    except ValueError as exc:
        abort(400, description=str(exc))


@app.post("/api/assistant/templates/<tid>/delete")
def assistant_templates_delete(tid: str):
    """删除一条自定义提示词模板。"""
    from lectio import assistant as assistant_mod

    try:
        return jsonify(assistant_mod.delete_prompt_template(tid))
    except ValueError as exc:
        abort(400, description=str(exc))


@app.post("/api/assistant/templates/import")
def assistant_templates_import():
    """批量导入 JSON 提示词模板（方便老师间共享）。"""
    from lectio import assistant as assistant_mod

    body = request.get_json(silent=True)
    try:
        return jsonify(assistant_mod.import_prompt_templates(body))
    except ValueError as exc:
        abort(400, description=str(exc))


_BLOCKED_WORK_ENTRIES = frozenset({
    "job-sources.json", "jobs", "courses.json", "trash", "notes-backup",
    "desktop-backend.log", "desktop-backend.prev.log",
})


@app.get("/files/<scope>/<path:rel>")
def files(scope: str, rel: str):
    """把产物里的图片 / 音频 / 视频喂给前端，拒绝路径穿越与 `.work` 内部状态/日志/回收站文件。"""
    roots = {"out": paths.DEFAULT_OUT_DIR, "work": paths.DEFAULT_WORK_DIR, "data": paths.DATA_DIR}
    root = roots.get(scope)
    if root is None:
        abort(404, description="scope 只能是 out / work / data")
    root_resolved = root.resolve()
    target = (root / rel).resolve()
    try:
        rel_parts = target.relative_to(root_resolved).parts
    except ValueError:
        abort(403, description="路径越界")
    if scope == "work" and rel_parts and rel_parts[0] in _BLOCKED_WORK_ENTRIES:
        abort(403, description="禁止访问内部状态或日志文件")
    if not target.is_file():
        abort(404, description=f"文件不存在：{rel}")
    response = send_file(target, conditional=True)
    response.headers["X-Content-Type-Options"] = "nosniff"
    if str(request.args.get("download") or "").strip().lower() in ("1", "true", "yes"):
        raw_name = str(request.args.get("name") or "").strip()
        safe_name = re.sub(r'[\\/:*?"<>|\r\n\t]+', "_", raw_name).strip(" .") or target.name
        return _as_download(response, safe_name, target.name)
    return response


@app.errorhandler(HTTPException)
def _http_error(error: HTTPException):
    """所有 HTTP 错误都回 **JSON**（前端只认 JSON，HTML 错误页会让它拿不到原因）。

    以前只给 404 注册了处理函数，于是 `abort(400, description="...")` 返回的是 Flask 的
    HTML 错误页——界面上就只能显示"请求失败"，看不到"章节号必须是 1~99 的整数"这种话。
    """
    return (
        jsonify(
            {
                "error": (error.name or "error").lower().replace(" ", "_"),
                "message": getattr(error, "description", "") or (error.name or "请求失败"),
                "status": error.code,
            }
        ),
        error.code,
    )


@app.before_request
def _log():
    if request.path.startswith("/api/"):
        _REQ_LOG.append({"at": time.strftime("%H:%M:%S"), "path": request.path})
        del _REQ_LOG[:-50]


def existing_instance(host: str, port: int, timeout: float = 1.5) -> dict[str, Any] | None:
    """探测这个端口上是不是已经有我们自己的服务在跑。

    桌面壳（或人）在启动前调它：有就直接复用，避免 Windows 上两个进程静默绑同一端口。
    返回 health 的 JSON；不是我们的服务或连不上就返回 None。
    """
    url = f"http://{host}:{port}/api/health"
    try:
        with urllib.request.urlopen(url, timeout=timeout) as response:  # noqa: S310 - 只探本机回环
            data = json.loads(response.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError):
        return None
    return data if data.get("service") == SERVICE else None


def _loopback(host: str) -> bool:
    from lectio.net import is_loopback_host
    return is_loopback_host(host)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="本机 API（桌面端 sidecar）：把 output/ 里的产物喂给界面")
    parser.add_argument("--host", default="127.0.0.1", help="默认只监听回环；换地址会把产物暴露到局域网")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--debug", action="store_true")
    parser.add_argument("--force", action="store_true", help="端口上已有实例时也强行再起一个（调试用）")
    args = parser.parse_args(argv)

    if not _loopback(args.host):
        print(f"⚠️ 监听 {args.host} 会把课件产物与讲义暴露到局域网；桌面端 sidecar 应当只监听回环。")

    running = existing_instance(args.host, args.port)
    if running and not args.force:
        print(
            f"已经有一个本机 API 在 http://{args.host}:{args.port}"
            f"（pid {running.get('pid')} · v{running.get('version')} · 起了 {running.get('uptimeSeconds')} 秒）"
        )
        print("直接用它即可。要另起一个请换 --port；--force 可强起（Windows 上会静默共用端口，请求可能落到旧代码）。")
        return 0

    print(f"版本：v{__version__}（pid {os.getpid()}）")
    print(f"产物目录：{paths.DEFAULT_OUT_DIR}（{len(_course_dirs())} 门课）")
    print(f"监听：http://{args.host}:{args.port}/api/health")
    app.config["LOOPBACK_ONLY"] = _loopback(args.host)
    # 任务记录落库 + 把上次没跑完的标成"已中断"。只在真正的服务进程里开，测试不走这里。
    interrupted = runner.enable_persistence()
    runner.set_max_concurrent(providers_mod.batch_concurrency())
    print(f"状态库：{store.db_path()}"
          + (f"（{interrupted} 个任务在上次关闭时还没跑完，已标为中断）" if interrupted else ""))
    def _bg_startup() -> None:
        _expand_leftover_zips()
        _read_pages_of_leftover_imports()

    threading.Thread(target=_bg_startup, daemon=True).start()
    debug_mode = bool(args.debug) and not paths.FROZEN and _loopback(args.host)
    app.run(host=args.host, port=args.port, debug=debug_mode, threaded=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
