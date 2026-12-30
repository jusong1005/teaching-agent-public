<script setup lang="ts">
/** 知识图谱：课程 → 章 → 节 → 知识点。
 *
 *  - 节从课件的标题编号读，知识点由模型按节从讲义里抽（「生成知识点」），和左栏是同一份数据（`知识点.json`）；
 *  - 两种看法：树形（从左往右，默认）和环形（根在中间往外一圈圈展开）；滚轮缩放、拖动平移；
 *    课程里只有一章时根就是这一章，不再多画一层课程；
 *  - 环形：每一圈的半径按这一圈节点名字的宽度留，节名沿半径朝里写、知识点名朝外写，连线是弧线，
 *    节名不会和中间的章名、往外散开的连线挤在一起；
 *  - 点知识点：右边写出它的说明、讲到它的 PPT 页（并排预览，知识点在讲义里标出来）和考它的习题。
 *    习题用后端对好的 `graph_points`，和习题栏的标签一致，不用重新出题。
 */
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'

import AppIcon from '@/components/AppIcon.vue'
import EmptyState from '@/components/EmptyState.vue'
import { focusExercise } from '@/components/course/ExercisesPane.vue'
import KnowledgeDialog from '@/components/course/KnowledgeDialog.vue'
import PagePreview from '@/components/course/PagePreview.vue'
import { consumePendingViewState, registerViewStateHook } from '@/lib/navHistory'
import {
  ApiError,
  api,
  fileUrl,
  type Knowledge,
  type KnowledgeAiEditResult,
  type KnowledgeVideo,
  type Question,
} from '@/api/client'
import { cleanChapterTitle, formatDuration, pageRanges } from '@/lib/format'
import { knowledgeLabel, matchKnowledgeVideo, pointCount, runGenerateKnowledge } from '@/lib/knowledge'
import { useAssistantStore } from '@/stores/assistant'
import { useLiveStore } from '@/stores/live'
import { useProviderStore } from '@/stores/providers'

type Kind = 'course' | 'chapter' | 'section' | 'point'

const BRANCH_COLORS = [
  '#0c7483', // Studio Teal
  '#2d865e', // Sage Jade
  '#c67227', // Ochre Amber
  '#5d57ac', // Atelier Indigo
  '#2871b2', // Mineral Cobalt
  '#b44b60', // Terracotta Rose
  '#198593', // Seafoam Cyan
  '#8c6728', // Warm Bronze
] as const

const ASTROLABE_DARK_COLORS = [
  '#38bdf8', // Sky Star
  '#4ade80', // Emerald Glow
  '#fbbf24', // Solar Amber
  '#a78bfa', // Nebula Violet
  '#60a5fa', // Celestial Blue
  '#fb7185', // Crimson Nova
  '#2dd4bf', // Cyan Comet
  '#f59e0b', // Warm Gold
] as const

interface GNode {
  id: string
  kind: Kind
  label: string
  full: string
  /** 知识点的名字（不带编号），和习题的 `graph_points` 对照用 */
  name: string
  chapterId: string
  sectionIndex?: number
  pointIndex?: number
  pages: number[]
  brief: string
  color: string
  children: GNode[]
  parent: GNode | null
  depth: number
  x: number
  y: number
}

const live = useLiveStore()
const assistant = useAssistantStore()
const providers = useProviderStore()
const route = useRoute()
const router = useRouter()
const ALL = '__all'
const VIEW_KEY = 'ta.graphView'

function loadView(): 'radial' | 'tree' {
  try {
    return localStorage.getItem(VIEW_KEY) === 'radial' ? 'radial' : 'tree'
  } catch {
    return 'tree'
  }
}

const group = computed(() => live.currentGroup)
const courseTitle = computed(() => {
  const g = group.value
  if (!g || g.virtual || g.name === '未归类') return '全部章节'
  return g.name
})
const chapters = computed(() => (group.value?.chapters ?? []).filter((c) => c.summary))
function resolveDefaultScope(): string {
  const cur = live.currentId
  if (cur && chapters.value.some((c) => c.id === cur)) return cur
  return chapters.value[0]?.id ?? ALL
}

const scope = ref<string>(resolveDefaultScope())
const view = ref<'radial' | 'tree'>(loadView())
const radialMode = ref<'progressive' | 'all'>('progressive')
const radialPath = ref<string[]>([])
const panelOpen = ref(true)
let autoHiddenPanelByAi = false

function togglePanel() {
  autoHiddenPanelByAi = false
  panelOpen.value = !panelOpen.value
  requestAnimationFrame(() => fit(false))
}

watch(
  () => [assistant.open, assistant.isOverlay] as const,
  ([open, overlay]) => {
    const dockedOpen = open && !overlay
    if (dockedOpen && panelOpen.value && typeof window !== 'undefined' && window.innerWidth < 1520) {
      panelOpen.value = false
      autoHiddenPanelByAi = true
      requestAnimationFrame(() => fit(false))
    } else if (!dockedOpen && autoHiddenPanelByAi) {
      panelOpen.value = true
      autoHiddenPanelByAi = false
      requestAnimationFrame(() => fit(false))
    }
  },
  { immediate: true },
)
function setView(next: 'radial' | 'tree') {
  view.value = next
  try {
    localStorage.setItem(VIEW_KEY, next)
  } catch {
    /* 存不了不影响使用 */
  }
}

function askNodeWithAi(node: GNode, mode: 'ask' | 'rewrite' | 'exercise') {
  if (node.kind === 'point') {
    const chLabel = cleanChapterTitle(node.chapterId) || node.chapterId
    const mention = {
      id: `point:${node.chapterId}:${node.name}`,
      kind: 'point' as const,
      label: node.name,
      sub: `${chLabel}${node.pages.length ? ` · 第 ${pageRanges(node.pages)} 页` : ''}`,
      chapterId: node.chapterId,
      chapterTitle: chLabel,
      section: node.parent?.full ?? '',
      title: node.name,
      brief: node.brief,
      pages: [...node.pages],
    }
    assistant.openWithMention(mention, { mode, replaceMentions: true })
    if (mode === 'ask') {
      if (node.chapterId && live.currentId !== node.chapterId) void live.selectCourse(node.chapterId)
      void router.push('/ask')
    }
    return
  }
  if (node.kind === 'chapter' && node.chapterId) {
    const chLabel = cleanChapterTitle(node.chapterId) || node.chapterId
    assistant.openWithMention(
      {
        id: `chapter:${node.chapterId}`,
        kind: 'chapter',
        label: chLabel,
        chapterId: node.chapterId,
        chapterTitle: chLabel,
      },
      { mode, replaceMentions: true },
    )
    if (mode === 'ask') {
      if (live.currentId !== node.chapterId) void live.selectCourse(node.chapterId)
      void router.push('/ask')
    }
  }
}

/* ------------------------------------------------------------ 知识图谱节点 AI 修改 / 拓展弹窗 */

interface AiGraphTarget {
  chapterId: string
  nodeKind: 'point' | 'section'
  sectionIndex: number
  pointIndex: number | null
  label: string
  brief: string
  pages: number[]
}

const aiEditOpen = ref(false)
const aiEditTarget = ref<AiGraphTarget | null>(null)
const aiEditInstruction = ref('')
const aiEditLoading = ref(false)
const aiEditSaving = ref(false)
const aiEditPreview = ref<KnowledgeAiEditResult | null>(null)

const POINT_AI_CHIPS: ReadonlyArray<{ label: string; prompt: string }> = [
  { label: '拆分为 2~3 个子知识点', prompt: '把这个知识点拆分成 2~3 个粒度更细、层次清晰的子知识点，合理分配对应页码并写出简介。' },
  { label: '面向研究生深化简介与目标', prompt: '优化该知识点的简介与教学目标，提高学术深度，面向研究生突出底层机制与边界条件。' },
  { label: '拓展 2 个前沿 / 工程应用节点', prompt: '保留当前知识点，并在其后拓展补充 2 个紧密相关的工程应用或科研前沿延伸知识点。' },
  { label: '精简规范名称与简介', prompt: '精简规范该知识点的名称和简介，去掉冗余修饰词，并补充合适的重点/难点/考点标签。' },
]

const SECTION_AI_CHIPS: ReadonlyArray<{ label: string; prompt: string }> = [
  { label: '补充 2 个拓展进阶知识点', prompt: '保留本节现有知识点，并补充 2 个适合课堂延伸或高阶探究的新知识点。' },
  { label: '重组精简本节知识结构', prompt: '重新梳理本节知识点，合并重复项、规范命名并理清先后逻辑与简明简介。' },
  { label: '按研究生层次细化本节', prompt: '把本节知识点拆细并深化简介与教学目标，突出原理分析与工程实践。' },
]

const ACTION_BADGE: Record<KnowledgeAiEditResult['action'], string> = {
  update: '优化更新',
  split: '拆分细化',
  expand: '拓展新增',
  replace_points: '重构列表',
}

function openAiEditNode(node: GNode) {
  if ((node.kind !== 'point' && node.kind !== 'section') || node.sectionIndex === undefined || !node.chapterId) {
    return
  }
  aiEditTarget.value = {
    chapterId: node.chapterId,
    nodeKind: node.kind,
    sectionIndex: node.sectionIndex,
    pointIndex: node.kind === 'point' ? (node.pointIndex ?? 0) : null,
    label: node.full,
    brief: node.brief,
    pages: [...node.pages],
  }
  aiEditInstruction.value = ''
  aiEditPreview.value = null
  aiEditOpen.value = true
}

async function generateAiNodePreview(quickPrompt?: string) {
  const tgt = aiEditTarget.value
  if (!tgt || aiEditLoading.value) return
  if (!providers.hasOwnKey) {
    ElMessage.warning('尚未配置文本模型 API Key，请先到设置页填写')
    void router.push('/settings')
    return
  }
  const inst = (quickPrompt ?? aiEditInstruction.value).trim()
  if (!inst) {
    ElMessage.warning('请点选快捷指令或输入具体的修改/拓展要求')
    return
  }
  aiEditInstruction.value = inst
  aiEditLoading.value = true
  try {
    aiEditPreview.value = await api.aiEditKnowledgeNode(tgt.chapterId, {
      nodeKind: tgt.nodeKind,
      sectionIndex: tgt.sectionIndex,
      pointIndex: tgt.pointIndex,
      instruction: inst,
      ...assistant.modelOverrideParams,
    })
  } catch (error) {
    const msg = error instanceof ApiError ? error.message : error instanceof Error ? error.message : String(error)
    ElMessage.error(`生成预览失败：${msg}`)
  } finally {
    aiEditLoading.value = false
  }
}

async function confirmSaveAiNode() {
  const tgt = aiEditTarget.value
  const preview = aiEditPreview.value
  if (!tgt || !preview || aiEditSaving.value) return
  aiEditSaving.value = true
  try {
    const saved = await api.saveKnowledge(tgt.chapterId, preview.nextSections)
    live.setKnowledge(tgt.chapterId, saved)
    aiEditOpen.value = false
    aiEditPreview.value = null
    ElMessage.success(`已更新知识图谱：${preview.summary}`)
  } catch (error) {
    const msg = error instanceof ApiError ? error.message : error instanceof Error ? error.message : String(error)
    ElMessage.error(`保存知识图谱失败：${msg}`)
  } finally {
    aiEditSaving.value = false
  }
}
const editOpen = ref(false)

const knowledge = ref<Record<string, Knowledge>>({})
const questions = ref<Record<string, Question[]>>({})
const selectedId = ref('')
const chapterVideos = ref<Record<string, KnowledgeVideo[]>>({})
const loading = ref(false)
const exportChapterId = computed(() => (scope.value !== ALL ? scope.value : (chapters.value[0]?.id ?? '')))
const exportScope = computed<'chapter' | 'course'>(() => (scope.value === ALL && chapters.value.length > 1 ? 'course' : 'chapter'))
const hasSections = computed(() => Object.values(knowledge.value).some((k) => k.sections.length > 0))

async function load() {
  chapterVideos.value = {}
  const ids = chapters.value.map((c) => c.id)
  if (!ids.length) {
    knowledge.value = {}
    questions.value = {}
    return
  }
  loading.value = true
  try {
    const results = await Promise.all(
      ids.map(async (id) => {
        const [k, ex] = await Promise.all([
          api.knowledge(id).catch(() => null),
          api.exercises(id).catch(() => null),
        ])
        return [id, k, ex?.questions ?? []] as const
      }),
    )
    knowledge.value = Object.fromEntries(results.filter(([, k]) => k).map(([id, k]) => [id, k as Knowledge]))
    questions.value = Object.fromEntries(results.map(([id, , q]) => [id, q]))
  } finally {
    loading.value = false
  }
}

watch(
  () => `${group.value?.id}|${chapters.value.map((c) => c.id).join(',')}|${live.knowledgeVersion}|${live.exerciseVersion}`,
  () => void load(),
  { immediate: true },
)
watch(
  () => group.value?.id,
  () => {
    scope.value = resolveDefaultScope()
    selectedId.value = ''
    radialPath.value = []
  },
)

let suppressScopeReset = false
watch(
  () => scope.value,
  () => {
    if (suppressScopeReset) return
    radialPath.value = []
    selectedId.value = ''
    hoveredId.value = ''
  },
)

watch(
  () => chapters.value.map((c) => c.id).join('|'),
  () => {
    if (scope.value !== ALL && !chapters.value.some((c) => c.id === scope.value)) {
      scope.value = resolveDefaultScope()
    }
  },
)

// 点选画布节点时，如果详情栏收起了，自动展开展示该节点信息（逐层星环下仅在选中叶子知识点时自动拉出详情，避免展开章/节时打断画布浏览）
watch(
  () => selectedId.value,
  (id) => {
    if (!id || panelOpen.value) return
    if (view.value === 'radial' && radialMode.value === 'progressive') {
      const targetNode = nodes.value.find((n) => n.id === id)
      if (targetNode && targetNode.children.length > 0) return
    }
    autoHiddenPanelByAi = false
    panelOpen.value = true
    requestAnimationFrame(() => fit(false))
  },
)

/* ------------------------------------------------------------ 图的数据 */

function isWideChar(ch: string): boolean {
  const code = ch.charCodeAt(0)
  return (
    code > 0x2e80 ||
    (code >= 0x2010 && code <= 0x203f) ||
    (code >= 0xff00 && code <= 0xffef)
  )
}

function makeNode(partial: Partial<GNode> & Pick<GNode, 'id' | 'kind' | 'label' | 'chapterId'>): GNode {
  return {
    full: partial.label,
    name: partial.label,
    pages: [],
    brief: '',
    color: '#0c7483',
    children: [],
    parent: null,
    depth: 0,
    x: 0,
    y: 0,
    ...partial,
  }
}

function sectionNodesOf(id: string, title: string, secOffset = 0): { sections: GNode[]; nextSecOffset: number } {
  const k = knowledge.value[id]
  const fallbackTitle = cleanChapterTitle(title) || id
  let colorIdx = secOffset
  const sections: GNode[] = []
  ;(k?.sections ?? []).forEach((s, si) => {
    const branchColor = BRANCH_COLORS[colorIdx % BRANCH_COLORS.length]
    colorIdx += 1
    const secPages = [...new Set([...s.pages, ...s.points.flatMap((p) => p.pages)])].sort((a, b) => a - b)
    const rawSecLabel = knowledgeLabel(s)
    const secLabel = rawSecLabel === '本章' || /^\d+(?:\.\d+)+$/.test(rawSecLabel) ? fallbackTitle : rawSecLabel
    const section = makeNode({
      id: `s:${id}:${si}`,
      kind: 'section',
      label: secLabel,
      full: secLabel,
      chapterId: id,
      sectionIndex: si,
      pages: secPages,
      color: branchColor,
    })
    s.points.forEach((p, pi) => {
      const pLabel = knowledgeLabel(p)
      section.children.push(
        makeNode({
          id: `p:${id}:${si}:${pi}`,
          kind: 'point',
          label: pLabel,
          full: pLabel,
          name: p.title,
          chapterId: id,
          sectionIndex: si,
          pointIndex: pi,
          pages: p.pages,
          brief: p.brief ?? '',
          color: branchColor,
        }),
      )
    })
    sections.push(section)
  })
  return { sections, nextSecOffset: colorIdx }
}

function chapterNode(id: string, title: string, secOffset = 0): { node: GNode; nextSecOffset: number } {
  const cleanTitle = cleanChapterTitle(title) || id
  const built = sectionNodesOf(id, cleanTitle, secOffset)
  const node = makeNode({
    id: `c:${id}`,
    kind: 'chapter',
    label: cleanTitle,
    full: cleanTitle,
    chapterId: id,
    color: built.sections[0]?.color ?? BRANCH_COLORS[secOffset % BRANCH_COLORS.length],
    pages: [...new Set(built.sections.flatMap((s) => [...s.pages, ...s.children.flatMap((p) => p.pages)]))].sort((a, b) => a - b),
  })
  node.children = built.sections
  return { node, nextSecOffset: built.sections.length ? built.nextSecOffset : secOffset + 1 }
}

const root = computed<GNode | null>(() => {
  if (!chapters.value.length) return null
  let top: GNode
  if (scope.value === ALL && chapters.value.length > 1) {
    // 课程级图谱按「课程 → 章主题（隐去第X章编号）→ 节主题 → 知识点」展示
    const rootName = courseTitle.value !== '全部章节'
      ? courseTitle.value
      : cleanChapterTitle(chapters.value[0]?.summary?.title ?? chapters.value[0]?.id) || '课程知识图谱'
    top = makeNode({
      id: 'root',
      kind: 'course',
      label: rootName,
      full: rootName,
      chapterId: '',
      color: '#0c7483',
    })
    let secOffset = 0
    top.children = chapters.value.map((c) => {
      const built = chapterNode(c.id, c.summary?.title ?? c.id, secOffset)
      secOffset = built.nextSecOffset
      return built.node
    })
    top.pages = [...new Set(top.children.flatMap((c) => c.pages))].sort((a, b) => a - b)
  } else {
    const c = scope.value === ALL ? chapters.value[0] : chapters.value.find((x) => x.id === scope.value)
    if (!c) return null
    top = chapterNode(c.id, c.summary?.title ?? c.id, 0).node
    top.color = '#0c7483'
  }
  const walk = (node: GNode, depth: number, parent: GNode | null) => {
    node.depth = depth
    node.parent = parent
    node.children.forEach((child) => walk(child, depth + 1, node))
  }
  walk(top, 0, null)
  return top
})

const nodes = computed(() => {
  const out: GNode[] = []
  const walk = (n: GNode) => {
    out.push(n)
    n.children.forEach(walk)
  }
  if (root.value) walk(root.value)
  return out
})

/* ------------------------------------------------------------ 布局 */

/** 叶子按顺序排开；换节空半格、换章空一格，好分清 */
function leafSlots(top: GNode): Map<GNode, number> {
  const slots = new Map<GNode, number>()
  let cursor = 0
  let last: GNode | null = null
  const walk = (n: GNode) => {
    if (!n.children.length) {
      if (last) {
        const chapterChanged = last.chapterId !== n.chapterId
        const parentChanged = last.parent !== n.parent
        cursor += chapterChanged ? 2 : parentChanged ? 1.5 : 1
      }
      slots.set(n, cursor)
      last = n
      return
    }
    n.children.forEach(walk)
  }
  walk(top)
  return slots
}

function settleParents(n: GNode) {
  if (!n.children.length) return
  n.children.forEach((c) => settleParents(c))
  n.y = (n.children[0].y + n.children[n.children.length - 1].y) / 2
}

/**
 * 位置直接写在节点上；模板只读 `placed`（它依赖布局），
 * 以前模板先渲染、布局等到「适应窗口」时才算，所有点都挤在原点。
 */
let measureCtx: CanvasRenderingContext2D | null | undefined
const fontReadyTick = ref(0)
const isDarkTheme = ref(typeof document !== 'undefined' && document.documentElement.getAttribute('data-theme') === 'dark')

function resolveFontFamily(): string {
  if (typeof window !== 'undefined' && typeof document !== 'undefined') {
    const bodyFont = getComputedStyle(document.body).fontFamily
    if (bodyFont) return bodyFont
    const varFont = getComputedStyle(document.documentElement).getPropertyValue('--font-sans').trim()
    if (varFont) return varFont
  }
  return "'Inter', 'PingFang SC', 'Microsoft YaHei', 'Hiragino Sans GB', 'Helvetica Neue', sans-serif"
}

function measureTextWidth(text: string, size: number, weight: number | string = 700): number {
  if (!text) return 0
  if (measureCtx === undefined && typeof document !== 'undefined') {
    measureCtx = document.createElement('canvas').getContext('2d')
  }
  if (measureCtx) {
    measureCtx.font = `${weight} ${size}px ${resolveFontFamily()}`
    // SVG 与 Canvas 字距存在极细微差异，乘 1.04 兜底确保中文引号/英文混排绝不撞边
    return Math.ceil(measureCtx.measureText(text).width * 1.04)
  }
  return Math.ceil([...text].reduce((w, ch) => w + (isWideChar(ch) ? size : size * 0.68), 0))
}

const R = { course: 11, chapter: 8, section: 6, point: 4 } as const

/** 节点文字实际宽度（用于树形布局左侧留白） */
const FONT = { course: 18, chapter: 16, section: 14, point: 14 } as const
function labelWidth(n: GNode): number {
  return measureTextWidth(n.label, FONT[n.kind], 700)
}

interface RadialBox {
  x: number
  y: number
  w: number
  h: number
}

interface RadialLabelPos {
  lx: number
  ly: number
  anchor: 'start' | 'middle' | 'end'
  showMeta: boolean
  box: RadialBox
}

interface RadialRingNode {
  id: string
  groupId: string
  parentId: string
  node: GNode
  ring: number
  r: number
  side: 1 | -1
  x: number
  y: number
  theta: number
  rot: number
  flip: boolean
  label: string
  metaText: string
  hasPages: boolean
  hasChildren: boolean
  hasExpandedChildren: boolean
  isFresh: boolean
  color: string
  labelMode: 'horizontal' | 'radial-in' | 'radial-out'
  labelPos: RadialLabelPos
}

interface RadialRing {
  depth: number
  r: number
  nodes: RadialRingNode[]
  isOuterFresh: boolean
}

interface RadialEdge {
  id: string
  depth: number
  groupId: string
  sourceId: string
  targetId: string
  color: string
  isFresh: boolean
  x1: number
  y1: number
  x2: number
  y2: number
  c1x: number
  c1y: number
  c2x: number
  c2y: number
  d: string
}

interface RadialSector {
  key: string
  groupId: string
  color: string
  nebulaD: string
  arcD: string
}

interface RadialStarDust {
  cx: number
  cy: number
  r: number
  opacity: number
}

interface RadialScene {
  scopeMode: 'course' | 'chapter'
  isExpandAll: boolean
  R0: number
  maxVisibleRing: number
  outerR: number
  coreTitleLines: string[]
  coreSub: string
  sectors: RadialSector[]
  rings: RadialRing[]
  allNodes: RadialRingNode[]
  edges: RadialEdge[]
  stars: RadialStarDust[]
  minX: number
  maxX: number
  minY: number
  maxY: number
}

interface RadialGroup {
  id: string
  node: GNode
  label: string
  color: string
  items: {
    id: string
    node: GNode
    label: string
    metaText: string
    hasPages: boolean
  }[]
}

function hexToRgba(hex: string, alpha: number): string {
  const clean = hex.replace('#', '')
  if (clean.length !== 6) return hex
  const n = parseInt(clean, 16)
  return `rgba(${(n >> 16) & 255}, ${(n >> 8) & 255}, ${n & 255}, ${alpha})`
}

function trimToWidth(text: string, maxW: number, size: number, weight: number | string = 700): string {
  if (measureTextWidth(text, size, weight) <= maxW) return text
  const chars = [...text]
  while (chars.length > 1 && measureTextWidth(`${chars.join('')}…`, size, weight) > maxW) {
    chars.pop()
  }
  return `${chars.join('')}…`
}

function wrapCoreTitle(str: string, maxW = 74): string[] {
  const clean = str.trim() || '知识图谱'
  if (measureTextWidth(clean, 13, 700) <= maxW) return [clean]
  const asciiCjk = clean.match(/^([A-Za-z0-9][A-Za-z0-9\s._+-]{0,10}?)([^\x00-\xff].*)$/)
  if (asciiCjk && asciiCjk[1].trim() && asciiCjk[2].trim()) {
    const p1 = trimToWidth(asciiCjk[1].trim(), maxW, 13, 700)
    const p2 = trimToWidth(asciiCjk[2].trim(), maxW, 13, 700)
    return [p1, p2]
  }
  const chars = [...clean]
  const mid = Math.ceil(chars.length / 2)
  const l1 = trimToWidth(chars.slice(0, mid).join(''), maxW, 13, 700)
  const l2 = trimToWidth(chars.slice(mid).join(''), maxW, 13, 700)
  return l2 ? [l1, l2] : [l1]
}

function countDescendantPoints(n: GNode): number {
  if (n.kind === 'point') return 1
  return n.children.reduce((acc, c) => acc + countDescendantPoints(c), 0)
}

function nodeMetaText(n: GNode): string {
  if (n.kind === 'chapter') {
    const pts = countDescendantPoints(n)
    if (pts > 0 && n.children.length > 0) return `${n.children.length} 节 · ${pts} 点`
    if (n.children.length > 0) return `${n.children.length} 节`
    return n.pages.length ? `P${pageRanges(n.pages)}` : ''
  }
  if (n.kind === 'section') {
    if (n.children.length > 0) return `${n.children.length} 点`
    return n.pages.length ? `P${pageRanges(n.pages)}` : ''
  }
  if (n.children.length > 0) return `${n.children.length} 项`
  return n.pages.length ? `P${pageRanges(n.pages)}` : ''
}

function buildCoreSpoke(R0: number, target: { x: number; y: number; theta: number }) {
  const cos = Math.cos(target.theta)
  const sin = Math.sin(target.theta)
  const x1 = cos * R0
  const y1 = sin * R0
  const x2 = target.x
  const y2 = target.y
  return {
    x1,
    y1,
    x2,
    y2,
    c1x: x1 + (x2 - x1) / 3,
    c1y: y1 + (y2 - y1) / 3,
    c2x: x1 + ((x2 - x1) * 2) / 3,
    c2y: y1 + ((y2 - y1) * 2) / 3,
    d: `M ${x1.toFixed(2)} ${y1.toFixed(2)} L ${x2.toFixed(2)} ${y2.toFixed(2)}`,
  }
}

function buildPolarRadialCurve(
  x1: number,
  y1: number,
  r1: number,
  theta1: number,
  x2: number,
  y2: number,
  r2: number,
  theta2: number,
  c1T = 0.36,
  c2T = 0.64,
) {
  let dTheta = theta2 - theta1
  while (dTheta > Math.PI) dTheta -= Math.PI * 2
  while (dTheta < -Math.PI) dTheta += Math.PI * 2
  const absD = Math.abs(dTheta)
  const c1Factor = absD > 0.35 ? Math.min(0.24, (absD - 0.35) * 0.28) : 0
  const c2Factor = absD > 0.45 ? 0.82 : 0.94
  const rC1 = r1 + (r2 - r1) * c1T
  const rC2 = r1 + (r2 - r1) * c2T
  const thetaC1 = theta1 + dTheta * c1Factor
  const thetaC2 = theta1 + dTheta * c2Factor
  const c1x = Math.cos(thetaC1) * rC1
  const c1y = Math.sin(thetaC1) * rC1
  const c2x = Math.cos(thetaC2) * rC2
  const c2y = Math.sin(thetaC2) * rC2
  return {
    x1,
    y1,
    x2,
    y2,
    c1x,
    c1y,
    c2x,
    c2y,
    d: `M ${x1.toFixed(2)} ${y1.toFixed(2)} C ${c1x.toFixed(2)} ${c1y.toFixed(2)}, ${c2x.toFixed(2)} ${c2y.toFixed(2)}, ${x2.toFixed(2)} ${y2.toFixed(2)}`,
  }
}

function sampleCubic(
  x0: number,
  y0: number,
  c1x: number,
  c1y: number,
  c2x: number,
  c2y: number,
  x3: number,
  y3: number,
  steps = [0.18, 0.42, 0.68],
) {
  return steps.map((t) => {
    const mt = 1 - t
    return {
      x: mt * mt * mt * x0 + 3 * mt * mt * t * c1x + 3 * mt * t * t * c2x + t * t * t * x3,
      y: mt * mt * mt * y0 + 3 * mt * mt * t * c1y + 3 * mt * t * t * c2y + t * t * t * y3,
    }
  })
}

function hemiAngle(theta: number, side: 1 | -1): number {
  if (side > 0) return theta
  return theta < 0 ? theta + Math.PI * 2 : theta
}

function buildAnnularSector(rIn: number, rOut: number, aMin: number, aMax: number): string {
  const large = aMax - aMin > Math.PI ? 1 : 0
  const x0o = Math.cos(aMin) * rOut
  const y0o = Math.sin(aMin) * rOut
  const x1o = Math.cos(aMax) * rOut
  const y1o = Math.sin(aMax) * rOut
  const x1i = Math.cos(aMax) * rIn
  const y1i = Math.sin(aMax) * rIn
  const x0i = Math.cos(aMin) * rIn
  const y0i = Math.sin(aMin) * rIn
  return `M ${x0o.toFixed(2)} ${y0o.toFixed(2)} A ${rOut} ${rOut} 0 ${large} 1 ${x1o.toFixed(2)} ${y1o.toFixed(2)} L ${x1i.toFixed(2)} ${y1i.toFixed(2)} A ${rIn} ${rIn} 0 ${large} 0 ${x0i.toFixed(2)} ${y0i.toFixed(2)} Z`
}

function makeStarDust(outerR: number): RadialStarDust[] {
  const stars: RadialStarDust[] = []
  for (let i = 0; i < 68; i++) {
    const a = ((i * 137.508) % 360) * (Math.PI / 180)
    const r = 68 + ((i * 83) % Math.max(120, Math.round(outerR + 104)))
    stars.push({
      cx: Math.cos(a) * r,
      cy: Math.sin(a) * r,
      r: i % 6 === 0 ? 1.15 : 0.65,
      opacity: i % 6 === 0 ? 0.34 : 0.16,
    })
  }
  return stars
}

function boxesOverlap(a: RadialBox, b: RadialBox, padX = 5, padY = 4): boolean {
  return !(a.x + a.w + padX < b.x || b.x + b.w + padX < a.x || a.y + a.h + padY < b.y || b.y + b.h + padY < a.y)
}

function boxesOverlapArea(a: RadialBox, b: RadialBox, padX = 5, padY = 4): number {
  const ix = Math.max(0, Math.min(a.x + a.w + padX, b.x + b.w + padX) - Math.max(a.x, b.x))
  const iy = Math.max(0, Math.min(a.y + a.h + padY, b.y + b.h + padY) - Math.max(a.y, b.y))
  return ix * iy
}

function resolveProgressiveRing1Labels(
  ring1Nodes: RadialRingNode[],
  R0: number,
  R2: number,
  laterNodes: RadialRingNode[],
  edges: RadialEdge[],
) {
  const obstacles: RadialBox[] = []
  ring1Nodes.forEach((n) => obstacles.push({ x: n.x - 16, y: n.y - 16, w: 32, h: 32 }))
  laterNodes.forEach((n) => {
    obstacles.push({ x: n.x - 14, y: n.y - 12, w: 28, h: 24 })
    obstacles.push(n.labelPos.box)
  })

  const curvePts: { x: number; y: number }[] = []
  edges.forEach((e) => {
    sampleCubic(e.x1, e.y1, e.c1x, e.c1y, e.c2x, e.c2y, e.x2, e.y2, [0.2, 0.45, 0.7]).forEach((pt) => curvePts.push(pt))
  })

  const placed: RadialLabelPos[] = []
  ring1Nodes.forEach((n) => {
    const w = measureTextWidth(n.label, 13, 680) + 8
    const h = 19
    const cos = Math.cos(n.theta)
    const sin = Math.sin(n.theta)
    const nearVert = Math.abs(cos) < 0.35
    const inAnchor: 'start' | 'middle' | 'end' = nearVert ? 'middle' : cos > 0 ? 'end' : 'start'

    const cands: { dx: number; dy: number; anchor: 'start' | 'middle' | 'end' }[] = n.hasExpandedChildren
      ? [
          { dx: 0, dy: sin >= 0 ? -19 : 19, anchor: 'middle' },
          { dx: nearVert ? 0 : -cos * 14, dy: -sin * 16, anchor: inAnchor },
          { dx: -n.side * 16, dy: 0, anchor: n.side > 0 ? 'end' : 'start' },
          { dx: 0, dy: sin >= 0 ? 19 : -19, anchor: 'middle' },
          { dx: -n.side * 14, dy: -16, anchor: n.side > 0 ? 'end' : 'start' },
          { dx: -n.side * 14, dy: 16, anchor: n.side > 0 ? 'end' : 'start' },
        ]
      : [
          { dx: n.side * 13, dy: 0, anchor: n.side > 0 ? 'start' : 'end' },
          { dx: nearVert ? 0 : -cos * 13, dy: -sin * 15, anchor: inAnchor },
          { dx: 0, dy: sin >= 0 ? 18 : -18, anchor: 'middle' },
          { dx: 0, dy: sin >= 0 ? -18 : 18, anchor: 'middle' },
          { dx: -n.side * 15, dy: 0, anchor: n.side > 0 ? 'end' : 'start' },
          { dx: -n.side * 12, dy: -16, anchor: n.side > 0 ? 'end' : 'start' },
        ]

    let chosen: RadialLabelPos | null = null
    let best = Infinity
    cands.forEach((c, ci) => {
      const lx = n.x + c.dx
      const ly = n.y + c.dy
      const bx = c.anchor === 'start' ? lx : c.anchor === 'end' ? lx - w : lx - w / 2
      const by = ly - h / 2
      const box: RadialBox = { x: bx, y: by, w, h }
      let pen = ci * 6
      const nearX = Math.max(box.x, Math.min(0, box.x + box.w))
      const nearY = Math.max(box.y, Math.min(0, box.y + box.h))
      if (Math.hypot(nearX, nearY) < R0 + 12) pen += 100000
      obstacles.forEach((o) => {
        if (boxesOverlap(box, o)) pen += 1400 + boxesOverlapArea(box, o) * 5
      })
      for (const p of placed) {
        if (boxesOverlap(box, p.box)) pen += 5000 + boxesOverlapArea(box, p.box) * 5
      }
      for (const pt of curvePts) {
        if (pt.x >= box.x - 4 && pt.x <= box.x + box.w + 4 && pt.y >= box.y - 3 && pt.y <= box.y + box.h + 3) {
          pen += n.hasExpandedChildren ? 60 : 18
        }
      }
      if (Math.hypot(bx + w / 2, by + h / 2) > R2 - 20) pen += 500
      if (pen < best) {
        best = pen
        chosen = { lx, ly, anchor: c.anchor, showMeta: false, box }
      }
    })
    if (chosen) {
      n.labelPos = chosen
      placed.push(chosen)
    }
  })
}

function resolveExpandAllRing1Labels(
  ring1Nodes: RadialRingNode[],
  R0: number,
  R2: number,
  ring2Nodes: RadialRingNode[],
  edges: RadialEdge[],
) {
  const obstacles: RadialBox[] = []
  ring1Nodes.forEach((n) => obstacles.push({ x: n.x - 16, y: n.y - 16, w: 32, h: 32 }))
  ring2Nodes.forEach((n) => {
    obstacles.push({ x: n.x - 10, y: n.y - 10, w: 20, h: 20 })
    if (n.labelMode === 'radial-in') {
      const lblW = measureTextWidth(n.label, 11.5, 600)
      const rNode = Math.hypot(n.x, n.y)
      for (let step = 0; step <= 9; step++) {
        const rr = rNode - 9 - (lblW * step) / 9
        const px = Math.cos(n.theta) * rr
        const py = Math.sin(n.theta) * rr
        obstacles.push({ x: px - 8, y: py - 8, w: 16, h: 16 })
      }
      return
    }
    if (n.labelMode === 'horizontal') {
      obstacles.push(n.labelPos.box)
    }
  })

  const curvePts: { x: number; y: number }[] = []
  edges.forEach((e) => {
    sampleCubic(e.x1, e.y1, e.c1x, e.c1y, e.c2x, e.c2y, e.x2, e.y2, [0.2, 0.45, 0.7]).forEach((pt) => curvePts.push(pt))
  })

  const hasRadialR2 = ring2Nodes.some((n) => n.labelMode === 'radial-in' || n.labelMode === 'radial-out')
  const r2HasInByParent = new Set<string>()
  ring2Nodes.forEach((n) => {
    if (n.labelMode === 'radial-in') r2HasInByParent.add(n.parentId)
  })
  const placed: RadialLabelPos[] = []
  ring1Nodes.forEach((n) => {
    const w = measureTextWidth(n.label, 13, 680) + 8
    const h = 19
    const cos = Math.cos(n.theta)
    const sin = Math.sin(n.theta)
    const nearVert = Math.abs(cos) < 0.35
    const inAnchor: 'start' | 'middle' | 'end' = nearVert ? 'middle' : cos > 0 ? 'end' : 'start'
    const outAnchor: 'start' | 'end' = n.side > 0 ? 'start' : 'end'
    const childHasRadialIn = r2HasInByParent.has(n.id)

    const cands: { dx: number; dy: number; anchor: 'start' | 'middle' | 'end' }[] = hasRadialR2
      ? childHasRadialIn
        ? [
            { dx: nearVert ? 0 : -cos * 14, dy: -sin * 16, anchor: inAnchor },
            { dx: 0, dy: sin >= 0 ? -18 : 18, anchor: 'middle' },
            { dx: -n.side * 15, dy: sin >= 0 ? -14 : 14, anchor: n.side > 0 ? 'end' : 'start' },
            { dx: -n.side * 15, dy: sin >= 0 ? 14 : -14, anchor: n.side > 0 ? 'end' : 'start' },
            { dx: -n.side * 16, dy: 0, anchor: n.side > 0 ? 'end' : 'start' },
            { dx: -sin * 16, dy: cos * 16, anchor: inAnchor },
            { dx: sin * 16, dy: -cos * 16, anchor: inAnchor },
            { dx: -cos * 28, dy: -sin * 30, anchor: inAnchor },
            { dx: -cos * 28, dy: -sin * 30, anchor: 'middle' },
            { dx: -cos * 36, dy: -sin * 38, anchor: inAnchor },
            { dx: -cos * 36, dy: -sin * 38, anchor: 'middle' },
            { dx: 0, dy: sin >= 0 ? -32 : 32, anchor: 'middle' },
            { dx: n.side * 12, dy: 0, anchor: outAnchor },
            { dx: n.side * 12, dy: -sin * 15, anchor: outAnchor },
            { dx: n.side * 12, dy: sin >= 0 ? -15 : 15, anchor: outAnchor },
            { dx: 0, dy: sin >= 0 ? 18 : -18, anchor: 'middle' },
          ]
        : [
            { dx: n.side * 13, dy: 0, anchor: outAnchor },
            { dx: 0, dy: sin >= 0 ? -18 : 18, anchor: 'middle' },
            { dx: n.side * 12, dy: sin >= 0 ? -14 : 14, anchor: outAnchor },
            { dx: n.side * 12, dy: sin >= 0 ? 14 : -14, anchor: outAnchor },
            { dx: 0, dy: sin >= 0 ? 18 : -18, anchor: 'middle' },
            { dx: nearVert ? 0 : -cos * 14, dy: -sin * 16, anchor: inAnchor },
            { dx: -n.side * 15, dy: 0, anchor: n.side > 0 ? 'end' : 'start' },
            { dx: -n.side * 15, dy: sin >= 0 ? -14 : 14, anchor: n.side > 0 ? 'end' : 'start' },
            { dx: -n.side * 15, dy: sin >= 0 ? 14 : -14, anchor: n.side > 0 ? 'end' : 'start' },
          ]
      : [
          { dx: n.side * 6, dy: -20, anchor: outAnchor },
          { dx: 0, dy: -21, anchor: 'middle' },
          { dx: -n.side * 6, dy: -20, anchor: n.side > 0 ? 'end' : 'start' },
          { dx: n.side * 6, dy: 21, anchor: outAnchor },
          { dx: 0, dy: 22, anchor: 'middle' },
          { dx: -n.side * 12, dy: -20, anchor: n.side > 0 ? 'end' : 'start' },
          { dx: -n.side * 16, dy: 0, anchor: n.side > 0 ? 'end' : 'start' },
        ]

    let chosen: RadialLabelPos | null = null
    let best = Infinity
    cands.forEach((c, ci) => {
      const lx = n.x + c.dx
      const ly = n.y + c.dy
      const bx = c.anchor === 'start' ? lx : c.anchor === 'end' ? lx - w : lx - w / 2
      const by = ly - h / 2
      const box: RadialBox = { x: bx, y: by, w, h }
      let pen = ci * 6
      const nearX = Math.max(box.x, Math.min(0, box.x + box.w))
      const nearY = Math.max(box.y, Math.min(0, box.y + box.h))
      if (Math.hypot(nearX, nearY) < R0 + 12) pen += 100000
      obstacles.forEach((o) => {
        if (boxesOverlap(box, o)) pen += 1800 + boxesOverlapArea(box, o) * 5
      })
      for (const p of placed) {
        if (boxesOverlap(box, p.box, 8, 5)) pen += 50000 + boxesOverlapArea(box, p.box, 8, 5) * 8
      }
      for (const pt of curvePts) {
        if (pt.x >= box.x - 4 && pt.x <= box.x + box.w + 4 && pt.y >= box.y - 3 && pt.y <= box.y + box.h + 3) {
          pen += 26
        }
      }
      if (Math.hypot(bx + w / 2, by + h / 2) > R2 - 20) pen += 600
      if (pen < best) {
        best = pen
        chosen = { lx, ly, anchor: c.anchor, showMeta: false, box }
      }
    })
    if (chosen) {
      n.labelPos = chosen
      placed.push(chosen)
    }
  })
}

function splitIntoHemispheres(groups: RadialGroup[]): { right: RadialGroup[]; left: RadialGroup[] } {
  if (!groups.length) return { right: [], left: [] }
  const weight = (g: RadialGroup) => Math.max(1, g.items.length)
  const total = groups.reduce((acc, g) => acc + weight(g), 0)
  if (groups.length === 1) {
    const items = groups[0].items
    if (items.length <= 1) return { right: [groups[0]], left: [] }
    const half = Math.ceil(items.length / 2)
    return {
      right: [{ ...groups[0], items: items.slice(0, half) }],
      left: [{ ...groups[0], items: items.slice(half) }],
    }
  }
  let bestIdx = 1
  let bestPen = Infinity
  let rightCount = 0
  for (let i = 0; i < groups.length - 1; i++) {
    rightCount += weight(groups[i])
    const leftCount = total - rightCount
    const diff = Math.abs(rightCount - leftCount)
    const pen = diff * 10 + (rightCount < leftCount ? 1 : 0)
    if (pen < bestPen) {
      bestPen = pen
      bestIdx = i + 1
    }
  }
  return { right: groups.slice(0, bestIdx), left: groups.slice(bestIdx) }
}

function layoutTwoRingHemisphere(groups: RadialGroup[], sideSign: 1 | -1, R2: number): RadialRingNode[] {
  const nonEmpty = groups.filter((g) => g.items.length > 0)
  if (!nonEmpty.length) return []
  const GAP_UNITS = 0.72
  let totalUnits = 0
  nonEmpty.forEach((g, gi) => {
    totalUnits += g.items.length
    if (gi < nonEmpty.length - 1) totalUnits += GAP_UNITS
  })

  const count = nonEmpty.reduce((a, g) => a + g.items.length, 0)
  const maxRatio = count <= 8 ? 0.79 : count <= 11 ? 0.83 : 0.85
  const maxSpan = 2 * maxRatio * R2
  const unitSpan = totalUnits > 1 ? Math.min(54, Math.max(27, maxSpan / (totalUnits - 1))) : 0
  const span = Math.min(maxSpan, (totalUnits - 1) * unitSpan)
  const yStart = -span / 2

  const out: RadialRingNode[] = []
  let cur = 0
  nonEmpty.forEach((g, gi) => {
    g.items.forEach((item) => {
      const y = totalUnits <= 1 ? 0 : yStart + cur * (span / (totalUnits - 1))
      const x = sideSign * Math.sqrt(Math.max(0, R2 * R2 - y * y))
      const theta = Math.atan2(y, x)
      const lx = x + (sideSign > 0 ? 13 : -13)
      const anchor: 'start' | 'end' = sideSign > 0 ? 'start' : 'end'
      const lblW = measureTextWidth(item.label, 12.5, 500)
      const metaW = item.metaText ? measureTextWidth(item.metaText, 11, 500) + 7 : 0
      const totalW = lblW + metaW + 8
      const bx = anchor === 'start' ? lx : lx - totalW
      out.push({
        id: item.id,
        groupId: g.id,
        parentId: g.id,
        node: item.node,
        ring: 2,
        r: R2,
        side: sideSign,
        x,
        y,
        theta,
        rot: 0,
        flip: false,
        label: item.label,
        metaText: item.metaText,
        hasPages: item.hasPages,
        hasChildren: item.node.children.length > 0,
        hasExpandedChildren: false,
        isFresh: false,
        color: g.color,
        labelMode: 'horizontal',
        labelPos: {
          lx,
          ly: y,
          anchor,
          showMeta: Boolean(item.metaText),
          box: { x: bx, y: y - 10, w: totalW, h: 20 },
        },
      })
      cur += 1
    })
    if (gi < nonEmpty.length - 1) cur += GAP_UNITS
  })
  return out
}

function separateRing1Angles(nodes: (RadialRingNode & { _elev?: number })[], minRad = (24 * Math.PI) / 180) {
  if (nodes.length <= 1) return nodes
  const spreadSide = (list: (RadialRingNode & { _elev?: number })[]) => {
    if (!list.length) return
    list.forEach((n) => {
      n._elev = Math.atan2(n.y, Math.abs(n.x))
    })
    list.sort((a, b) => (a._elev ?? 0) - (b._elev ?? 0))
    const minE = -Math.PI / 3
    const maxE = Math.PI / 3
    for (let iter = 0; iter < 28; iter++) {
      let moved = false
      for (let i = 0; i < list.length - 1; i++) {
        const diff = (list[i + 1]._elev ?? 0) - (list[i]._elev ?? 0)
        if (diff < minRad) {
          const push = (minRad - diff) * 0.52
          list[i]._elev = (list[i]._elev ?? 0) - push
          list[i + 1]._elev = (list[i + 1]._elev ?? 0) + push
          moved = true
        }
      }
      list.forEach((n) => {
        if ((n._elev ?? 0) < minE) n._elev = minE
        if ((n._elev ?? 0) > maxE) n._elev = maxE
      })
      if (!moved) break
    }
    list.forEach((n) => {
      const e = n._elev ?? 0
      n.x = n.side * Math.cos(e) * n.r
      n.y = Math.sin(e) * n.r
      n.theta = Math.atan2(n.y, n.x)
    })
  }
  spreadSide(nodes.filter((n) => n.side > 0))
  spreadSide(nodes.filter((n) => n.side < 0))
  return nodes
}

function buildProgressiveRadialScene(
  top: GNode,
  pal: readonly string[],
  activePathRaw: string[],
): RadialScene {
  const isCourse = top.kind === 'course'
  const coreTitleLines = wrapCoreTitle(top.label)
  const totalPts = countDescendantPoints(top)
  const coreSub = isCourse
    ? totalPts > 0
      ? `${top.children.length} 章 · ${totalPts} 点`
      : `${top.children.length} 章 · ${top.children.reduce((a, c) => a + c.children.length, 0)} 节`
    : totalPts > 0
      ? `${top.children.length} 节 · ${totalPts} 点`
      : top.children.length > 0
        ? `${top.children.length} 节`
        : '暂无知识点'

  const R0 = isCourse ? 48 : 46
  if (!top.children.length) {
    return {
      scopeMode: isCourse ? 'course' : 'chapter',
      isExpandAll: false,
      R0,
      maxVisibleRing: 0,
      outerR: R0 + 36,
      coreTitleLines,
      coreSub,
      sectors: [],
      rings: [],
      allNodes: [],
      edges: [],
      stars: makeStarDust(R0 + 80),
      minX: -180,
      maxX: 180,
      minY: -150,
      maxY: 150,
    }
  }

  const nodeById = new Map<string, GNode>()
  const indexTree = (cur: GNode) => {
    nodeById.set(cur.id, cur)
    cur.children.forEach(indexTree)
  }
  indexTree(top)

  // Ensure path starts from depth 1 and follows valid parent-child chain
  const path: string[] = []
  let expectParentId = top.id
  for (const id of activePathRaw) {
    const found = nodeById.get(id)
    if (!found || found.parent?.id !== expectParentId) break
    path.push(id)
    expectParentId = id
  }

  let maxVisibleRing = 1
  for (let d = 1; d <= path.length; d++) {
    const node = nodeById.get(path[d - 1])
    if (node && node.children.length > 0) maxVisibleRing = d + 1
    else break
  }

  const l1Children = top.children
  const rightCount = Math.ceil(l1Children.length / 2)
  const leftCount = l1Children.length - rightCount
  const r1Base = Math.max(174, 148 + Math.max(rightCount, leftCount) * 6)
  const R1 = r1Base

  const r1Angles: number[] = []
  const hemiHalfSpan = (cnt: number) => (cnt <= 1 ? 0 : cnt === 2 ? 32 : cnt === 3 ? 44 : cnt === 4 ? 54 : 62)
  const rightHalfSpan = hemiHalfSpan(rightCount)
  for (let i = 0; i < rightCount; i++) {
    const deg = rightCount === 1 ? 0 : -rightHalfSpan + ((rightHalfSpan * 2) * i) / (rightCount - 1)
    r1Angles.push((deg * Math.PI) / 180)
  }
  const leftHalfSpan = hemiHalfSpan(leftCount)
  for (let i = 0; i < leftCount; i++) {
    const deg = leftCount === 1 ? 180 : -(180 - leftHalfSpan) - ((leftHalfSpan * 2) * i) / (leftCount - 1)
    r1Angles.push((deg * Math.PI) / 180)
  }

  const chBaseOffset = isCourse
    ? 0
    : Math.max(
        0,
        chapters.value.findIndex((c) => c.id === top.chapterId),
      )

  const rings: RadialRing[] = []
  const edges: RadialEdge[] = []
  const sectors: RadialSector[] = []
  const allNodes: RadialRingNode[] = []
  const placedMap = new Map<string, RadialRingNode>()

  const ring1Nodes: RadialRingNode[] = l1Children.map((child, idx) => {
    const theta = r1Angles[idx]
    const side: 1 | -1 = Math.cos(theta) >= 0 ? 1 : -1
    const x = Math.cos(theta) * R1
    const y = Math.sin(theta) * R1
    const color = pal[(chBaseOffset + idx) % pal.length]
    const isExpanded = maxVisibleRing >= 2 && path[0] === child.id
    const placed: RadialRingNode = {
      id: child.id,
      groupId: child.id,
      parentId: top.id,
      node: child,
      ring: 1,
      r: R1,
      side,
      x,
      y,
      theta,
      rot: 0,
      flip: false,
      label: child.label,
      metaText: nodeMetaText(child),
      hasPages: child.pages.length > 0 || child.children.length > 0,
      hasChildren: child.children.length > 0,
      hasExpandedChildren: isExpanded,
      isFresh: false,
      color,
      labelMode: 'horizontal',
      labelPos: { lx: x, ly: y, anchor: 'middle', showMeta: true, box: { x, y, w: 0, h: 0 } },
    }
    placedMap.set(child.id, placed)
    allNodes.push(placed)
    return placed
  })

  rings.push({ depth: 1, r: R1, nodes: ring1Nodes, isOuterFresh: false })

  ring1Nodes.forEach((n1, idx) => {
    const sp = buildCoreSpoke(R0, n1)
    edges.push({
      id: `p1-${idx}`,
      depth: 1,
      groupId: n1.groupId,
      sourceId: 'root',
      targetId: n1.id,
      color: n1.color,
      isFresh: false,
      ...sp,
    })
  })

  const laterNodes: RadialRingNode[] = []
  let prevR = R1
  for (let d = 2; d <= maxVisibleRing; d++) {
    const parentId = path[d - 2]
    const parentRaw = nodeById.get(parentId)
    const parentPlaced = placedMap.get(parentId)
    if (!parentRaw || !parentPlaced || !parentRaw.children.length) break

    const kids = parentRaw.children
    const Rd = Math.max(prevR + 146, Math.ceil((kids.length * 25) / (2 * 0.88)))
    prevR = Rd
    const side = parentPlaced.side
    const maxY = 0.88 * Rd
    const rowGap = kids.length <= 1 ? 0 : Math.min(44, Math.max(25, (2 * maxY) / (kids.length - 1)))
    const totalSpan = (kids.length - 1) * rowGap
    // 沿父节点径向射线投影到外环半径 Rd，确保子节点扇区与父节点共轴对称展开
    const yProjected = Math.sin(parentPlaced.theta) * Rd
    let y0 = yProjected - totalSpan / 2
    if (y0 < -maxY) y0 = -maxY
    if (y0 + totalSpan > maxY) y0 = maxY - totalSpan

    const ringNodes: RadialRingNode[] = kids.map((kid, kIdx) => {
      const y = kids.length === 1 ? Math.max(-maxY, Math.min(maxY, yProjected)) : y0 + kIdx * rowGap
      const x = side * Math.sqrt(Math.max(0, Rd * Rd - y * y))
      const theta = Math.atan2(y, x)
      const isExpanded = d < maxVisibleRing && path[d - 1] === kid.id
      const hasChildren = kid.children.length > 0
      const metaText = nodeMetaText(kid)

      let lx: number
      let ly: number
      let anchor: 'start' | 'middle' | 'end'
      let showMeta = true

      if (isExpanded) {
        if (kids.length <= 1 || rowGap >= 40) {
          lx = x - side * 8
          ly = y - 19
        } else {
          lx = x - side * 12
          ly = y
        }
        anchor = side > 0 ? 'end' : 'start'
        showMeta = false
      } else if (d < maxVisibleRing) {
        lx = x - side * 11
        ly = y
        anchor = side > 0 ? 'end' : 'start'
        showMeta = false
      } else {
        lx = x + (side > 0 ? 12 : -12)
        ly = y
        anchor = side > 0 ? 'start' : 'end'
      }

      const w = measureTextWidth(kid.label, hasChildren ? 12.5 : 12, hasChildren ? 560 : 500)
      const metaW = showMeta && metaText ? measureTextWidth(metaText, 11, 500) + 7 : 0
      const totalW = w + metaW + 8
      const bx = anchor === 'start' ? lx : anchor === 'end' ? lx - totalW : lx - totalW / 2
      const box: RadialBox = { x: bx, y: ly - 10, w: totalW, h: 20 }

      const placed: RadialRingNode = {
        id: kid.id,
        groupId: parentPlaced.groupId,
        parentId: parentPlaced.id,
        node: kid,
        ring: d,
        r: Rd,
        side,
        x,
        y,
        theta,
        rot: 0,
        flip: false,
        label: kid.label,
        metaText,
        hasPages: kid.pages.length > 0,
        hasChildren,
        hasExpandedChildren: isExpanded,
        isFresh: d === maxVisibleRing,
        color: parentPlaced.color,
        labelMode: 'horizontal',
        labelPos: { lx, ly, anchor, showMeta, box },
      }
      placedMap.set(kid.id, placed)
      allNodes.push(placed)
      laterNodes.push(placed)
      return placed
    })

    rings.push({ depth: d, r: Rd, nodes: ringNodes, isOuterFresh: d === maxVisibleRing })

    ringNodes.forEach((child, idx) => {
      const c = buildPolarRadialCurve(parentPlaced.x, parentPlaced.y, parentPlaced.r, parentPlaced.theta, child.x, child.y, Rd, child.theta, 0.36, 0.64)
      edges.push({
        id: `p${d}-${idx}`,
        depth: d,
        groupId: child.groupId,
        sourceId: parentPlaced.id,
        targetId: child.id,
        color: child.color,
        isFresh: d === maxVisibleRing,
        ...c,
      })
    })

    const parentHemi = hemiAngle(parentPlaced.theta, side)
    const angles = [parentHemi, ...ringNodes.map((n) => hemiAngle(n.theta, side))]
    const aMin = Math.min(...angles)
    const aMax = Math.max(...angles)
    sectors.push({
      key: `psec-${d}`,
      groupId: parentPlaced.groupId,
      color: parentPlaced.color,
      nebulaD: buildAnnularSector(parentPlaced.r + 4, Rd - 6, aMin - 0.035, aMax + 0.035),
      arcD: '',
    })
  }

  if (maxVisibleRing === 1) {
    ring1Nodes.forEach((n1) => {
      const w = measureTextWidth(n1.label, 13, 680)
      const metaW = n1.metaText ? measureTextWidth(n1.metaText, 11, 500) + 7 : 0
      const lx = n1.x + (n1.side > 0 ? 14 : -14)
      const anchor: 'start' | 'end' = n1.side > 0 ? 'start' : 'end'
      const totalW = w + metaW + 8
      const bx = anchor === 'start' ? lx : lx - totalW
      n1.labelPos = { lx, ly: n1.y, anchor, showMeta: Boolean(n1.metaText), box: { x: bx, y: n1.y - 10, w: totalW, h: 20 } }
    })
  } else {
    const r2Val = rings[1]?.r ?? R1 + 146
    resolveProgressiveRing1Labels(ring1Nodes, R0, r2Val, laterNodes, edges)
  }

  const outerR = rings[rings.length - 1]?.r ?? R1
  let minX = -(outerR + 24)
  let maxX = outerR + 24
  let minY = -(outerR + 24)
  let maxY = outerR + 24

  allNodes.forEach((n) => {
    const b = n.labelPos.box
    minX = Math.min(minX, b.x - 8)
    maxX = Math.max(maxX, b.x + b.w + 8)
    minY = Math.min(minY, b.y - 8)
    maxY = Math.max(maxY, b.y + b.h + 8)
  })

  if (maxVisibleRing === 1) {
    const halfX = Math.max(Math.abs(minX), Math.abs(maxX))
    minX = -halfX
    maxX = halfX
  }

  return {
    scopeMode: isCourse ? 'course' : 'chapter',
    isExpandAll: false,
    R0,
    maxVisibleRing,
    outerR,
    coreTitleLines,
    coreSub,
    sectors,
    rings,
    allNodes,
    edges,
    stars: makeStarDust(outerR),
    minX: minX - 24,
    maxX: maxX + 24,
    minY: minY - 26,
    maxY: maxY + 46,
  }
}

function buildExpandAllCourseScene(top: GNode, pal: readonly string[]): RadialScene {
  const coreTitleLines = wrapCoreTitle(top.label)
  const R0 = 48
  const SECTION_GAP = 0.65
  const CHAPTER_GAP = 1.55

  const leafSlotMap = new Map<string, number>()
  let cursor = 0
  let maxDepth = 1
  let leafPointCount = 0

  const assignSlotsFor = (node: GNode, start: number): number => {
    let cur = start
    if (node.depth > maxDepth) maxDepth = node.depth
    if (!node.children.length) {
      leafSlotMap.set(node.id, cur)
      if (node.kind === 'point') leafPointCount += 1
      return cur + 1
    }
    node.children.forEach((child, idx) => {
      cur = assignSlotsFor(child, cur)
      if (node.depth === 1 && idx < node.children.length - 1) cur += SECTION_GAP
    })
    return cur
  }

  const chapterSpans: { ch: GNode; start: number; count: number }[] = []
  top.children.forEach((ch) => {
    const start = cursor
    const end = assignSlotsFor(ch, start)
    chapterSpans.push({ ch, start, count: Math.max(1, end - start) })
    cursor = end + CHAPTER_GAP
  })

  // If course has no extracted points yet, fall back to clean 2-ring hemisphere view
  if (leafPointCount === 0 || maxDepth <= 2) {
    return buildExpandAllTwoRingScene(top, pal, 'course')
  }

  const isTwoChapters = top.children.length === 2
  const maxHalfSlots = isTwoChapters ? Math.max(chapterSpans[0].count, chapterSpans[1].count) : 0
  const MAX_HEMI_ARC = (158 * Math.PI) / 180
  const MIN_HEMI_ARC = (106 * Math.PI) / 180
  const totalSlots = Math.max(8, cursor)
  const startAngle = -Math.PI / 2 + 0.08
  const rOuter = isTwoChapters
    ? Math.max(312, Math.ceil((maxHalfSlots * 18.5) / MAX_HEMI_ARC))
    : Math.max(304, Math.ceil((totalSlots * 15.6) / (2 * Math.PI)))

  const radiiByDepth: Record<number, number> = { 0: R0 }
  const r1Target = Math.max(138, Math.min(168, 118 + top.children.length * 4))
  if (maxDepth <= 3) {
    const r2 = Math.max(r1Target + 144, rOuter - 114)
    radiiByDepth[1] = r1Target
    radiiByDepth[2] = r2
    radiiByDepth[3] = Math.max(rOuter, r2 + 114)
  } else {
    radiiByDepth[maxDepth] = rOuter
    for (let d = maxDepth - 1; d >= 1; d--) {
      radiiByDepth[d] = Math.max(r1Target + (d - 1) * 112, radiiByDepth[d + 1] - 114)
    }
    radiiByDepth[maxDepth] = Math.max(rOuter, (radiiByDepth[maxDepth - 1] ?? rOuter) + 114)
  }
  const effectiveOuter = radiiByDepth[maxDepth] ?? rOuter
  const maxSecW = Math.max(82, (radiiByDepth[2] ?? 242) - (radiiByDepth[1] ?? 144) - 24)

  const thetaMap = new Map<string, number>()
  const spanMap = new Map<string, [number, number]>()
  const computeThetas = (node: GNode, toTheta: (s: number) => number): [number, number] => {
    if (!node.children.length) {
      const t = toTheta(leafSlotMap.get(node.id) ?? 0)
      thetaMap.set(node.id, t)
      spanMap.set(node.id, [t, t])
      return [t, t]
    }
    let lo = Infinity
    let hi = -Infinity
    node.children.forEach((child) => {
      const [cLo, cHi] = computeThetas(child, toTheta)
      if (cLo < lo) lo = cLo
      if (cHi > hi) hi = cHi
    })
    const mid = (lo + hi) / 2
    thetaMap.set(node.id, mid)
    spanMap.set(node.id, [lo, hi])
    return [lo, hi]
  }

  if (isTwoChapters) {
    // 两章时严格分居左右两侧（右 0° / 左 180°），避免单章跨过半圆产生绕中心长弧线
    chapterSpans.forEach(({ ch, start, count }, idx) => {
      const center = idx === 0 ? 0 : Math.PI
      const arc = Math.min(MAX_HEMI_ARC, Math.max(MIN_HEMI_ARC, (count / maxHalfSlots) * MAX_HEMI_ARC))
      const a0 = center - arc / 2
      const denom = Math.max(1, count - 1)
      const toTheta = (s: number) => (count <= 1 ? center : a0 + ((s - start) / denom) * arc)
      computeThetas(ch, toTheta)
      thetaMap.set(ch.id, center)
    })
  } else {
    const slotToTheta = (s: number) => startAngle + (s / totalSlots) * Math.PI * 2
    top.children.forEach((ch) => computeThetas(ch, slotToTheta))
  }

  const ringsMap = new Map<number, RadialRingNode[]>()
  for (let d = 1; d <= maxDepth; d++) ringsMap.set(d, [])
  const allNodes: RadialRingNode[] = []
  const placedById = new Map<string, RadialRingNode>()

  const placeAll = (node: GNode, chapterId: string, branchColor: string) => {
    if (node.depth > 0) {
      const d = node.depth
      const r = radiiByDepth[d] ?? rOuter
      const theta = thetaMap.get(node.id) ?? 0
      const side: 1 | -1 = Math.cos(theta) >= 0 ? 1 : -1
      const x = Math.cos(theta) * r
      const y = Math.sin(theta) * r
      const deg = (theta * 180) / Math.PI
      const flip = Math.cos(theta) < 0
      const rot = flip ? deg + 180 : deg
      const isLeaf = !node.children.length

      let labelMode: 'horizontal' | 'radial-in' | 'radial-out' = 'horizontal'
      if (d >= 2 && isLeaf) labelMode = 'radial-out'
      else if (d >= 2) labelMode = 'radial-in'

      const dispLabel = labelMode === 'radial-in' ? trimToWidth(node.label, maxSecW, 11.5, 600) : node.label

      const placed: RadialRingNode = {
        id: node.id,
        groupId: chapterId,
        parentId: node.parent?.id ?? 'root',
        node,
        ring: d,
        r,
        side,
        x,
        y,
        theta,
        rot,
        flip,
        label: dispLabel,
        metaText: '',
        hasPages: node.pages.length > 0 || !isLeaf,
        hasChildren: !isLeaf,
        hasExpandedChildren: !isLeaf,
        isFresh: false,
        color: branchColor,
        labelMode,
        labelPos: { lx: x, ly: y, anchor: 'middle', showMeta: false, box: { x, y, w: 0, h: 0 } },
      }
      ringsMap.get(d)?.push(placed)
      allNodes.push(placed)
      placedById.set(node.id, placed)
    }
    node.children.forEach((child, idx) => {
      const nextGroupId = node.depth === 0 ? child.id : chapterId
      const nextColor = node.depth === 0 ? pal[idx % pal.length] : branchColor
      placeAll(child, nextGroupId, nextColor)
    })
  }
  placeAll(top, '', pal[0])

  const edges: RadialEdge[] = []
  allNodes.forEach((n, idx) => {
    if (n.ring === 1) {
      const sp = buildCoreSpoke(R0, n)
      edges.push({
        id: `ea-${idx}`,
        depth: 1,
        groupId: n.groupId,
        sourceId: 'root',
        targetId: n.id,
        color: n.color,
        isFresh: false,
        ...sp,
      })
    } else {
      const p = placedById.get(n.parentId)
      if (!p) return
      const c = buildPolarRadialCurve(
        p.x,
        p.y,
        p.r,
        p.theta,
        n.x,
        n.y,
        n.r,
        n.theta,
        n.ring >= 3 ? 0.45 : 0.42,
        n.ring >= 3 ? 0.56 : 0.62,
      )
      edges.push({
        id: `ea-${idx}`,
        depth: n.ring,
        groupId: n.groupId,
        sourceId: p.id,
        targetId: n.id,
        color: n.color,
        isFresh: false,
        ...c,
      })
    }
  })

  const ring1Nodes = ringsMap.get(1) ?? []
  const ring2Nodes = ringsMap.get(2) ?? []
  resolveExpandAllRing1Labels(ring1Nodes, R0, radiiByDepth[2] ?? 242, ring2Nodes, edges)

  const rings: RadialRing[] = []
  for (let d = 1; d <= maxDepth; d++) {
    rings.push({ depth: d, r: radiiByDepth[d] ?? effectiveOuter, nodes: ringsMap.get(d) ?? [], isOuterFresh: false })
  }

  const sectors: RadialSector[] = []
  top.children.forEach((ch, chIdx) => {
    const sp = spanMap.get(ch.id)
    if (!sp) return
    const [aMin, aMax] = sp
    const chColor = pal[chIdx % pal.length]
    sectors.push({
      key: `asec-${ch.id}`,
      groupId: ch.id,
      color: chColor,
      nebulaD: buildAnnularSector(R0 + 10, effectiveOuter - 8, aMin - 0.014, aMax + 0.014),
      arcD:
        aMax - aMin > 0.01
          ? `M ${(Math.cos(aMin) * effectiveOuter).toFixed(2)} ${(Math.sin(aMin) * effectiveOuter).toFixed(2)} A ${effectiveOuter} ${effectiveOuter} 0 ${aMax - aMin > Math.PI ? 1 : 0} 1 ${(Math.cos(aMax) * effectiveOuter).toFixed(2)} ${(Math.sin(aMax) * effectiveOuter).toFixed(2)}`
          : '',
    })
  })

  let rawMinX = -(effectiveOuter + 24)
  let rawMaxX = effectiveOuter + 24
  let rawMinY = -(effectiveOuter + 24)
  let rawMaxY = effectiveOuter + 24

  allNodes.forEach((n) => {
    if (n.labelMode === 'radial-out') {
      const w = measureTextWidth(n.label, 11.5, 500)
      const rTip = n.r + 8 + w + 8
      const tipX = Math.cos(n.theta) * rTip
      const tipY = Math.sin(n.theta) * rTip
      rawMinX = Math.min(rawMinX, n.x - 10, tipX - 10)
      rawMaxX = Math.max(rawMaxX, n.x + 10, tipX + 10)
      rawMinY = Math.min(rawMinY, n.y - 10, tipY - 10)
      rawMaxY = Math.max(rawMaxY, n.y + 10, tipY + 10)
    }
  })

  const halfX = Math.max(Math.abs(rawMinX), Math.abs(rawMaxX)) + 20
  return {
    scopeMode: 'course',
    isExpandAll: true,
    R0,
    maxVisibleRing: maxDepth,
    outerR: effectiveOuter,
    coreTitleLines,
    coreSub: `${top.children.length} 章 · ${leafPointCount} 点`,
    sectors,
    rings,
    allNodes,
    edges,
    stars: makeStarDust(effectiveOuter),
    minX: -halfX,
    maxX: halfX,
    minY: rawMinY - 18,
    maxY: rawMaxY + 46,
  }
}

function buildExpandAllTwoRingScene(
  top: GNode,
  pal: readonly string[],
  scopeMode: 'course' | 'chapter',
): RadialScene {
  const coreTitleLines = wrapCoreTitle(top.label)
  let groups: RadialGroup[] = []
  let coreSub = ''
  const totalGrandchildren = top.children.reduce((acc, s) => acc + s.children.length, 0)
  const chIdx =
    scopeMode === 'course'
      ? 0
      : Math.max(
          0,
          chapters.value.findIndex((c) => c.id === top.chapterId),
        )
  const R0 = scopeMode === 'course' ? 48 : 44
  const R1 = totalGrandchildren > 18 ? 144 : 136
  const R2 = totalGrandchildren > 18 ? 284 : 258

  if (totalGrandchildren > 0) {
    groups = top.children.map((sec, sIdx) => ({
      id: sec.id,
      node: sec,
      label: sec.label,
      color: pal[(chIdx === 0 ? sIdx : chIdx + sIdx) % pal.length],
      items: sec.children.map((pt) => ({
        id: pt.id,
        node: pt,
        label: pt.label,
        metaText: nodeMetaText(pt),
        hasPages: pt.pages.length > 0,
      })),
    }))
    coreSub =
      scopeMode === 'course'
        ? `${top.children.length} 章 · ${totalGrandchildren} 节`
        : `${top.children.length} 节 · ${totalGrandchildren} 点`
  } else if (top.children.length > 0) {
    groups = [
      {
        id: `${top.id}:direct`,
        node: top,
        label: top.label,
        color: pal[chIdx % pal.length],
        items: top.children.map((sec) => ({
          id: sec.id,
          node: sec,
          label: sec.label,
          metaText: nodeMetaText(sec),
          hasPages: sec.pages.length > 0,
        })),
      },
    ]
    coreSub = scopeMode === 'course' ? `${top.children.length} 章` : `${top.children.length} 节`
  } else {
    coreSub = '暂无知识点'
  }

  const { right, left } = splitIntoHemispheres(groups)
  const rightGroupIds = new Set(right.map((g) => g.id))
  const rightItems = layoutTwoRingHemisphere(right, 1, R2)
  const leftItems = layoutTwoRingHemisphere(left, -1, R2)
  const ring2 = [...rightItems, ...leftItems]

  const isDirectNoRing1 = top.children.length > 0 && top.children.every((s) => s.children.length === 0)
  const ring1Raw: RadialRingNode[] = isDirectNoRing1
    ? []
    : groups.map((g, idx) => {
        const kids = ring2.filter((k) => k.groupId === g.id)
        const sx = kids.reduce((a, k) => a + k.x, 0)
        const sy = kids.reduce((a, k) => a + k.y, 0)
        const mag = Math.hypot(sx, sy)
        const defaultSide: 1 | -1 = rightGroupIds.has(g.id) ? 1 : -1
        const side: 1 | -1 = mag > 20 ? (sx >= 0 ? 1 : -1) : defaultSide
        const theta = mag > 20 ? Math.atan2(sy, sx) : side > 0 ? idx * 0.25 : Math.PI - idx * 0.25
        const x = Math.cos(theta) * R1
        const y = Math.sin(theta) * R1
        return {
          id: g.id,
          groupId: g.id,
          parentId: top.id,
          node: g.node,
          ring: 1,
          r: R1,
          side,
          x,
          y,
          theta,
          rot: 0,
          flip: false,
          label: g.label,
          metaText: '',
          hasPages: true,
          hasChildren: g.items.length > 0,
          hasExpandedChildren: g.items.length > 0,
          isFresh: false,
          color: g.color,
          labelMode: 'horizontal',
          labelPos: { lx: x, ly: y, anchor: 'middle', showMeta: false, box: { x, y, w: 0, h: 0 } },
        }
      })

  const ring1 = separateRing1Angles(ring1Raw, (24 * Math.PI) / 180)
  const ring1ById = new Map(ring1.map((n) => [n.id, n]))

  const edges: RadialEdge[] = []
  ring1.forEach((n1, idx) => {
    const sp = buildCoreSpoke(R0, n1)
    edges.push({
      id: `ec-${idx}`,
      depth: 1,
      groupId: n1.groupId,
      sourceId: 'root',
      targetId: n1.id,
      color: n1.color,
      isFresh: false,
      ...sp,
    })
  })

  ring2.forEach((n2, idx) => {
    const p = ring1ById.get(n2.groupId)
    const fromCenter = !p || (p.x >= 0) !== (n2.x >= 0)
    const c = fromCenter
      ? buildCoreSpoke(R0, n2)
      : buildPolarRadialCurve(p.x, p.y, p.r, p.theta, n2.x, n2.y, R2, n2.theta, 0.42, 0.62)
    edges.push({
      id: `es-${idx}`,
      depth: 2,
      groupId: n2.groupId,
      sourceId: fromCenter ? 'root' : p.id,
      targetId: n2.id,
      color: n2.color,
      isFresh: false,
      ...c,
    })
  })

  resolveExpandAllRing1Labels(ring1, R0, R2, ring2, edges)

  const groupMap = new Map(groups.map((g) => [g.id, g]))
  const sectors: RadialSector[] = []
  const addSectorForSide = (sideNodes: RadialRingNode[], sideSign: 1 | -1) => {
    const seen: string[] = []
    sideNodes.forEach((n) => {
      if (!seen.includes(n.groupId)) seen.push(n.groupId)
    })
    seen.forEach((gid) => {
      const g = groupMap.get(gid)
      const kids = sideNodes.filter((n) => n.groupId === gid)
      if (!g || !kids.length) return
      const angles = kids.map((k) => hemiAngle(k.theta, sideSign))
      const aMin = Math.min(...angles)
      const aMax = Math.max(...angles)
      sectors.push({
        key: `tsec-${sideSign}-${gid}`,
        groupId: gid,
        color: g.color,
        nebulaD: buildAnnularSector(R0 + 12, R2 - 8, aMin - 0.045, aMax + 0.045),
        arcD:
          kids.length >= 2
            ? `M ${(Math.cos(aMin) * R2).toFixed(2)} ${(Math.sin(aMin) * R2).toFixed(2)} A ${R2} ${R2} 0 ${aMax - aMin > Math.PI ? 1 : 0} 1 ${(Math.cos(aMax) * R2).toFixed(2)} ${(Math.sin(aMax) * R2).toFixed(2)}`
            : '',
      })
    })
  }
  addSectorForSide(rightItems, 1)
  addSectorForSide(leftItems, -1)

  const rings: RadialRing[] = []
  if (ring1.length) rings.push({ depth: 1, r: R1, nodes: ring1, isOuterFresh: false })
  if (ring2.length) rings.push({ depth: 2, r: R2, nodes: ring2, isOuterFresh: false })
  const allNodes = [...ring1, ...ring2]

  let rawMinX = -(R2 + 18)
  let rawMaxX = R2 + 18
  let rawMinY = -(R2 + 22)
  let rawMaxY = R2 + 22

  allNodes.forEach((n) => {
    const b = n.labelPos.box
    rawMinX = Math.min(rawMinX, b.x)
    rawMaxX = Math.max(rawMaxX, b.x + b.w)
    rawMinY = Math.min(rawMinY, b.y)
    rawMaxY = Math.max(rawMaxY, b.y + b.h)
  })

  const halfX = Math.max(Math.abs(rawMinX), Math.abs(rawMaxX)) + 28
  return {
    scopeMode,
    isExpandAll: true,
    R0,
    maxVisibleRing: rings.length ? rings[rings.length - 1].depth : 0,
    outerR: R2,
    coreTitleLines,
    coreSub,
    sectors,
    rings,
    allNodes,
    edges,
    stars: makeStarDust(R2),
    minX: -halfX,
    maxX: halfX,
    minY: rawMinY - 22,
    maxY: rawMaxY + 52,
  }
}

const radialScene = computed<RadialScene | null>(() => {
  void fontReadyTick.value
  if (view.value !== 'radial') return null
  const top = root.value
  if (!top) return null

  const pal = isDarkTheme.value ? ASTROLABE_DARK_COLORS : BRANCH_COLORS
  if (radialMode.value === 'progressive') {
    return buildProgressiveRadialScene(top, pal, radialPath.value)
  }
  if (top.kind === 'course') {
    return buildExpandAllCourseScene(top, pal)
  }
  return buildExpandAllTwoRingScene(top, pal, 'chapter')
})

const layout = computed(() => {
  void fontReadyTick.value
  const top = root.value
  if (!top) return { width: 0, height: 0, minX: 0, minY: 0, ring: 0, orbits: [] as number[] }
  if (view.value === 'radial') {
    const sc = radialScene.value
    if (!sc) return { width: 0, height: 0, minX: 0, minY: 0, ring: 0, orbits: [] as number[] }
    return {
      width: sc.maxX - sc.minX,
      height: sc.maxY - sc.minY,
      minX: sc.minX,
      minY: sc.minY,
      ring: sc.outerR,
      orbits: [0, ...sc.rings.map((r) => r.r)],
    }
  }

  const slots = leafSlots(top)
  const span = Math.max(1, ...slots.values()) + 1
  const maxDepth = Math.max(1, ...nodes.value.map((n) => n.depth))
  const col = maxDepth >= 3 ? 235 : 210
  const row = 24
  for (const [leaf, slot] of slots) leaf.y = slot * row
  settleParents(top)
  for (const n of nodes.value) n.x = n.depth * col
  const height = span * row
  // 根的名字写在根的左边（右边是往下一层的连线）
  const left = labelWidth(top) + R[top.kind] + 24
  return { width: maxDepth * col + 260 + left, height: height + 60, minX: -left, minY: -30, ring: 0, orbits: [] as number[] }
})

/** 摆好位置的节点（模板用这个） */
const placed = computed(() => {
  void layout.value
  // 每次给新数组：换「环形 / 树形」时节点还是那些，只是位置变了，同一个数组不会触发重绘
  return [...nodes.value]
})

/* ------------------------------------------------------------ 缩放与平移 */

const svgEl = ref<SVGSVGElement | null>(null)
const box = reactive({ x: 0, y: 0, w: 100, h: 100 })
let fitAnimId = 0
let fitReady = false
let pendingAnimateFit = false
let restoredBoxUntil = 0
let restoredBoxSnapshot: { x: number; y: number; w: number; h: number } | null = null

function cancelFitAnim() {
  if (fitAnimId) {
    cancelAnimationFrame(fitAnimId)
    fitAnimId = 0
  }
}

function computeFitBox() {
  const l = layout.value
  if (!l.width || !l.height) return null
  const el = svgEl.value
  if (el && (!el.clientWidth || !el.clientHeight)) return null
  const aspect = el ? el.clientWidth / el.clientHeight : 1.6
  let w = l.width
  let h = l.height
  if (w / h < aspect) w = h * aspect
  else h = w / aspect
  return {
    x: l.minX - (w - l.width) / 2,
    y: l.minY - (h - l.height) / 2,
    w,
    h,
  }
}

function fit(animate = false) {
  if (restoredBoxSnapshot && Date.now() < restoredBoxUntil) {
    const snap = restoredBoxSnapshot
    cancelFitAnim()
    box.x = snap.x
    box.y = snap.y
    box.w = snap.w
    box.h = snap.h
    fitReady = true
    return
  }
  restoredBoxSnapshot = null
  const target = computeFitBox()
  if (!target) return
  cancelFitAnim()
  if (!animate || !fitReady || typeof performance === 'undefined') {
    box.x = target.x
    box.y = target.y
    box.w = target.w
    box.h = target.h
    fitReady = true
    return
  }
  const start = { x: box.x, y: box.y, w: box.w, h: box.h }
  const t0 = performance.now()
  const dur = 260
  const step = (now: number) => {
    const raw = Math.min(1, (now - t0) / dur)
    const t = 1 - Math.pow(1 - raw, 3)
    box.x = start.x + (target.x - start.x) * t
    box.y = start.y + (target.y - start.y) * t
    box.w = start.w + (target.w - start.w) * t
    box.h = start.h + (target.h - start.h) * t
    if (raw < 1) {
      fitAnimId = requestAnimationFrame(step)
    } else {
      fitAnimId = 0
    }
  }
  fitAnimId = requestAnimationFrame(step)
}

function zoomBy(factor: number) {
  cancelFitAnim()
  if (!layout.value.width || !box.w) return
  const w = Math.min(Math.max(box.w * factor, 120), layout.value.width * 4 || 4000)
  const h = (w / box.w) * box.h
  box.x += (box.w - w) * 0.5
  box.y += (box.h - h) * 0.5
  box.w = w
  box.h = h
}

watch(
  () => [root.value, view.value, layout.value.width, layout.value.height, layout.value.minX, layout.value.minY],
  () => {
    if (restoredBoxSnapshot && Date.now() < restoredBoxUntil) {
      const snap = restoredBoxSnapshot
      cancelFitAnim()
      box.x = snap.x
      box.y = snap.y
      box.w = snap.w
      box.h = snap.h
      fitReady = true
      return
    }
    restoredBoxSnapshot = null
    const animate = pendingAnimateFit
    pendingAnimateFit = false
    requestAnimationFrame(() => fit(animate))
  },
  { flush: 'post' },
)

function onWheel(event: WheelEvent) {
  const el = svgEl.value
  if (!el) return
  cancelFitAnim()
  event.preventDefault()
  const rect = el.getBoundingClientRect()
  const fx = (event.clientX - rect.left) / rect.width
  const fy = (event.clientY - rect.top) / rect.height
  const factor = Math.exp(Math.sign(event.deltaY) * 0.12)
  const w = Math.min(Math.max(box.w * factor, 120), layout.value.width * 4 || 4000)
  const h = (w / box.w) * box.h
  box.x += (box.w - w) * fx
  box.y += (box.h - h) * fy
  box.w = w
  box.h = h
}

let drag: { x: number; y: number; bx: number; by: number; moved: boolean } | null = null
function onPointerDown(event: PointerEvent) {
  if (event.button !== 0) return
  cancelFitAnim()
  drag = { x: event.clientX, y: event.clientY, bx: box.x, by: box.y, moved: false }
}
function onPointerMove(event: PointerEvent) {
  const el = svgEl.value
  if (!drag || !el) return
  const dx = event.clientX - drag.x
  const dy = event.clientY - drag.y
  // 容忍 5px 以内的点击手抖，避免误判为拖拽画布而吞掉点击事件
  if (!drag.moved) {
    if (Math.hypot(dx, dy) <= 5) return
    drag.moved = true
  }
  const scale = box.w / el.clientWidth
  box.x = drag.bx - dx * scale
  box.y = drag.by - dy * scale
}
function onPointerUp() {
  window.setTimeout(() => (drag = null), 0)
}

/* ------------------------------------------------------------ 画 */

function edgePath(n: GNode): string {
  const p = n.parent
  if (!p) return ''
  const mx = (p.x + n.x) / 2
  return `M${p.x},${p.y} C${mx},${p.y} ${mx},${n.y} ${n.x},${n.y}`
}

const hoveredId = ref('')
const hovered = computed(() => nodes.value.find((n) => n.id === hoveredId.value) ?? null)

function nodePathIds(n: GNode): string[] {
  const out: string[] = []
  let cur: GNode | null = n
  while (cur && cur.depth > 0) {
    out.unshift(cur.id)
    cur = cur.parent
  }
  return out
}

const radialBreadcrumbs = computed(() => {
  if (view.value !== 'radial' || radialMode.value !== 'progressive' || !radialPath.value.length) return []
  const byId = new Map(nodes.value.map((n) => [n.id, n]))
  const out: { id: string; label: string; depth: number }[] = []
  radialPath.value.forEach((id, idx) => {
    const n = byId.get(id)
    if (n) out.push({ id: n.id, label: n.label, depth: idx + 1 })
  })
  return out
})

const radialFocus = computed(() => {
  const sc = radialScene.value
  if (!sc) {
    return {
      active: false,
      groupId: '',
      litNodeIds: new Set<string>(),
      activePathSet: new Set<string>(),
      selectedNodeId: '',
      hoveredNodeId: '',
    }
  }
  const visibleMap = new Map<string, RadialRingNode>()
  sc.allNodes.forEach((n) => visibleMap.set(n.id, n))

  const resolveVisible = (node: GNode | null): string => {
    let cur = node
    while (cur) {
      if (visibleMap.has(cur.id)) return cur.id
      cur = cur.parent
    }
    return ''
  }

  const selVisible = resolveVisible(selected.value)
  const hovVisible = resolveVisible(hovered.value)

  if (!sc.isExpandAll) {
    const validPath = radialPath.value.filter((id) => visibleMap.has(id))
    const activePathSet = new Set(validPath)
    const hasPath = validPath.length > 0
    if (!hasPath) {
      return {
        active: false,
        groupId: '',
        litNodeIds: new Set<string>(),
        activePathSet,
        selectedNodeId: selVisible,
        hoveredNodeId: hovVisible,
      }
    }
    const litNodeIds = new Set<string>(validPath)
    const outerRing = sc.rings[sc.rings.length - 1]
    if (outerRing && outerRing.depth === sc.maxVisibleRing && sc.maxVisibleRing > 1) {
      outerRing.nodes.forEach((n) => litNodeIds.add(n.id))
    }
    const focusId = validPath[validPath.length - 1]
    const groupId = visibleMap.get(focusId)?.groupId ?? validPath[0] ?? ''
    return {
      active: true,
      groupId,
      litNodeIds,
      activePathSet,
      selectedNodeId: selVisible || focusId,
      hoveredNodeId: hovVisible,
    }
  }

  const focusId = hovVisible || selVisible
  if (!focusId) {
    return {
      active: false,
      groupId: '',
      litNodeIds: new Set<string>(),
      activePathSet: new Set<string>(),
      selectedNodeId: '',
      hoveredNodeId: '',
    }
  }

  const litNodeIds = new Set<string>()
  const focusEntry = visibleMap.get(focusId)!
  let anc: GNode | null = focusEntry.node
  while (anc) {
    if (visibleMap.has(anc.id)) litNodeIds.add(anc.id)
    anc = anc.parent
  }
  const addDesc = (cur: GNode) => {
    if (visibleMap.has(cur.id)) litNodeIds.add(cur.id)
    cur.children.forEach(addDesc)
  }
  addDesc(focusEntry.node)

  return {
    active: true,
    groupId: focusEntry.groupId,
    litNodeIds,
    activePathSet: litNodeIds,
    selectedNodeId: selVisible,
    hoveredNodeId: hovVisible,
  }
})

function isRadialNodeLit(nodeId: string): boolean {
  const f = radialFocus.value
  return !f.active || f.litNodeIds.has(nodeId)
}

function isRadialEdgeLit(e: RadialEdge): boolean {
  const f = radialFocus.value
  return !f.active || (f.litNodeIds.has(e.targetId) && (e.sourceId === 'root' || f.litNodeIds.has(e.sourceId)))
}

function setRadialMode(next: 'progressive' | 'all') {
  if (radialMode.value === next) return
  pendingAnimateFit = true
  radialMode.value = next
  hoveredId.value = ''
  if (next === 'progressive') {
    radialPath.value = selected.value && selected.value.depth > 0 ? nodePathIds(selected.value) : []
  }
}

function collapseProgressiveToRoot() {
  pendingAnimateFit = true
  radialMode.value = 'progressive'
  radialPath.value = []
  selectedId.value = ''
  hoveredId.value = ''
}

function jumpToRadialDepth(depth: number) {
  pendingAnimateFit = true
  radialMode.value = 'progressive'
  if (depth <= 0) {
    radialPath.value = []
    selectedId.value = ''
    return
  }
  const next = radialPath.value.slice(0, depth)
  radialPath.value = next
  const tailId = next[next.length - 1] ?? ''
  selectedId.value = tailId
  const tailNode = nodes.value.find((n) => n.id === tailId)
  if (tailNode) {
    previewPage.value = tailNode.pages[0] ?? 0
    expandedQid.value = ''
  }
}

function onRadialNodeClick(n: GNode) {
  if (drag?.moved) return
  if (radialMode.value === 'all') {
    pick(n)
    return
  }
  const currentTail = radialPath.value[radialPath.value.length - 1]
  if (currentTail === n.id) {
    pendingAnimateFit = true
    const next = radialPath.value.slice(0, -1)
    radialPath.value = next
    const newTail = next[next.length - 1] ?? ''
    selectedId.value = newTail
    const tailNode = nodes.value.find((x) => x.id === newTail)
    previewPage.value = tailNode?.pages[0] ?? 0
    expandedQid.value = ''
    return
  }
  pendingAnimateFit = true
  radialPath.value = nodePathIds(n)
  selectedId.value = n.id
  previewPage.value = n.pages[0] ?? 0
  expandedQid.value = ''
}

function onSvgClick() {
  if (drag?.moved || view.value !== 'radial') return
  if (radialMode.value === 'progressive') {
    if (radialPath.value.length > 0 || selectedId.value) {
      collapseProgressiveToRoot()
    }
  } else if (selectedId.value) {
    selectedId.value = ''
  }
}

function drillRadialChapter(node: GNode) {
  if (!node.chapterId) return
  scope.value = node.chapterId
  radialPath.value = []
  selectedId.value = ''
  hoveredId.value = ''
}

function returnToAllScope() {
  scope.value = ALL
  radialPath.value = []
  selectedId.value = ''
  hoveredId.value = ''
}

function clickRadialCenter() {
  if (drag?.moved) return
  if (radialMode.value === 'progressive' && radialPath.value.length > 0) {
    collapseProgressiveToRoot()
    return
  }
  if (radialMode.value === 'all' && selectedId.value) {
    selectedId.value = ''
    return
  }
  if (scope.value !== ALL && chapters.value.length > 1) {
    returnToAllScope()
    return
  }
  fit(true)
}

/** 选中态只标明当前节点直系路径；悬停节点时一并照亮下属分支方便浏览 */
const focusIds = computed(() => {
  const out = new Set<string>()
  const addAncestors = (start: GNode | null) => {
    let cur = start
    while (cur) {
      out.add(cur.id)
      cur = cur.parent
    }
  }
  if (selected.value) addAncestors(selected.value)
  if (hovered.value) {
    addAncestors(hovered.value)
    const addSubtree = (cur: GNode) => {
      out.add(cur.id)
      cur.children.forEach(addSubtree)
    }
    addSubtree(hovered.value)
  }
  return out
})
const hasFocus = computed(() => Boolean(selected.value || hovered.value))

/**
 * 名字放哪：树形里根写在左边、中间层写在左上、叶子写在右边。
 */
function labelAttrs(n: GNode) {
  const r = R[n.kind] + 5
  if (n.depth === 0) return { x: n.x - r, y: n.y + 5, anchor: 'end', transform: '' }
  if (n.children.length) return { x: n.x - r, y: n.y - r - 2, anchor: 'end', transform: '' }
  return { x: n.x + r, y: n.y + 4, anchor: 'start', transform: '' }
}

/** 环形布局水平标签一体化点击热区：桥接圆点、标题与页码，避免间隙与边缘误点背景 */
function radialLabelHitAttrs(n: RadialRingNode) {
  const box = n.labelPos.box
  const h = Math.max(box.h + 4, 24)
  const y = n.labelPos.ly - h / 2
  const alignedWithDot = Math.abs(n.labelPos.ly - n.y) <= 10
  const dotPad = n.ring === 1 ? 14 : 10
  let left = box.x - 8
  let right = box.x + box.w + 8
  if (alignedWithDot && n.labelPos.anchor === 'start') {
    left = Math.min(n.x - dotPad, box.x - 8)
    right = box.x + box.w + 10
  } else if (alignedWithDot && n.labelPos.anchor === 'end') {
    left = box.x - 10
    right = Math.max(n.x + dotPad, box.x + box.w + 8)
  }
  return {
    x: left.toFixed(2),
    y: y.toFixed(2),
    width: Math.max(36, right - left).toFixed(2),
    height: h.toFixed(2),
  }
}

/** 环形布局放射状旋转标签点击热区（位于节点局部旋转坐标系内） */
function radialRotatedHitAttrs(n: RadialRingNode) {
  const isOut = n.labelMode === 'radial-out'
  const anchorEnd = isOut ? n.flip : !n.flip
  const offset = isOut ? 8 : 9
  const textW = measureTextWidth(n.label, 11.5, isOut ? 500 : 600)
  const span = offset + textW + 10
  const h = 18
  return {
    x: (anchorEnd ? -span : -6).toFixed(2),
    y: (-h / 2).toFixed(2),
    width: (span + 6).toFixed(2),
    height: h.toFixed(2),
  }
}

/** 树形布局节点文字与圆点一体化点击热区 */
function treeLabelHitAttrs(n: GNode) {
  const la = labelAttrs(n)
  const w = labelWidth(n)
  const h = Math.max(24, FONT[n.kind] + 10)
  const cy = la.y - FONT[n.kind] * 0.35
  let left = la.x - w - 12
  let right = Math.abs(cy - n.y) <= 10 ? Math.max(n.x + 12, la.x + 8) : la.x + 8
  if (la.anchor === 'start') {
    left = Math.min(n.x - 12, la.x - 8)
    right = la.x + w + 12
  }
  return {
    x: left.toFixed(2),
    y: (cy - h / 2).toFixed(2),
    width: Math.max(36, right - left).toFixed(2),
    height: h.toFixed(2),
  }
}

/* ------------------------------------------------------------ 选中 */

const selected = computed(() => nodes.value.find((n) => n.id === selectedId.value) ?? null)
const previewPage = ref(0)
const expandedQid = ref('')

watch(
  () => selected.value?.chapterId,
  async (cid) => {
    if (!cid || live.detail?.id === cid || cid in chapterVideos.value) return
    try {
      const detail = await api.course(cid)
      chapterVideos.value = { ...chapterVideos.value, [cid]: detail.knowledgeVideos ?? [] }
    } catch {
      chapterVideos.value = { ...chapterVideos.value, [cid]: [] }
    }
  },
  { immediate: true },
)

const matchedKv = computed<KnowledgeVideo | null>(() => {
  const n = selected.value
  if (!n || n.kind !== 'point') return null
  const list =
    (live.detail?.id === n.chapterId ? live.detail?.knowledgeVideos : undefined) ??
    chapterVideos.value[n.chapterId] ??
    []
  return matchKnowledgeVideo(list, { title: n.name, label: n.full, pages: n.pages })
})

const editChapterId = computed(() => {
  if (selected.value?.chapterId) return selected.value.chapterId
  if (scope.value !== ALL) return scope.value
  return chapters.value.find((c) => c.id === live.currentId)?.id ?? chapters.value[0]?.id ?? ''
})

function pick(n: GNode) {
  if (drag?.moved) return
  selectedId.value = selectedId.value === n.id ? '' : n.id
  previewPage.value = n.pages[0] ?? 0
  expandedQid.value = ''
}

function pickFromPanel(n: GNode) {
  if (view.value === 'radial' && radialMode.value === 'progressive') {
    pendingAnimateFit = true
    radialPath.value = nodePathIds(n)
    selectedId.value = n.id
    previewPage.value = n.pages[0] ?? 0
    expandedQid.value = ''
    return
  }
  pick(n)
}

function isCorrectOption(q: Question, key: string): boolean {
  return Array.isArray(q.answer) ? q.answer.includes(key) : q.answer === key
}

function formatAnswer(q: Question): string {
  if (q.type === 'blank') {
    return Array.isArray(q.answer) ? q.answer.join('；') : String(q.answer ?? '')
  }
  if (q.type === 'short') {
    return Array.isArray(q.answer) ? q.answer.join('\n') : String(q.answer ?? '')
  }
  if (Array.isArray(q.answer)) return q.answer.map((a) => String(a).toUpperCase()).join('、')
  const ans = String(q.answer ?? '')
  if (q.type === 'judge' && q.options?.[ans]) return q.options[ans]
  return ans.toUpperCase()
}

async function locateExercise(chapterId: string, qid: string) {
  focusExercise(chapterId, qid)
  if (live.currentId !== chapterId) await live.selectCourse(chapterId)
  await router.push({ path: '/courses', query: { ...route.query, tab: 'exercises' } })
}

const squeeze = (s: string) => s.replace(/[\s，,。.；;：:、（）()《》“”"'‘’\-—·]+/g, '').toLowerCase()

/**
 * 考这个知识点的题：后端已经把题对到图谱上（`graph_points`）就只认它，和习题栏的标签一致；
 * 老数据没有这个字段时，出处页在它的页码里，或题目自带的知识点名字和它对得上
 */
const related = computed(() => {
  const n = selected.value
  if (!n || n.kind !== 'point') return []
  const name = squeeze(n.full)
  return (questions.value[n.chapterId] ?? []).filter((q) => {
    if (q.graph_points) return q.graph_points.some((p) => p.title === n.name)
    if (q.page && n.pages.includes(q.page)) return true
    return q.knowledge_points.some((kp) => {
      const k = squeeze(kp)
      return k.length >= 2 && name.length >= 2 && (k.includes(name) || name.includes(k))
    })
  })
})

const TYPE: Record<string, string> = { single: '单选', multiple: '多选', judge: '判断', blank: '填空', short: '简答' }
const KIND_LABEL: Record<Kind, string> = { course: '课程', chapter: '章', section: '节', point: '知识点' }

function breadcrumb(n: GNode): string {
  const out: string[] = []
  let p = n.parent
  while (p && p.kind !== 'course') {
    out.unshift(p.kind === 'chapter' ? p.label : p.label)
    p = p.parent
  }
  return out.join(' · ')
}

const totals = computed(() => {
  const ks = chapters.value.map((c) => knowledge.value[c.id])
  return {
    sections: ks.reduce((n, k) => n + (k?.sections.length ?? 0), 0),
    points: ks.reduce((n, k) => n + pointCount(k), 0),
  }
})

function generate(chapterId: string) {
  void runGenerateKnowledge(chapterId, knowledge.value[chapterId])
}

const missingKnowledgeChapters = computed(() =>
  chapters.value.filter((c) => c.summary && !pointCount(knowledge.value[c.id])),
)
const batchGeneratingKp = ref(false)

async function generateAllMissingKnowledge() {
  const targets = missingKnowledgeChapters.value
  if (!targets.length || batchGeneratingKp.value) return
  if (!providers.hasOwnKey) {
    ElMessage.warning('请先到「设置 → 模型服务」填写文本模型 API Key')
    return
  }
  try {
    await ElMessageBox.confirm(
      `将为当前课程中尚未提取知识点的 ${targets.length} 个章节依次生成知识点图谱，按模型用量计费。是否继续？`,
      '整课一键生成知识点',
      { confirmButtonText: `开始生成（${targets.length} 章）`, cancelButtonText: '取消', type: 'info' },
    )
  } catch {
    return
  }
  batchGeneratingKp.value = true
  let ok = 0
  let failed = 0
  try {
    for (const ch of targets) {
      const done = await live.generateKnowledge(ch.id)
      if (done) ok += 1
      else failed += 1
    }
    if (failed > 0) {
      ElMessage.warning(`已完成 ${ok} 章知识点生成，另有 ${failed} 章失败（可单独重试）`)
    } else if (ok > 0) {
      ElMessage.success(`已为全部 ${ok} 章生成知识点图谱`)
    }
  } finally {
    batchGeneratingKp.value = false
  }
}

const resizeObserver = typeof ResizeObserver !== 'undefined' ? new ResizeObserver(() => fit(false)) : null
watch(svgEl, (el, prev) => {
  if (prev) resizeObserver?.unobserve(prev)
  if (el) {
    resizeObserver?.observe(el)
    requestAnimationFrame(() => fit(false))
  }
})
let themeObserver: MutationObserver | null = null
let unregisterGraphState: () => void = () => {}
onMounted(() => {
  const saved = consumePendingViewState<{
    scope?: string
    view?: 'radial' | 'tree'
    radialMode?: 'progressive' | 'all'
    radialPath?: string[]
    selectedId?: string
    box?: { x: number; y: number; w: number; h: number }
  }>('graph')
  if (saved) {
    suppressScopeReset = true
    if (saved.view === 'radial' || saved.view === 'tree') view.value = saved.view
    if (saved.radialMode === 'progressive' || saved.radialMode === 'all') radialMode.value = saved.radialMode
    if (typeof saved.scope === 'string' && saved.scope) scope.value = saved.scope
    if (Array.isArray(saved.radialPath)) radialPath.value = [...saved.radialPath]
    if (typeof saved.selectedId === 'string') selectedId.value = saved.selectedId
    window.setTimeout(() => {
      suppressScopeReset = false
    }, 0)
    if (saved.box && saved.box.w > 0 && saved.box.h > 0) {
      restoredBoxSnapshot = { ...saved.box }
      restoredBoxUntil = Date.now() + 900
      box.x = saved.box.x
      box.y = saved.box.y
      box.w = saved.box.w
      box.h = saved.box.h
      fitReady = true
    }
  }
  unregisterGraphState = registerViewStateHook('graph', () => ({
    scope: scope.value,
    view: view.value,
    radialMode: radialMode.value,
    radialPath: [...radialPath.value],
    selectedId: selectedId.value,
    box: { x: box.x, y: box.y, w: box.w, h: box.h },
  }))
  if (svgEl.value) resizeObserver?.observe(svgEl.value)
  window.addEventListener('pointerup', onPointerUp)
  if (typeof document !== 'undefined') {
    isDarkTheme.value = document.documentElement.getAttribute('data-theme') === 'dark'
    if (typeof MutationObserver !== 'undefined') {
      themeObserver = new MutationObserver(() => {
        isDarkTheme.value = document.documentElement.getAttribute('data-theme') === 'dark'
      })
      themeObserver.observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme'] })
    }
    if ('fonts' in document) {
      void document.fonts.ready.then(() => {
        fontReadyTick.value += 1
        requestAnimationFrame(() => fit(false))
      })
    }
  }
})
onBeforeUnmount(() => {
  unregisterGraphState()
  cancelFitAnim()
  resizeObserver?.disconnect()
  themeObserver?.disconnect()
  window.removeEventListener('pointerup', onPointerUp)
})
</script>

<template>
  <div class="graph" :class="{ 'panel-off': !panelOpen }">
    <div class="canvas">
      <div class="toolbar">
        <div class="toolbar-primary">
          <el-select v-model="scope" size="small" class="scope-select">
            <el-option :value="ALL" :label="`整门课程（${chapters.length} 份课件）`" />
            <el-option v-for="c in chapters" :key="c.id" :value="c.id" :label="cleanChapterTitle(c.summary?.title ?? c.id)" />
          </el-select>
          <div class="seg" role="tablist" aria-label="图谱布局">
            <button type="button" role="tab" :aria-selected="view === 'radial'" :class="{ on: view === 'radial' }" @click="setView('radial')">环形</button>
            <button type="button" role="tab" :aria-selected="view === 'tree'" :class="{ on: view === 'tree' }" @click="setView('tree')">树形</button>
          </div>
          <div v-if="view === 'radial'" class="seg seg-mode" role="tablist" aria-label="环形展开模式">
            <button
              type="button"
              role="tab"
              :aria-selected="radialMode === 'progressive'"
              :class="{ on: radialMode === 'progressive' }"
              title="默认仅展示一层同心圆，点击节点逐层在外围展开并变暗其余分支"
              @click="setRadialMode('progressive')"
            >
              逐层展开
            </button>
            <button
              type="button"
              role="tab"
              :aria-selected="radialMode === 'all'"
              :class="{ on: radialMode === 'all' }"
              title="一次性展开全部层级与所有知识点"
              @click="setRadialMode('all')"
            >
              全部展开
            </button>
          </div>
        </div>
        <div class="toolbar-ops">
          <el-button
            size="small"
            :disabled="!editChapterId || !knowledge[editChapterId]"
            @click="editOpen = true"
          >
            <AppIcon name="pencil" :size="13" /> 编辑知识点
          </el-button>
          <el-dropdown v-if="exportChapterId && hasSections" trigger="click" placement="bottom-end">
            <el-button size="small">
              <AppIcon name="download" :size="13" /> 导出 <AppIcon name="chevron-down" :size="12" style="margin-left: 3px" />
            </el-button>
            <template #dropdown>
              <el-dropdown-menu>
                <el-dropdown-item class="export-drop-item">
                  <a class="drop-link" :href="api.knowledgeExportUrl(exportChapterId, 'xmind', exportScope)">
                    XMind 思维导图 (.xmind)
                  </a>
                </el-dropdown-item>
                <el-dropdown-item class="export-drop-item">
                  <a class="drop-link" :href="api.knowledgeExportUrl(exportChapterId, 'xlsx', exportScope)">
                    学习通知识图谱表格 (.xlsx)
                  </a>
                </el-dropdown-item>
                <el-dropdown-item class="export-drop-item">
                  <a class="drop-link" :href="api.knowledgeExportUrl(exportChapterId, 'txt', exportScope)">
                    学习通章节目录 (.txt)
                  </a>
                </el-dropdown-item>
              </el-dropdown-menu>
            </template>
          </el-dropdown>
          <el-button
            size="small"
            :title="panelOpen ? '收起右侧详情栏，放大图谱画布' : '展开右侧详情与章节分布'"
            @click="togglePanel"
          >
            <AppIcon :name="panelOpen ? 'chevron-right' : 'chevron-left'" :size="13" />
            {{ panelOpen ? '收起详情' : '展开详情' }}
          </el-button>
        </div>
      </div>

      <div v-if="root && view === 'radial' && radialBreadcrumbs.length" class="radial-crumbs" aria-label="展开层级路径">
        <button type="button" class="rc-btn" @click="jumpToRadialDepth(0)">一级全览</button>
        <template v-for="(c, ci) in radialBreadcrumbs" :key="c.id">
          <span class="rc-sep" aria-hidden="true">›</span>
          <button
            type="button"
            class="rc-btn"
            :class="{ current: ci === radialBreadcrumbs.length - 1 }"
            @click="jumpToRadialDepth(c.depth)"
          >
            {{ c.label }}
          </button>
        </template>
      </div>

      <svg
        v-if="root"
        ref="svgEl"
        class="svg"
        :class="[`view-${view}`, { grabbing: drag, 'is-dark': isDarkTheme }]"
        :viewBox="`${box.x} ${box.y} ${box.w} ${box.h}`"
        @wheel="onWheel"
        @pointerdown="onPointerDown"
        @pointermove="onPointerMove"
        @click="onSvgClick"
      >
        <defs>
          <filter
            id="gp-af-med-shadow"
            x="-30%"
            y="-30%"
            width="160%"
            height="160%"
          >
            <feDropShadow
              dx="0"
              dy="4"
              stdDeviation="7"
              :flood-color="isDarkTheme ? '#000000' : '#0f172a'"
              :flood-opacity="isDarkTheme ? '0.48' : '0.09'"
            />
          </filter>
          <filter id="gp-star-glow" x="-50%" y="-50%" width="200%" height="200%">
            <feGaussianBlur stdDeviation="2.8" result="blur" />
            <feMerge>
              <feMergeNode in="blur" />
              <feMergeNode in="SourceGraphic" />
            </feMerge>
          </filter>
          <template v-if="view === 'radial' && radialScene">
            <linearGradient
              v-for="(e, idx) in radialScene.edges"
              :key="e.id"
              :id="`gp-af-grad-${idx}`"
              gradientUnits="userSpaceOnUse"
              :x1="e.x1"
              :y1="e.y1"
              :x2="e.x2"
              :y2="e.y2"
            >
              <stop
                offset="0%"
                :stop-color="e.color"
                :stop-opacity="
                  radialScene.isExpandAll
                    ? e.depth === 1
                      ? 0.78
                      : e.depth === 2
                        ? 0.64
                        : 0.56
                    : isRadialEdgeLit(e)
                      ? 0.82
                      : 0.45
                "
              />
              <stop
                offset="100%"
                :stop-color="e.color"
                :stop-opacity="
                  radialScene.isExpandAll
                    ? e.depth === 1
                      ? 0.68
                      : e.depth === 2
                        ? 0.44
                        : 0.34
                    : isRadialEdgeLit(e)
                      ? 0.62
                      : 0.30
                "
              />
            </linearGradient>
          </template>
        </defs>

        <!-- 环形：逐层星环 / 一键全部展开 -->
        <template v-if="view === 'radial' && radialScene">
          <g class="af-layer-backdrop" aria-hidden="true">
            <template v-if="isDarkTheme">
              <circle
                v-for="(st, si) in radialScene.stars"
                :key="`st-${si}`"
                :cx="st.cx.toFixed(1)"
                :cy="st.cy.toFixed(1)"
                :r="st.r"
                fill="#cbd5e1"
                :opacity="st.opacity"
              />
            </template>

            <path
              v-for="sec in radialScene.sectors"
              :key="sec.key"
              :d="sec.nebulaD"
              :fill="sec.color"
              class="af-nebula"
              :class="{
                soft: radialScene.isExpandAll,
                active: radialScene.isExpandAll && radialFocus.active && radialFocus.groupId === sec.groupId,
                dimmed: radialScene.isExpandAll && radialFocus.active && radialFocus.groupId !== sec.groupId,
              }"
            />

            <circle
              v-for="rg in radialScene.rings"
              :key="`orb-${rg.depth}-${radialScene.isExpandAll ? 'all' : 'pr'}`"
              cx="0"
              cy="0"
              :r="rg.r"
              class="af-orbit"
              :class="{
                'outer-fresh': !radialScene.isExpandAll && rg.isOuterFresh && rg.depth > 1,
                'inner-dimmed': !radialScene.isExpandAll && radialScene.maxVisibleRing > rg.depth,
                'all-r1': radialScene.isExpandAll && rg.depth === 1,
              }"
            />

            <template v-if="radialScene.isExpandAll">
              <path
                v-for="sec in radialScene.sectors.filter((s) => s.arcD)"
                :key="`arc-${sec.key}`"
                :d="sec.arcD"
                :stroke="sec.color"
                stroke-width="1"
                class="af-constellation"
                :class="{ dimmed: radialFocus.active && radialFocus.groupId !== sec.groupId }"
              />
            </template>
          </g>

          <g class="af-layer-edges">
            <path
              v-for="(e, idx) in radialScene.edges"
              :key="e.id"
              :d="e.d"
              :stroke="`url(#gp-af-grad-${idx})`"
              :stroke-width="
                radialScene.isExpandAll
                  ? radialFocus.active && isRadialEdgeLit(e)
                    ? e.depth === 1
                      ? 2.5
                      : e.depth === 2
                        ? 1.95
                        : 1.6
                    : e.depth === 1
                      ? 1.9
                      : e.depth === 2
                        ? 1.3
                        : 0.95
                  : isRadialEdgeLit(e)
                    ? e.depth === 1
                      ? 2.15
                      : 1.7
                    : e.depth === 1
                      ? 1.6
                      : 1.25
              "
              :filter="isDarkTheme && radialFocus.active && isRadialEdgeLit(e) ? 'url(#gp-star-glow)' : undefined"
              class="af-edge"
              :class="{
                dimmed: radialFocus.active && !isRadialEdgeLit(e),
                fresh: !radialScene.isExpandAll && e.isFresh,
              }"
            />
          </g>

          <g class="af-layer-nodes">
            <g
              v-for="n in radialScene.allNodes"
              :key="`rn-${n.id}`"
              class="af-node"
              :data-group="n.groupId"
              :data-id="n.id"
              :data-ring="n.ring"
              :class="{
                dimmed: radialFocus.active && !isRadialNodeLit(n.id),
                hovered: radialFocus.hoveredNodeId === n.id,
                selected: radialFocus.selectedNodeId === n.id,
                fresh: !radialScene.isExpandAll && n.isFresh,
              }"
              @pointerenter="hoveredId = n.id"
              @pointerleave="hoveredId === n.id && (hoveredId = '')"
              @click.stop="onRadialNodeClick(n.node)"
              @dblclick.stop="radialScene.scopeMode === 'course' && n.node.kind === 'chapter' && drillRadialChapter(n.node)"
            >
              <title>{{ [n.node.full, n.node.pages.length ? `第${pageRanges(n.node.pages)}页` : (n.node.kind === 'point' ? '无对应页' : ''), !radialScene.isExpandAll && n.hasChildren ? '点击展开/收起下一层同心圆' : '', radialScene.scopeMode === 'course' && n.node.kind === 'chapter' ? '双击进入本章视图' : '', n.node.brief].filter(Boolean).join('\n') }}</title>
              <circle
                class="af-hit"
                fill="transparent"
                :cx="n.x.toFixed(2)"
                :cy="n.y.toFixed(2)"
                :r="n.ring === 1 ? 18 : n.hasChildren ? 15 : 13"
              />

              <!-- Ring 1 primary star node -->
              <template v-if="n.ring === 1">
                <circle
                  :cx="n.x.toFixed(2)"
                  :cy="n.y.toFixed(2)"
                  :r="radialScene.isExpandAll ? 12.5 : 13.5"
                  :fill="hexToRgba(n.color, isDarkTheme ? 0.20 : 0.12)"
                />
                <circle
                  :cx="n.x.toFixed(2)"
                  :cy="n.y.toFixed(2)"
                  :r="radialScene.isExpandAll ? 9.2 : 9.8"
                  fill="none"
                  :stroke="hexToRgba(n.color, isDarkTheme ? 0.44 : 0.30)"
                  stroke-width="1"
                />
                <circle
                  v-if="n.id === radialFocus.selectedNodeId"
                  class="af-sel-halo"
                  :cx="n.x.toFixed(2)"
                  :cy="n.y.toFixed(2)"
                  r="12"
                />
                <circle
                  :cx="n.x.toFixed(2)"
                  :cy="n.y.toFixed(2)"
                  :r="radialScene.isExpandAll ? (radialScene.scopeMode === 'course' ? 6.2 : 5.6) : 6.6"
                  :fill="radialScene.scopeMode === 'course' || !radialScene.isExpandAll ? n.color : 'var(--af-node-surface)'"
                  :stroke="radialScene.scopeMode === 'course' || !radialScene.isExpandAll ? 'var(--af-node-surface)' : n.color"
                  stroke-width="2"
                  :filter="isDarkTheme && isRadialNodeLit(n.id) ? 'url(#gp-star-glow)' : undefined"
                />
              </template>

              <!-- Intermediate branch node (has children) -->
              <template v-else-if="n.hasChildren">
                <circle
                  v-if="!radialScene.isExpandAll"
                  :cx="n.x.toFixed(2)"
                  :cy="n.y.toFixed(2)"
                  r="8.6"
                  :fill="hexToRgba(n.color, isDarkTheme ? 0.18 : 0.11)"
                />
                <circle
                  v-if="n.id === radialFocus.selectedNodeId"
                  class="af-sel-halo"
                  :cx="n.x.toFixed(2)"
                  :cy="n.y.toFixed(2)"
                  :r="radialScene.isExpandAll ? 8.2 : 9.8"
                />
                <circle
                  :cx="n.x.toFixed(2)"
                  :cy="n.y.toFixed(2)"
                  :r="radialScene.isExpandAll ? 4.6 : 5.5"
                  :fill="!radialScene.isExpandAll && radialFocus.activePathSet.has(n.id) ? n.color : 'var(--af-node-surface)'"
                  :stroke="!radialScene.isExpandAll && radialFocus.activePathSet.has(n.id) ? 'var(--af-node-surface)' : n.color"
                  stroke-width="1.9"
                  :filter="isDarkTheme && isRadialNodeLit(n.id) ? 'url(#gp-star-glow)' : undefined"
                />
              </template>

              <!-- Leaf knowledge point node -->
              <template v-else>
                <circle
                  v-if="n.id === radialFocus.selectedNodeId"
                  class="af-sel-halo"
                  :cx="n.x.toFixed(2)"
                  :cy="n.y.toFixed(2)"
                  :r="radialScene.isExpandAll && n.labelMode === 'radial-out' ? 6.8 : 8.4"
                />
                <circle
                  :cx="n.x.toFixed(2)"
                  :cy="n.y.toFixed(2)"
                  :r="radialScene.isExpandAll && n.labelMode === 'radial-out' ? 3.2 : 4.5"
                  :fill="n.hasPages ? hexToRgba(n.color, isDarkTheme ? 0.34 : 0.22) : 'var(--af-halo)'"
                  :stroke="n.hasPages ? n.color : 'var(--text-3)'"
                  :stroke-width="radialScene.isExpandAll && n.labelMode === 'radial-out' ? 1.5 : 1.85"
                  :stroke-dasharray="n.hasPages ? undefined : '2.2 2'"
                />
              </template>
            </g>
          </g>

          <g class="af-layer-labels">
            <g
              v-for="n in radialScene.allNodes"
              :key="`rl-${n.id}`"
              class="af-node"
              :data-group="n.groupId"
              :data-id="n.id"
              :data-ring="n.ring"
              :class="{
                dimmed: radialFocus.active && !isRadialNodeLit(n.id),
                hovered: radialFocus.hoveredNodeId === n.id,
                selected: radialFocus.selectedNodeId === n.id,
                fresh: !radialScene.isExpandAll && n.isFresh,
              }"
              @pointerenter="hoveredId = n.id"
              @pointerleave="hoveredId === n.id && (hoveredId = '')"
              @click.stop="onRadialNodeClick(n.node)"
              @dblclick.stop="radialScene.scopeMode === 'course' && n.node.kind === 'chapter' && drillRadialChapter(n.node)"
            >
              <g
                v-if="n.labelMode === 'radial-in' || n.labelMode === 'radial-out'"
                :transform="`translate(${n.x.toFixed(2)} ${n.y.toFixed(2)}) rotate(${n.rot.toFixed(2)})`"
              >
                <rect class="af-hit-pill" fill="transparent" v-bind="radialRotatedHitAttrs(n)" rx="5" />
                <text
                  :x="n.labelMode === 'radial-out' ? (n.flip ? -8 : 8) : n.flip ? 9 : -9"
                  y="0"
                  :text-anchor="n.labelMode === 'radial-out' ? (n.flip ? 'end' : 'start') : n.flip ? 'start' : 'end'"
                  class="af-label"
                  :class="n.labelMode === 'radial-out' ? 'af-r3-label' : 'af-r2-radial-label'"
                >
                  {{ n.label }}
                </text>
              </g>
              <template v-else>
                <rect class="af-hit-pill" fill="transparent" v-bind="radialLabelHitAttrs(n)" rx="7" />
                <text
                  :x="n.labelPos.lx.toFixed(2)"
                  :y="n.labelPos.ly.toFixed(2)"
                  :text-anchor="n.labelPos.anchor"
                  class="af-label"
                  :class="n.ring === 1 ? 'af-r1-label' : n.hasChildren ? 'af-r2-branch-label' : 'af-r2-label'"
                >
                  <template v-if="n.labelPos.showMeta && n.metaText">
                    <template v-if="n.labelPos.anchor === 'start'">
                      <tspan class="af-lbl-main">{{ n.label }}</tspan>
                      <tspan dx="7" class="af-r2-meta">{{ n.metaText }}</tspan>
                    </template>
                    <template v-else>
                      <tspan class="af-r2-meta">{{ n.metaText }}</tspan>
                      <tspan dx="7" class="af-lbl-main">{{ n.label }}</tspan>
                    </template>
                  </template>
                  <template v-else>
                    <tspan class="af-lbl-main">{{ n.label }}</tspan>
                  </template>
                </text>
              </template>
            </g>
          </g>

          <g class="af-layer-center">
            <g class="af-center" @click.stop="clickRadialCenter">
              <title>{{ radialMode === 'progressive' && radialPath.length ? '点击收起回第一层同心圆' : scope !== ALL && chapters.length > 1 ? '点击返回全课程全景' : '点击取消选中 / 居中适配' }}</title>
              <circle cx="0" cy="0" :r="radialScene.R0 + 6.5" class="af-center-compass" />
              <circle cx="0" cy="0" :r="radialScene.R0" class="af-center-disc" filter="url(#gp-af-med-shadow)" />
              <circle cx="0" cy="0" :r="radialScene.R0 - 3.8" class="af-center-inner" />
              <text
                v-for="(ln, li) in radialScene.coreTitleLines"
                :key="`ct-${li}`"
                x="0"
                :y="(radialScene.coreTitleLines.length === 1 ? -7 : -13) + li * 16"
                text-anchor="middle"
                dominant-baseline="central"
                class="af-center-title"
              >
                {{ ln }}
              </text>
              <text
                x="0"
                :y="radialScene.coreTitleLines.length === 1 ? 14 : 20"
                text-anchor="middle"
                dominant-baseline="central"
                class="af-center-sub"
              >
                {{ radialScene.coreSub }}
              </text>
            </g>
          </g>
        </template>

        <!-- 树形：经典从左向右分支 + 矿物色区分（保持原样） -->
        <template v-else>
          <g class="edges" :class="{ dimmed: hasFocus }">
            <path
              v-for="n in placed.filter((x) => x.parent)"
              :key="`e${n.id}`"
              :d="edgePath(n)"
              :style="{ '--edge-color': n.color }"
              :class="{ hot: focusIds.has(n.id), [`to-${n.kind}`]: true }"
            />
          </g>

          <g
            v-for="n in placed"
            :key="n.id"
            class="node"
            :style="{ '--node-color': n.color }"
            :class="[
              `k-${n.kind}`,
              {
                on: n.id === selectedId,
                path: focusIds.has(n.id),
                dim: hasFocus && !focusIds.has(n.id),
                empty: n.kind === 'point' && !n.pages.length,
              },
            ]"
            @pointerenter="hoveredId = n.id"
            @pointerleave="hoveredId === n.id && (hoveredId = '')"
            @click.stop="pick(n)"
          >
            <title>{{ [n.full, n.pages.length ? `第${pageRanges(n.pages)}页` : (n.kind === 'point' ? '无对应页' : ''), n.brief].filter(Boolean).join('\n') }}</title>
            <circle class="node-hit" fill="transparent" :cx="n.x" :cy="n.y" :r="Math.max(14, R[n.kind] + 8)" />
            <rect class="node-hit-pill" fill="transparent" v-bind="treeLabelHitAttrs(n)" rx="6" />
            <circle v-if="n.id === selectedId" class="halo" :cx="n.x" :cy="n.y" :r="R[n.kind] + 7" />
            <circle class="dot" :cx="n.x" :cy="n.y" :r="R[n.kind]" />
            <text
              v-bind="{ x: labelAttrs(n).x, y: labelAttrs(n).y, transform: labelAttrs(n).transform || undefined }"
              :text-anchor="labelAttrs(n).anchor"
            >
              {{ n.label }}
            </text>
          </g>
        </template>
      </svg>
      <EmptyState v-else icon="network" title="暂无知识图谱" />

      <div v-if="root" class="canvas-legend" aria-hidden="true">
        <template v-if="view === 'radial' && radialScene">
          <template v-if="!radialScene.isExpandAll">
            <span v-if="radialScene.scopeMode === 'course'" class="leg-item"><i class="leg-dot leg-chapter" />章</span>
            <span class="leg-item"><i class="leg-dot leg-section" />节</span>
            <span class="leg-item"><i class="leg-dot leg-point" />知识点</span>
            <span class="leg-item leg-hint">
              {{
                radialScene.maxVisibleRing <= 1
                  ? '点击节点逐层展开外环，或切「全部展开」'
                  : `已展开至第 ${radialScene.maxVisibleRing} 层 · 点其余分支切换，点空白收起`
              }}
            </span>
          </template>
          <template v-else-if="radialScene.scopeMode === 'course'">
            <span class="leg-item"><i class="leg-dot leg-chapter" />章</span>
            <span class="leg-item"><i class="leg-dot leg-section" />节</span>
            <span class="leg-item"><i class="leg-dot leg-point" />知识点</span>
            <span class="leg-item"><i class="leg-dot leg-empty" />未标页</span>
            <span class="leg-item leg-hint">悬停或点击聚焦分支 · 双击章进入单章</span>
          </template>
          <template v-else>
            <span class="leg-item"><i class="leg-dot leg-section" />节</span>
            <span class="leg-item"><i class="leg-dot leg-point" />知识点</span>
            <span class="leg-item"><i class="leg-dot leg-empty" />未标页</span>
            <span v-if="chapters.length > 1" class="leg-item leg-hint">点击圆心返回全景</span>
          </template>
        </template>
        <template v-else>
          <span class="leg-item"><i class="leg-dot leg-chapter" />课程 / 章</span>
          <span class="leg-item"><i class="leg-dot leg-section" />节</span>
          <span class="leg-item"><i class="leg-dot leg-point" />知识点</span>
          <span class="leg-item"><i class="leg-dot leg-empty" />未标页</span>
        </template>
        <span v-if="selectedId" class="leg-item"><i class="leg-dot leg-selected" />当前选中</span>
      </div>

      <div v-if="root" class="zoom-ctl" role="group" aria-label="视图缩放">
        <button
          v-if="view === 'radial' && (radialMode === 'all' || radialPath.length > 0)"
          type="button"
          class="zoom-back-btn"
          title="收回到仅展示第一层同心圆"
          @click="collapseProgressiveToRoot"
        >
          收起至一层
        </button>
        <button
          v-if="view === 'radial' && scope !== ALL && chapters.length > 1"
          type="button"
          class="zoom-back-btn"
          title="返回全课程全景"
          @click="returnToAllScope"
        >
          返回全景
        </button>
        <button type="button" class="zoom-btn" title="放大" @click="zoomBy(0.82)"><AppIcon name="plus" :size="13" /></button>
        <button type="button" class="zoom-btn" title="缩小" @click="zoomBy(1.22)"><span class="minus-bar" aria-hidden="true" /></button>
        <button type="button" class="zoom-btn" title="适应窗口" @click="fit(true)"><AppIcon name="maximize" :size="13" /></button>
      </div>
    </div>

    <aside v-if="panelOpen" class="panel" data-scroll-key="graph-panel">
      <!-- 选中的知识点 -->
      <template v-if="selected && selected.kind === 'point'">
        <div class="p-card p-head">
          <div class="p-meta">
            <span class="chip chip--accent">{{ KIND_LABEL[selected.kind] }}</span>
            <span v-if="breadcrumb(selected)" class="p-crumb">{{ breadcrumb(selected) }}</span>
          </div>
          <h3>{{ selected.full }}</h3>
          <p v-if="selected.brief" class="p-brief">{{ selected.brief }}</p>
          <div class="p-pages">
            <template v-if="selected.pages.length">
              <button
                v-for="p in selected.pages"
                :key="p"
                type="button"
                class="page-chip num"
                :class="{ on: p === previewPage }"
                @click="previewPage = p"
              >
                <AppIcon name="file" :size="11" />
                第 {{ p }} 页
              </button>
            </template>
            <span v-else class="muted">无对应页</span>
          </div>
          <div class="p-ai-bar">
            <el-button size="small" plain @click="askNodeWithAi(selected, 'ask')">
              <AppIcon name="messages" :size="12" /> 去自由提问
            </el-button>
            <el-button size="small" type="primary" plain @click="openAiEditNode(selected)">
              <AppIcon name="network" :size="12" /> AI 修改 / 拓展节点
            </el-button>
          </div>
        </div>
        <div v-if="matchedKv" class="p-card p-block p-video-card">
          <div class="p-block-head kv-head">
            <h4>知识点微课视频</h4>
            <span class="chip chip--ok num">{{ formatDuration(matchedKv.seconds) }}</span>
            <span v-if="matchedKv.sizeMb > 0" class="chip chip--outline num">{{ matchedKv.sizeMb.toFixed(1) }} MB</span>
            <a
              class="kv-dl"
              :href="api.knowledgeVideoDownloadUrl(selected.chapterId, matchedKv.videoUrl, `${selected.chapterId}-${matchedKv.title}.mp4`)"
              :download="`${selected.chapterId}-${matchedKv.title}.mp4`"
              :title="`下载微课视频：${matchedKv.title}（${matchedKv.sizeMb.toFixed(1)} MB）`"
            >
              <AppIcon name="download" :size="12" /> 下载 MP4
            </a>
          </div>
          <video :key="matchedKv.videoUrl" class="kv-video" controls preload="metadata" :src="fileUrl(matchedKv.videoUrl)" />
          <div v-if="matchedKv.points && matchedKv.points.length > 1" class="kv-merged">
            <span class="kv-merged-lbl num">
              本段微课由 {{ matchedKv.points.length }} 个短知识点合并（共 {{ formatDuration(matchedKv.seconds) }}）：
            </span>
            <div class="kv-merged-chips">
              <span
                v-for="pt in matchedKv.points"
                :key="pt"
                class="chip"
                :class="pt === selected.name || pt === selected.full ? 'chip--accent' : 'chip--outline'"
                :title="pt"
              >
                {{ pt }}
              </span>
            </div>
          </div>
        </div>
        <div v-if="selected.pages.length && previewPage" class="p-preview">
          <PagePreview
            :chapter-id="selected.chapterId"
            :page="previewPage"
            :pages="selected.pages"
            :highlight="selected.full"
            @update:page="previewPage = $event"
          />
        </div>
        <div class="p-card p-block">
          <div class="p-block-head">
            <h4>相关习题</h4>
            <span class="count-pill num">{{ related.length }}</span>
          </div>
          <ul v-if="related.length" class="qs">
            <li v-for="q in related" :key="q.id" class="q-entry" :class="{ open: expandedQid === q.id }">
              <button
                type="button"
                class="q-head"
                @click="expandedQid = expandedQid === q.id ? '' : q.id"
              >
                <span class="chip chip--outline">{{ TYPE[q.type] ?? q.type }}</span>
                <span class="q-stem" :title="q.question">{{ q.question }}</span>
                <AppIcon :name="expandedQid === q.id ? 'chevron-up' : 'chevron-down'" :size="13" class="q-chev" />
              </button>
              <div v-if="expandedQid === q.id" class="q-detail">
                <p class="qd-stem">{{ q.question }}</p>
                <ul v-if="q.options && Object.keys(q.options).length" class="qd-opts">
                  <li v-for="(optText, key) in q.options" :key="key" :class="{ right: isCorrectOption(q, String(key)) }">
                    <b class="qd-key">{{ String(key).toUpperCase() }}</b>
                    <span class="qd-opt-text">{{ optText }}</span>
                    <AppIcon v-if="isCorrectOption(q, String(key))" name="check" :size="12" class="qd-check" />
                  </li>
                </ul>
                <div class="qd-callout">
                  <div class="qd-meta">
                    <span class="qd-tag">标准答案</span>
                    <span class="qd-ans">{{ formatAnswer(q) }}</span>
                  </div>
                  <div v-if="q.explanation" class="qd-meta">
                    <span class="qd-tag">解析</span>
                    <span class="qd-exp">{{ q.explanation }}</span>
                  </div>
                </div>
                <div class="qd-foot">
                  <el-button size="small" type="primary" plain @click="locateExercise(selected.chapterId, q.id)">
                    在习题中定位
                  </el-button>
                </div>
              </div>
            </li>
          </ul>
          <p v-else class="muted">暂无</p>
        </div>
      </template>

      <!-- 选中的节或章 -->
      <template v-else-if="selected">
        <div class="p-card p-head">
          <div class="p-meta">
            <span class="chip chip--accent">{{ KIND_LABEL[selected.kind] }}</span>
            <span v-if="breadcrumb(selected)" class="p-crumb">{{ breadcrumb(selected) }}</span>
          </div>
          <h3>{{ selected.full }}</h3>
          <p class="p-brief num">{{ selected.pages.length ? `第 ${pageRanges(selected.pages)} 页` : '暂无对应页码' }}</p>
        </div>
        <div class="p-card p-block">
          <div class="p-block-head">
            <h4>{{ selected.kind === 'course' ? '章' : selected.kind === 'chapter' ? '节' : '知识点' }}</h4>
            <span class="count-pill num">{{ selected.children.length }}</span>
          </div>
          <div v-if="selected.children.length" class="chips">
            <button v-for="c in selected.children" :key="c.id" type="button" class="node-chip" @click="pickFromPanel(c)">
              {{ c.label }}
            </button>
          </div>
          <p v-else class="muted">{{ selected.kind === 'course' ? '暂无章节' : selected.kind === 'chapter' ? '本章暂未划分小节' : '本节暂未划分知识点' }}</p>
          <div v-if="selected.kind === 'chapter' || selected.kind === 'section'" class="p-actions">
            <template v-if="selected.kind === 'section'">
              <el-button
                v-if="knowledge[selected.chapterId]"
                size="small"
                type="primary"
                plain
                class="p-act-accent"
                @click="openAiEditNode(selected)"
              >
                <AppIcon name="wand" :size="12" /> AI 修改 / 拓展本节
              </el-button>
              <el-button
                v-if="knowledge[selected.chapterId]"
                size="small"
                @click="editOpen = true"
              >
                <AppIcon name="pencil" :size="12" /> 编辑知识点
              </el-button>
              <el-button
                size="small"
                plain
                :loading="live.knowledgeGenerating.includes(selected.chapterId)"
                title="将按整章重新提取全部小节与知识点；若只需改本节请使用「AI 修改 / 拓展本节」"
                @click="generate(selected.chapterId)"
              >
                <AppIcon name="sparkles" :size="13" />
                重抽整章知识点<em class="paid">计费</em>
              </el-button>
            </template>
            <template v-else>
              <el-button
                size="small"
                type="primary"
                plain
                :loading="live.knowledgeGenerating.includes(selected.chapterId)"
                @click="generate(selected.chapterId)"
              >
                <AppIcon name="sparkles" :size="13" />
                {{ pointCount(knowledge[selected.chapterId]) ? '重新生成知识点' : '生成知识点' }}<em class="paid">计费</em>
              </el-button>
              <el-button
                v-if="knowledge[selected.chapterId]"
                size="small"
                @click="editOpen = true"
              >
                <AppIcon name="pencil" :size="12" /> 编辑知识点
              </el-button>
              <el-button
                v-if="scope === ALL"
                size="small"
                plain
                @click="drillRadialChapter(selected)"
              >
                <AppIcon name="maximize" :size="12" /> 进入本章
              </el-button>
              <el-button
                size="small"
                plain
                @click="askNodeWithAi(selected, 'ask')"
              >
                <AppIcon name="sparkles" :size="12" /> @ 问 AI
              </el-button>
            </template>
          </div>
        </div>
      </template>

      <!-- 没选：各章的知识点情况 -->
      <template v-else>
        <div class="p-card p-head">
          <div class="p-meta">
            <span class="chip chip--outline">课程总览</span>
          </div>
          <h3>{{ courseTitle }}</h3>
          <div class="p-stats">
            <div class="p-stat">
              <strong class="num">{{ chapters.length }}</strong>
              <span>章</span>
            </div>
            <div class="p-stat">
              <strong class="num">{{ totals.sections }}</strong>
              <span>节</span>
            </div>
            <div class="p-stat">
              <strong class="num">{{ totals.points }}</strong>
              <span>知识点</span>
            </div>
          </div>
        </div>
        <div class="p-card p-block">
          <div class="p-block-head">
            <h4>章节分布</h4>
            <span class="count-pill num">{{ chapters.length }}</span>
            <span class="spacer" />
            <el-button
              v-if="missingKnowledgeChapters.length >= 2"
              size="small"
              type="primary"
              :loading="batchGeneratingKp"
              @click="generateAllMissingKnowledge"
            >
              <AppIcon name="sparkles" :size="12" /> 一键抽全课（{{ missingKnowledgeChapters.length }} 章）<em class="paid">计费</em>
            </el-button>
          </div>
          <ul class="ch-list">
            <li v-for="c in chapters" :key="c.id" class="ch-item">
              <button type="button" class="ch-name" :title="c.summary?.title || c.id" @click="scope = c.id">{{ cleanChapterTitle(c.summary?.title ?? c.id) }}</button>
              <span v-if="pointCount(knowledge[c.id])" class="chip num">{{ pointCount(knowledge[c.id]) }} 个知识点</span>
              <el-button
                v-else
                size="small"
                type="primary"
                plain
                :loading="live.knowledgeGenerating.includes(c.id)"
                @click="generate(c.id)"
              >
                生成知识点<em class="paid">计费</em>
              </el-button>
            </li>
          </ul>
        </div>
      </template>
    </aside>

    <KnowledgeDialog
      v-if="editChapterId && knowledge[editChapterId]"
      v-model="editOpen"
      :chapter-id="editChapterId"
      :knowledge="knowledge[editChapterId]"
    />

    <!-- AI 修改 / 拆分 / 拓展知识图谱节点弹窗 -->
    <el-dialog
      v-model="aiEditOpen"
      :title="aiEditTarget?.nodeKind === 'section' ? 'AI 修改 / 拓展小节知识点' : 'AI 修改 / 拆分 / 拓展知识节点'"
      width="620px"
      append-to-body
      destroy-on-close
    >
      <div v-if="aiEditTarget" class="ai-node-dlg">
        <div class="and-target">
          <span class="chip chip--accent">{{ aiEditTarget.nodeKind === 'section' ? '节' : '知识点' }}</span>
          <strong>{{ aiEditTarget.label }}</strong>
          <span v-if="aiEditTarget.pages.length" class="muted num">第 {{ pageRanges(aiEditTarget.pages) }} 页</span>
        </div>

        <div class="and-chips">
          <button
            v-for="chip in aiEditTarget.nodeKind === 'section' ? SECTION_AI_CHIPS : POINT_AI_CHIPS"
            :key="chip.label"
            type="button"
            class="and-chip"
            :disabled="aiEditLoading"
            @click="generateAiNodePreview(chip.prompt)"
          >
            {{ chip.label }}
          </button>
        </div>

        <el-input
          v-model="aiEditInstruction"
          type="textarea"
          :rows="3"
          maxlength="1200"
          show-word-limit
          :disabled="aiEditLoading"
          placeholder="输入你的修改、拆分或拓展要求（例如：拆分成 3 个子知识点并区分原理与工程应用；或补充 2 个面向研究生的前沿延伸节点）"
        />

        <div class="and-gen-row">
          <span class="muted">先预览修改前后对比，确认后再写回知识图谱</span>
          <el-button type="primary" :loading="aiEditLoading" @click="generateAiNodePreview()">
            <AppIcon name="sparkles" :size="13" /> AI 生成修改预览
          </el-button>
        </div>

        <div v-if="aiEditPreview" class="and-preview">
          <div class="and-prev-head">
            <span class="chip chip--ok">{{ ACTION_BADGE[aiEditPreview.action] ?? '修改预览' }}</span>
            <span class="and-summary">{{ aiEditPreview.summary }}</span>
          </div>

          <div class="and-diff-grid">
            <div class="and-col">
              <div class="and-col-lbl">修改前（{{ aiEditPreview.beforePoints.length }} 项）</div>
              <ul class="and-list">
                <li v-for="(pt, idx) in aiEditPreview.beforePoints" :key="`b-${idx}`" class="and-item before">
                  <div class="and-item-head">
                    <strong>{{ pt.title }}</strong>
                    <span v-if="pt.pages.length" class="num muted">P{{ pageRanges(pt.pages) }}</span>
                  </div>
                  <p v-if="pt.brief" class="muted">{{ pt.brief }}</p>
                </li>
                <li v-if="!aiEditPreview.beforePoints.length" class="muted">（原为空）</li>
              </ul>
            </div>

            <div class="and-col">
              <div class="and-col-lbl accent">修改后预览（{{ aiEditPreview.afterPoints.length }} 项）</div>
              <ul class="and-list">
                <li v-for="(pt, idx) in aiEditPreview.afterPoints" :key="`a-${idx}`" class="and-item after">
                  <div class="and-item-head">
                    <strong>{{ pt.title }}</strong>
                    <span v-if="pt.pages.length" class="num muted">P{{ pageRanges(pt.pages) }}</span>
                    <span v-else class="muted">拓展空节点</span>
                  </div>
                  <div v-if="pt.tags?.length || pt.classify" class="and-tags">
                    <span v-if="pt.classify" class="chip chip--outline">{{ pt.classify }}</span>
                    <span v-for="t in pt.tags" :key="t" class="chip chip--accent">{{ t }}</span>
                  </div>
                  <p v-if="pt.brief">{{ pt.brief }}</p>
                  <p v-if="pt.goal" class="and-goal muted">目标：{{ pt.goal }}</p>
                </li>
              </ul>
            </div>
          </div>
        </div>
      </div>

      <template #footer>
        <el-button @click="aiEditOpen = false">取消</el-button>
        <el-button
          type="primary"
          :disabled="!aiEditPreview"
          :loading="aiEditSaving"
          @click="confirmSaveAiNode"
        >
          <AppIcon name="check" :size="13" /> 确认写回知识图谱
        </el-button>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
.graph {
  display: grid;
  grid-template-columns: minmax(0, 1fr) clamp(310px, 31%, 376px);
  height: 100%;
  min-height: 0;
}

.graph.panel-off {
  grid-template-columns: minmax(0, 1fr);
}

.graph.panel-off .canvas {
  border-right: 0;
}

.canvas {
  position: relative;
  display: flex;
  flex-direction: column;
  min-width: 0;
  min-height: 0;
  overflow: hidden;
  border-right: 1px solid var(--border);
  background: var(--bg-app);
}

.toolbar {
  flex: 0 0 auto;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 8px 12px;
  padding: 9px var(--sp-4);
  border-bottom: 1px solid var(--border);
  background: var(--bg-surface);
}

.toolbar-primary {
  display: inline-flex;
  align-items: center;
  flex-wrap: nowrap;
  gap: 10px;
  flex: 0 0 auto;
  max-width: 100%;
}

.scope-select {
  flex: 0 0 176px;
  width: 176px;
}

.toolbar-ops {
  display: inline-flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  max-width: 100%;
  margin-left: auto;
}

.toolbar-ops .el-button + .el-button {
  margin-left: 0;
}

.seg {
  display: inline-flex;
  align-items: center;
  gap: 2px;
  height: 24px;
  padding: 2px;
  border: 0;
  border-radius: var(--r-pill);
  background: var(--bg-subtle);
}

.seg button {
  display: inline-flex;
  align-items: center;
  height: 20px;
  padding: 0 10px;
  border: 0;
  border-radius: var(--r-pill);
  background: transparent;
  color: var(--text-2);
  font-size: var(--fs-xs);
  font-weight: 500;
  line-height: 1;
  cursor: pointer;
  white-space: nowrap;
  transition: background-color var(--dur-fast), color var(--dur-fast), box-shadow var(--dur-fast);
}

.seg button:hover {
  color: var(--text-1);
}

.seg button.on {
  background: var(--bg-surface);
  color: var(--text-1);
  font-weight: 600;
  box-shadow: 0 1px 2px rgba(17, 24, 21, 0.08);
}

.zoom-ctl {
  position: absolute;
  right: 14px;
  bottom: 14px;
  z-index: 4;
  display: inline-flex;
  align-items: center;
  gap: 2px;
  padding: 3px;
  border: 1px solid var(--border);
  border-radius: var(--r-pill);
  background: color-mix(in srgb, var(--bg-surface) 86%, transparent);
  backdrop-filter: blur(10px);
  box-shadow: var(--shadow-2);
}

.zoom-btn {
  width: 28px;
  height: 28px;
  display: grid;
  place-items: center;
  padding: 0;
  border: 0;
  border-radius: var(--r-pill);
  background: transparent;
  color: var(--text-2);
  cursor: pointer;
  transition: background-color var(--dur-fast), color var(--dur-fast);
}

.zoom-btn:hover {
  background: var(--bg-subtle);
  color: var(--accent);
}

.zoom-back-btn {
  height: 28px;
  padding: 0 10px;
  margin-right: 2px;
  border: 0;
  border-radius: var(--r-pill);
  background: var(--btn-bg);
  color: var(--text-1);
  font-family: inherit;
  font-size: var(--fs-xs);
  font-weight: 600;
  cursor: pointer;
  white-space: nowrap;
  transition: background-color var(--dur-fast), color var(--dur-fast);
}

.zoom-back-btn:hover {
  background: var(--btn-hover-bg);
  color: var(--accent);
}

.minus-bar {
  display: block;
  width: 10px;
  height: 1.6px;
  border-radius: 1px;
  background: currentColor;
}

.radial-crumbs {
  position: absolute;
  top: 56px;
  left: 14px;
  z-index: 4;
  display: inline-flex;
  align-items: center;
  gap: 2px;
  max-width: calc(100% - 28px);
  overflow-x: auto;
  scrollbar-width: none;
  padding: 3px 6px;
  border: 1px solid var(--border);
  border-radius: var(--r-pill);
  background: color-mix(in srgb, var(--bg-surface) 88%, transparent);
  backdrop-filter: blur(10px);
  box-shadow: var(--shadow-2);
}

.radial-crumbs::-webkit-scrollbar {
  display: none;
}

.rc-btn {
  border: 0;
  background: transparent;
  color: var(--text-2);
  font-family: inherit;
  font-size: var(--fs-xs);
  font-weight: 500;
  padding: 3px 9px;
  border-radius: var(--r-pill);
  cursor: pointer;
  white-space: nowrap;
  transition: background-color var(--dur-fast), color var(--dur-fast);
}

.rc-btn:hover {
  background: var(--bg-subtle);
  color: var(--text-1);
}

.rc-btn.current {
  background: var(--accent-weak);
  color: var(--accent);
  font-weight: 600;
}

.rc-sep {
  color: var(--text-3);
  font-size: 12px;
  opacity: 0.7;
  user-select: none;
}

.svg {
  flex: 1;
  min-height: 0;
  width: 100%;
  background-color: var(--bg-app);
  background-image: radial-gradient(circle, color-mix(in srgb, var(--border-strong) 58%, transparent) 1px, transparent 1px);
  background-size: 22px 22px;
  cursor: grab;
  user-select: none;
  touch-action: none;
}

.svg.view-radial {
  --af-halo: #f6f7f9;
  --af-node-surface: #ffffff;
  --af-ring-guide: rgba(15, 23, 42, 0.085);
  --af-ring-guide-active: rgba(12, 116, 131, 0.24);
  background-color: var(--af-halo);
  background-image:
    radial-gradient(circle at 50% 50%, rgba(12, 116, 131, 0.055) 0%, transparent 52%),
    radial-gradient(rgba(15, 23, 42, 0.048) 1px, transparent 1px);
  background-size: 100% 100%, 24px 24px;
}

.svg.view-radial.is-dark {
  --af-halo: #0b0f17;
  --af-node-surface: #141a24;
  --af-ring-guide: rgba(255, 255, 255, 0.09);
  --af-ring-guide-active: rgba(94, 234, 212, 0.28);
  background-color: var(--af-halo);
  background-image:
    radial-gradient(circle at 50% 50%, rgba(56, 189, 248, 0.095) 0%, rgba(15, 118, 110, 0.045) 32%, transparent 56%),
    radial-gradient(rgba(148, 163, 184, 0.045) 1px, transparent 1px);
  background-size: 100% 100%, 24px 24px;
}

.svg.grabbing {
  cursor: grabbing;
}

.canvas-legend {
  position: absolute;
  left: 14px;
  bottom: 14px;
  z-index: 4;
  max-width: calc(100% - 136px);
  display: inline-flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px 12px;
  padding: 6px 12px;
  border: 1px solid var(--border);
  border-radius: var(--r-pill);
  background: color-mix(in srgb, var(--bg-surface) 86%, transparent);
  backdrop-filter: blur(10px);
  box-shadow: var(--shadow-2);
  color: var(--text-2);
  font-size: var(--fs-xs);
  pointer-events: none;
}

.leg-item {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  white-space: nowrap;
}

.leg-hint {
  color: var(--text-3);
}

.leg-dot {
  width: 9px;
  height: 9px;
  border-radius: 50%;
  display: inline-block;
}

.leg-chapter {
  background: var(--accent);
}

.leg-section {
  background: var(--bg-surface);
  border: 2px solid var(--accent);
}

.leg-point {
  background: color-mix(in srgb, var(--accent) 34%, var(--bg-surface));
  border: 1.5px solid var(--accent);
}

.leg-empty {
  background: var(--bg-app);
  border: 1.5px dashed var(--text-3);
}

.leg-selected {
  background: var(--warn-fill);
}

/* 环形：逐层星环 & 全部展开 */
@keyframes afRingAppear {
  from {
    opacity: 0;
    transform: scale(0.95);
  }
  to {
    opacity: 1;
    transform: scale(1);
  }
}

@keyframes afNodeFadeIn {
  from {
    opacity: 0;
  }
  to {
    opacity: 1;
  }
}

.af-nebula {
  opacity: 0.055;
  transition: opacity 220ms ease;
  pointer-events: none;
}

.svg.view-radial.is-dark .af-nebula {
  opacity: 0.11;
}

.af-nebula.soft {
  opacity: 0.032;
}

.svg.view-radial.is-dark .af-nebula.soft {
  opacity: 0.068;
}

.af-nebula.dimmed {
  opacity: 0.012 !important;
}

.af-nebula.active {
  opacity: 0.085 !important;
}

.svg.view-radial.is-dark .af-nebula.active {
  opacity: 0.145 !important;
}

.af-orbit {
  fill: none;
  stroke: var(--af-ring-guide);
  stroke-width: 0.95;
  pointer-events: none;
  transition: stroke 220ms ease, opacity 220ms ease;
}

.af-orbit.outer-fresh {
  stroke: var(--af-ring-guide-active);
  stroke-dasharray: 4 4;
  animation: afRingAppear 260ms ease-out;
}

.af-orbit.inner-dimmed {
  opacity: 0.65;
}

.af-orbit.all-r1 {
  stroke-dasharray: 2 5;
}

.af-constellation {
  fill: none;
  stroke-dasharray: 2.5 3.5;
  opacity: 0.26;
  transition: opacity 170ms ease;
  pointer-events: none;
}

.svg.view-radial.is-dark .af-constellation {
  opacity: 0.36;
}

.af-constellation.dimmed {
  opacity: 0.08;
}

.af-edge {
  fill: none;
  stroke-linecap: round;
  transition: opacity 200ms ease, stroke-width 170ms ease;
}

.af-edge.dimmed {
  opacity: 0.15;
}

.af-edge.fresh {
  animation: afNodeFadeIn 240ms ease-out;
}

.af-node {
  cursor: pointer;
  transition: opacity 200ms ease;
}

.af-hit {
  fill: transparent;
  pointer-events: all;
}

.af-hit-pill {
  fill: transparent;
  pointer-events: all;
  transition: fill 150ms ease;
}

.af-node.hovered .af-hit-pill {
  fill: color-mix(in srgb, var(--accent) 8%, transparent);
}

.af-node.selected .af-hit-pill {
  fill: color-mix(in srgb, var(--warn-fill) 10%, transparent);
}

.af-node.dimmed {
  opacity: 0.25;
}

.svg.view-radial.is-dark .af-node.dimmed {
  opacity: 0.30;
}

.af-node.dimmed.hovered {
  opacity: 0.72;
}

.af-node.fresh {
  animation: afNodeFadeIn 240ms ease-out;
}

.af-sel-halo {
  fill: var(--warn-weak);
  stroke: var(--warn-fill);
  stroke-width: 1.45;
  stroke-opacity: 0.85;
  pointer-events: none;
}

.af-label {
  dominant-baseline: central;
}

.af-r1-label {
  font-size: 13px;
  font-weight: 680;
  fill: var(--text-1);
  paint-order: stroke;
  stroke: var(--af-halo);
  stroke-width: 5px;
  stroke-linejoin: round;
  stroke-linecap: round;
}

.af-r2-branch-label {
  font-size: 12.5px;
  font-weight: 560;
  fill: var(--text-1);
  paint-order: stroke;
  stroke: var(--af-halo);
  stroke-width: 4.5px;
  stroke-linejoin: round;
  stroke-linecap: round;
  transition: fill 150ms ease, font-weight 150ms ease;
}

.af-r2-label {
  font-size: 12px;
  font-weight: 500;
  fill: var(--text-1);
  paint-order: stroke;
  stroke: var(--af-halo);
  stroke-width: 4px;
  stroke-linejoin: round;
  stroke-linecap: round;
  transition: fill 150ms ease, font-weight 150ms ease;
}

.af-r2-meta {
  font-size: 11px;
  font-weight: 500;
  fill: var(--text-3);
  stroke: var(--af-halo);
  stroke-width: 3px;
  paint-order: stroke;
  font-variant-numeric: tabular-nums;
}

.af-r2-radial-label {
  font-size: 11.5px;
  font-weight: 600;
  fill: var(--text-1);
  paint-order: stroke;
  stroke: var(--af-halo);
  stroke-width: 4px;
  stroke-linejoin: round;
  stroke-linecap: round;
  transition: fill 150ms ease, font-weight 150ms ease;
}

.af-r3-label {
  font-size: 11.5px;
  font-weight: 500;
  fill: var(--text-1);
  paint-order: stroke;
  stroke: var(--af-halo);
  stroke-width: 3.5px;
  stroke-linejoin: round;
  stroke-linecap: round;
  transition: fill 150ms ease, font-weight 150ms ease;
}

.af-node.hovered .af-r1-label,
.af-node.hovered .af-lbl-main,
.af-node.hovered .af-r2-radial-label,
.af-node.hovered .af-r3-label {
  font-weight: 680;
}

.af-node.selected .af-r1-label,
.af-node.selected .af-lbl-main,
.af-node.selected .af-r2-radial-label,
.af-node.selected .af-r3-label {
  fill: var(--warn);
  font-weight: 700;
}

.af-center {
  cursor: pointer;
}

.af-center-compass {
  fill: none;
  stroke: var(--accent);
  stroke-width: 1.2;
  opacity: 0.34;
  pointer-events: none;
}

.af-center-disc {
  fill: var(--bg-surface);
  stroke: var(--border-strong);
  stroke-width: 1.4;
}

.af-center-inner {
  fill: none;
  stroke: var(--accent);
  stroke-width: 1.1;
  opacity: 0.32;
  pointer-events: none;
}

.af-center-title {
  fill: var(--text-1);
  font-size: 13px;
  font-weight: 700;
}

.af-center-sub {
  fill: var(--text-3);
  font-size: 10.5px;
  font-weight: 550;
  font-variant-numeric: tabular-nums;
}

.edges path {
  fill: none;
  stroke: var(--edge-color, var(--border-strong));
  stroke-opacity: 0.44;
  stroke-width: 1.35;
  stroke-linecap: round;
  transition: stroke var(--dur-fast), stroke-width var(--dur-fast), stroke-opacity var(--dur-fast), opacity var(--dur-fast);
}

.edges.dimmed path:not(.hot) {
  opacity: 0.18;
}

.edges path.to-chapter {
  stroke-width: 2.6;
  stroke-opacity: 0.72;
}

.edges path.to-section {
  stroke-width: 1.95;
  stroke-opacity: 0.64;
}

.edges path.hot {
  stroke: var(--edge-color, var(--accent));
  stroke-opacity: 1;
  stroke-width: 2.55;
}

.node {
  cursor: pointer;
  transition: opacity var(--dur-fast);
}

.node-hit {
  fill: transparent;
  pointer-events: all;
}

.node-hit-pill {
  fill: transparent;
  pointer-events: all;
  transition: fill var(--dur-fast);
}

.node:hover .node-hit-pill {
  fill: color-mix(in srgb, var(--accent) 8%, transparent);
}

.node.on .node-hit-pill {
  fill: color-mix(in srgb, var(--warn-fill) 10%, transparent);
}

.node.dim {
  opacity: 0.34;
}

.node .dot {
  stroke-width: 1.6;
  transition: stroke var(--dur-fast), stroke-width var(--dur-fast), filter var(--dur-fast), fill var(--dur-fast);
}

.node .halo {
  fill: var(--warn-weak);
  stroke: var(--warn-fill);
  stroke-width: 1.4;
  stroke-opacity: 0.78;
  pointer-events: none;
}

.view-tree .k-course .dot {
  fill: var(--accent-fill);
  stroke: var(--accent);
  stroke-width: 2;
}

.view-tree .k-chapter .dot {
  fill: var(--node-color, var(--accent));
  stroke: var(--bg-surface);
  stroke-width: 2;
}

.view-tree .k-section .dot {
  fill: var(--bg-surface);
  stroke: var(--node-color, var(--accent));
  stroke-width: 2;
}

.view-tree .k-point .dot {
  fill: color-mix(in srgb, var(--node-color, var(--accent)) 22%, var(--bg-surface));
  stroke: var(--node-color, var(--accent));
}

.view-tree .node.empty .dot {
  fill: var(--bg-app);
  stroke: var(--text-3);
  stroke-dasharray: 2.5 2;
}

.node:hover .dot {
  filter: drop-shadow(0 0 6px color-mix(in srgb, var(--node-color, var(--accent)) 55%, transparent));
}

.node.on .dot {
  fill: var(--warn-fill);
  stroke: var(--bg-surface);
  stroke-width: 2.4;
  filter: drop-shadow(0 0 8px color-mix(in srgb, var(--warn-fill) 48%, transparent));
}

.view-tree .node text {
  fill: var(--text-2);
  font-size: 13.5px;
  paint-order: stroke;
  stroke: var(--bg-app);
  stroke-width: 4px;
  stroke-linejoin: round;
  stroke-linecap: round;
  transition: fill var(--dur-fast);
}

.view-tree .k-course text {
  fill: var(--text-1);
  font-size: 18px;
  font-weight: 700;
}

.view-tree .k-chapter text {
  fill: var(--text-1);
  font-size: 16px;
  font-weight: 700;
}

.view-tree .k-section text {
  fill: var(--text-1);
  font-weight: 600;
}

.view-tree .node.empty text {
  fill: var(--text-3);
}

.view-tree .node.path:not(.on) text,
.view-tree .node:hover text {
  fill: var(--node-color, var(--accent));
  font-weight: 600;
}

.view-tree .node.on text {
  fill: var(--warn);
  font-weight: 700;
}

/* ------------------------------------------------------------ 右栏检查器 */

.panel {
  display: flex;
  flex-direction: column;
  gap: 12px;
  min-width: 0;
  min-height: 0;
  overflow: auto;
  padding: 14px;
  background: var(--bg-app);
}

.p-card {
  padding: 14px 16px;
  border: 1px solid var(--border);
  border-radius: var(--r-card);
  background: var(--bg-surface);
  box-shadow: var(--shadow-1);
}

.p-meta {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  margin-bottom: 6px;
}

.p-head h3 {
  margin: 0;
  color: var(--text-1);
  font-size: var(--fs-lg);
  line-height: 1.4;
  overflow-wrap: anywhere;
}

.p-crumb {
  color: var(--text-3);
  font-size: var(--fs-xs);
  overflow-wrap: anywhere;
}

.p-brief {
  margin: 8px 0 0;
  color: var(--text-2);
  font-size: var(--fs-sm);
  line-height: 1.65;
}

.p-stats {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 8px;
  margin-top: 12px;
}

.p-stat {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 2px;
  padding: 10px 12px;
  border: 1px solid var(--border);
  border-radius: var(--r-btn);
  background: var(--bg-app);
}

.p-stat strong {
  color: var(--text-1);
  font-size: var(--fs-lg);
  line-height: 1.2;
}

.p-stat span {
  color: var(--text-3);
  font-size: var(--fs-xs);
}

.p-pages {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: 10px;
  padding-top: 10px;
  border-top: 1px dashed var(--border);
}

.chips {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.page-chip,
.node-chip {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 3px 10px;
  border: 1px solid var(--border);
  border-radius: var(--r-pill);
  background: var(--bg-elevated);
  color: var(--text-2);
  font-size: var(--fs-xs);
  font-weight: 500;
  line-height: 18px;
  cursor: pointer;
  transition: border-color var(--dur-fast), background-color var(--dur-fast), color var(--dur-fast);
}

.page-chip:hover,
.node-chip:hover {
  border-color: var(--accent);
  background: var(--bg-surface);
  color: var(--accent);
}

.page-chip.on {
  border-color: var(--accent);
  background: var(--accent-weak);
  color: var(--accent);
  font-weight: 600;
}

.p-preview {
  flex: 0 0 auto;
  height: clamp(340px, 44vh, 440px);
  min-height: 0;
  display: flex;
  border-radius: var(--r-card);
  box-shadow: var(--shadow-1);
}

.p-preview > * {
  flex: 1;
  min-width: 0;
}

.p-block-head {
  display: flex;
  align-items: center;
  gap: 6px;
  margin-bottom: 10px;
}

.p-block-head h4 {
  margin: 0;
  color: var(--text-1);
  font-size: var(--fs-md);
}

.kv-head {
  flex-wrap: wrap;
}

.kv-dl {
  margin-left: auto;
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 2px 9px;
  border: 1px solid color-mix(in srgb, var(--accent) 30%, transparent);
  border-radius: var(--r-pill);
  background: var(--accent-weak);
  color: var(--accent);
  font-size: var(--fs-xs);
  font-weight: 600;
  white-space: nowrap;
  text-decoration: none;
  transition: background-color var(--dur-fast), border-color var(--dur-fast);
}

.kv-dl:hover {
  background: var(--accent-soft);
  border-color: var(--accent);
}

.kv-video {
  display: block;
  width: 100%;
  max-height: 220px;
  border-radius: var(--r-btn);
  background: #000;
}

.kv-merged {
  display: flex;
  flex-direction: column;
  gap: 6px;
  margin-top: 8px;
  padding-top: 8px;
  border-top: 1px dashed var(--border);
  font-size: var(--fs-xs);
}

.kv-merged-lbl {
  color: var(--text-2);
  font-weight: 500;
}

.kv-merged-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 5px;
}

.kv-merged-chips .chip {
  max-width: 100%;
  white-space: normal;
  line-height: 1.4;
}

.count-pill {
  padding: 1px 7px;
  border-radius: var(--r-pill);
  background: var(--bg-subtle);
  color: var(--text-2);
  font-size: var(--fs-xs);
  font-weight: 600;
  line-height: 18px;
}

.qs {
  display: flex;
  flex-direction: column;
  gap: 8px;
  margin: 0;
  padding: 0;
  list-style: none;
}

.q-entry {
  border: 1px solid var(--border);
  border-radius: var(--r-panel);
  background: var(--bg-elevated);
  overflow: hidden;
  transition: border-color var(--dur-fast), box-shadow var(--dur-fast);
}

.q-entry.open {
  border-color: var(--accent);
  box-shadow: var(--shadow-1);
}

.q-head {
  width: 100%;
  display: flex;
  align-items: flex-start;
  gap: 8px;
  padding: 9px 10px;
  border: 0;
  background: transparent;
  color: var(--text-2);
  font-size: var(--fs-sm);
  line-height: 1.5;
  text-align: left;
  cursor: pointer;
}

.q-head:hover {
  background: var(--bg-subtle);
  color: var(--text-1);
}

.q-stem {
  flex: 1;
  min-width: 0;
  display: -webkit-box;
  -webkit-box-orient: vertical;
  -webkit-line-clamp: 2;
  line-clamp: 2;
  overflow: hidden;
}

.q-chev {
  flex: 0 0 auto;
  margin-top: 3px;
  color: var(--text-3);
}

.q-detail {
  padding: 10px 12px 12px;
  border-top: 1px solid var(--border);
  background: var(--bg-surface);
  font-size: var(--fs-sm);
  color: var(--text-2);
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.qd-stem {
  margin: 0;
  color: var(--text-1);
  font-weight: 600;
  line-height: 1.6;
  overflow-wrap: anywhere;
}

.qd-opts {
  margin: 0;
  padding: 0;
  list-style: none;
  display: flex;
  flex-direction: column;
  gap: 5px;
}

.qd-opts li {
  display: flex;
  align-items: flex-start;
  gap: 7px;
  padding: 6px 8px;
  border: 1px solid var(--border);
  border-radius: var(--r-chip);
  background: var(--bg-elevated);
  color: var(--text-2);
  line-height: 1.5;
}

.qd-key {
  flex: 0 0 auto;
  width: 20px;
  height: 20px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  border: 1px solid var(--border);
  border-radius: var(--r-pill);
  background: var(--bg-surface);
  color: var(--text-2);
  font-size: 11px;
  font-weight: 700;
  margin-top: 1px;
}

.qd-opt-text {
  flex: 1;
  min-width: 0;
  overflow-wrap: anywhere;
}

.qd-check {
  flex: 0 0 auto;
  margin-top: 3px;
  color: var(--ok);
}

.qd-opts li.right {
  border-color: color-mix(in srgb, var(--ok) 36%, transparent);
  background: var(--ok-weak);
  color: var(--ok);
}

.qd-opts li.right .qd-key {
  border-color: color-mix(in srgb, var(--ok) 36%, transparent);
  background: color-mix(in srgb, var(--ok) 18%, transparent);
  color: var(--ok);
}

.qd-callout {
  display: flex;
  flex-direction: column;
  gap: 5px;
  padding: 9px 11px;
  border: 1px solid var(--border);
  border-radius: var(--r-btn);
  background: var(--bg-elevated);
}

.qd-meta {
  display: flex;
  align-items: flex-start;
  gap: 6px;
  line-height: 1.55;
}

.qd-tag {
  flex: 0 0 auto;
  padding: 1px 6px;
  border-radius: var(--r-xs);
  background: var(--accent-weak);
  color: var(--accent);
  font-size: 11px;
  font-weight: 700;
  line-height: 17px;
  margin-top: 1px;
}

.qd-ans {
  color: var(--ok);
  font-weight: 600;
}

.qd-exp {
  flex: 1;
  min-width: 0;
  overflow-wrap: anywhere;
}

.qd-foot {
  display: flex;
  justify-content: flex-end;
  margin-top: 2px;
}

.p-actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  margin-top: 14px;
  padding-top: 12px;
  border-top: 1px solid var(--border);
}

.p-actions :deep(.el-button + .el-button) {
  margin-left: 0;
}

.p-actions :deep(.el-button--primary.is-plain.p-act-accent) {
  background: var(--accent-weak);
  border-color: color-mix(in srgb, var(--accent) 42%, var(--border));
  color: var(--accent);
  font-weight: 600;
  box-shadow: none;
}

.p-actions :deep(.el-button--primary.is-plain.p-act-accent:hover),
.p-actions :deep(.el-button--primary.is-plain.p-act-accent:focus-visible) {
  background: var(--accent-soft);
  border-color: var(--accent);
  color: var(--accent);
}

.p-ai-bar {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: 8px;
  padding-top: 8px;
  border-top: 1px dashed var(--border);
}

.p-ai-bar :deep(.el-button + .el-button) {
  margin-left: 0;
}

.ch-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
  margin: 0;
  padding: 0;
  list-style: none;
}

.ch-item {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 9px 11px;
  border: 1px solid var(--border);
  border-radius: var(--r-btn);
  background: var(--bg-elevated);
  transition: border-color var(--dur-fast), background-color var(--dur-fast);
}

.ch-item:hover {
  border-color: var(--border-strong);
  background: var(--bg-subtle);
}

.ch-name {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  padding: 0;
  border: 0;
  background: transparent;
  color: var(--text-1);
  font-size: var(--fs-md);
  font-weight: 500;
  text-align: left;
  cursor: pointer;
}

.ch-name:hover {
  color: var(--accent);
}

.muted {
  color: var(--text-3);
  font-size: var(--fs-sm);
}

.paid {
  margin-left: 6px;
  padding: 0 5px;
  border-radius: var(--r-xs);
  background: color-mix(in srgb, var(--text-1) 8%, transparent);
  color: var(--text-2);
  font-size: 10px;
  font-weight: 500;
  font-style: normal;
  line-height: 15px;
}

:deep(.el-button:hover) .paid {
  background: color-mix(in srgb, var(--text-1) 12%, transparent);
  color: var(--text-1);
}

@media (max-width: 1100px) {
  .graph {
    grid-template-columns: minmax(0, 1fr);
    grid-template-rows: minmax(360px, 52vh) auto;
    height: auto;
    min-height: 100%;
    overflow-y: auto;
  }

  .canvas {
    border-right: 0;
    border-bottom: 1px solid var(--border);
  }

  .panel {
    overflow: visible;
  }
}

@media (max-width: 640px) {
  .canvas-legend {
    border-radius: var(--r-panel);
    padding: 5px 10px;
    gap: 4px 10px;
  }
}

/* AI 修改 / 拓展知识图谱节点弹窗 */
.ai-node-dlg {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.and-target {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  font-size: var(--fs-md);
}

.and-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.and-chip {
  padding: 3px 9px;
  border: 1px solid var(--border);
  border-radius: var(--r-pill);
  background: var(--bg-subtle);
  color: var(--text-2);
  font-size: 11.5px;
  cursor: pointer;
}

.and-chip:hover:not(:disabled) {
  border-color: var(--accent);
  color: var(--accent);
}

.and-gen-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.and-preview {
  margin-top: 4px;
  padding: 10px 12px;
  border: 1px solid var(--border);
  border-radius: var(--r-card);
  background: var(--bg-app);
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.and-prev-head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}

.and-summary {
  flex: 1;
  font-size: var(--fs-sm);
  font-weight: 500;
  color: var(--text-1);
}

.and-diff-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 10px;
}

.and-col {
  display: flex;
  flex-direction: column;
  gap: 6px;
  min-width: 0;
}

.and-col-lbl {
  font-size: 11.5px;
  font-weight: 600;
  color: var(--text-2);
}

.and-col-lbl.accent {
  color: var(--accent);
}

.and-list {
  margin: 0;
  padding: 0;
  list-style: none;
  display: flex;
  flex-direction: column;
  gap: 6px;
  max-height: 240px;
  overflow-y: auto;
}

.and-item {
  padding: 7px 9px;
  border-radius: var(--r-sm);
  border: 1px solid var(--border);
  background: var(--bg-surface);
  font-size: 12px;
  line-height: 1.5;
}

.and-item.before {
  opacity: 0.78;
  border-style: dashed;
}

.and-item.after {
  border-color: color-mix(in srgb, var(--accent) 45%, var(--border));
}

.and-item-head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 6px;
}

.and-tags {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
  margin: 4px 0;
}

.and-item p {
  margin: 3px 0 0;
}

.and-goal {
  font-size: 11px;
}
</style>
