"""一条命令跑完全部检查，本机与 CI 用的是同一条。

    cd 代码
    python scripts/check.py              # 全跑
    python scripts/check.py --skip-frontend   # 只跑密钥扫描 + 后端测试

依次是：
  1. 密钥扫描     已入库的文件里不许出现形似真实 API Key 的串
  2. 后端测试     unittest（不联网、不花 token）
  3. 前端构建     pnpm build = vue-tsc 类型检查 + vite build

为什么需要它：2026-11-08 的提交里，`TaskCenterView.vue` 调了一个不存在的函数，
`pnpm build` 当场失败，但没有任何东西在提交前跑过构建。后端测试全绿也拦不住这种事。

只用标准库，任何一步失败都以非零退出码结束。
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

CODE_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = CODE_DIR.parent

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    except Exception:
        pass

# ---------------------------------------------------------------- 密钥扫描

#: 形似真实密钥的串。宁可误报后加白名单，也不要漏。
SECRET_PATTERNS = {
    "OpenAI 兼容 Key（sk-…）": re.compile(r"\bsk-[A-Za-z0-9_-]{24,}"),
    "私钥块": re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"),
    "GitHub token": re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}"),
}

#: 明确是示例的串（文档里演示"假 Key 也报连接正常"用的）。新增白名单要写清来由。
SECRET_ALLOWLIST = {
    "sk-1234567890abcdef1234567890abcdef",  # docs/验收报告：故意填的假 Key
}

TEXT_SUFFIXES = {
    ".py", ".ts", ".vue", ".mjs", ".js", ".json", ".md", ".toml", ".txt",
    ".yml", ".yaml", ".html", ".css", ".ps1", ".sh", ".env", ".cfg", ".ini",
}


def tracked_files() -> list[Path]:
    out = subprocess.run(
        ["git", "-c", "core.quotepath=false", "ls-files", "-z"],
        cwd=REPO_ROOT, capture_output=True, check=True,
    ).stdout.decode("utf-8", "replace")
    return [REPO_ROOT / name for name in out.split("\0") if name]


def scan_secrets() -> list[str]:
    hits: list[str] = []
    for path in tracked_files():
        if path.suffix.lower() not in TEXT_SUFFIXES or path.name == "pnpm-lock.yaml":
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        for lineno, line in enumerate(text.splitlines(), start=1):
            for label, pattern in SECRET_PATTERNS.items():
                for match in pattern.finditer(line):
                    if match.group(0) in SECRET_ALLOWLIST:
                        continue
                    # 报位置与类型，**不回显密钥本身**
                    hits.append(f"{path.relative_to(REPO_ROOT)}:{lineno}  {label}")
    return hits


# ---------------------------------------------------------------- 各步骤

def step_secrets() -> bool:
    hits = scan_secrets()
    for hit in hits:
        print(f"  ! {hit}")
    if hits:
        print("  发现疑似密钥。确认是示例就加进 SECRET_ALLOWLIST 并写明来由；是真的就立刻作废那把 Key。")
    return not hits


def step_backend() -> bool:
    # 子进程强制 UTF-8：Windows 控制台默认 GBK，测试里打印的中文重试提示会变乱码
    env = {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
    return subprocess.run(
        [sys.executable, "-m", "unittest", "discover", "-s", "backend/tests", "-t", "backend/tests"],
        cwd=CODE_DIR, env=env,
    ).returncode == 0


def step_frontend() -> bool:
    pnpm = shutil.which("pnpm")
    if not pnpm:
        print("  ! 没找到 pnpm（npm i -g pnpm）。要跳过前端请加 --skip-frontend。")
        return False
    frontend = CODE_DIR / "frontend"
    if not (frontend / "node_modules").is_dir():
        if subprocess.run([pnpm, "install", "--frozen-lockfile"], cwd=frontend).returncode != 0:
            return False
    return subprocess.run([pnpm, "build"], cwd=frontend).returncode == 0


def main() -> int:
    parser = argparse.ArgumentParser(description="跑全部检查（本机与 CI 同一条）")
    parser.add_argument("--skip-frontend", action="store_true", help="不跑前端类型检查与构建")
    args = parser.parse_args()

    steps = [("密钥扫描", step_secrets), ("后端测试", step_backend)]
    if not args.skip_frontend:
        steps.append(("前端构建", step_frontend))

    results: list[tuple[str, bool, float]] = []
    for name, run in steps:
        print(f"\n=== {name} ===", flush=True)
        t0 = time.time()
        ok = run()
        results.append((name, ok, time.time() - t0))

    print("\n=== 汇总 ===")
    for name, ok, seconds in results:
        print(f"  {'通过' if ok else '失败'}  {name}（{seconds:.1f}s）")
    return 0 if all(ok for _, ok, _ in results) else 1


if __name__ == "__main__":
    sys.exit(main())
