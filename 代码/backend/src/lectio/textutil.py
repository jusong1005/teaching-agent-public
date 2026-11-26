"""文本与图片的清洗、压缩工具。"""

from __future__ import annotations

import io
import re
from pathlib import Path

from .config import JPEG_MAX_WIDTH, JPEG_QUALITY
from .pacing import PAUSE_MARK


# ---------------------------------------------------------------- 图片

def shrink_for_api(image_path: Path) -> bytes:
    """把渲染图压成适合上传的 JPEG。

    实测（1920x1440 的 PPT 渲染图）：
        原始 PNG            平均 430 KB
        JPEG 质量 80        约 135 KB
        1600 宽 + JPEG q85  约 122 KB

    两种降级策略是不同的：
    - **没装 Pillow** → 返回原图，功能不受影响，只是传输量大 3.5 倍。
    - **文件读不到 / 图片损坏** → 直接抛错，不静默降级。

    为什么后者要抛错：如果这里悄悄返回空内容或让上层退回纯文本模式，
    教师只会看到「这页讲义质量莫名变差」，完全不知道是渲染图丢了。
    抛出去会被记进 report.json 的 failed 字段，问题才可见。
    """
    try:
        from PIL import Image
    except ImportError:
        return Path(image_path).read_bytes()

    with Image.open(image_path) as im:
        if im.mode != "RGB":
            im = im.convert("RGB")

        w, h = im.size
        if w > JPEG_MAX_WIDTH:
            im = im.resize((JPEG_MAX_WIDTH, int(h * JPEG_MAX_WIDTH / w)), Image.LANCZOS)

        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=JPEG_QUALITY, optimize=True)
        return buf.getvalue()


# ---------------------------------------------------------------- 文本

#: 模型偶尔会漏出的开场白，与提示词要求冲突，需要清掉
_OPENING_LINE = re.compile(r"^(大家好|这节课|今天)[，,、].{0,20}$", re.MULTILINE)


def clean_note(text: str) -> str:
    """清掉模型可能残留的 Markdown 符号与违规开场白。

    提示词里已经明确要求「不要输出 #、*、- 等字符」，但模型偶尔会漏，
    这里做一道兜底。注意：**编造和遗漏是清不掉的，只能靠人工或 P7 自检。**
    """
    t = (text or "").strip()
    t = re.sub(r"^```[a-zA-Z]*\s*", "", t)          # 开头的代码块标记
    t = re.sub(r"\s*```$", "", t)                    # 结尾的代码块标记
    t = re.sub(r"^#{1,6}\s*", "", t, flags=re.MULTILINE)     # 标题
    t = re.sub(r"^\s*[-*+]\s+", "", t, flags=re.MULTILINE)   # 列表符号
    t = re.sub(r"\*\*(.+?)\*\*", r"\1", t)           # 粗体
    t = re.sub(r"__(.+?)__", r"\1", t)
    t = _OPENING_LINE.sub("", t)
    t = re.sub(r"\n{3,}", "\n\n", t)
    return t.strip()


#: 送 TTS 前需要留意的符号（会被念成「乘号」「斜杠」等）
SPEECH_UNFRIENDLY = re.compile(r"[=×÷≈≤≥∑∫√+\-*/()\[\]{}<>^_]")


# ---------------------------------------------------------------- 讲稿清洗

#: 模型偶尔会把页码标签写进正文，例如 `[Slide 3 - 标题]`、`第 3 页：`。
#: 两种处理：
#:   ① 整行就是一个方括号标签 → 整行丢掉（标签里的「标题」也是多余的）；
#:   ② 行首带标签 + 分隔符 → 只削掉标签部分。
#: 分隔符是**必需**的，否则「10 页的内容可以压缩成一张图」这种正常句子
#: 会被误伤，前半句被吃掉。
_SCRIPT_LABEL_LINE = re.compile(
    r"^[\[【(（]\s*(?:slide\s*\d+|第?\s*\d+\s*页)[^\]】)）]*[\]】)）]\s*$",
    re.IGNORECASE)
_SCRIPT_LABEL_PREFIX = re.compile(
    r"^[\[【(（]?\s*(?:slide\s*\d+|第?\s*\d+\s*页)\s*[\]】)）]?\s*[-—–－:：]\s*",
    re.IGNORECASE)

#: 各种写法的停顿标记，统一成 PAUSE_MARK
_PAUSE_VARIANTS = re.compile(
    r"\[\s*(?:pause|停顿)\s*\]|【\s*(?:pause|停顿)\s*】|[(（]\s*(?:pause|停顿)\s*[)）]",
    re.IGNORECASE)
_DUP_PAUSE = re.compile(r"(?:\[停顿\]\s*){2,}")


def normalize_pause_marks(text: str) -> str:
    """把各种写法的停顿标记统一成 `[停顿]`，并去掉连续的重复标记（保留兼容旧数据工具）。"""
    t = _PAUSE_VARIANTS.sub(PAUSE_MARK, text or "")
    return _DUP_PAUSE.sub(PAUSE_MARK, t)


def strip_pause_variants(text: str) -> str:
    """彻底剥离讲稿中各种写法的停顿标记（`[停顿]`、`[PAUSE]`、`（停顿）`、`【停顿】`等）。"""
    t = _PAUSE_VARIANTS.sub("", text or "")
    t = re.sub(r"[ \t]{2,}", " ", t)
    t = re.sub(r" *\n *", "\n", t)
    return t


def strip_script_labels(text: str) -> str:
    """删掉模型自作主张加的页码标签（`[Slide 3 - 标题]`、`第 3 页：`）。"""
    out: list[str] = []
    for line in (text or "").splitlines():
        if _SCRIPT_LABEL_LINE.match(line):
            continue
        stripped = _SCRIPT_LABEL_PREFIX.sub("", line).strip()
        if not stripped and line.strip():
            continue                       # 整行只有标签，削完就空了
        out.append(stripped)
    return "\n".join(out)


def clean_script(text: str) -> str:
    """清洗阶段④ 产出的口播讲稿。

    比 `clean_note()` 多两件事：剥掉各种停顿标记、删掉页码标签。
    讲稿靠自然标点与换行控制朗读节奏，正文中不再保留 `[停顿]` 标记。
    """
    t = clean_note(text)
    t = strip_script_labels(t)
    t = strip_pause_variants(t)
    t = re.sub(r"\n{3,}", "\n\n", t)
    return t.strip()


#: 讲稿成稿里**确实会被念错**的符号。比 `SPEECH_UNFRIENDLY` 窄：
#: - `×÷≈` 这些有固定读法，`tts.apply_symbol_readings` 直接替换，不用过模型；
#: - 连字符不算：`MPEG-1`、`CD-I`、`3-5 个` 合成引擎都念得对。
SPEECH_SYMBOLS = re.compile(r"[=+*/^_<>(){}\[\]|\\]")

_BRACKET_MARK = re.compile(r"\[[^\[\]]{0,12}\]")
#: 全大写缩写之间的斜杠是术语的一部分（`TCP/IP`、`I/O`、`A/D`），照着字母念就对；
#: `km/h`、`Mb/s` 这种单位写法带小写字母，仍然要改成「千米每小时」。
_ACRONYM_SLASH = re.compile(r"(?<![A-Za-z])[A-Z]{1,5}(?:/[A-Z]{1,5})+(?![A-Za-z])")


def speech_symbols(text: str) -> list[str]:
    """讲稿里会被语音合成念错的符号（`[停顿]` 这类标记不算）。"""
    t = _BRACKET_MARK.sub("", text or "")
    return SPEECH_SYMBOLS.findall(_ACRONYM_SLASH.sub("", t))


def needs_speech_normalize(text: str) -> bool:
    """判断这段讲义送 TTS 前是否需要术语/公式规范化（对应提示词 P6）。

    实测这 6 份课件里约 7 页含计算式，例如：
        1024×768*24/8=2.26MB
        解：数据量=（44100×l6）÷8×2×60 ≈10 Mb
    """
    return bool(SPEECH_UNFRIENDLY.search(text or ""))


def parse_page_spec(spec: str) -> set[int]:
    """解析 `--pages` 参数，支持 `1-10`、`3,5,8`、`1-3,7`。"""
    keep: set[int] = set()
    for part in (spec or "").split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            a, b = part.split("-", 1)
            keep.update(range(int(a), int(b) + 1))
        else:
            keep.add(int(part))
    return keep
