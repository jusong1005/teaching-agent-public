<a id="top"></a>

<div align="center">

<img src="frontend/public/logo.png" alt="Lectio Logo" width="84" height="84" />

<h1>Lectio</h1>

<p><strong>面向高校与职教教师的本地桌面 AI 备课工作台</strong></p>

<p>
  将一份 PPT / PDF 课件转化为完整的「讲义 · 口播讲稿 · 知识点微课视频 · 课程知识图谱 · 智能题库 · 课程试卷」<br />
  这个软件是什么、怎么用、出了问题怎么办，都放在这一页。
</p>

<p>
  <code>v0.3.4</code> &nbsp;·&nbsp;
  <code>Windows 10/11 &amp; macOS 11+</code> &nbsp;·&nbsp;
  <code>内置 Python &amp; FFmpeg · 开箱即用</code> &nbsp;·&nbsp;
  <code>本地优先 · 密钥加密</code> &nbsp;·&nbsp;
  <code>直连超星学习通</code>
</p>

<p>
  <a href="#这是什么">产品概览</a> &nbsp;·&nbsp;
  <a href="#核心特色与功能">核心特色</a> &nbsp;·&nbsp;
  <a href="#快速开始">快速开始</a> &nbsp;·&nbsp;
  <a href="#系统要求">系统要求</a> &nbsp;·&nbsp;
  <a href="#支持的格式与服务">格式与模型</a> &nbsp;·&nbsp;
  <a href="#详细使用教程">详细教程</a> &nbsp;·&nbsp;
  <a href="#输出文件与数据目录">导出与目录</a> &nbsp;·&nbsp;
  <a href="#常见问题">常见问题</a> &nbsp;·&nbsp;
  <a href="#故障排查">故障排查</a> &nbsp;·&nbsp;
  <a href="#开发者与命令行说明">开发附录</a>
</p>

<br />

<img src="frontend/screenshots/slides-pane.png" alt="Lectio 工作台全景" width="100%" />

<sub><em>Lectio v0.3.4 课件与微课工作台实拍：左侧按章节与知识点导航，中间播放带字幕的微课视频，右侧同步对照讲义、讲稿与课件原文</em></sub>

</div>

---

## 这是什么

**Lectio** 是一款在**你自己电脑上运行**的桌面备课软件。无需编程基础，也不用自己折腾 Python、FFmpeg 等运行环境，只需导入一份课件，即可在同一个工作台里完成全套数字教学资源的制作、审校与平台导出：

```mermaid
flowchart LR
    In["导入课件\nPPT / PDF / 图片 / 压缩包"] --> Parse["本地渲染与视觉分流\n文字层 + 多模态读图"]
    Parse --> Notes["讲义与口播讲稿\n自然授课 · 控时 · 质量复核"]
    Notes --> Video["知识点微课视频\n多引擎配音 · 声音复刻 · 字幕"]
    Notes --> Graph["四层知识图谱\n树形 / 环形双视图"]
    Notes --> Quiz["智能题库与课程试卷\n5 题型 · AB 卷 · 双向细目表"]
    Video --> Out["一键导出\nWord · Excel · XMind · 超星学习通"]
    Graph --> Out
    Quiz --> Out

    style In fill:#f5f6f7,stroke:#cfd6db,color:#16191b
    style Parse fill:#f5f6f7,stroke:#cfd6db,color:#16191b
    style Notes fill:#ebf7f1,stroke:#1b785c,color:#16191b
    style Video fill:#ffffff,stroke:#1b785c,color:#16191b
    style Graph fill:#ffffff,stroke:#1b785c,color:#16191b
    style Quiz fill:#ffffff,stroke:#1b785c,color:#16191b
    style Out fill:#1c2220,stroke:#1c2220,color:#ffffff
```

针对不同备课习惯，软件提供**两种上手路径**：

<table>
  <tr>
    <td width="50%" valign="top">
      <strong>路径 A · 一键出片（省时高效）</strong><br /><br />
      导入课件 → 在「概览」点击 <code>一键生成到视频</code> → 自动走完解析渲染、讲义讲稿、配音字幕与按知识点切分微课视频全链路，适合快速产出初版微课。
    </td>
    <td width="50%" valign="top">
      <strong>路径 B · 分步精修（严控质量）</strong><br /><br />
      先点 <code>生成讲义与讲稿</code> → 在「课件」与「讲义」编辑器中逐页审校修订、核对「待复核」页与「读音」表 → 定稿后再点 <code>生成音视频</code>，按需继续生成图谱、习题与试卷。
    </td>
  </tr>
</table>

---

## 核心特色与功能

### 六大核心特色

<table>
  <tr>
    <td width="33.3%" valign="top">
      <strong>零环境开箱即用</strong><br /><br />
      Windows 安装包（约 <code>55 MB</code>）内嵌 Python 运行时、PDF 渲染引擎与 FFmpeg，双击安装即用，免管理员权限。
    </td>
    <td width="33.3%" valign="top">
      <strong>本地优先 · 密钥加密</strong><br /><br />
      课件、视频与题库全部落盘本机工作区；API Key 经 Windows <code>DPAPI</code> 系统账户加密存储，界面与日志绝不回显明文。
    </td>
    <td width="33.3%" valign="top">
      <strong>单页精修 · 断点续跑</strong><br /><br />
      支持单页重写讲义、单页重做音视频与历史版本还原；逐页内容指纹缓存确保中断或局部修改零重复计费。
    </td>
  </tr>
  <tr>
    <td width="33.3%" valign="top">
      <strong>专属声音复刻 &amp; 多引擎配音</strong><br /><br />
      支持录制或上传 <code>10~20 秒</code>人声复刻教师本人音色；同时支持阿里云百炼千问 3.1、DeepSeek 与通用 OpenAI 兼容语音服务。
    </td>
    <td width="33.3%" valign="top">
      <strong>五合一极简工作台</strong><br /><br />
      以课件为单一数据源，打通概览、课件与讲义、习题、试卷、知识图谱五大模块，支持温润浅色与深邃黑曜双主题。
    </td>
    <td width="33.3%" valign="top">
      <strong>原生对接超星学习通</strong><br /><br />
      题库与试卷直出学习通官方 <code>20 列</code> Excel 与智能导入 TXT，图谱直出 XMind / 表格，微课视频按知识点或按节打包。
    </td>
  </tr>
</table>

### 浅色与深色双主题工作台

<table>
  <tr>
    <td width="50%" align="center">
      <img src="frontend/screenshots/overview.png" alt="Lectio 浅色主题概览页" width="100%" /><br />
      <sub><strong>温润浅色主题</strong> · 概览工作台（统计卡片、Token 用量、一键生成与导出）</sub>
    </td>
    <td width="50%" align="center">
      <img src="frontend/screenshots/courses-dark.png" alt="Lectio 深色主题概览页" width="100%" /><br />
      <sub><strong>深邃黑曜主题</strong> · 可在「设置 → 外观」切换浅色 / 深色 / 跟随系统</sub>
    </td>
  </tr>
</table>

### 五大工作台模块一览

| 工作台栏位 | 核心能力 | 典型输出 |
| --- | --- | --- |
| **概览** | 章节统计、真实 Token 用量与时长分配；发起「一键生成到视频」「生成讲义与讲稿」「生成音视频」；维护「读音」表与批量下载 | 讲义 / 讲稿（`.docx` / `.md`）、音频包、SRT / VTT 字幕、微课视频包（`.zip`）、整章视频（`.mp4`） |
| **课件 / 讲义** | 「课件」大屏翻页、微课视频与逐页音频播放、按节/知识点/待复核跳转；「编辑讲义」三栏编辑器逐页修订与历史回退 | 精修后的逐页讲义、讲稿、字幕与课件原文（含读图重识）、单页重做音视频 |
| **习题** | 单选 / 多选 / 判断 / 填空 / 简答 5 题型；支持按整章页码或按知识点定量出题；先审核、再离线格式校验并导出 | 学习通 20 列模板（`.xlsx`）、学习通智能导入文本（`.txt`）、通用含页码表格（`.xlsx`） |
| **试卷** | 跨章配置命题蓝图；自动检测库存缺口并支持 `1×/2×/3×` 倍增备题；生成单卷或 A/B 卷（控重题率），支持单题换题改分 | 一键归档包（`.zip`），含学生卷 / 答案解析卷（`.docx`）、双向细目表（`.xlsx`）及学习通导入包 |
| **知识图谱** | 「课程 → 章 → 节 → 知识点」四层脉络，支持树形 / 环形双视图缩放平移、手动编辑知识点与页码、联动预览课件与习题 | XMind 思维导图（`.xmind`）、学习通知识图谱表格（`.xlsx`） |

---

## 快速开始

<table>
  <tr>
    <td width="33.3%" align="center" valign="top">
      <code>STEP 01</code><br />
      <strong>安装并启动</strong><br /><br />
      <sub>双击 <code>Lectio_0.3.4_x64-setup.exe</code> 安装到非系统盘，免装 Python 与 FFmpeg</sub>
    </td>
    <td width="33.3%" align="center" valign="top">
      <code>STEP 02</code><br />
      <strong>完成「初始设置」</strong><br /><br />
      <sub>填入 API Key 测试连通，选好语音合成服务商与授课讲稿风格</sub>
    </td>
    <td width="33.3%" align="center" valign="top">
      <code>STEP 03</code><br />
      <strong>导入课件并生成</strong><br /><br />
      <sub>拖入 PPT / PDF / 图片 / 压缩包，在「概览」一键出片或先生成讲义讲稿</sub>
    </td>
  </tr>
</table>

### 1. 下载并安装软件

前往 [GitHub Releases](https://github.com/jusong1005/teaching-agent-public/releases/latest) 按电脑类型下载对应安装包（3 个版本均已内置 Python 运行时与 FFmpeg，免配环境）：

- **Windows（64 位）**：下载 `Lectio_0.3.4_x64-setup.exe` 双击按简体中文向导安装（当前用户模式，无需管理员权限）。建议选在空间充裕的非系统盘（如 `D:\Lectio`），默认数据目录 `workspace\` 会随安装目录落盘，避免视频占满 C 盘。
- **macOS（Apple Silicon M1/M2/M3/M4 芯片）**：推荐下载 `Lectio_0.3.4_aarch64.pkg`（双击按系统安装向导直接装入「应用程序」），或下载 `Lectio_0.3.4_aarch64.dmg`（打开后将左侧 `Lectio` 拖入右侧 `Applications`）。
- **macOS（2020 年及更早 Intel 芯片）**：推荐下载 `Lectio_0.3.4_x64.pkg`（支持 macOS 11 Big Sur 及以上，双击按向导直接安装），或下载 `Lectio_0.3.4_x64.dmg` 拖入「应用程序」。

> [!IMPORTANT]
> **首次打开的系统安全放行提示**（当前安装包暂未附加商业签名证书）：
> - **Windows**：若弹出 SmartScreen「Windows 已保护你的电脑」，点击「**更多信息**」→「**仍要运行**」即可。
> - **macOS**：首次打开若提示「无法验证开发者」或「已损坏」，前往「**系统设置 → 隐私与安全性**」底部点击「**仍要打开**」，或在终端执行一次 `xattr -cr /Applications/Lectio.app` 即可正常启动。

### 2. 完成「初始设置」

首次启动会自动进入两步「**初始设置**」（后续随时可在左下角「设置 → 模型服务」调整）：

1. **配置讲稿生成（文本与视觉模型）**：在预设列表选择你开通的服务商（阿里云百炼、DeepSeek、Kimi、智谱 GLM、OpenAI、硅基流动或自定义网关），填入 API Key 并保存；软件会自动拉取该 Key 下可用模型，核对「文本模型」与「视觉模型」（含图表/公式的页面需要视觉模型读图）后，点击「**保存并测试**」确认连通。
2. **配置语音合成与讲稿风格**：语音合成可选阿里云百炼（千问 3.1，支持专属声音复刻）、DeepSeek 或支持 `/audio/speech` 的服务商；选定默认「讲稿风格」（自然授课 / 精炼干货 / 启发互动）后，点「**下一步 → 开始使用**」即可进入工作台。

<div align="center">
  <img src="frontend/screenshots/setup.png" alt="初始设置向导界面" width="96%" /><br />
  <sub><em>初始设置第 1 步：可视化配置服务商、文本与视觉模型、推理开关并一键测试连通性</em></sub>
</div>

### 3. 导入课件并做第一次生成

1. 点击左侧栏「**导入课件**」（桌面版直接把文件拖入窗口更省事），导入 `.ppt` / `.pptx` / `.pdf`、多张幻灯片图片或整门课压缩包。
2. 选择归属课程（或新建课程），导入后左侧课程树即出现对应章节，点击即可进入。
3. 在「**概览**」页按需操作：
   - **先审后配**：点「**生成讲义与讲稿**」→ 在「课件」或「讲义」编辑器审校修改 → 再点「**生成音视频**」；
   - **一步出片**：直接点「**一键生成到视频**」，切到左侧「**任务**」页可实时跟踪逐页进度与真实 Token 用量。

---

## 系统要求

| 项目 | 最低 / 推荐要求 | 说明 |
| --- | --- | --- |
| **操作系统** | Windows 10 / 11（64 位）或 macOS 11 Big Sur 及以上（Apple Silicon / Intel） | Windows 依托系统 WebView2；macOS 使用系统原生 WebKit |
| **内存与硬盘** | 内存 ≥ 8 GB · 可用空间 ≥ 2 GB | 若制作多门课程微课视频，建议数据目录所在盘预留 `5~10 GB` 空间 |
| **显卡（GPU）** | **不要求独立显卡** | 内置 FFmpeg 采用静帧高压缩方案在 CPU 上合成视频，普通办公笔记本即可流畅运行 |
| **Office / WPS** | **免装外部软件（开箱即用）** | 内置纯 Python「PPT → PDF → 图片」转换器与 `pypdfium2`，Windows / macOS 均无需安装 Office 或 LibreOffice（Windows 装有已激活 Office / WPS 时自动优先走原生导出） |
| **网络连接** | 调用云端模型与在线配音时联网 | 浏览课件、编辑讲义、审校习题、格式校验、导出文档与重拼视频均可离线完成 |

> [!NOTE]
> **关于课件转换与调用费用的坦诚说明**
> - **零外部依赖转换**：导入 `.pptx`、`.ppt`、`.pdf` 或幻灯片图片均统一走 **PPT → PDF → 图片（`pypdfium2`）** 通道，内嵌纯 Python 高保真转换器（支持母版、渐变文字、玻璃卡片、表格、环形弧与组合图形），macOS 与无 Office 的 Windows 电脑均可开箱即用；Windows 装有已激活的 PowerPoint / WPS 时会自动优先走原生 PDF 导出。
> - **费用说明**：Lectio 软件本身免费且本地运行，不设账号收费。界面中带 `计费` 标记的操作通过你自己的 API Key 直连对应服务商按官方价结算，软件在「概览」与「任务」页如实记录**真实 Token 用量**。

---

## 支持的格式与服务

### 课件导入格式与上限

| 导入类型 | 支持格式 | 状态 | 说明与体积上限 |
| --- | --- | :---: | --- |
| **演示文稿（PPT）** | `.ppt`、`.pptx` | ✅ 已支持 | 自动提取文字层与内容图，统一走「PPT → PDF → 图片」通道（内置纯 Python 转换器兜底，免 Office / 免 LibreOffice）；单文件上限 **`400 MB`** |
| **PDF 课件** | `.pdf` | ✅ 已支持 | 免 Office，由内嵌 `pypdfium2` 直接高清渲染并提取文字层；单文件上限 **`400 MB`** |
| **幻灯片图片** | `.png`、`.jpg`、`.jpeg`、`.webp`、`.bmp` | ✅ 已支持 | 一次多选组为一章，按文件名自然序（`1.png, 2.png, …, 10.png`）自动排序，纯视觉读图生成讲义 |
| **整课压缩包** | `.zip`、`.7z`、`.rar`、`.tar.gz`、`.tgz`、`.tar.bz2`、`.tar.xz` | ✅ 已支持 | 自动拆出包内各章课件并过滤无关文件，默认按包名新建课程；单文件上限 **`400 MB`**，解压上限 **`4000 MB`** |

> [!TIP]
> 选文件时请只选「多张幻灯片图片」或只选「单个 PPT / PDF / 压缩包」，不要混选。桌面端直接拖拽大文件到窗口由本机直拷贝入库，比浏览器上传更快更稳。

### 模型服务商与语音合成引擎

文本模型、视觉模型（读图）与语音合成三路可在「设置 → 模型服务 → 模型分配」自由混搭（例如 DeepSeek 写讲义 + 百炼视觉模型读图 + 千问 3.1 配音）：

<details open>
<summary><strong>查看内置预设大模型服务商（6 家官方预设 + 任意 OpenAI 兼容网关）</strong></summary>

| 服务商 | 预设文本模型 | 预设视觉模型 | 特点说明 |
| --- | --- | --- | --- |
| **阿里云百炼（DashScope）** | `qwen-plus` / `qwen-max` / `qwen-turbo` | `qwen-vl-max` / `qwen-vl-plus` | 一把 Key 同时支持文本、视觉、千问 3.1 语音与「我的声音」声音复刻 |
| **DeepSeek** | `deepseek-flash` / `deepseek-v4-pro` | `deepseek-flash` | 新建默认关闭「推理」，避免推理 token 耗时耗费，生成讲义速度大幅提升 |
| **月之暗面 Kimi** | `moonshot-v1-32k` / `moonshot-v1-128k` | `moonshot-v1-8k-vision-preview` | 长上下文支持良好 |
| **智谱 GLM** | `glm-4-plus` / `glm-4-flash` | `glm-4v-plus` | 同时支持配置 `glm-tts` 语音合成 |
| **OpenAI** | `gpt-4.1-mini` / `gpt-4o-mini` | `gpt-4.1-mini` / `gpt-4o` | 同时支持 `gpt-4o-mini-tts` / `tts-1` / `tts-1-hd` |
| **硅基流动 SiliconFlow** | `Qwen/Qwen3-32B` / `deepseek-ai/DeepSeek-V3` | `Qwen/Qwen2.5-VL-72B-Instruct` | 同时支持 `FunAudioLLM/CosyVoice2-0.5B` 等语音模型 |
| **自建 / 中转网关** | 自定义输入或自动拉取 | 自定义输入或自动拉取 | 兼容标准 `/chat/completions` 与可选 `/audio/speech` 接口 |

</details>

<details open>
<summary><strong>查看支持的语音合成引擎与音色</strong></summary>

| 语音引擎 | 内置精选音色 | 特色说明 |
| --- | --- | --- |
| **阿里云百炼 · 千问语音合成 3.1**（`qwen-audio-3.1-tts-flash`） | 龙书、龙小淳、许南川、龙安欢、龙安灵心、龙橙、龙婉、龙安洋（8 种） | 自然度高，支持语速微调与「**我的声音**」专属声音复刻 |
| **DeepSeek 语音合成**（`deepseek-tts`） | DeepSeek 女声（`stella`）、DeepSeek 男声（`tide`） | 与 DeepSeek 文本共用同一把 Key |
| **OpenAI 兼容语音**（`/audio/speech`） | OpenAI / 智谱 GLM / 硅基流动 CosyVoice2 音色 | 在服务商填写「语音模型」字段即可自动启用 |

</details>

<table>
  <tr>
    <td width="50%" align="center">
      <img src="frontend/screenshots/provider-roles.png" alt="模型分配与默认音色配置" width="100%" /><br />
      <sub><strong>模型分配</strong> · 文本 / 视觉 / 语音三路独立指定，支持现场试听音色</sub>
    </td>
    <td width="50%" align="center">
      <img src="frontend/screenshots/voice-clone.png" alt="专属声音复刻我的声音管理" width="100%" /><br />
      <sub><strong>我的声音</strong> · 录制或上传 10~20 秒清晰人声，复刻个人专属授课音色</sub>
    </td>
  </tr>
</table>

---

## 详细使用教程

### 1. 课件导入与课程管理

- **分层组织**：左侧课程树按「**课程 → 章**」管理。整课压缩包默认按包名新建一门课程并自动拆出全部章节；右键可重命名、移动归属课程或删除本章（删除课程分组仅解绑，章节自动移入「未归类」不丢文件）。
- **导入即看**：导入后后台自动排队渲染幻灯片画面，不用等生成讲义即可先在「课件」页签浏览全部课件页。

### 2. 生成讲义、讲稿与微课视频

进入章节「**概览**」页，展开「参数设置」可按教学目标灵活定制：

- **分段与时长控制**：
  - **按知识点（默认，推荐做微课）**：自动按知识图谱切分为多段独立微课短视频。默认 `单知识点下限 1 分钟`（填 `0` 不合并短知识点）、`单知识点上限 3 分钟`，不限制整章总时长。
  - **按节（如 1.1） / 按小节（如 1.1.1）**：适合按传统课时控时，可设置「整章上限」（默认 `45 分钟`）与「单节上限」。
  - **不凑字数原则**：时长为**上限**而非凑字指标，讲稿紧扣课件真实内容讲透即止；默认标准语速 `244 字/分钟`，音频合成后可对照「实测语速」微调。
- **授课风格与统一提示词**：在「设置 → 模型服务 → 讲稿风格」可选「自然授课（默认）」「精炼干货」「启发互动」，并支持追加全站统一自定义提示词（上限 `1500` 字）。
- **智能视觉分流 & 质量检查**：文字量 `< 60 字` 或含图表/公式/示意图的页面自动走「视觉模型」读图，其余页面走「文本模型」；开启「质量检查」自动汇总「待复核清单」。
- **专有名词「读音」校对**：点击「**读音**」自动扫描本章英文缩写、符号与易错术语，可自定义读法并试听——**只影响音频朗读，视频字幕仍完整保留原文**。
- **视频高级选项**：支持勾选「**视频顶部标题条**」（画面顶部叠加章节与当前知识点名）与「**合并整章视频**」（额外合并单文件 `video.mp4`）；默认 `5 fps` 静帧高压缩并同步输出句级 SRT / VTT 字幕。

### 3. 课件审校与三栏讲义编辑

- **「课件」页签巡检**：左侧「章节目录」按节/知识点与「待复核」定位页面；中间大屏可在「微课视频」与「课件页图」间一键切换，支持播放微课、逐页听音与打包下载；右侧实时对照讲义、讲稿与课件原文。
- **「讲义」三栏编辑器精修**（点击「编辑讲义」进入）：
  - **左栏**：真实页码缩略图，一键筛选「仅看待复核」；
  - **中栏**：幻灯片高清预览、试听本页音频与快捷生成栏；
  - **右栏**（分隔线可拖拽调宽）：提供「**讲义 / 讲稿 / 字幕 / 课件原文**」四页签及「编辑 / 预览」切换，保存讲义默认勾选「同步更新讲稿」；
  - **精准单页操作**：支持「**重新生成本页**」（只重写这一页）、「**课件原文 → 重新识别本页**」（文件提取 / 读图模型识别）、「**重新合成本页**」（仅重做该页音频与分页片段，其余页复用缓存），以及「**历史版本**」预览与可逆还原。

<div align="center">
  <img src="frontend/screenshots/slides.png" alt="三栏讲义与口播讲稿编辑器" width="96%" /><br />
  <sub><em>三栏讲义与讲稿编辑器：左侧页码缩略图，中间幻灯片与音频试听，右侧同步编辑讲义 / 口播讲稿 / 字幕 / 课件原文</em></sub>
</div>

#### 常用快捷键

| 范围 | 快捷键 | 功能 |
| --- | --- | --- |
| **全局** | <kbd>Ctrl</kbd> + <kbd>K</kbd> | 打开命令搜索（快速跳转页面、课程、讲义页） |
| **全局** | <kbd>Ctrl</kbd> + <kbd>1</kbd> ~ <kbd>3</kbd> | 切换一级页面 |
| **全局** | <kbd>Ctrl</kbd> + <kbd>,</kbd> | 打开「设置」 |
| **课件 / 讲义** | <kbd>←</kbd> / <kbd>→</kbd> | 切换上一页 / 下一页 |
| **讲义编辑** | <kbd>Ctrl</kbd> + <kbd>S</kbd> | 保存当前讲义或讲稿 |
| **讲义编辑** | <kbd>Ctrl</kbd> + <kbd>Enter</kbd> | 重新合成本页音频 |
| **讲义编辑** | <kbd>Ctrl</kbd> + <kbd>Shift</kbd> + <kbd>V</kbd> | 重新生成视频 |

### 4. 专属声音复刻（「我的声音」）

用**教师本人的真实声音**自动播讲整套微课视频：

1. **前提**：在「设置 → 模型服务 → 模型分配」将语音合成设为 **阿里云百炼（千问语音合成 3.1）** 并配置有效 API Key。
2. **准备样本**：进入「设置 → 模型服务 → **我的声音**」（或音色旁「复刻我的声音」入口），准备 **10~20 秒**安静环境下的清晰人声：
   - **现场录音**：按内置教学示例句自然朗读（最少 3 秒、最长 55 秒，距麦 15~20 cm 效果最佳）；
   - **上传音视频**：支持 `.wav` / `.mp3` / `.m4a` / `.aac` / `.ogg` / `.opus` / `.flac` / `.webm` / `.mp4` / `.mov`。
3. **提交与管理**：回放确认无杂音后命名并提交，勾选「设为默认音色」即可用于全课微课合成；支持跨机云端同步、重命名与删除（删除云端音色不影响本地已生成的历史音频）。

### 5. 课程知识图谱

进入「**知识图谱**」页签，自动构建「**课程 → 章 → 节 → 知识点**」四层知识脉络：

- **树形 / 环形双视图**：左上角一键切换布局，支持滚轮缩放与拖动平移；
- **全链路联动**：点击任意知识点，右侧同步呈现简介、对应课件页预览、对应微课视频与关联习题；
- **手工精调与导出**：点击「编辑知识点」可调整名称、简介与页码区间（如 `4-7, 9`，越界实时标红）；支持按本章或整门课导出 **XMind（`.xmind`）** 与 **学习通知识图谱表格（`.xlsx`）**。

<table>
  <tr>
    <td width="50%" align="center">
      <img src="frontend/screenshots/graph.png" alt="知识图谱树形视图" width="100%" /><br />
      <sub><strong>树形视图</strong> · 从左向右清晰展现章 → 节 → 知识点层级结构</sub>
    </td>
    <td width="50%" align="center">
      <img src="frontend/screenshots/graph-radial.png" alt="知识图谱环形视图" width="100%" /><br />
      <sub><strong>环形视图</strong> · 中心辐射全景展开，适合整课知识结构展示</sub>
    </td>
  </tr>
</table>

### 6. 智能题库与学习通导入

进入「**习题**」页签，按单章或全课出题、审核与导出：

1. **五题型定量命题**：支持 **单选、多选、判断、填空、简答**，可选「按整章/页码出题」或「按知识点定量出题」（单次最多 `120` 道），自动跳过封面/目录、去重并关联知识图谱。
2. **先审核、后导出**：AI 生成的题目默认标为「未审核」，点击左侧题目可在右侧并排预览对应幻灯片与讲义原页；审核通过后标为「已审核」。
3. **零成本离线格式校验**：导出前点「**格式校验**」，按超星学习通规范逐题拦截选项不全、多选异常、填空缺空位或题干残留“第 N 页”等常见问题。
4. **三种导出格式**（仅含已审核题）：
   - **导出学习通 Excel**：超星学习通官方 **20 列模板（`.xlsx`）** → 学习通「题库 → 批量导入 → 模板导入」；
   - **智能导入文本（`.txt`）**：直接粘贴至学习通「题库 → 批量导入 → 智能导入」；
   - **通用表格·含页码（`.xlsx`）**：保留讲义页码溯源，便于教研内部审阅。

<div align="center">
  <img src="frontend/screenshots/exercises.png" alt="智能题库与右侧课件并排预览" width="96%" /><br />
  <sub><em>智能题库：按知识点筛选、审核状态管理、离线格式校验、学习通导出，右侧实时并排预览讲义与课件原页</em></sub>
</div>

### 7. 课程级试卷与任务监控

- **课程级组卷（「试卷」页签）**：跨章配置卷面与各题型分值蓝图 → 实时检测库存缺口（如 `缺 6 道`）并支持一键补题或 `1× / 2× / 3×` **倍增备题**（用于学习通随机抽卷）→ 生成 **单卷** 或 **A/B 两套卷**（支持控制两卷重复率）→ 支持编辑卷头、单题换题改分 → 一键「**导出归档包（`.zip`）**」或单项导出学生卷（`.docx`）、答案解析卷（`.docx`）、双向细目表（`.xlsx`）与学习通导入包。
- **任务中心（「任务」页）**：集中监控进行中/已完成/已停止/失败任务，实时展示逐页进度、耗时与**真实输入 / 输出 Token 用量**，一键查看或定位任务日志。

<table>
  <tr>
    <td width="50%" align="center">
      <img src="frontend/screenshots/exams.png" alt="课程级试卷与 AB 卷组卷导出" width="100%" /><br />
      <sub><strong>课程试卷</strong> · 自动组出单卷 / AB 卷，支持单题换题改分与导出 Word、双向细目表及学习通导入包</sub>
    </td>
    <td width="50%" align="center">
      <img src="frontend/screenshots/tasks.png" alt="任务中心与真实 Token 用量" width="100%" /><br />
      <sub><strong>任务中心</strong> · 任务状态筛选、逐页进度、真实 Token 账本与日志排查</sub>
    </td>
  </tr>
</table>

---

## 输出文件与数据目录

### 教学资源导出对照表

| 资源类型 | 导出入口 | 导出格式 | 适用去向 |
| --- | --- | --- | --- |
| **讲义 / 讲稿** | 概览 → 输出文件 | `.docx`、`.md` | 课程讲义打印、教学归档、个人备课稿 |
| **微课视频** | 概览 / 课件页签 | 单段 `.mp4`、一键打包微课 `.zip`、按节打包（学习通）`.zip`、整章 `.mp4` | 上传超星学习通章节任务点、智慧树、雨课堂 |
| **音频与字幕** | 概览 → 输出文件 | 音频包（`.zip`）、`.srt`、`.vtt` | 视频二次剪辑、课程播客、字幕微调 |
| **知识图谱** | 知识图谱 → 导出 | `.xmind`、`.xlsx` | XMind 思维导图浏览、导入超星学习通知识图谱 |
| **智能题库** | 习题 → 导出 | 学习通 20 列 `.xlsx`、智能导入 `.txt`、通用含页码 `.xlsx` | 超星学习通批量导入、教研组审阅 |
| **课程试卷** | 试卷 → 归档包 / 单项导出 | `.zip`（含学生卷/答案卷 `.docx`、双向细目表 `.xlsx`、学习通包） | 线下考试印刷、教务归档、学习通在线考试 |

### 本机工作区目录结构

安装版默认将所有课件、生成结果与状态库保存在 `<安装目录>\workspace\`（若安装目录不可写则回退至 `%LOCALAPPDATA%\Lectio\workspace`）：

```text
workspace/
├── data/
│   └── imported/                导入的原始课件与解压后的各章文件
├── output/
│   └── <章节名>/
│       ├── notes.md             整章讲义（notes/ 存放逐页讲义）
│       ├── 讲稿.md               整章口播讲稿（讲稿/ 存放逐页讲稿）
│       ├── 知识点.json           本章知识图谱与节/知识点页码映射
│       ├── 读音.json             本章已确认的专有名词读音替换表
│       ├── 习题.json             本章题库与审核状态
│       ├── audio/               逐页 MP3 音频与音频清单
│       ├── subtitle/            逐页与整章 SRT / VTT 字幕
│       ├── clips/               逐页分页视频片段（局部重合成缓存）
│       ├── videos/              按知识点切分的微课视频与视频清单
│       ├── 待复核清单.md          质量检查发现的需关注页面
│       └── 时长表.md             分节/分知识点预计与实测时长统计
├── .state/
│   └── agent.db                 SQLite 状态库（任务记录、Token 账本、DPAPI 加密 Key）
└── .work/
    ├── courses.json             课程与章节分组目录
    ├── desktop-backend.log      安装版本机服务运行日志
    └── jobs/                    每次后台任务的详细日志（<任务ID>.log）
```

> [!TIP]
> **导出位置与目录迁移**：桌面端首次导出时会弹窗记住你的「导出位置」，随时可在「设置 → 数据目录」更改或一键打开文件夹。若磁盘空间不足，在没有运行中任务时点「设置 → 数据目录 → 更改…」即可整库迁移（同分区秒移，跨分区完整复制，失败自动回滚不丢数据）。

---

## 更新与卸载

<table>
  <tr>
    <td width="33.3%" valign="top">
      <strong>自动更新与覆盖升级</strong><br /><br />
      软件会自动检测新版本，支持顶栏胶囊或「设置 → 关于 → 检查更新」一键后台下载并重启升级，也可直接双击新版安装包覆盖安装；所有课程、课件、微课视频与 API Key 配置完整保留。
    </td>
    <td width="33.3%" valign="top">
      <strong>迁移到另一台电脑</strong><br /><br />
      关闭软件 → 完整拷贝 <code>workspace\</code> 到新电脑 → 在新电脑「设置 → 数据目录 → 更改…」指向该目录即可恢复全部课程，随后重新填入一次 API Key。
    </td>
    <td width="33.3%" valign="top">
      <strong>常规卸载 vs 彻底清理</strong><br /><br />
      默认卸载<strong>完整保留</strong> <code>workspace\</code> 数据；仅在卸载向导主动勾选「删除应用数据」时才清理默认目录（手动迁移的自定义目录不会被误删）。
    </td>
  </tr>
</table>

---

## 常见问题

#### 安装、隐私与环境

<details>
<summary><strong>1. 需要会编程，或者自己安装 Python、FFmpeg 吗？</strong></summary>

不需要。Windows 安装包已内置 Python 运行时、PDF 渲染引擎与 FFmpeg，双击安装即可使用，全程图形界面操作。

</details>

<details>
<summary><strong>2. 我的课件、生成的视频和 API Key 会上传到 Lectio 的服务器吗？</strong></summary>

不会。Lectio 是纯本地运行的桌面软件，不设账号系统，也没有中转服务器：课件、讲义、音视频与题库全部存于本机数据目录；API Key 经 Windows 系统账户（DPAPI）加密后仅存于本地数据库；只有在点击「生成」或「测试连接」时才会直连你自行配置的大模型 / 语音服务商接口。

</details>

<details>
<summary><strong>3. 电脑上没装 Microsoft Office 或 WPS 能用吗？</strong></summary>

可以，**完全不需要安装 Office、WPS 或 LibreOffice**。Lectio 已内置纯 Python「PPT → PDF → 图片」高保真转换器与 `pypdfium2` 引擎，无论在 Windows 还是 macOS 上直接导入 `.pptx`、`.ppt`、`.pdf` 或幻灯片图片均可开箱即用；若 Windows 电脑装有已激活的 PowerPoint 或 WPS，会自动优先调用原生接口提速。

</details>

<details>
<summary><strong>4. 卸载软件、覆盖升级或换电脑时，我的课件和视频会丢吗？</strong></summary>

默认不会。覆盖升级和常规卸载都会完整保留 `workspace\` 中的全部数据；换电脑时只需将整个数据目录拷贝过去并在「设置 → 数据目录 → 更改…」切换接管（重填一次 API Key 即可）。

</details>

#### 模型、配音与微课生成

<details>
<summary><strong>5. 文本、视觉、语音模型怎么搭配既好用又省钱？</strong></summary>

- **省心全能**：只配一把**阿里云百炼** Key，文本用 `qwen-plus`、视觉用 `qwen-vl-max`、语音用千问 3.1（还能复刻自己的声音）；
- **高性价比**：讲稿生成用 **DeepSeek**（新建默认已关推理，快且省），语音可选 DeepSeek 语音合成或千问 3.1；含复杂图表/公式时，视觉任务可单独指定多模态模型。

</details>

<details>
<summary><strong>6. 生成到一半不小心关掉软件、断网或点了停止，前面的进度会白费吗？</strong></summary>

不会。运行中点关闭按钮会弹出保护提示，支持「**隐藏到托盘**」后台继续生成；即使中途停止或断网，已完成页面均按内容指纹保存在本地缓存中，重新发起同一任务会自动跳过已完成页（零重复调用），从断点继续。

</details>

<details>
<summary><strong>7. 发现某几页讲义或口播有瑕疵，需要整章重新生成吗？</strong></summary>

不需要。进入「讲义」三栏编辑器切到对应页，可直接修改保存（<kbd>Ctrl</kbd> + <kbd>S</kbd>），或点「**重新生成本页**」单独重写；改完讲稿后点「**重新合成本页**」（<kbd>Ctrl</kbd> + <kbd>Enter</kbd>）只重做这一页音视频，其余未改动页自动复用缓存。

</details>

<details>
<summary><strong>8. 为什么按知识点生成微课时，看不到「整章目标时长」设置？</strong></summary>

按知识点分段是为了产出适合线上平台播放的短小微课（默认每段 `1~3 分钟`），整章总时长取决于实际知识点数量，因此不强制限制整章时长。若需按 45 分钟一堂课总时长控时，将分组方式改为「按节」或「按小节」即可设置「整章上限」。

</details>

<details>
<summary><strong>9. 英文缩写、专业术语或符号被配音念错了怎么办？</strong></summary>

点击「概览」或编辑器底栏的「**读音**」，软件会自动扫描本章讲稿中的英文缩写与特殊写法。填写期望读法并试听确认后重新合成音频即可。**读音替换只改变朗读发音，不会改动讲义和视频字幕上的原文。**

</details>

<details>
<summary><strong>10. 专属声音复刻（「我的声音」）需要什么条件？支持哪些格式？</strong></summary>

当前依托**阿里云百炼千问语音合成 3.1**，需配置百炼 API Key 并将语音合成设为阿里云百炼。录音或上传文件建议 **10~20 秒**安静环境清晰人声，上传支持 `.wav` / `.mp3` / `.m4a` / `.aac` / `.ogg` / `.opus` / `.flac` / `.webm` / `.mp4` / `.mov`。

</details>

#### 题库、试卷与超星学习通导入

<details>
<summary><strong>11. 为什么习题页的「导出学习通 Excel」按钮是灰色的？</strong></summary>

这是防误导出保护机制。AI 刚生成的题目默认处于「**未审核**」状态，必须先审阅并将至少 1 道题标为「**已审核**」后，导出按钮才会启用，且导出文件只包含已审核题目。

</details>

<details>
<summary><strong>12. 导出的题库、试卷、知识图谱和视频怎么放进超星学习通？</strong></summary>

- **题库 / 试卷**：在学习通进入「题库 → 批量导入」，选「模板导入」上传 20 列 `.xlsx`，或选「智能导入」直接粘贴 `.txt` 文本；
- **知识图谱**：导出「学习通知识图谱表格（`.xlsx`）」导入学习通知识图谱模块；
- **微课视频**：下载「一键打包微课（`.zip`）」或「按节打包（学习通）」，解压后上传至学习通对应章节任务点。

</details>

<details>
<summary><strong>13. 试卷题库缺口怎么快速补齐？可以准备多套随机抽卷吗？</strong></summary>

在「试卷」页配好蓝图后，若库存不足会直接提示缺口题量并支持一键补题；如需在学习通开启随机抽卷，可使用 **`1× / 2× / 3×` 倍增备题** 批量扩充题库，新题会在习题页置顶标出，审核后即可回到试卷继续组卷。

</details>

---

## 故障排查

| 常见问题现象 | 可能原因 | 解决办法 |
| --- | --- | --- |
| **SmartScreen 或杀毒软件拦截** | 安装包暂未接入商业代码签名证书 | SmartScreen 点「更多信息 → 仍要运行」；若被杀毒软件隔离，将 `Lectio.exe` 与安装目录加入信任区 |
| **测试连接失败 / `401` / 余额不足 / 超时** | Base URL 缺失 `/v1`、Key 填错或账户欠费 | 进入「设置 → 模型服务」核对地址与 Key，点「保存并测试」查看文本 / 视觉 / 语音分路诊断结论 |
| **含图表/公式页面读图失败或报错** | 「视觉模型」误选了纯文本模型 | 在下拉框改选多模态视觉模型（如 `qwen-vl-max`、`glm-4v-plus`、`gpt-4o`），再对异常页点「重新识别本页 → 读图模型识别」 |
| **导入 `.ppt` / `.pptx` 出现异常** | 文件损坏或被加密保护 | 若原文件设有打开密码，请先解除保护或导出为 `.pdf` 后导入；正常文件无需安装 Office / LibreOffice |
| **改了讲稿但视频还是旧声音** | 修改讲稿后尚未重新合成该页音视频 | 在编辑器点「重新合成本页」（<kbd>Ctrl</kbd> + <kbd>Enter</kbd>）或在概览点「重新生成音视频」（未改页自动复用缓存） |
| **无法更改数据目录** | 后台仍有生成任务正在运行 | 等待任务完成或在「任务」页停止后再迁移数据目录 |

#### 日志文件位置（排查与反馈用）

在「任务」页点开失败任务的「查看日志」通常会直接给出中文原因诊断；如需完整日志发给维护者，可按以下路径获取（日志不含 API Key 明文）：

| 日志类型 | 本机路径 |
| --- | --- |
| **桌面壳日志** | `%LOCALAPPDATA%\com.lectio.desktop\logs\` |
| **本机服务日志** | `<数据目录>\.work\desktop-backend.log`（上次运行保留为 `.prev.log`） |
| **单次任务日志** | `<数据目录>\.work\jobs\<任务ID>.log` |

---

## 更新日志与反馈

### 版本记录

- **`v0.3.4`**（当前版本）
  - **新增「AI 备课共创助手」与 `@` 上下文多选**：右侧可停靠/可拉宽抽屉（`Ctrl+J` 随时唤起），支持通过 `@` 连续多选知识点、课件页、章节与已有习题（自动折叠省空间），内置 **自由提问 / 改写讲稿 / 出题草稿** 三模式，支持助手内临时切换模型与个人提示词模板库（JSON 导入导出共享）；
  - **讲稿去防御性精简升级 & 改写预览落盘**：重构口播讲稿与控时提示词，大幅消除防御性套话与重复铺垫；支持逐页对比预览后一键写回讲稿/讲义（写回前自动备份原稿），并在课件编辑器新增**划词局部 AI 精修**；
  - **支持自定义出题风格与知识图谱 AI 节点编辑**：出题新增「标准教学 / 接地气实用 / 研究生拔高 / 排坑易错」风格预设与教师自定义命题要求，草稿题支持勾选一键入库；知识图谱支持选中知识点或小节后由 AI 拆分、深化或拓展节点（双栏对比预览后写回）；
  - **习题页课件预览可收起/展开**：工具栏新增高对比「显示课件预览 / 隐藏预览」开关及右侧竖向「课件预览」快捷拉手，窄屏与打开 AI 助手时自动避让腾出阅题空间。
- **`v0.3.3`**
  - **模型配置全面拆分**：初始引导与「设置 → 模型服务」均拆分为完全独立的「文本与视觉」（默认推荐 **DeepSeek**）和「语音合成」（默认推荐 **阿里云百炼千问 3.1**，并列免 Key 微软免费语音 `edge-tts`），选中即生效，支持同服务商密钥自动复用、按模块独立测试与单独指定视觉服务商；
  - **修复视觉探测误报**：将视觉探针 PNG 调整为 64×64（满足千问 VL 最小边长要求），解决 `qwen-vl-max` 连通测试误报「视觉模型名不对」的问题，同时修复保存 Key 与配置同步时的跨角色覆盖；
  - **修复桌面端弹窗拖放冲突与 macOS 麦克风权限**：「复刻我的声音」与「导入课件」弹窗打开时自动接管原生拖拽，解决拖入音频样本被误判为课件导入的问题；补充 macOS `Info.plist` 麦克风权限声明以支持现场录音。
- **`v0.3.2`**
  - 新增 **macOS 双架构原生桌面端**（Apple Silicon M1–M4 + Intel x64，`.pkg` 直接安装向导与 `.dmg` 映像）：原生红绿灯标题栏与 macOS 快捷键适配、独立 Python SSL 根证书自动注入与 ad-hoc 深度签名；
  - 全面切换为 **免 Office / 免 LibreOffice 的「PPT → PDF → 图片」全平台统一通道**：内置纯 Python 高保真 `PPTX/PPT → PDF` 转换器（还原母版、线性渐变文字与玻璃卡片、环形弧/多边形矢量图、表格与内嵌图片），彻底移除渲染引擎弹窗拦截；
  - 新增**应用内自动更新**（`tauri-plugin-updater`）：启动后静默探新版本，支持顶栏新版本胶囊与「设置 → 关于 → 检查更新」后台边备课边下载、Ed25519 签名校验、运行中任务防误断提醒及一键重启升级；
  - 强化失败页提示与一键自动重试机制（概览页醒目红条提示失败页数与原因、点重新生成自动重跑失败页并复用成功页缓存），修复 macOS WebKit 下微课视频未播放前黑屏问题，并加固 Windows NSIS 覆盖升级防占用机制。
- **`v0.3.1`**
  - 全面升级五题型命题、知识点挂标、独立解析重写、知识点抽取、图像转写等 13 个核心提示词；
  - 新增题干自包含检查、去草稿独白与判断题自洽校验、防模板扎堆剪枝重试、近似去重与纯 Python 客观题沙箱验题护栏；
  - 优化多行题干与分段解析在前端页面及导出 Word 试卷中的换行排版，完善面向教师的图文使用指南。
- **`v0.3.0`**
  - 新增「**我的声音**」专属声音复刻（支持 10~20 秒现场录音或音视频上传，基于阿里云百炼千问 3.1）；
  - 新增通用 OpenAI 兼容语音合成（智谱 GLM-TTS、OpenAI、硅基流动 CosyVoice2 等）；
  - 全新无框极简工作台并统一深浅双主题，精修四层知识图谱双视图字宽与布局，学习通题库模板同步至官方 20 列规范；
  - 概览与任务中心全面改用**真实 Token 用量**统计。
- **`v0.2.0`**
  - 支持 `.pdf` 免 Office 直导渲染、多张幻灯片图片组章与 `.zip`/`.7z`/`.rar`/`.tar.gz` 整课压缩包自动拆章；
  - 落地课程级试卷（单卷 / A·B 卷、缺口检测与倍增备题、全套归档导出）与「导入即看」、课件原文重识、三栏讲义编辑器及安全数据目录迁移。

### 反馈与联系

如遇文档未涵盖的问题或有功能建议，欢迎联系项目维护团队或指导老师；反馈时请附上：

1. **软件版本号**（在「设置 → 关于」查看，如 `v0.3.4`）；
2. **问题现象与报错截图**；
3. 若涉及任务失败，请附带 `<数据目录>\.work\jobs\<任务ID>.log` 末尾日志。

---

## 开发者与命令行说明

> [!NOTE]
> 本节仅面向参与源码开发、自行构建 Windows 安装包或需要命令行批处理的技术人员；普通教师直接使用安装包即可。

<details>
<summary><strong>展开查看：源码启动、打包构建、CLI 批处理与离线质量门禁命令</strong></summary>

#### 技术架构

Lectio 采用 **桌面壳（Tauri 2 / Rust） + 前端界面（Vue 3 + TypeScript + Element Plus） + 本机后端（Python 3.11+ / Flask + 标准库优先核心引擎）** 三层解耦架构，同一套后端内核同时支撑桌面端 Sidecar 服务与独立命令行（CLI）。

#### 1. 运行或构建桌面端（Windows / macOS）

需 Node.js ≥ 20、Python ≥ 3.11、Rust 工具链（Windows 另需 VS 2022 Build Tools C++ 工具集，macOS 需 Xcode Command Line Tools）：

```powershell
# Windows
cd desktop
.\dev.cmd      # 开发态一键启动
.\build.cmd    # 构建安装包至 desktop/src-tauri/target/release/bundle/nsis/
```

```bash
# macOS（同时产出 .pkg 直接安装向导包与 .dmg 拖拽引导映像）
cd desktop
bash build.sh  # 产物位于 desktop/dist-macos/
```

#### 2. 前后端分离开发（浏览器访问）

```powershell
pip install -r backend/requirements.txt
python -m backend.server          # 本机服务 http://127.0.0.1:8765

cd frontend
npm install && npm run dev        # 前端页面 http://localhost:5173
```

#### 3. 独立命令行（CLI）批处理

```powershell
# 文本预检（离线运行，不消耗模型额度）
python -m backend.cli --ppt "你的课件.pptx" --dry-run

# 完整生成讲义、讲稿、知识点微课视频与字幕
$env:DASHSCOPE_API_KEY = "sk-your-key"
python -m backend.cli --ppt "你的课件.pptx" --quality-check --tts --video --title-bar
```

#### 4. 离线质量检查与测试（不联网、不消耗模型额度）

```powershell
python scripts/check.py           # 密钥扫描 + Python 后端测试 + 前端类型检查与构建
cd desktop/src-tauri && cargo test
```

</details>

### 子模块文档导航

| 文档 | 说明 |
| --- | --- |
| [desktop/README.md](desktop/README.md) | Tauri 2 桌面壳：Sidecar 生命周期、打包构建、代码签名与数据目录迁移 |
| [frontend/README.md](frontend/README.md) | Vue 3 前端：工作台视图、状态管理、桌面桥接与界面用词规范 |
| [backend/README.md](backend/README.md) | Python 后端：流水线、完整 CLI 参数、本机 HTTP API 与测试说明 |
| [assets/README.md](assets/README.md) | 运行时静态资源（发音替换表、平台模板）与合规说明 |
| [assets/xuexitong/README.md](assets/xuexitong/README.md) | 超星学习通题库模板与智能导入格式规范 |
| [scripts/README.md](scripts/README.md) | 密钥门禁（`check.py`）与辅助开发脚本说明 |

---

<div align="center">
  <sub><strong>Lectio</strong> · 本地优先的微课教学智能体工作台 &nbsp;·&nbsp; <a href="#top">↑ 返回顶部</a></sub>
</div>
