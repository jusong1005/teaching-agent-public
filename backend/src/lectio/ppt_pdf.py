"""纯 Python 免外部软件的 PPT / PPTX → PDF 转换器（配合 pypdfium2 逐页转高清图片）。

设计目标
--------
1. **零外部依赖软件**：不启动 PowerPoint / WPS / Keynote / LibreOffice，无弹窗、无系统授权提示、无未激活报错。
2. **标准 PPT → PDF → 图片 链路**：将 `.pptx`（OpenXML）与老式 `.ppt`（OLE2）直接排印输出为多页 PDF，
   随后统一交由 `ppt.render_pdf_pages`（`pypdfium2`）栅格化为 `Slide001.png`…。
3. **高保真版式与视觉还原**：
   - 解析母版（Slide Master）与版式（Slide Layout）背景、主题色（`clrScheme` + 明度/色调/透明修饰）、装饰图形与分隔线；
   - 支持真正的 **多色标 RGBA 线性渐变**（`<a:gradFill>` 含角度 `ang` 与逐色标透明度 `alpha`），覆盖形状填充、边框与 **渐变文字**；
   - 完整继承占位符（Placeholder）与 `<p:style><a:fontRef>` 的位置、字号、加粗、颜色、对齐与项目符号，并在无显式字色时按画布实拍背景亮度自动适配对比度；
   - 递归展开组合形状（Group Shapes）并做精确子坐标系仿射变换，支持旋转（`rot`）与翻转（`flipH`/`flipV`）；
   - 还原常见矢量几何体：`roundRect`（精确 `adj` 圆角）、`ellipse`、`arc`（精确 `adj1`/`adj2` 进度弧）、`donut`（空心圆环）、
     `parallelogram`、`trapezoid`、`hexagon`、`diamond`、`triangle`/`flowChartExtract`、`mathPlus`、`pentagon`/`chevron`/`homePlate` 及连接线；
   - 原位合成内嵌位图（支持 `srcRect` 裁剪与透明通道）、表格及图表/SmartArt 文本卡片；
   - 自动匹配 macOS（苹方 / 黑体）、Windows（微软雅黑 / 黑体）与 Linux（思源黑体 / 文泉驿）系统字体，支持中英混排断行与文本框防溢出缩放。
"""

from __future__ import annotations

import colorsys
import hashlib
import io
import math
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

from .config import RENDER_HEIGHT, RENDER_WIDTH

A_NS = "http://schemas.openxmlformats.org/drawingml/2006/main"
P_NS = "http://schemas.openxmlformats.org/presentationml/2006/main"
R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
C_NS = "http://schemas.openxmlformats.org/drawingml/2006/chart"
NS = {"a": A_NS, "p": P_NS, "r": R_NS, "c": C_NS}

EMU_PER_PT = 12700.0


def _first_el(*items: ET.Element | None) -> ET.Element | None:
    for item in items:
        if item is not None:
            return item
    return None


def _fit_even(page_w: float, page_h: float, width: int, height: int) -> tuple[int, int]:
    if page_w <= 0 or page_h <= 0:
        return width - width % 2, height - height % 2
    scale = min(width / page_w, height / page_h)
    w, h = round(page_w * scale), round(page_h * scale)
    if abs(w - width) <= 2:
        w = width
    if abs(h - height) <= 2:
        h = height
    return max(2, w - w % 2), max(2, h - h % 2)


def _find_cjk_font(bold: bool = False) -> tuple[str | None, int]:
    """返回 (字体路径, ttc 索引)。按平台优先选择最清晰的原生中文字体。"""
    if sys.platform == "darwin":
        candidates = (
            [
                ("/System/Library/Fonts/PingFang.ttc", 2),   # PingFang SC Semibold / Medium
                ("/System/Library/Fonts/STHeiti Medium.ttc", 0),
                ("/System/Library/Fonts/PingFang.ttc", 0),
                ("/Library/Fonts/Arial Unicode.ttf", 0),
                ("/System/Library/Fonts/Supplemental/Arial Unicode.ttf", 0),
                ("/System/Library/Fonts/Helvetica.ttc", 0),
            ]
            if bold
            else [
                ("/System/Library/Fonts/PingFang.ttc", 0),
                ("/System/Library/Fonts/STHeiti Light.ttc", 0),
                ("/System/Library/Fonts/STHeiti Medium.ttc", 0),
                ("/Library/Fonts/Arial Unicode.ttf", 0),
                ("/System/Library/Fonts/Supplemental/Arial Unicode.ttf", 0),
                ("/System/Library/Fonts/Helvetica.ttc", 0),
            ]
        )
    elif sys.platform == "win32":
        candidates = (
            [
                (r"C:\Windows\Fonts\msyhbd.ttc", 0),
                (r"C:\Windows\Fonts\simhei.ttf", 0),
                (r"C:\Windows\Fonts\msyh.ttc", 0),
                (r"C:\Windows\Fonts\simsun.ttc", 0),
                (r"C:\Windows\Fonts\arialbd.ttf", 0),
            ]
            if bold
            else [
                (r"C:\Windows\Fonts\msyh.ttc", 0),
                (r"C:\Windows\Fonts\simhei.ttf", 0),
                (r"C:\Windows\Fonts\simsun.ttc", 0),
                (r"C:\Windows\Fonts\arial.ttf", 0),
            ]
        )
    else:
        candidates = (
            [
                ("/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc", 0),
                ("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc", 0),
                ("/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc", 0),
                ("/usr/share/fonts/truetype/wqy/wqy-microhei.ttc", 0),
                ("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 0),
            ]
            if bold
            else [
                ("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc", 0),
                ("/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc", 0),
                ("/usr/share/fonts/truetype/wqy/wqy-microhei.ttc", 0),
                ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 0),
            ]
        )
    for path_str, idx in candidates:
        if Path(path_str).is_file():
            return path_str, idx
    return None, 0


class _FontPool:
    def __init__(self) -> None:
        from PIL import ImageFont

        self._ImageFont = ImageFont
        self._reg = _find_cjk_font(bold=False)
        self._bold = _find_cjk_font(bold=True)
        self._cache: dict[tuple[bool, int], object] = {}

    def get(self, px: float, bold: bool = False):
        size = max(10, min(320, int(round(px))))
        key = (bold, size)
        if key not in self._cache:
            path, idx = self._bold if bold else self._reg
            font = None
            if path:
                for try_idx in (idx, 0):
                    try:
                        font = self._ImageFont.truetype(path, size, index=try_idx)
                        break
                    except Exception:
                        continue
            self._cache[key] = font or self._ImageFont.load_default()
        return self._cache[key]


# ---------------------------------------------------------------- 颜色、主题与渐变

class _GradientSpec:
    """OpenXML `<a:gradFill>` 线性渐变描述符。"""

    __slots__ = ("stops", "angle_deg")

    def __init__(self, stops: list[tuple[float, tuple[int, int, int, int]]], angle_deg: float = 90.0) -> None:
        self.stops = sorted(stops, key=lambda x: x[0])
        self.angle_deg = angle_deg

    def sample(self, t: float) -> tuple[int, int, int, int]:
        if not self.stops:
            return (255, 255, 255, 255)
        if t <= self.stops[0][0]:
            return self.stops[0][1]
        if t >= self.stops[-1][0]:
            return self.stops[-1][1]
        for i in range(len(self.stops) - 1):
            p0, c0 = self.stops[i]
            p1, c1 = self.stops[i + 1]
            if p0 <= t <= p1:
                span = p1 - p0
                f = (t - p0) / span if span > 1e-6 else 0.0
                return (
                    int(round(c0[0] + (c1[0] - c0[0]) * f)),
                    int(round(c0[1] + (c1[1] - c0[1]) * f)),
                    int(round(c0[2] + (c1[2] - c0[2]) * f)),
                    int(round(c0[3] + (c1[3] - c0[3]) * f)),
                )
        return self.stops[-1][1]

    def representative_rgba(self) -> tuple[int, int, int, int]:
        """代表色（用于纯色线/文字回退）：优先取不透明度最高色标的中位融合色。"""
        opaque = [c for _, c in self.stops if c[3] >= 120] or [c for _, c in self.stops]
        if not opaque:
            return (255, 255, 255, 255)
        if len(opaque) == 1:
            return opaque[0]
        return self.sample(0.35)


def _hex_rgb(val: str) -> tuple[int, int, int] | None:
    s = (val or "").strip().lstrip("#")
    if len(s) == 6:
        try:
            return int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16)
        except ValueError:
            return None
    return None


def _apply_color_transforms(rgb: tuple[int, int, int], el: ET.Element) -> tuple[int, int, int, int]:
    r, g, b = (c / 255.0 for c in rgb)
    h, lum, sat = colorsys.rgb_to_hls(r, g, b)
    alpha = 1.0
    for ch in el:
        tag = ch.tag.rsplit("}", 1)[-1]
        raw = ch.get("val")
        if raw is None:
            continue
        try:
            v = int(raw) / 100000.0
        except ValueError:
            continue
        if tag == "lumMod":
            lum *= v
        elif tag == "lumOff":
            lum += v
        elif tag == "satMod":
            sat *= v
        elif tag == "satOff":
            sat += v
        elif tag == "tint":
            r, g, b = colorsys.hls_to_rgb(h, max(0.0, min(1.0, lum)), max(0.0, min(1.0, sat)))
            r = 1.0 - (1.0 - r) * v
            g = 1.0 - (1.0 - g) * v
            b = 1.0 - (1.0 - b) * v
            h, lum, sat = colorsys.rgb_to_hls(r, g, b)
        elif tag == "shade":
            r, g, b = colorsys.hls_to_rgb(h, max(0.0, min(1.0, lum)), max(0.0, min(1.0, sat)))
            r, g, b = r * v, g * v, b * v
            h, lum, sat = colorsys.rgb_to_hls(r, g, b)
        elif tag == "alpha":
            alpha = max(0.0, min(1.0, v))
    lum = max(0.0, min(1.0, lum))
    sat = max(0.0, min(1.0, sat))
    nr, ng, nb = colorsys.hls_to_rgb(h, lum, sat)
    return (
        int(round(nr * 255)),
        int(round(ng * 255)),
        int(round(nb * 255)),
        int(round(alpha * 255)),
    )


_PRESET_COLORS: dict[str, tuple[int, int, int]] = {
    "black": (0, 0, 0),
    "white": (255, 255, 255),
    "red": (220, 38, 38),
    "dkred": (153, 27, 27),
    "blue": (37, 99, 235),
    "dkblue": (30, 58, 138),
    "ltblue": (147, 197, 253),
    "green": (22, 163, 74),
    "dkgreen": (20, 83, 45),
    "yellow": (234, 179, 8),
    "orange": (234, 88, 12),
    "purple": (147, 51, 234),
    "gray": (128, 128, 128),
    "grey": (128, 128, 128),
    "ltgray": (212, 212, 216),
    "dkgray": (82, 82, 91),
    "cyan": (6, 182, 212),
    "teal": (13, 148, 136),
}


def _parse_theme(master) -> dict[str, tuple[int, int, int]]:
    colors: dict[str, tuple[int, int, int]] = {
        "dk1": (17, 24, 39),
        "lt1": (255, 255, 255),
        "dk2": (31, 73, 125),
        "lt2": (238, 236, 225),
        "accent1": (68, 114, 196),
        "accent2": (237, 125, 49),
        "accent3": (165, 165, 165),
        "accent4": (255, 192, 0),
        "accent5": (91, 155, 213),
        "accent6": (112, 173, 71),
        "hlink": (5, 99, 193),
        "folHlink": (149, 79, 114),
    }
    try:
        for rel in master.part.rels.values():
            if "theme" in (rel.reltype or ""):
                root = ET.fromstring(rel.target_part.blob)
                scheme = root.find(".//a:clrScheme", NS)
                if scheme is not None:
                    for ch in scheme:
                        name = ch.tag.rsplit("}", 1)[-1]
                        srgb = ch.find("a:srgbClr", NS)
                        sys_clr = ch.find("a:sysClr", NS)
                        rgb = None
                        if srgb is not None:
                            rgb = _hex_rgb(srgb.get("val", ""))
                        elif sys_clr is not None:
                            rgb = _hex_rgb(sys_clr.get("lastClr", "") or sys_clr.get("val", ""))
                        if rgb is not None:
                            colors[name] = rgb
                break
    except Exception:
        pass

    clr_map = {
        "bg1": "lt1",
        "tx1": "dk1",
        "bg2": "lt2",
        "tx2": "dk2",
    }
    try:
        cm = master._element.find("p:clrMap", NS)
        if cm is not None:
            for k, v in cm.attrib.items():
                short = k.rsplit("}", 1)[-1]
                if v in colors:
                    clr_map[short] = v
    except Exception:
        pass
    for alias, target in clr_map.items():
        if target in colors:
            colors[alias] = colors[target]
    return colors


def _extract_color_from_node(
    node: ET.Element | None,
    theme: dict[str, tuple[int, int, int]],
    ph_clr: tuple[int, int, int] | None = None,
) -> tuple[int, int, int, int] | None:
    if node is None:
        return None
    srgb = node.find("a:srgbClr", NS)
    if srgb is not None:
        rgb = _hex_rgb(srgb.get("val", ""))
        return _apply_color_transforms(rgb, srgb) if rgb else None
    scheme = node.find("a:schemeClr", NS)
    if scheme is not None:
        val = scheme.get("val", "")
        rgb = ph_clr if (val == "phClr" and ph_clr is not None) else theme.get(val)
        return _apply_color_transforms(rgb, scheme) if rgb else None
    sys_clr = node.find("a:sysClr", NS)
    if sys_clr is not None:
        rgb = _hex_rgb(sys_clr.get("lastClr", ""))
        if rgb is None:
            v = (sys_clr.get("val") or "").lower()
            rgb = (255, 255, 255) if "window" in v and "text" not in v else (0, 0, 0)
        return _apply_color_transforms(rgb, sys_clr)
    prst = node.find("a:prstClr", NS)
    if prst is not None:
        rgb = _PRESET_COLORS.get((prst.get("val") or "").lower())
        return _apply_color_transforms(rgb, prst) if rgb else None
    return None


def _parse_gradient(gf: ET.Element | None, theme: dict[str, tuple[int, int, int]]) -> _GradientSpec | None:
    if gf is None:
        return None
    stops: list[tuple[float, tuple[int, int, int, int]]] = []
    for gs in gf.findall(".//a:gs", NS):
        c = _extract_color_from_node(gs, theme)
        if c is None:
            continue
        try:
            pos = max(0.0, min(1.0, int(gs.get("pos", "0")) / 100000.0))
        except ValueError:
            pos = 0.0
        stops.append((pos, c))
    if not stops:
        return None
    lin = gf.find("a:lin", NS)
    angle_deg = 90.0
    if lin is not None and lin.get("ang") is not None:
        try:
            angle_deg = (int(lin.get("ang", "5400000")) / 60000.0) % 360.0
        except ValueError:
            angle_deg = 90.0
    return _GradientSpec(stops, angle_deg)


def _make_gradient_image(w: int, h: int, grad: _GradientSpec):
    """快速生成 RGBA 线性渐变图（支持任意角度与逐色标 alpha 透明过渡）。"""
    from PIL import Image

    w = max(1, int(w))
    h = max(1, int(h))
    ang = grad.angle_deg % 360.0
    # 水平（0 / 180）与垂直（90 / 270）走 1D 拉伸极速路径
    if min(abs(ang - 0.0), abs(ang - 360.0), abs(ang - 180.0)) < 15.0:
        rev = abs(ang - 180.0) < 15.0
        strip = Image.new("RGBA", (w, 1))
        px = strip.load()
        denom = max(1, w - 1)
        for i in range(w):
            t = 1.0 - (i / denom) if rev else (i / denom)
            px[i, 0] = grad.sample(t)
        return strip.resize((w, h), Image.Resampling.NEAREST)
    if min(abs(ang - 90.0), abs(ang - 270.0)) < 15.0:
        rev = abs(ang - 270.0) < 15.0
        strip = Image.new("RGBA", (1, h))
        px = strip.load()
        denom = max(1, h - 1)
        for j in range(h):
            t = 1.0 - (j / denom) if rev else (j / denom)
            px[0, j] = grad.sample(t)
        return strip.resize((w, h), Image.Resampling.NEAREST)

    # 斜角渐变：先在 96x96 栅格计算再平滑放大，兼顾速度与视觉顺滑度
    gw, gh = min(w, 96), min(h, 96)
    rad = math.radians(ang)
    dx, dy = math.cos(rad), math.sin(rad)
    corners = [(-0.5 * dx - 0.5 * dy), (0.5 * dx - 0.5 * dy), (-0.5 * dx + 0.5 * dy), (0.5 * dx + 0.5 * dy)]
    lo, hi = min(corners), max(corners)
    span = max(1e-6, hi - lo)
    small = Image.new("RGBA", (gw, gh))
    px = small.load()
    dw = max(1, gw - 1)
    dh = max(1, gh - 1)
    for j in range(gh):
        ny = (j / dh) - 0.5
        for i in range(gw):
            nx = (i / dw) - 0.5
            t = max(0.0, min(1.0, (nx * dx + ny * dy - lo) / span))
            px[i, j] = grad.sample(t)
    return small.resize((w, h), Image.Resampling.BILINEAR)


def _resolve_paint(
    container: ET.Element | None,
    style_el: ET.Element | None,
    theme: dict[str, tuple[int, int, int]],
) -> tuple[int, int, int, int] | _GradientSpec | None:
    """解析 spPr / bgPr / tcPr 的填充（纯色 RGBA、线性渐变 _GradientSpec 或全透明 (0,0,0,0)）。"""
    if container is not None:
        if container.find("a:noFill", NS) is not None:
            return (0, 0, 0, 0)
        sf = container.find("a:solidFill", NS)
        if sf is not None:
            c = _extract_color_from_node(sf, theme)
            if c is not None:
                return c
        gf = container.find("a:gradFill", NS)
        if gf is not None:
            g = _parse_gradient(gf, theme)
            if g is not None:
                return g
    if style_el is not None:
        fref = style_el.find("a:fillRef", NS)
        if fref is not None:
            try:
                idx = int(fref.get("idx", "0"))
            except ValueError:
                idx = 0
            if idx > 0:
                c = _extract_color_from_node(fref, theme, ph_clr=theme.get("accent1"))
                if c is not None:
                    return c
    return None


def _resolve_line(
    sp_pr: ET.Element | None,
    style_el: ET.Element | None,
    theme: dict[str, tuple[int, int, int]],
    emu_to_px: float,
) -> tuple[tuple[int, int, int, int] | _GradientSpec, int] | None:
    """解析形状边框：当 spPr 已显式声明 `<a:ln>`（含 `noFill` / `gradFill` / `solidFill`）时绝不误落入 `lnRef`。"""
    ln = sp_pr.find("a:ln", NS) if sp_pr is not None else None
    if ln is not None:
        if ln.find("a:noFill", NS) is not None:
            return None
        width_emu = 12700
        if ln.get("w"):
            try:
                width_emu = int(ln.get("w", "12700"))
            except ValueError:
                width_emu = 12700
        px_w = max(1, int(round(width_emu * emu_to_px)))
        sf = ln.find("a:solidFill", NS)
        if sf is not None:
            c = _extract_color_from_node(sf, theme)
            if c is not None and c[3] > 0:
                return c, px_w
            return None
        gf = ln.find("a:gradFill", NS)
        if gf is not None:
            g = _parse_gradient(gf, theme)
            if g is not None:
                return g, px_w
            return None
        # `<a:ln>` 只有宽度没有显式填充：才尝试从 lnRef 取色
        if style_el is not None:
            lref = style_el.find("a:lnRef", NS)
            if lref is not None:
                try:
                    idx = int(lref.get("idx", "0"))
                except ValueError:
                    idx = 0
                if idx > 0:
                    c = _extract_color_from_node(lref, theme, ph_clr=theme.get("accent1"))
                    if c is not None and c[3] > 0:
                        return c, px_w
        return None

    # spPr 完全没有 `<a:ln>` 时：只有不带自定义 gradFill 的标准主题形状才参考 lnRef（避免设计师卡片被套上 Office 默认阴影边框）
    if style_el is not None and (sp_pr is None or sp_pr.find("a:gradFill", NS) is None):
        lref = style_el.find("a:lnRef", NS)
        if lref is not None:
            try:
                idx = int(lref.get("idx", "0"))
            except ValueError:
                idx = 0
            if idx > 0:
                c = _extract_color_from_node(lref, theme, ph_clr=theme.get("accent1"))
                if c is not None and c[3] > 0:
                    px_w = max(1, int(round(12700 * emu_to_px)))
                    return c, px_w
    return None


def _resolve_text_paint(
    r_pr: ET.Element | None,
    theme: dict[str, tuple[int, int, int]],
) -> tuple[int, int, int, int] | _GradientSpec | None:
    """解析文字 run 填充：支持 `<a:solidFill>` 与 `<a:gradFill>`（如金色/白色渐变艺术标题）。"""
    if r_pr is None:
        return None
    sf = r_pr.find("a:solidFill", NS)
    if sf is not None:
        c = _extract_color_from_node(sf, theme)
        if c is not None:
            return c
    gf = r_pr.find("a:gradFill", NS)
    if gf is not None:
        g = _parse_gradient(gf, theme)
        if g is not None:
            return g
    return None


def _paint_to_rgba(paint: tuple[int, int, int, int] | _GradientSpec | None) -> tuple[int, int, int, int] | None:
    if paint is None:
        return None
    if isinstance(paint, _GradientSpec):
        return paint.representative_rgba()
    return paint


def _sample_canvas_bg_rgb(canvas, box: tuple[int, int, int, int], fallback: tuple[int, int, int]) -> tuple[int, int, int]:
    """采样文本框下方画布的实际平均颜色，确保无填充文本框在深色底图上自动呈现浅色字。"""
    x, y, w, h = box
    cw, ch = canvas.size
    x0 = max(0, min(cw - 1, x))
    y0 = max(0, min(ch - 1, y))
    x1 = max(x0 + 1, min(cw, x + max(1, w)))
    y1 = max(y0 + 1, min(ch, y + max(1, h)))
    if x1 <= x0 or y1 <= y0:
        return fallback
    try:
        patch = canvas.crop((x0, y0, x1, y1)).convert("RGB").resize((8, 8))
        pixels = list(patch.getdata())
        if not pixels:
            return fallback
        n = len(pixels)
        return (
            sum(p[0] for p in pixels) // n,
            sum(p[1] for p in pixels) // n,
            sum(p[2] for p in pixels) // n,
        )
    except Exception:
        return fallback


# ---------------------------------------------------------------- 图片合成

def _blip_image_bytes(el: ET.Element, part) -> tuple[bytes, ET.Element | None] | None:
    blip_fill = _first_el(el.find("p:blipFill", NS), el.find("a:blipFill", NS))
    if blip_fill is None:
        sp_pr = el.find("p:spPr", NS)
        if sp_pr is not None:
            blip_fill = sp_pr.find("a:blipFill", NS)
    if blip_fill is None:
        return None
    blip = blip_fill.find("a:blip", NS)
    if blip is None:
        return None
    rid = blip.get(f"{{{R_NS}}}embed")
    if not rid:
        return None
    try:
        rel_part = part.related_part(rid)
        blob = rel_part.blob
    except Exception:
        return None
    src_rect = blip_fill.find("a:srcRect", NS)
    return blob, src_rect


def _paste_blob(
    canvas,
    blob: bytes,
    box: tuple[int, int, int, int],
    src_rect: ET.Element | None = None,
    *,
    flip_h: bool = False,
    flip_v: bool = False,
    rot_deg: float = 0.0,
) -> bool:
    from PIL import Image

    x, y, w, h = box
    if w <= 1 or h <= 1:
        return False
    try:
        im = Image.open(io.BytesIO(blob))
        im.load()
    except Exception:
        return False
    try:
        if src_rect is not None:
            iw, ih = im.size
            l_pct = int(src_rect.get("l", "0")) / 100000.0
            t_pct = int(src_rect.get("t", "0")) / 100000.0
            r_pct = int(src_rect.get("r", "0")) / 100000.0
            b_pct = int(src_rect.get("b", "0")) / 100000.0
            cx0 = max(0, min(iw - 1, int(round(iw * l_pct))))
            cy0 = max(0, min(ih - 1, int(round(ih * t_pct))))
            cx1 = max(cx0 + 1, min(iw, int(round(iw * (1.0 - r_pct)))))
            cy1 = max(cy0 + 1, min(ih, int(round(ih * (1.0 - b_pct)))))
            if cx1 > cx0 and cy1 > cy0:
                im = im.crop((cx0, cy0, cx1, cy1))
        rgba = im.convert("RGBA").resize((w, h), Image.Resampling.LANCZOS)
        if flip_h:
            rgba = rgba.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
        if flip_v:
            rgba = rgba.transpose(Image.Transpose.FLIP_TOP_BOTTOM)
        if abs(rot_deg) > 0.5:
            rgba = rgba.rotate(-rot_deg, resample=Image.Resampling.BICUBIC, expand=True)
            dx = (rgba.width - w) // 2
            dy = (rgba.height - h) // 2
            x, y = x - dx, y - dy
        # 裁掉超出画布的负坐标部分，避免 alpha_composite 越界报错
        cw, ch = canvas.size
        src_x0 = max(0, -x)
        src_y0 = max(0, -y)
        dst_x0 = max(0, x)
        dst_y0 = max(0, y)
        copy_w = min(rgba.width - src_x0, cw - dst_x0)
        copy_h = min(rgba.height - src_y0, ch - dst_y0)
        if copy_w <= 0 or copy_h <= 0:
            return False
        if src_x0 > 0 or src_y0 > 0 or copy_w < rgba.width or copy_h < rgba.height:
            rgba = rgba.crop((src_x0, src_y0, src_x0 + copy_w, src_y0 + copy_h))
        canvas.alpha_composite(rgba, (dst_x0, dst_y0))
        return True
    except Exception:
        return False


def _composite_clipped(canvas, layer, x: int, y: int) -> None:
    """安全将 RGBA 图层叠加到 canvas 的 (x, y)（支持负坐标或超出边缘自动裁切）。"""
    cw, ch = canvas.size
    lw, lh = layer.size
    src_x0 = max(0, -x)
    src_y0 = max(0, -y)
    dst_x0 = max(0, x)
    dst_y0 = max(0, y)
    copy_w = min(lw - src_x0, cw - dst_x0)
    copy_h = min(lh - src_y0, ch - dst_y0)
    if copy_w <= 0 or copy_h <= 0:
        return
    if src_x0 > 0 or src_y0 > 0 or copy_w < lw or copy_h < lh:
        layer = layer.crop((src_x0, src_y0, src_x0 + copy_w, src_y0 + copy_h))
    canvas.alpha_composite(layer, (dst_x0, dst_y0))


# ---------------------------------------------------------------- 占位符与样式继承

def _ph_key(el: ET.Element) -> tuple[str | None, str | None]:
    ph = el.find(".//p:nvPr/p:ph", NS)
    if ph is None:
        return None, None
    return ph.get("idx"), ph.get("type")


def _match_placeholder(container_el: ET.Element | None, idx: str | None, ph_type: str | None) -> ET.Element | None:
    if container_el is None or (idx is None and ph_type is None):
        return None
    sp_tree = container_el.find("p:cSld/p:spTree", NS)
    if sp_tree is None:
        return None
    by_type = None
    for sp in sp_tree.findall("p:sp", NS):
        c_idx, c_type = _ph_key(sp)
        if idx is not None and c_idx == idx:
            return sp
        if ph_type and c_type == ph_type and by_type is None:
            by_type = sp
        if ph_type == "ctrTitle" and c_type == "title" and by_type is None:
            by_type = sp
        if ph_type in ("subTitle", "obj") and c_type == "body" and by_type is None:
            by_type = sp
    return by_type


def _xfrm_box(el: ET.Element | None) -> tuple[int, int, int, int] | None:
    if el is None:
        return None
    xfrm = _first_el(el.find("p:spPr/a:xfrm", NS), el.find("p:xfrm", NS), el.find("a:xfrm", NS))
    if xfrm is None:
        return None
    off = xfrm.find("a:off", NS)
    ext = xfrm.find("a:ext", NS)
    if off is None or ext is None:
        return None
    try:
        return (
            int(off.get("x", "0")),
            int(off.get("y", "0")),
            int(ext.get("cx", "0")),
            int(ext.get("cy", "0")),
        )
    except ValueError:
        return None


def _master_tx_style(master_el: ET.Element, ph_type: str | None) -> ET.Element | None:
    tx_styles = master_el.find("p:txStyles", NS)
    if tx_styles is None:
        return None
    if ph_type in ("title", "ctrTitle"):
        return tx_styles.find("p:titleStyle", NS)
    if ph_type in ("body", "subTitle", "obj"):
        return tx_styles.find("p:bodyStyle", NS)
    if ph_type is not None:
        return _first_el(tx_styles.find("p:otherStyle", NS), tx_styles.find("p:bodyStyle", NS))
    return tx_styles.find("p:otherStyle", NS)


def _level_ppr_chain(
    sp_el: ET.Element,
    lay_ph: ET.Element | None,
    mst_ph: ET.Element | None,
    mst_el: ET.Element,
    ph_type: str | None,
    level: int,
) -> list[ET.Element]:
    lvl_tag = f"a:lvl{min(9, max(1, level + 1))}pPr"
    nodes: list[ET.Element] = []
    for src in (
        sp_el.find("p:txBody/a:lstStyle", NS),
        lay_ph.find("p:txBody/a:lstStyle", NS) if lay_ph is not None else None,
        mst_ph.find("p:txBody/a:lstStyle", NS) if mst_ph is not None else None,
        _master_tx_style(mst_el, ph_type),
    ):
        if src is not None:
            ppr = src.find(lvl_tag, NS)
            if ppr is not None:
                nodes.append(ppr)
            def_ppr = src.find("a:defPPr", NS)
            if def_ppr is not None:
                nodes.append(def_ppr)
    return nodes


def _resolve_para_props(
    p_el: ET.Element,
    chain: list[ET.Element],
    ph_type: str | None,
    level: int,
    theme: dict[str, tuple[int, int, int]],
    style_font_color: tuple[int, int, int, int] | None = None,
) -> dict:
    p_pr = p_el.find("a:pPr", NS)
    sources = ([p_pr] if p_pr is not None else []) + chain

    align = None
    for s in sources:
        if s.get("algn"):
            align = s.get("algn")
            break
    if align is None:
        align = "ctr" if ph_type in ("ctrTitle", "subTitle") else "l"

    mar_l = None
    for s in sources:
        if s.get("marL") is not None:
            try:
                mar_l = int(s.get("marL", "0"))
                break
            except ValueError:
                pass
    if mar_l is None:
        mar_l = level * 228600 if ph_type in ("body", "obj") else 0

    bullet = None
    for s in sources:
        if s.find("a:buNone", NS) is not None:
            bullet = ""
            break
        bc = s.find("a:buChar", NS)
        if bc is not None:
            ch = bc.get("char", "•")
            bullet = "•" if any(0xF000 <= ord(c) <= 0xF0FF for c in ch) else ch
            break
        ba = s.find("a:buAutoNum", NS)
        if ba is not None:
            bullet = "auto"
            break
    if bullet is None:
        bullet = ""

    default_sz = None
    for s in sources:
        def_rpr = s.find("a:defRPr", NS)
        if def_rpr is not None and def_rpr.get("sz"):
            try:
                default_sz = int(def_rpr.get("sz", "0")) / 100.0
                break
            except ValueError:
                pass
    if default_sz is None:
        if ph_type in ("title", "ctrTitle"):
            default_sz = 40.0 if ph_type == "ctrTitle" else 32.0
        elif ph_type == "subTitle":
            default_sz = 22.0
        elif ph_type in ("body", "obj"):
            default_sz = max(14.0, 24.0 - level * 2.0)
        else:
            default_sz = 18.0

    default_bold = None
    for s in sources:
        def_rpr = s.find("a:defRPr", NS)
        if def_rpr is not None and def_rpr.get("b") is not None:
            default_bold = def_rpr.get("b") in ("1", "true")
            break
    if default_bold is None:
        default_bold = ph_type in ("title", "ctrTitle")

    default_paint: tuple[int, int, int, int] | _GradientSpec | None = None
    for s in sources:
        def_rpr = s.find("a:defRPr", NS)
        if def_rpr is not None:
            p_paint = _resolve_text_paint(def_rpr, theme)
            if p_paint is not None:
                default_paint = p_paint
                break
    if default_paint is None and style_font_color is not None:
        default_paint = style_font_color

    return {
        "align": align,
        "mar_l": max(0, mar_l),
        "bullet": bullet,
        "sz": default_sz,
        "bold": bool(default_bold),
        "paint": default_paint,
    }


# ---------------------------------------------------------------- 文本排版与绘制

def _luminance(rgb: tuple[int, int, int]) -> float:
    return 0.299 * rgb[0] + 0.587 * rgb[1] + 0.114 * rgb[2]


def _tokenize_line(text: str) -> list[str]:
    tokens: list[str] = []
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch.isascii() and (ch.isalnum() or ch in ("_", ".", "-", "/", ":", "+", "=", "<", ">", "(", ")", "[", "]", "%")):
            j = i + 1
            while j < n and text[j].isascii() and (text[j].isalnum() or text[j] in ("_", ".", "-", "/", ":", "+", "%")):
                j += 1
            tokens.append(text[i:j])
            i = j
        else:
            tokens.append(ch)
            i += 1
    return tokens


def _measure_w(draw, text: str, font) -> float:
    if not text:
        return 0.0
    try:
        return float(draw.textlength(text, font=font))
    except Exception:
        bbox = draw.textbbox((0, 0), text, font=font)
        return float(bbox[2] - bbox[0])


def _extract_paragraphs_runs(
    tx_body: ET.Element,
    sp_el: ET.Element,
    lay_ph: ET.Element | None,
    mst_ph: ET.Element | None,
    mst_el: ET.Element,
    ph_type: str | None,
    theme: dict[str, tuple[int, int, int]],
    fallback_rgb: tuple[int, int, int],
    style_font_color: tuple[int, int, int, int] | None = None,
) -> list[dict]:
    paragraphs: list[dict] = []
    auto_idx = 0
    for p_el in tx_body.findall("a:p", NS):
        p_pr = p_el.find("a:pPr", NS)
        level = 0
        if p_pr is not None and p_pr.get("lvl"):
            try:
                level = max(0, min(8, int(p_pr.get("lvl", "0"))))
            except ValueError:
                level = 0
        chain = _level_ppr_chain(sp_el, lay_ph, mst_ph, mst_el, ph_type, level)
        props = _resolve_para_props(p_el, chain, ph_type, level, theme, style_font_color)

        runs: list[tuple[str, float, bool, tuple[int, int, int, int] | _GradientSpec]] = []
        base_paint: tuple[int, int, int, int] | _GradientSpec = props["paint"] or (*fallback_rgb, 255)
        for child in p_el:
            tag = child.tag.rsplit("}", 1)[-1]
            if tag in ("r", "fld"):
                t_el = child.find("a:t", NS)
                txt = (t_el.text or "") if t_el is not None else ""
                if not txt:
                    continue
                r_pr = child.find("a:rPr", NS)
                sz = props["sz"]
                bold = props["bold"]
                paint = base_paint
                if r_pr is not None:
                    if r_pr.get("sz"):
                        try:
                            sz = int(r_pr.get("sz", "0")) / 100.0
                        except ValueError:
                            pass
                    if r_pr.get("b") is not None:
                        bold = r_pr.get("b") in ("1", "true")
                    rp = _resolve_text_paint(r_pr, theme)
                    if rp is not None:
                        paint = rp
                    else:
                        # 极少数艺术字仅定义了 `<a:rPr><a:ln>` 描边填充而没写主体填充
                        r_ln = r_pr.find("a:ln", NS)
                        if r_ln is not None:
                            lp = _resolve_text_paint(r_ln, theme)
                            if lp is not None:
                                paint = lp
                runs.append((txt.replace("\t", "    "), sz, bold, paint))
            elif tag == "br":
                runs.append(("\n", props["sz"], props["bold"], base_paint))

        full_txt = "".join(r[0] for r in runs).strip()
        prefix = ""
        if full_txt:
            if props["bullet"] == "auto":
                auto_idx += 1
                prefix = f"{auto_idx}. "
            elif props["bullet"]:
                auto_idx = 0
                prefix = f"{props['bullet']} "
            else:
                auto_idx = 0
        if prefix and runs:
            first_sz, first_b, first_p = runs[0][1], runs[0][2], runs[0][3]
            runs.insert(0, (prefix, first_sz, first_b, first_p))

        paragraphs.append(
            {
                "align": props["align"],
                "mar_l": props["mar_l"],
                "sz": props["sz"],
                "runs": runs,
                "empty": not full_txt,
            }
        )
    return paragraphs


def _layout_paragraphs(
    draw,
    paragraphs: list[dict],
    fonts: _FontPool,
    max_w: float,
    pt_to_px: float,
    emu_to_px: float,
    scale_factor: float = 1.0,
) -> tuple[list[dict], float]:
    visual_lines: list[dict] = []
    total_h = 0.0
    for pi, para in enumerate(paragraphs):
        indent_px = min(max_w * 0.35, para["mar_l"] * emu_to_px)
        avail_w = max(24.0, max_w - indent_px)
        base_px = max(10.0, para["sz"] * pt_to_px * scale_factor)
        if para["empty"]:
            gap = base_px * 0.55
            visual_lines.append({"segments": [], "w": 0.0, "h": gap, "align": para["align"], "indent": indent_px})
            total_h += gap
            continue

        cur_segs: list[tuple[str, object, tuple[int, int, int, int] | _GradientSpec, float]] = []
        cur_w = 0.0
        cur_h = base_px * 1.28

        def flush_line() -> None:
            nonlocal cur_segs, cur_w, cur_h, total_h
            visual_lines.append(
                {
                    "segments": cur_segs,
                    "w": cur_w,
                    "h": cur_h,
                    "align": para["align"],
                    "indent": indent_px,
                }
            )
            total_h += cur_h
            cur_segs = []
            cur_w = 0.0
            cur_h = base_px * 1.28

        for txt, sz, bold, paint in para["runs"]:
            px_sz = max(10.0, sz * pt_to_px * scale_factor)
            font = fonts.get(px_sz, bold=bold)
            line_h = px_sz * 1.28
            parts = txt.split("\n")
            for part_idx, part in enumerate(parts):
                if part_idx > 0:
                    flush_line()
                for tok in _tokenize_line(part):
                    tw = _measure_w(draw, tok, font)
                    if cur_segs and cur_w + tw > avail_w:
                        flush_line()
                        if tok.strip() == "":
                            continue
                    if tw > avail_w and len(tok) > 1:
                        for ch in tok:
                            cw = _measure_w(draw, ch, font)
                            if cur_segs and cur_w + cw > avail_w:
                                flush_line()
                            cur_segs.append((ch, font, paint, cw))
                            cur_w += cw
                            cur_h = max(cur_h, line_h)
                    else:
                        cur_segs.append((tok, font, paint, tw))
                        cur_w += tw
                        cur_h = max(cur_h, line_h)

        if cur_segs:
            flush_line()
        if pi < len(paragraphs) - 1:
            para_gap = base_px * 0.22
            total_h += para_gap
            if visual_lines:
                visual_lines[-1]["h"] += para_gap
    return visual_lines, total_h


def _draw_gradient_text(canvas, cx: float, cy: float, text: str, font, grad: _GradientSpec) -> None:
    """将文字绘制到透明度蒙版上，再套用真实线性渐变合成到画布。"""
    from PIL import Image, ImageDraw

    if not text.strip():
        return
    try:
        bbox = font.getbbox(text)
    except Exception:
        return
    x0, y0, x1, y1 = bbox
    tw = max(1, int(math.ceil(x1 - x0)) + 4)
    th = max(1, int(math.ceil(y1 - y0)) + 4)
    mask = Image.new("L", (tw, th), 0)
    mdraw = ImageDraw.Draw(mask)
    mdraw.text((2 - x0, 2 - y0), text, font=font, fill=255)

    grad_img = _make_gradient_image(tw, th, grad)
    g_alpha = grad_img.getchannel("A")
    # 融合文字字形蒙版与渐变 alpha
    from PIL import ImageChops

    combined_a = ImageChops.multiply(g_alpha, mask)
    grad_img.putalpha(combined_a)
    _composite_clipped(canvas, grad_img, int(round(cx + x0 - 2)), int(round(cy + y0 - 2)))


def _draw_text_body(
    canvas,
    draw,
    tx_body: ET.Element | None,
    box: tuple[int, int, int, int],
    sp_el: ET.Element,
    lay_ph: ET.Element | None,
    mst_ph: ET.Element | None,
    mst_el: ET.Element,
    ph_type: str | None,
    theme: dict[str, tuple[int, int, int]],
    bg_rgb: tuple[int, int, int],
    fonts: _FontPool,
    pt_to_px: float,
    emu_to_px: float,
) -> None:
    if tx_body is None:
        return
    x, y, w, h = box
    if w <= 8 or h <= 8:
        return

    body_pr = tx_body.find("a:bodyPr", NS)
    l_ins, t_ins, r_ins, b_ins = 91440, 45720, 91440, 45720
    anchor = "t"
    if body_pr is not None:
        for attr, default in (("lIns", 91440), ("tIns", 45720), ("rIns", 91440), ("bIns", 45720)):
            if body_pr.get(attr) is not None:
                try:
                    val = int(body_pr.get(attr, str(default)))
                    if attr == "lIns":
                        l_ins = val
                    elif attr == "tIns":
                        t_ins = val
                    elif attr == "rIns":
                        r_ins = val
                    elif attr == "bIns":
                        b_ins = val
                except ValueError:
                    pass
        if body_pr.get("anchor"):
            anchor = body_pr.get("anchor", "t")
    elif ph_type in ("ctrTitle",):
        anchor = "ctr"

    pad_l = min(w * 0.12, max(2.0, l_ins * emu_to_px))
    pad_r = min(w * 0.12, max(2.0, r_ins * emu_to_px))
    pad_t = min(h * 0.12, max(2.0, t_ins * emu_to_px))
    pad_b = min(h * 0.12, max(2.0, b_ins * emu_to_px))

    inner_x = x + pad_l
    inner_y = y + pad_t
    inner_w = max(16.0, w - pad_l - pad_r)
    inner_h = max(16.0, h - pad_t - pad_b)

    # 读取 `<p:style><a:fontRef>` 继承色（如深色按钮/卡片自动继承白色文字）
    style_font_color = None
    style_el = sp_el.find("p:style", NS)
    if style_el is not None:
        fref = style_el.find("a:fontRef", NS)
        if fref is not None:
            c = _extract_color_from_node(fref, theme)
            if c is not None and c[3] > 0:
                style_font_color = c

    fallback_rgb = (248, 250, 252) if _luminance(bg_rgb) < 125 else theme.get("tx1", (17, 24, 39))
    paragraphs = _extract_paragraphs_runs(
        tx_body, sp_el, lay_ph, mst_ph, mst_el, ph_type, theme, fallback_rgb, style_font_color
    )
    if not any(not p["empty"] for p in paragraphs):
        return

    lines, total_h = _layout_paragraphs(draw, paragraphs, fonts, inner_w, pt_to_px, emu_to_px, 1.0)
    if total_h > inner_h * 1.06 and total_h > 0:
        scale = max(0.58, min(0.95, (inner_h / total_h) ** 0.85))
        lines, total_h = _layout_paragraphs(draw, paragraphs, fonts, inner_w, pt_to_px, emu_to_px, scale)

    cur_y = inner_y
    if anchor == "ctr" and total_h < inner_h:
        cur_y = inner_y + (inner_h - total_h) * 0.5
    elif anchor == "b" and total_h < inner_h:
        cur_y = inner_y + (inner_h - total_h)

    max_bottom = y + h + 12
    for ln in lines:
        if cur_y > max_bottom:
            break
        segs = ln["segments"]
        if segs:
            lw = ln["w"]
            ind = ln["indent"]
            if ln["align"] == "ctr":
                cx = inner_x + ind + max(0.0, (inner_w - ind - lw) * 0.5)
            elif ln["align"] == "r":
                cx = inner_x + max(ind, inner_w - lw)
            else:
                cx = inner_x + ind
            # 合并相邻同字体同画笔的片段，让渐变文字整词平滑过渡
            i = 0
            while i < len(segs):
                tok, font, paint, tw = segs[i]
                buf_txt = tok
                buf_w = tw
                j = i + 1
                while j < len(segs) and segs[j][1] is font and segs[j][2] is paint:
                    buf_txt += segs[j][0]
                    buf_w += segs[j][3]
                    j += 1
                if isinstance(paint, _GradientSpec):
                    _draw_gradient_text(canvas, cx, cur_y, buf_txt, font, paint)
                else:
                    draw.text((cx, cur_y), buf_txt, font=font, fill=paint)
                cx += buf_w
                i = j
        cur_y += ln["h"]


# ---------------------------------------------------------------- 矢量几何体绘制

def _get_av_map(prst_geom: ET.Element | None) -> dict[str, int]:
    out: dict[str, int] = {}
    if prst_geom is None:
        return out
    av = prst_geom.find("a:avLst", NS)
    if av is None:
        return out
    for gd in av.findall("a:gd", NS):
        name = gd.get("name", "")
        fmla = (gd.get("fmla") or "").strip()
        if fmla.startswith("val "):
            try:
                out[name] = int(fmla[4:].strip())
            except ValueError:
                pass
    return out


def _shape_polygon(prst: str, w: int, h: int, av: dict[str, int]) -> list[tuple[int, int]] | None:
    """常见 OpenXML 多边形几何体（局部坐标 0..w, 0..h）。"""
    if prst == "parallelogram":
        skew = int(round(min(w, h) * (av.get("adj", 25000) / 100000.0)))
        skew = max(0, min(w // 2, skew))
        return [(skew, 0), (w, 0), (w - skew, h), (0, h)]
    if prst == "trapezoid":
        inset = int(round(min(w, h) * (av.get("adj", 25000) / 100000.0)))
        inset = max(0, min(w // 2 - 1, inset))
        return [(inset, 0), (w - inset, 0), (w, h), (0, h)]
    if prst == "diamond":
        return [(w // 2, 0), (w, h // 2), (w // 2, h), (0, h // 2)]
    if prst in ("triangle", "flowChartExtract"):
        return [(w // 2, 0), (w, h), (0, h)]
    if prst == "hexagon":
        inset = int(round(min(w, h) * (av.get("adj", 25000) / 100000.0)))
        inset = max(2, min(w // 3, inset))
        return [(inset, 0), (w - inset, 0), (w, h // 2), (w - inset, h), (inset, h), (0, h // 2)]
    if prst in ("homePlate", "chevron", "pentagon"):
        notch = max(4, int(min(w * 0.28, h * 0.5)))
        if prst == "chevron":
            return [(0, 0), (w - notch, 0), (w, h // 2), (w - notch, h), (0, h), (notch, h // 2)]
        return [(0, 0), (w - notch, 0), (w, h // 2), (w - notch, h), (0, h)]
    if prst == "rightArrow":
        head = max(4, int(min(w * 0.4, h * 0.5)))
        shaft = int(h * 0.25)
        return [(0, shaft), (w - head, shaft), (w - head, 0), (w, h // 2), (w - head, h), (w - head, h - shaft), (0, h - shaft)]
    if prst == "mathPlus":
        t = max(2, int(round(min(w, h) * (av.get("adj1", 23520) / 100000.0))))
        cx, cy = w // 2, h // 2
        ht = t // 2
        return [
            (cx - ht, 0), (cx + ht, 0), (cx + ht, cy - ht),
            (w, cy - ht), (w, cy + ht), (cx + ht, cy + ht),
            (cx + ht, h), (cx - ht, h), (cx - ht, cy + ht),
            (0, cy + ht), (0, cy - ht), (cx - ht, cy - ht),
        ]
    return None


def _draw_vector_shape(
    canvas,
    prst: str,
    av: dict[str, int],
    box: tuple[int, int, int, int],
    fill_paint: tuple[int, int, int, int] | _GradientSpec | None,
    stroke: tuple[tuple[int, int, int, int] | _GradientSpec, int] | None,
    *,
    flip_h: bool = False,
    flip_v: bool = False,
    rot_deg: float = 0.0,
) -> None:
    """在独立 RGBA 局部图层上绘制矢量形状（支持真线性渐变、圆环、圆弧、多边形、翻转与旋转）。"""
    from PIL import Image, ImageChops, ImageDraw

    x, y, w, h = box
    if w < 1 or h < 1:
        return

    # 特殊几何体：圆弧（arc）只画弧线，绝不画成实心矩形
    if prst == "arc":
        if stroke is None:
            return
        stroke_paint, stroke_w = stroke
        pad = max(2, stroke_w + 2)
        lw, lh = w + pad * 2, h + pad * 2
        start_deg = (av.get("adj1", 16200000) / 60000.0) % 360.0
        end_deg = (av.get("adj2", 0) / 60000.0) % 360.0
        arc_rect = [pad, pad, pad + w, pad + h]

        if isinstance(stroke_paint, _GradientSpec):
            mask = Image.new("L", (lw, lh), 0)
            ImageDraw.Draw(mask).arc(arc_rect, start=start_deg, end=end_deg, fill=255, width=stroke_w)
            layer = _make_gradient_image(lw, lh, stroke_paint)
            layer.putalpha(ImageChops.multiply(layer.getchannel("A"), mask))
        else:
            layer = Image.new("RGBA", (lw, lh), (0, 0, 0, 0))
            ImageDraw.Draw(layer, "RGBA").arc(arc_rect, start=start_deg, end=end_deg, fill=stroke_paint, width=stroke_w)

        if flip_h:
            layer = layer.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
        if flip_v:
            layer = layer.transpose(Image.Transpose.FLIP_TOP_BOTTOM)
        if abs(rot_deg) > 0.5:
            layer = layer.rotate(-rot_deg, resample=Image.Resampling.BICUBIC, expand=True)
            dx = (layer.width - lw) // 2
            dy = (layer.height - lh) // 2
            _composite_clipped(canvas, layer, x - pad - dx, y - pad - dy)
        else:
            _composite_clipped(canvas, layer, x - pad, y - pad)
        return

    has_fill = fill_paint is not None and not (isinstance(fill_paint, tuple) and fill_paint[3] == 0)
    has_stroke = stroke is not None
    if not has_fill and not has_stroke:
        return

    pad = max(2, (stroke[1] if stroke else 0) + 1)
    lw, lh = w + pad * 2, h + pad * 2
    layer = Image.new("RGBA", (lw, lh), (0, 0, 0, 0))
    rect = [pad, pad, pad + w, pad + h]

    # 1) 构造形状填充蒙版
    if has_fill:
        mask = Image.new("L", (lw, lh), 0)
        mdraw = ImageDraw.Draw(mask)
        if prst in ("ellipse", "oval"):
            mdraw.ellipse(rect, fill=255)
        elif prst == "donut":
            mdraw.ellipse(rect, fill=255)
            thick_ratio = max(0.05, min(0.48, av.get("adj", 25000) / 100000.0))
            t = int(round(min(w, h) * thick_ratio))
            if w - t * 2 >= 2 and h - t * 2 >= 2:
                mdraw.ellipse([pad + t, pad + t, pad + w - t, pad + h - t], fill=0)
        elif prst in ("roundRect", "snipRoundRect", "round1Rect", "round2SameRect", "round2DiagRect"):
            adj = av.get("adj", 16667)
            rad = max(2, int(round(min(w, h) * min(0.5, max(0.0, adj / 100000.0)))))
            mdraw.rounded_rectangle(rect, radius=rad, fill=255)
        else:
            poly = _shape_polygon(prst, w, h, av)
            if poly is not None:
                mdraw.polygon([(px + pad, py + pad) for px, py in poly], fill=255)
            else:
                mdraw.rectangle(rect, fill=255)

        if isinstance(fill_paint, _GradientSpec):
            fill_img = _make_gradient_image(lw, lh, fill_paint)
            fill_img.putalpha(ImageChops.multiply(fill_img.getchannel("A"), mask))
            layer = Image.alpha_composite(layer, fill_img)
        else:
            solid = Image.new("RGBA", (lw, lh), fill_paint)
            solid.putalpha(ImageChops.multiply(solid.getchannel("A"), mask))
            layer = Image.alpha_composite(layer, solid)

    # 2) 绘制边框（支持纯色或渐变边框）
    if has_stroke:
        stroke_paint, stroke_w = stroke
        s_mask = Image.new("L", (lw, lh), 0)
        sdraw = ImageDraw.Draw(s_mask)
        if prst in ("ellipse", "oval", "donut"):
            sdraw.ellipse(rect, outline=255, width=stroke_w)
        elif prst in ("roundRect", "snipRoundRect", "round1Rect", "round2SameRect", "round2DiagRect"):
            adj = av.get("adj", 16667)
            rad = max(2, int(round(min(w, h) * min(0.5, max(0.0, adj / 100000.0)))))
            sdraw.rounded_rectangle(rect, radius=rad, outline=255, width=stroke_w)
        else:
            poly = _shape_polygon(prst, w, h, av)
            if poly is not None:
                pts = [(px + pad, py + pad) for px, py in poly]
                sdraw.line(pts + [pts[0]], fill=255, width=stroke_w)
            else:
                sdraw.rectangle(rect, outline=255, width=stroke_w)

        if isinstance(stroke_paint, _GradientSpec):
            s_img = _make_gradient_image(lw, lh, stroke_paint)
            s_img.putalpha(ImageChops.multiply(s_img.getchannel("A"), s_mask))
            layer = Image.alpha_composite(layer, s_img)
        else:
            s_img = Image.new("RGBA", (lw, lh), stroke_paint)
            s_img.putalpha(ImageChops.multiply(s_img.getchannel("A"), s_mask))
            layer = Image.alpha_composite(layer, s_img)

    if flip_h:
        layer = layer.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
    if flip_v:
        layer = layer.transpose(Image.Transpose.FLIP_TOP_BOTTOM)
    if abs(rot_deg) > 0.5:
        layer = layer.rotate(-rot_deg, resample=Image.Resampling.BICUBIC, expand=True)
        dx = (layer.width - lw) // 2
        dy = (layer.height - lh) // 2
        _composite_clipped(canvas, layer, x - pad - dx, y - pad - dy)
    else:
        _composite_clipped(canvas, layer, x - pad, y - pad)


# ---------------------------------------------------------------- 形状、表格与组渲染

class _Transform:
    """OpenXML 组合形状坐标变换：子坐标 (chOff, chExt) → 画布 EMU 坐标 (off, ext)。"""

    def __init__(
        self,
        ox: float = 0.0,
        oy: float = 0.0,
        sx: float = 1.0,
        sy: float = 1.0,
    ) -> None:
        self.ox = ox
        self.oy = oy
        self.sx = sx
        self.sy = sy

    def map_box(self, x: float, y: float, w: float, h: float) -> tuple[float, float, float, float]:
        return self.ox + x * self.sx, self.oy + y * self.sy, w * self.sx, h * self.sy

    def child_group(self, grp_sp_pr: ET.Element | None) -> "_Transform":
        if grp_sp_pr is None:
            return self
        xfrm = grp_sp_pr.find("a:xfrm", NS)
        if xfrm is None:
            return self
        off = xfrm.find("a:off", NS)
        ext = xfrm.find("a:ext", NS)
        ch_off = xfrm.find("a:chOff", NS)
        ch_ext = xfrm.find("a:chExt", NS)
        if None in (off, ext, ch_off, ch_ext):
            return self
        try:
            gx, gy = float(off.get("x", "0")), float(off.get("y", "0"))
            gw, gh = float(ext.get("cx", "0")), float(ext.get("cy", "0"))
            cx, cy = float(ch_off.get("x", "0")), float(ch_off.get("y", "0"))
            cw, ch = float(ch_ext.get("cx", "0")), float(ch_ext.get("cy", "0"))
        except ValueError:
            return self
        if cw <= 0 or ch <= 0:
            return self
        mx, my, mw, mh = self.map_box(gx, gy, gw, gh)
        nsx = mw / cw
        nsy = mh / ch
        return _Transform(mx - cx * nsx, my - cy * nsy, nsx, nsy)


def _draw_table(
    canvas,
    draw,
    tbl_el: ET.Element,
    box: tuple[int, int, int, int],
    theme: dict[str, tuple[int, int, int]],
    fonts: _FontPool,
    pt_to_px: float,
    emu_to_px: float,
) -> None:
    x, y, w, h = box
    grid_cols = tbl_el.findall("a:tblGrid/a:gridCol", NS)
    rows = tbl_el.findall("a:tr", NS)
    if not rows or not grid_cols:
        return
    col_emus = [max(1, int(c.get("w", "100000"))) for c in grid_cols]
    row_emus = [max(1, int(r.get("h", "370840"))) for r in rows]
    tot_cw = sum(col_emus) or 1
    tot_rh = sum(row_emus) or 1

    col_w = [w * cw / tot_cw for cw in col_emus]
    row_h = [h * rh / tot_rh for rh in row_emus]
    tbl_pr = tbl_el.find("a:tblPr", NS)
    first_row_hdr = tbl_pr is not None and tbl_pr.get("firstRow") in ("1", "true")
    accent = theme.get("accent1", (68, 114, 196))

    ry = float(y)
    for ri, r_el in enumerate(rows):
        rh = row_h[ri]
        cx = float(x)
        cells = r_el.findall("a:tc", NS)
        for ci, tc in enumerate(cells):
            if ci >= len(col_w):
                break
            if tc.get("hMerge") in ("1", "true") or tc.get("vMerge") in ("1", "true"):
                cx += col_w[ci]
                continue
            grid_span = max(1, int(tc.get("gridSpan", "1") or "1"))
            row_span = max(1, int(tc.get("rowSpan", "1") or "1"))
            cw = sum(col_w[ci: ci + grid_span])
            ch = sum(row_h[ri: ri + row_span])

            tc_pr = tc.find("a:tcPr", NS)
            fill_paint = _resolve_paint(tc_pr, None, theme)
            fill = _paint_to_rgba(fill_paint)
            if fill is None:
                if ri == 0 and first_row_hdr:
                    fill = (*accent, 255)
                elif ri % 2 == 1:
                    fill = (241, 245, 249, 255)
                else:
                    fill = (255, 255, 255, 255)
            cell_rect = [int(round(cx)), int(round(ry)), int(round(cx + cw)), int(round(ry + ch))]
            if fill[3] > 0:
                draw.rectangle(cell_rect, fill=fill)
            draw.rectangle(cell_rect, outline=(203, 213, 225, 255), width=1)

            tx_body = tc.find("a:txBody", NS)
            if tx_body is not None:
                txt_rgb = (255, 255, 255) if _luminance(fill[:3]) < 128 else theme.get("tx1", (17, 24, 39))
                cell_paras: list[dict] = []
                for p_el in tx_body.findall("a:p", NS):
                    runs = []
                    for ch_node in p_el:
                        t_tag = ch_node.tag.rsplit("}", 1)[-1]
                        if t_tag in ("r", "fld"):
                            t_el = ch_node.find("a:t", NS)
                            s = (t_el.text or "") if t_el is not None else ""
                            if not s:
                                continue
                            r_pr = ch_node.find("a:rPr", NS)
                            sz = 16.0
                            bold = ri == 0 and first_row_hdr
                            rc: tuple[int, int, int, int] | _GradientSpec = (*txt_rgb, 255)
                            if r_pr is not None:
                                if r_pr.get("sz"):
                                    try:
                                        sz = int(r_pr.get("sz", "1600")) / 100.0
                                    except ValueError:
                                        pass
                                if r_pr.get("b") is not None:
                                    bold = r_pr.get("b") in ("1", "true")
                                c_override = _resolve_text_paint(r_pr, theme)
                                if c_override is not None:
                                    rc = c_override
                            runs.append((s, sz, bold, rc))
                    p_pr = p_el.find("a:pPr", NS)
                    algn = (p_pr.get("algn") if p_pr is not None else None) or ("ctr" if ri == 0 else "l")
                    full = "".join(r[0] for r in runs).strip()
                    cell_paras.append({"align": algn, "mar_l": 0, "sz": 16.0, "runs": runs, "empty": not full})
                if any(not p["empty"] for p in cell_paras):
                    pad = max(4.0, 45720 * emu_to_px)
                    iw = max(12.0, cw - pad * 2)
                    ih = max(12.0, ch - pad * 2)
                    vlines, th = _layout_paragraphs(draw, cell_paras, fonts, iw, pt_to_px, emu_to_px, 1.0)
                    if th > ih and th > 0:
                        sc = max(0.6, min(0.95, ih / th))
                        vlines, th = _layout_paragraphs(draw, cell_paras, fonts, iw, pt_to_px, emu_to_px, sc)
                    ty = ry + pad + max(0.0, (ih - th) * 0.5)
                    for ln in vlines:
                        if ty > ry + ch:
                            break
                        if ln["segments"]:
                            lx = cx + pad
                            if ln["align"] == "ctr":
                                lx = cx + pad + max(0.0, (iw - ln["w"]) * 0.5)
                            elif ln["align"] == "r":
                                lx = cx + pad + max(0.0, iw - ln["w"])
                            for tok, fnt, paint, tw in ln["segments"]:
                                if isinstance(paint, _GradientSpec):
                                    _draw_gradient_text(canvas, lx, ty, tok, fnt, paint)
                                else:
                                    draw.text((lx, ty), tok, font=fnt, fill=paint)
                                lx += tw
                        ty += ln["h"]
            cx += cw
        ry += rh


def _draw_graphic_fallback_card(
    draw,
    gf_el: ET.Element,
    box: tuple[int, int, int, int],
    theme: dict[str, tuple[int, int, int]],
    fonts: _FontPool,
    pt_to_px: float,
    emu_to_px: float,
) -> None:
    labels: list[str] = []
    seen: set[str] = set()
    for node in gf_el.iter():
        tag = node.tag.rsplit("}", 1)[-1]
        if tag in ("t", "v") and node.text:
            s = node.text.strip()
            if s and s not in seen and len(s) <= 80:
                seen.add(s)
                labels.append(s)
    if not labels:
        return
    x, y, w, h = box
    if w < 20 or h < 20:
        return
    draw.rounded_rectangle([x, y, x + w, y + h], radius=8, fill=(248, 250, 252, 235), outline=(203, 213, 225, 255), width=2)
    paras = [
        {
            "align": "l",
            "mar_l": 0,
            "sz": 15.0,
            "runs": [(" • ".join(labels[:24]), 15.0, False, (*theme.get("tx1", (30, 41, 59)), 255))],
            "empty": False,
        }
    ]
    pad = 12.0
    vlines, _ = _layout_paragraphs(draw, paras, fonts, max(20.0, w - pad * 2), pt_to_px, emu_to_px, 1.0)
    ty = y + pad
    for ln in vlines:
        if ty > y + h - pad:
            break
        lx = x + pad
        for tok, fnt, clr, tw in ln["segments"]:
            draw.text((lx, ty), tok, font=fnt, fill=clr)
            lx += tw
        ty += ln["h"]


def _render_sp_tree(
    canvas,
    draw,
    sp_tree: ET.Element | None,
    part,
    lay_el: ET.Element | None,
    mst_el: ET.Element,
    theme: dict[str, tuple[int, int, int]],
    slide_bg_rgb: tuple[int, int, int],
    fonts: _FontPool,
    emu_to_px: float,
    pt_to_px: float,
    tf: _Transform,
    *,
    skip_placeholders: bool = False,
    seen_decorations: set[tuple] | None = None,
    depth: int = 0,
) -> None:
    if sp_tree is None or depth > 16:
        return

    max_dim = max(canvas.width, canvas.height) * 2
    for el in sp_tree:
        tag = el.tag.rsplit("}", 1)[-1]
        if tag in ("nvGrpSpPr", "grpSpPr"):
            continue

        if tag == "grpSp":
            child_tf = tf.child_group(el.find("p:grpSpPr", NS))
            _render_sp_tree(
                canvas, draw, el, part, lay_el, mst_el, theme, slide_bg_rgb,
                fonts, emu_to_px, pt_to_px, child_tf,
                skip_placeholders=skip_placeholders,
                seen_decorations=seen_decorations,
                depth=depth + 1,
            )
            continue

        ph_idx, ph_type = _ph_key(el)
        is_ph = ph_idx is not None or ph_type is not None
        if skip_placeholders and is_ph:
            continue
        if ph_type in ("dt", "ftr", "sldNum") and not "".join(t.text or "" for t in el.findall(".//a:t", NS)).strip():
            continue

        lay_ph = _match_placeholder(lay_el, ph_idx, ph_type) if is_ph else None
        mst_ph = _match_placeholder(mst_el, ph_idx, ph_type) if is_ph else None

        raw_box = _xfrm_box(el) or _xfrm_box(lay_ph) or _xfrm_box(mst_ph)
        if raw_box is None:
            continue
        mx, my, mw, mh = tf.map_box(*raw_box)
        px_x = int(round(mx * emu_to_px))
        px_y = int(round(my * emu_to_px))
        px_w = max(0, min(max_dim, int(round(mw * emu_to_px))))
        px_h = max(0, min(max_dim, int(round(mh * emu_to_px))))
        box = (px_x, px_y, px_w, px_h)

        sp_pr = el.find("p:spPr", NS)
        xfrm = sp_pr.find("a:xfrm", NS) if sp_pr is not None else None
        flip_h = xfrm is not None and xfrm.get("flipH") in ("1", "true")
        flip_v = xfrm is not None and xfrm.get("flipV") in ("1", "true")
        rot_deg = 0.0
        if xfrm is not None and xfrm.get("rot"):
            try:
                rot_deg = int(xfrm.get("rot", "0")) / 60000.0
            except ValueError:
                rot_deg = 0.0

        if tag == "pic":
            got = _blip_image_bytes(el, part)
            if got is not None:
                blob, src_rect = got
                if seen_decorations is not None:
                    sig = ("pic", px_x, px_y, px_w, px_h, hashlib.sha1(blob[:4096]).hexdigest())
                    if sig in seen_decorations:
                        continue
                    seen_decorations.add(sig)
                _paste_blob(canvas, blob, box, src_rect, flip_h=flip_h, flip_v=flip_v, rot_deg=rot_deg)
            continue

        if tag == "graphicFrame":
            tbl = el.find(".//a:tbl", NS)
            if tbl is not None:
                _draw_table(canvas, draw, tbl, box, theme, fonts, pt_to_px, emu_to_px)
            else:
                _draw_graphic_fallback_card(draw, el, box, theme, fonts, pt_to_px, emu_to_px)
            continue

        if tag in ("sp", "cxnSp"):
            style_el = el.find("p:style", NS)
            prst_geom = sp_pr.find("a:prstGeom", NS) if sp_pr is not None else None
            prst = (prst_geom.get("prst") if prst_geom is not None else "") or "rect"
            av = _get_av_map(prst_geom)

            if seen_decorations is not None:
                sig = (tag, prst, px_x, px_y, px_w, px_h)
                if sig in seen_decorations:
                    continue
                seen_decorations.add(sig)

            pic_fill = _blip_image_bytes(el, part)
            shape_bg_rgb: tuple[int, int, int] | None = None
            if pic_fill is not None:
                _paste_blob(canvas, pic_fill[0], box, pic_fill[1], flip_h=flip_h, flip_v=flip_v, rot_deg=rot_deg)
            else:
                fill_paint = _resolve_paint(sp_pr, style_el, theme)
                stroke = _resolve_line(sp_pr, style_el, theme, emu_to_px)

                is_connector = tag == "cxnSp" or prst in ("line", "straightConnector1", "bentConnector2", "bentConnector3")
                if is_connector:
                    if stroke is not None:
                        s_rgba = _paint_to_rgba(stroke[0])
                        if s_rgba and s_rgba[3] > 0:
                            x0 = px_x + px_w if flip_h else px_x
                            x1 = px_x if flip_h else px_x + px_w
                            y0 = px_y + px_h if flip_v else px_y
                            y1 = px_y if flip_v else px_y + px_h
                            draw.line([(x0, y0), (x1, y1)], fill=s_rgba, width=stroke[1])
                elif px_w >= 1 and px_h >= 1:
                    _draw_vector_shape(
                        canvas, prst, av, box, fill_paint, stroke,
                        flip_h=flip_h, flip_v=flip_v, rot_deg=rot_deg,
                    )
                    rgba_rep = _paint_to_rgba(fill_paint)
                    if rgba_rep is not None and rgba_rep[3] >= 180:
                        shape_bg_rgb = rgba_rep[:3]

            tx_body = el.find("p:txBody", NS)
            if tx_body is not None:
                eff_bg = shape_bg_rgb if shape_bg_rgb is not None else _sample_canvas_bg_rgb(canvas, box, slide_bg_rgb)
                _draw_text_body(
                    canvas, draw, tx_body, box, el, lay_ph, mst_ph, mst_el, ph_type,
                    theme, eff_bg, fonts, pt_to_px, emu_to_px,
                )


def _draw_slide_background(canvas, slide, layout, master, theme: dict[str, tuple[int, int, int]], size: tuple[int, int]) -> tuple[int, int, int]:
    from PIL import ImageDraw

    w, h = size
    for owner in (slide, layout, master):
        c_sld = owner._element.find("p:cSld", NS)
        bg = c_sld.find("p:bg", NS) if c_sld is not None else None
        if bg is None:
            continue
        bg_pr = bg.find("p:bgPr", NS)
        if bg_pr is not None:
            got = _blip_image_bytes(bg_pr, owner.part)
            if got is not None and _paste_blob(canvas, got[0], (0, 0, w, h), got[1]):
                return _sample_canvas_bg_rgb(canvas, (0, 0, w, h), (255, 255, 255))
            paint = _resolve_paint(bg_pr, None, theme)
            if isinstance(paint, _GradientSpec):
                g_img = _make_gradient_image(w, h, paint)
                canvas.alpha_composite(g_img, (0, 0))
                return paint.representative_rgba()[:3]
            if paint is not None and paint[3] > 0:
                ImageDraw.Draw(canvas, "RGBA").rectangle([0, 0, w, h], fill=paint)
                return paint[:3]
        bg_ref = bg.find("p:bgRef", NS)
        if bg_ref is not None:
            c = _extract_color_from_node(bg_ref, theme, ph_clr=theme.get("bg1", (255, 255, 255)))
            if c is not None and c[3] > 0:
                ImageDraw.Draw(canvas, "RGBA").rectangle([0, 0, w, h], fill=c)
                return c[:3]
    bg1 = theme.get("bg1", (255, 255, 255))
    ImageDraw.Draw(canvas, "RGBA").rectangle([0, 0, w, h], fill=(*bg1, 255))
    return bg1


def convert_pptx_to_pdf(
    pptx_path: Path,
    pdf_path: Path,
    width: int = RENDER_WIDTH,
    height: int = RENDER_HEIGHT,
) -> Path:
    """用内置 python-pptx + Pillow 将 `.pptx` 排印输出为多页 `.pdf`（免 Office / 免 LibreOffice）。"""
    from PIL import Image, ImageDraw
    from pptx import Presentation

    pptx_path = Path(pptx_path)
    pdf_path = Path(pdf_path)
    pdf_path.parent.mkdir(parents=True, exist_ok=True)

    prs = Presentation(str(pptx_path))
    slide_w_emu = float(prs.slide_width or 12192000)
    slide_h_emu = float(prs.slide_height or 6858000)
    canvas_w, canvas_h = _fit_even(slide_w_emu, slide_h_emu, width, height)
    emu_to_px = canvas_w / slide_w_emu
    pt_to_px = canvas_h / (slide_h_emu / EMU_PER_PT)

    fonts = _FontPool()
    theme_cache: dict[int, dict[str, tuple[int, int, int]]] = {}
    pages_rgb: list[Image.Image] = []

    total = len(prs.slides)
    if total == 0:
        pages_rgb.append(Image.new("RGB", (canvas_w, canvas_h), (255, 255, 255)))
    else:
        for idx, slide in enumerate(prs.slides, 1):
            layout = slide.slide_layout
            master = layout.slide_master
            mid = id(master)
            if mid not in theme_cache:
                theme_cache[mid] = _parse_theme(master)
            theme = theme_cache[mid]

            canvas = Image.new("RGBA", (canvas_w, canvas_h), (255, 255, 255, 255))
            bg_rgb = _draw_slide_background(canvas, slide, layout, master, theme, (canvas_w, canvas_h))
            draw = ImageDraw.Draw(canvas, "RGBA")

            show_master = slide._element.get("showMasterSp", "1") not in ("0", "false")
            if show_master:
                seen_dec: set[tuple] = set()
                if layout._element.get("showMasterSp", "1") not in ("0", "false"):
                    _render_sp_tree(
                        canvas, draw, master._element.find("p:cSld/p:spTree", NS),
                        master.part, None, master._element, theme, bg_rgb,
                        fonts, emu_to_px, pt_to_px, _Transform(),
                        skip_placeholders=True, seen_decorations=seen_dec,
                    )
                _render_sp_tree(
                    canvas, draw, layout._element.find("p:cSld/p:spTree", NS),
                    layout.part, None, master._element, theme, bg_rgb,
                    fonts, emu_to_px, pt_to_px, _Transform(),
                    skip_placeholders=True, seen_decorations=seen_dec,
                )

            _render_sp_tree(
                canvas, draw, slide._element.find("p:cSld/p:spTree", NS),
                slide.part, layout._element, master._element, theme, bg_rgb,
                fonts, emu_to_px, pt_to_px, _Transform(),
                skip_placeholders=False, seen_decorations=None,
            )
            pages_rgb.append(canvas.convert("RGB"))

    staging = pdf_path.with_name(pdf_path.stem + ".converting.pdf")
    staging.unlink(missing_ok=True)
    try:
        pages_rgb[0].save(
            staging,
            "PDF",
            resolution=144.0,
            save_all=True,
            append_images=pages_rgb[1:],
        )
        staging.replace(pdf_path)
    finally:
        staging.unlink(missing_ok=True)
    return pdf_path


def convert_texts_to_pdf(
    texts: list[str],
    pdf_path: Path,
    width: int = RENDER_WIDTH,
    height: int = RENDER_HEIGHT,
) -> Path:
    """将纯 Python 抽取的 `.ppt`（OLE2）逐页文字排印为 16:9 讲义幻灯片 PDF，兜底无 Office 环境。"""
    from PIL import Image, ImageDraw

    pdf_path = Path(pdf_path)
    pdf_path.parent.mkdir(parents=True, exist_ok=True)
    canvas_w, canvas_h = _fit_even(16.0, 9.0, width, height)
    pt_to_px = canvas_h / 540.0
    emu_to_px = canvas_w / 12192000.0
    fonts = _FontPool()

    slide_texts = texts if texts else [""]
    total = len(slide_texts)
    pages_rgb: list[Image.Image] = []

    for idx, raw in enumerate(slide_texts, 1):
        canvas = Image.new("RGBA", (canvas_w, canvas_h), (255, 255, 255, 255))
        draw = ImageDraw.Draw(canvas, "RGBA")

        bar_h = max(6, int(round(canvas_h * 0.012)))
        draw.rectangle([0, 0, canvas_w, bar_h], fill=(37, 99, 235, 255))

        lines = [ln.strip() for ln in (raw or "").splitlines() if ln.strip()]
        title = lines[0] if lines else f"Slide {idx}"
        body_lines = lines[1:] if len(lines) > 1 else []

        pad_x = int(round(canvas_w * 0.065))
        title_y = int(round(canvas_h * 0.065))
        title_h = int(round(canvas_h * 0.14))

        title_paras = [
            {
                "align": "l",
                "mar_l": 0,
                "sz": 30.0,
                "runs": [(title, 30.0, True, (15, 23, 42, 255))],
                "empty": False,
            }
        ]
        t_vlines, _ = _layout_paragraphs(draw, title_paras, fonts, canvas_w - pad_x * 2, pt_to_px, emu_to_px, 1.0)
        ty = float(title_y)
        for ln in t_vlines[:2]:
            lx = float(pad_x)
            for tok, fnt, clr, tw in ln["segments"]:
                draw.text((lx, ty), tok, font=fnt, fill=clr)
                lx += tw
            ty += ln["h"]

        sep_y = max(int(ty + 10), title_y + int(title_h * 0.72))
        draw.line([(pad_x, sep_y), (canvas_w - pad_x, sep_y)], fill=(203, 213, 225, 255), width=2)

        if body_lines:
            body_paras = [
                {
                    "align": "l",
                    "mar_l": 0,
                    "sz": 21.0,
                    "runs": [(f"• {bl}" if len(body_lines) > 1 else bl, 21.0, False, (30, 41, 59, 255))],
                    "empty": False,
                }
                for bl in body_lines
            ]
            body_top = sep_y + int(round(canvas_h * 0.035))
            body_avail_h = canvas_h - body_top - int(round(canvas_h * 0.07))
            b_vlines, b_th = _layout_paragraphs(draw, body_paras, fonts, canvas_w - pad_x * 2, pt_to_px, emu_to_px, 1.0)
            if b_th > body_avail_h and b_th > 0:
                sc = max(0.58, min(0.95, (body_avail_h / b_th) ** 0.85))
                b_vlines, _ = _layout_paragraphs(draw, body_paras, fonts, canvas_w - pad_x * 2, pt_to_px, emu_to_px, sc)
            by = float(body_top)
            for ln in b_vlines:
                if by > canvas_h - int(round(canvas_h * 0.06)):
                    break
                lx = float(pad_x)
                for tok, fnt, clr, tw in ln["segments"]:
                    draw.text((lx, by), tok, font=fnt, fill=clr)
                    lx += tw
                by += ln["h"]

        footer_fnt = fonts.get(12.0 * pt_to_px, bold=False)
        footer_txt = f"{idx} / {total}"
        fw = _measure_w(draw, footer_txt, footer_fnt)
        draw.text((canvas_w - pad_x - fw, canvas_h - int(round(canvas_h * 0.048))), footer_txt, font=footer_fnt, fill=(148, 163, 184, 255))
        pages_rgb.append(canvas.convert("RGB"))

    staging = pdf_path.with_name(pdf_path.stem + ".converting.pdf")
    staging.unlink(missing_ok=True)
    try:
        pages_rgb[0].save(
            staging,
            "PDF",
            resolution=144.0,
            save_all=True,
            append_images=pages_rgb[1:],
        )
        staging.replace(pdf_path)
    finally:
        staging.unlink(missing_ok=True)
    return pdf_path
