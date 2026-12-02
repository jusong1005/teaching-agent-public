#!/usr/bin/env bash
# Lectio：macOS 本机一键打包脚本（在 Mac 终端执行：cd desktop && bash build.sh）
# 1. build_backend.py：建专用虚拟环境，PyInstaller 打出内置 Python + FFmpeg 的 lectio-backend
# 2. tauri build --bundles app：编译前端与 macOS 原生壳（Lectio.app + 可选自动更新签名包）
# 3. build_macos_installer.py：同时生成「双击直接安装」的 .pkg 与「左拖右引导界面」的 .dmg
# 产物目录：desktop/dist-macos/
set -euo pipefail

export PATH="$HOME/.cargo/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"
cd "$(dirname "$0")"

if ! command -v cargo >/dev/null 2>&1; then
  echo "[x] 找不到 cargo：请先安装 Rust（curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh）"
  exit 1
fi
if ! command -v node >/dev/null 2>&1; then
  echo "[x] 找不到 node：请先安装 Node.js 20+（brew install node）"
  exit 1
fi

PY="${LECTIO_BUILD_PYTHON:-}"
if [ -z "$PY" ]; then
  if command -v python3.12 >/dev/null 2>&1; then
    PY="python3.12"
  elif command -v python3 >/dev/null 2>&1; then
    PY="python3"
  else
    echo "[x] 找不到 python3：请先安装 Python 3.11+（推荐 brew install python@3.12）"
    exit 1
  fi
fi

MACHINE="$(uname -m)"
if [ "$MACHINE" = "arm64" ] || [ "$MACHINE" = "aarch64" ]; then
  RUST_TARGET="${LECTIO_RUST_TARGET:-aarch64-apple-darwin}"
  ARCH_LABEL="aarch64"
  PLATFORM_KEY="darwin-aarch64"
else
  RUST_TARGET="${LECTIO_RUST_TARGET:-x86_64-apple-darwin}"
  ARCH_LABEL="x64"
  PLATFORM_KEY="darwin-x86_64"
fi

if [ ! -x "node_modules/.bin/tauri" ]; then
  echo "首次运行：安装桌面壳依赖..."
  npm install
fi
if [ ! -x "../frontend/node_modules/.bin/vite" ]; then
  echo "首次运行：安装前端依赖..."
  (cd ../frontend && npm install)
fi

if [ -z "${TAURI_SIGNING_PRIVATE_KEY:-}" ] && [ -f "$HOME/.tauri/lectio-updater.key" ]; then
  export TAURI_SIGNING_PRIVATE_KEY="$HOME/.tauri/lectio-updater.key"
  export TAURI_SIGNING_PRIVATE_KEY_PASSWORD="${TAURI_SIGNING_PRIVATE_KEY_PASSWORD:-}"
fi

"$PY" sign.py config

echo "[1/3] 打包内置 Python 本机服务（$PY）..."
"$PY" build_backend.py

echo "[2/3] 编译前端与 macOS 桌面壳（$RUST_TARGET）..."
if [ -f ".build/sign.conf.json" ]; then
  npx tauri build --bundles app --target "$RUST_TARGET" --config src-tauri/tauri.release.conf.json --config .build/sign.conf.json
else
  npx tauri build --bundles app --target "$RUST_TARGET" --config src-tauri/tauri.release.conf.json
fi

echo "[3/3] 生成 macOS 安装包（.pkg 向导安装包 + .dmg 引导映像）..."
"$PY" build_macos_installer.py \
  --target "$RUST_TARGET" \
  --arch "$ARCH_LABEL" \
  --platform-key "$PLATFORM_KEY" \
  --out-dir dist-macos

echo ""
echo "打包完成，安装包位于：$(pwd)/dist-macos/"
if [ -z "${LECTIO_BUILD_QUIET:-}" ] && command -v open >/dev/null 2>&1; then
  open dist-macos
fi
