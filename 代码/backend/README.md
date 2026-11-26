# 后端（Python）

Lectio 后端负责「课件 → 教学资源」的全部核心加工逻辑，包括课件解析与渲染、五阶段讲义/讲稿流水线、多引擎配音与微课视频合成、四维知识图谱、智能题库、课程级组卷、教学配套生成与全套本地导出。

同一套业务内核同时服务于：
- **本机 HTTP API（`server.py`）**：作为桌面端 Sidecar 进程运行，供 Vue 前端调用；
- **独立命令行（`cli.py`）**：支持脱离界面直接批处理。

---

## 目录结构

```text
backend/
├── cli.py                       命令行入口（轻量封装）
├── server.py                    Flask 本机 HTTP API（桌面端 Sidecar 进程）
├── jobs.py                      任务编排：白名单拼装 CLI 子进程、进度解析、预算熔断与停止
├── catalog.py                   课程-章节分组目录（`.work/courses.json`）
├── sidecar.py                   PyInstaller 打包统一入口（`serve` / `cli` 两子命令）
├── evals.py / speech_rate.py    离线评测与语速校准工具（开发用，不打入安装包）
├── pyproject.toml               包元数据与可选依赖分组（extras）
├── requirements.txt             完整依赖清单
├── tests/                       离线单元测试与集成测试（1,235 项，不联网、不消耗模型额度）
└── src/lectio/
    ├── paths.py                 工作区路径解析与数据目录迁移后的相对路径重映射
    ├── config.py / models.py    运行配置（RunConfig）、视觉分流决策与数据模型
    ├── prompts.py               提示词加载器（正文集中存放于 `prompt_files/*.md`）
    ├── contracts.py             结构化输出契约校验与自动纠错重写
    ├── llm.py                   OpenAI 兼容 HTTP 客户端（纯标准库，支持流式与思考开关）
    ├── ppt.py                   PPT/PPTX/PDF 转换、三路渲染、文字层抽取与内容图探测
    ├── source_text.py           课件原文读图转写与缓存（`原文识别.json`）
    ├── textutil.py              文本清洗与上传前图片压缩（JPEG 1600w q85）
    ├── pacing.py                按节 / 小节 / 知识点语速预算分配与时长审计
    ├── pipeline.py              五阶段主流水线与逐页执行调度
    ├── quality.py               质量自检与待复核清单生成
    ├── cache.py                 逐页内容指纹缓存与断点续跑
    ├── tts.py / tts_qwen.py / tts_deepseek.py / tts_sentence.py
    │                            多引擎语音合成（千问 / DeepSeek / edge-tts）与读音替换
    ├── subtitle.py              句级字幕生成（SRT / VTT / ASS）
    ├── video.py                 FFmpeg 逐页静态帧视频、知识点短视频切片与可选标题条
    ├── knowledge.py             智慧课程四维知识图谱（v3）与 XMind / Excel / Word 导出
    ├── exercises.py             5 题型出题、校验、图谱对齐与学习通 Excel / TXT 导出
    ├── exams.py                 课程级跨章组卷（单卷 / A·B 卷、缺口检测、全套导出）
    ├── companion.py             章节讨论话题、章节导学与学习通富文本 HTML / Word / MD 导出
    ├── export.py                纯标准库 OOXML 讲义 / 讲稿导出（`.docx` / `.md`）
    ├── providers.py             多服务商配置、三路模型角色（文本 / 视觉 / 语音）与讲稿风格预设
    ├── secretbox.py             Windows DPAPI 密钥加密与脱敏
    ├── store.py / cost.py       SQLite 状态库（`.state/agent.db`）与实时成本账本
    └── io.py                    课件载入与产物写出
```

---

## 环境与依赖

后端核心逻辑与全部文档导出（`.docx` / `.xlsx` / `.xmind`）基于 **Python ≥ 3.11 标准库**实现；可选依赖按需安装，缺失时优雅降级并明确提示：

```powershell
cd 代码
pip install -r backend/requirements.txt
# 或按 pyproject.toml 分组安装：
pip install -e "backend[all]"
```

| 依赖包 | 对应 extra | 用途 |
| --- | --- | --- |
| `pywin32` | `office` | PowerPoint / WPS 演示 COM 自动化（`.ppt` 转 `.pptx` 与高保真 PNG 导出） |
| `pypdfium2` + `Pillow` | `libreoffice` / `image` | 免 Office 直接渲染 `.pdf` 课件与提取文字层；LibreOffice 渲染 PDF→PNG；图片压缩 |
| `python-pptx` | `textlayer` | 抽取 `.pptx` 文字层与内容图位置（压制视觉模型误读） |
| `edge-tts` + `mutagen` | `tts` | 免费在线语音合成（edge-tts）及精确 MP3 时长读取 |
| `imageio-ffmpeg` | `video` | 内置静态 FFmpeg 二进制（免系统安装与管理员权限） |
| `Flask` | `server` | 本机 HTTP API 进程（`server.py`） |

---

## 处理链路总览

```text
课件输入 (.ppt / .pptx / .pdf / .zip)
  ├─① 渲染与文字层抽取
  │    · PPT/PPTX：按 PowerPoint → WPS 演示 → LibreOffice 顺序自动探测（`LECTIO_RENDERER` 可指定）
  │    · PDF：免 Office，由 pypdfium2 直接渲染每页 PNG 并提取文字层
  │    · 智能分流：文字量 < 60 字或含内容图的页面自动进入视觉模型，其余走文本模型
  ├─② 逐页讲义生成（含结构化契约校验与课堂自然表达约束）
  ├─③ 跨页衔接优化与知识点抽取（按节/小节/知识点建立结构与页码映射）
  ├─④ 按节/小节/知识点控时口播讲稿（支持「自然授课 / 精炼干货 / 启发互动」风格与自定义提示词）
  ├─⑤ 朗读规范化 + 可选质量自检（产出待复核清单）
  ├─⑥ 多引擎语音合成（阿里云百炼千问 / DeepSeek / edge-tts + 读音替换表）
  └─⑦ 字幕（SRT / VTT / ASS）+ 视频合成（5 fps `-tune stillimage`，按知识点切分独立短视频，可选顶部章节+知识点标题条与整章合并视频）
```

---

## 命令行（CLI）常用示例

所有相对路径均相对**工作区根目录**（源码运行为仓库根）解析。

```powershell
cd 代码

# 1. 文本预检（不调模型、不联网；加 --render 同时出图）
python -m backend.cli --ppt "data/课件.pptx" --dry-run
python -m backend.cli --ppt "data/课件.pptx" --dry-run --render

# 2. 生成讲义 + 口播讲稿 + 质量自检（设费用上限 ¥5）
$env:DASHSCOPE_API_KEY = "sk-your-key"
python -m backend.cli --ppt "data/课件.pptx" --quality-check --budget-cny 5

# 3. 完整生成到微课视频（按知识点切分独立短视频，带顶部标题条，不额外合并整章视频）
python -m backend.cli --ppt "data/课件.pptx" --tts --video --no-chapter-video --title-bar --min-kp-seconds 60

# 4. 只重做第 5 页的讲义与讲稿（其余页复用缓存，零调用）
python -m backend.cli --ppt "data/课件.pptx" --pages 5 --regen-pages 5

# 5. 基于已有讲稿直接合成音视频（未改动的音频与分页视频片段自动复用）
python -m backend.cli --tts-only "output/第1章" --video

# 6. 仅重拼视频 / 列出可用音色
python -m backend.cli --video-only "output/第1章"
python -m backend.cli --list-voices
```

### 主要参数分组

| 类别 | 常用参数 | 说明 |
| --- | --- | --- |
| **输入源** | `--ppt` / `--images` / `--tts-only` / `--video-only` / `--clip-only` | 课件文件（或 `.zip`）、已有渲染图目录，或基于已有产物目录续做音视频/单页片段 |
| **范围与缓存** | `--chapter` / `--pages` / `--regen-pages` / `--no-resume` / `--retry-failed` | 指定章号、页码子集、强制重做指定页或禁用缓存 |
| **模型与预算** | `--api-key` / `--base-url` / `--text-model` / `--vision-model` / `--thinking` / `--budget-cny` / `--workers` | 配置优先级：**命令行 > 界面保存配置 > 环境变量 > 默认值**；触达预算上限以退出码 `4` 停止 |
| **控时与讲稿** | `--section-level {1,2,3,4}` / `--chapter-minutes` / `--section-minutes` / `--speech-rate` / `--no-script` / `--quality-check` | `4` 为按知识点分组；默认语速 `244` 字/分钟 |
| **音频与视频** | `--tts` / `--voice` / `--tts-rate` / `--pronounce` / `--video` / `--no-chapter-video` / `--title-bar` / `--min-kp-seconds` / `--subtitle-mode {burn,soft,none}` / `--fps` / `--crf` | 音色前缀 `qwen:` 走百炼千问、`stella`/`tide` 走 DeepSeek、其余走 edge-tts；视频默认 `5 fps`、`CRF 23` |

---

## 本机 HTTP API（`server.py`）与 Sidecar 契约

```powershell
cd 代码
python -m backend.server                 # 默认监听 http://127.0.0.1:8765
python -m backend.server --port 9000     # 自定义端口
```

### 桌面端 Sidecar 约定

- **仅监听回环地址**：默认绑定 `127.0.0.1`，不向局域网暴露课件产物。
- **健康与身份探测（`GET /api/health`）**：返回 `service: "lectio"`、`version`、`pid`、`packaged`、`root`、`shellPid`、可用渲染引擎、依赖及 FFmpeg 状态，供桌面壳做端口隔离、版本校验与孤儿进程回收。
- **白名单任务编排（`jobs.py`）**：`POST /api/jobs` 仅接受白名单任务类型（`dry-run` / `render` / `notes` / `full` / `media` / `tts` / `page` / `video`），所有数值参数在后端做边界裁剪，不接受任意命令行注入。
- **状态恢复**：任务、成本账本与加密配置落盘于 `.state/agent.db`；服务重启时自动将残留的「运行中」任务置为「已中断」，再次发起同一任务即可断点续跑。

### API 端点分组一览

| 分组 | 代表端点 | 说明 |
| --- | --- | --- |
| **健康与导入** | `GET /api/health`、`POST /api/import`、`POST /api/import/local`、`POST /api/imported/render`、`POST /api/imported/delete` | 环境探测、上传或桌面拖拽导入 `.ppt`/`.pptx`/`.pdf`/`.zip`、排队渲染预览图 |
| **课程分组** | `GET /api/catalog`、`POST /api/catalog/courses`、`POST /api/catalog/assign` | 课程新建、改名、删除与章节归类 |
| **课件与编辑** | `GET /api/courses`、`GET /api/courses/<id>`、`GET /api/courses/<id>/pages/<n>`、`POST .../notes`、`POST .../script`、`POST .../raw-text`、`POST .../review` | 章节与逐页详情、讲义/讲稿保存与历史版本还原、原文重新提取/视觉识别、待复核标记 |
| **读音与参数** | `GET/POST /api/courses/<id>/readings`、`GET/POST .../run-settings`、`POST /api/tts/preview` | 章节发音表维护、生成参数持久化、短句音色试听 |
| **知识图谱** | `GET/POST /api/courses/<id>/knowledge`、`POST .../knowledge/generate`、`POST .../knowledge/enrich`、`GET .../export/knowledge` | 知识点抽取、AI 补全四维属性、手动编辑及 XMind / Excel / Word 导出 |
| **智能题库** | `GET /api/courses/<id>/exercises`、`POST .../generate`、`GET .../validate`、`GET .../export`、`GET /api/exercises/export.xlsx` | 5 题型出题、逐题审核/编辑、导出前校验、学习通 19 列 Excel 与智能导入 TXT 导出 |
| **课程组卷** | `GET /api/catalog/courses/<gid>/exams`、`POST .../gaps`、`POST .../fill-gaps`、`POST .../generate`、`GET .../<eid>/candidates`、`GET .../<eid>/export` | 跨章组卷、缺口检测与倍增补题、换题候选检索、全套试卷导出（`.docx` / `.xlsx` / `.txt` / `.zip`） |
| **教学配套** | `GET/POST /api/courses/<id>/companion`、`POST .../topics/generate`、`POST .../guide/generate`、`GET .../companion/export` | 章节讨论话题与章节导学生成、编辑与 `.docx` / `.md` / `.html` 导出 |
| **任务与设置** | `GET/POST /api/jobs`、`POST /api/jobs/<id>/stop`、`GET/POST /api/settings/providers`、`POST .../key`、`POST .../test`、`POST /api/settings/script-style` | 任务启停、多服务商与加密 Key 管理、连通性测试、讲稿风格与默认音色配置 |
| **产物导出** | `GET /api/courses/<id>/export/<kind>`、`GET .../download/<kind>`、`GET .../export/videos.zip`、`GET /files/<scope>/<rel>` | 导出讲义/讲稿、下载视频/字幕/音频、打包全部微课短视频 `.zip` |

---

## 测试与验证

全部测试默认离线运行，不发起外部网络请求、不消耗模型额度：

```powershell
cd 代码
python -m unittest discover -s backend/tests -t backend/tests
```

也可通过根目录统一检查脚本一并执行密钥扫描与前端构建：

```powershell
cd 代码
python scripts/check.py --skip-frontend
```
