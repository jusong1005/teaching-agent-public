# -*- coding: utf-8 -*-
"""生成 4 个不同风格的页面样例，供挑选。

四个样例不是「换配色」，而是四种不同的信息组织方式：

    A · 深色演播室   幻灯片是主角，适合一页页审片
    B · 数据仪表盘   一眼看全局和问题
    C · 讲稿编辑器   密集三栏，适合逐页改讲稿（教师介入）
    D · 故事板       横向胶片，看节奏（哪一节多少页、每页多长）

用法：
    cd 代码
    python scripts/build_prototype_variants.py
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT / "scripts"))
sys.path.insert(0, str(_ROOT / "backend" / "src"))

from build_frontend_prototype import DEFAULT_CHAPTER, collect        # noqa: E402

OUT_DIR = _ROOT / "frontend" / "prototype"

PALETTE = ["#2563eb", "#0ea5e9", "#0f9d58", "#d97706", "#7c3aed",
           "#db2777", "#0891b2", "#65a30d", "#e11d48", "#64748b"]

# ---------------------------------------------------------------- 公共 JS

CORE_JS = r"""
var DATA = JSON.parse(document.getElementById('APP_DATA').textContent);
var pages = DATA.pages, byPage = {}, cur = pages.length ? pages[0].page : 1;
pages.forEach(function(p){ byPage[p.page] = p; });
function $(s){ return document.querySelector(s); }
function $$(s){ return Array.prototype.slice.call(document.querySelectorAll(s)); }
function esc(s){ return (s||'').replace(/[&<>]/g,function(c){
  return {'&':'&amp;','<':'&lt;','>':'&gt;'}[c]; }); }
function withPause(s){ return esc(s).replace(/\[停顿\]/g,
  '<span class="pause">[停顿]</span>'); }
function fmt(sec){ sec = Math.round(sec||0);
  var m = Math.floor(sec/60), s = sec%60; return m + ':' + (s<10?'0':'') + s; }
function goto(page){
  page = +page; if(!byPage[page]) return;
  cur = page; var p = byPage[page];
  if(window.renderSlide) renderSlide(p);
  if(window.renderPane) renderPane(p);
  if(window.renderInsp) renderInsp(p);
  if(window.highlight) highlight(p);
  if(window.afterShow) afterShow(p);
}
function step(d){ var i = pages.map(function(p){return p.page;}).indexOf(cur);
  var j = i + d; if(j >= 0 && j < pages.length) goto(pages[j].page); }
document.addEventListener('keydown', function(e){
  if(e.target.tagName === 'TEXTAREA' || e.target.tagName === 'INPUT') return;
  if(e.key === 'ArrowLeft') step(-1);
  if(e.key === 'ArrowRight') step(1); });
"""


# ================================================================ A 深色演播室

A_CSS = """
*{box-sizing:border-box}
body{margin:0;background:#0d1015;color:#e6e9ee;
  font:14px/1.65 "Microsoft YaHei","PingFang SC","Segoe UI",system-ui,sans-serif}
a{color:#38bdf8;text-decoration:none}
.top{display:flex;align-items:center;gap:14px;padding:12px 22px;
  border-bottom:1px solid #1e242c;background:#12161c;position:sticky;top:0;z-index:9}
.logo{font-weight:700;letter-spacing:.5px}
.logo span{color:#38bdf8}
.ttl{color:#7d8794;font-size:13px}
.sp{flex:1}
.pill{padding:3px 10px;border-radius:999px;background:#1a2028;border:1px solid #262e38;
  font-size:12px;color:#9aa5b1}
.pill b{color:#e6e9ee}
.stage{display:grid;grid-template-columns:minmax(0,1fr) 330px;gap:0;height:calc(100vh - 57px)}
.left{display:flex;flex-direction:column;min-width:0}
.slidebox{flex:1;display:flex;align-items:center;justify-content:center;
  padding:26px;background:radial-gradient(ellipse at 50% 0%,#1a212a 0%,#0d1015 70%);
  min-height:0}
.slidebox img{max-width:100%;max-height:100%;border-radius:8px;
  box-shadow:0 24px 60px rgba(0,0,0,.6),0 0 0 1px #262e38}
.tabs{display:flex;gap:2px;padding:0 26px;border-bottom:1px solid #1e242c;background:#12161c}
.tab{padding:9px 16px;color:#7d8794;cursor:pointer;border-bottom:2px solid transparent;
  font-size:13px}
.tab.on{color:#e6e9ee;border-bottom-color:#38bdf8}
.pane{height:230px;overflow:auto;padding:18px 26px;background:#0f1318;
  font-size:14.5px;line-height:1.9;white-space:pre-wrap;color:#c8d0d9}
.pause{color:#fbbf24;background:rgba(251,191,36,.12);border-radius:3px;padding:0 2px}
.bar{display:flex;align-items:center;gap:14px;padding:10px 26px;background:#12161c;
  border-top:1px solid #1e242c;color:#7d8794;font-size:13px}
.bar button{background:#1a2028;border:1px solid #2a333e;color:#c8d0d9;border-radius:6px;
  padding:5px 12px;cursor:pointer;font:inherit}
.bar button:hover{background:#222b35;color:#fff}
.right{border-left:1px solid #1e242c;background:#12161c;overflow:auto;padding:18px 20px}
.right h4{margin:0 0 12px;font-size:12px;color:#7d8794;letter-spacing:1px;font-weight:600}
.kv{display:flex;justify-content:space-between;padding:7px 0;border-bottom:1px solid #1a2028;
  font-size:13px}
.kv span:first-child{color:#7d8794}
.kv span:last-child{font-weight:600}
.meter{height:6px;border-radius:3px;background:#1a2028;overflow:hidden;margin:6px 0 14px}
.meter i{display:block;height:100%;background:#38bdf8}
.meter i.over{background:#f87171}
.meter i.under{background:#fbbf24}
.tag{display:inline-block;padding:1px 8px;border-radius:999px;font-size:11px;
  border:1px solid #2a333e;color:#9aa5b1;margin-right:4px}
.tag.ok{color:#4ade80;border-color:#1f4d33;background:rgba(74,222,128,.08)}
.tag.bad{color:#f87171;border-color:#5a2a2a;background:rgba(248,113,113,.08)}
.tag.warn{color:#fbbf24;border-color:#5a4a1f;background:rgba(251,191,36,.08)}
.strip{display:flex;gap:3px;padding:12px 0 4px;overflow-x:auto}
.dot{flex:0 0 auto;width:22px;height:22px;border-radius:5px;background:#1a2028;
  color:#7d8794;font-size:11px;display:flex;align-items:center;justify-content:center;
  cursor:pointer;border:1px solid transparent}
.dot.on{background:#38bdf8;color:#0d1015;font-weight:700}
.dot.over{border-color:#f87171}
.sections{margin-top:16px}
.sec{display:flex;justify-content:space-between;padding:6px 8px;border-radius:6px;
  cursor:pointer;font-size:12.5px;color:#9aa5b1}
.sec:hover{background:#1a2028}
.sec.on{background:#1a2028;color:#38bdf8}
.sec .t{color:#7d8794}
"""


def variant_a(data: dict) -> str:
    pages, sections, stats = data["pages"], data["sections"], data["stats"]
    pacing = data["pacing"]
    total = sum(p["seconds"] for p in pages) or 1
    sec_index = {s["section"]: i for i, s in enumerate(sections)}

    dots = "".join(
        f'<div class="dot{" over" if (p["over"] or p["under"]) else ""}" '
        f'data-page="{p["page"]}" title="第{p["page"]}页 {p["time"]}">{p["page"]}</div>'
        for p in pages)
    secs = "".join(
        f'<div class="sec" data-section="{s["section"]}"><span>{s["section"]}</span>'
        f'<span class="t">{s["time"]}</span></div>' for s in sections)

    return f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>样例A · 深色演播室</title><style>{A_CSS}</style></head><body>
<div class="top">
  <div class="logo">Lectio<span> · 演播室</span></div>
  <div class="ttl">{data['chapter']}</div>
  <div class="sp"></div>
  <div class="pill">讲稿 <b>{pacing.get('total_chars', 0)}</b> 字</div>
  <div class="pill">音频 <b>{pacing.get('total_time', '')}</b></div>
  <div class="pill">成片 <b>{data['video'].get('size_mb', 0)} MB</b></div>
  <div class="pill" style="border-color:#2b4a63;color:#38bdf8">字幕已烧进画面</div>
</div>
<div class="stage">
  <div class="left">
    <div class="slidebox"><img id="slide" alt="幻灯片"></div>
    <div class="tabs">
      <div class="tab on" data-tab="script">口播讲稿</div>
      <div class="tab" data-tab="note">讲义</div>
    </div>
    <div class="pane" id="pane"></div>
    <div class="bar">
      <button id="prev">← 上一页</button>
      <button id="next">下一页 →</button>
      <span id="pos"></span>
      <span class="sp"></span>
      <span>← → 键也能翻页</span>
    </div>
  </div>
  <div class="right">
    <h4>本页</h4>
    <div id="insp"></div>
    <h4 style="margin-top:22px">整章进度（{len(pages)} 页 / {pacing.get('total_time', '')}）</h4>
    <div class="strip">{dots}</div>
    <h4 style="margin-top:22px">小节</h4>
    <div class="sections">{secs}</div>
  </div>
</div>
<script id="APP_DATA" type="application/json">{json.dumps(data, ensure_ascii=False)}</script>
<script>{CORE_JS}
var tab = 'script';
window.renderSlide = function(p){{
  var img = $('#slide');
  if(p.thumb){{ img.src = p.thumb; img.style.display=''; }} else {{ img.style.display='none'; }}
}};
window.renderPane = function(p){{
  $('#pane').innerHTML = tab === 'note'
    ? (esc(p.note) || '（这一页没有讲义）')
    : (withPause(p.script) || '（这一页没有讲稿）');
  $('#pos').textContent = p.page + ' / ' + pages.length + '　' + p.section;
}};
window.renderInsp = function(p){{
  var r = p.budget ? p.chars / p.budget : 0;
  var cls = r > 1.1 ? 'over' : (r < 0.85 ? 'under' : '');
  var tags = [];
  if(p.over) tags.push('<span class="tag bad">超预算</span>');
  if(p.under) tags.push('<span class="tag warn">欠账</span>');
  if(p.compressed) tags.push('<span class="tag">压缩过</span>');
  if(p.expanded) tags.push('<span class="tag">补足过</span>');
  if(p.used_vision) tags.push('<span class="tag">看过图</span>');
  if(!tags.length) tags.push('<span class="tag ok">达标</span>');
  $('#insp').innerHTML =
    kv('小节', p.section) + kv('页', '第 ' + p.page + ' 页') +
    kv('口播字数', p.chars + ' / ' + p.budget) +
    '<div class="meter"><i class="' + cls + '" style="width:' +
      Math.min(100, r * 100).toFixed(0) + '%"></i></div>' +
    kv('预计时长', p.time) +
    kv('实际音频', p.audio_seconds ? p.audio_seconds.toFixed(1) + ' 秒' : '—') +
    kv('字幕', p.cues + ' 条') +
    '<div style="margin-top:12px">' + tags.join('') + '</div>';
}};
function kv(k, v){{ return '<div class="kv"><span>' + k + '</span><span>' + v + '</span></div>'; }}
window.highlight = function(p){{
  $$('.dot').forEach(function(e){{ e.classList.toggle('on', +e.dataset.page === p.page); }});
  $$('.sec').forEach(function(e){{ e.classList.toggle('on', e.dataset.section === p.section); }});
  var d = $('.dot.on'); if(d && d.scrollIntoView) d.scrollIntoView({{block:'nearest',inline:'center'}});
}};
$$('.tab').forEach(function(t){{ t.onclick = function(){{
  tab = t.dataset.tab; $$('.tab').forEach(function(x){{ x.classList.toggle('on', x === t); }});
  renderPane(byPage[cur]); }}; }});
$$('.dot').forEach(function(e){{ e.onclick = function(){{ goto(e.dataset.page); }}; }});
$$('.sec').forEach(function(e){{ e.onclick = function(){{
  var f = pages.filter(function(p){{ return p.section === e.dataset.section; }})[0];
  if(f) goto(f.page); }}; }});
$('#prev').onclick = function(){{ step(-1); }};
$('#next').onclick = function(){{ step(1); }};
goto(cur);
</script></body></html>"""


# ================================================================ B 仪表盘

B_CSS = """
*{box-sizing:border-box}
body{margin:0;background:#f4f6fb;color:#111827;
  font:14px/1.6 "Microsoft YaHei","PingFang SC","Segoe UI",system-ui,sans-serif}
.top{display:flex;align-items:center;gap:16px;padding:16px 30px;background:#fff;
  border-bottom:1px solid #e8ecf3}
.logo{font-weight:800;font-size:17px;letter-spacing:-.2px}
.logo i{color:#4f46e5;font-style:normal}
.ttl{color:#9aa3b2;font-size:13px}
.sp{flex:1}
.btn{border:1px solid #e3e8f0;background:#fff;border-radius:9px;padding:7px 15px;
  cursor:pointer;font:inherit;color:#374151}
.btn:hover{background:#f9fafb;border-color:#d3dae5}
.btn.p{background:#4f46e5;border-color:#4f46e5;color:#fff}
.btn.p:hover{background:#4338ca}
.wrap{padding:22px 30px 60px;max-width:1500px;margin:0 auto}
.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:16px}
.card{background:#fff;border-radius:14px;padding:18px 20px;
  box-shadow:0 1px 2px rgba(16,24,40,.04),0 8px 24px -12px rgba(16,24,40,.12)}
.card .k{color:#9aa3b2;font-size:12.5px;display:flex;align-items:center;gap:6px}
.card .v{font-size:28px;font-weight:800;letter-spacing:-.5px;margin-top:6px}
.card .v small{font-size:14px;font-weight:600;color:#9aa3b2;margin-left:3px}
.card .sub{color:#9aa3b2;font-size:12px;margin-top:2px}
.grid{display:grid;grid-template-columns:minmax(0,1.6fr) minmax(0,1fr);gap:18px;margin-top:18px}
.panel{background:#fff;border-radius:14px;padding:18px 20px;
  box-shadow:0 1px 2px rgba(16,24,40,.04),0 8px 24px -12px rgba(16,24,40,.12)}
.panel h3{margin:0 0 14px;font-size:14px;font-weight:700;display:flex;align-items:center;gap:8px}
.panel h3 .sp{flex:1}
.panel h3 .hint{font-weight:400;color:#9aa3b2;font-size:12px}
.secrow{display:flex;align-items:center;gap:12px;padding:9px 0;border-bottom:1px solid #f1f4f9;
  cursor:pointer}
.secrow:last-child{border-bottom:0}
.secrow:hover{background:#fafbfe}
.secrow .name{width:72px;font-weight:700;font-size:13px}
.secrow .track{flex:1;height:10px;border-radius:5px;background:#eef1f7;position:relative;
  overflow:hidden}
.secrow .track i{position:absolute;left:0;top:0;height:100%;border-radius:5px}
.secrow .track u{position:absolute;top:-3px;bottom:-3px;width:2px;background:#111827;
  opacity:.35;border-radius:1px}
.secrow .val{width:112px;text-align:right;font-size:12.5px;color:#6b7280}
.pct{font-weight:700}
.pct.bad{color:#dc2626}
.pct.warn{color:#d97706}
.pct.ok{color:#0f9d58}
.issue{display:flex;gap:10px;padding:10px 0;border-bottom:1px solid #f1f4f9}
.issue:last-child{border-bottom:0}
.issue .ic{width:20px;height:20px;border-radius:6px;flex:0 0 auto;display:flex;
  align-items:center;justify-content:center;font-size:11px;font-weight:700;color:#fff;
  background:#d97706}
.issue .ic.bad{background:#dc2626}
.issue .ic.info{background:#4f46e5}
.issue .tx{font-size:13px;color:#374151}
.issue .tx b{color:#111827}
table{width:100%;border-collapse:collapse;font-size:13px}
th{text-align:left;color:#9aa3b2;font-weight:600;padding:8px 10px;
  border-bottom:1px solid #eef1f7;font-size:12.5px;white-space:nowrap}
td{padding:8px 10px;border-bottom:1px solid #f5f7fb;cursor:pointer}
tr:hover td{background:#fafbfe}
tr.on td{background:#eef2ff}
.tag{display:inline-block;padding:1px 8px;border-radius:6px;font-size:11.5px;font-weight:600}
.tag.ok{background:#e8f7ef;color:#0f9d58}
.tag.warn{background:#fdf3e3;color:#b45309}
.tag.bad{background:#fdecec;color:#dc2626}
.tag.info{background:#eef2ff;color:#4f46e5}
.chips{display:flex;flex-wrap:wrap;gap:6px;margin-bottom:10px}
.chip{padding:5px 11px;border-radius:999px;border:1px solid #e3e8f0;background:#fff;
  cursor:pointer;font-size:12.5px;color:#374151}
.chip:hover{border-color:#c7d2fe;color:#4f46e5}
.chip.on{background:#4f46e5;border-color:#4f46e5;color:#fff;font-weight:600}
.thumb{width:100%;border-radius:10px;border:1px solid #eef1f7;display:block}
"""


def variant_b(data: dict) -> str:
    pages, sections, stats = data["pages"], data["sections"], data["stats"]
    pacing, video = data["pacing"], data["video"]
    sec_index = {s["section"]: i for i, s in enumerate(sections)}

    # 统计卡
    ratio = pacing.get("total_seconds", 0) / 60 / (pacing.get("chapter_minutes", 90) or 90)
    cards = [
        ("课件规模", str(stats["slides"]), "页", f"需看图 {stats['used_vision']} 页"),
        ("口播讲稿", f"{pacing.get('total_chars', 0):,}", "字",
         f"平均每页 {int(pacing.get('total_chars', 0) / max(1, len(pages)))} 字"),
        ("预计时长", pacing.get("total_time", ""), "",
         f"目标 {pacing.get('chapter_minutes', 90):.0f} 分钟 · 完成 {ratio * 100:.0f}%"),
        ("成片", f"{video.get('size_mb', 0)}", "MB",
         f"{video.get('subtitle_mode', '还没合成') or '还没合成'}"),
    ]
    card_html = "".join(
        f'<div class="card"><div class="k">{k}</div>'
        f'<div class="v">{v}<small>{u}</small></div>'
        f'<div class="sub">{s}</div></div>' for k, v, u, s in cards)

    # 小节进度条：灰色轨道 = 目标，彩色填充 = 实际
    rows = []
    for i, s in enumerate(sections):
        target = s["target_minutes"] * 60
        actual = s["seconds"]
        pct = actual / target * 100 if target else 0
        cls = "bad" if pct > 110 else ("warn" if pct < 85 else "ok")
        color = PALETTE[i % len(PALETTE)]
        mark = min(100, 100 / max(0.001, pct / 100)) if pct else 0
        rows.append(
            f'<div class="secrow" data-section="{s["section"]}">'
            f'<span class="name">{s["section"]}</span>'
            f'<span class="track"><i style="width:{min(100, pct):.1f}%;background:{color}">'
            f'</i><u style="left:calc(100% - 2px)"></u></span>'
            f'<span class="val">{s["time"]} / {s["target_minutes"]:.0f}分 '
            f'<span class="pct {cls}">{pct:.0f}%</span></span></div>')

    # 问题清单
    issues = []
    over = [p for p in pages if p["over"]]
    under = [p for p in pages if p["under"]]
    if over:
        issues.append(("bad", f"<b>{len(over)} 页</b>超出预算：第 "
                              f"{'、'.join(str(p['page']) for p in over[:8])}"
                              f"{'…' if len(over) > 8 else ''} 页"))
    if under:
        ids = "、".join(str(p["page"]) for p in under[:8])
        issues.append(("warn", f"<b>{len(under)} 页</b>低于预算 85%：第 {ids}"
                               f"{'…' if len(under) > 8 else ''} 页"))
    for s in sections:
        if s["over"]:
            issues.append(("bad", f"小节 <b>{s['section']}</b> 超时长："
                                  f"{s['time']} / {s['target_minutes']:.0f} 分钟"))
        elif s["under"]:
            issues.append(("warn", f"小节 <b>{s['section']}</b> 讲不满："
                                   f"{s['time']} / {s['target_minutes']:.0f} 分钟"))
    vision = [p for p in pages if p["used_vision"]]
    issues.append(("info", f"<b>{len(vision)} 页</b>文字层不足，调用了视觉模型"
                           f"（第 {'、'.join(str(p['page']) for p in vision[:6])}"
                           f"{'…' if len(vision) > 6 else ''} 页）"))
    if stats.get("cached_pages"):
        issues.append(("info", f"这次复用了 <b>{stats['cached_pages']} 页</b>缓存，"
                               f"没有重复调模型"))
    issue_html = "".join(
        f'<div class="issue"><span class="ic {c}">{"!" if c != "info" else "i"}</span>'
        f'<span class="tx">{t}</span></div>' for c, t in issues)

    # 表格
    rows_html = []
    for p in pages:
        audio_cell = f"{p['audio_seconds']:.0f}s" if p["audio_seconds"] else "—"
        rows_html.append(
            f'<tr data-page="{p["page"]}"><td><b>{p["page"]}</b></td>'
            f'<td>{p["section"]}</td><td>{p["chars"]}</td><td>{p["budget"]}</td>'
            f'<td>{p["time"]}</td><td>{audio_cell}</td><td>{p["cues"]}</td>'
            f'<td>{status_tag(p)}</td></tr>')
    table_rows = "".join(rows_html)

    return f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>样例B · 数据仪表盘</title><style>{B_CSS}</style></head><body>
<div class="top">
  <div class="logo">教学<i>智能体</i></div>
  <div class="ttl">{data['chapter']}</div>
  <div class="sp"></div>
  <button class="btn">导入课件</button>
  <button class="btn">重新生成讲稿</button>
  <button class="btn p">合成视频</button>
</div>
<div class="wrap">
  <div class="cards">{card_html}</div>
  <div class="grid">
    <div class="panel">
      <h3>各小节时长 vs 目标 <span class="sp"></span>
        <span class="hint">灰条 = 目标（{pacing.get('effective_section_minutes', 10):.1f} 分钟/节）</span></h3>
      {''.join(rows)}
    </div>
    <div class="panel">
      <h3>需要你留意 <span class="sp"></span><span class="hint">{len(issues)} 条</span></h3>
      {issue_html}
    </div>
  </div>
  <div class="panel" style="margin-top:18px">
    <h3>逐页明细 <span class="sp"></span>
      <span class="hint">点一行看这一页</span></h3>
    <table>
      <thead><tr><th>页</th><th>小节</th><th>字数</th><th>预算</th><th>时长</th>
        <th>音频</th><th>字幕</th><th>状态</th></tr></thead>
      <tbody>{table_rows}</tbody>
    </table>
  </div>
  <div class="grid" style="grid-template-columns:minmax(0,1fr) minmax(0,1.2fr)">
    <div class="panel">
      <h3>选中页 <span class="sp"></span><span class="hint" id="pos"></span></h3>
      <img class="thumb" id="slide" alt="幻灯片">
    </div>
    <div class="panel">
      <h3>口播讲稿 <span class="sp"></span>
        <span class="hint" id="wc"></span></h3>
      <div id="pane" style="white-space:pre-wrap;font-size:14px;line-height:1.9;
        max-height:420px;overflow:auto"></div>
    </div>
  </div>
</div>
<script id="APP_DATA" type="application/json">{json.dumps(data, ensure_ascii=False)}</script>
<script>{CORE_JS}
window.renderSlide = function(p){{
  var img = $('#slide'); if(p.thumb){{ img.src = p.thumb; }} }};
window.renderPane = function(p){{
  $('#pane').innerHTML = withPause(p.script) || '（没有讲稿）';
  $('#wc').textContent = p.chars + ' 字 / 预算 ' + p.budget + ' 字';
  $('#pos').textContent = '第 ' + p.page + ' 页 · ' + p.section + ' · ' + p.time;
}};
window.highlight = function(p){{
  $$('tr').forEach(function(e){{ e.classList.toggle('on', +e.dataset.page === p.page); }});
}};
$$('tr[data-page]').forEach(function(e){{ e.onclick = function(){{ goto(e.dataset.page); }}; }});
$$('.secrow').forEach(function(e){{ e.onclick = function(){{
  var f = pages.filter(function(p){{ return p.section === e.dataset.section; }})[0];
  if(f) goto(f.page); }}; }});
goto(cur);
</script></body></html>"""


def status_tag(p: dict) -> str:
    if p["over"]:
        return '<span class="tag bad">超预算</span>'
    if p["under"]:
        return '<span class="tag warn">欠账</span>'
    if p["expanded"] or p["compressed"]:
        return '<span class="tag info">调整过</span>'
    return '<span class="tag ok">达标</span>'


# ================================================================ C 讲稿编辑器

C_CSS = """
*{box-sizing:border-box}
body{margin:0;background:#fff;color:#1f2937;
  font:13px/1.6 "Microsoft YaHei","PingFang SC","Segoe UI",system-ui,sans-serif}
.top{display:flex;align-items:center;gap:10px;padding:8px 14px;border-bottom:1px solid #e5e7eb;
  background:#fbfbfc}
.logo{font-weight:700;font-size:13px;color:#111827}
.crumb{color:#9ca3af;font-size:12px}
.sp{flex:1}
.tb{border:1px solid #e5e7eb;background:#fff;border-radius:5px;padding:4px 10px;
  cursor:pointer;font:inherit;font-size:12px;color:#374151}
.tb:hover{background:#f3f4f6}
.tb.p{background:#111827;border-color:#111827;color:#fff}
.tb.p:hover{background:#374151}
.tb.run{border-color:#bfdbfe;color:#1d4ed8;background:#eff6ff}
.cols{display:grid;grid-template-columns:236px minmax(0,1fr) 300px;
  height:calc(100vh - 45px)}
.outline{border-right:1px solid #e5e7eb;overflow:auto;background:#fcfcfd}
.outline .grp{padding:8px 12px 4px;font-size:11px;color:#9ca3af;font-weight:700;
  letter-spacing:.5px;text-transform:uppercase;position:sticky;top:0;background:#fcfcfd;
  border-bottom:1px solid #f3f4f6}
.item{display:flex;align-items:center;gap:8px;padding:5px 12px;cursor:pointer;
  border-left:2px solid transparent;font-size:12.5px}
.item:hover{background:#f3f4f6}
.item.on{background:#eff6ff;border-left-color:#2563eb;color:#1d4ed8;font-weight:600}
.item .n{width:22px;color:#9ca3af;font-variant-numeric:tabular-nums;font-size:11.5px}
.item.on .n{color:#2563eb}
.item .t{margin-left:auto;color:#9ca3af;font-size:11px}
.badge{width:6px;height:6px;border-radius:50%;background:#d1d5db}
.badge.bad{background:#ef4444}.badge.warn{background:#f59e0b}.badge.ok{background:#10b981}
.editor{display:flex;flex-direction:column;min-width:0}
.ehead{display:flex;align-items:center;gap:10px;padding:10px 18px;border-bottom:1px solid #f3f4f6}
.ehead .h{font-weight:700;font-size:14px}
.ehead .sec{color:#6b7280;font-size:12px}
.ebody{flex:1;overflow:auto;padding:18px 22px 40px;min-height:0}
textarea{width:100%;min-height:420px;border:1px solid #e5e7eb;border-radius:8px;
  padding:14px 16px;font:14.5px/2 "Microsoft YaHei","PingFang SC",system-ui,sans-serif;
  color:#111827;resize:vertical;outline:none}
textarea:focus{border-color:#93c5fd;box-shadow:0 0 0 3px #eff6ff}
.efoot{display:flex;align-items:center;gap:14px;padding:10px 18px;border-top:1px solid #f3f4f6;
  color:#6b7280;font-size:12px;background:#fcfcfd}
.gauge{flex:0 0 220px}
.gauge .tr{height:6px;background:#eef1f5;border-radius:3px;position:relative;overflow:hidden}
.gauge .tr i{position:absolute;left:0;top:0;height:100%;border-radius:3px;background:#10b981}
.gauge .tr i.over{background:#ef4444}
.gauge .tr i.under{background:#f59e0b}
.gauge .tr u{position:absolute;top:-2px;bottom:-2px;width:2px;background:#6b7280}
.side{border-left:1px solid #e5e7eb;overflow:auto;padding:14px}
.side img{width:100%;border:1px solid #e5e7eb;border-radius:6px;display:block}
.side h4{margin:16px 0 8px;font-size:11px;color:#9ca3af;letter-spacing:.6px;
  text-transform:uppercase}
.kv{display:flex;justify-content:space-between;padding:5px 0;font-size:12.5px;
  border-bottom:1px solid #f6f7f9}
.kv span:first-child{color:#9ca3af}
.kv span:last-child{font-weight:600;font-variant-numeric:tabular-nums}
.hint{color:#9ca3af;font-size:11.5px;line-height:1.7}
.tl{display:flex;gap:1px;margin-top:8px;height:20px;border-radius:4px;overflow:hidden}
.tl div{flex:1;background:#e5e7eb;cursor:pointer;min-width:2px}
.tl div.ok{background:#a7f3d0}.tl div.bad{background:#fecaca}.tl div.warn{background:#fde68a}
.tl div.on{outline:2px solid #2563eb;outline-offset:-2px}
"""


def variant_c(data: dict) -> str:
    pages, sections, stats = data["pages"], data["sections"], data["stats"]
    pacing = data["pacing"]

    outline = []
    last_sec = None
    for p in pages:
        if p["section"] != last_sec:
            outline.append(f'<div class="grp">{p["section"]}</div>')
            last_sec = p["section"]
        cls = "bad" if p["over"] else ("warn" if p["under"] else "ok")
        outline.append(
            f'<div class="item" data-page="{p["page"]}">'
            f'<span class="n">{p["page"]}</span>'
            f'<span class="badge {cls}"></span>'
            f'<span>{p["chars"]} 字</span>'
            f'<span class="t">{p["time"]}</span></div>')

    tl = "".join(
        f'<div class="{"bad" if p["over"] else ("warn" if p["under"] else "ok")}" '
        f'data-page="{p["page"]}" title="第{p["page"]}页 {p["time"]} {p["chars"]}字"></div>'
        for p in pages)

    return f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>样例C · 讲稿编辑器</title><style>{C_CSS}</style></head><body>
<div class="top">
  <div class="logo">Lectio</div>
  <div class="crumb">{data['chapter']} / 口播讲稿</div>
  <div class="sp"></div>
  <button class="tb">只重跑本页</button>
  <button class="tb run">压缩到预算</button>
  <button class="tb run">补足到预算</button>
  <button class="tb">重新合成音频</button>
  <button class="tb p">保存并继续</button>
</div>
<div class="cols">
  <div class="outline">{''.join(outline)}</div>
  <div class="editor">
    <div class="ehead">
      <span class="h" id="h">第 1 页</span>
      <span class="sec" id="sec"></span>
      <span class="sp"></span>
      <span class="hint">正文可直接编辑；`[停顿]` 会被 TTS 当停顿处理</span>
    </div>
    <div class="ebody">
      <textarea id="ta" spellcheck="false"></textarea>
    </div>
    <div class="efoot">
      <div class="gauge">
        <div style="display:flex;justify-content:space-between;margin-bottom:3px">
          <span id="wc">—</span><span id="bc">预算 —</span></div>
        <div class="tr"><i id="gi" style="width:0"></i><u style="left:calc(100% - 2px)"></u></div>
      </div>
      <span id="st"></span>
      <span class="sp"></span>
      <span>← → 翻页　|　改完点「只重跑本页」只重做这一页</span>
    </div>
  </div>
  <div class="side">
    <img id="slide" alt="幻灯片">
    <h4>本页指标</h4>
    <div id="insp"></div>
    <h4>整章节奏</h4>
    <div class="tl" id="tl">{tl}</div>
    <div class="hint" style="margin-top:8px">
      绿=达标　黄=讲不满　红=超预算<br>点一下跳过去</div>
    <h4>本节</h4>
    <div id="secinfo" class="hint"></div>
  </div>
</div>
<script id="APP_DATA" type="application/json">{json.dumps(data, ensure_ascii=False)}</script>
<script>{CORE_JS}
var ta = $('#ta'), dirty = false;
function countChars(t){{
  var m = t.replace(/\\[停顿\\]/g, '').match(/[\\u4e00-\\u9fa5A-Za-z0-9]/g);
  return m ? m.length : 0;
}}
window.renderSlide = function(p){{
  var img = $('#slide'); if(p.thumb) img.src = p.thumb; }};
window.renderPane = function(p){{
  ta.value = p.script || '';
  dirty = false; ta.style.borderColor = '#e5e7eb';
  $('#h').textContent = '第 ' + p.page + ' 页';
  $('#sec').textContent = p.section;
  gauge(p);
  $('#insp').innerHTML =
    kv('预计时长', p.time) + kv('实际音频', p.audio_seconds ?
      p.audio_seconds.toFixed(1) + ' 秒' : '—') + kv('字幕条数', p.cues) +
    kv('停顿标记', (p.script.match(/\\[停顿\\]/g) || []).length + ' 处') +
    kv('视觉模型', p.used_vision ? '用过' : '没用');
  var sec = DATA.sections.filter(function(s){{ return s.section === p.section; }})[0];
  $('#secinfo').innerHTML = sec ? ('共 ' + sec.page_count + ' 页　' + sec.time +
    ' / 目标 ' + sec.target_minutes.toFixed(0) + ' 分钟') : '';
}};
function gauge(p){{
  var n = countChars(ta.value), budget = p.budget || 1, r = n / budget;
  $('#wc').textContent = n + ' 字';
  $('#bc').textContent = '预算 ' + budget + ' 字';
  var i = $('#gi');
  i.style.width = Math.min(100, r * 100).toFixed(0) + '%';
  i.className = r > 1.1 ? 'over' : (r < 0.85 ? 'under' : '');
  var st = r > 1.1 ? '超预算 ' + ((r - 1) * 100).toFixed(0) + '%，该压一压'
         : r < 0.85 ? '还差 ' + (budget - n) + ' 字，可以再补一点'
         : '正好在预算区间内';
  $('#st').textContent = st;
}}
function kv(k, v){{ return '<div class="kv"><span>' + k + '</span><span>' + v +
  '</span></div>'; }}
window.highlight = function(p){{
  $$('.item').forEach(function(e){{ e.classList.toggle('on', +e.dataset.page === p.page); }});
  $$('#tl div').forEach(function(e){{ e.classList.toggle('on', +e.dataset.page === p.page); }});
  var it = $('.item.on'); if(it && it.scrollIntoView) it.scrollIntoView({{block:'nearest'}});
}};
ta.addEventListener('input', function(){{
  dirty = true; ta.style.borderColor = '#fbbf24'; gauge(byPage[cur]); }});
$$('.item').forEach(function(e){{ e.onclick = function(){{ goto(e.dataset.page); }}; }});
$$('#tl div').forEach(function(e){{ e.onclick = function(){{ goto(e.dataset.page); }}; }});
goto(cur);
</script></body></html>"""


# ================================================================ D 故事板

D_CSS = """
*{box-sizing:border-box}
body{margin:0;background:#fff;color:#18181b;
  font:14px/1.65 "Microsoft YaHei","PingFang SC","Segoe UI",system-ui,sans-serif}
.top{display:flex;align-items:baseline;gap:14px;padding:20px 34px 8px}
.logo{font-weight:800;font-size:19px;letter-spacing:-.3px}
.crumb{color:#a1a1aa;font-size:13px}
.sp{flex:1}
.meta{color:#a1a1aa;font-size:12.5px}
.meta b{color:#18181b}
.stage{display:grid;grid-template-columns:minmax(0,1.35fr) minmax(0,1fr);gap:34px;
  padding:12px 34px 20px;align-items:start}
.slidebox{background:#fafafa;border:1px solid #f0f0f2;border-radius:14px;padding:14px;
  display:flex;align-items:center;justify-content:center;min-height:340px}
.slidebox img{max-width:100%;max-height:440px;border-radius:8px;display:block;
  box-shadow:0 10px 30px -12px rgba(0,0,0,.25)}
.side{min-width:0}
.side .sec{display:inline-flex;align-items:center;gap:7px;font-size:12.5px;color:#71717a;
  background:#f4f4f5;border-radius:999px;padding:4px 12px}
.side h2{margin:12px 0 4px;font-size:16px}
.side .time{color:#a1a1aa;font-size:13px}
.txt{margin-top:14px;white-space:pre-wrap;font-size:14.5px;line-height:2;
  max-height:330px;overflow:auto;color:#27272a}
.pause{color:#a16207;background:#fef9c3;border-radius:3px;padding:0 2px}
.foot{display:flex;gap:8px;margin-top:16px}
.foot button{border:1px solid #e4e4e7;background:#fff;border-radius:8px;padding:6px 14px;
  cursor:pointer;font:inherit;font-size:13px}
.foot button:hover{background:#fafafa}
.foot button.p{background:#18181b;border-color:#18181b;color:#fff}
/* 胶片 */
.film{margin:0 34px 40px}
.film .head{display:flex;align-items:baseline;gap:10px;margin-bottom:10px}
.film .head h3{margin:0;font-size:14px}
.film .head span{color:#a1a1aa;font-size:12.5px}
.reel{overflow-x:auto;padding-bottom:10px}
.reelInner{display:flex;gap:0;align-items:flex-start;min-width:min-content}
.grp{flex:0 0 auto;padding:0 10px 0 0}
.grp .gt{display:flex;align-items:baseline;gap:6px;padding:0 4px 6px;font-size:12px;
  color:#71717a;white-space:nowrap}
.grp .gt b{color:#18181b;font-size:12.5px}
.grp .gt .bar{height:3px;border-radius:2px;background:#e4e4e7;width:100%;
  margin-top:4px;overflow:hidden}
.grp .gt .bar i{display:block;height:100%;background:#18181b}
.grp .cells{display:flex;gap:5px}
.cell{width:104px;flex:0 0 auto;cursor:pointer;border-radius:8px;overflow:hidden;
  border:2px solid transparent;background:#fafafa}
.cell:hover{border-color:#d4d4d8}
.cell.on{border-color:#18181b}
.cell img{width:100%;height:70px;object-fit:cover;display:block;background:#f4f4f5}
.cell .cap{padding:4px 6px;font-size:11px;color:#71717a;display:flex;
  justify-content:space-between;gap:4px}
.cell.on .cap{color:#18181b;font-weight:600}
.cell .cap .o{color:#dc2626}
.cell .cap .u{color:#d97706}
"""


def variant_d(data: dict) -> str:
    pages, sections = data["pages"], data["sections"]
    pacing = data["pacing"]
    by_sec: dict[str, list] = {}
    for p in pages:
        by_sec.setdefault(p["section"], []).append(p)

    groups = []
    for s in sections:
        items = by_sec.get(s["section"], [])
        if not items:
            continue
        pct = min(100, s["seconds"] / (s["target_minutes"] * 60) * 100) if s["target_minutes"] else 0
        cls = "bad" if s["over"] else ("warn" if s["under"] else "ok")
        cells = []
        for p in items:
            mark = ('<span class="o">超</span>' if p["over"]
                    else ('<span class="u">欠</span>' if p["under"] else ""))
            cells.append(
                f'<div class="cell" data-page="{p["page"]}">'
                f'<img src="{p["thumb"]}" alt="">'
                f'<div class="cap"><span>{p["page"]}</span>'
                f'<span>{p["time"]} {mark}</span></div></div>')
        groups.append(
            f'<div class="grp"><div class="gt"><div>'
            f'<b>{s["section"]}</b> {len(items)} 页 · {s["time"]} / '
            f'{s["target_minutes"]:.0f}分'
            f'<div class="bar"><i style="width:{pct:.0f}%;background:'
            f'{"#dc2626" if cls == "bad" else ("#d97706" if cls == "warn" else "#18181b")}">'
            f'</i></div></div></div>'
            f'<div class="cells">{"".join(cells)}</div></div>')

    return f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>样例D · 故事板</title><style>{D_CSS}</style></head><body>
<div class="top">
  <div class="logo">Lectio</div>
  <div class="crumb">{data['chapter']}</div>
  <div class="sp"></div>
  <div class="meta">{len(pages)} 页 · <b>{pacing.get('total_chars', 0)}</b> 字 ·
    <b>{pacing.get('total_time', '')}</b> · 目标
    <b>{pacing.get('chapter_minutes', 90):.0f}</b> 分钟</div>
</div>
<div class="stage">
  <div class="slidebox"><img id="slide" alt=""></div>
  <div class="side">
    <div class="sec"><span id="sec"></span></div>
    <h2 id="h"></h2>
    <div class="time" id="time"></div>
    <div class="txt" id="pane"></div>
    <div id="insp" style="margin-top:12px;font-size:12.5px;color:#71717a"></div>
    <div class="foot">
      <button id="prev">← 上一页</button>
      <button id="next">下一页 →</button>
      <button class="p">重跑本页</button>
    </div>
  </div>
</div>
<div class="film">
  <div class="head"><h3>整章胶片</h3>
    <span>按小节分组，每格宽度一样但标注了时长；点一下跳过去</span></div>
  <div class="reel"><div class="reelInner">{''.join(groups)}</div></div>
</div>
<script id="APP_DATA" type="application/json">{json.dumps(data, ensure_ascii=False)}</script>
<script>{CORE_JS}
window.renderSlide = function(p){{
  var img = $('#slide'); if(p.thumb) img.src = p.thumb; }};
window.renderPane = function(p){{
  $('#pane').innerHTML = withPause(p.script) || '（没有讲稿）';
  $('#sec').textContent = p.section;
  $('#h').textContent = '第 ' + p.page + ' 页';
  $('#time').textContent = p.time + '　' + p.chars + ' 字（预算 ' + p.budget + ' 字）';
  var tags = [];
  if(p.over) tags.push('超预算');
  if(p.under) tags.push('讲不满');
  if(p.compressed) tags.push('压缩过');
  if(p.expanded) tags.push('补足过');
  $('#insp').textContent = (tags.length ? tags.join(' · ') + '　|　' : '') +
    '音频 ' + (p.audio_seconds ? p.audio_seconds.toFixed(0) + ' 秒' : '—') +
    '　字幕 ' + p.cues + ' 条' +
    (p.used_vision ? '　调用过视觉模型' : '');
}};
window.highlight = function(p){{
  $$('.cell').forEach(function(e){{
    var on = +e.dataset.page === p.page;
    e.classList.toggle('on', on);
    if(on && e.scrollIntoView) e.scrollIntoView({{block:'nearest',inline:'center'}});
  }});
}};
$$('.cell').forEach(function(e){{ e.onclick = function(){{ goto(e.dataset.page); }}; }});
$('#prev').onclick = function(){{ step(-1); }};
$('#next').onclick = function(){{ step(1); }};
goto(cur);
</script></body></html>"""


# ================================================================ 总览页

INDEX_CSS = """
*{box-sizing:border-box}
body{margin:0;background:#f7f8fa;color:#111827;
  font:14px/1.7 "Microsoft YaHei","PingFang SC","Segoe UI",system-ui,sans-serif}
.wrap{max-width:1180px;margin:0 auto;padding:36px 28px 70px}
h1{font-size:24px;margin:0 0 6px;letter-spacing:-.4px}
.lead{color:#6b7280;margin-bottom:8px}
.meta{color:#9ca3af;font-size:12.5px;margin-bottom:26px}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(255px,1fr));gap:18px}
a.card{display:block;background:#fff;border:1px solid #e8ecf3;border-radius:14px;
  padding:18px;text-decoration:none;color:inherit;transition:.15s}
a.card:hover{border-color:#c7d2fe;box-shadow:0 10px 30px -14px rgba(79,70,229,.35);
  transform:translateY(-2px)}
.card .tag{display:inline-block;font-size:11.5px;font-weight:700;padding:2px 9px;
  border-radius:6px;background:#eef2ff;color:#4f46e5;margin-bottom:10px}
.card h3{margin:0 0 6px;font-size:16px}
.card p{margin:0;color:#6b7280;font-size:13px}
.card ul{margin:10px 0 0;padding-left:18px;color:#6b7280;font-size:12.5px}
.card li{margin:2px 0}
.wire{height:104px;border-radius:9px;background:#f3f4f6;margin:12px 0 0;
  display:flex;gap:5px;padding:7px;overflow:hidden}
.wire div{border-radius:4px}
.note{margin-top:26px;background:#fff;border:1px solid #e8ecf3;border-radius:14px;padding:18px 22px}
.note h3{margin:0 0 8px;font-size:15px}
.note p{margin:6px 0;color:#4b5563;font-size:13.5px}
kbd{background:#f3f4f6;border:1px solid #e5e7eb;border-bottom-width:2px;border-radius:4px;
  padding:0 5px;font-size:12px;font-family:inherit}
"""

WIRES = {
    "a": '<div style="flex:2;background:#1f242c"></div>'
         '<div style="flex:.6;background:#2a3038"></div>',
    "b": '<div style="flex:1;display:flex;flex-direction:column;gap:5px">'
         '<div style="flex:1;background:#dbeafe"></div>'
         '<div style="flex:2;background:#eff6ff"></div></div>'
         '<div style="flex:1;display:flex;flex-direction:column;gap:5px">'
         '<div style="flex:1;background:#fef3c7"></div>'
         '<div style="flex:1;background:#dcfce7"></div>'
         '<div style="flex:2;background:#f1f5f9"></div></div>',
    "c": '<div style="flex:.7;background:#f1f5f9"></div>'
         '<div style="flex:2;background:#fff;border:1px solid #e5e7eb"></div>'
         '<div style="flex:.9;background:#f8fafc"></div>',
    "d": '<div style="flex:1;display:flex;flex-direction:column;gap:5px">'
         '<div style="flex:3;background:#fafafa;border:1px solid #eee"></div>'
         '<div style="flex:1;background:#f4f4f5"></div></div>'
         '<div style="flex:1;background:#fafafa;border:1px solid #eee"></div>',
}


def render_index(data: dict) -> str:
    cards = [
        ("a", "A · 深色演播室", "幻灯片是绝对主角，适合一页页审片",
         ["深色界面，看久了眼睛不累", "右侧常驻本页指标 + 整章进度点阵",
          "左上讲稿抽屉，键盘 ← → 翻页"]),
        ("b", "B · 数据仪表盘", "一眼看全局和问题，适合生成完先体检",
         ["4 张统计卡：页数 / 字数 / 时长 / 成片",
          "各小节「实际 vs 目标」横条，超标自动变红",
          "右侧列出需要留意的问题（超预算页、讲不满的节）"]),
        ("c", "C · 讲稿编辑器", "密集三栏，适合老师逐页改讲稿",
         ["左：页面大纲（按小节分组，带状态点）",
          "中：可直接编辑的讲稿，下面实时显示字数 / 预算进度",
          "工具条：「只重跑本页」「压缩到预算」「补足到预算」"]),
        ("d", "D · 故事板", "横向胶片，看节奏——哪一节多少页、每页多长",
         ["大图 + 讲稿在左，右侧是本页信息",
          "底部按小节分组的胶片条，每节带时长进度",
          "点胶片格子直接跳页"]),
    ]
    html_cards = []
    for key, name, desc, bullets in cards:
        lis = "".join(f"<li>{b}</li>" for b in bullets)
        html_cards.append(
            f'<a class="card" href="{key}.html">'
            f'<span class="tag">样例 {key.upper()}</span>'
            f'<h3>{name}</h3><p>{desc}</p>'
            f'<div class="wire">{WIRES[key]}</div>'
            f'<ul>{lis}</ul></a>')
    return f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Lectio · 界面样例</title><style>{INDEX_CSS}</style></head><body>
<div class="wrap">
  <h1>界面样例 · 四个方向</h1>
  <div class="lead">四种不是为了换配色，而是四种不同的信息组织方式。点开看看，告诉我哪个方向对。</div>
  <div class="meta">数据都是真实产物：{data['chapter']}，
    {len(data['pages'])} 页 · {data['pacing'].get('total_chars', 0)} 字 ·
    {data['pacing'].get('total_time', '')} · 成片 {data['video'].get('size_mb', 0)} MB</div>
  <div class="grid">{''.join(html_cards)}</div>
  <div class="note">
    <h3>看的时候可以留意</h3>
    <p>1. <b>信息够不够</b>——每页该看到哪些数？（字数/预算、预计时长、实际音频、字幕条数、
      是否调用过视觉模型、停顿标记数）</p>
    <p>2. <b>主操作是哪个</b>——「一键生成」一个大按钮，还是拆成每一环都能单独重跑？</p>
    <p>3. <b>要不要能编辑</b>——老师改讲稿是这个产品的核心价值，编辑框要多大、放在哪？</p>
    <p>4. <b>问题怎么暴露</b>——超预算、讲不满、调用过视觉模型的页，是列出来还是画在时间轴上？</p>
    <p style="color:#9ca3af">（四个样例都是静态原型，除了翻页/切换没有真实功能；
      但数据、时长、字数全是真的。键盘 <kbd>←</kbd> <kbd>→</kbd> 可翻页。）</p>
  </div>
</div></body></html>"""


# ================================================================ 主流程

def main() -> int:
    ap = argparse.ArgumentParser(description="生成 4 个界面样例供挑选")
    ap.add_argument("--chapter", default=str(DEFAULT_CHAPTER))
    ap.add_argument("--out", default=str(OUT_DIR))
    args = ap.parse_args()

    chapter = Path(args.chapter)
    if not (chapter / "pacing.json").exists():
        print(f"这个目录里没有 pacing.json：{chapter}", file=sys.stderr)
        return 2

    print(f"读取产物：{chapter}")
    data = collect(chapter)
    print(f"  {len(data['pages'])} 页 / {len(data['sections'])} 小节 / "
          f"缩略图 {sum(1 for p in data['pages'] if p['thumb'])} 张")

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    files = {
        "index.html": render_index(data),
        "a.html": variant_a(data),
        "b.html": variant_b(data),
        "c.html": variant_c(data),
        "d.html": variant_d(data),
    }
    for name, html in files.items():
        path = out_dir / name
        path.write_text(html, encoding="utf-8")
        print(f"  {name:<12} {path.stat().st_size / 1048576:.2f} MB")
    print(f"\n先打开：{out_dir / 'index.html'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

