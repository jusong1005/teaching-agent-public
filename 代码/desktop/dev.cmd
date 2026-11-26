@echo off
rem Lectio 桌面壳：开发态启动（双击或在终端里运行都行）
rem - 刚装完 Rust 的旧终端 PATH 里没有 cargo：这里补上
rem - 不依赖 pnpm：用 npm 跑（node_modules 已在就直接用）
chcp 65001 >nul
set "PATH=%USERPROFILE%\.cargo\bin;%PATH%"
cd /d "%~dp0"
where cargo >nul 2>nul || (echo [x] 找不到 cargo：请先安装 Rust：winget install --id Rustlang.Rustup -e & pause & exit /b 1)
where node >nul 2>nul || (echo [x] 找不到 node：请先安装 Node.js & pause & exit /b 1)
if not exist "node_modules\.bin\tauri.cmd" (
  echo 首次运行：安装桌面壳依赖...
  call npm install || (pause & exit /b 1)
)
if not exist "..\frontend\node_modules\.bin\vite.cmd" (
  echo 首次运行：安装前端依赖...
  pushd ..\frontend
  call npm install || (popd & pause & exit /b 1)
  popd
)
call npm run dev
if errorlevel 1 pause
