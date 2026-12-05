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
import { ElMessage } from 'element-plus'

import AppIcon from '@/components/AppIcon.vue'
import EmptyState from '@/components/EmptyState.vue'
import { focusExercise } from '@/components/course/ExercisesPane.vue'
import KnowledgeDialog from '@/components/course/KnowledgeDialog.vue'
import PagePreview from '@/components/course/PagePreview.vue'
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

interface GNode {
  id: string
  kind: Kind
  label: string
  /** 环形中节标签适当收敛长度，完整名始终在 tooltip 和右栏显示 */
  shortLabel: string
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
  angle: number
  /** 环形坐标里用于画胶囊的尺寸信息 */
  pw: number
  ph: number
  rot: number
  flip: boolean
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
const panelOpen = ref(true)
let autoHiddenPanelByAi = false

function togglePanel() {
  autoHiddenPanelByAi = false
  panelOpen.value = !panelOpen.value
  requestAnimationFrame(fit)
}

watch(
  () => [assistant.open, assistant.isOverlay] as const,
  ([open, overlay]) => {
    const dockedOpen = open && !overlay
    if (dockedOpen && panelOpen.value && typeof window !== 'undefined' && window.innerWidth < 1520) {
      panelOpen.value = false
      autoHiddenPanelByAi = true
      requestAnimationFrame(fit)
    } else if (!dockedOpen && autoHiddenPanelByAi) {
      panelOpen.value = true
      autoHiddenPanelByAi = false
      requestAnimationFrame(fit)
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
    assistant.openWithMention(mention, {
      mode,
      ...(mode === 'exercise'
        ? {
            preset: 'graduate',
            prompt: '帮我生成一些跟这个知识点相关的更难的题目，主要是面向研究生的。',
          }
        : mode === 'rewrite'
          ? {
              target: 'script',
              prompt: '把这部分对应页面的口播讲稿改写得更详细直观一些，补充一个直观类比。',
            }
          : {}),
    })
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
      { mode },
    )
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

// 点选画布节点时，如果详情栏收起了，自动展开展示该节点信息
watch(
  () => selectedId.value,
  (id) => {
    if (id && !panelOpen.value) {
      autoHiddenPanelByAi = false
      panelOpen.value = true
      requestAnimationFrame(fit)
    }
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

function trimLabel(text: string, maxUnits: number): string {
  let units = 0
  let out = ''
  for (const ch of text) {
    units += isWideChar(ch) ? 1 : 0.6
    if (units > maxUnits) return `${out}…`
    out += ch
  }
  return text
}

function makeNode(partial: Partial<GNode> & Pick<GNode, 'id' | 'kind' | 'label' | 'chapterId'>): GNode {
  return {
    shortLabel: partial.label,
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
    angle: 0,
    pw: 80,
    ph: 24,
    rot: 0,
    flip: false,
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
      shortLabel: trimLabel(secLabel, 13),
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
          shortLabel: trimLabel(pLabel, 14),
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
    shortLabel: trimLabel(cleanTitle, 11),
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
      shortLabel: trimLabel(rootName, 12),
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
    top.shortLabel = trimLabel(top.label, 12)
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

function settleParents(n: GNode, key: 'angle' | 'y') {
  if (!n.children.length) return
  n.children.forEach((c) => settleParents(c, key))
  n[key] = (n.children[0][key] + n.children[n.children.length - 1][key]) / 2
}

/**
 * 位置直接写在节点上；模板只读 `placed`（它依赖布局），
 * 以前模板先渲染、布局等到「适应窗口」时才算，所有点都挤在原点。
 */
let measureCtx: CanvasRenderingContext2D | null | undefined
const fontReadyTick = ref(0)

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

function relaxHorizontalPills(items: GNode[]) {
  for (let iter = 0; iter < 18; iter++) {
    let moved = false
    for (let i = 0; i < items.length; i++) {
      for (let j = i + 1; j < items.length; j++) {
        const a = items[i]
        const b = items[j]
        const dx = b.x - a.x
        const dy = b.y - a.y
        const needX = (a.pw + b.pw) / 2 + 12
        const needY = (a.ph + b.ph) / 2 + 8
        const ax = Math.abs(dx)
        const ay = Math.abs(dy)
        if (ax < needX && ay < needY) {
          moved = true
          const ox = needX - ax
          const oy = needY - ay
          if (oy <= ox * 1.15) {
            const sy = dy >= 0 ? 1 : -1
            const step = oy * 0.52
            a.y -= sy * step
            b.y += sy * step
          } else {
            const sx = dx >= 0 ? 1 : -1
            const step = ox * 0.45
            a.x -= sx * step
            b.x += sx * step
          }
        }
      }
    }
    if (!moved) break
  }
}

const layout = computed(() => {
  void fontReadyTick.value
  const top = root.value
  if (!top) return { width: 0, height: 0, minX: 0, minY: 0, ring: 0, orbits: [] as number[] }
  const slots = leafSlots(top)
  const span = Math.max(1, ...slots.values()) + 1
  const maxDepth = Math.max(1, ...nodes.value.map((n) => n.depth))

  if (view.value === 'radial') {
    for (const n of nodes.value) {
      if (n.depth === 0) {
        n.pw = Math.max(124, measureTextWidth(n.shortLabel, 15.5, 700) + 48)
        n.ph = 42
      } else if (n.kind === 'chapter') {
        // 左侧圆点 + 间距占 24px，右侧圆角留足 18px 呼吸空间
        n.pw = Math.max(96, measureTextWidth(n.shortLabel, 13.5, 700) + 42)
        n.ph = 30
      } else if (n.kind === 'section') {
        // 左侧圆点 + 间距占 23px，右侧圆角留足 17px 呼吸空间（按选中态 700 字重兜底）
        n.pw = Math.max(96, measureTextWidth(n.shortLabel, 12.5, 700) + 40)
        n.ph = 28
      } else {
        n.pw = Math.max(68, measureTextWidth(n.shortLabel, 12, 700) + 22)
        n.ph = 22
      }
    }

    const maxHalfW = (depth: number) =>
      Math.max(0, ...nodes.value.filter((n) => n.depth === depth && n.children.length).map((n) => n.pw / 2))

    const radius = [0]
    if (maxDepth >= 3) {
      const depth1Count = top.children.length
      const depth2Count = nodes.value.filter((n) => n.depth === 2 && n.children.length).length
      const d1Half = maxHalfW(1)
      const d2Half = maxHalfW(2)
      const r1 = Math.max(126, top.pw / 2 + d1Half + 34, (depth1Count * 104) / (2 * Math.PI))
      const r2 = Math.max(r1 + d1Half + d2Half + 36, (depth2Count * 82) / (2 * Math.PI))
      const r3 = Math.max(r2 + d2Half + 76, (span * 30) / (2 * Math.PI))
      radius.push(r1, r2, r3)
      for (let d = 4; d <= maxDepth; d++) radius.push(radius[d - 1] + 120)
    } else if (maxDepth === 2) {
      const d1Half = maxHalfW(1)
      const r1 = Math.max(168, top.pw / 2 + d1Half + 42)
      const r2 = Math.max(r1 + d1Half + 78, (span * 30) / (2 * Math.PI))
      radius.push(r1, r2)
    } else {
      radius.push(Math.max(168, top.pw / 2 + 108))
    }

    for (const [leaf, slot] of slots) leaf.angle = (slot / span) * Math.PI * 2
    settleParents(top, 'angle')
    if (!top.children.length) top.angle = 0

    for (const n of nodes.value) {
      const r = radius[n.depth] ?? 0
      const theta = n.angle - Math.PI / 2
      n.x = r * Math.cos(theta)
      n.y = r * Math.sin(theta)
      if (!n.children.length && n.depth > 0) {
        const deg = (n.angle * 180) / Math.PI - 90
        n.flip = Math.cos(theta) < 0
        n.rot = n.flip ? deg + 180 : deg
      } else {
        n.flip = false
        n.rot = 0
      }
    }

    // 保证同一圈的水平胶囊互不碰撞（如短章节相邻或 12/6 点钟方向）
    const sections = nodes.value.filter((n) => n.kind === 'section' && n.depth > 0)
    if (sections.length > 1) relaxHorizontalPills(sections)
    const chaptersLayer = nodes.value.filter((n) => n.kind === 'chapter' && n.depth > 0)
    if (chaptersLayer.length > 1) relaxHorizontalPills(chaptersLayer)

    const ring = radius[maxDepth]
    let minX = -top.pw / 2 - 20
    let maxX = top.pw / 2 + 20
    let minY = -top.ph / 2 - 20
    let maxY = top.ph / 2 + 20

    for (const n of nodes.value) {
      if (n.depth === 0 || n.children.length) {
        minX = Math.min(minX, n.x - n.pw / 2 - 8)
        maxX = Math.max(maxX, n.x + n.pw / 2 + 8)
        minY = Math.min(minY, n.y - n.ph / 2 - 8)
        maxY = Math.max(maxY, n.y + n.ph / 2 + 8)
        continue
      }
      const theta = n.angle - Math.PI / 2
      const rNode = Math.hypot(n.x, n.y)
      const rTip = rNode + 9 + n.pw
      const tipX = rTip * Math.cos(theta)
      const tipY = rTip * Math.sin(theta)
      const pad = 15
      minX = Math.min(minX, n.x - pad, tipX - pad)
      maxX = Math.max(maxX, n.x + pad, tipX + pad)
      minY = Math.min(minY, n.y - pad, tipY - pad)
      maxY = Math.max(maxY, n.y + pad, tipY + pad)
    }

    const marginX = 48
    const marginTop = 44
    const marginBottom = 88
    minX -= marginX
    maxX += marginX
    minY -= marginTop
    maxY += marginBottom
    return { width: maxX - minX, height: maxY - minY, minX, minY, ring, orbits: radius }
  }

  const col = maxDepth >= 3 ? 235 : 210
  const row = 24
  for (const [leaf, slot] of slots) leaf.y = slot * row
  settleParents(top, 'y')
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

function fit() {
  const l = layout.value
  if (!l.width || !l.height) return
  const el = svgEl.value
  if (el && (!el.clientWidth || !el.clientHeight)) return
  const aspect = el ? el.clientWidth / el.clientHeight : 1.6
  let w = l.width
  let h = l.height
  if (w / h < aspect) w = h * aspect
  else h = w / aspect
  box.x = l.minX - (w - l.width) / 2
  box.y = l.minY - (h - l.height) / 2
  box.w = w
  box.h = h
}

function zoomBy(factor: number) {
  if (!layout.value.width || !box.w) return
  const w = Math.min(Math.max(box.w * factor, 120), layout.value.width * 4 || 4000)
  const h = (w / box.w) * box.h
  box.x += (box.w - w) * 0.5
  box.y += (box.h - h) * 0.5
  box.w = w
  box.h = h
}

watch(() => [root.value, view.value], () => requestAnimationFrame(fit), { flush: 'post' })

function onWheel(event: WheelEvent) {
  const el = svgEl.value
  if (!el) return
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
  drag = { x: event.clientX, y: event.clientY, bx: box.x, by: box.y, moved: false }
}
function onPointerMove(event: PointerEvent) {
  const el = svgEl.value
  if (!drag || !el) return
  const scale = box.w / el.clientWidth
  const dx = event.clientX - drag.x
  const dy = event.clientY - drag.y
  if (Math.abs(dx) + Math.abs(dy) > 3) drag.moved = true
  box.x = drag.bx - dx * scale
  box.y = drag.by - dy * scale
}
function onPointerUp() {
  window.setTimeout(() => (drag = null), 0)
}

/* ------------------------------------------------------------ 画 */

const R = { course: 11, chapter: 8, section: 6, point: 4 } as const

/** 节点文字实际宽度（用于树形布局左侧留白） */
const FONT = { course: 18, chapter: 16, section: 14, point: 14 } as const
function labelWidth(n: GNode): number {
  return measureTextWidth(n.label, FONT[n.kind], 700)
}

function edgePath(n: GNode): string {
  const p = n.parent
  if (!p) return ''
  if (view.value === 'tree') {
    const mx = (p.x + n.x) / 2
    return `M${p.x},${p.y} C${mx},${p.y} ${mx},${n.y} ${n.x},${n.y}`
  }
  const pr = Math.hypot(p.x, p.y)
  const nr = Math.hypot(n.x, n.y)
  const mid = (pr + nr) / 2
  const fromTheta = p.depth === 0 ? Math.atan2(n.y, n.x) : Math.atan2(p.y, p.x)
  const toTheta = Math.atan2(n.y, n.x)
  const c1x = mid * Math.cos(fromTheta)
  const c1y = mid * Math.sin(fromTheta)
  const c2x = mid * Math.cos(toTheta)
  const c2y = mid * Math.sin(toTheta)
  return `M${p.x},${p.y} C${c1x},${c1y} ${c2x},${c2y} ${n.x},${n.y}`
}

const hoveredId = ref('')
const hovered = computed(() => nodes.value.find((n) => n.id === hoveredId.value) ?? null)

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
 * 环形里都沿半径写：叶子朝外，中间层朝里（朝外会压在往外散开的连线上）；左半边翻过来免得倒着念。根写在正上方。
 */
function labelAttrs(n: GNode) {
  const r = R[n.kind] + 5
  if (view.value === 'tree') {
    if (n.depth === 0) return { x: n.x - r, y: n.y + 5, anchor: 'end', transform: '' }
    if (n.children.length) return { x: n.x - r, y: n.y - r - 2, anchor: 'end', transform: '' }
    return { x: n.x + r, y: n.y + 4, anchor: 'start', transform: '' }
  }
  if (n.depth === 0) return { x: n.x, y: n.y - R[n.kind] - 8, anchor: 'middle', transform: '' }
  const deg = (n.angle * 180) / Math.PI - 90
  const flip = Math.cos(n.angle - Math.PI / 2) < 0
  const rot = flip ? deg + 180 : deg
  const outward = !n.children.length
  // 不翻时 x 轴朝外：朝外写从 +r 起、朝里写到 -r 止；翻过来 x 轴朝里，正好反过来
  const dx = outward === !flip ? r : -r
  return {
    x: n.x,
    y: n.y,
    anchor: outward === !flip ? 'start' : 'end',
    transform: `rotate(${rot} ${n.x} ${n.y}) translate(${dx} 4)`,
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
  await router.replace({ path: '/courses', query: { ...route.query, tab: 'exercises' } })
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

const resizeObserver = typeof ResizeObserver !== 'undefined' ? new ResizeObserver(() => fit()) : null
watch(svgEl, (el, prev) => {
  if (prev) resizeObserver?.unobserve(prev)
  if (el) {
    resizeObserver?.observe(el)
    requestAnimationFrame(fit)
  }
})
onMounted(() => {
  if (svgEl.value) resizeObserver?.observe(svgEl.value)
  window.addEventListener('pointerup', onPointerUp)
  if (typeof document !== 'undefined' && 'fonts' in document) {
    void document.fonts.ready.then(() => {
      fontReadyTick.value += 1
      requestAnimationFrame(fit)
    })
  }
})
onBeforeUnmount(() => {
  resizeObserver?.disconnect()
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

      <svg
        v-if="root"
        ref="svgEl"
        class="svg"
        :class="[`view-${view}`, { grabbing: drag }]"
        :viewBox="`${box.x} ${box.y} ${box.w} ${box.h}`"
        @wheel="onWheel"
        @pointerdown="onPointerDown"
        @pointermove="onPointerMove"
      >
        <defs>
          <filter id="gp-pill-shadow" x="-15%" y="-25%" width="130%" height="160%">
            <feDropShadow dx="0" dy="2" stdDeviation="2.6" flood-color="#0f172a" flood-opacity="0.09" />
          </filter>
        </defs>

        <g v-if="view === 'radial'" class="orbits" aria-hidden="true">
          <circle cx="0" cy="0" :r="(layout.orbits[1] ?? 120) * 0.72" class="orbit-glow" />
          <circle v-for="(orbitR, idx) in layout.orbits.slice(1)" :key="idx" cx="0" cy="0" :r="orbitR" class="orbit-ring" />
        </g>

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

          <!-- 环形：课程中心、章、节均绘制为水平胶囊徽标；外环知识点绘制为沿径向排布的矿物色彩小牌 -->
          <template v-if="view === 'radial'">
            <template v-if="n.depth === 0">
              <rect
                class="hub-aura"
                :x="n.x - n.pw / 2 - 6"
                :y="n.y - n.ph / 2 - 6"
                :width="n.pw + 12"
                :height="n.ph + 12"
                :rx="(n.ph + 12) / 2"
              />
              <rect
                class="hub-pill"
                filter="url(#gp-pill-shadow)"
                :x="n.x - n.pw / 2"
                :y="n.y - n.ph / 2"
                :width="n.pw"
                :height="n.ph"
                :rx="n.ph / 2"
              />
              <text class="hub-text" :x="n.x" :y="n.y" dy="0.35em" text-anchor="middle">{{ n.shortLabel }}</text>
            </template>

            <template v-else-if="n.children.length">
              <rect
                v-if="n.id === selectedId"
                class="pill-halo"
                :x="n.x - n.pw / 2 - 4"
                :y="n.y - n.ph / 2 - 4"
                :width="n.pw + 8"
                :height="n.ph + 8"
                :rx="(n.ph + 8) / 2"
              />
              <rect
                class="card-pill"
                filter="url(#gp-pill-shadow)"
                :x="n.x - n.pw / 2"
                :y="n.y - n.ph / 2"
                :width="n.pw"
                :height="n.ph"
                :rx="n.ph / 2"
              />
              <circle class="pill-gem" :cx="n.x - n.pw / 2 + 14" :cy="n.y" :r="n.kind === 'chapter' ? 4.8 : 4" />
              <text
                class="pill-text"
                :x="n.x - n.pw / 2 + (n.kind === 'chapter' ? 24 : 23)"
                :y="n.y"
                dy="0.35em"
                text-anchor="start"
              >
                {{ n.shortLabel }}
              </text>
            </template>

            <template v-else>
              <g :transform="`translate(${n.x} ${n.y}) rotate(${n.rot})`">
                <circle v-if="n.id === selectedId" class="halo" cx="0" cy="0" r="9.5" />
                <rect
                  class="leaf-pill"
                  :x="n.flip ? -7 - n.pw : 7"
                  y="-11"
                  :width="n.pw"
                  height="22"
                  rx="7"
                />
                <circle class="dot" cx="0" cy="0" r="4.2" />
                <text
                  class="leaf-text"
                  :x="n.flip ? -16 : 16"
                  y="0"
                  dy="0.35em"
                  :text-anchor="n.flip ? 'end' : 'start'"
                >
                  {{ n.shortLabel }}
                </text>
              </g>
            </template>
          </template>

          <!-- 树形：经典从左向右分支 + 矿物色区分 -->
          <template v-else>
            <circle v-if="n.id === selectedId" class="halo" :cx="n.x" :cy="n.y" :r="R[n.kind] + 7" />
            <circle class="dot" :cx="n.x" :cy="n.y" :r="R[n.kind]" />
            <text
              v-bind="{ x: labelAttrs(n).x, y: labelAttrs(n).y, transform: labelAttrs(n).transform || undefined }"
              :text-anchor="labelAttrs(n).anchor"
            >
              {{ n.label }}
            </text>
          </template>
        </g>
      </svg>
      <EmptyState v-else icon="network" title="暂无知识图谱" />

      <div v-if="root" class="canvas-legend" aria-hidden="true">
        <span class="leg-item"><i class="leg-dot leg-chapter" />课程 / 章</span>
        <span class="leg-item"><i class="leg-dot leg-section" />节</span>
        <span class="leg-item"><i class="leg-dot leg-point" />知识点</span>
        <span class="leg-item"><i class="leg-dot leg-empty" />未标页</span>
        <span v-if="selectedId" class="leg-item"><i class="leg-dot leg-selected" />当前选中</span>
      </div>

      <div v-if="root" class="zoom-ctl" role="group" aria-label="视图缩放">
        <button type="button" class="zoom-btn" title="放大" @click="zoomBy(0.82)"><AppIcon name="plus" :size="13" /></button>
        <button type="button" class="zoom-btn" title="缩小" @click="zoomBy(1.22)"><span class="minus-bar" aria-hidden="true" /></button>
        <button type="button" class="zoom-btn" title="适应窗口" @click="fit"><AppIcon name="maximize" :size="13" /></button>
      </div>
    </div>

    <aside v-if="panelOpen" class="panel">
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
              <AppIcon name="sparkles" :size="12" /> @ 问 AI
            </el-button>
            <el-button
              v-if="selected.pages.length"
              size="small"
              plain
              @click="askNodeWithAi(selected, 'rewrite')"
            >
              <AppIcon name="pencil" :size="12" /> @ 改写讲稿
            </el-button>
            <el-button size="small" type="primary" plain @click="askNodeWithAi(selected, 'exercise')">
              <AppIcon name="wand" :size="12" /> AI 出难题
            </el-button>
            <el-button size="small" plain @click="openAiEditNode(selected)">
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
            <button v-for="c in selected.children" :key="c.id" type="button" class="node-chip" @click="pick(c)">
              {{ c.label }}
            </button>
          </div>
          <p v-else class="muted">{{ selected.kind === 'course' ? '暂无章节' : selected.kind === 'chapter' ? '本章暂未划分小节' : '本节暂未划分知识点' }}</p>
          <div v-if="selected.kind === 'chapter' || selected.kind === 'section'" class="p-actions">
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
              编辑知识点
            </el-button>
            <el-button
              v-if="selected.kind === 'section' && knowledge[selected.chapterId]"
              size="small"
              plain
              @click="openAiEditNode(selected)"
            >
              <AppIcon name="wand" :size="12" /> AI 修改 / 拓展本节
            </el-button>
            <el-button
              v-if="selected.kind === 'chapter'"
              size="small"
              plain
              @click="askNodeWithAi(selected, 'ask')"
            >
              <AppIcon name="sparkles" :size="12" /> @ 问 AI
            </el-button>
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
            <span v-if="aiEditPreview.costCny > 0" class="muted num">约 ¥{{ aiEditPreview.costCny.toFixed(4) }}</span>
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
  padding: 3px;
  border: 0;
  border-radius: var(--r-pill);
  background: var(--bg-subtle);
}

.seg button {
  padding: 3px 12px;
  border: 0;
  border-radius: var(--r-pill);
  background: transparent;
  color: var(--text-2);
  font-size: var(--fs-sm);
  font-weight: 500;
  line-height: 20px;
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

.minus-bar {
  display: block;
  width: 10px;
  height: 1.6px;
  border-radius: 1px;
  background: currentColor;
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
  background: var(--accent-weak);
  border: 1.5px solid var(--accent);
}

.leg-empty {
  background: var(--bg-app);
  border: 1.5px dashed var(--text-3);
}

.leg-selected {
  background: var(--warn-fill);
}

.orbits .orbit-glow {
  fill: color-mix(in srgb, var(--accent) 5%, transparent);
  pointer-events: none;
}

.orbits .orbit-ring {
  fill: none;
  stroke: var(--border-strong);
  stroke-opacity: 0.42;
  stroke-width: 1;
  stroke-dasharray: 4 6;
  pointer-events: none;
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

/* 环形轨道胶囊样式 */
.hub-aura {
  fill: color-mix(in srgb, var(--text-1) 6%, transparent);
  stroke: color-mix(in srgb, var(--border-strong) 70%, transparent);
  stroke-width: 1;
  pointer-events: none;
}

.hub-pill {
  fill: var(--accent-btn-bg);
  stroke: color-mix(in srgb, var(--accent-btn-text) 20%, var(--accent-btn-bg));
  stroke-width: 1.5;
  transition: filter var(--dur-fast), transform var(--dur-fast);
}

.node text.hub-text {
  fill: var(--accent-btn-text);
  stroke: none;
  font-size: 15.5px;
  font-weight: 700;
}

.pill-halo {
  fill: var(--warn-weak);
  stroke: var(--warn-fill);
  stroke-width: 1.4;
  pointer-events: none;
}

.card-pill {
  fill: var(--bg-surface);
  stroke: color-mix(in srgb, var(--node-color, var(--accent)) 48%, var(--border));
  stroke-width: 1.4;
  transition: stroke var(--dur-fast), fill var(--dur-fast), stroke-width var(--dur-fast);
}

.pill-gem {
  fill: var(--node-color, var(--accent));
  stroke: var(--bg-surface);
  stroke-width: 1.5;
}

.node text.pill-text {
  fill: var(--text-1);
  stroke: none;
  font-size: 12.5px;
  font-weight: 600;
}

.k-chapter text.pill-text {
  font-size: 13.5px;
  font-weight: 700;
}

.leaf-pill {
  fill: var(--bg-surface);
  stroke: color-mix(in srgb, var(--node-color, var(--accent)) 32%, var(--border));
  stroke-width: 1;
  transition: stroke var(--dur-fast), fill var(--dur-fast), stroke-width var(--dur-fast);
}

.node.empty .leaf-pill {
  fill: var(--bg-app);
  stroke: var(--border-strong);
  stroke-dasharray: 3 3;
}

.node text.leaf-text {
  fill: var(--text-1);
  stroke: none;
  font-size: 12px;
  font-weight: 500;
}

.node.empty text.leaf-text {
  fill: var(--text-3);
}

.view-radial .node .dot {
  fill: var(--node-color, var(--accent));
  stroke: var(--bg-surface);
  stroke-width: 1.5;
}

.view-radial .node.empty .dot {
  fill: var(--bg-app);
  stroke: var(--text-3);
  stroke-dasharray: 2 2;
}

.node:hover .card-pill,
.node.path:not(.on) .card-pill {
  fill: color-mix(in srgb, var(--node-color, var(--accent)) 10%, var(--bg-surface));
  stroke: var(--node-color, var(--accent));
  stroke-width: 1.8;
}

.node:hover .leaf-pill,
.node.path:not(.on) .leaf-pill {
  fill: color-mix(in srgb, var(--node-color, var(--accent)) 12%, var(--bg-surface));
  stroke: var(--node-color, var(--accent));
  stroke-width: 1.3;
}

.node.on .card-pill,
.node.on .leaf-pill {
  fill: color-mix(in srgb, var(--warn-fill) 16%, var(--bg-surface));
  stroke: var(--warn-fill);
  stroke-width: 1.8;
}

.node.on text.pill-text,
.node.on text.leaf-text {
  fill: var(--text-1);
  font-weight: 700;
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
  padding: 8px 10px;
  border: 1px solid var(--border);
  border-left: 3px solid color-mix(in srgb, var(--accent) 52%, var(--border));
  border-radius: var(--r-btn);
  background: var(--bg-app);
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
  gap: 8px;
  margin-top: 12px;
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
  background: var(--bg-subtle);
  color: var(--text-3);
  font-size: 10px;
  font-style: normal;
  line-height: 15px;
}

:deep(.el-button--primary.is-plain:hover) .paid {
  background: var(--bg-sunken);
  color: var(--text-2);
}

@media (max-width: 1100px) {
  .graph {
    grid-template-columns: minmax(0, 1fr);
    grid-template-rows: minmax(420px, 1fr) auto;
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
