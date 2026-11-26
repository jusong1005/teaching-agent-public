# 前端（Vue 3 + TypeScript + Element Plus）

Lectio 前端同时运行于**浏览器开发模式**与 **Tauri 2 Windows 桌面端**，两套环境共享同一份代码与视觉规范。所有业务数据均直接来自本机后端 API（`backend/server.py`），不依赖任何静态模拟数据。

---

## 技术栈

| 类别 | 选型 |
| --- | --- |
| 框架与构建 | Vue 3.5 + TypeScript 5.9 + Vite 8 + `vue-tsc` |
| 状态与路由 | Pinia 4 + Vue Router 5（`createWebHashHistory`，兼容 Tauri 离线打包） |
| UI 与图标 | Element Plus 2.14 + `lucide-vue-next` |
| 桌面端能力 | `@tauri-apps/api`、`plugin-clipboard-manager`、`plugin-dialog`、`plugin-opener` |

---

## 常用脚本

```powershell
cd 代码/frontend
npm install

npm run dev         # 启动 Vite 开发服务器（http://localhost:5173）
npm run typecheck   # 仅运行 TypeScript 类型检查（vue-tsc -b）
npm run build       # 类型检查 + 生产构建，产物输出至 dist/
npm run preview     # 本地预览生产构建结果
npm run check:ui    # 无头浏览器 UI 回归检查（后端未启动时自动优雅跳过）
```

> 界面文案规范与统一术语请参考同目录的 [UI用词表.md](UI用词表.md)。

---

## 目录结构

```text
frontend/
├── index.html
├── package.json
├── scripts/                         无头浏览器 UI 回归与验证脚本
└── src/
    ├── main.ts / App.vue            应用入口、全局窗口框架与快捷键
    ├── api/
    │   └── client.ts                本机 API 客户端（自动识别桌面端注入端口）
    ├── config/
    │   └── providers.ts             服务商预设、模型角色与测试状态格式化
    ├── router/
    │   └── index.ts                 Hash 路由定义与历史路径兼容重定向
    ├── stores/
    │   ├── live.ts                  课程/章节目录、产物详情、任务轮询与缓存版本控制
    │   ├── providers.ts             服务商、默认音色、讲稿风格与初始设置状态同步
    │   └── ui.ts                    主题（浅色/深色）、全局布局与提示状态
    ├── views/
    │   ├── CoursesView.vue          课程主工作台（概览 / 课件 / 习题 / 试卷 / 知识图谱 / 教学配套）
    │   ├── SlideEditorView.vue      三栏讲义与口播讲稿编辑器
    │   ├── TaskCenterView.vue       后台任务列表、实时日志与成本/进度跟踪
    │   ├── SettingsView.vue         服务商与 Key、默认音色、讲稿风格、数据目录与导出位置
    │   ├── SetupView.vue            首次启动引导向导
    │   └── NotFoundView.vue         404 路由回退页面
    ├── components/
    │   ├── IconRail.vue             左侧主导航（可折叠课程树 + 章节 PPT 子目录 + 右键菜单）
    │   ├── TitleBar.vue             自绘标题栏（桌面端显示最小化/最大化/关闭按钮及运行中任务胶囊）
    │   ├── ShellPage.vue            通用工作台容器（主区 + 可选侧栏）
    │   ├── ImportCoursewareDialog.vue  导入本地 .ppt/.pptx/.pdf/.zip 并可选立即生成
    │   ├── ReadingsDialog.vue       章节读音表编辑与音色试听弹窗
    │   ├── AddProviderDialog.vue / ProviderForm.vue / VoicePreviewButton.vue
    │   ├── CommandPalette.vue / ContextMenu.vue / StatCard.vue / SectionCard.vue / ...
    │   └── course/
    │       ├── ChapterOverview.vue  概览：KPI 指标、一键生成/生成音视频、时长分布与微课视频管理
    │       ├── SlidesPane.vue       课件：大屏幻灯片预览、滚轮翻页、视频/音频播放、讲义/讲稿/原文对照
    │       ├── PagePreview.vue      复用型并排课件预览卡片（用于习题、知识图谱页签）
    │       ├── CourseTree.vue       章节目录侧栏（待复核清单 + 节/知识点/页码跳转）
    │       ├── ExercisesPane.vue    习题：5 题型生成、审核编辑、校验与学习通导出
    │       ├── ExamsPane.vue        试卷：跨章组卷蓝图、缺口检测/倍增补题、A/B 卷与多格式导出
    │       ├── ExamSidebar.vue      试卷侧栏（本课程试卷列表与快速切换）
    │       ├── GraphPane.vue        四维知识图谱（树形/环形双视图、AI 补全、详情联动与导出）
    │       ├── KnowledgeDialog.vue  知识点与四维属性编辑弹窗
    │       └── CompanionPane.vue    教学配套（章节讨论话题 + 章节导学 + 学习通富文本复制）
    ├── lib/                         纯函数工具（格式、分组、时长、音色、讲稿风格、桌面桥接等）
    └── styles/                      设计 Token（tokens.css）、基础样式与 Element Plus 主题覆盖
```

---

## 核心界面与交互设计

### 1. 左侧导航与课程工作台（`IconRail.vue` + `CoursesView.vue`）

- 左侧导航集中展示「课程」与「任务」，底部常驻「初始设置」与「设置」。
- 课程列表支持折叠，每门课程下可展开其全部章节 PPT 子目录（显示「未生成」及待复核徽标），点击课程默认进入「概览」。
- 课程页内置六大工作台页签，并按需展示二级侧栏：
  - **概览**：章节统计 KPI、生成参数设置、「一键生成到视频 / 重新生成讲义与讲稿 / 读音 / 生成音视频」控制栏、时长审计与知识点微课视频下载。
  - **课件**（配 `CourseTree` 侧栏）：大屏预览、按节分组缩略图条、待复核清单直达与就地标记、视频/逐页音频播放、右侧讲义/讲稿/原文三页签对照。
  - **习题**：按单章或全课筛选，支持 5 种题型出题、按页码/知识点定量命题、右侧并排预览课件、学习通 Excel/TXT 一键导出。
  - **试卷**（配 `ExamSidebar` 侧栏）：跨章组卷蓝图、题库缺口检测与 1×/2×/3× 倍增补题、A/B 卷、单题换题改分与全套导出。
  - **知识图谱**：树形/环形双视图缩放平移、点击节点查看四维属性与相关习题/课件预览、支持 XMind / Excel / Word 导出。
  - **教学配套**：章节讨论话题与章节导学编辑、一键复制学习通富文本 HTML 与 Word / MD / HTML 导出。

### 2. 三栏讲义编辑器（`SlideEditorView.vue`）

- **左栏（默认展开）**：真实页码缩略列表，支持一键切换「仅看待复核」筛选。
- **中栏**：完整幻灯片展示（等比自适应 `object-fit: contain`）+ 生成参数与「生成音视频」/「单页重做音视频」快捷控制。
- **右栏（可拖拽调宽）**：讲义 / 讲稿 / 课件原文编辑区，分隔线支持鼠标拖拽及键盘 `←` / `→` 调整，宽度记入 `localStorage`；支持「重新生成本页」「原文重新识别」「历史版本还原」。

---

## 后端通信与缓存一致性约定

1. **后端地址解析顺序**（`src/api/client.ts`）：
   `window.__LECTIO_API_BASE__`（Tauri 桌面壳启动时动态注入） > `VITE_API_BASE`（环境变量） > `http://127.0.0.1:8765`。
2. **后端为唯一数据真相**：
   - `providers.ts` 仅将后端返回的配置同步到本地；若后端状态库为空（全新安装或重置后），禁止用旧的 `localStorage` 反向覆写后端配置，并自动清理无效的本地残留服务商条目。
   - `live.ts` 在重新连接后端、删除章节或后台任务完成时自动清空已删除章节状态并递增 `knowledgeVersion` / `exerciseVersion`，通知 `SlidesPane`、`PagePreview`、`ExercisesPane`、`CompanionPane` 主动失效内存缓存并静默刷新当前页数据。
3. **桌面与浏览器无缝降级**（`src/lib/desktop.ts`）：
   - 桌面端自动启用无边框窗口控制、拖拽本机路径导入、自定义导出目录选择与系统剪贴板；浏览器环境下自动回退为标准文件上传与浏览器下载，无报错。
