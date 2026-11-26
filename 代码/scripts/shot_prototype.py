# -*- coding: utf-8 -*-
"""把原型页面截成图（用系统自带的 Edge 无头模式，不需要装浏览器驱动）。

用途：给老师快速过一眼四个样例，不用一个个打开文件。

用法：
    cd 代码
    python scripts/shot_prototype.py            # 截 index 和 a~d
    python scripts/shot_prototype.py --only a   # 只截 a
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

DIR = Path(__file__).resolve().parent.parent / "frontend" / "prototype"
SHOT_DIR = DIR / "screenshots"

try:                                     # Windows 控制台默认 GBK，打不出 ✅
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

EDGE_CANDIDATES = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
]
CHROME_CANDIDATES = [
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
]


def find_browser() -> str | None:
    """优先 Chrome，没装才退到 Edge。"""
    for p in EDGE_CANDIDATES + CHROME_CANDIDATES:
        if Path(p).exists():
            return p
    return None


def shoot(browser: str, html: Path, out: Path, width: int, height: int,
          wait_ms: int) -> bool:
    out.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        browser, "--headless=new", "--disable-gpu", "--hide-scrollbars",
        f"--window-size={width},{height}",
        f"--virtual-time-budget={wait_ms}",
        f"--screenshot={out}",
        html.resolve().as_uri(),
    ]
    r = subprocess.run(cmd, capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    ok = out.exists() and out.stat().st_size > 0
    if not ok:
        print(f"  ❌ {html.name}: {(r.stderr or '')[-200:]}")
    return ok


def main() -> int:
    ap = argparse.ArgumentParser(description="原型页面截图")
    ap.add_argument("--only", default="", help="只截某个，如 a / b / index")
    ap.add_argument("--width", type=int, default=1600)
    ap.add_argument("--height", type=int, default=1000)
    ap.add_argument("--wait", type=int, default=4000, help="等 JS 渲染的毫秒数")
    ap.add_argument("--out", default=str(SHOT_DIR))
    args = ap.parse_args()

    browser = find_browser()
    if not browser:
        print("没找到 Edge 或 Chrome，截不了图。", file=sys.stderr)
        return 2
    print(f"浏览器：{Path(browser).name}")

    names = ["index", "a", "b", "c", "d"]
    if args.only:
        names = [n for n in names if n == args.only]
    out_dir = Path(args.out)
    ok = 0
    for name in names:
        html = DIR / f"{name}.html"
        if not html.exists():
            print(f"  跳过 {name}（文件不存在）")
            continue
        out = out_dir / f"{name}.png"
        if shoot(browser, html, out, args.width, args.height, args.wait):
            print(f"  ✅ {name}.png  {out.stat().st_size / 1024:.0f} KB")
            ok += 1
    print(f"\n截图目录：{out_dir}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
