/**
 * Lectio 官网下载页配置文件（部署到服务器前按需修改本文件即可，无需构建）
 *
 * 【Gitea 接入说明】
 * 1. 在你的 Gitea 仓库（如 https://git.example.com/team/lectio）发布 Release，
 *    标签格式如 v0.3.12，并上传安装包附件：
 *      - Lectio_0.3.12_x64-setup.exe
 *      - Lectio_0.3.12_aarch64.pkg
 *      - Lectio_0.3.12_aarch64.dmg
 *      - Lectio_0.3.12_x64.pkg
 *      - Lectio_0.3.12_x64.dmg
 * 2. 将下方 gitea.baseUrl 改为你的 Gitea 地址（如 'https://git.example.com'），
 *    并填好 gitea.owner 与 gitea.repo。
 * 3. 若 Gitea 与下载页跨域且未开启 CORS，建议配合 website/deploy/nginx.conf
 *    将 gitea.apiBaseUrl 设为 '/gitea-api'，即可实时读取最新版本号、文件体积与更新日志；
 *    即使 API 跨域受限，点击下载链接依然会直连 Gitea Release 附件，不受 CORS 影响。
 * 4. 若纯内网部署、不需要保留 GitHub 备用源，可将 github.enabled 设为 false。
 */
window.LECTIO_SITE_CONFIG = {
  // 站点基础信息
  site: {
    name: 'Lectio',
    tagline: '面向高校与职教教师的本地桌面 AI 备课工作台',
    footerNote: '仅本地运行 · 无需注册 · 开放源码',
  },

  // 主下载源：Gitea Releases（填好 baseUrl 后自动成为默认首选节点）
  gitea: {
    enabled: true,
    label: 'Gitea 节点',
    description: 'Gitea Releases 高速直连',
    // Gitea 仓库根地址（末尾不要加斜杠）；留空时自动退回备用源
    baseUrl: 'https://gitea.com',
    // 经由本站 Nginx 同源反代请求 Gitea API（无反代环境会自动回退直连 baseUrl）
    apiBaseUrl: '/gitea-api',
    // Gitea 仓库所有者与仓库名
    owner: 'jusong1005',
    repo: 'teaching-agent-public',
    // 可选：手动指定 Releases 列表页链接，留空自动拼接 {baseUrl}/{owner}/{repo}/releases
    releasesPageUrl: '',
  },

  // 可选：直接由本台 Web 服务器静态目录分发安装包（如 Nginx 的 /releases/v0.3.12/）
  selfHosted: {
    enabled: false,
    label: '本站直链',
    description: '同台服务器静态文件直出',
    // 附件将按 {baseUrl}/v{version}/{filename} 拼接
    baseUrl: '/releases',
  },

  // 备用下载源：GitHub Releases（当 gitea.baseUrl 为空时默认启用；纯内网部署可设为 false）
  github: {
    enabled: true,
    owner: 'jusong1005',
    repo: 'teaching-agent-public',
    // 是否启用国内镜像加速节点（与桌面端自动更新同源）
    enableMirror: true,
    mirrorPrefix: 'https://gh-proxy.org/',
    mirrorLabel: '国内镜像加速',
    directLabel: 'GitHub 官方直连',
    // 备选镜像（用于拉取 latest.json 探测版本号）
    manifestMirrors: [
      'https://gh-proxy.org/https://github.com/jusong1005/teaching-agent-public/releases/latest/download/latest.json',
      'https://v6.gh-proxy.com/https://github.com/jusong1005/teaching-agent-public/releases/latest/download/latest.json',
      'https://github.com/jusong1005/teaching-agent-public/releases/latest/download/latest.json',
    ],
  },

  // 离线与静态兜底版本信息（无法实时请求 API 时自动使用，发版后建议同步更新版本号）
  fallback: {
    version: '0.3.21',
    publishedAt: '2026-12-29',
    assets: {
      winExe: {
        template: 'Lectio_{version}_x64-setup.exe',
        fallbackSize: '55.4 MB',
        label: 'Windows 安装程序 (.exe)',
      },
      macArmPkg: {
        template: 'Lectio_{version}_aarch64.pkg',
        fallbackSize: '64.3 MB',
        label: 'macOS 安装向导 (.pkg)',
      },
      macArmDmg: {
        template: 'Lectio_{version}_aarch64.dmg',
        fallbackSize: '65.5 MB',
        label: 'macOS 磁盘映像 (.dmg)',
      },
      macIntelPkg: {
        template: 'Lectio_{version}_x64.pkg',
        fallbackSize: '72.2 MB',
        label: 'macOS 安装向导 (.pkg)',
      },
      macIntelDmg: {
        template: 'Lectio_{version}_x64.dmg',
        fallbackSize: '73.3 MB',
        label: 'macOS 磁盘映像 (.dmg)',
      },
    },
  },

  // 近期版本记录（如从 Gitea / GitHub 拉取到更新版本，会自动置顶合并展示）
  changelog: [
    {
      version: '0.3.21',
      date: '2026-12-29',
      summary: '修复阿里云百炼千问语音试听与音频生成被 HTTPS 校验拦截、百炼专属地址自动升 HTTPS 及音频全失败误标完成问题',
      items: [
        '修复千问语音试听与生成音频全部失败：阿里云百炼返回的 http:// 临时 OSS 音频链接优先自动升级为 HTTPS 加密下载（失败安全回退公网 HTTP，同时严格保留内网 SSRF 拦截），解决试听与 50 页音频反复重试失败问题',
        '修复无效重试与误标已完成：确定性校验错误不再盲目重试烧费；全部页面音频失败时直接打印真实原因并标记任务失败，不再误显示绿标已完成',
        '官方云端地址自动规范为 HTTPS：阿里云百炼（含专属工作空间 ws-*.maas.aliyuncs.com）与 DeepSeek 误填 http:// 时自动升级为 https:// 且保留原有 API Key，修复点击「测试语音」误报不支持语音合成',
        '桌面端更新与引导完善：放行 Gitea 发布页外链权限、区分新版本构建中提示、未配 Key 时始终保留左下角引导入口，并升级为三端齐备草稿原子发版流程',
      ],
    },
    {
      version: '0.3.20',
      date: '2026-12-23',
      summary: '应用内自动更新切换为 Gitea 高速直连优先、修复 10 秒下载超时截断与本机代理 TLS 断连回退',
      items: [
        '自动更新切至 Gitea 优先：检测与安装包下载默认优先走 Gitea Releases，同时保留 gh-proxy.org、GitHub 与备用镜像多源兜底与 Ed25519 签名校验',
        '修复大安装包超时与代理断连：将下载总超时从误继承的 10 秒放宽至 10 分钟（配合 15 秒建连 / 30 秒读超时快切），并支持直连与系统代理双模式自动切换',
        '发布页面直达 Gitea：软件内「发布页面」手动兜底入口切换至 Gitea Releases，国内访问无需代理',
      ],
    },
    {
      version: '0.3.19',
      date: '2026-12-23',
      summary: '全课程批量生成与实时出题进度条、防丢防误扣费全面加固、读音校对与试卷加题补齐、跨平台音色试听优化',
      items: [
        '批量生成与实时进度升级：导入多课件、概览、课件页与批量管理均支持全课程/多选批量排队生成；习题出题新增服务端 SSE 实时进度条，知识图谱支持一键抽全课',
        '防丢数据与防误扣费加固：全链路保护未保存讲稿与知识点属性；任务中心新增原子「全部停止」「重试」「清理历史」；隔离纯语音 Key、修复试卷补题死循环与批量 AI 改题超时',
        '核心工作流与试听打磨：编辑页接回「读音校对」并支持失败页直接修复；试卷新增「添加题目」与候选题答案预览，习题支持批量审题；Web Audio 加固跨平台音色试听与重复课件隔离',
        '全站体验精简：顶栏支持直接切换课程与章节，恢复分段方式与整章合集视频参数，统一术语并清理冗余控件',
      ],
    },
    {
      version: '0.3.18',
      date: '2026-12-16',
      summary: '返回键精准定位原滚动位置、自定义题量预设与大圆角升级、修复排队任务耗时与同名双文件删除',
      items: [
        '历史导航定位原位：点击前进/后退或快捷键返回上一页时自动恢复内层滚动条位置、原课程/章节以及知识图谱展开状态与缩放视角',
        '题量预设自定义与圆角美化：支持编辑、新增、持久化保存「按总题量分配」预设方案与当前配比一键「存为预设」，统一放大定量出题区圆角弧度',
        '任务耗时与删除修复：修复排队任务重启后误计入等待时长的问题；修复同名 .pptx/.pdf 双文件删除章节时残留另一份导致反复出现的问题',
      ],
    },
    {
      version: '0.3.17',
      date: '2026-12-15',
      summary: '按总题量自动配题、知识图谱丢节/康熙部首修复、只读 zip 导入与更新进度条修复、全站热区与交互优化',
      items: [
        '出题减负升级：新增「按总题量自动分配」模式与随堂测/作业/题库一键预设（按篇幅与重难点自动均摊），补齐按节全选、选未出题、仅选重难点与默认折叠明细表',
        '知识图谱与页面分类修复：新增康熙部首归一化、放行 K-means/K近邻等章节标题、保留混合「第X部分」正文页并排除公式页与孤立小数误判；后台渲染自动执行整份 AI 页面分类并支持无 Key 兜底',
        '导入与更新修复：修复 Windows 只读 zip 导入 500 报错、同内容重复导入误加 -2 后缀，以及自动更新横幅进度条不显示问题',
        '交互细节优化：分页明细改为双击跳转防误触、任务队列按「进行中 → 排队中 → 已结束」置顶排序，放大知识图谱节点与全站小按钮/拖柄点击热区',
      ],
    },
    {
      version: '0.3.16',
      date: '2026-12-15',
      summary: '批量生成任务排队与取消预算限制、PPT 缩略图预览与人工改页面分类、习题批量 AI 编辑与界面精简',
      items: [
        '任务队列与限流优化：批量生成讲义引入全局并发排队并优化请求超时与进度刷新，同时取消服务端 API 预算硬限制',
        '页面分类与知识图谱增强：修复数学公式页误判目录页，新增分页明细缩略图悬停与大图逐页校对改分类；无显式节号大章自动按逻辑分节，批量导入支持章节自然排序',
        '习题与交互升级：新增跨章「批量 AI 编辑」，修复编辑弹窗及列表长选项截断；标题栏新增「上一页 / 下一页」导航、移除冗余右上角切换框并将「新建课程」置顶',
        '概览页精简：移除「时长分配」与「需关注页面」，未生成视频时隐藏估算时长显示',
      ],
    },
    {
      version: '0.3.15',
      date: '2026-12-11',
      summary: '修复知识图谱标签重叠与打开报错、优化试卷新建入口与编辑页按钮排布',
      items: [
        '知识图谱修复：修复环形图谱全部展开时第 2 层叶子与第 1 层标题重叠，以及直接打开图谱页的初始化报错',
        '试卷与编辑页优化：试卷顶栏直接露出「新建试卷」按钮与「试卷清单」文字入口，修复编辑页「重做音视频」按钮文字溢出',
        'Windows 更新加固：安装器更新覆盖前轮询等待旧进程释放文件锁，减少更新中止报错',
      ],
    },
    {
      version: '0.3.14',
      date: '2026-12-11',
      summary: '顶栏面板入口与课程目录固定、拖入 PPT 即提示生成、AI 深度思考与右键菜单',
      items: [
        '顶栏面板与目录优化：课件与编辑讲稿页入口并入顶栏右侧，页面缩略图改为 PPT 单列并统一抽屉宽度，左侧课程目录支持固定',
        '拖入 PPT 闭环提示：窗口或弹窗拖入 PPT 自动导入并提示「生成讲稿 / 一键生成到视频」，未生成课件页顶部常驻快捷入口',
        'AI 助手体验升级：新增独立「深度思考」开关、可搜索圆角模型选择器，以及历史会话右键菜单（重命名、置顶、复制、导出 Markdown、删除）',
        '细节修复：习题多选支持点击整卡直接勾选，修复浅色模式下任务中心终端日志配色',
      ],
    },
    {
      version: '0.3.13',
      date: '2026-12-10',
      summary: '全新编辑室视觉与按钮体系、独立自由提问页、习题难度筛选与 AI 改题',
      items: [
        '全站视觉与按钮体系重构：升级「日光编辑室 × 静夜墨绿工作室」无框布局、统一按钮与深浅瞬切，新增左缘工具拉手',
        '新增独立「自由提问」页：按 PPT 隔离对话历史，支持框选消息与删除提问联动删除 AI 回答',
        '习题与试卷体验升级：新增题目难度等级筛选、AI 改题与语义查重，优化试卷单行章节零抖动选择与任务页居中指标带',
        '知识图谱与细节修复：优化图谱左右直连与 macOS 兼容显示，打通 GitHub → Gitea Release 自动同步',
      ],
    },
    {
      version: '0.3.12',
      date: '2026-12-10',
      summary: '出题自动续补满额、学习通 Word 智能导入与章节目录导出',
      items: [
        '出题自动续补满额：题量不足或质检拦截后自动续补（最多 3 轮）并跨章避重',
        '新增学习通章节目录导出：知识图谱支持一键导出 Tab 缩进 .txt，批量导入学习通章节',
        '新增学习通 Word 智能导入：习题与试卷支持导出 .docx 并规避关键词截断',
        '题库 Excel 实测对齐：工作表名对齐官方「课程题库」，提升学习通批量导入兼容性',
      ],
    },
    {
      version: '0.3.11',
      date: '2026-12-08',
      summary: '多课件启动提速、编辑防丢保护与本机安全加固',
      items: [
        '多课件启动提速：优化课程列表扫盘缓存与启动探活，多份 PPT 打开更快',
        '编辑防丢与稳定性：补齐关窗草稿提醒、翻页保护及编辑知识点保留完整属性',
        '导入导出与安全加固：支持多选导入课件，修复试卷 Excel 题序并加固本机接口',
      ],
    },
    {
      version: '0.3.10',
      date: '2026-12-06',
      summary: '知识图谱「逐层星环」同心圆视图与一键全部展开',
      items: [
        '知识图谱环形视图升级为「逐层星环」同心圆，点击章或节平滑展开下一层',
        '支持「逐层展开 / 全部展开」切换，自动避让圆心与相邻标签，联动微课与习题',
        '应用内更新体验精简提速，无后台任务时一键重启安装',
      ],
    },
    {
      version: '0.3.9',
      date: '2026-12-04',
      summary: '讲义编辑器模块化工作区重构与拖拽吸附排版',
      items: [
        '拆分 PPT 舞台、文稿编辑、AI 备课助手、页面导航与整章生成五大独立面板',
        '新增 4 套可视化工作区排版预设，支持拖拽吸附换位、调宽与单区专注放大',
        '统一课件与编辑页的左侧导览胶囊尺寸与缩略图双列网格',
      ],
    },
  ],
};
