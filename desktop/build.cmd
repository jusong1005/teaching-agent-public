@echo off
rem Lectio：出安装包（双击或在终端里运行都行）
rem 1. 打本机服务：build_backend.py 建专用虚拟环境，PyInstaller 出目录版 exe（带 ffmpeg）
rem 2. tauri build：编译前端和桌面壳，把本机服务作为资源一起打进 NSIS 安装包
rem 产物：src-tauri\target\release\bundle\nsis\Lectio_<版本>_x64-setup.exe
chcp 65001 >nul
set "PATH=%USERPROFILE%\.cargo\bin;%PATH%"
cd /d "%~dp0"
where cargo >nul 2>nul || (echo [x] 找不到 cargo：请先安装 Rust：winget install --id Rustlang.Rustup -e & pause & exit /b 1)
where node >nul 2>nul || (echo [x] 找不到 node：请先安装 Node.js & pause & exit /b 1)

rem 打包用的 Python：优先 3.12（后端测试用的就是它），没有就用 PATH 里的 python；
rem 也可以用环境变量 LECTIO_BUILD_PYTHON 指定
set "PY=python"
where py >nul 2>nul && py -3.12 -c "" >nul 2>nul && set "PY=py -3.12"
if defined LECTIO_BUILD_PYTHON set "PY=%LECTIO_BUILD_PYTHON%"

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

rem 自动更新签名私钥（可选）：本机存在 ~/.tauri/lectio-updater.key 时自动注入给 tauri build
if not defined TAURI_SIGNING_PRIVATE_KEY (
  if exist "%USERPROFILE%\.tauri\lectio-updater.key" (
    set "TAURI_SIGNING_PRIVATE_KEY=%USERPROFILE%\.tauri\lectio-updater.key"
    if not defined TAURI_SIGNING_PRIVATE_KEY_PASSWORD set "TAURI_SIGNING_PRIVATE_KEY_PASSWORD="
  )
)

rem 代码签名与自动更新叠加配置（可选）：见 sign.py
%PY% sign.py config || (pause & exit /b 1)

echo [1/2] 打包本机服务（%PY%）...
%PY% build_backend.py || (pause & exit /b 1)
echo [2/2] 编译桌面壳并生成安装包...
if exist ".build\sign.conf.json" (
  call npm run build -- --config .build/sign.conf.json || (pause & exit /b 1)
) else (
  call npm run build || (pause & exit /b 1)
)

rem 若生成了 .exe.sig，顺带在 nsis 目录写出 latest.json 供公开库 Release 上传
%PY% sign.py manifest || (pause & exit /b 1)

echo.
echo 安装包在 %~dp0src-tauri\target\release\bundle\nsis\
if not defined LECTIO_BUILD_QUIET start "" "%~dp0src-tauri\target\release\bundle\nsis"
