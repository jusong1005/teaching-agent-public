# 代码目录总览

本目录存放 Lectio 的全部源代码、静态资源与工程脚本。用户课件（`data/`）、生成产物（`output/`）、临时与缓存文件（`.work/`）以及本地状态库（`.state/`）统一落在仓库根目录，不进入版本控制。

## 子目录结构

| 目录 | 定位 | 详细文档 |
| --- | --- | --- |
| [backend/](backend/) | Python 后端：课件解析渲染、五阶段流水线、配音与微课视频、四维图谱、题库与组卷、教学配套、Flask 本机 API 与 CLI | [backend/README.md](backend/README.md) |
| [frontend/](frontend/) | Vue 3 + TypeScript + Element Plus 前端：课程工作台、三栏讲义编辑器、任务中心、设置与首次启动引导 | [frontend/README.md](frontend/README.md) |
| [desktop/](desktop/) | Tauri 2 Windows 桌面壳：Sidecar 托管、端口隔离、系统托盘、拖拽导入、导出目录管理与 NSIS 打包 | [desktop/README.md](desktop/README.md) |
| [assets/](assets/) | 随安装包分发的运行时资源：TTS 发音替换表、超星学习通 19 列题库导入模板 | [assets/README.md](assets/README.md) |
| [scripts/](scripts/) | 工程质量门禁（`check.py`）与辅助开发工具 | [scripts/README.md](scripts/README.md) |

## 分层设计

```text
frontend/   Vue 3 + Pinia + Element Plus（纯前端界面，浏览器与桌面共用同一套代码）
    │  HTTP (127.0.0.1:<port>)
    ▼
desktop/    Tauri 2 桌面壳（仅负责窗口、托盘、Sidecar 生命周期、本机文件系统集成）
    │  spawn sidecar（安装版 lectio-backend.exe / 开发态 python -m backend.server）
    ▼
backend/    server.py（本机 API）+ jobs.py（白名单任务编排）+ cli.py（独立命令行入口）
    └── src/lectio/（业务逻辑核心包，标准库优先）
         ├── ppt.py                 PPT/PPTX/PDF 转换、三路渲染与文字层抽取
         ├── pipeline.py / pacing.py / quality.py / contracts.py   讲义与控时讲稿流水线
         ├── tts*.py / subtitle.py / video.py                      多引擎配音、字幕与知识点微课视频
         ├── knowledge.py           四维知识图谱 + XMind / Excel / Word 导出
         ├── exercises.py / exams.py 5 题型出题、校验、跨章组卷与学习通/Word/Excel 导出
         ├── companion.py / export.py 章节讨论、章节导学与讲义/讲稿文档导出
         └── providers.py / secretbox.py / store.py / cost.py / cache.py  配置、加密、账本与缓存
```

**解耦原则**：界面、桌面壳与核心业务严格分层。更换桌面壳不影响核心流水线；业务能力同时暴露给本机 HTTP API 与 CLI，所有读写均落在同一套产物文件与 SQLite 状态库上，不维护两套数据真相。

## 开发环境要求

| 工具 | 最低要求 | 用途 |
| --- | --- | --- |
| Python | ≥ 3.11（推荐 3.12 / 3.13） | 后端运行、单测与 PyInstaller 打包 |
| Node.js | ≥ 20（npm 或 pnpm） | 前端构建与 Tauri CLI |
| Rust (stable MSVC) + VS 2022 Build Tools | Rust ≥ 1.90 | 仅编译/打包桌面壳时需要 |
| WebView2 Runtime | Windows 11 自带 | 桌面端界面渲染内核 |

## 常用开发命令

```powershell
# 进入代码目录
cd 代码

# 1. 提交前一键检查（密钥扫描 + 后端 1,235 项单测 + 前端类型检查与构建）
python scripts/check.py
python scripts/check.py --skip-frontend   # 仅运行密钥扫描 + 后端单元测试

# 2. 启动本机后端 API（默认 http://127.0.0.1:8765）
python -m backend.server

# 3. 启动前端开发服务器（默认 http://localhost:5173）
cd frontend && npm run dev

# 4. 启动桌面端开发态（自动拉起 Vite 与后端）
cd desktop && .\dev.cmd

# 5. 构建 Windows NSIS 安装包
cd desktop && .\build.cmd

# 6. 运行桌面壳 Rust 单元测试
cd desktop/src-tauri && cargo test
```

## 工程约定

1. **产物与源码隔离**：运行生成的 `output/`、`.work/`、`.state/` 和 `data/` 全部位于工作区根目录（源码模式位于仓库根目录，安装版位于 `workspace/`），可独立备份或迁移。
2. **标准库优先**：后端核心包（含 OOXML `.docx` / `.xlsx`、`.xmind`、OpenAI 兼容 HTTP 客户端）均基于 Python 标准库实现，严格控制桌面端打包体积。
3. **提示词集中维护**：全部提示词模板位于 `backend/src/lectio/prompt_files/*.md`，由 `prompts.py` 统一加载与校验，不散落硬编码在业务函数中。
4. **单页缓存与失败留痕**：按内容指纹缓存逐页产物以支持断点续跑与低成本局部重跑；视觉读图失败明确报错，不静默降级掩盖质量问题。
5. **只读真相与安全白名单**：所有面向本机界面的任务执行均通过 `jobs.py` 参数白名单组装命令，前端不接触明文 API Key。
