# -*- coding: utf-8 -*-
"""用真实产物数据生成前端页面原型（单文件 HTML，双击即可看）。

为什么是单文件 HTML：
    前端（Vue 3 + Tauri）还没搭，而「先看到界面、先提修改意见」不需要等它。
    这个原型把**真实数据**（第1章的 28 页、逐页字数、时长、讲稿、幻灯片缩略图）
    全部内嵌进一个 HTML，不依赖网络、不依赖构建工具，双击就能开。

用法：
    cd 代码
    python scripts/build_frontend_prototype.py
    # 可选：--chapter "output/第5章 数字视频技术与应用"
"""

from __future__ import annotations

import argparse
import base64
import io
import json
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT / "backend" / "src"))

from lectio import pacing                                        # noqa: E402

DEFAULT_CHAPTER = _ROOT.parent / "output" / "样例-第1章渲染图"
OUT_HTML = _ROOT / "frontend" / "prototype" / "index.html"
THUMB_WIDTH = 520
THUMB_QUALITY = 72


def thumb_data_uri(png: Path, width: int = THUMB_WIDTH) -> str:
    """把幻灯片压成小图内嵌（否则一个文件十几 MB）。"""
    try:
        from PIL import Image
    except ImportError:
        return ""
    if not png.exists():
        return ""
    try:
        img = Image.open(png).convert("RGB")
        ratio = width / img.width
        img = img.resize((width, max(1, int(img.height * ratio))), Image.LANCZOS)
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=THUMB_QUALITY, optimize=True)
        return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()
    except Exception:
        return ""


def collect(chapter: Path) -> dict:
    """把产物目录读成一个给页面用的数据结构。"""
    pacing_json = json.loads((chapter / "pacing.json").read_text(encoding="utf-8"))
    report = json.loads((chapter / "report.json").read_text(encoding="utf-8"))
    manifest = json.loads((chapter / "audio" / "manifest.json").read_text(encoding="utf-8"))

    audio_items = manifest.get("items", {})
    pages_meta = {int(p["index"]): p for p in report.get("pages", [])}
    pace_pages = {int(p["page"]): p for p in pacing_json.get("pages", [])}

    pages = []
    for page in sorted(pace_pages):
        p = pace_pages[page]
        meta = pages_meta.get(page, {})
        audio = audio_items.get(str(page), {})
        script = (meta.get("script_clean") or meta.get("script") or "").strip()
        note = (meta.get("note_final") or meta.get("note") or "").strip()
        pages.append({
            "page": page,
            "section": p.get("section") or "",
            "chars": p.get("chars", 0),
            "budget": p.get("budget", 0),
            "seconds": p.get("seconds", 0.0),
            "time": p.get("time", ""),
            "over": bool(p.get("over")),
            "under": bool(p.get("under")),
            "expanded": bool(p.get("expanded")),
            "compressed": bool(meta.get("compressed")),
            "audio_seconds": float(audio.get("seconds") or 0.0),
            "audio_chars": audio.get("chars", 0),
            "cues": len(audio.get("cues") or []),
            "used_vision": bool(meta.get("used_vision")),
            "note": note,
            "script": script,
            "thumb": thumb_data_uri(Path(meta.get("image_path") or "")),
        })

    sections = []
    for s in pacing_json.get("sections", []):
        sections.append({
            "section": s.get("section", ""),
            "pages": s.get("pages", []),
            "page_count": s.get("page_count", 0),
            "chars": s.get("chars", 0),
            "seconds": s.get("seconds", 0.0),
            "time": s.get("time", ""),
            "target_minutes": s.get("target_minutes", 10.0),
            "over": bool(s.get("over")),
            "under": bool(s.get("under")),
        })

    return {
        "chapter": chapter.name,
        "title": report.get("title") or chapter.name,
        "pacing": {k: v for k, v in pacing_json.items() if k not in ("pages", "sections")},
        "sections": sections,
        "pages": pages,
        "stats": {
            "slides": report.get("slides", len(pages)),
            "used_vision": report.get("used_vision", 0),
            "total_seconds": report.get("total_seconds", 0.0),
            "stage_seconds": report.get("stage_seconds", {}),
            "prompt_tokens": report.get("prompt_tokens", 0),
            "completion_tokens": report.get("completion_tokens", 0),
            "cached_pages": report.get("cached_pages", 0),
            "failed": report.get("failed", 0) or 0,
        },
        "has": {
            "audio": (chapter / "audio").is_dir(),
            "subtitle": (chapter / "subtitle" / "all.srt").exists(),
            "video": (chapter / "video.mp4").exists(),
            "clips": (chapter / "clips").is_dir(),
            "quality": (chapter / "待复核清单.md").exists(),
        },
        "video": video_summary(chapter),
    }


def video_summary(chapter: Path) -> dict:
    out = {"file": "", "size_mb": 0.0, "seconds": 0.0, "subtitle_mode": ""}
    mp4 = chapter / "video.mp4"
    if mp4.exists():
        out["file"] = mp4.name
        out["size_mb"] = round(mp4.stat().st_size / 1048576, 1)
    try:
        import re
        text = (chapter / "视频清单.md").read_text(encoding="utf-8")
        m = re.search(r"时长 \*\*([\d:]+)\*\*", text)
        if m:
            parts = [int(x) for x in m.group(1).split(":")]
            out["seconds"] = parts[0] * 60 + parts[1] if len(parts) == 2 else 0
        m = re.search(r"字幕：(.+)", text)
        if m:
            out["subtitle_mode"] = m.group(1).strip()
    except Exception:
        pass
    return out


# ================================================================ 页面模板

CSS = """
:root{
  --bg:#f5f6f8; --panel:#fff; --line:#e3e6ea; --ink:#1f2329; --muted:#8a9099;
  --blue:#2563eb; --blue-bg:#eff4ff; --green:#0f9d58; --amber:#d97706;
  --red:#dc2626; --radius:10px;
}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);
  font:14px/1.6 "Microsoft YaHei","PingFang SC","Segoe UI",system-ui,sans-serif}
button{font:inherit;cursor:pointer;border:1px solid var(--line);background:#fff;
  color:var(--ink);border-radius:6px;padding:5px 12px}
button:hover{border-color:#c3c9d1;background:#fafbfc}
button.primary{background:var(--blue);border-color:var(--blue);color:#fff}
button.primary:hover{background:#1d4ed8}
.chip{display:inline-block;padding:1px 7px;border-radius:10px;font-size:12px;
  border:1px solid var(--line);color:var(--muted);background:#fafbfc}
.chip.ok{color:var(--green);border-color:#bfe3cd;background:#f0faf4}
.chip.warn{color:var(--amber);border-color:#f0dcb8;background:#fdf7ec}
.chip.bad{color:var(--red);border-color:#f2c4c4;background:#fdf1f1}
.chip.todo{color:var(--muted);border-style:dashed}

/* 顶栏 */
.topbar{display:flex;align-items:center;gap:16px;padding:10px 18px;background:var(--panel);
  border-bottom:1px solid var(--line);position:sticky;top:0;z-index:20}
.brand{font-weight:700;font-size:16px}
.brand .ver{font-weight:400;font-size:12px;color:var(--muted);margin-left:6px}
.topbar .chapter{color:var(--muted)}
.topbar .spacer{flex:1}
.topbar .stat{font-size:12px;color:var(--muted)}
.topbar .stat b{color:var(--ink);font-size:14px}

/* 流水线 */
.pipeline{display:flex;gap:0;padding:10px 18px;background:var(--panel);
  border-bottom:1px solid var(--line);overflow-x:auto}
.step{display:flex;align-items:center;gap:8px;padding:6px 14px;white-space:nowrap;
  border-right:1px solid var(--line)}
.step:last-child{border-right:0}
.step .no{width:20px;height:20px;border-radius:50%;background:#eef1f5;color:var(--muted);
  font-size:12px;display:flex;align-items:center;justify-content:center;flex:0 0 auto}
.step.done .no{background:#e6f4ec;color:var(--green)}
.step.todo .no{background:#f2f3f5;color:#b6bcc4}
.step.todo{color:var(--muted)}
.step .sub{font-size:12px;color:var(--muted)}

/* 三栏 */
.layout{display:grid;grid-template-columns:200px minmax(0,1fr) 280px;gap:14px;
  padding:14px 18px;align-items:start}
.panel{background:var(--panel);border:1px solid var(--line);border-radius:var(--radius)}
.panel h3{margin:0;padding:10px 14px;font-size:13px;color:var(--muted);
  border-bottom:1px solid var(--line);font-weight:600}

/* 左侧 */
.navitem{display:flex;align-items:center;gap:8px;padding:7px 14px;cursor:pointer;
  border-left:2px solid transparent}
.navitem:hover{background:#fafbfc}
.navitem.on{background:var(--blue-bg);border-left-color:var(--blue);color:var(--blue);
  font-weight:600}
.navitem .dot{width:6px;height:6px;border-radius:50%;background:var(--green);flex:0 0 auto}
.navitem.todo .dot{background:#d5d9de}
.navitem.todo{color:var(--muted)}
.tree{padding:6px 0}
.tree .sec{display:flex;justify-content:space-between;gap:8px;padding:5px 14px;
  cursor:pointer;font-size:13px}
.tree .sec:hover{background:#fafbfc}
.tree .sec.on{background:var(--blue-bg);color:var(--blue)}
.tree .sec .t{color:var(--muted);font-size:12px}

/* 中间 */
.viewer{padding:14px}
.slidewrap{background:#0f1216;border-radius:8px;padding:8px;display:flex;
  justify-content:center;align-items:center;min-height:260px}
.slidewrap img{max-width:100%;max-height:420px;border-radius:4px;display:block}
.tabs{display:flex;gap:4px;margin:12px 0 0}
.tab{padding:5px 12px;border-radius:6px 6px 0 0;border:1px solid transparent;
  border-bottom:0;color:var(--muted);cursor:pointer}
.tab.on{background:#fff;border-color:var(--line);color:var(--ink);font-weight:600}
.pane{border:1px solid var(--line);border-radius:0 8px 8px 8px;background:#fff;
  padding:14px 16px;max-height:340px;overflow:auto;white-space:pre-wrap}
.pane .pause{color:var(--blue);background:var(--blue-bg);border-radius:3px;padding:0 2px}
.pager{display:flex;align-items:center;gap:10px;margin-top:12px;color:var(--muted)}
.pager .spacer{flex:1}

/* 右侧 */
.insp{padding:12px 14px}
.row{display:flex;justify-content:space-between;gap:10px;padding:5px 0;
  border-bottom:1px dashed #eef0f3}
.row:last-child{border-bottom:0}
.row .k{color:var(--muted)}
.row .v{font-weight:600;text-align:right}
.bar{height:8px;background:#eef1f5;border-radius:4px;overflow:hidden;margin:4px 0 8px}
.bar i{display:block;height:100%;background:var(--blue)}
.bar i.over{background:var(--red)}
.bar i.under{background:var(--amber)}

/* 时间轴 */
.timeline{margin:0 18px 14px;padding:12px 14px}
.tl{display:flex;height:34px;border-radius:6px;overflow:hidden;border:1px solid var(--line)}
.seg{position:relative;cursor:pointer;border-right:1px solid rgba(255,255,255,.7);
  display:flex;align-items:center;justify-content:center;font-size:11px;color:#fff;
  overflow:hidden;min-width:2px;opacity:.92}
.seg:hover{opacity:1;box-shadow:inset 0 0 0 2px #1f2329}
.seg.on{opacity:1;box-shadow:inset 0 0 0 2px #1f2329}
.legend{display:flex;flex-wrap:wrap;gap:12px;margin-top:8px;font-size:12px;color:var(--muted);
  align-items:center}
.legend i{display:inline-block;width:10px;height:10px;border-radius:2px;margin-right:4px;
  vertical-align:-1px}

/* 页列表 */
.pagelist{margin:0 18px 40px;padding:12px 14px}
.cards{display:grid;grid-template-columns:repeat(auto-fill,minmax(230px,1fr));gap:10px}
.card{border:1px solid var(--line);border-radius:8px;padding:10px 12px;cursor:pointer;
  background:#fff}
.card:hover{border-color:#c3c9d1;box-shadow:0 1px 6px rgba(16,24,40,.06)}
.card.on{border-color:var(--blue);background:var(--blue-bg)}
.card .h{display:flex;align-items:center;gap:8px;margin-bottom:4px}
.card .p{font-weight:700}
.card .m{font-size:12px;color:var(--muted)}
.card .s{font-size:12px;color:#4b5563;margin-top:6px;display:-webkit-box;
  -webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}
.banner{margin:0 18px 14px;padding:10px 14px;border-radius:8px;background:#fff8e6;
  border:1px solid #f0dcb8;color:#8a5a00;font-size:13px}
.banner b{color:#6b4600}
"""


def render_html(data: dict) -> str:
    pages = data["pages"]
    pacing_info = data["pacing"]
    stats = data["stats"]
    video = data["video"]

    total_seconds = sum(p["seconds"] for p in pages) or 1.0
    palette = ["#2563eb", "#0ea5e9", "#0f9d58", "#d97706", "#7c3aed",
               "#db2777", "#0891b2", "#65a30d", "#e11d48", "#475569"]
    sec_index = {s["section"]: i for i, s in enumerate(data["sections"])}

    # ---- 流水线步骤（前 8 步是真实状态，后 4 步还没做）
    stages = [
        ("解析 PPT", f"{stats['slides']} 页", "done", "0.14 s/页"),
        ("讲义初稿", f"{stats['slides']} 页", "done",
         f"{stats['stage_seconds'].get('notes', 0):.1f}s"),
        ("主题 / 衔接", "合并成篇", "done",
         f"{stats['stage_seconds'].get('topic', 0) + stats['stage_seconds'].get('cohesion', 0):.1f}s"),
        ("口播讲稿", f"{pacing_info.get('total_chars', 0)} 字", "done",
         f"{stats['stage_seconds'].get('scripts', 0):.1f}s"),
        ("按节控时", f"{pacing_info.get('total_time', '')}", "done",
         "按 243 字/分钟"),
        ("语音合成", f"{len(pages)} 页", "done" if data["has"]["audio"] else "todo",
         f"{stats['stage_seconds'].get('tts', 0):.1f}s" if data["has"]["audio"] else "待做"),
        ("字幕", f"{sum(p['cues'] for p in pages)} 条", "done" if data["has"]["subtitle"] else "todo",
         "逐句边界"),
        ("合成视频", video.get("seconds") and f"{int(video['seconds']) // 60}:{int(video['seconds']) % 60:02d}" or "",
         "done" if data["has"]["video"] else "todo", video.get("subtitle_mode", "")),
    ]
    todo_stages = [("出题", "P5"), ("答疑", "P4"), ("学习通导出", "P2"), ("课程管理", "P1")]

    steps_html = []
    for i, (name, sub, state, extra) in enumerate(stages, 1):
        steps_html.append(
            f'<div class="step {state}"><span class="no">{i}</span>'
            f'<span>{name}</span><span class="sub">{sub}'
            f'{"　" + extra if extra else ""}</span></div>')
    for i, (name, sub) in enumerate(todo_stages, len(stages) + 1):
        steps_html.append(
            f'<div class="step todo"><span class="no">{i}</span>'
            f'<span>{name}</span><span class="sub">{sub}</span></div>')

    # ---- 左侧导航
    nav_done = [("导入课件", True), ("讲义", True), ("讲稿", True), ("音频", True),
                ("字幕", True), ("视频", True)]
    nav_todo = [("出题", False), ("答疑", False), ("学习通导出", False), ("设置", False)]
    nav_html = []
    for name, _ in nav_done:
        nav_html.append(f'<div class="navitem{" on" if name == "讲稿" else ""}">'
                        f'<span class="dot"></span>{name}</div>')
    for name, _ in nav_todo:
        nav_html.append(f'<div class="navitem todo"><span class="dot"></span>{name}'
                        f'<span class="chip todo" style="margin-left:auto">待做</span></div>')

    tree_html = []
    for s in data["sections"]:
        flag = "warn" if (s["over"] or s["under"]) else "ok"
        label = "超" if s["over"] else ("欠" if s["under"] else "达标")
        tree_html.append(
            f'<div class="sec" data-section="{s["section"]}">'
            f'<span>{s["section"]}</span>'
            f'<span class="t">{s["time"]} <span class="chip {flag}">{label}</span></span></div>')

    # ---- 时间轴
    segs = []
    for p in pages:
        color = palette[sec_index.get(p["section"], 0) % len(palette)]
        width = p["seconds"] / total_seconds * 100
        title = (f'第{p["page"]}页 · {p["section"]} · {p["time"]} · '
                 f'{p["chars"]} 字')
        segs.append(f'<div class="seg" data-page="{p["page"]}" '
                    f'style="flex:0 0 {width:.4f}%;background:{color}" '
                    f'title="{title}">{p["page"]}</div>')

    # ---- 页卡片
    cards = []
    for p in pages:
        chips = []
        if p["over"]:
            chips.append('<span class="chip bad">超预算</span>')
        if p["under"]:
            chips.append('<span class="chip warn">欠账</span>')
        if p["compressed"]:
            chips.append('<span class="chip">压缩过</span>')
        if p["expanded"]:
            chips.append('<span class="chip">补足过</span>')
        if p["used_vision"]:
            chips.append('<span class="chip">看了图</span>')
        if not chips:
            chips.append('<span class="chip ok">达标</span>')
        head = "".join(chips)
        brief = (p["script"] or p["note"]).replace("\n", " ")[:64]
        cards.append(
            f'<div class="card" data-page="{p["page"]}" data-section="{p["section"]}">'
            f'<div class="h"><span class="p">第 {p["page"]} 页</span>'
            f'<span class="chip">{p["section"]}</span>'
            f'<span class="m" style="margin-left:auto">{p["time"]}</span></div>'
            f'<div class="m">{p["chars"]} 字 / 预算 {p["budget"]} 字 '
            f'{head}</div>'
            f'<div class="s">{brief}…</div></div>')

    legend = []
    for i, s in enumerate(data["sections"]):
        color = palette[i % len(palette)]
        legend.append(f'<span><i style="background:{color}"></i>{s["section"]} '
                      f'{s["time"]}</span>')

    data_json = json.dumps(data, ensure_ascii=False)
    return HTML_TEMPLATE.replace("/*__DATA__*/", data_json) \
                        .replace("<!--PIPELINE-->", "".join(steps_html)) \
                        .replace("<!--NAV-->", "".join(nav_html)) \
                        .replace("<!--TREE-->", "".join(tree_html)) \
                        .replace("<!--SEGS-->", "".join(segs)) \
                        .replace("<!--LEGEND-->", "".join(legend)) \
                        .replace("<!--CARDS-->", "".join(cards)) \
                        .replace("<!--CHAPTER-->", data["chapter"]) \
                        .replace("<!--STATS-->", stats_html(stats, pacing_info, video))


def stats_html(stats: dict, pacing_info: dict, video: dict) -> str:
    bits = [
        f'<span class="stat"><b>{stats["slides"]}</b> 页</span>',
        f'<span class="stat"><b>{pacing_info.get("total_chars", 0)}</b> 字讲稿</span>',
        f'<span class="stat"><b>{pacing_info.get("total_time", "")}</b> 音频</span>',
    ]
    if video.get("size_mb"):
        bits.append(f'<span class="stat"><b>{video["size_mb"]}</b> MB 成片</span>')
    bits.append(f'<span class="stat">抽到 <b>{stats["used_vision"]}</b> 页需看图</span>')
    if stats.get("failed"):
        bits.append(f'<span class="stat" style="color:#dc2626">'
                    f'<b>{stats["failed"]}</b> 页失败</span>')
    return "".join(bits)


HTML_TEMPLATE = r"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Lectio · 页面原型</title>
<style>__CSS__</style>
</head>
<body>

<header class="topbar">
  <div class="brand">Lectio<span class="ver">页面原型 · 数据来自真实产物</span></div>
  <div class="chapter">📘 <!--CHAPTER--></div>
  <div class="spacer"></div>
  <!--STATS-->
  <div style="width:12px"></div>
  <button>导入课件</button>
  <button class="primary">一键生成</button>
</header>

<div class="pipeline"><!--PIPELINE--></div>

<div class="banner">
  <b>这是页面原型，不是成品界面。</b>所有数据都是 <!--CHAPTER--> 跑出来的真实结果；
  灰掉的条目（出题 / 答疑 / 学习通导出 / 设置）还没实现。
  看的时候请记一下哪里要改 —— 布局、信息多少、按钮位置、用词，都可以提。
</div>

<main class="layout">
  <aside class="panel">
    <h3>功能</h3>
    <div style="padding:6px 0"><!--NAV--></div>
    <h3>章节（按小节）</h3>
    <div class="tree"><!--TREE--></div>
  </aside>

  <section class="panel viewer">
    <div class="slidewrap"><img id="slide" alt="幻灯片"></div>
    <div class="tabs">
      <div class="tab on" data-tab="script">口播讲稿</div>
      <div class="tab" data-tab="note">讲义</div>
      <div class="tab" data-tab="meta">本页数据</div>
    </div>
    <div class="pane" id="pane">载入中…</div>
    <div class="pager">
      <button id="prev">← 上一页</button>
      <span id="pageno">1 / 28</span>
      <button id="next">下一页 →</button>
      <span class="spacer"></span>
      <span id="pagetitle" style="font-size:12px"></span>
    </div>
  </section>

  <aside class="panel">
    <h3>本页</h3>
    <div class="insp" id="insp"></div>
  </aside>
</main>

<section class="panel timeline">
  <h3 style="margin:-12px -14px 10px">整章时间轴（每格宽度 = 该页时长，点一下跳过去）</h3>
  <div class="tl"><!--SEGS--></div>
  <div class="legend"><!--LEGEND--></div>
</section>

<section class="panel pagelist">
  <h3 style="margin:-12px -14px 10px">全部页面</h3>
  <div class="cards"><!--CARDS--></div>
</section>

<script id="APP_DATA" type="application/json">/*__DATA__*/</script>
<script>
(function(){
  var DATA = JSON.parse(document.getElementById('APP_DATA').textContent);
  var pages = DATA.pages, cur = pages.length ? pages[0].page : 1, tab = 'script';
  var byPage = {}; pages.forEach(function(p){ byPage[p.page] = p; });

  function esc(s){ return (s||'').replace(/[&<>]/g, function(c){
    return {'&':'&amp;','<':'&lt;','>':'&gt;'}[c]; }); }
  function fmtPause(s){ return esc(s).replace(/\[停顿\]/g,'<span class="pause">[停顿]</span>'); }

  function text(p){
    if(tab==='note') return esc(p.note) || '（这一页没有讲义）';
    if(tab==='meta') return metaText(p);
    return fmtPause(p.script) || '（这一页没有讲稿）';
  }
  function metaText(p){
    return ['页码：' + p.page,
      '小节：' + p.section,
      '口播字数：' + p.chars + ' 字（预算 ' + p.budget + ' 字）',
      '预计时长：' + p.time,
      '实际音频：' + (p.audio_seconds ? p.audio_seconds.toFixed(1) + ' 秒' : '（还没合成）'),
      '字幕条数：' + p.cues,
      '用了视觉模型：' + (p.used_vision ? '是' : '否'),
      '压缩过：' + (p.compressed ? '是' : '否'),
      '补足过：' + (p.expanded ? '是' : '否')
    ].join('\n');
  }

  function show(page){
    var p = byPage[page]; if(!p) return;
    cur = page;
    var img = document.getElementById('slide');
    if(p.thumb){ img.src = p.thumb; img.style.display='block'; }
    else { img.removeAttribute('src'); img.style.display='none'; }
    document.getElementById('pane').innerHTML = text(p);
    document.getElementById('pageno').textContent = page + ' / ' + pages.length;
    document.getElementById('pagetitle').textContent =
      p.section + '　' + p.time + '　' + p.chars + ' 字';
    var ratio = p.budget ? p.chars / p.budget : 0;
    var cls = ratio > 1.1 ? 'over' : (ratio < 0.85 ? 'under' : '');
    document.getElementById('insp').innerHTML =
      row('小节', p.section) +
      row('口播字数', p.chars + ' <span style="color:#8a9099;font-weight:400">/ ' + p.budget + '</span>') +
      '<div class="bar"><i class="' + cls + '" style="width:' +
        Math.min(100, ratio*100).toFixed(0) + '%"></i></div>' +
      row('预算完成度', (ratio*100).toFixed(0) + '%') +
      row('预计时长', p.time) +
      row('实际音频', p.audio_seconds ? p.audio_seconds.toFixed(1)+' 秒' : '—') +
      row('字幕', p.cues + ' 条') +
      row('停顿标记', p.pauses === undefined ? '—' : p.pauses + ' 处') +
      row('视觉模型', p.used_vision ? '用过' : '没用') +
      row('状态', statusText(p));
    highlight();
  }
  function row(k,v){ return '<div class="row"><span class="k">'+k+
    '</span><span class="v">'+v+'</span></div>'; }
  function statusText(p){
    var t=[];
    if(p.compressed) t.push('压缩过');
    if(p.expanded) t.push('补足过');
    if(p.over) t.push('超预算');
    if(p.under) t.push('欠账');
    return t.length? t.join('、') : '正常';
  }
  function highlight(){
    document.querySelectorAll('.seg').forEach(function(e){
      e.classList.toggle('on', +e.dataset.page === cur); });
    document.querySelectorAll('.card').forEach(function(e){
      e.classList.toggle('on', +e.dataset.page === cur); });
  }

  document.querySelectorAll('.card,.seg').forEach(function(e){
    e.addEventListener('click', function(){ show(+e.dataset.page); }); });
  document.querySelectorAll('.tab').forEach(function(t){
    t.addEventListener('click', function(){
      tab = t.dataset.tab;
      document.querySelectorAll('.tab').forEach(function(x){
        x.classList.toggle('on', x === t); });
      show(cur); }); });
  document.querySelectorAll('.tree .sec').forEach(function(s){
    s.addEventListener('click', function(){
      var sec = s.dataset.section;
      var first = pages.filter(function(p){ return p.section === sec; })[0];
      if(first) show(first.page);
      document.querySelectorAll('.tree .sec').forEach(function(x){
        x.classList.toggle('on', x === s); }); }); });
  document.getElementById('prev').onclick = function(){
    var i = pages.findIndex(function(p){ return p.page === cur; });
    if(i > 0) show(pages[i-1].page); };
  document.getElementById('next').onclick = function(){
    var i = pages.findIndex(function(p){ return p.page === cur; });
    if(i >= 0 && i < pages.length-1) show(pages[i+1].page); };
  document.addEventListener('keydown', function(e){
    if(e.key === 'ArrowLeft') document.getElementById('prev').click();
    if(e.key === 'ArrowRight') document.getElementById('next').click(); });

  show(cur);
})();
</script>
</body>
</html>
"""


def main() -> int:
    ap = argparse.ArgumentParser(description="用真实产物数据生成前端页面原型")
    ap.add_argument("--chapter", default=str(DEFAULT_CHAPTER),
                    help="产物目录，默认第1章样例")
    ap.add_argument("--out", default=str(OUT_HTML), help="输出的 HTML 路径")
    args = ap.parse_args()

    chapter = Path(args.chapter)
    if not (chapter / "pacing.json").exists():
        print(f"这个目录里没有 pacing.json，跑过讲稿生成才有：{chapter}", file=sys.stderr)
        return 2

    print(f"读取产物：{chapter}")
    data = collect(chapter)
    print(f"  页面 {len(data['pages'])} 页，小节 {len(data['sections'])} 个，"
          f"缩略图 {sum(1 for p in data['pages'] if p['thumb'])} 张")

    html = render_html(data).replace("__CSS__", CSS)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(html, encoding="utf-8")
    print(f"已生成：{out}（{out.stat().st_size / 1048576:.1f} MB）")
    print("双击打开即可（或拖进浏览器）。改样式/布局就改这个文件里的 CSS 和模板。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
