# 桌面壳（Tauri 2 · Windows）

本目录负责将 Lectio 打包为开箱即用的 **Windows 桌面应用**（NSIS 安装包约 **55.6 MB**）。安装包内置打包好的本机后端服务（Python 运行时、全部依赖、`pypdfium2` 与静态 FFmpeg），最终用户电脑上无需安装 Python 或 FFmpeg。

壳层**只处理桌面集成事务**（窗口、托盘、Sidecar 生命周期、本机路径拖拽、导出目录、数据目录迁移），不包含任何备课业务逻辑——前端仍是 [`../frontend/`](../frontend/)，后端仍是 [`../backend/`](../backend/)。

---

## 目录结构

| 路径 | 用途 |
| --- | --- |
| `dev.cmd` | 开发态一键启动：补齐 Cargo PATH、按需安装依赖并运行 `tauri dev` |
| `build.cmd` | 构建安装包：先打包本机后端服务，再编译前端与 Rust 桌面壳生成 NSIS 安装包 |
| `build_backend.py` | 创建专用虚拟环境 → 按锁文件安装依赖 → PyInstaller 打包目录版 `lectio-backend.exe` → 冒烟校验 |
| `backend.spec` | PyInstaller 配方：入口 `../backend/sidecar.py`，内嵌提示词、`assets/`、FFmpeg，启用 UTF-8 模式 |
| `backend-requirements.lock` | 打包版 Python 依赖版本锁（需升级依赖时删除该文件并重新构建即可更新锁定） |
| `sign.py` | 可选代码签名脚本：读取环境变量为 `Lectio.exe`、`lectio-backend.exe` 与安装包签名 |
| `package.json` | 仅依赖 `@tauri-apps/cli`，定义 `dev` 与 `build` 脚本 |
| `src-tauri/Cargo.toml` | Rust crate `lectio-desktop`（库名 `lectio_lib`） |
| `src-tauri/src/lib.rs` | 主壳逻辑：Sidecar 探测/隔离/拉起/回收、端口注入、单实例、托盘与窗口管理 |
| `src-tauri/src/job.rs` | Windows Job Object（`KILL_ON_JOB_CLOSE`）与孤儿进程判定 |
| `src-tauri/src/exports.rs` | 自定义导出目录接管与桌面壳配置持久化 |
| `src-tauri/src/datadir.rs` | 设置页「更改数据目录」：空间校验、停止服务并迁移数据、失败自动回滚与同端口重启 |
| `src-tauri/nsis/hooks.nsh` | NSIS 卸载钩子：勾选「删除应用数据」且非覆盖升级时自动清理默认本地工作区 |
| `src-tauri/tauri.conf.json` | 主配置：`productName: Lectio`、`identifier: com.lectio.desktop`、NSIS 简体中文当前用户安装 |
| `src-tauri/tauri.release.conf.json` | 仅打包时叠加：将 `.build/dist/lectio-backend/` 打入安装目录 `backend/` |
| `src-tauri/capabilities/default.json` | 前端允许调用的 Tauri 能力白名单 |
| `src-tauri/icons/` | 应用与托盘图标资源 |
| `.build/` | 打包中间产物（虚拟环境、PyInstaller 工作区与导出目录，已进 `.gitignore`） |

---

## 环境准备（仅构建与开发需要）

| 依赖 | 要求 | 安装方式 |
| --- | --- | --- |
| Rust（stable MSVC） | ≥ 1.90 | `winget install --id Rustlang.Rustup -e` |
| VS 2022 Build Tools（C++ 工具集） | 链接 MSVC exe 必需 | 见下方命令 |
| Node.js | ≥ 20 | 前端与 Tauri CLI 构建 |
| Python | ≥ 3.11（实测 3.12 / 3.13） | 仅出安装包与后端开发需要；`build.cmd` 优先 `py -3.12`，也可用 `LECTIO_BUILD_PYTHON` 指定 |
| WebView2 Runtime | Windows 11 自带 | 界面渲染内核 |

```powershell
winget install --id Rustlang.Rustup -e
winget install --id Microsoft.VisualStudio.2022.BuildTools -e --override "--quiet --wait --norestart --add Microsoft.VisualStudio.Workload.VCTools --includeRecommended"
# 安装完成后新开终端验证
cargo --version
```

---

## 开发运行与构建安装包

### 开发态启动

```powershell
cd desktop
.\dev.cmd
```

`dev.cmd` 会自动在 `../frontend` 拉起 Vite 开发服务器，并以当前环境 Python 启动源码后端，最后打开桌面窗口。首次编译 Rust 依赖需数分钟，后续为增量编译。

开发期可选环境变量：
- `LECTIO_PYTHON`：指定启动源码后端的 Python 可执行文件（默认 `python`）；
- `LECTIO_HOME`：指定仓库根目录路径（默认按编译路径自动推导）。

### 构建 Windows NSIS 安装包

```powershell
cd desktop
.\build.cmd
```

1. **打包本机后端**（`build_backend.py`）：创建 `.build/venv`、安装锁定依赖、PyInstaller 输出目录版 `lectio-backend.exe`（目录版避免了单文件可执行程序在冷启动及拉起子任务时的重复解压开销），并执行 `cli` 与 `serve` 入口冒烟测试。
2. **编译前端与桌面壳**（`tauri build`）：构建 `../frontend/dist`、编译 Release 桌面壳，并封装为 NSIS 安装包：
   `src-tauri\target\release\bundle\nsis\Lectio_<版本>_x64-setup.exe`（v0.2.0 实测约 **55.6 MB**）。

### 可选：代码签名

若已配置代码签名证书，在 PowerShell 或系统环境变量中设置以下任一变量后再运行 `build.cmd`，脚本将自动为 `lectio-backend.exe`、`Lectio.exe` 与安装包签名：

| 环境变量 | 说明 |
| --- | --- |
| `LECTIO_SIGN_THUMBPRINT` | 已导入「当前用户 → 个人」的证书 SHA1 指纹（默认时间戳服务器 `http://timestamp.digicert.com`，可用 `LECTIO_SIGN_TIMESTAMP_URL` 覆盖） |
| `LECTIO_SIGN_COMMAND` | 自定义签名命令（`%1` 表示目标文件路径），适用于 U 盾 EV 证书或云签名服务 |

---

## 本机服务（Sidecar）生命周期与隔离

```text
桌面壳启动（单实例锁：重复启动仅唤醒已有窗口，避免重复拉起后端进程）
  ↓ ① 探测 http://127.0.0.1:8765/api/health
  ├─ 有 Lectio 后端响应：
  │    ├─ 若其所属壳已退出（孤儿进程）→ 立即结束并重新拉起
  │    ├─ 若为安装版启动（Bundled），通过 matches_plan() 严格核对 packaged=true 且数据目录一致：
  │    │    · 一致 → 复用
  │    │    · 不一致（例如本机运行着开发态后端或其他安装目录的实例）→ 拒绝复用，申请系统空闲端口另起独立后端
  │    └─ 若为开发态启动（Source）→ 复用已有开发后端，退出时不终止外部启动的服务
  └─ 无可用实例 → 拉起自身后端（优先使用 8765，占用时分配空闲端口），挂入 Windows Job Object
  ↓ ② 轮询 /api/health 就绪（最长等待 60 秒，预留首次启动安全软件扫描时间）
  ↓ ③ 创建无边框主窗口，在页面脚本执行前注入 window.__LECTIO_API_BASE__
  ↓ ④ 正常退出时通过 taskkill /T /F 回收自起后端的整棵进程树；异常退出时由 Job Object 自动兜底回收
```

- **任务保护**：存在运行中的生成任务时，点击关闭按钮或托盘「退出」会弹出确认提示，支持「隐藏到托盘」继续后台运行，或「仍然关闭」（已完成页保留于本地缓存，后续支持断点续跑）。
- **隐藏子进程控制台窗口**：打包版启动后端、CLI 与 FFmpeg 子进程时均附带 `CREATE_NO_WINDOW` 标志，避免弹出命令行窗口。

---

## 数据目录、日志与卸载行为

### 数据目录优先级

安装版的课件、生成产物、缓存与状态库（`data/`、`output/`、`.work/`、`.state/`）按以下顺序确定：

1. `%APPDATA%\com.lectio.desktop\desktop-settings.json` 中用户通过「设置 → 数据目录 → 更改…」指定的 `dataDir`；
2. 安装目录下的 `workspace\`（安装至非系统盘时同步落盘于对应分区，避免音视频产物占用系统盘空间）；
3. 若安装目录不可写，回退至 `%LOCALAPPDATA%\Lectio\workspace`。

在「设置 → 数据目录」中切换或迁移目录时，桌面壳会先停止后端服务并校验目标磁盘空间：同分区直接移动目录，跨分区完整复制并保留修改时间（中途失败自动回滚至原目录），随后在原端口重启服务；后端通过 `lectio.paths.relocate` 自动重映射历史绝对路径，确保缓存与图片正常命中。

### 卸载清理（`nsis/hooks.nsh`）

- **默认卸载或覆盖升级**：仅卸载程序本体，完整保留 `workspace\` 中的课程与数据，重装即可恢复。
- **卸载时勾选「删除应用数据」**（且非覆盖升级）：NSIS 钩子自动清理默认的 `$INSTDIR\workspace` 与 `$LOCALAPPDATA\Lectio\workspace`；用户手动迁移到其他位置的自定义数据目录不会被误删。

### 日志位置

| 日志 | 路径 |
| --- | --- |
| 桌面壳日志 | `%LOCALAPPDATA%\com.lectio.desktop\logs\` |
| 安装版本机服务日志 | `<数据目录>\.work\desktop-backend.log`（UTF-8，上次运行保留为 `.prev.log`） |
| 单次生成任务日志 | `<数据目录>\.work\jobs\<任务ID>.log` |

---

## 桌面壳专属能力

- **拖拽导入**：将 `.ppt` / `.pptx` / `.pdf` / `.zip` 拖入窗口，直接把本机路径交给后端复制入库，免去大文件 HTTP 上传。
- **自定义导出位置**：首次导出或下载时弹出文件夹选择框并记住路径，避免无边框 WebView2 下静默下载到默认目录且无进度提示的问题，导出完成弹窗支持一键打开所在文件夹。
- **资源管理器定位与系统剪贴板**：支持「在文件夹中打开」产物目录以及后台稳定写入系统剪贴板。

---

## 测试

```powershell
cd desktop/src-tauri
cargo test
```

当前包含 **6 项 Rust 单元测试**，覆盖端口计划隔离（`matches_plan`）、孤儿进程识别与路径规范化等核心逻辑。

- **应用内自动更新（`tauri-plugin-updater`）**：公钥与多源回退端点见 `src-tauri/tauri.conf.json`。本机存在 `~/.tauri/lectio-updater.key`（或设置 `TAURI_SIGNING_PRIVATE_KEY`）时，`build.cmd` 会通过 `sign.py` 自动开启 `.exe.sig` 签名并在 `nsis/` 目录一并生成 `latest.json`（发版时将 `Lectio_<版本>_x64-setup.exe` 与 `latest.json` 一同上传至公开库 Releases 即可）；未配置私钥时自动跳过，不影响普通打包。

---

## 后续计划

- **正式代码签名验证**：接入正式代码签名证书后复测 SmartScreen 放行体验；
- **无 Office 环境全流程验证**：在未安装 Office 的干净 Windows 环境中验证安装、PDF / LibreOffice 渲染与视频合成流程。
