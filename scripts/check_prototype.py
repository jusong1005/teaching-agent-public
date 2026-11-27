# -*- coding: utf-8 -*-
"""检查生成的 HTML：JS 语法、标签闭合、占位符残留。

原型是给老师看的，打不开就白做了。所以生成后必须验一遍。
"""
import json
import re
import subprocess
import sys
import tempfile
from html.parser import HTMLParser
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")

DIR = Path(__file__).resolve().parents[1] / "frontend" / "prototype"

VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link",
        "meta", "param", "source", "track", "wbr"}


class Checker(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stack: list[str] = []
        self.errors: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag not in VOID:
            self.stack.append(tag)

    def handle_endtag(self, tag):
        if tag in VOID:
            return
        if not self.stack:
            self.errors.append(f"多余的 </{tag}>")
            return
        if self.stack[-1] == tag:
            self.stack.pop()
        elif tag in self.stack:
            while self.stack and self.stack[-1] != tag:
                self.errors.append(f"<{self.stack.pop()}> 没闭合")
            if self.stack:
                self.stack.pop()
        else:
            self.errors.append(f"孤立的 </{tag}>")


def node_check(js: str, label: str) -> bool:
    try:
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False,
                                         encoding="utf-8") as f:
            f.write(js)
            path = f.name
    except OSError:
        return True
    r = subprocess.run(["node", "--check", path], capture_output=True,
                       text=True, encoding="utf-8", errors="replace")
    Path(path).unlink(missing_ok=True)
    if r.returncode != 0:
        print(f"  ❌ {label} JS 语法错误：\n{(r.stderr or '')[:600]}")
        return False
    return True


def dom_refs(html: str) -> tuple[set[str], set[str]]:
    """JS 里引用到的 id 和 class。"""
    js = "".join(re.findall(r"<script>(.*?)</script>", html, re.S))
    ids = set(re.findall(r"""\$\(['"]#([\w-]+)['"]\)""", js))
    ids |= set(re.findall(r"""getElementById\(['"]([\w-]+)['"]\)""", js))
    ids |= set(re.findall(r"""querySelector\(['"]#([\w-]+)['"]\)""", js))
    classes = set(re.findall(r"""\$\$\(['"]\.([\w-]+)['"]\)""", js))
    classes |= set(re.findall(r"""querySelectorAll\(['"]\.([\w-]+)['"]\)""", js))
    return ids, classes


def check_dom(text: str) -> list[str]:
    """JS 引用的 id/class 必须在 HTML 里存在 —— 拼错一个 id，页面就是死的。"""
    ids, classes = dom_refs(text)
    out = []
    have_ids = set(re.findall(r"""\bid=["']([\w-]+)["']""", text))
    for i in sorted(ids - have_ids):
        out.append(f"JS 用了 #{i}，HTML 里没有这个 id")

    # class 可能写在 class="a b c" 里，用词边界扫
    for c in sorted(classes):
        if not re.search(rf"""class=["'][^"']*\b{re.escape(c)}\b""", text):
            out.append(f"JS 用了 .{c}，HTML 里没有这个 class")
    return out


def main() -> int:
    files = sorted(DIR.glob("*.html"))
    if not files:
        print("没有找到 HTML", file=sys.stderr)
        return 2

    has_node = subprocess.run(["node", "--version"], capture_output=True,
                              text=True).returncode == 0
    print(f"检查 {len(files)} 个文件（node {'可用' if has_node else '不可用，跳过 JS 语法检查'}）\n")

    bad = 0
    for f in files:
        text = f.read_text(encoding="utf-8")
        problems = []

        # 1) 占位符残留
        for token in ("__CSS__", "/*__DATA__*/", "<!--PIPELINE-->", "<!--CARDS-->",
                      "<!--SEGS-->", "<!--NAV-->", "<!--TREE-->", "<!--LEGEND-->",
                      "<!--STATS-->", "<!--CHAPTER-->"):
            if token in text:
                problems.append(f"占位符没替换：{token}")

        # 2) 标签闭合
        c = Checker()
        c.feed(text)
        problems.extend(c.errors[:5])
        if c.stack:
            problems.append(f"未闭合：{c.stack[:5]}")

        # 3) 内嵌 JSON 能解析（只有用得到它的页面才要求）
        m = re.search(r'<script id="APP_DATA"[^>]*>(.*?)</script>', text, re.S)
        if m:
            try:
                data = json.loads(m.group(1))
                if not data.get("pages"):
                    problems.append("APP_DATA 里没有 pages")
            except Exception as e:
                problems.append(f"APP_DATA 不是合法 JSON：{e}")
        elif "getElementById('APP_DATA')" in text:
            problems.append("缺少 APP_DATA")

        # 4) JS 里引用的 id / class 是否存在
        problems.extend(check_dom(text)[:8])

        # 5) JS 语法
        if has_node:
            for i, js in enumerate(re.findall(r"<script>(.*?)</script>", text, re.S), 1):
                if not node_check(js, f"{f.name} 第{i}段"):
                    problems.append("JS 语法错误")

        size = f.stat().st_size / 1048576
        if problems:
            bad += 1
            print(f"❌ {f.name}（{size:.2f} MB）")
            for p in problems:
                print(f"     · {p}")
        else:
            print(f"✅ {f.name}（{size:.2f} MB）")

    print(f"\n{'全部通过' if not bad else f'{bad} 个文件有问题'}")
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
