# Lectio

> **面向高校与职教教师的本地桌面 AI 备课工作台**
>
> 将一份 PPT / PDF 课件转化为完整的「讲义 · 口播讲稿 · 知识点微课视频 · 四维知识图谱 · 题库与试卷 · 教学配套」，支持直接对接超星学习通等教学平台。

**核心特性**：`Windows 桌面端 (Tauri 2)` · `本地优先存储` · `自带 API Key` · `无重型外部依赖` · `v0.2.0`

---

## 为什么做 Lectio

高校与职教一线备课通常需要围绕同一份课件反复产出多种教学材料：课程讲义、口播讲稿、微课视频、章节测验、期末 A/B 卷、课程知识图谱以及章节导学与讨论题。若各环节分散于不同工具中，修改单页课件往往导致整条制作链路返工。

**Lectio 以「课件」作为单一数据源**，在本地计算机上完成全套数字教学资源的生成、审校与导出：

- **本地优先，数据可控**：导入的课件、生成的音视频与题库均保存于本机工作区；模型调用直连用户自行配置的 OpenAI 兼容服务商，API Key 经 Windows DPAPI 加密存储。
- **过程透明，支持局部修订**：支持单页重新生成讲义与讲稿、单页重新合成音视频、历史版本回退、待复核清单定位，以及单次任务费用上限熔断机制。
- **开箱即用，贴合教学平台规范**：安装包内嵌 Python 运行时与 FFmpeg（约 55.6 MB），无需额外部署运行环境；题库、试卷、知识图谱、章节导学与讨论话题均可直接导出为 Word / Excel / XMind 及超星学习通导入格式。

---

## 核心功能

| 模块 | 能力概览 |
| --- | --- |
| **课程与课件工作台** | 「课程 → 章节」分层管理；支持导入 `.ppt` / `.pptx` / `.pdf` 与整门课程 `.zip`（PDF 无需安装 Office，直接渲染并提取文字层）；大屏预览同步对照讲义、讲稿与课件原文；三栏讲义编辑器支持单页重写、原文重新识别、历史版本还原、待复核定位与一键「生成音视频」 |
| **口播讲稿与微课视频** | 内置「自然授课 / 精炼干货 / 启发互动」三种授课风格并支持自定义提示词约束，确保讲稿贴近真实课堂口语表达；按节 / 小节 / 知识点自动控时；支持**阿里云百炼千问 / DeepSeek / edge-tts** 多引擎配音与自定义读音表；按知识点自动切分独立微课短视频（可配置单段时长区间，支持可选顶部章节与知识点标题条、软/硬字幕、可选合并整章视频及 `.zip` 批量导出） |
| **智能题库** | 支持**单选、多选、判断、填空、简答** 5 种题型；支持按页码范围或按知识点配额定量出题；自动跳过封面/目录页、去重与确定性格式校验；题目自动关联知识图谱；支持导出**学习通 19 列模板 Excel**、**学习通智能导入 TXT** 与通用 Excel |
| **课程级组卷（试卷）** | 跨章节自由配置命题蓝图；自动检测各章节/题型题库缺口并支持 1×/2×/3× 倍增一键补题；支持单卷与 **A/B 卷（可设防重题率）**、单题换题与改分；纯标准库一键导出学生空白卷 `.docx`、答案解析卷 `.docx`、命题双向细目表 `.xlsx`、学习通导入包及整套归档 `.zip` |
| **智慧课程四维知识图谱** | 「课程 → 章 → 节 → 知识点」树形 / 环形双视图；支持标签（重点/难点/考点/思政）、知识分类、教学目标、课程思政、前置与关联关系、三级问题图谱与五维能力目标；一键 AI 补全四维属性；支持导出 **XMind**、**多表 Excel** 与 **Word 汇总** |
| **教学配套** | 按章一键生成**章节讨论话题**与**章节导学**（学习目标、重难点、知识脉络、思考题）；支持在线编辑、一键复制适配学习通富文本编辑器的干净 HTML，以及导出 `.docx` / `.md` / `.html` |

---

## 架构总览

前端界面、桌面壳与后端业务逻辑三层解耦：业务逻辑既可由桌面端通过本机 HTTP API 调用，也可作为独立 Python CLI 在命令行批处理运行。

```mermaid
flowchart TB
    subgraph Desktop["Windows 桌面端 (Tauri 2)"]
        UI["Vue 3 + TypeScript + Element Plus\n课程工作台 · 讲义编辑器 · 任务中心 · 设置"]
        Shell["Rust 桌面壳 (src-tauri)\nSidecar 生命周期 · 端口隔离 · 托盘 · 拖拽导入 · 数据目录迁移"]
    end

    subgraph Backend["本机服务 (Python 3.11+ · 打包版内嵌 PyInstaller + FFmpeg)"]
        API["Flask 本机 API (server.py) + 任务编排 (jobs.py)"]
        Core["lectio 核心引擎 (标准库优先)"]
        P1["课件解析与三路渲染\nPowerPoint / WPS / LibreOffice / PDF"]
        P2["五阶段讲义讲稿流水线\n视觉分流 · 衔接 · 控时 · 质量自检"]
        P3["多引擎配音与视频合成\n千问 / DeepSeek / edge-tts · FFmpeg"]
        P4["图谱 · 题库 · 组卷 · 教学配套\nOOXML / XMind / 学习通导出"]
    end

    subgraph Local["本机持久化 (数据目录)"]
        DB["SQLite (.state/agent.db)\n任务 · 成本账本 · DPAPI 加密 Key"]
        FS["文件系统 (data/ · output/ · .work/)\n课件 · 逐页缓存 · 音视频 · 导出包"]
    end

    LLM["用户自配 OpenAI 兼容模型与语音服务\n(阿里云百炼 / DeepSeek / 任意兼容网关)"]

    UI <-->|"HTTP (127.0.0.1)"| API
    Shell -->|"拉起 / 探活 / Job Object 回收"| API
    API --> Core
    Core --- P1
    Core --- P2
    Core --- P3
    Core --- P4
    Core <--> DB
    Core <--> FS
    Core <-->|"HTTPS (用户自己的 Key)"| LLM
```

---

## 快速上手

### 方式一：运行或构建 Windows 桌面端

桌面版（Tauri 2 + PyInstaller）将 Python 运行时、后端依赖与 FFmpeg 打包为一体，最终用户无需在电脑上安装 Python 或 FFmpeg。

- **环境要求（仅构建与源码开发需要）**：Windows 10 / 11 (x64)、Node.js ≥ 20、Python ≥ 3.11、Rust (MSVC) + VS 2022 Build Tools（C++ 工具集）。
- **开发态一键启动**：
  ```powershell
  cd 代码/desktop
  .\dev.cmd
  ```
- **打包 Windows 安装包**：
  ```powershell
  cd 代码/desktop
  .\build.cmd
  ```
  产物输出至 `代码/desktop/src-tauri/target/release/bundle/nsis/Lectio_0.2.0_x64-setup.exe`（实测约 55.6 MB）。首次启动后，按界面引导配置任意 OpenAI 兼容模型服务商及 API Key 即可开始使用。

> 详细构建、代码签名、数据目录迁移与卸载清理行为见 [代码/desktop/README.md](代码/desktop/README.md)。

### 方式二：前后端分离开发（浏览器访问）

```powershell
# 1. 安装后端依赖并启动本机服务（默认监听 http://127.0.0.1:8765）
cd 代码
pip install -r backend/requirements.txt
python -m backend.server

# 2. 新开终端启动前端开发服务（默认 http://localhost:5173）
cd 代码/frontend
npm install
npm run dev
```

### 方式三：独立命令行（CLI）

后端核心流水线不依赖界面，可直接在命令行运行单章或批处理任务：

```powershell
cd 代码

# 文本预检（离线运行，不消耗模型额度）
python -m backend.cli --ppt "你的课件.pptx" --dry-run

# 完整生成讲义、口播讲稿、知识点微课视频与字幕
$env:DASHSCOPE_API_KEY = "sk-your-key"
python -m backend.cli --ppt "你的课件.pptx" --quality-check --tts --video --title-bar
```

> 完整参数列表、多引擎配音与断点续跑机制见 [代码/backend/README.md](代码/backend/README.md)。

---

## 隐私、成本与数据约定

- **本地数据存储**：课件、缓存、产物与状态库统一保存在工作区目录（源码运行位于仓库根目录，安装版默认位于安装目录的 `workspace/`，可在「设置 → 数据目录」随时整体迁移）。
- **密钥隔离加密**：API Key 通过 Windows DPAPI 加密后写入本地 SQLite，前端界面与运行日志均不回显明文；仓库内置 `scripts/check.py` 密钥扫描门禁，防止误提交密钥。
- **费用可控**：所有模型调用实时写入本地成本账本；支持设置单次任务费用上限（触达阈值自动停止），并依托逐页内容指纹缓存实现断点续跑，局部修订不重复计费。
- **渲染引擎自动降级**：处理 `.ppt` / `.pptx` 时按 `PowerPoint → WPS 演示 → LibreOffice` 顺序自动探测；导入 `.pdf` 课件无需安装 Office，由内嵌 `pypdfium2` 直接渲染并提取文字层。

---

## 目录导航

| 目录 / 文档 | 说明 |
| --- | --- |
| [代码/README.md](代码/README.md) | 代码目录总览、分层架构与工程约定 |
| [代码/backend/README.md](代码/backend/README.md) | Python 后端：流水线、CLI 参数、本机 API、缓存与测试 |
| [代码/frontend/README.md](代码/frontend/README.md) | Vue 3 前端：工作台视图、状态管理、桌面适配与 UI 回归 |
| [代码/desktop/README.md](代码/desktop/README.md) | Tauri 2 桌面壳：Sidecar 管理、打包构建、签名与数据目录 |
| [代码/assets/README.md](代码/assets/README.md) | 运行时静态资源（发音替换表、平台模板）与合规说明 |
| [代码/assets/xuexitong/README.md](代码/assets/xuexitong/README.md) | 超星学习通 19 列 Excel 与智能导入 TXT 格式规范 |
| [代码/scripts/README.md](代码/scripts/README.md) | 质量门禁（`check.py`）与辅助开发脚本说明 |

---

## 质量检查与测试

提交或发布前可一键执行全部离线检查（不联网、不消耗模型额度）：

```powershell
# 密钥扫描 + 1,235 项 Python 后端单测/集成测试 + 前端类型检查与构建
cd 代码
python scripts/check.py

# 桌面壳 Rust 单元测试（6 项）
cd desktop/src-tauri
cargo test
```

---

## 后续计划（Roadmap）

- [ ] **应用内自动更新与正式代码签名**：接入签名证书与版本增量更新，消除首次下载的 SmartScreen 拦截提示
- [ ] **更多教学平台模板适配**：补充雨课堂、智慧树等平台的题库与资源导出格式
- [ ] **图文并茂的 PDF 讲义导出**：支持将幻灯片缩略图、讲义正文与待复核批注排版导出为打印级 PDF
- [ ] **跨平台桌面端支持**：在现有 Tauri 2 + LibreOffice/PDF 渲染路线基础上适配 macOS 与 Linux 桌面打包
