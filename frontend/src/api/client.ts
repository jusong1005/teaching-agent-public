/**
 * 本机 API 客户端。
 *
 * 后端是 `代码/backend/server.py`（Flask，127.0.0.1:8765），它只做一件事：
 * 把 `output/` 与 `.work/` 里**已经跑出来的产物**整理成 JSON 喂给界面，
 * 路径解析复用 `lectio.paths`，和 `python -m backend.cli` 看到的是同一批文件。
 *
 * 约定：**后端不在就不报错**。所有调用返回 `null` 或抛 `ApiError`，
 * 由 `stores/live.ts` 兜底切成「示例数据」——界面永远能用。
 */

/** 本机服务地址：桌面壳注入的（壳可能换了端口）> 构建时的 VITE_API_BASE > 默认 8765 */
export const API_BASE: string =
  (typeof window !== 'undefined' ? window.__LECTIO_API_BASE__ : undefined) ??
  (import.meta.env.VITE_API_BASE as string | undefined) ??
  'http://127.0.0.1:8765'

/** 桌面壳注入的本机实例访问令牌（浏览器直连开发服务时为空） */
const API_TOKEN: string =
  (typeof window !== 'undefined' ? window.__LECTIO_API_TOKEN__ : undefined) ?? ''

function authHeaders(extra: Record<string, string> = {}): Record<string, string> {
  return API_TOKEN ? { ...extra, 'X-Lectio-Token': API_TOKEN } : extra
}

/** 给媒体标签与浏览器直下链接补上本机令牌参数（无法附自定义请求头时用） */
function withToken(url: string): string {
  if (!API_TOKEN || !url) return url
  return `${url}${url.includes('?') ? '&' : '?'}token=${encodeURIComponent(API_TOKEN)}`
}

export class ApiError extends Error {
  status: number

  constructor(message: string, status = 0) {
    super(message)
    this.name = 'ApiError'
    this.status = status
  }
}

/**
 * fetch 自己抛的错是浏览器原文：连不上是「Failed to fetch」，超时是「signal is aborted without reason」，
 * 原样往上传，老师会看到「本机服务未连接 Failed to fetch」「移除失败：Failed to fetch」（2026-11-16 实测）。
 * 这两种按用词表换成中文，别的（比如返回的不是 JSON）照原文。
 */
function requestError(error: unknown, signal: AbortSignal, timeoutText = '本机服务无响应'): ApiError {
  if (error instanceof ApiError) return error
  if (signal.aborted) return new ApiError(timeoutText, 0)
  if (error instanceof TypeError) return new ApiError('本机服务未连接', 0)
  return new ApiError(error instanceof Error ? error.message : String(error), 0)
}

/** 把后端返回的相对路径（/files/...）变成可直接放进 img/audio src 的地址（仅允许同源本机地址） */
export function fileUrl(path?: string | null): string {
  if (!path) return ''
  if (path.startsWith('/')) return withToken(`${API_BASE}${path}`)
  try {
    const parsed = new URL(path)
    const base = new URL(API_BASE)
    if (parsed.origin === base.origin) return withToken(parsed.toString())
  } catch {
    /* 拒绝非同源或畸形 URL */
  }
  return ''
}

async function get<T>(path: string, timeoutMs = 15000): Promise<T> {
  const controller = new AbortController()
  const timer = setTimeout(() => controller.abort(), timeoutMs)
  try {
    const response = await fetch(`${API_BASE}${path}`, {
      headers: authHeaders(),
      signal: controller.signal,
    })
    if (!response.ok) {
      let message = `HTTP ${response.status}`
      try {
        const body = (await response.json()) as { message?: string; description?: string }
        if (body?.message) message = body.message
        else if (body?.description) message = body.description
      } catch {
        /* 非 JSON 错误体，用状态码就够了 */
      }
      throw new ApiError(message, response.status)
    }
    return (await response.json()) as T
  } catch (error) {
    throw requestError(error, controller.signal)
  } finally {
    clearTimeout(timer)
  }
}

/**
 * 上传文件（multipart）。
 *
 * **不要自己设 Content-Type**：浏览器要自己带 `boundary`，手写会把请求弄坏。
 * 上传可能很慢（几百 MB 的课件包），所以超时单独放宽，而且不加 AbortSignal 的短超时。
 */
async function postForm<T>(path: string, form: FormData, timeoutMs = 15 * 60 * 1000): Promise<T> {
  const controller = new AbortController()
  const timer = setTimeout(() => controller.abort(), timeoutMs)
  try {
    const response = await fetch(`${API_BASE}${path}`, {
      method: 'POST',
      headers: authHeaders(),
      body: form,
      signal: controller.signal,
    })
    if (!response.ok) {
      let message = `HTTP ${response.status}`
      try {
        const payload = (await response.json()) as { message?: string; description?: string }
        if (payload?.message) message = payload.message
        else if (payload?.description) message = payload.description
      } catch {
        /* 非 JSON 错误体 */
      }
      throw new ApiError(message, response.status)
    }
    return (await response.json()) as T
  } catch (error) {
    throw requestError(error, controller.signal)
  } finally {
    clearTimeout(timer)
  }
}

/** POST 拿回二进制（试听的 MP3） */
async function postBlob(path: string, body: unknown, timeoutMs = 30000): Promise<Blob> {
  const controller = new AbortController()
  const timer = setTimeout(() => controller.abort(), timeoutMs)
  try {
    const response = await fetch(`${API_BASE}${path}`, {
      method: 'POST',
      headers: authHeaders({ 'Content-Type': 'application/json' }),
      body: JSON.stringify(body),
      signal: controller.signal,
    })
    if (!response.ok) {
      let message = `HTTP ${response.status}`
      try {
        const payload = (await response.json()) as { message?: string; description?: string }
        if (payload?.message) message = payload.message
        else if (payload?.description) message = payload.description
      } catch {
        /* 非 JSON 错误体 */
      }
      throw new ApiError(message, response.status)
    }
    return await response.blob()
  } catch (error) {
    throw requestError(error, controller.signal, '语音服务无响应')
  } finally {
    clearTimeout(timer)
  }
}

async function post<T>(path: string, body: unknown, timeoutMs = 12000): Promise<T> {
  const controller = new AbortController()
  const timer = setTimeout(() => controller.abort(), timeoutMs)
  try {
    const response = await fetch(`${API_BASE}${path}`, {
      method: 'POST',
      headers: authHeaders({ 'Content-Type': 'application/json' }),
      body: JSON.stringify(body),
      signal: controller.signal,
    })
    if (!response.ok) {
      let message = `HTTP ${response.status}`
      try {
        const payload = (await response.json()) as { message?: string; description?: string }
        if (payload?.message) message = payload.message
        else if (payload?.description) message = payload.description
      } catch {
        /* 非 JSON 错误体 */
      }
      throw new ApiError(message, response.status)
    }
    return (await response.json()) as T
  } catch (error) {
    throw requestError(error, controller.signal)
  } finally {
    clearTimeout(timer)
  }
}

/* ------------------------------------------------------------------ 类型 */

export interface EngineInfo {
  id: string
  name: string
  available: boolean
  version: string
  note: string
  /** 不能用时缺了什么（如「未安装 LibreOffice、缺少 pypdfium2」）；能用时为空串 */
  reason?: string
  /** 现在渲染课件会用的就是它 */
  active?: boolean
}

export interface Health {
  ok: boolean
  service: string
  /** sidecar 版本号（界面上要能一眼看出跑的是哪一版） */
  version: string
  pid: number
  startedAt: string
  uptimeSeconds: number
  python: string
  platform: string
  repoRoot: string
  roots: { data?: string; output: string; work: string; state?: string }
  workspace?: {
    importedFiles: number
    generatedChapters: number
    sourceMappings: number
    catalogCourses: number
    catalogChapters: number
  }
  engines: EngineInfo[]
  /** requested：auto 或指定的引擎（环境变量 LECTIO_RENDERER）；active：实际会用的，没有可用的为 null */
  renderer?: { requested: string; active: string | null }
  deps: Record<string, boolean>
  ffmpeg: string
  courseCount: number
  zipPresent: boolean
  /** 安装版（PyInstaller 打包的本机服务）；源码运行为 false */
  packaged?: boolean
  /** 起这个本机服务的桌面壳的 pid；命令行里自己起的为 null */
  shellPid?: number | null
}

export interface Artifacts {
  notes: boolean
  notesDir: number
  speech: boolean
  speechDir: number
  audio: number
  audioManifest: boolean
  subtitles: number
  srt: boolean
  pacing: boolean
  clips: number
  video: boolean
  videoMb: number
  /** 知识点微课短视频段数 */
  knowledgeVideos?: number
  /** 知识点微课短视频总大小（MB） */
  knowledgeVideosMb?: number
  reviewList: boolean
}

export type CourseArtifacts = Artifacts

export interface CostInfo {
  cny: number
  estimated: boolean
  byModel: Record<string, { calls: number; promptTokens: number; completionTokens: number; cny: number }>
  promptTokens: number
  completionTokens: number
  /** `ledger` = 成本账本（所有运行累计）；`report` = 只有最后一次运行的 report.json */
  source?: 'ledger' | 'report'
  /** 账本里这门课一共跑过几次 */
  runs?: number
  /** 模型不在单价表里、按默认价估的调用次数 */
  unpricedCalls?: number
}

export type ThinkingMode = 'auto' | 'on' | 'off'

/** 后端保存的服务商（**没有 Key**，只有尾号与"有没有"） */
export interface SavedProvider {
  id: string
  name: string
  baseUrl: string
  textModel: string
  visionModel: string
  ttsModel?: string
  thinking: ThinkingMode
  hasKey: boolean
  keyTail: string
}

/** 出题的思考设置；`inherit` = 跟随文本任务服务商 */
export type TaskThinkingMode = ThinkingMode | 'inherit'
export interface TaskThinking {
  exercise: TaskThinkingMode
}

export type ScriptStylePreset = 'natural' | 'concise' | 'conversational'
export interface ScriptStyle {
  preset: ScriptStylePreset
  customPrompt: string
}

export type ExerciseStylePreset = 'standard' | 'practical' | 'graduate' | 'diagnostic'
export interface ExerciseStyle {
  preset: ExerciseStylePreset
  customPrompt: string
}

export interface ClonedVoice {
  /** 完整音色 ID，如 `qwen:qwen-audio-3.1-tts-flash-xxx-...` */
  id: string
  /** 阿里云百炼远端 voice_id（不带 `qwen:` 前缀） */
  remoteId: string
  /** 老师起的展示名称 */
  name: string
  engine: 'qwen'
  providerId: string
  targetModel: string
  status: string
  durationSec?: number | null
  createdAt: string
}

export interface ProviderSettings {
  providers: SavedProvider[]
  /** tts：语音合成用哪家；老后端没有这一项 */
  roles: { text: string; vision: string; tts?: string }
  taskThinking?: TaskThinking
  /** 各语音合成引擎的默认音色（如 { qwen: 'qwen:Maia', deepseek: 'stella' }）；老后端没有这一项 */
  defaultVoices?: Record<string, string>
  /** 已登记的专属复刻音色列表；老后端没有这一项 */
  clonedVoices?: ClonedVoice[]
  /** 统一讲稿风格与自定义口播提示词；老后端没有这一项 */
  scriptStyle?: ScriptStyle
  /** 默认出题风格与自定义命题要求；老后端没有这一项 */
  exerciseStyle?: ExerciseStyle
  /** 批量生成并发章数（1～4，默认 2）；老后端没有这一项 */
  batchConcurrency?: number
  /** 当前数据目录是否已完成或跳过初始设置；老后端没有这一项 */
  setupDone?: boolean
  /** `dpapi` = Key 用 Windows 账户加密存在本机；`unavailable` = 这台机器存不了 */
  secretStore: 'dpapi' | 'keyfile' | 'unavailable'
  envKeyPresent: boolean
}

/** 连通测试里一路的结果（文本模型 / 语音合成） */
export interface ProviderTestPart {
  ok: boolean
  seconds: number
  error: string
  /** 给界面并排显示用的短原因，不带上游原文 */
  reason: string
}

/** 连通测试范围：分模块测试避免文本与语音互相干扰 */
export type ProviderTestScope = 'all' | 'llm' | 'text' | 'vision' | 'tts'

export interface ProviderTestResult {
  /** 按所测范围（或服务商分工）算出的总结果 */
  ok: boolean
  model: string
  seconds: number
  error: string
  text?: ProviderTestPart | null
  /** 填了视觉模型时用 64×64 探针图真实探测 */
  vision?: ProviderTestPart | null
  /** 只有能做语音合成的服务商（阿里云百炼、DeepSeek、已配语音模型的兼容服务商）才测 */
  tts?: ProviderTestPart | null
  roles?: string[]
  scope?: ProviderTestScope
}

export interface ReviewFlag {
  id?: string
  page: number
  kind: string
  detail: string
  resolvedAt?: string
}

export interface CourseSummary {
  id: string
  title: string
  pages: number
  seconds: number
  time: string
  processingSeconds: number
  chars: number
  targetMinutes: number
  sectionMinutes: number
  /** 知识点微课成片的最短时长（分钟）；老产物未记录时为 null/undefined */
  minKpMinutes?: number | null
  effectiveSectionMinutes: number
  sectionLimitBinding: boolean
  charsPerMin: number
  /** 语速口径：产物声明的值、现行标准值、是否属于旧口径 */
  speechRateDeclared: number | null
  speechRateStandard: number
  speechRateOutdated: boolean
  hasAudio: boolean
  /** 现有音频用的音色（音频清单里记的），没有音频是空串 */
  audioVoice?: string
  /** 现有音频已落后于最新讲稿的页数（0 = 全部最新或暂无音频） */
  audioStalePages?: number
  sectionLevel: number
  chapterOver: boolean
  /** 整章时长有没有参与限制：按知识点分段的章是 false（老的后端没有这个字段，那时都参与） */
  chapterLimited?: boolean
  chapterShort: boolean
  /** 不注水的话内容够讲多少分钟（每页按讲义字数 × 1.5 封顶）；老产物为 0 */
  contentMinutes?: number
  /** 内容撑不满整章目标 */
  contentLimited?: boolean
  shortfallSeconds: number
  shortfallTime: string
  /** 超出目标字数 10% 以上的页数（界面只标这些；overPages 是多一个字也算） */
  severePages?: number
  overPages: number
  underPages: number
  overSections: string[]
  underSections: string[]
  failedPages: number
  usedVision: number
  reviewFlags: ReviewFlag[]
  /** 已标记为复核过的条目（不计入待复核数量） */
  reviewResolved?: ReviewFlag[]
  reviewPages: number[]
  artifacts: Artifacts
  cost: CostInfo
  modifiedAt: string
  /** 只预检过（`--dry-run`：有渲染图与文字层，没有讲义/讲稿） */
  preflightOnly?: boolean
  textOnly?: boolean
}

export interface SectionRow {
  section: string
  /** 界面展示名（隐去编号，「未编号」/裸节号替换为「封面与目录」「目录/过渡页」等） */
  label?: string
  pages: number[]
  page_count: number
  chars: number
  budget: number
  seconds: number
  time: string
  target_minutes: number
  over?: boolean
  under?: boolean
  /** 预算 ÷ 讲义口播字数；不到 0.6 就是 squeezed（时间偏紧） */
  budget_ratio?: number
  squeezed?: boolean
}

export type SlidePageKind = 'cover' | 'toc' | 'content' | 'ending'

export interface CoursePageRow {
  index: number
  section: string
  pageKind?: SlidePageKind
  pageKindLabel?: string
  pageKindEdited?: boolean
  topic: string
  chars: number
  budget: number
  seconds: number
  pauses: number
  over: boolean
  severe: boolean
  under: boolean
  expanded: boolean
  usedVision: boolean
  compressed: boolean
  error: string
  hasImage: boolean
  imageUrl: string | null
  audioUrl: string | null
  hasClip: boolean
  notesChars: number
  speechChars: number
  subtitles: number
  /** 一页可能有多条复核项（编造 / 遗漏 / 不一致），所以是列表 */
  review: ReviewFlag[] | null
  /** 只有文字层（预检过）：这一页能看，但讲义/讲稿还没生成 */
  textChars?: number
  needsVision?: boolean
  preflightOnly?: boolean
}

/** 按知识点切分的独立微课视频 */
export interface KnowledgeVideo {
  index: number
  section: string
  title: string
  /** 组成该短视频的知识点标题列表（不足 1 分钟合并时包含多个知识点名） */
  points?: string[]
  pages: number[]
  seconds: number
  sizeMb: number
  videoUrl: string
}

export interface CourseDetail extends CourseSummary {
  sections: SectionRow[]
  overPagesList: number[]
  underPagesList: number[]
  stageSeconds: Record<string, number>
  /** 逐页明细（summary 里的 `pages` 是**页数**，两者别混） */
  pageRows: CoursePageRow[]
  directory: string
  /** 整章视频里每页的起点（秒）与时长；没有片段/音频清单时为空 */
  timeline?: TimelineEntry[]
  /** 字幕已烧进画面（片段与成片都是）：播放器不要再叠一层 */
  burnedSubtitles?: boolean
  /** 按知识点划分的页码（老的后端没有这个字段） */
  knowledge?: Knowledge
  /** 按知识点合成的微课视频清单 */
  knowledgeVideos?: KnowledgeVideo[]
}

/** 知识图谱里的知识点：名字在 title（编号一般是空的），页码可以空（空知识点），brief 一句话说明 */
export interface KnowledgePoint {
  number: string
  title: string
  pages: number[]
  brief?: string
  tags?: string[]
  classify?: string
  goal?: string
  ideology?: string
  prerequisites?: string[]
  related?: string[]
}

/** 节（1.1 这一级）：这一节的全部页 + 下面的知识点 */
export interface KnowledgeSection extends KnowledgePoint {
  points: KnowledgePoint[]
}

/**
 * 一章的知识点（知识图谱 课程 → 章 → 节 → 知识点 的后两层）。
 */
export interface Knowledge {
  pages: number
  source: 'auto' | 'model' | 'edited'
  model?: string
  generatedAt?: string
  sections: KnowledgeSection[]
  loose: number[]
}

export interface KnowledgeGenerateResult {
  knowledge: Knowledge
  points: number
  notes: string[]
  costCny: number
}

export interface CompanionTopic {
  id: string
  title: string
  prompt: string
  points: string[]
  criteria: string
}

export interface CompanionGuide {
  objectives: string[]
  keyPoints: string[]
  hardPoints: string[]
  summary: string
  reflectionQuestions: string[]
}

export interface ChapterCompanion {
  topics: CompanionTopic[]
  guide: CompanionGuide
  updatedAt: string
  hasTopics: boolean
  hasGuide: boolean
  hasNotes?: boolean
}

/** 时长分组层级：2 = 按节（4.1），3 = 按小节（4.1.1），4 = 按知识点 */
export type SectionLevel = 2 | 3 | 4

/** 编辑器里的生成参数（每门课记住，刷新不丢） */
export interface RunSettings {
  targetMinutes?: number
  sectionMinutes?: number
  /** 单知识点最短成片时长（分钟，0 = 不合并短知识点） */
  minKpMinutes?: number
  speechRate?: number
  budgetCny?: number
  qualityCheck?: boolean
  /** 视频顶部叠加章节与当前知识点标题条 */
  titleBar?: boolean
  /** 按几级分组：2 = 节（4.1），3 = 小节（4.1.1），4 = 按知识点 */
  sectionLevel?: SectionLevel
  /** 音色：千问的 qwen:…、DeepSeek 的 stella / tide（都计费），或 edge-tts 的音色名 */
  voice?: string
  savedAt?: string
}

/** 读音：讲稿里容易读错的写法（英文缩写、数字带单位或符号），以及老师定的读法 */
export interface ReadingItem {
  term: string
  kind: string
  pages: number[]
  count: number
  /** 空串 = 按原样读 */
  reading: string
}

export interface Readings {
  courseId: string
  items: ReadingItem[]
  /** 保存后：已经有音频、读法变了要重新合成的页 */
  staleAudio?: number[]
}

export type MediaDownload = 'video' | 'srt' | 'vtt' | 'audio' | 'clips' | 'videos-by-section' | 'videos-by-point'

export interface TimelineEntry {
  page: number
  start: number
  seconds: number
}

export interface Cue {
  page?: number
  start: number
  end: number
  text: string
}

export interface PageDetail {
  index: number
  courseId: string
  section: string
  pageKind?: SlidePageKind
  pageKindLabel?: string
  pageKindEdited?: boolean
  topic: string
  rawText: string
  /** 课件原文从哪来：vision = 读图模型识别的，layer = 程序从课件文字层抽的（老的后端没有这个字段） */
  rawSource?: 'vision' | 'layer'
  note: string
  noteFinal: string
  noteFile: string
  script: string
  scriptClean: string
  speechFile: string
  /** 朗读稿：算式、符号改成读法后的文本，没有则为空 */
  speechText?: string
  chars: number
  budget: number
  seconds: number
  over: boolean
  severe: boolean
  under: boolean
  pauses: number
  usedVision: boolean
  compressed: boolean
  expanded: boolean
  error: string
  /** 一页可能同时有「编造」和「遗漏」，所以是列表（早期版本用字典覆盖过一条） */
  review: ReviewFlag[] | null
  imageUrl: string | null
  imagePath: string
  audioUrl: string | null
  clipUrl: string | null
  /** 页内时间（每页从 0 秒起）；放整章视频时加上 offset */
  cues: Cue[]
  /** 字幕条数（cues 的长度，方便模板直接用） */
  subtitles: number
  /** 这一页在整章视频里从第几秒开始；不知道时为 null */
  offset?: number | null
  /** 这一页音频/片段的真实时长（秒） */
  mediaSeconds?: number | null
  burnedSubtitles?: boolean
  /** 讲义文件的可讲字数（与列表页同一口径） */
  notesChars: number
  /** 只有文字层（预检过）：页面能看，但讲义/讲稿还没生成 */
  textChars?: number
  needsVision?: boolean
  preflightOnly?: boolean
}

export interface SourceInfo {
  present: boolean
  zip?: string
  mb?: number
  chapters?: { name: string; mb: number }[]
}

/** 写回讲义的结果：后端用真实的 pacing 模块重算，界面只负责显示 */
export interface NotesWriteResult {
  ok: boolean
  unchanged: boolean
  source?: string
  index: number
  chars: number
  charsDelta: number
  pauses: number
  seconds: number
  charsPerMin: number
  budget: number
  over: boolean
  severe: boolean
  under: boolean
  backup: string | null
  staleDownstream: string[]
  note: string
  /** 保存讲义时顺带按新讲义重写了讲稿（请求里带 syncScript 才有） */
  scriptSync?: { synced: boolean; reason?: string; costCny?: number; hasAudio?: boolean; audioStale?: boolean }
}

export interface ScriptWriteResult {
  ok: boolean
  unchanged: boolean
  index: number
  chars?: number
  budget?: number
  pauses?: number
  seconds?: number
  over?: boolean
  severe?: boolean
  under?: boolean
  totalTime?: string
  hasAudio?: boolean
  /** 有音频、但不是按这版讲稿合成的（讲稿改了又还原回去时为 false） */
  audioStale?: boolean
  backup?: string | null
}

export interface NotesRevision {
  name: string
  chars: number
  kb: number
  at: string
  /** 备份正文（还原前预览用；老后端没有这个字段） */
  text?: string
}

export interface NotesHistory {
  courseId: string
  index: number
  current: boolean
  revisions: NotesRevision[]
}

/** 用真实音频量出来的口播语速（只读） */
export interface SpeechRateReport {
  course: string
  pages: number
  totalChars: number
  totalAudioSeconds: number
  totalPauseSeconds: number
  rawRate: number
  effectiveRate: number
  declaredRate: number | null
  standardRate: number
  declaredMatchesMeasured: boolean | null
  declaredIsStandard: boolean | null
  verdict: 'consistent' | 'declared-too-slow' | 'declared-too-fast' | 'no-declaration' | 'no-audio' | 'unknown'
  sources: Record<string, number>
  notes: string[]
}

/** 可发起的任务类型（后端白名单，界面按它渲染按钮） */
export interface JobKind {
  id: string
  title: string
  paid: boolean
  needs: string[]
  note: string
}

export interface JobInfo {
  id: string
  kind: string
  title: string
  paid: boolean
  courseId: string
  status: 'queued' | 'running' | 'done' | 'failed' | 'stopped' | 'cost-capped' | 'interrupted'
  returncode: number | null
  startedAt: string
  elapsedSeconds: number
  progress: { done?: number; total?: number; percent?: number; stage?: string }
  costCny: number
  budgetCny: number | null
  promptTokens?: number
  completionTokens?: number
  note: string
  command: string
  logPath: string
  log?: string[]
}

export interface StartJobPayload {
  kind: string
  courseId?: string
  ppt?: string
  chapter?: number
  qualityCheck?: boolean
  budgetCny?: number
  /** 时长与语速：对应 CLI 的 --chapter-minutes / --section-minutes / --speech-rate */
  chapterMinutes?: number
  sectionMinutes?: number
  /** 单知识点最短成片时长（分钟，后端换算为 --min-kp-seconds） */
  minKpMinutes?: number
  speechRate?: number
  /** 按几级分组（--section-level）：2 = 节（4.1），3 = 小节（4.1.1），4 = 按知识点 */
  sectionLevel?: SectionLevel
  /** 音色（--voice）：qwen: 开头走千问语音合成，stella / tide 走 DeepSeek，要和「模型分配 → 语音合成」那家对得上 */
  voice?: string
  /** 只生成这些页，如 `3,5,8` 或 `1-10`；其余页沿用已有结果 */
  pages?: string
  /** 忽略旧讲义/讲稿缓存强制全部重生成 */
  noResume?: boolean
  /** 指定强制重生成的页码范围 */
  regenPages?: string
  retryFailed?: boolean
  /** 默认传 true：不合并整章单文件长视频（只输出按知识点微课短视频） */
  noChapterVideo?: boolean
  /** 仅当老师显式需要合并整章单文件视频时传 true */
  mergeChapterVideo?: boolean
  /** 在视频画面顶部叠加课程章节与当前知识点标题条 */
  titleBar?: boolean
}

export interface StartBatchJobPayload extends StartJobPayload {
  /** 可选：显式指定只批量生成这几个章节（例如刚刚批量导入的那几份课件） */
  chapterIds?: string[]
}

export interface BatchJobResult {
  batchId: string
  groupId: string
  kind: string
  total: number
  jobs: JobInfo[]
}

export interface CatalogDeleteCascadeResult {
  ok: boolean
  courseId: string
  deleted: {
    id: string
    movedTo: string
    movedOutput: boolean
    removedSource: string | null
    removedSources: string[]
    protectedSources?: string[]
  }[]
  failed?: { id: string; reason: string }[]
  catalog: Catalog
}

export type JobRequest = StartJobPayload

/** `POST /api/import` 的结果：文件落在本机哪里、多大、zip 里有哪些章 */
export interface ImportResult {
  path: string
  name: string
  sizeBytes: number
  sizeMb: number
  kind: 'ppt' | 'zip'
  directory: string
  /** 实际创建或复用的章节 ID。跨课程重复导入时可能与展示文件名不同。 */
  chapterId?: string
  chapters?: { name: string; bytes: number; mb: number }[]
  /** 导入的是课件包：拆出来的每一章（每章一份独立课件，压缩包本身不保留） */
  files?: ImportResult[]
  /** 同一压缩包或同批次中因存在同名 PPT 而自动跳过的 PDF 副本数量 */
  skippedDuplicatePdfs?: number
  /** 放进了哪门课程（没指定课程的单个 PPT 是 null，留在未归类） */
  catalogCourse?: CatalogCourse | null
}

/** 导进哪门课程：已有课程给 courseId，新建给 newCourse（课程名） */
export interface ImportDestination {
  courseId?: string
  newCourse?: string
}

/** 一门课程（大课程）：装几章课件。章的 id 就是上面接口里的课程 id（产物目录名 / 导入文件名去掉扩展名） */
export interface CatalogCourse {
  id: string
  name: string
  createdAt: string
  /** 按章号排好序 */
  chapters: string[]
}

export interface Catalog {
  courses: CatalogCourse[]
  /** 没分进任何课程的章 */
  unassigned: string[]
}

/** `GET /api/imported` 的一条：已导入的课件（可能还没生成过） */
export interface ImportedFile {
  name: string
  path: string
  sizeBytes: number
  sizeMb: number
  modifiedAt: string
  kind: 'ppt' | 'zip'
  /** 已经生成过的话，对应哪门产物（靠"课程 → 源文件"的记录对上） */
  courseId: string | null
  generated: boolean
}

/* ------------------------------------------------------------------ 接口 */

/* ------------------------------------------------------------ 习题 */

export type QuestionType = 'single' | 'multiple' | 'judge' | 'blank' | 'short'

export type ExerciseDifficulty = '易' | '中' | '难'

export interface Question {
  id: string
  type: QuestionType
  question: string
  options: Record<string, string>
  /** 单选、判断是一个字母，多选是字母数组，填空是答案数组，简答是参考答案文本 */
  answer: string | string[]
  explanation: string
  /** 题目难易度（对应学习通导出「难易度」/「难易程度」） */
  difficulty?: ExerciseDifficulty | ''
  knowledge_points: string[]
  /** `knowledge_points` 对到知识图谱上的知识点（后端 `exercises.resolve_points`）；这一章还没生成知识点时没有这个字段 */
  graph_points?: GraphPoint[]
  /** 依据的讲义页码，0 = 未标注 */
  page: number
  reviewed: boolean
  created_at?: string
}

export interface GraphPoint {
  /** 所在节，如「1.1 数字媒体技术概述」 */
  section: string
  title: string
  pages: number[]
}

export interface PointExerciseQuota {
  title: string
  section?: string
  single: number
  multiple: number
  judge: number
  blank?: number
  short?: number
}

export interface ExerciseSet {
  questions: Question[]
  summary: string
  /** 有讲义的页码 */
  pages: number[]
}

export interface ExerciseValidation {
  ok: boolean
  total: number
  errors: string[]
  warnings: string[]
}

/* ------------------------------------------------------------ 试卷（课程级） */

export interface ExamSectionBlueprint {
  type: QuestionType
  count: number
  scoreEach: number
}

export interface ExamQuestion {
  uid: string
  sourceId: string
  chapter: string
  type: QuestionType
  score: number
  question: string
  options: Record<string, string>
  answer: string | string[]
  explanation: string
  knowledge_points: string[]
  page: number
}

export interface ExamVariant {
  label: string
  totalScore: number
  questions: ExamQuestion[]
}

export interface ExamVariantSummary {
  count: number
  totalScore: number
  byType: Record<string, { count: number; score: number }>
  byChapter: Record<string, { count: number; score: number }>
  coveredPoints: number
}

export interface ExamStats {
  overlapCount: number
  overlapRate: number
  variantA: ExamVariantSummary
  variantB?: ExamVariantSummary | null
  knowledgeCoverage: { covered: number; total: number }
}

export interface ExamItem {
  id: string
  title: string
  subtitle: string
  examMode: string
  durationMinutes: number
  totalScore: number
  abMode: boolean
  maxOverlapRate: number
  includeUnreviewed: boolean
  chapters: string[]
  chapterWeights?: Record<string, number>
  sections: ExamSectionBlueprint[]
  variants: { A: ExamVariant; B?: ExamVariant }
  stats: ExamStats
  createdAt: string
  updatedAt: string
}

export interface ExamChapterInventory {
  id: string
  reviewed: Record<QuestionType, number>
  total: Record<QuestionType, number>
  reviewedSum: number
  totalSum: number
  knowledgePoints: number
}

export interface ExamInventory {
  chapters: ExamChapterInventory[]
  reviewed: Record<QuestionType, number>
  total: Record<QuestionType, number>
  reviewedSum: number
  totalSum: number
  knowledgePoints: number
}

export interface ExamGapRow {
  type: QuestionType
  label: string
  count: number
  needed: number
  available: number
  shortage: number
}

export interface ExamGapReport {
  ok: boolean
  totalShortage: number
  byType: ExamGapRow[]
}

export interface ExamCandidate {
  id: string
  chapter: string
  type: QuestionType
  question: string
  options: Record<string, string>
  answer: string | string[]
  explanation: string
  knowledge_points: string[]
  page: number
  usedInOtherVariant: boolean
}

export type ExamExportKind = 'student' | 'teacher' | 'blueprint' | 'xuexitong-xlsx' | 'xuexitong-docx' | 'xuexitong-txt' | 'bundle'

export interface ExerciseGenerateResult extends ExerciseSet {
  added: number
  addedIds?: string[]
  notes: string[]
  costCny: number
}

export type MentionKind = 'point' | 'page' | 'chapter' | 'question'

export interface MentionItem {
  id: string
  kind: MentionKind
  label: string
  sub?: string
  chapterId: string
  chapterTitle?: string
  section?: string
  title?: string
  brief?: string
  tags?: string[]
  pages?: number[]
  questionCount?: number
  page?: number
  topic?: string
  qid?: string
  qtype?: string
}

export interface MentionCatalog {
  courseName: string
  activeChapterId: string
  points: MentionItem[]
  pages: MentionItem[]
  chapters: MentionItem[]
  questions: MentionItem[]
}

export interface AssistantSource {
  kind: MentionKind | string
  label: string
  chapterId: string
  pages: number[]
}

export interface AssistantDraftQuestion extends Question {
  draftId: string
  chapterId: string
  chapterTitle?: string
  imported?: boolean
}

export type RewriteTarget = 'script' | 'notes'

export interface AssistantScriptDraft {
  draftId: string
  chapterId: string
  chapterTitle: string
  page: number
  target: RewriteTarget
  topic: string
  before: string
  after: string
  beforeChars: number
  afterChars: number
  applied?: boolean
}

export type AssistantMode = 'ask' | 'rewrite' | 'exercise'

export interface AssistantMessage {
  id: string
  scope: string
  role: 'user' | 'assistant'
  mode: AssistantMode
  content: string
  mentions: MentionItem[]
  sources: AssistantSource[]
  drafts: Array<AssistantDraftQuestion | AssistantScriptDraft>
  costCny: number
  createdAt: number
}

export interface AssistantSession {
  scope: string
  chapterId: string
  title: string
  mode: AssistantMode
  messageCount: number
  updatedAt: number
  pinned?: boolean
}

export interface AssistantRewriteResult {
  userMessage: AssistantMessage
  assistantMessage: AssistantMessage
  items: AssistantScriptDraft[]
  target: RewriteTarget
  truncated: boolean
  sources: AssistantSource[]
  model: string
  costCny: number
}

export interface AssistantRewriteApplyResult {
  ok: boolean
  applied: Array<{
    draftId: string
    chapterId: string
    page: number
    target: RewriteTarget
    backup: string | null
    chars: number
    seconds?: number
    audioStale?: boolean
    scriptSync?: Record<string, unknown>
  }>
  appliedCount: number
  appliedDraftIds: string[]
  skipped: Array<{ draftId: string; chapterId: string; page: number; reason: string }>
  errors: Array<{ draftId: string; chapterId: string; page: number; error: string }>
}

export interface AssistantInlineEditResult {
  replacement: string
  model: string
  costCny: number
}

export interface KnowledgeAiEditResult {
  nodeKind: 'point' | 'section'
  sectionIndex: number
  pointIndex: number | null
  sectionLabel: string
  beforeSectionTitle: string
  afterSectionTitle: string
  action: 'update' | 'split' | 'expand' | 'replace_points'
  summary: string
  beforePoints: KnowledgePoint[]
  afterPoints: KnowledgePoint[]
  nextSections: KnowledgeSection[]
  model: string
  costCny: number
}

export interface PromptTemplate {
  id: string
  name: string
  category: string
  mode: AssistantMode
  target: '' | RewriteTarget
  stylePreset: '' | ExerciseStylePreset
  prompt: string
  builtin: boolean
  updatedAt?: string
}

export interface AssistantExerciseResult {
  userMessage: AssistantMessage
  assistantMessage: AssistantMessage
  questions: AssistantDraftQuestion[]
  notes: string[]
  counts: Record<QuestionType, number>
  targetChapterId: string
  targetChapterTitle: string
  sources: AssistantSource[]
  costCny: number
}

export interface ImportDraftResult extends ExerciseSet {
  added: number
  addedIds: string[]
  skippedDuplicates: number
  importedDraftIds: string[]
  rejected: string[]
}

export interface ExerciseLinkResult extends ExerciseSet {
  linked: number
  notes: string[]
  costCny: number
}

export const api = {
  health: (timeoutMs?: number) => get<Health>('/api/health', timeoutMs),
  source: () => get<SourceInfo>('/api/source'),
  courses: () => get<{ root: string; count: number; courses: CourseSummary[] }>('/api/courses', 30000),
  course: (id: string) => get<CourseDetail>(`/api/courses/${encodeURIComponent(id)}`, 20000),
  page: (id: string, index: number) => get<PageDetail>(`/api/courses/${encodeURIComponent(id)}/pages/${index}`),
  knowledge: (id: string) => get<Knowledge>(`/api/courses/${encodeURIComponent(id)}/knowledge`),
  saveKnowledge: (id: string, sections: KnowledgeSection[]) =>
    post<Knowledge>(`/api/courses/${encodeURIComponent(id)}/knowledge`, { sections }),
  /** 删掉知识点，回到只有节的样子 */
  resetKnowledge: (id: string) => post<Knowledge>(`/api/courses/${encodeURIComponent(id)}/knowledge`, { reset: true }),
  /** 让模型按节从讲义里抽知识点（计费，一章几分钱），覆盖原来的知识点 */
  generateKnowledge: (id: string) =>
    post<KnowledgeGenerateResult>(`/api/courses/${encodeURIComponent(id)}/knowledge/generate`, {}, 300000),
  /** 知识图谱单个知识点/节节点的 AI 修改、拆分或拓展（返回预览，不直接落盘） */
  aiEditKnowledgeNode: (
    id: string,
    payload: {
      nodeKind: 'point' | 'section'
      sectionIndex: number
      pointIndex?: number | null
      instruction: string
      providerId?: string
      model?: string
    },
  ) =>
    post<KnowledgeAiEditResult>(
      `/api/courses/${encodeURIComponent(id)}/knowledge/ai-edit`,
      payload,
      180000,
    ),
  /* ---------------------------------------------------------- 教学配套（讨论话题 + 章节导学） */
  companion: (id: string) => get<ChapterCompanion>(`/api/courses/${encodeURIComponent(id)}/companion`),
  saveCompanion: (id: string, payload: { topics?: CompanionTopic[]; guide?: CompanionGuide }) =>
    post<ChapterCompanion>(`/api/courses/${encodeURIComponent(id)}/companion`, payload),
  generateCompanionTopics: (id: string, payload: { count?: number; replace?: boolean } = {}) =>
    post<ChapterCompanion & { added: number; costCny: number }>(
      `/api/courses/${encodeURIComponent(id)}/companion/topics/generate`,
      payload,
      300000,
    ),
  generateCompanionGuide: (id: string) =>
    post<ChapterCompanion & { costCny: number }>(
      `/api/courses/${encodeURIComponent(id)}/companion/guide/generate`,
      {},
      300000,
    ),
  companionExportUrl: (
    id: string,
    kind: 'topics' | 'guide',
    format: 'docx' | 'md' | 'html' = 'docx',
    scope: 'chapter' | 'course' = 'chapter',
  ) =>
    withToken(
      `${API_BASE}/api/courses/${encodeURIComponent(id)}/companion/export?kind=${kind}&format=${format}&scope=${scope}`,
    ),
  /**
   * 重新识别本页的课件原文，返回这一页的详情。
   * extract = 从课件文件重新读文字层（不花钱）；vision = 读图模型转写（按用量计费，要等模型）。
   */
  refreshRawText: (
    id: string,
    index: number,
    payload: { mode: 'extract' | 'vision'; ppt?: string; chapter?: number },
  ) =>
    post<PageDetail & { costCny: number }>(
      `/api/courses/${encodeURIComponent(id)}/pages/${index}/raw-text`,
      payload,
      payload.mode === 'vision' ? 180000 : 60000,
    ),
  /** 写回讲义（唯一会写盘的接口）。传 text 保存，传 restore 从备份还原。 */
  saveNotes: (id: string, index: number, payload: { text?: string; restore?: string; syncScript?: boolean }) =>
    post<NotesWriteResult>(
      `/api/courses/${encodeURIComponent(id)}/pages/${index}/notes`,
      payload,
      payload.syncScript ? 120000 : undefined, // 同步讲稿要等模型写完
    ),
  saveScript: (id: string, index: number, payload: { text?: string; restore?: string }) =>
    post<ScriptWriteResult>(`/api/courses/${encodeURIComponent(id)}/pages/${index}/script`, payload),
  setPageKind: (id: string, index: number, pageKind: SlidePageKind | '') =>
    post<{
      ok: boolean
      index: number
      pageKind: SlidePageKind
      pageKindLabel: string
      pageKindEdited: boolean
      budget: number
      over: boolean
      severe: boolean
      under: boolean
    }>(`/api/courses/${encodeURIComponent(id)}/pages/${index}/kind`, { pageKind }),
  scriptHistory: (id: string, index: number) =>
    get<NotesHistory>(`/api/courses/${encodeURIComponent(id)}/pages/${index}/script/history`),
  markReview: (id: string, flagId: string, resolved: boolean) =>
    post<{ ok: boolean; open: number; resolved: number }>(`/api/courses/${encodeURIComponent(id)}/review`, {
      id: flagId,
      resolved,
    }),
  /** 删除一门课：产物目录移进 .work/trash */
  /** 删课：产物移进 .work/trash；导入的课件（data/imported）一起移走，removedSource 是它的文件名 */
  deleteCourse: (id: string) =>
    post<{ ok: boolean; id: string; movedTo: string; removedSource: string | null }>(
      `/api/courses/${encodeURIComponent(id)}/delete`, {}),
  runSettings: (id: string) => get<RunSettings>(`/api/courses/${encodeURIComponent(id)}/run-settings`),
  saveRunSettings: (id: string, body: RunSettings) =>
    post<RunSettings>(`/api/courses/${encodeURIComponent(id)}/run-settings`, body),
  /** 按本机路径导入课件（桌面壳里拖进窗口的文件；大 PPT 同步解析文字层可能超过 12s） */
  importLocal: (path: string, to: ImportDestination = {}) => post<ImportResult>('/api/import/local', { path, ...to }, 120000),
  /** 按本机路径列表批量导入幻灯片图片（桌面壳拖入多张图片时自然序打包成免 Office PDF） */
  importLocalImages: (paths: string[], chapterName = '', to: ImportDestination = {}) =>
    post<ImportResult>('/api/import/local-images', { paths, ...(chapterName.trim() ? { chapterName: chapterName.trim() } : {}), ...to }, 120000),
  /** 移除一份已导入、还没生成的课件（同样移进 .work/trash） */
  deleteImported: (name: string) =>
    post<{ ok: boolean; name: string; movedTo: string }>('/api/imported/delete', { name }),
  /** 导出整门课的讲义或讲稿（浏览器直接下载） */
  exportUrl: (id: string, kind: 'notes' | 'script', format: 'docx' | 'md') =>
    withToken(`${API_BASE}/api/courses/${encodeURIComponent(id)}/export/${kind}?format=${format}`),
  /** 导出知识图谱（XMind 思维导图 / 学习通知识图谱表格 / 学习通章节目录） */
  knowledgeExportUrl: (id: string, format: 'xmind' | 'xlsx' | 'txt' = 'xmind', scope: 'chapter' | 'course' = 'chapter') =>
    withToken(`${API_BASE}/api/courses/${encodeURIComponent(id)}/export/knowledge?format=${format}&scope=${scope}`),
  /** 一键打包下载本章全部知识点微课视频（.zip） */
  knowledgeVideosZipUrl: (id: string): string =>
    withToken(`${API_BASE.replace(/\/api\/?$/, '')}/api/courses/${encodeURIComponent(id)}/export/videos.zip`),
  /** 下载单段知识点微课 MP4（走带 Content-Disposition: attachment 的后端接口，避免跨域直接全屏播放） */
  knowledgeVideoDownloadUrl: (id: string, fileOrUrl: string, downloadName?: string): string => {
    const clean = (fileOrUrl || '').split('?')[0]
    const rawName = clean.split('/').pop() || clean
    let fname = rawName
    try {
      fname = decodeURIComponent(rawName)
    } catch {
      /* 保留原始文件名 */
    }
    const base = `${API_BASE}/api/courses/${encodeURIComponent(id)}/download/kp/${encodeURIComponent(fname)}`
    return withToken(downloadName ? `${base}?name=${encodeURIComponent(downloadName)}` : base)
  },
  /** 下载音视频与字幕：整章视频 / 字幕文件直接下载，音频与分页视频打成 zip */
  downloadUrl: (id: string, kind: MediaDownload) =>
    withToken(`${API_BASE}/api/courses/${encodeURIComponent(id)}/download/${kind}`),
  notesHistory: (id: string, index: number) =>
    get<NotesHistory>(`/api/courses/${encodeURIComponent(id)}/pages/${index}/notes/history`),
  /** 用真实音频量实测语速（只读、不联网） */
  speechRate: (id: string) => get<SpeechRateReport>(`/api/courses/${encodeURIComponent(id)}/speech-rate`, 30000),
  /* ---------------------------------------------------------- 任务编排 */
  /** 上传本地课件（.ppt / .pptx / .pdf / 压缩包）到本机服务的 data/imported/ */
  importCourseware: (file: File, to: ImportDestination = {}) => {
    const form = new FormData()
    form.append('file', file)
    if (to.courseId) form.append('courseId', to.courseId)
    if (to.newCourse) form.append('newCourse', to.newCourse)
    return postForm<ImportResult>('/api/import', form)
  },
  /** 直接上传一组幻灯片图片（.png / .jpg / .webp），后端按自然顺序自动打包为免 Office 的 .pdf 课件 */
  importImages: (files: File[], chapterName: string, to: ImportDestination = {}) => {
    const form = new FormData()
    for (const f of files) form.append('files', f)
    if (chapterName.trim()) form.append('chapterName', chapterName.trim())
    if (to.courseId) form.append('courseId', to.courseId)
    if (to.newCourse) form.append('newCourse', to.newCourse)
    return postForm<ImportResult>('/api/import/images', form)
  },
  /* ---------------------------------------------------------- 课程清单（一门课程装几章） */
  catalog: () => get<Catalog>('/api/catalog'),
  createCatalogCourse: (name: string, chapters: string[] = []) =>
    post<Catalog & { course: CatalogCourse }>('/api/catalog/courses', { name, chapters }),
  renameCatalogCourse: (id: string, name: string) =>
    post<Catalog>(`/api/catalog/courses/${encodeURIComponent(id)}`, { name }),
  /** 只删分组，里面的章回到未归类 */
  deleteCatalogCourse: (id: string) => post<Catalog>(`/api/catalog/courses/${encodeURIComponent(id)}/delete`, {}),
  /** 删除课程分组、章节及其产物，文件会进入回收目录 */
  deleteCatalogCourseCascade: (id: string) =>
    post<CatalogDeleteCascadeResult>(`/api/catalog/courses/${encodeURIComponent(id)}/delete-cascade`, {}),
  /** 把章移进某门课程；courseId 为空 = 移到未归类 */
  assignChapters: (chapters: string[], courseId: string) =>
    post<Catalog>('/api/catalog/assign', { chapters, courseId }),
  jobKinds: () => get<{ kinds: JobKind[]; sources: Record<string, string> }>('/api/jobs/kinds'),
  /** 已导入的课件（含还没生成过的） */
  imported: () => get<{ directory: string; files: ImportedFile[] }>('/api/imported'),
  /** pendingRenders：导入后排队渲染画面的课件还剩几份（含正在渲染的） */
  jobs: () => get<{ jobs: JobInfo[]; pendingRenders?: number; pendingRenderCourses?: string[] }>('/api/jobs'),
  /** 把导入的课件排队渲染成图片（不调模型）。没有可用的渲染引擎时 queued 是 0，reason 说原因 */
  renderImported: (paths: string[]) =>
    post<{ queued: number; reason: string }>('/api/imported/render', { paths }),
  job: (id: string) => get<JobInfo>(`/api/jobs/${id}`),
  /** 发起真实任务：跑 CLI 子进程（参数走后端白名单） */
  startJob: (payload: StartJobPayload) => post<JobInfo>('/api/jobs', payload),
  /** 按课程中的全部章节或显式 chapterIds 创建一组普通子任务，groupId 可为 __unassigned */
  startBatchJob: (groupId: string, payload: StartBatchJobPayload) =>
    post<BatchJobResult>('/api/jobs/batch', { ...payload, ...(groupId ? { groupId } : {}) }),
  stopJob: (id: string) => post<JobInfo>(`/api/jobs/${id}/stop`, {}),
  /** 一键停止全部运行中与排队中的任务，绝不触发下一条排队任务继续启动 */
  stopAllJobs: () => post<{ ok: boolean; stopped: number; jobs: JobInfo[] }>('/api/jobs/stop-all', {}),
  /** 重试已失败/已停止/已中断的历史任务（默认断点续传） */
  retryJob: (id: string) => post<JobInfo>(`/api/jobs/${id}/retry`, {}),
  /** 清理所有已结束的历史任务记录 */
  clearFinishedJobs: () => post<{ ok: boolean; cleared: number; jobs: JobInfo[] }>('/api/jobs/clear', {}),
  /* ---------------------------------------------------------- 习题 */
  exercises: (id: string) => get<ExerciseSet>(`/api/courses/${encodeURIComponent(id)}/exercises`),
  /** 出题：调用模型，按用量计费 */
  generateExercises: (
    id: string,
    payload: {
      single: number
      multiple: number
      judge: number
      blank?: number
      short?: number
      pageFrom?: number
      pageTo?: number
      points?: string[]
      pointQuotas?: PointExerciseQuota[]
      stylePreset?: ExerciseStylePreset
      customPrompt?: string
      difficulty?: ExerciseDifficulty | ''
      mentions?: MentionItem[]
    },
  ) => post<ExerciseGenerateResult>(`/api/courses/${encodeURIComponent(id)}/exercises/generate`, payload, 300000),
  /** SSE 实时流式出题：边按题型/知识点批次出题边推送真实进度，最后返回与 generateExercises 一致的完整结果 */
  generateExercisesStream: async (
    id: string,
    payload: {
      single: number
      multiple: number
      judge: number
      blank?: number
      short?: number
      pageFrom?: number
      pageTo?: number
      points?: string[]
      pointQuotas?: PointExerciseQuota[]
      stylePreset?: ExerciseStylePreset
      customPrompt?: string
      difficulty?: ExerciseDifficulty | ''
      mentions?: MentionItem[]
    },
    handlers: {
      onProgress?: (info: {
        percent: number
        stage: string
        done: number
        total: number
        completedBatches: number
        totalBatches: number
      }) => void
      signal?: AbortSignal
    } = {},
  ): Promise<ExerciseGenerateResult> => {
    const res = await fetch(`${API_BASE}/api/courses/${encodeURIComponent(id)}/exercises/generate/stream`, {
      method: 'POST',
      headers: authHeaders({ 'Content-Type': 'application/json', Accept: 'text/event-stream' }),
      body: JSON.stringify(payload),
      signal: handlers.signal,
    })
    if (!res.ok) {
      let msg = res.statusText || '请求失败'
      try {
        const err = (await res.json()) as { message?: string; description?: string }
        msg = err.message || err.description || msg
      } catch {
        /* ignore */
      }
      throw new ApiError(msg, res.status)
    }
    const reader = res.body?.getReader()
    if (!reader) throw new ApiError('浏览器不支持流式响应', 0)
    const decoder = new TextDecoder('utf-8')
    let buffer = ''
    let eventName = 'message'
    let finalResult: ExerciseGenerateResult | null = null
    let streamError = ''
    const dispatch = (evt: string, rawData: string) => {
      if (!rawData) return
      try {
        const parsed = JSON.parse(rawData)
        if (evt === 'progress') handlers.onProgress?.(parsed)
        else if (evt === 'done') finalResult = parsed as ExerciseGenerateResult
        else if (evt === 'error') streamError = String(parsed.error ?? '生成失败')
      } catch {
        /* ignore malformed chunk */
      }
    }
    while (true) {
      const { value, done } = await reader.read()
      if (done) break
      buffer += decoder.decode(value, { stream: true })
      const lines = buffer.split(/\r?\n/)
      buffer = lines.pop() ?? ''
      for (const line of lines) {
        if (!line) {
          eventName = 'message'
          continue
        }
        if (line.startsWith(':')) continue
        if (line.startsWith('event:')) {
          eventName = line.slice(6).trim()
        } else if (line.startsWith('data:')) {
          dispatch(eventName, line.slice(5).trim())
        }
      }
    }
    if (buffer.trim().startsWith('data:')) {
      dispatch(eventName, buffer.trim().slice(5).trim())
    }
    if (streamError) throw new ApiError(streamError, 500)
    if (!finalResult) throw new ApiError('出题流提前结束，未收到结果', 0)
    return finalResult
  },
  updateQuestion: (id: string, qid: string, patch: Record<string, unknown>) =>
    post<ExerciseSet>(`/api/courses/${encodeURIComponent(id)}/exercises/${qid}`, patch),
  aiEditQuestion: (
    id: string,
    qid: string,
    payload: {
      instruction: string
      current?: {
        question: string
        options?: Record<string, string>
        answer?: string | string[]
        explanation?: string
        difficulty?: ExerciseDifficulty | ''
        page?: number
      }
    },
  ) =>
    post<{ ok: boolean; question: Question }>(
      `/api/courses/${encodeURIComponent(id)}/exercises/${encodeURIComponent(qid)}/ai-edit`,
      payload,
      90000,
    ),
  reviewAllQuestions: (id: string, reviewed: boolean, ids?: string[]) =>
    post<ExerciseSet>(
      `/api/courses/${encodeURIComponent(id)}/exercises/review-all`,
      ids?.length ? { reviewed, ids } : { reviewed },
    ),
  validateExercises: (id: string, scope: 'chapter' | 'course' = 'chapter') =>
    get<ExerciseValidation>(`/api/courses/${encodeURIComponent(id)}/exercises/validate?scope=${scope}`),
  exercisesExportUrl: (id: string, format: 'xuexitong' | 'docx' | 'txt' | 'generic' = 'xuexitong', scope: 'chapter' | 'course' = 'chapter') =>
    withToken(`${API_BASE}/api/courses/${encodeURIComponent(id)}/exercises/export?format=${format}&scope=${scope}`),
  allExercisesExportUrl: (group?: string): string =>
    withToken(
      group ? `${API_BASE}/api/exercises/export.xlsx?group=${encodeURIComponent(group)}` : `${API_BASE}/api/exercises/export.xlsx`,
    ),
  /** 已有习题挂到知识图谱的知识点上：调用模型，按用量计费 */
  linkExerciseKnowledge: (id: string) =>
    post<ExerciseLinkResult>(`/api/courses/${encodeURIComponent(id)}/exercises/link-knowledge`, {}, 300000),
  /* ---------------------------------------------------------- 试卷（课程级） */
  exams: (groupId: string) =>
    get<{ courseId: string; courseName: string; exams: ExamItem[]; inventory: ExamInventory }>(
      `/api/catalog/courses/${encodeURIComponent(groupId)}/exams`,
    ),
  examGaps: (
    groupId: string,
    payload: {
      chapters: string[]
      sections: ExamSectionBlueprint[]
      abMode?: boolean
      maxOverlapRate?: number
      includeUnreviewed?: boolean
      multiplier?: number
    },
  ) => post<ExamGapReport>(`/api/catalog/courses/${encodeURIComponent(groupId)}/exams/gaps`, payload),
  generateExam: (
    groupId: string,
    payload: {
      title: string
      subtitle?: string
      examMode?: string
      durationMinutes?: number
      totalScore?: number
      abMode?: boolean
      maxOverlapRate?: number
      includeUnreviewed?: boolean
      chapters: string[]
      chapterWeights?: Record<string, number>
      sections: ExamSectionBlueprint[]
    },
  ) =>
    post<{ exam: ExamItem; exams: ExamItem[]; inventory: ExamInventory }>(
      `/api/catalog/courses/${encodeURIComponent(groupId)}/exams/generate`,
      payload,
      30000,
    ),
  fillExamGaps: (
    groupId: string,
    payload: {
      chapters: string[]
      chapterWeights?: Record<string, number>
      sections: ExamSectionBlueprint[]
      abMode?: boolean
      maxOverlapRate?: number
      includeUnreviewed?: boolean
      multiplier?: number
    },
  ) =>
    post<{
      added: number
      byChapter: Record<string, number>
      addedIdsByChapter?: Record<string, string[]>
      notes: string[]
      costCny: number
      inventory: ExamInventory
    }>(
      `/api/catalog/courses/${encodeURIComponent(groupId)}/exams/fill-gaps`,
      payload,
      300000,
    ),
  updateExam: (groupId: string, examId: string, patch: Record<string, unknown>) =>
    post<{ exam?: ExamItem; deleted?: boolean; exams: ExamItem[] }>(
      `/api/catalog/courses/${encodeURIComponent(groupId)}/exams/${encodeURIComponent(examId)}`,
      patch,
    ),
  examCandidates: (groupId: string, examId: string, variant: 'A' | 'B', uid = '', qtype = '') => {
    const qs = new URLSearchParams({ variant })
    if (uid) qs.set('uid', uid)
    if (qtype) qs.set('type', qtype)
    return get<{ candidates: ExamCandidate[] }>(
      `/api/catalog/courses/${encodeURIComponent(groupId)}/exams/${encodeURIComponent(examId)}/candidates?${qs.toString()}`,
    )
  },
  examExportUrl: (groupId: string, examId: string, kind: ExamExportKind, variant: 'A' | 'B' = 'A') =>
    withToken(
      `${API_BASE}/api/catalog/courses/${encodeURIComponent(groupId)}/exams/${encodeURIComponent(examId)}/export?kind=${kind}&variant=${variant}`,
    ),
  /* ---------------------------------------------------------- 读音 */
  readings: (id: string) => get<Readings>(`/api/courses/${encodeURIComponent(id)}/readings`, 15000),
  saveReadings: (id: string, items: { term: string; reading: string }[]) =>
    post<Readings>(`/api/courses/${encodeURIComponent(id)}/readings`, { items }, 20000),
  /** 试听一小段文字：千问、DeepSeek 的音色用「模型分配 → 语音合成」那家合成（计费，记账）；edge-tts 音色不计费 */
  ttsPreview: (text: string, voice?: string) => postBlob('/api/tts/preview', { text, voice }),
  /** 试听音色：传 voice 与可选示例文本，返回音频 Blob */
  previewVoice: (voice: string, text?: string): Promise<Blob> =>
    postBlob('/api/tts/preview', text !== undefined ? { voice, text } : { voice }),
  /* ---------------------------------------------------------- 声音复刻（我的声音） */
  /** 查询专属复刻音色列表；`sync=true` 时同步阿里云百炼空间已有的复刻音色 */
  clonedVoices: (sync = false) =>
    get<{ voices: ClonedVoice[]; added?: number; providers: ProviderSettings }>(
      `/api/voices/clones${sync ? '?sync=1' : ''}`,
      sync ? 25000 : 10000,
    ),
  /** 读取桌面端拖入的本机音频样本，返回 File 供复刻弹窗回放、检测时长与提交 */
  readLocalVoiceSample: async (path: string): Promise<File> => {
    const blob = await postBlob('/api/voices/clones/local-sample', { path }, 30000)
    const filename = path.split(/[\\/]/).pop() || 'voice-sample.wav'
    return new File([blob], filename, { type: blob.type || 'application/octet-stream' })
  },
  /** 上传麦克风录音或本地音频样本创建专属复刻音色 */
  createClonedVoice: (file: Blob | File, filename: string, name: string, setDefault = true) => {
    const form = new FormData()
    form.append('file', file, filename)
    if (name.trim()) form.append('name', name.trim())
    form.append('setDefault', setDefault ? 'true' : 'false')
    return postForm<{ voice: ClonedVoice; voices: ClonedVoice[]; providers: ProviderSettings }>(
      '/api/voices/clones',
      form,
      120000,
    )
  },
  renameClonedVoice: (id: string, name: string) =>
    post<{ voice: ClonedVoice; voices: ClonedVoice[]; providers: ProviderSettings }>(
      `/api/voices/clones/${encodeURIComponent(id)}/rename`,
      { name },
    ),
  deleteClonedVoice: (id: string) =>
    post<{ deleted: boolean; id: string; voices: ClonedVoice[]; providers: ProviderSettings }>(
      `/api/voices/clones/${encodeURIComponent(id)}/delete`,
      {},
      25000,
    ),
  /* ---------------------------------------------------------- 模型服务商 */
  providers: () => get<ProviderSettings>('/api/settings/providers'),
  /** 保存地址、模型、思考开关、分工。不含 Key */
  saveProviders: (payload: {
    providers: Omit<SavedProvider, 'hasKey' | 'keyTail'>[]
    roles: { text: string; vision: string; tts: string }
  }) => post<ProviderSettings>('/api/settings/providers', payload),
  setTaskThinking: (values: Partial<TaskThinking>) => post<ProviderSettings>('/api/settings/task-thinking', values),
  /** 设置语音合成默认音色（按引擎分别保存） */
  setDefaultVoice: (voice: string) => post<ProviderSettings>('/api/settings/default-voice', { voice }),
  /** 设置统一讲稿风格与自定义口播提示词 */
  setScriptStyle: (values: ScriptStyle) => post<ProviderSettings>('/api/settings/script-style', values),
  /** 设置默认出题风格与自定义命题要求 */
  setExerciseStyle: (values: ExerciseStyle) => post<ProviderSettings>('/api/settings/exercise-style', values),
  /** 设置批量生成并发章数（1～4） */
  setBatchConcurrency: (concurrency: number) =>
    post<ProviderSettings>('/api/settings/batch-concurrency', { concurrency }),
  /* ---------------------------------------------------------- AI 备课共创助手 */
  assistantMentions: (groupId?: string, chapterId?: string) => {
    const qs = new URLSearchParams()
    if (groupId) qs.set('group', groupId)
    if (chapterId) qs.set('chapter', chapterId)
    const suffix = qs.toString() ? `?${qs.toString()}` : ''
    return get<MentionCatalog>(`/api/assistant/mentions${suffix}`)
  },
  assistantSessions: (chapterId?: string, mode?: AssistantMode | '') => {
    const qs = new URLSearchParams()
    if (chapterId) qs.set('chapter', chapterId)
    if (mode) qs.set('mode', mode)
    const suffix = qs.toString() ? `?${qs.toString()}` : ''
    return get<{ sessions: AssistantSession[] }>(`/api/assistant/sessions${suffix}`)
  },
  assistantDeleteSessions: (scopes: string[]) =>
    post<{ ok: boolean; deleted: number }>('/api/assistant/sessions/delete', { scopes }),
  assistantUpdateSessionMeta: (payload: { scope: string; title?: string; pinned?: boolean }) =>
    post<{ ok: boolean; meta: { scope: string; title: string; pinned: boolean } }>('/api/assistant/sessions/meta', payload),
  assistantExportUrl: (scope: string) =>
    withToken(`${API_BASE}/api/assistant/sessions/export?scope=${encodeURIComponent(scope)}`),
  assistantDeleteMessages: (ids: string[]) =>
    post<{ ok: boolean; deleted: number }>('/api/assistant/messages/delete', { ids }),
  exercisesBatchDelete: (items: Array<{ chapterId: string; id: string }>) =>
    post<{ ok: boolean; deleted: number }>('/api/exercises/batch-delete', { items }),
  exercisesBatchReview: (items: Array<{ chapterId: string; id: string }>, reviewed: boolean) =>
    post<{ ok: boolean; updated: number; reviewed: boolean }>('/api/exercises/batch-review', { items, reviewed }),
  exercisesBatchAiEdit: (items: Array<{ chapterId: string; id: string }>, instruction: string) =>
    post<{ ok: boolean; updated: number; failed: number; errors: string[] }>(
      '/api/exercises/batch-ai-edit',
      {
        items,
        instruction,
      },
      300000,
    ),
  assistantHistory: (scope: string) =>
    get<{ scope: string; messages: AssistantMessage[] }>(`/api/assistant/history?scope=${encodeURIComponent(scope)}`),
  assistantClearHistory: (scope: string) =>
    post<{ ok: boolean; scope: string; deleted: number }>('/api/assistant/history/clear', { scope }),
  assistantGenerateExercises: (payload: {
    scope: string
    groupId?: string
    chapterId?: string
    prompt: string
    mentions?: MentionItem[]
    stylePreset?: ExerciseStylePreset
    customPrompt?: string
    counts?: Partial<Record<QuestionType, number>>
    providerId?: string
    model?: string
    thinking?: 'on' | 'off'
  }) => post<AssistantExerciseResult>('/api/assistant/exercises', payload, 300000),
  importDraftExercises: (chapterId: string, questions: AssistantDraftQuestion[], messageId?: string) =>
    post<ImportDraftResult>(
      `/api/courses/${encodeURIComponent(chapterId)}/exercises/import-draft`,
      { questions, messageId },
      60000,
    ),
  assistantRewrite: (payload: {
    scope: string
    groupId?: string
    chapterId?: string
    activePage?: number
    target: RewriteTarget
    prompt: string
    mentions?: MentionItem[]
    providerId?: string
    model?: string
    thinking?: 'on' | 'off'
  }) => post<AssistantRewriteResult>('/api/assistant/rewrite', payload, 240000),
  assistantApplyRewrite: (payload: {
    items: Array<{ draftId: string; chapterId: string; page: number; target: RewriteTarget; text: string }>
    messageId?: string
    syncScript?: boolean
  }) => post<AssistantRewriteApplyResult>('/api/assistant/rewrite/apply', payload, 180000),
  assistantInlineEdit: (payload: {
    chapterId?: string
    page?: number
    target: RewriteTarget
    selectedText: string
    fullText?: string
    instruction: string
    providerId?: string
    model?: string
    thinking?: 'on' | 'off'
  }) => post<AssistantInlineEditResult>('/api/assistant/inline-edit', payload, 120000),
  assistantTemplates: () => get<{ templates: PromptTemplate[] }>('/api/assistant/templates'),
  saveAssistantTemplate: (payload: Partial<PromptTemplate> & { name: string; prompt: string }) =>
    post<{ template: PromptTemplate; templates: PromptTemplate[] }>('/api/assistant/templates', payload),
  deleteAssistantTemplate: (id: string) =>
    post<{ deleted: boolean; templates: PromptTemplate[] }>(
      `/api/assistant/templates/${encodeURIComponent(id)}/delete`,
      {},
    ),
  importAssistantTemplates: (templates: unknown[]) =>
    post<{ imported: number; skipped: number; templates: PromptTemplate[] }>('/api/assistant/templates/import', {
      templates,
    }),
  /** SSE 流式对话（fetch + ReadableStream，无第三方依赖） */
  assistantChatStream: async (
    payload: {
      scope: string
      groupId?: string
      chapterId?: string
      prompt: string
      mentions?: MentionItem[]
      providerId?: string
      model?: string
      thinking?: 'on' | 'off'
    },
    handlers: {
      onMeta?: (data: { userMessage: AssistantMessage; sources: AssistantSource[]; model: string }) => void
      onReasoning?: (text: string) => void
      onDelta?: (text: string) => void
      onDone?: (data: { message: AssistantMessage; costCny: number }) => void
      onError?: (message: string) => void
      signal?: AbortSignal
    },
  ): Promise<void> => {
    const res = await fetch(`${API_BASE}/api/assistant/chat`, {
      method: 'POST',
      headers: authHeaders({ 'Content-Type': 'application/json', Accept: 'text/event-stream' }),
      body: JSON.stringify(payload),
      signal: handlers.signal,
    })
    if (!res.ok) {
      let msg = res.statusText || '请求失败'
      try {
        const err = (await res.json()) as { message?: string; description?: string }
        msg = err.message || err.description || msg
      } catch {
        /* ignore */
      }
      throw new ApiError(msg, res.status)
    }
    const reader = res.body?.getReader()
    if (!reader) throw new ApiError('浏览器不支持流式响应', 0)
    const decoder = new TextDecoder('utf-8')
    let buffer = ''
    let eventName = 'message'
    const dispatch = (evt: string, rawData: string) => {
      if (!rawData) return
      try {
        const parsed = JSON.parse(rawData)
        if (evt === 'meta') handlers.onMeta?.(parsed)
        else if (evt === 'reasoning') handlers.onReasoning?.(String(parsed.text ?? ''))
        else if (evt === 'delta') handlers.onDelta?.(String(parsed.text ?? ''))
        else if (evt === 'done') handlers.onDone?.(parsed)
        else if (evt === 'error') handlers.onError?.(String(parsed.error ?? '生成失败'))
      } catch {
        /* ignore malformed chunk */
      }
    }
    while (true) {
      const { value, done } = await reader.read()
      if (done) break
      buffer += decoder.decode(value, { stream: true })
      const frames = buffer.split(/\r?\n\r?\n/)
      buffer = frames.pop() ?? ''
      for (const frame of frames) {
        eventName = 'message'
        const dataLines: string[] = []
        for (const line of frame.split(/\r?\n/)) {
          if (line.startsWith('event:')) eventName = line.slice(6).trim()
          else if (line.startsWith('data:')) dataLines.push(line.slice(5).trim())
        }
        dispatch(eventName, dataLines.join('\n'))
      }
    }
  },
  /** 记录当前数据目录已完成或跳过初始设置 */
  setSetupDone: (done = true) => post<ProviderSettings>('/api/settings/setup-done', { done }),
  /** 存 Key（空串 = 清掉）。后端加密入库，响应里没有 Key */
  setProviderKey: (id: string, apiKey: string) =>
    post<ProviderSettings>(`/api/settings/providers/${encodeURIComponent(id)}/key`, { apiKey }),
  /** 用已存的 Key 真发一次最小请求；传入 scope 可按模块隔离测试 */
  testProvider: (id: string, scope: ProviderTestScope = 'all') =>
    post<ProviderTestResult>(`/api/settings/providers/${encodeURIComponent(id)}/test`, { scope }, 45000),
  /** 用已存的 Key 向服务商 GET /models 拉取该 Key 下全部可用模型 */
  providerModels: (id: string) =>
    get<{ ok: boolean; models: string[]; count: number; error: string }>(
      `/api/settings/providers/${encodeURIComponent(id)}/models`,
      20000,
    ),
}
