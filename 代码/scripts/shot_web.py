# -*- coding: utf-8 -*-
"""给真实网页截图（用 Chrome 无头模式，不需要任何驱动）。

用途：收集界面参考。看到好看的页面，截下来对着改自己的。

用法：
    cd 代码
    python scripts/shot_web.py                     # 截内置的参考清单
    python scripts/shot_web.py --url https://x.com --name 试试
    python scripts/shot_web.py --list              # 只看清单不截图
"""

from __future__ import annotations

import argparse
import subprocess
import sys
import time
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

BROWSERS = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
]

#: 普通 Chrome 的 UA。无头模式默认 UA 里带 "HeadlessChrome"，
#: 有些站点会据此拦掉（返回验证页），所以伪装一下。
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")

#: 参考清单：挑的是「和我们的产品形态像」的产品官网
#: （密集数据面板 / 文档编辑 / 视频讲稿 / AI 生成课件）
REFERENCES = [
    ("linear", "https://linear.app/", "深色、克制、列表+详情，数据密集但不乱"),
    ("descript", "https://www.descript.com/", "★ 最像我们：按文稿编辑音频视频"),
    ("gamma", "https://gamma.app/", "★ AI 生成演示文稿"),
    ("notion", "https://www.notion.com/", "文档编辑器，块结构"),
    ("vercel", "https://vercel.com/", "现代 SaaS 仪表盘观感"),
    ("raycast", "https://www.raycast.com/", "深色 + 大留白，字号层级清楚"),
    ("synthesia", "https://www.synthesia.io/", "★ AI 视频：脚本 → 成片"),
    ("stripe", "https://stripe.com/", "渐变与信息密度的经典"),
    ("feishu", "https://www.feishu.cn/", "国内协同办公，中文排版参考"),
    ("yuque", "https://www.yuque.com/", "国内文档工具，编辑体验参考"),
    ("capcut", "https://www.capcut.cn/", "视频编辑器，时间轴交互参考"),
]


def find_browser() -> str | None:
    for p in BROWSERS:
        if Path(p).exists():
            return p
    return None


def shoot(browser: str, url: str, out: Path, width: int, height: int,
          wait_ms: int, full_page: bool) -> tuple[bool, str]:
    out.parent.mkdir(parents=True, exist_ok=True)
    if out.exists():
        out.unlink()
    cmd = [
        browser, "--headless=new", "--disable-gpu", "--hide-scrollbars",
        "--no-first-run", "--no-default-browser-check",
        "--disable-features=Translate,OptimizationHints,MediaRouter",
        "--lang=zh-CN", f"--user-agent={UA}",
        f"--window-size={width},{height}",
        f"--virtual-time-budget={wait_ms}",
        f"--screenshot={out}",
    ]
    if full_page:
        cmd.append("--screenshot-full-page")
    cmd.append(url)
    r = subprocess.run(cmd, capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=120)
    if out.exists() and out.stat().st_size > 5000:
        return True, ""
    return False, (r.stderr or r.stdout or "没有产出图片")[-200:].replace("\n", " ")


def main() -> int:
    ap = argparse.ArgumentParser(description="给真实网页截图，收集界面参考")
    ap.add_argument("--url", action="append", default=[], help="要截的网址，可重复")
    ap.add_argument("--name", default="", help="配合 --url，输出文件名")
    ap.add_argument("--width", type=int, default=1600)
    ap.add_argument("--height", type=int, default=1000)
    ap.add_argument("--wait", type=int, default=9000, help="等页面渲染的毫秒数")
    ap.add_argument("--out", default="", help="输出目录")
    ap.add_argument("--list", action="store_true", help="只列出内置清单")
    ap.add_argument("--full", action="store_true", help="整页截图（很长）")
    args = ap.parse_args()

    if args.list:
        for name, url, why in REFERENCES:
            print(f"  {name:<11} {url:<34} {why}")
        return 0

    browser = find_browser()
    if not browser:
        print("没找到 Chrome 或 Edge。", file=sys.stderr)
        return 2
    print(f"浏览器：{Path(browser).name}")

    out_dir = Path(args.out) if args.out else \
        Path(__file__).resolve().parent.parent.parent / "docs" / "参考截图"

    if args.url:
        jobs = [(args.name or f"shot{len(args.url)}", u, "") for u in args.url]
    else:
        jobs = REFERENCES

    ok = 0
    for name, url, why in jobs:
        t0 = time.time()
        out = out_dir / f"{name}.png"
        good, err = shoot(browser, url, out, args.width, args.height,
                          args.wait, args.full)
        dt = time.time() - t0
        if good:
            print(f"  ✅ {name:<11} {out.stat().st_size / 1024:>5.0f} KB  "
                  f"{dt:>4.1f}s  {url}")
            ok += 1
        else:
            print(f"  ❌ {name:<11} 失败（{dt:.1f}s）{err[:90]}")

    print(f"\n{ok}/{len(jobs)} 张成功 → {out_dir}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
