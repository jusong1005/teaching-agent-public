<script setup lang="ts">
/** 幻灯片 · 讲义编辑器：老师的**一张工作台**。
 *
 *  三列各司其职（2026-11-08 按老师反馈重排过）：
 *  - 左：真实页列表（点一下换页）；
 *  - 中：**完整的幻灯片**（等比缩放，整页可见，不再被裁掉）+ 本页指标一行 + 时长与重跑；
 *  - 右：**讲义**（可编辑，写回 notes/page_NNN.md）。
 *
 *  三条老师直接提过的意见，改在这：
 *  1. 「ppt 看不全」→ 舞台改成按可用高度等比缩放（`object-fit: contain`），整页一眼看全；
 *  2. 「讲义放右边，空间大一些」→ 讲义挪到右列，占满高度；原来右列的「这一页的文件」删掉；
 *  3. 「改视频长短的地方找不到 / 生成是单独一页，麻烦」→ 时长与生成搬进这一页：
 *     目标时长 / 单节上限 / 语速就是 CLI 的 `--chapter-minutes / --section-minutes / --speech-rate`，
 *     点一下真起一个任务（带成本上限、能看进度、能停；改时长后重跑靠逐页缓存，只重写该变的页）。
 */
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { onBeforeRouteLeave, onBeforeRouteUpdate, useRoute, useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'

import AppIcon from '@/components/AppIcon.vue'
import AiAssistantDrawer from '@/components/assistant/AiAssistantDrawer.vue'
import ReadingsDialog from '@/components/ReadingsDialog.vue'
import VoiceCloneDialog from '@/components/VoiceCloneDialog.vue'
import VoicePreviewButton from '@/components/VoicePreviewButton.vue'
import { rememberPage } from '@/components/course/SlidesPane.vue'
import { ApiError, api, fileUrl, type ClonedVoice, type RewriteTarget, type SectionLevel, type StartJobPayload } from '@/api/client'
import { chapterNumberOf, formatCount, formatDuration, sectionLevelLabel, stripSectionPrefix } from '@/lib/format'
import { knowledgeLabel, pointsOfPage, sectionOfPage } from '@/lib/knowledge'
import { parseNoteBlocks } from '@/lib/notes'
import { ensureRenderer } from '@/lib/renderer'
import { createWheelPager, stopScrollableCardWheel as onCardWheel } from '@/lib/wheel'
import { useAssistantStore } from '@/stores/assistant'
import { useLiveStore } from '@/stores/live'
import { useProviderStore } from '@/stores/providers'
import { useUiStore } from '@/stores/ui'
import { normalizeVoiceInput, pickVoice, voiceDisplayName, voiceEngine } from '@/lib/voices'

const live = useLiveStore()
const assistant = useAssistantStore()
const providerStore = useProviderStore()
const ui = useUiStore()
const route = useRoute()
const router = useRouter()

const courseId = computed(() => String(route.params.courseId ?? ''))
const pages = computed(() => live.detail?.pageRows ?? [])
const page = computed(() => live.page)
const pageNo = computed(() => page.value?.index ?? Number(route.params.pageNo ?? 1))
const currentRow = computed(() => pages.value.find((r) => r.index === pageNo.value))

/** 翻页（键盘、搜索跳转）或打开左侧「页面」抽屉后，缩略图跟着滚到当前页 */
watch(
  [pageNo, () => live.detail?.pageRows?.length],
  () => void nextTick(() => document.querySelector('.thumbs .thumb.on')?.scrollIntoView({ block: 'nearest' })),
  { flush: 'post', immediate: true },
)
const total = computed(() => pages.value.length || live.currentCourse?.pages || 0)

/** 页头显示章名（去掉 .ppt/.pptx 后缀，完整文件名留在悬停提示里） */
const pptFileName = computed(() => {
  const title = live.currentCourse?.title ?? courseId.value
  return live.pptNameFor(title) ?? title
})
const pptName = computed(() => (live.currentCourse?.title ?? courseId.value).replace(/\.(pptx?|pdf)$/i, ''))

const courseGroup = computed(() => live.groupOf(courseId.value) ?? live.currentGroup)
const workspaceTitle = computed(() => courseGroup.value?.name || pptName.value)
const workspaceSub = computed(() => (pptName.value && pptName.value !== workspaceTitle.value ? pptName.value : ''))

type WorkspaceTab = 'slides' | 'exercises' | 'exams' | 'graph' | 'overview'

/** 当前页所在节与知识点（与「课件」页控制条完全同构，隐去节号前缀） */
const whereLabel = computed(() => {
  const k = live.detail?.id === courseId.value ? live.detail?.knowledge : undefined
  if (k) {
    const sec = sectionOfPage(k, pageNo.value)
    const secTitle = sec ? stripSectionPrefix(sec.title) : ''
    const pts = pointsOfPage(k, pageNo.value).map(knowledgeLabel)
    const joined = [secTitle, pts.join('、')].filter(Boolean).join(' · ')
    if (joined) return joined
  }
  const sec = page.value?.section ?? ''
  return sec === '未编号' ? '' : stripSectionPrefix(sec)
})

function goWorkspace(targetTab: WorkspaceTab) {
  if (targetTab === 'slides' && courseId.value && pageNo.value) {
    rememberPage(courseId.value, pageNo.value)
  }
  try {
    localStorage.setItem('ta.courseTab', targetTab)
  } catch {
    /* 存不了不影响使用 */
  }
  void router.push({ path: '/courses', query: { tab: targetTab } })
}

function askCurrentPageWithAi(mode: 'ask' | 'rewrite' = 'ask') {
  if (!courseId.value || !pageNo.value) {
    openDrawer('ai')
    return
  }
  const topic = currentRow.value?.topic?.trim() || ''
  const target: RewriteTarget = tab.value === 'speech' ? 'script' : 'notes'
  assistant.openWithMention(
    {
      id: `page:${courseId.value}:${pageNo.value}`,
      kind: 'page',
      label: topic ? `第 ${pageNo.value} 页 · ${topic.slice(0, 22)}` : `第 ${pageNo.value} 页`,
      sub: pptName.value,
      chapterId: courseId.value,
      chapterTitle: pptName.value,
      page: pageNo.value,
      topic,
    },
    { mode, ...(mode === 'rewrite' ? { target } : {}) },
  )
  activeDrawer.value = 'ai'
}

/* ------------------------------------------------------------ 划词局部 AI 精修（讲义 / 讲稿通用） */

const inlineSel = ref<{ target: RewriteTarget; start: number; end: number; text: string } | null>(null)
const inlineInstruction = ref('')
const inlineBusy = ref(false)
const inlinePreview = ref('')
const inlineCostCny = ref(0)

const INLINE_QUICK_ACTIONS: ReadonlyArray<{ label: string; prompt: string }> = [
  { label: '扩写详细', prompt: '把这段内容讲得更透彻细致一些，补充必要的因果解释' },
  { label: '精简压缩', prompt: '精简这段文字，删去重复与冗余铺垫，压缩约 30% 字数' },
  { label: '更口语化', prompt: '改写为自然顺口的课堂口语表达，适合直接朗读' },
  { label: '补个例子', prompt: '在保持原意的基础上自然补充一个直观贴切的生活或工程例子' },
]

function clearInlineEdit() {
  inlineSel.value = null
  inlineInstruction.value = ''
  inlinePreview.value = ''
  inlineCostCny.value = 0
}

function captureInlineSelection(target: RewriteTarget, event: Event) {
  if (inlineBusy.value) return
  const el = event.target as HTMLTextAreaElement | null
  if (!el) return
  const start = el.selectionStart ?? 0
  const end = el.selectionEnd ?? 0
  if (end <= start) {
    // 已有预览结果时不因轻点丢失预览；否则收起浮条
    if (!inlinePreview.value) inlineSel.value = null
    return
  }
  const raw = el.value.slice(start, end)
  if (raw.trim().length < 4) {
    if (!inlinePreview.value) inlineSel.value = null
    return
  }
  if (
    inlineSel.value &&
    inlineSel.value.target === target &&
    inlineSel.value.start === start &&
    inlineSel.value.end === end &&
    inlineSel.value.text === raw
  ) {
    return
  }
  inlineSel.value = { target, start, end, text: raw }
  inlinePreview.value = ''
  inlineCostCny.value = 0
}

async function runInlineEdit(customPrompt?: string) {
  const sel = inlineSel.value
  if (!sel || inlineBusy.value) return
  if (!providerStore.hasOwnKey) {
    ElMessage.warning('尚未配置文本模型 API Key，请先到设置页填写')
    void router.push('/settings')
    return
  }
  const inst = (customPrompt ?? inlineInstruction.value).trim()
  if (!inst) {
    ElMessage.warning('请点选快捷按钮或输入具体修改要求')
    return
  }
  inlineInstruction.value = inst
  inlineBusy.value = true
  try {
    const fullText = sel.target === 'script' ? live.scriptDraft : live.notesDraft
    const res = await api.assistantInlineEdit({
      chapterId: courseId.value,
      page: pageNo.value,
      target: sel.target,
      selectedText: sel.text,
      fullText,
      instruction: inst,
      ...assistant.modelOverrideParams,
    })
    inlinePreview.value = res.replacement
    inlineCostCny.value = res.costCny
  } catch (error) {
    const msg = error instanceof ApiError ? error.message : error instanceof Error ? error.message : String(error)
    ElMessage.error(`局部精修失败：${msg}`)
  } finally {
    inlineBusy.value = false
  }
}

function acceptInlineReplacement() {
  const sel = inlineSel.value
  const rep = inlinePreview.value
  if (!sel || !rep.trim()) return
  if (sel.target === 'script') {
    const src = live.scriptDraft
    if (src.slice(sel.start, sel.end) === sel.text) {
      live.scriptDraft = src.slice(0, sel.start) + rep + src.slice(sel.end)
    } else {
      live.scriptDraft = src.replace(sel.text, rep)
    }
    live.scriptDirty = true
  } else {
    const src = live.notesDraft
    if (src.slice(sel.start, sel.end) === sel.text) {
      live.notesDraft = src.slice(0, sel.start) + rep + src.slice(sel.end)
    } else {
      live.notesDraft = src.replace(sel.text, rep)
    }
    live.notesDirty = true
  }
  clearInlineEdit()
  ElMessage.success('已替换选中内容，确认无误后点击「保存」即可落盘')
}

watch([courseId, pageNo], () => clearInlineEdit())

/** 左栏待复核页数与「只看待复核」筛选 */
const reviewPageCount = computed(() => pages.value.filter((r) => (r.review?.length ?? 0) > 0).length)
const reviewOnly = ref(false)
watch(courseId, () => {
  reviewOnly.value = false
})
watch(reviewPageCount, (cnt) => {
  if (cnt === 0) reviewOnly.value = false
})
const visiblePages = computed(() =>
  reviewOnly.value ? pages.value.filter((r) => (r.review?.length ?? 0) > 0) : pages.value,
)

/** 左栏幻灯片分组：非正文页标分类名，有知识点划分时优先按知识点分组，无知识点时按节主题分组（隐去节号） */
const groups = computed(() => {
  const out: { section: string; pages: typeof pages.value }[] = []
  const k = live.detail?.id === courseId.value ? live.detail?.knowledge : undefined
  const hasPoints = Boolean(k?.sections.some((s) => s.points.some((p) => p.pages.length)))
  const fallbackLabel = (row: (typeof visiblePages.value)[number]) => {
    if (row.pageKind && row.pageKind !== 'content') return row.pageKindLabel || '目录/过渡页'
    if (row.section === '未编号') return row.pageKindLabel || '封面与目录'
    return stripSectionPrefix(row.section) || row.pageKindLabel || ''
  }
  for (const row of visiblePages.value) {
    const isNonContent = Boolean(row.pageKind && row.pageKind !== 'content')
    let section = fallbackLabel(row)
    if (k && hasPoints) {
      const pts = pointsOfPage(k, row.index)
      if (pts.length) section = pts.map(knowledgeLabel).join(' · ')
      else if (isNonContent) section = row.pageKindLabel || '目录/过渡页'
      else {
        const sec = sectionOfPage(k, row.index)
        section = sec ? knowledgeLabel(sec) : fallbackLabel(row)
      }
    } else if (isNonContent) {
      section = row.pageKindLabel || '目录/过渡页'
    } else if (k?.sections.length) {
      const sec = sectionOfPage(k, row.index)
      section = sec ? knowledgeLabel(sec) : fallbackLabel(row)
    }
    const last = out[out.length - 1]
    if (last && last.section === section) last.pages.push(row)
    else out.push({ section, pages: [row] })
  }
  return out
})

type Tab = 'notes' | 'speech' | 'subtitle' | 'raw'
const tab = ref<Tab>('notes')
const notesPreview = ref(false)
const rawCharCount = computed(() => (page.value?.rawText || '').replace(/\s/g, '').length)

/* -------------------------------------------------- 本页音频试听 */

const pageAudioEl = ref<HTMLAudioElement | null>(null)
const pageAudioPlaying = ref(false)
const pageAudioTime = ref(0)
const mediaRev = ref(0)
watch(
  () => live.detail,
  () => {
    mediaRev.value += 1
  },
)
const pageAudioUrl = computed(() => {
  const url = page.value?.audioUrl ? fileUrl(page.value.audioUrl) : ''
  if (!url || !mediaRev.value) return url
  return `${url}${url.includes('?') ? '&' : '?'}v=${mediaRev.value}`
})

function stopPageAudio() {
  if (pageAudioEl.value) {
    pageAudioEl.value.pause()
    pageAudioEl.value.currentTime = 0
  }
  pageAudioPlaying.value = false
  pageAudioTime.value = 0
}

function togglePageAudio() {
  const el = pageAudioEl.value
  if (!el || !pageAudioUrl.value) return
  if (pageAudioPlaying.value) {
    el.pause()
    pageAudioPlaying.value = false
  } else {
    void el.play().then(
      () => {
        pageAudioPlaying.value = true
      },
      () => {
        pageAudioPlaying.value = false
        ElMessage.error('本页音频播放失败')
      },
    )
  }
}

function onPageAudioTime(event: Event) {
  const el = event.target as HTMLAudioElement
  pageAudioTime.value = el.currentTime || 0
}

watch([courseId, pageNo], () => stopPageAudio())

/* -------------------------------------------------- 讲义栏宽度（可拖动）

 * 老师的要求：「PPT 预览与右边讲义之间的线能拖」。所以右列宽度是一个可调值：
 *   - 拖动分隔线改宽（鼠标）；
 *   - 分隔线可聚焦，← → 也能调（键盘）；
 *   - 宽度记在 localStorage，下次打开还是这个宽。
 * 上界同时受窗口限制（最多占 62%），免得把 PPT 挤没。
 */
const NOTES_MIN = 300
const NOTES_KEY = 'ta.editor.notesWidth'
const notesWidth = ref(Math.max(NOTES_MIN, Number(localStorage.getItem(NOTES_KEY)) || 460))
const dragging = ref(false)

/** 左侧悬浮引导条与唯一悬浮卡片抽屉（默认全收起：页面 / 生成 / AI） */
type EditorDrawer = 'pages' | 'gen' | 'ai'
const activeDrawer = ref<EditorDrawer | null>(assistant.open ? 'ai' : null)

function openDrawer(kind: EditorDrawer) {
  if (activeDrawer.value === kind) {
    closeDrawer()
    return
  }
  activeDrawer.value = kind
  if (kind === 'ai') {
    if (!assistant.open) assistant.setOpen(true)
  } else if (assistant.open) {
    assistant.setOpen(false)
  }
  if (kind === 'pages') {
    void nextTick(() => document.querySelector('.thumbs .thumb.on')?.scrollIntoView({ block: 'nearest' }))
  }
}

function closeDrawer() {
  const wasAi = activeDrawer.value === 'ai'
  activeDrawer.value = null
  if (wasAi && assistant.open) assistant.setOpen(false)
}

watch(
  () => assistant.open,
  (open) => {
    if (open) {
      activeDrawer.value = 'ai'
    } else if (activeDrawer.value === 'ai') {
      activeDrawer.value = null
    }
  },
)

function editorAvailableWidth(): number {
  const railW = ui.showRail ? 52 : 0
  return Math.max(360, window.innerWidth - railW - assistant.occupiedWidth)
}

function clampNotes(px: number) {
  // 容器 ≤1200px 时 CSS 把讲义列封顶在 38cqw（给幻灯片留地方），拖动上限跟着一致
  const avail = editorAvailableWidth()
  const share = avail <= 1200 ? 0.38 : 0.56
  const upper = Math.min(820, Math.round(avail * share))
  return Math.max(NOTES_MIN, Math.min(upper, Math.round(px)))
}

function rememberNotes() {
  localStorage.setItem(NOTES_KEY, String(Math.round(notesWidth.value)))
}

function startDrag(event: MouseEvent) {
  const host = (event.currentTarget as HTMLElement).parentElement
  if (!host) return
  event.preventDefault()
  dragging.value = true
  const rect = host.getBoundingClientRect()

  const move = (e: MouseEvent) => {
    // 从容器右边缘反推：右列 + 分隔线的宽度
    notesWidth.value = clampNotes(rect.right - e.clientX)
  }
  const up = () => {
    dragging.value = false
    document.removeEventListener('mousemove', move)
    document.removeEventListener('mouseup', up)
    rememberNotes()
  }
  document.addEventListener('mousemove', move)
  document.addEventListener('mouseup', up)
}

/** 键盘调整（分隔线聚焦时按 ← →；左移加宽右栏，右移收窄右栏） */
function nudgeNotes(delta: number) {
  notesWidth.value = clampNotes(clampNotes(notesWidth.value) + delta)
  rememberNotes()
}

async function go(no: number) {
  if (no < 1 || (total.value && no > total.value)) return
  if (!(await confirmLeave())) return
  await router.replace(`/courses/${encodeURIComponent(courseId.value)}/slides/${no}`)
}

function hasOpenDialog(): boolean {
  if (readingsOpen.value) return true
  return [...document.querySelectorAll('.el-overlay, [role="dialog"]')].some((el) => {
    const r = el.getBoundingClientRect()
    return r.width > 0 && r.height > 0
  })
}

const onStageWheel = createWheelPager({
  canTurn: () => total.value > 0 && !hasOpenDialog(),
  onPrev: () => {
    if (pageNo.value > 1) return go(pageNo.value - 1)
  },
  onNext: () => {
    if (total.value && pageNo.value < total.value) return go(pageNo.value + 1)
  },
})

watch(
  [courseId, () => route.params.pageNo],
  async () => {
    if (!courseId.value) return
    if (live.status === 'idle') await live.connect()
    if (live.currentId !== courseId.value) await live.selectCourse(courseId.value)
    const no = Number(route.params.pageNo ?? 1) || 1
    // 页码超出范围（老书签、课程重新生成后页数变少）：换到最后一页，
    // 以前会显示「第 99 / 39 页」和一张「本页暂无渲染图」的空舞台
    const last = live.detail?.pageRows?.length ?? 0
    if (last && (no > last || no < 1)) {
      await router.replace(`/courses/${encodeURIComponent(courseId.value)}/slides/${Math.min(Math.max(no, 1), last)}`)
      return
    }
    if (live.page?.index !== no) await live.selectPage(no)
  },
  { immediate: true },
)

let releaseEmbeddedHost: (() => void) | null = null

onMounted(() => {
  releaseEmbeddedHost = assistant.registerEmbeddedHost()
  if (live.status === 'idle') void live.connect()
  if (!live.jobKinds.length) void live.loadJobKinds()
  void live.loadJobs()
  // Ctrl/Cmd+S 保存讲义：设置页的快捷键表把它列在「已绑定」里，所以必须真的生效
  window.addEventListener('keydown', onKeydown)
  window.addEventListener('beforeunload', onBeforeUnload)
})

onBeforeUnmount(() => {
  releaseEmbeddedHost?.()
  releaseEmbeddedHost = null
  stopPageAudio()
  window.removeEventListener('keydown', onKeydown)
  window.removeEventListener('beforeunload', onBeforeUnload)
})

/* ------------------------------------------------------- 没保存就别悄悄走

 * 老师最常见的动作是"改两笔、切去对一下 PPT、再回来"。以前没有任何拦截：
 * 点「返回课件」、翻页、换课件，改的字直接没了，还不给提示。
 * 现在统一走 confirmLeave()：保存并离开 / 放弃改动 / 留下继续改。
 */

async function confirmLeave(): Promise<boolean> {
  if (!live.notesDirty && !live.scriptDirty) return true
  const what = live.notesDirty && live.scriptDirty ? '讲义和讲稿' : live.notesDirty ? '讲义' : '讲稿'
  try {
    await ElMessageBox.confirm(
      `第 ${live.page?.index ?? pageNo.value} 页的${what}尚未保存，离开后修改将丢失。`,
      `${what}尚未保存`,
      {
        confirmButtonText: '保存并离开',
        cancelButtonText: '放弃修改',
        distinguishCancelAndClose: true,
        type: 'warning',
      },
    )
  } catch (action) {
    // 点「放弃修改」才放行，并真的把草稿丢掉（否则回到这一页还能看到刚放弃的字）；
    // 按 Esc / 点右上角关闭（close）视为"留下继续改"
    if (action !== 'cancel') return false
    live.discardDrafts()
    return true
  }
  if (live.scriptDirty && !(await live.saveScript())) {
    ElMessage.error(`保存失败：${live.error || '未知错误'}`)
    return false
  }
  if (live.notesDirty && !(await live.saveNotes())) {
    ElMessage.error(`保存失败：${live.error || '未知错误'}`)
    return false
  }
  return true
}

onBeforeRouteLeave(async () => confirmLeave())
// 同一个编辑器里换课件（标题栏的课件下拉）、浏览器前进后退只改网址参数，不算「离开」，也要拦
onBeforeRouteUpdate(async () => confirmLeave())

function onKeydown(event: KeyboardEvent) {
  const target = event.target as HTMLElement | null
  const typing = !!target && (['INPUT', 'TEXTAREA', 'SELECT'].includes(target.tagName) || target.isContentEditable)
  const mod = event.ctrlKey || event.metaKey

  if (!mod && !event.altKey && !event.shiftKey && event.key === 'Escape' && activeDrawer.value && !typing && !hasOpenDialog()) {
    event.preventDefault()
    closeDrawer()
    return
  }

  // ← / → 翻页：正在输入、弹窗打开、或焦点在分隔条上时不抢键
  if (!mod && !event.altKey && !event.shiftKey && (event.key === 'ArrowLeft' || event.key === 'ArrowRight')) {
    if (typing || target?.closest('.splitter, .el-overlay, [role="dialog"], [role="slider"]')) return
    event.preventDefault()
    void go(pageNo.value + (event.key === 'ArrowRight' ? 1 : -1))
    return
  }
  if (!mod) return

  if (event.key === 'Enter') {
    if (typing) return
    event.preventDefault()
    if (running.value) ElMessage.warning('有任务正在运行')
    else void resynthPage()
    return
  }
  if (event.shiftKey && event.key.toLowerCase() === 'v') {
    if (typing) return
    event.preventDefault()
    if (running.value) ElMessage.warning('有任务正在运行')
    else if (!live.currentCourse?.artifacts.audio) ElMessage.warning('尚未合成音频')
    else void run('video')
    return
  }
  if (event.key.toLowerCase() !== 's') return
  event.preventDefault()
  if (tab.value === 'speech') {
    if (live.scriptDirty) void saveScript()
    else ElMessage.info('内容无变化')
    return
  }
  if (!live.notesDirty) {
    ElMessage.info('内容无变化')
    return
  }
  void saveNotes()
}

/** 刷新 / 关窗口也要拦一下（浏览器只让我们给个通用提示） */
function onBeforeUnload(event: BeforeUnloadEvent) {
  if (!live.notesDirty && !live.scriptDirty) return
  event.preventDefault()
  event.returnValue = ''
}

/* ------------------------------------------------------------ 讲义写回 */

const SYNC_KEY = 'ta.editor.syncScript'
const syncScript = ref(localStorage.getItem(SYNC_KEY) !== '0')
watch(syncScript, (on) => localStorage.setItem(SYNC_KEY, on ? '1' : '0'))

async function saveNotes() {
  // 讲稿页签里还有没保存的手改内容时不同步，免得把它冲掉
  const sync = syncScript.value && !live.scriptDirty && Boolean(live.page?.script)
  const result = await live.saveNotes(sync)
  if (!result) {
    ElMessage.error(`保存失败：${live.error || '未知错误'}`)
    return
  }
  if (result.unchanged) {
    ElMessage.info('内容无变化')
    return
  }
  if (result.scriptSync?.synced) {
    ElMessage.success((result.scriptSync.audioStale ?? result.scriptSync.hasAudio) ? '已保存，讲稿已同步，本页音频需重新合成' : '已保存，讲稿已同步')
  } else if (result.scriptSync) {
    ElMessage.warning(`讲义已保存，讲稿未同步：${result.scriptSync.reason || '未知原因'}`)
  } else if (syncScript.value && live.scriptDirty) {
    ElMessage.warning('讲义已保存。讲稿有未保存的修改，未同步')
  } else {
    ElMessage.success('已保存')
  }
}

/* ------------------------------------------------------------ 讲稿写回 */

async function saveScript() {
  const result = await live.saveScript()
  if (!result) {
    ElMessage.error(`保存失败：${live.error || '未知错误'}`)
    return
  }
  if (result.unchanged) {
    ElMessage.info('内容无变化')
    return
  }
  ElMessage.success((result.audioStale ?? result.hasAudio) ? '已保存，本页音频需重新合成' : '已保存')
}

async function restoreScript(name: string) {
  try {
    await ElMessageBox.confirm(
      `将本页讲稿还原为「${name}」？当前内容将先行备份。`,
      '还原历史版本',
      { confirmButtonText: '还原', cancelButtonText: '取消', type: 'warning' },
    )
  } catch {
    return
  }
  const result = await live.saveScript(name)
  if (!result) {
    ElMessage.error(`还原失败：${live.error || '未知错误'}`)
    return
  }
  ElMessage.success('已还原')
}

const blocks = computed(() => parseNoteBlocks(live.notesDraft))

/** 本页待复核项：直接列在讲义编辑框顶上，改完讲义可就地标记已复核 */
const reviewItems = computed(() => page.value?.review ?? [])
const markingReview = ref('')
async function resolveReview(flagId: string) {
  markingReview.value = flagId
  const ok = await live.markReview(flagId, true)
  markingReview.value = ''
  if (!ok) ElMessage.error(`操作失败：${live.error || '未知错误'}`)
}

/** 历史版本展开预览（点击「预览」后再决定是否还原） */
const previewNoteRev = ref('')
const previewScriptRev = ref('')
watch([courseId, pageNo], () => {
  previewNoteRev.value = ''
  previewScriptRev.value = ''
})

/** 还原某一页的某个历史版本（当前内容后端会先备份，所以可逆） */
async function restore(name: string) {
  try {
    await ElMessageBox.confirm(
      `将本页讲义还原为「${name}」？当前内容将先行备份。`,
      '还原历史版本',
      { confirmButtonText: '还原', cancelButtonText: '取消', type: 'warning' },
    )
  } catch {
    return
  }
  const result = await live.restoreNotes(name)
  if (!result) {
    ElMessage.error(`还原失败：${live.error || '未知错误'}`)
    return
  }
  ElMessage.success('已还原')
}

/** 这一门只预检过：有渲染图与文字层，还没有讲义/讲稿（导入 PPT 后先看页面就是这种状态） */
const preflightOnly = computed(() => Boolean(live.currentCourse?.preflightOnly))

/* -------------------------------------------------- 视频长短 + 生成（真任务） */

/** 时长与语速：默认按知识点划分短视频（单知识点 1~3 分钟，整章 45 分钟），已生成课跟随产物口径 */
const targetMinutes = ref(45)
const minKpMinutes = ref(1)
const sectionMinutes = ref(3)
const speechRate = ref(244)
/** 按几级分组：2 = 节（4.1），3 = 小节（4.1.1），4 = 按知识点 */
const sectionLevel = ref<SectionLevel>(4)
/**
 * 按知识点分段：不限整章时长（后端 `pacing.audit` 这时不看它）。老师要的是一个个知识点短视频，
 * 整章总时长只是加出来的结果，所以参数里不给「目标时长」输入框，只显示生成后的预计总时长。
 */
const kpMode = computed(() => sectionLevel.value === 4)
/** 音色：只列「设置 → 模型服务 → 模型分配 → 语音合成」那家的音色 */
const voiceOptions = computed(() => providerStore.currentTtsVoices)
const voice = ref(providerStore.defaultVoice)
/** 本章是否单独指定过音色；未指定且无匹配引擎的已有音频时，自动跟随全局默认音色 */
const voiceCustom = ref(false)
const savingDefaultVoice = ref(false)
const cloneOpen = ref(false)
const isDefaultVoice = computed(() => Boolean(voice.value) && voice.value === providerStore.defaultVoice)

function courseHasMatchingAudio(): boolean {
  const audio = live.currentCourse?.audioVoice
  return Boolean(audio && providerStore.ttsEngine && voiceEngine(audio) === providerStore.ttsEngine)
}
const qualityCheck = ref(false)
const noResume = ref(false)
const mergeChapterVideo = ref(false)
const readingsOpen = ref(false)

function levelName(lvl?: number): string {
  return sectionLevelLabel(lvl, chapterNo.value)
}
function levelShort(lvl?: number): string {
  if (lvl === 4) return '按知识点'
  if (lvl === 3) return '按小节'
  return '按节'
}

/**
 * 这几个数每门课记在本机服务里（`/run-settings`），刷新、换页、重开都还在。
 *
 * 以前只在页面内存里：刷新就回到默认值；而且这里监听的是整个课程对象，
 * 任务收尾刷新课程列表时也会被重置——老师刚改的数说没就没了。
 * 现在只在**换课**时初始化：先填产物里声明的口径（没生成过就是默认值），再用保存过的覆盖。
 */
const settingsReady = ref(false)
const settingsSaved = ref('')
let saveTimer = 0

watch(
  () => live.currentCourse?.id,
  async (id) => {
    settingsReady.value = false
    const course = live.currentCourse
    if (!id || !course) return
    const hasPacing = Boolean(course.artifacts?.pacing)
    targetMinutes.value = Math.round((hasPacing ? course.targetMinutes : 0) || 45)
    minKpMinutes.value = typeof course.minKpMinutes === 'number' ? course.minKpMinutes : 1
    sectionMinutes.value = hasPacing && course.sectionMinutes ? course.sectionMinutes : 3
    speechRate.value = Math.round(course.speechRateStandard || 244)
    sectionLevel.value =
      hasPacing && (course.sectionLevel === 2 || course.sectionLevel === 3 || course.sectionLevel === 4)
        ? course.sectionLevel
        : 4
    // 现有音频不是分配的那家合成的（老的晓晓、换过服务商）：下拉回到那家的默认音色，旁边的「现有音频是…」提示要重新生成
    voiceCustom.value = false
    voice.value = pickVoice(providerStore.ttsEngine, course.audioVoice, providerStore.defaultVoice)
    qualityCheck.value = false
    noResume.value = false
    mergeChapterVideo.value = false
    settingsSaved.value = ''
    try {
      const saved = await api.runSettings(id)
      if (live.currentCourse?.id !== id) return          // 取的时候老师已经换了课
      if (saved.targetMinutes) targetMinutes.value = saved.targetMinutes
      if (saved.sectionMinutes) sectionMinutes.value = saved.sectionMinutes
      if (typeof saved.minKpMinutes === 'number') minKpMinutes.value = saved.minKpMinutes
      if (saved.speechRate) speechRate.value = saved.speechRate
      if (saved.sectionLevel === 2 || saved.sectionLevel === 3 || saved.sectionLevel === 4) {
        sectionLevel.value = saved.sectionLevel
      }
      if (saved.voice && (!providerStore.ttsEngine || voiceEngine(saved.voice) === providerStore.ttsEngine)) {
        voiceCustom.value = true
        voice.value = saved.voice
      } else {
        voice.value = pickVoice(providerStore.ttsEngine, course.audioVoice, providerStore.defaultVoice)
      }
      if (saved.qualityCheck !== undefined) qualityCheck.value = saved.qualityCheck
      settingsSaved.value = saved.savedAt ? '已保存' : ''
    } catch {
      /* 后端没有这个接口或暂时连不上：用上面的值，不影响生成 */
    }
    settingsReady.value = true
  },
  { immediate: true },
)

/** 老师在设置里换了语音合成的服务商（或者服务商配置刚从后端取到）：音色换成那家的 */
watch(
  () => providerStore.ttsEngine,
  (engine) => {
    if (!voiceCustom.value && !courseHasMatchingAudio()) {
      voice.value = providerStore.defaultVoice
      return
    }
    voice.value = pickVoice(engine, voice.value, providerStore.defaultVoice)
  },
)

/** 全局默认音色变化时，未单独指定音色且暂无匹配音频的章节自动跟随 */
watch(
  () => providerStore.defaultVoice,
  (def) => {
    if (!voiceCustom.value && !courseHasMatchingAudio()) {
      voice.value = def
    }
  },
)

/** 要合成音频时先看语音合成配好没有，没配好就别发任务，直接说去哪配 */
function ttsBlocked(): boolean {
  if (!providerStore.ttsProblem) return false
  ElMessage.warning(`${providerStore.ttsProblem}，请在「设置 → 模型服务 → 语音合成」中配置`)
  return true
}

/** 改了就存（停手 0.6 秒后），不用另找「保存」按钮 */
function scheduleSaveSettings() {
  if (!settingsReady.value || !live.currentId) return
  window.clearTimeout(saveTimer)
  settingsSaved.value = '保存中…'
  const id = live.currentId
  saveTimer = window.setTimeout(async () => {
    try {
      await api.saveRunSettings(id, {
        targetMinutes: targetMinutes.value || undefined,
        sectionMinutes: sectionMinutes.value || undefined,
        minKpMinutes: kpMode.value ? minKpMinutes.value : undefined,
        speechRate: speechRate.value || undefined,
        sectionLevel: sectionLevel.value,
        voice: voiceCustom.value ? voice.value : undefined,
        qualityCheck: qualityCheck.value,
      })
      if (live.currentId === id) settingsSaved.value = '已保存'
    } catch (error) {
      if (live.currentId === id) settingsSaved.value = ''
      ElMessage.error(`参数保存失败：${error instanceof ApiError ? error.message : String(error)}`)
    }
  }, 600)
}

watch(minKpMinutes, (minVal) => {
  if (!settingsReady.value || !kpMode.value) return
  if (minVal > sectionMinutes.value) sectionMinutes.value = minVal
})

watch(sectionMinutes, (maxVal) => {
  if (!settingsReady.value || !kpMode.value) return
  if (maxVal < minKpMinutes.value) minKpMinutes.value = maxVal
})

watch([targetMinutes, sectionMinutes, minKpMinutes, speechRate, sectionLevel, qualityCheck], () => {
  scheduleSaveSettings()
})

function onVoiceChange(value?: unknown) {
  if (typeof value === 'string') {
    const normalized = normalizeVoiceInput(providerStore.ttsEngine, value)
    if (normalized) voice.value = normalized
  }
  voiceCustom.value = true
  scheduleSaveSettings()
}

function onVoiceCloned(v: ClonedVoice) {
  voice.value = v.id
  voiceCustom.value = true
  scheduleSaveSettings()
}

async function setAsDefaultVoice() {
  const target = voice.value
  if (!target || target === providerStore.defaultVoice || savingDefaultVoice.value) return
  savingDefaultVoice.value = true
  const ok = await providerStore.setDefaultVoice(target)
  savingDefaultVoice.value = false
  if (!ok) {
    ElMessage.error('默认音色保存失败')
    return
  }
  if (!courseHasMatchingAudio()) {
    voiceCustom.value = false
    scheduleSaveSettings()
  }
  ElMessage.success(`已将「${voiceDisplayName(target)}」设为默认音色`)
}

/** 这一门课的原课件。
 *
 *  先用后端记下的「课程 → 源课件」（导入的 PPT 开跑就记；旧版本导入的按同名文件找），
 *  没有记录才退回课件包，而且课件包得真的在。
 *  以前一律用课件包 + 从课名里抠章号：对导入的单个 PPT 点「重跑」，
 *  实际跑的是课件包的第 1 章——跑的是别人的课，还要花钱。
 *  后来课件包不在时还写死了 `data/ppt.zip` 兜底，安装版里起的任务必定「找不到输入文件」。
 */
const pptForRun = computed(() => live.jobSources[live.currentId] || live.source?.zip || '')
const pptIsZip = computed(() => pptForRun.value.toLowerCase().endsWith('.zip'))

const running = computed(() => live.activeJob)
const rendering = computed(() => running.value?.kind === 'render')
const autoRendering = computed(() => rendering.value || live.isRenderPending(courseId.value))
const starting = ref('')

/** 还没有幻灯片画面的章：解析文字并就地把每页渲染成图片（不调模型、不花钱） */
async function renderImages() {
  const id = live.currentId
  if (!id || starting.value || running.value || autoRendering.value) return
  starting.value = 'render'
  try {
    await live.loadJobKinds()
    if (!pptForRun.value) {
      ElMessage.error('未找到本课程的课件，请重新导入')
      return
    }
    if (!(await ensureRenderer('render', pptForRun.value))) return
    const payload: StartJobPayload = {
      kind: 'render',
      courseId: id,
      ppt: pptForRun.value,
      chapter: pptIsZip.value ? chapterNo.value : undefined,
    }
    const job = await live.startJob(payload)
    if (!job) ElMessage.error(`启动失败：${live.error || '未知错误'}`)
  } finally {
    starting.value = ''
  }
}

/** 时长改了没（没有课的时候不算"改过"） */
const dirtyTime = computed(() => {
  const course = live.currentCourse
  if (!course) return false
  const sectionChanged = Math.abs((course.sectionMinutes ?? 0) - Number(sectionMinutes.value)) > 0.05
  // 按知识点分段只有单知识点上限起作用
  if (kpMode.value) return sectionChanged
  return Math.round(course.targetMinutes ?? 0) !== Number(targetMinutes.value) || sectionChanged
})

/** 读音改了：这一页的「朗读稿」跟着变。只换这一个字段，正在改的讲义、讲稿草稿不动 */
async function onReadingsSaved() {
  const id = live.currentId
  const no = live.page?.index
  if (!id || !no) return
  try {
    const fresh = await api.page(id, no)
    if (live.page && live.page.index === no) live.page.speechText = fresh.speechText
  } catch {
    /* 下次翻页会取到 */
  }
}

/** 现有音频的音色和选的不一样：重新生成音频后才换 */
const voiceDirty = computed(() => {
  const current = live.currentCourse?.audioVoice
  return Boolean(current) && current !== voice.value
})

/** 现有讲稿的分组层级和选的不一样（老产物多是按小节分的）：重新生成讲稿后才按新的分 */
const dirtyLevel = computed(() => {
  const course = live.currentCourse
  return Boolean(course?.sectionLevel) && course?.sectionLevel !== sectionLevel.value
})

const hasPendingParams = computed(() => {
  if (voiceDirty.value) return true
  return Boolean(total.value && !preflightOnly.value && (dirtyTime.value || dirtyLevel.value))
})
const genDockTitle = computed(() => {
  if (running.value) return `任务运行中：${running.value.title}`
  if (voiceDirty.value) return '整章生成与参数（音色已改，需重新生成音频）'
  if (total.value && !preflightOnly.value && dirtyTime.value) return '整章生成与参数（时长已改，重新生成讲稿后生效）'
  if (total.value && !preflightOnly.value && dirtyLevel.value) return '整章生成与参数（分段层级已改）'
  return '整章批量生成与时长 / 音色参数'
})

/** 章节号：从课程名里抠（「第5章 数字视频技术与应用」→ 5） */
const chapterNo = computed(() => chapterNumberOf(live.currentCourse?.title))

async function run(kind: string, opts: { withTime?: boolean } = {}) {
  if ((kind === 'full' || kind === 'media' || kind === 'tts') && ttsBlocked()) return
  if (kind === 'video' && live.currentCourse?.hasAudio) {
    const stalePages = live.currentCourse.audioStalePages ?? 0
    const curVoice = live.currentCourse.audioVoice || ''
    const voiceMismatch = Boolean(curVoice && voice.value && curVoice !== voice.value)
    if (stalePages > 0 || voiceMismatch) {
      const reasons: string[] = []
      if (voiceMismatch) {
        const curName = voiceDisplayName(curVoice)
        const nextName = voiceDisplayName(voice.value)
        reasons.push(`现有音频是「${curName}」（与所选「${nextName}」不同）`)
      }
      if (stalePages > 0) {
        reasons.push(`有 ${stalePages} 页讲稿在音频合成后已更新`)
      }
      try {
        await ElMessageBox.confirm(
          `${reasons.join('，且')}。「重新生成视频」不会重新合成音频，只会沿用现有旧音频拼接画面。建议先「重新生成音频」，再合成视频。`,
          '现有音频不是最新',
          { confirmButtonText: '仍只合成视频', cancelButtonText: '取消', type: 'warning' },
        )
      } catch {
        return
      }
    }
  }
  starting.value = kind
  const payload: Record<string, unknown> = { kind, courseId: live.currentId }
  if (kind === 'notes' || kind === 'full' || kind === 'dry-run') {
    // 这门课用哪份课件以后端为准：记录可能是这次打开界面之后才记下的
    await live.loadJobKinds()
    if (!pptForRun.value) {
      starting.value = ''
      ElMessage.error('未找到本课程的课件，请重新导入')
      return
    }
    payload.ppt = pptForRun.value
    // 章节号只对课件包有意义；单个课件文件没有章可挑
    if (pptIsZip.value) payload.chapter = chapterNo.value
  }
  if (kind === 'notes' || kind === 'full') {
    payload.qualityCheck = qualityCheck.value
    if (noResume.value) {
      payload.noResume = true
    } else if ((live.currentCourse?.failedPages ?? 0) > 0) {
      payload.retryFailed = true
    }
    if (opts.withTime) {
      // 输入框被清空时值是 null：不传，让后端用默认值，别把 0 发过去
      if (targetMinutes.value && !kpMode.value) payload.chapterMinutes = Number(targetMinutes.value)
      if (sectionMinutes.value) payload.sectionMinutes = Number(sectionMinutes.value)
      if (speechRate.value) payload.speechRate = Number(speechRate.value)
      payload.sectionLevel = sectionLevel.value
    }
  }
  if (kind === 'full' || kind === 'media' || kind === 'tts') {
    payload.voice = voice.value
  }
  if (kind === 'full' || kind === 'media' || kind === 'video') {
    payload.minKpMinutes = Number(minKpMinutes.value)
    if (mergeChapterVideo.value) {
      payload.mergeChapterVideo = true
      payload.noChapterVideo = false
    } else {
      payload.noChapterVideo = true
    }
  }
  const job = await live.startJob(payload as never)
  starting.value = ''
  if (!job) {
    ElMessage.error(`启动失败：${live.error || '未知错误'}`)
    return
  }
  if (kind === 'full') ElMessage.success(`已开始：${job.title}（讲义 → 音频 → 微课短视频，已完成的部分会复用）`)
  else if (kind === 'media') ElMessage.success(`已开始：${job.title}（音频 → 微课视频，未改动页自动复用）`)
  else ElMessage.success(opts.withTime && targetMinutes.value && !kpMode.value ? `已按 ${targetMinutes.value} 分钟重新生成` : `已开始：${job.title}`)
}

/**
 * 音视频合并按钮的名字跟着产物状态走：还没有视频就是「生成音视频」，
 * 已有成片是「重新生成音视频」，分页片段做了一半是「继续生成音视频」。
 */
const mediaLabel = computed(() => {
  const a = live.currentCourse?.artifacts
  if ((a?.knowledgeVideos ?? 0) > 0 || a?.video) return '重新生成音视频'
  if (a?.clips) return '继续生成音视频'
  return '生成音视频'
})

/** 只重做这一页的音频，并更新成片里对应的片段（其余页不动） */
async function resynthPage() {
  const index = live.page?.index
  if (!index) return
  if (live.notesDirty || live.scriptDirty) {
    ElMessage.warning(live.scriptDirty ? '讲稿尚未保存，请先保存' : '讲义尚未保存，请先保存')
    return
  }
  if (ttsBlocked()) return
  try {
    await ElMessageBox.confirm(
      `将重新合成第 ${index} 页的音频并更新对应视频片段，按用量计费。是否继续？`,
      '重新合成本页',
      { confirmButtonText: '重新合成', cancelButtonText: '取消', type: 'warning' },
    )
  } catch {
    return
  }
  starting.value = 'page'
  const job = await live.startJob({
    kind: 'page', courseId: live.currentId, pages: String(index), voice: voice.value,
    minKpMinutes: Number(minKpMinutes.value),
  } as never)
  starting.value = ''
  if (!job) {
    ElMessage.error(`启动失败：${live.error || '未知错误'}`)
    return
  }
  ElMessage.success(`已开始重新合成第 ${index} 页`)
}

/**
 * 只重新生成这一页的讲义与讲稿，其余页不动。
 * 时长、语速、分组都不传：后端沿用这一章上次生成时的设置（`cli.inherit_pacing_args`），这一页和别的页口径一致。
 * 现有的讲义、讲稿后端开跑前先存进历史版本（`server._backup_before_regen`），生成完不满意能还原。
 */
async function regenPage() {
  const index = live.page?.index
  if (!index) return
  if (live.notesDirty || live.scriptDirty) {
    ElMessage.warning('有未保存的修改，请先保存')
    return
  }
  try {
    await ElMessageBox.confirm(
      `将重新生成第 ${index} 页的讲义与讲稿，按用量计费。现有内容会被覆盖，可在历史版本中还原；本页音频需重新合成。`,
      '重新生成本页讲义与讲稿',
      { confirmButtonText: '重新生成', cancelButtonText: '取消', type: 'warning' },
    )
  } catch {
    return
  }
  starting.value = 'page-notes'
  // 这门课用哪份课件以后端为准（同整章生成）
  await live.loadJobKinds()
  if (!pptForRun.value) {
    starting.value = ''
    ElMessage.error('未找到本课程的课件，请重新导入')
    return
  }
  const payload: StartJobPayload = {
    kind: 'notes',
    courseId: live.currentId,
    ppt: pptForRun.value,
    pages: String(index),
    regenPages: String(index),
    qualityCheck: qualityCheck.value,
  }
  if (pptIsZip.value) payload.chapter = chapterNo.value
  const job = await live.startJob(payload)
  starting.value = ''
  if (!job) {
    ElMessage.error(`启动失败：${live.error || '未知错误'}`)
    return
  }
  ElMessage.success(`已开始重新生成第 ${index} 页的讲义与讲稿`)
}

/** 「重新识别本页」正在跑哪一种；空串 = 没在跑 */
const recognizing = ref<'' | 'extract' | 'vision'>('')

/**
 * 重新取这一页的课件原文。extract = 从课件文件重新读文字层（不花钱）；
 * vision = 读图模型把画面上的字转写出来（计费，先确认）。只换原文，讲义与讲稿不动。
 */
async function refreshRawText(mode: 'extract' | 'vision') {
  const id = live.currentId
  const index = live.page?.index
  if (!id || !index || recognizing.value) return
  if (mode === 'vision') {
    try {
      await ElMessageBox.confirm(
        `将用读图模型识别第 ${index} 页画面上的文字，按用量计费。识别结果会替换本页的课件原文，讲义与讲稿不会改动。`,
        '读图模型识别本页原文',
        { confirmButtonText: '识别', cancelButtonText: '取消', type: 'warning' },
      )
    } catch {
      return
    }
  }
  recognizing.value = mode
  try {
    const payload: { mode: 'extract' | 'vision'; ppt?: string; chapter?: number } = { mode }
    if (mode === 'extract') {
      // 这门课用哪份课件以后端为准（同整章生成）；前端没有就让后端按上次生成的那份找
      await live.loadJobKinds()
      if (pptForRun.value) {
        payload.ppt = pptForRun.value
        if (pptIsZip.value) payload.chapter = chapterNo.value
      }
    }
    const fresh = await api.refreshRawText(id, index, payload)
    // 只换原文这两个字段，正在改的讲义、讲稿草稿不动
    if (live.currentId === id && live.page && live.page.index === index) {
      live.page.rawText = fresh.rawText
      live.page.rawSource = fresh.rawSource
    }
    if (mode === 'vision') {
      ElMessage.success(`已识别第 ${index} 页原文`)
    } else {
      ElMessage.success(`已重新提取第 ${index} 页原文`)
    }
  } catch (error) {
    ElMessage.error(error instanceof ApiError ? error.message : String(error))
  } finally {
    recognizing.value = ''
  }
}

async function stop() {
  if (!running.value) return
  const stopped = await live.stopJob(running.value.id)
  ElMessage.warning(stopped?.note ?? '已请求停止')
}
</script>

<template>
  <div class="editor-shell">
    <!-- 顶部课程工作区栏：与课件页同构，精简多余入口 -->
    <header class="ws-head">
      <div class="ws-head-left">
        <span class="ws-title" :title="workspaceTitle">{{ workspaceTitle }}</span>
        <span v-if="workspaceSub" class="ws-sub" :title="pptFileName">{{ workspaceSub }}</span>
        <span class="chip chip--accent">编辑讲义</span>
      </div>
      <div class="ws-head-actions">
        <el-button size="small" @click="goWorkspace('slides')">
          <AppIcon name="arrow-left" :size="13" /> 返回课件
        </el-button>
      </div>
    </header>

    <div class="editor-page" :class="{ dragging }" :style="{ '--notes-w': `${notesWidth}px` }">
      <!-- 左侧悬浮引导条：页面 / 生成 / AI（默认全收起，点击弹出紧贴引导条的悬浮卡片） -->
      <aside class="guide-dock-col" aria-label="编辑讲义工具引导">
        <div class="guide-dock">
          <button
            type="button"
            class="dock-item"
            :class="{ on: activeDrawer === 'pages' }"
            :aria-pressed="activeDrawer === 'pages'"
            :title="`页面缩略图列表（共 ${total} 页）`"
            @click="openDrawer('pages')"
          >
            <AppIcon name="layout-grid" :size="17" />
            <span>页面</span>
            <span v-if="reviewPageCount" class="dock-dot" :title="`${reviewPageCount} 页待复核`" />
          </button>
          <button
            type="button"
            class="dock-item"
            :class="{ on: activeDrawer === 'gen' }"
            :aria-pressed="activeDrawer === 'gen'"
            :title="genDockTitle"
            @click="openDrawer('gen')"
          >
            <AppIcon name="sliders" :size="17" />
            <span>生成</span>
            <span v-if="running || hasPendingParams" class="dock-dot" :class="{ live: Boolean(running) }" />
          </button>
          <span class="dock-div" aria-hidden="true" />
          <button
            type="button"
            class="dock-item dock-item--ai"
            :class="{ on: activeDrawer === 'ai' }"
            :aria-pressed="activeDrawer === 'ai'"
            title="AI 备课助手（快捷键 Ctrl+J）"
            @click="openDrawer('ai')"
          >
            <AppIcon name="sparkles" :size="17" />
            <span>AI</span>
          </button>
        </div>
      </aside>

      <!-- 左侧唯一悬浮卡片抽屉（零挤压 PPT，且完全不遮挡右侧讲义编辑区） -->
      <aside
        v-if="activeDrawer"
        class="ed-float-drawer"
        :class="`ed-float-drawer--${activeDrawer}`"
        :aria-label="activeDrawer === 'pages' ? '幻灯片列表' : activeDrawer === 'gen' ? '整章生成与参数' : 'AI 备课助手'"
      >
        <!-- 页面抽屉 -->
        <template v-if="activeDrawer === 'pages'">
          <div class="rail-head">
            <span class="panel-label">幻灯片</span>
            <span class="mono num count">{{ total }}</span>
            <button
              v-if="reviewPageCount"
              type="button"
              class="rail-rv-filter num"
              :class="{ on: reviewOnly }"
              :aria-pressed="reviewOnly"
              :title="reviewOnly ? '点击显示全部幻灯片' : `只看 ${reviewPageCount} 页待复核幻灯片`"
              @click="reviewOnly = !reviewOnly"
            >
              <AppIcon name="triangle-alert" :size="11" />
              <span>待复核 {{ reviewPageCount }}</span>
            </button>
            <span class="spacer" />
            <button
              type="button"
              class="rail-collapse"
              title="收起幻灯片列表（Esc）"
              aria-label="收起幻灯片列表"
              @click="closeDrawer"
            >
              <AppIcon name="x" :size="14" />
            </button>
          </div>
          <div class="thumbs">
            <p v-if="!total" class="rail-empty muted">暂无页面</p>
            <template v-for="(g, gi) in groups" :key="`${gi}-${g.section}`">
              <div v-if="g.section" class="group" :title="g.section">{{ g.section }}</div>
              <button
                v-for="row in g.pages"
                :key="row.index"
                type="button"
                class="thumb"
                :class="{ on: row.index === pageNo, 'has-review': (row.review?.length ?? 0) > 0 }"
                @click="go(row.index)"
              >
                <span class="no num">{{ String(row.index).padStart(2, '0') }}</span>
                <span class="sheet">
                  <img
                    v-if="row.imageUrl"
                    class="thumb-img"
                    :src="fileUrl(row.imageUrl)"
                    :alt="`第 ${row.index} 页`"
                    :title="row.topic || `第 ${row.index} 页`"
                    loading="lazy"
                    decoding="async"
                  />
                  <template v-else>
                    <b :title="row.topic || `第 ${row.index} 页`">{{ row.topic || `第 ${row.index} 页` }}</b>
                    <i class="line" />
                    <i class="line short" />
                  </template>
                </span>
                <span class="badges">
                  <span
                    v-if="row.review?.length"
                    class="badge-rv num"
                    :title="row.review.map((f) => `${f.kind}：${f.detail}`).join('\n')"
                  >
                    复核{{ row.review.length > 1 ? row.review.length : '' }}
                  </span>
                  <span v-if="row.usedVision" class="badge-ico" title="已使用视觉模型解析">
                    <AppIcon name="eye" :size="11" />
                  </span>
                  <span v-if="row.severe" class="dot warn" title="超出字数上限 10% 以上" />
                </span>
              </button>
            </template>
          </div>
        </template>

        <!-- 整章生成与参数抽屉（原 PPT 底部大面板完整收纳至此） -->
        <template v-else-if="activeDrawer === 'gen'">
          <div class="rail-head">
            <span class="gen-drawer-title">整章生成与参数</span>
            <span class="spacer" />
            <button
              type="button"
              class="rail-collapse"
              title="收起生成设置（Esc）"
              aria-label="收起生成设置"
              @click="closeDrawer"
            >
              <AppIcon name="x" :size="14" />
            </button>
          </div>
          <div class="gen-drawer-body">
            <section class="gen-card">
              <div class="gen-card-head">
                <span>批量任务</span>
                <template v-if="total && !preflightOnly">
                  <span v-if="dirtyTime" class="chip chip--warn" title="参数已保存；重新生成后才会用到">已修改，未生效</span>
                  <span
                    v-else-if="dirtyLevel"
                    class="chip chip--warn"
                    :title="`重新生成讲稿后${levelName(sectionLevel)}分组`"
                  >现有讲稿{{ levelShort(live.currentCourse?.sectionLevel) }}分组</span>
                  <span v-else class="chip chip--ok">与生成结果一致</span>
                </template>
              </div>
              <el-button
                size="small"
                type="primary"
                class="gen-primary-btn"
                :loading="starting === 'full'"
                :disabled="!!running"
                title="依次生成讲义与讲稿、合成音频、合成视频；未勾选忽略缓存时已完成部分会自动复用"
                @click="run('full', { withTime: true })"
              >
                <AppIcon name="film" :size="13" /> 一键生成到视频<em class="paid">计费</em>
              </el-button>
              <div class="gen-sub-grid">
                <el-button
                  size="small"
                  type="primary"
                  plain
                  :loading="starting === 'notes'"
                  :disabled="!!running"
                  @click="run('notes', { withTime: true })"
                >
                  <AppIcon name="wand" :size="13" />
                  {{ !total || preflightOnly ? '生成讲义讲稿' : '重做讲义讲稿' }}<em class="paid">计费</em>
                </el-button>
                <el-button
                  size="small"
                  type="primary"
                  plain
                  :loading="starting === 'media'"
                  :disabled="!!running || !total || preflightOnly"
                  title="按最新讲稿与所选音色合成音频（未改动页自动复用），并接着合成微课视频"
                  @click="run('media')"
                >
                  <AppIcon name="monitor-play" :size="13" /> {{ mediaLabel }}<em class="paid">计费</em>
                </el-button>
              </div>
              <el-button size="small" class="gen-wide-btn" :disabled="!total || preflightOnly" @click="readingsOpen = true">
                <AppIcon name="languages" :size="13" /> 专有名词与多音字读音表
              </el-button>
            </section>

            <section class="gen-card">
              <div class="gen-card-head">
                <span>分段与时长参数</span>
                <span v-if="kpMode && total && !preflightOnly && live.currentCourse?.time" class="muted num">
                  预计 {{ live.currentCourse.time }}
                </span>
              </div>
              <div class="gen-param-row">
                <span class="rb-key">分段方式</span>
                <el-select v-model="sectionLevel" size="small" class="level-select">
                  <el-option :value="2" :label="levelName(2)" />
                  <el-option :value="3" :label="levelName(3)" />
                  <el-option :value="4" label="按知识点" />
                </el-select>
              </div>
              <div v-if="!kpMode" class="gen-param-row">
                <span class="rb-key">目标时长</span>
                <span class="gen-param-ctl">
                  <el-input-number v-model="targetMinutes" :value-on-clear="45" :min="1" :max="600" size="small" controls-position="right" class="num-w-md" />
                  <span class="rb-unit">分钟</span>
                </span>
              </div>
              <div v-if="kpMode" class="gen-param-row" title="短于此时长的知识点自动并入同节相邻知识点；设为 0 表示不合并">
                <span class="rb-key">单知识点下限</span>
                <span class="gen-param-ctl">
                  <el-input-number v-model="minKpMinutes" :value-on-clear="1" :min="0" :max="30" :step="0.5" size="small" controls-position="right" class="num-w-sm" />
                  <span class="rb-unit">分钟</span>
                </span>
              </div>
              <div class="gen-param-row">
                <span class="rb-key">{{ sectionLevel === 4 ? '单知识点上限' : '单节上限' }}</span>
                <span class="gen-param-ctl">
                  <el-input-number v-model="sectionMinutes" :value-on-clear="3" :min="0.5" :max="120" :step="0.5" size="small" controls-position="right" class="num-w-sm" />
                  <span class="rb-unit">分钟</span>
                </span>
              </div>
              <div class="gen-param-row">
                <span class="rb-key">口播语速</span>
                <span class="gen-param-ctl">
                  <el-input-number v-model="speechRate" :value-on-clear="244" :min="60" :max="600" :step="1" size="small" controls-position="right" class="num-w-sm" />
                  <span class="rb-unit">字/分</span>
                </span>
              </div>
              <div class="gen-voice-block">
                <div class="gen-param-row">
                  <span class="rb-key">语音音色</span>
                  <template v-if="voiceOptions.length">
                    <span class="gen-param-ctl">
                      <el-select
                        v-model="voice"
                        size="small"
                        class="voice-select"
                        :filterable="providerStore.ttsEngine === 'openai'"
                        :allow-create="providerStore.ttsEngine === 'openai'"
                        default-first-option
                        @change="onVoiceChange"
                      >
                        <el-option v-for="v in voiceOptions" :key="v.id" :value="v.id" :label="v.name">
                          <span class="voice-opt">
                            <span>{{ v.name }}</span>
                            <span class="voice-opt-tags">
                              <span v-if="v.cloned" class="voice-opt-clone">我的声音</span>
                              <span v-if="v.id === providerStore.defaultVoice" class="voice-opt-default">默认</span>
                            </span>
                          </span>
                        </el-option>
                      </el-select>
                      <VoicePreviewButton :voice="voice" />
                    </span>
                  </template>
                  <span v-else class="chip chip--warn" :title="providerStore.ttsProblem">未配置语音合成</span>
                </div>
                <div v-if="voiceOptions.length" class="gen-voice-ops">
                  <span v-if="isDefaultVoice" class="chip chip--outline" title="新建或未单独指定音色的章节默认使用此音色">默认音色</span>
                  <el-button
                    v-else
                    size="small"
                    text
                    type="primary"
                    class="voice-default-btn"
                    :loading="savingDefaultVoice"
                    @click="setAsDefaultVoice"
                  >设为默认</el-button>
                  <el-button
                    v-if="providerStore.ttsEngine === 'qwen' && providerStore.ttsReady"
                    size="small"
                    text
                    class="voice-clone-btn"
                    title="录制或上传 10~20 秒清晰人声，复刻为个人专属音色"
                    @click="cloneOpen = true"
                  >
                    <AppIcon name="mic" :size="13" /> 复刻声音
                  </el-button>
                  <span
                    v-if="voiceDirty"
                    class="chip chip--warn"
                    :title="`重新生成音频后换成${voiceDisplayName(voice)}`"
                  >现有音频：{{ voiceDisplayName(live.currentCourse?.audioVoice) }}</span>
                </div>
              </div>
              <span v-if="settingsSaved" class="saved-hint">{{ settingsSaved }}</span>
            </section>

            <section class="gen-card">
              <div class="gen-card-head"><span>高级选项</span></div>
              <el-checkbox
                v-model="mergeChapterVideo"
                size="small"
                title="勾选后除按知识点微课短视频外，额外合并一份整章单文件 video.mp4"
              >
                同时合并整章单文件视频
              </el-checkbox>
              <el-checkbox v-model="qualityCheck" size="small">生成后执行质量检查</el-checkbox>
              <el-checkbox v-model="noResume" size="small" title="忽略已生成的讲义与讲稿缓存，强制全部重新生成">忽略缓存强制重算</el-checkbox>
              <p class="gen-micro-note">
                <template v-if="minKpMinutes > 0">
                  默认按知识点生成独立微课（≥{{ minKpMinutes }}分钟独立成片，&lt;{{ minKpMinutes }}分钟并入同节相邻知识点）。
                </template>
                <template v-else>
                  默认按知识点独立成片（不合并短知识点）。
                </template>
              </p>
            </section>
          </div>
        </template>

        <!-- AI 备课助手抽屉 -->
        <AiAssistantDrawer v-else-if="activeDrawer === 'ai'" embedded @close="closeDrawer" />
      </aside>

    <!-- 中：超大完整幻灯片 + 动态任务进度条 + 合并极简单行底栏 -->
    <main class="stage-col">
      <div class="stage" @wheel="onStageWheel">
        <!-- 没有逐页数据：合并文本抽取与画面渲染为一个免费入口，完成后即可直接看 PPT -->
        <div v-if="!total" class="no-data">
          <span class="no-data-icon"><AppIcon name="presentation" :size="22" /></span>
          <h2>{{ autoRendering ? '正在自动渲染课件画面…' : '这一章还没有页面' }}</h2>
          <p v-if="autoRendering">
            正在后台抽取文字并渲染每页幻灯片画面，不调用模型、不花钱，完成后将自动显示。
          </p>
          <p v-else>
            点击「解析并渲染画面」：一次性抽取每页文字并渲染幻灯片画面，不调用模型、不花钱。
            完成后即可逐页浏览，再决定要不要生成讲义与讲稿。
          </p>
          <el-button
            v-if="autoRendering"
            type="primary"
            loading
            disabled
          >
            正在自动渲染画面…
          </el-button>
          <el-button
            v-else
            type="primary"
            :loading="starting === 'render'"
            :disabled="!!running"
            @click="renderImages"
          >
            解析并渲染画面
          </el-button>
          <p v-if="running && !rendering" class="muted">有任务正在运行，结束后再开始</p>
        </div>
        <img
          v-else-if="page?.imageUrl"
          class="slide-img"
          :src="fileUrl(page.imageUrl)"
          :alt="`第 ${pageNo} 页渲染图`"
        />
        <div v-else class="slide-text-card">
          <div class="stc-head">
            <span class="chip chip--accent num">第 {{ pageNo }} / {{ total }} 页</span>
            <span v-if="page?.section && page.section !== '未编号' && stripSectionPrefix(page.section)" class="stc-sec" :title="page.section">{{ stripSectionPrefix(page.section) }}</span>
            <span class="spacer" />
            <span v-if="autoRendering" class="chip chip--accent">正在自动渲染 PPT 画面…</span>
            <span v-else class="chip chip--outline">课件文字预览</span>
          </div>
          <h2 class="stc-title" :title="page?.topic || `第 ${pageNo} 页`">
            {{ page?.topic || `第 ${pageNo} 页` }}
          </h2>
          <div class="stc-body" @wheel="onCardWheel">
            <p v-if="live.pageLoading && !page" class="muted">加载中</p>
            <pre v-else-if="page?.rawText?.trim()" class="stc-raw">{{ page.rawText }}</pre>
            <p v-else class="muted">本页未提取到文字内容（可能为封面或纯图片页）</p>
          </div>
          <div class="stc-foot">
            <el-button v-if="autoRendering" size="small" loading disabled>
              正在自动渲染画面，完成后自动显示…
            </el-button>
            <el-button v-else size="small" :loading="starting === 'render'" :disabled="!!running" @click="renderImages">
              <AppIcon name="presentation" :size="13" /> 解析并渲染画面
            </el-button>
          </div>
        </div>
      </div>

      <!-- 仅在有任务运行时动态显示紧凑进度条，空闲时不占高度 -->
      <div v-if="running" class="rb-live">
        <span class="chip chip--accent">{{ running.title }}</span>
        <span class="mono live-stage">{{ running.progress.stage || '启动中' }}</span>
        <span class="num live-pages">
          {{ running.progress.done ?? 0 }}/{{ running.progress.total ?? '?' }} 页
        </span>
        <span
          v-if="(running.promptTokens ?? 0) + (running.completionTokens ?? 0) > 0"
          class="num live-cost"
        >{{ formatCount(running.promptTokens ?? 0) }} 输入 · {{ formatCount(running.completionTokens ?? 0) }} 输出</span>
        <el-progress
          :percentage="running.progress.percent ?? 0"
          :stroke-width="6"
          :show-text="false"
          style="flex: 1; min-width: 80px"
        />
        <el-button size="small" @click="stop">停止</el-button>
      </div>
      <p v-for="j in live.otherJobs" :key="j.id" class="other-job muted">
        另一门课正在运行：{{ j.courseId }} · {{ j.title }}
        <span v-if="j.progress.total" class="num">{{ j.progress.done ?? 0 }}/{{ j.progress.total }}</span>
      </p>

      <audio
        v-if="pageAudioUrl"
        ref="pageAudioEl"
        class="hidden-audio"
        :src="pageAudioUrl"
        preload="none"
        @timeupdate="onPageAudioTime"
        @ended="stopPageAudio"
      />

      <!-- 合并后的极简单行底栏：翻页 + 试听本页 + 核心指标与状态 -->
      <div class="stage-foot">
        <div class="pager-pill">
          <button
            type="button"
            class="pg-btn"
            title="上一页（← / 滚轮上）"
            aria-label="上一页"
            :disabled="pageNo <= 1"
            @click="go(pageNo - 1)"
          >
            <AppIcon name="chevron-left" :size="14" />
          </button>
          <button
            type="button"
            class="pg-num num"
            :class="{ on: activeDrawer === 'pages' }"
            title="点击打开或收起幻灯片列表"
            @click="openDrawer('pages')"
          >
            <b>{{ pageNo }}</b><span class="muted"> / {{ total }}</span>
          </button>
          <button
            type="button"
            class="pg-btn"
            title="下一页（→ / 滚轮下）"
            aria-label="下一页"
            :disabled="total ? pageNo >= total : true"
            @click="go(pageNo + 1)"
          >
            <AppIcon name="chevron-right" :size="14" />
          </button>
        </div>

        <el-button
          v-if="pageAudioUrl"
          size="small"
          round
          :type="pageAudioPlaying ? 'primary' : 'default'"
          :plain="pageAudioPlaying"
          @click="togglePageAudio"
        >
          <AppIcon :name="pageAudioPlaying ? 'pause' : 'volume'" :size="13" />
          {{ pageAudioPlaying ? `暂停 ${formatDuration(pageAudioTime)}` : '试听本页' }}
        </el-button>

        <span v-if="currentRow?.pageKind && currentRow.pageKind !== 'content'" class="chip chip--outline sf-kind">
          {{ currentRow.pageKindLabel }}
        </span>

        <div v-if="page" class="sf-metrics">
          <span v-if="preflightOnly" class="sf-m">原文 <b class="num">{{ page.textChars ?? 0 }}</b></span>
          <span class="sf-m">讲义 <b class="num">{{ page.notesChars ?? 0 }}</b></span>
          <span class="sf-m">讲稿 <b class="num">{{ page.chars ?? 0 }}</b><em class="num">/{{ page.budget ?? 0 }}字</em></span>
          <span class="sf-m">时长 <b class="num">{{ formatDuration(page.seconds ?? 0) }}</b></span>
          <span v-if="page.usedVision" class="chip chip--outline sf-tag" title="本页已使用视觉模型解析">视觉</span>
          <span v-else-if="page.needsVision" class="chip chip--outline sf-tag" title="本页包含图片，建议视觉模型解析">需视觉</span>
          <span v-if="preflightOnly" class="chip chip--warn">未生成讲义</span>
          <span
            v-else
            class="chip"
            :class="page.severe ? 'chip--danger' : page.over ? 'chip--warn' : 'chip--ok'"
            :title="`字幕 ${page.subtitles ?? 0} 条 · ${whereLabel || page.topic || ''}`"
          >
            {{ page.severe ? '超出 10%+' : page.over ? '略超' : '正常' }}
          </span>
        </div>
      </div>
    </main>

    <!-- 可拖动的分隔线：拖它改讲义宽度（键盘 ← → 也行） -->
    <div
      class="splitter"
      :class="{ on: dragging }"
      role="separator"
      aria-orientation="vertical"
      :aria-valuenow="Math.round(notesWidth)"
      :aria-valuemin="NOTES_MIN"
      tabindex="0"
      title="调整讲义宽度"
      @mousedown="startDrag"
      @keydown.left.prevent="nudgeNotes(40)"
      @keydown.right.prevent="nudgeNotes(-40)"
    >
      <span class="grip"></span>
    </div>

    <!-- 右：讲义（可编辑，占满高度）。没有页时说明"还没有讲义"，别给一个空编辑框 -->
    <aside class="notes-col">
      <div v-if="!total && !page" class="notes-empty">
        <span class="notes-empty-ico"><AppIcon name="file" :size="22" /></span>
        <p>暂无讲义</p>
      </div>
      <template v-else>
        <div class="ed-head">
          <div class="ed-tabs" role="tablist" aria-label="本页内容">
            <button type="button" role="tab" :aria-selected="tab === 'notes'" class="ed-tab" :class="{ on: tab === 'notes' }" @click="tab = 'notes'">讲义</button>
            <button type="button" role="tab" :aria-selected="tab === 'speech'" class="ed-tab" :class="{ on: tab === 'speech' }" @click="tab = 'speech'">讲稿</button>
            <button type="button" role="tab" :aria-selected="tab === 'subtitle'" class="ed-tab" :class="{ on: tab === 'subtitle' }" @click="tab = 'subtitle'">字幕</button>
            <button type="button" role="tab" :aria-selected="tab === 'raw'" class="ed-tab" :class="{ on: tab === 'raw' }" @click="tab = 'raw'">课件原文</button>
          </div>
          <span class="spacer" />
          <button
            v-if="(tab === 'notes' && !notesPreview) || (tab === 'speech' && (page?.speechFile || page?.script))"
            type="button"
            class="ed-ai-btn"
            title="在 AI 助手中整页改写当前页（预览对比后一键写回）"
            @click="askCurrentPageWithAi('rewrite')"
          >
            <AppIcon name="wand" :size="12" />
            <span>AI 改写本页</span>
          </button>
          <div v-if="tab === 'notes'" class="ed-mode" role="group" aria-label="讲义视图">
            <button type="button" :class="{ on: !notesPreview }" :aria-pressed="!notesPreview" @click="notesPreview = false">编辑</button>
            <button type="button" :class="{ on: notesPreview }" :aria-pressed="notesPreview" @click="notesPreview = true">预览</button>
          </div>
        </div>

        <template v-if="tab === 'notes'">
          <ul v-if="reviewItems.length" class="ed-review">
            <li v-for="(r, i) in reviewItems" :key="r.id ?? i">
              <span class="chip chip--warn">{{ r.kind }}</span>
              <span class="ed-review-text">{{ r.detail }}</span>
              <el-button v-if="r.id" size="small" text :loading="markingReview === r.id" @click="resolveReview(r.id)">标记已复核</el-button>
            </li>
          </ul>
          <!-- 划词局部 AI 精修条（讲义） -->
          <div v-if="!notesPreview && inlineSel?.target === 'notes'" class="inline-ai-bar">
            <div class="iab-head">
              <span class="iab-title">
                <AppIcon name="sparkles" :size="12" />
                局部 AI 精修 · 已选 {{ inlineSel.text.trim().length }} 字
              </span>
              <div class="iab-chips">
                <button
                  v-for="act in INLINE_QUICK_ACTIONS"
                  :key="act.label"
                  type="button"
                  class="iab-chip"
                  :disabled="inlineBusy"
                  @click="runInlineEdit(act.prompt)"
                >
                  {{ act.label }}
                </button>
              </div>
              <button type="button" class="iab-close" title="收起" @click="clearInlineEdit">
                <AppIcon name="x" :size="13" />
              </button>
            </div>
            <div class="iab-input-row">
              <input
                v-model="inlineInstruction"
                type="text"
                class="iab-input"
                placeholder="输入自定义指令，如「改成引导式过渡」「补公式含义」…"
                :disabled="inlineBusy"
                @keydown.enter.prevent="runInlineEdit()"
              />
              <el-button size="small" type="primary" :loading="inlineBusy" @click="runInlineEdit()">精修</el-button>
            </div>
            <div v-if="inlinePreview" class="iab-preview">
              <div class="iab-prev-lbl">
                <span>AI 替换预览（可直接微调）</span>
                <span v-if="inlineCostCny > 0" class="muted num">¥{{ inlineCostCny.toFixed(4) }}</span>
              </div>
              <textarea v-model="inlinePreview" class="iab-prev-area" rows="4" />
              <div class="iab-prev-ops">
                <el-button size="small" @click="inlinePreview = ''">取消</el-button>
                <el-button size="small" :loading="inlineBusy" @click="runInlineEdit()">重新生成</el-button>
                <el-button size="small" type="primary" @click="acceptInlineReplacement">采纳替换</el-button>
              </div>
            </div>
          </div>
          <textarea
            v-if="!notesPreview"
            v-model="live.notesDraft"
            class="editor-area"
            spellcheck="false"
            placeholder="# 小节标题&#10;- 要点&#10;> AI 补充：…（划选任意文字可呼出局部 AI 精修）"
            @input="live.notesDirty = true"
            @mouseup="captureInlineSelection('notes', $event)"
            @keyup="captureInlineSelection('notes', $event)"
            @select="captureInlineSelection('notes', $event)"
          />
          <div v-else class="preview">
            <template v-for="(b, i) in blocks" :key="i">
              <h3 v-if="b.kind === 'heading'">{{ b.text }}</h3>
              <p v-else-if="b.kind === 'paragraph'" class="p">{{ b.text }}</p>
              <p v-else-if="b.kind === 'bullet'" class="bullet"><i /><span>{{ b.text }}</span></p>
              <blockquote v-else-if="b.kind === 'extra'" class="extra">
                <span class="extra-tag">不计入视频</span>
                <span>{{ b.text }}</span>
              </blockquote>
              <blockquote v-else class="ai">
                <span class="ai-tag">AI 补充</span>
                <span>{{ b.text }}</span>
              </blockquote>
            </template>
          </div>
          <!-- 历史版本：备份一直在磁盘上（.work/notes-backup），支持先预览内容再还原 -->
          <details v-if="live.history?.revisions?.length" class="history">
            <summary>
              <AppIcon name="history" :size="13" />
              <span>历史版本 · {{ live.history.revisions.length }}</span>
              <AppIcon name="chevron-down" :size="13" class="hist-chev" />
            </summary>
            <ul class="rev-list">
              <li v-for="rev in live.history.revisions" :key="rev.name">
                <div class="rev-row">
                  <span class="mono num">{{ rev.at }}</span>
                  <span class="muted">{{ rev.chars }} 字 · {{ rev.kb }} KB</span>
                  <span class="spacer" />
                  <el-button
                    v-if="rev.text !== undefined"
                    size="small"
                    text
                    @click="previewNoteRev = previewNoteRev === rev.name ? '' : rev.name"
                  >
                    {{ previewNoteRev === rev.name ? '收起' : '预览' }}
                  </el-button>
                  <el-button size="small" text type="primary" :loading="live.saving" @click="restore(rev.name)">
                    还原
                  </el-button>
                </div>
                <pre v-if="previewNoteRev === rev.name" class="rev-preview">{{ rev.text || '（空）' }}</pre>
              </li>
            </ul>
          </details>
          <div class="ed-foot">
            <el-checkbox v-if="page?.script" v-model="syncScript" size="small">同步更新讲稿</el-checkbox>
            <span class="spacer" />
            <span v-if="live.notesDirty" class="chip chip--warn">未保存</span>
            <span v-else-if="live.lastSaved && !live.lastSaved.unchanged" class="chip chip--ok">已保存</span>
            <!-- 只预检过的章没有整章讲义，单做一页会让别的页只剩课件原文：这时不给这个按钮 -->
            <el-button
              v-if="total && !preflightOnly"
              size="small"
              :loading="starting === 'page-notes'"
              :disabled="!!running || live.notesDirty || live.scriptDirty"
              @click="regenPage"
            >
              重新生成本页<em class="paid">计费</em>
            </el-button>
            <el-button size="small" type="primary" :loading="live.saving" :disabled="!live.notesDirty" @click="saveNotes">
              保存讲义
            </el-button>
          </div>
        </template>

        <template v-else-if="tab === 'speech'">
          <pre v-if="!page?.speechFile && !page?.script" class="readonly">本页暂无讲稿</pre>
          <template v-else>
            <!-- 划词局部 AI 精修条（口播讲稿） -->
            <div v-if="inlineSel?.target === 'script'" class="inline-ai-bar">
              <div class="iab-head">
                <span class="iab-title">
                  <AppIcon name="sparkles" :size="12" />
                  局部 AI 精修 · 已选 {{ inlineSel.text.trim().length }} 字
                </span>
                <div class="iab-chips">
                  <button
                    v-for="act in INLINE_QUICK_ACTIONS"
                    :key="act.label"
                    type="button"
                    class="iab-chip"
                    :disabled="inlineBusy"
                    @click="runInlineEdit(act.prompt)"
                  >
                    {{ act.label }}
                  </button>
                </div>
                <button type="button" class="iab-close" title="收起" @click="clearInlineEdit">
                  <AppIcon name="x" :size="13" />
                </button>
              </div>
              <div class="iab-input-row">
                <input
                  v-model="inlineInstruction"
                  type="text"
                  class="iab-input"
                  placeholder="输入自定义改稿要求，如「去掉学术腔」「补课堂提问」…"
                  :disabled="inlineBusy"
                  @keydown.enter.prevent="runInlineEdit()"
                />
                <el-button size="small" type="primary" :loading="inlineBusy" @click="runInlineEdit()">精修</el-button>
              </div>
              <div v-if="inlinePreview" class="iab-preview">
                <div class="iab-prev-lbl">
                  <span>口播讲稿替换预览（可直接微调）</span>
                  <span v-if="inlineCostCny > 0" class="muted num">¥{{ inlineCostCny.toFixed(4) }}</span>
                </div>
                <textarea v-model="inlinePreview" class="iab-prev-area" rows="4" />
                <div class="iab-prev-ops">
                  <el-button size="small" @click="inlinePreview = ''">取消</el-button>
                  <el-button size="small" :loading="inlineBusy" @click="runInlineEdit()">重新生成</el-button>
                  <el-button size="small" type="primary" @click="acceptInlineReplacement">采纳替换</el-button>
                </div>
              </div>
            </div>
            <textarea
              v-model="live.scriptDraft"
              class="editor-area"
              spellcheck="false"
              placeholder="本页口播讲稿（划选任意句子可呼出局部 AI 精修）"
              @input="live.scriptDirty = true"
              @mouseup="captureInlineSelection('script', $event)"
              @keyup="captureInlineSelection('script', $event)"
              @select="captureInlineSelection('script', $event)"
            />
            <details v-if="page?.speechText" class="history">
              <summary>
                <AppIcon name="volume" :size="13" />
                <span>朗读稿</span>
                <AppIcon name="chevron-down" :size="13" class="hist-chev" />
              </summary>
              <p class="speech-text">{{ page.speechText }}</p>
            </details>
            <details v-if="live.scriptHistory?.revisions?.length" class="history">
              <summary>
                <AppIcon name="history" :size="13" />
                <span>历史版本 · {{ live.scriptHistory.revisions.length }}</span>
                <AppIcon name="chevron-down" :size="13" class="hist-chev" />
              </summary>
              <ul class="rev-list">
                <li v-for="rev in live.scriptHistory.revisions" :key="rev.name">
                  <div class="rev-row">
                    <span class="mono num">{{ rev.at }}</span>
                    <span class="muted">{{ rev.chars }} 字 · {{ rev.kb }} KB</span>
                    <span class="spacer" />
                    <el-button
                      v-if="rev.text !== undefined"
                      size="small"
                      text
                      @click="previewScriptRev = previewScriptRev === rev.name ? '' : rev.name"
                    >
                      {{ previewScriptRev === rev.name ? '收起' : '预览' }}
                    </el-button>
                    <el-button size="small" text type="primary" :loading="live.saving" @click="restoreScript(rev.name)">
                      还原
                    </el-button>
                  </div>
                  <pre v-if="previewScriptRev === rev.name" class="rev-preview">{{ rev.text || '（空）' }}</pre>
                </li>
              </ul>
            </details>
            <div class="ed-foot">
              <span class="num">{{ page?.chars ?? 0 }}<template v-if="page?.budget"> / {{ page.budget }}</template> 字</span>
              <el-button v-if="pageAudioUrl" size="small" text type="primary" @click="togglePageAudio">
                <AppIcon :name="pageAudioPlaying ? 'pause' : 'volume'" :size="13" />
                {{ pageAudioPlaying ? '暂停' : '试听本页' }}
              </el-button>
              <span class="spacer" />
              <span v-if="live.scriptDirty" class="chip chip--warn">未保存</span>
              <span v-else-if="live.scriptSaved && !live.scriptSaved.unchanged && (live.scriptSaved.audioStale ?? live.scriptSaved.hasAudio)" class="chip chip--warn">音频需重新合成</span>
              <span v-else-if="live.scriptSaved && !live.scriptSaved.unchanged" class="chip chip--ok">已保存</span>
              <el-button size="small" :loading="starting === 'page'" :disabled="!!running || live.notesDirty || live.scriptDirty" @click="resynthPage">
                重新合成本页<em class="paid">计费</em>
              </el-button>
              <el-button size="small" type="primary" :loading="live.saving" :disabled="!live.scriptDirty" @click="saveScript">
                保存讲稿
              </el-button>
            </div>
          </template>
        </template>

        <template v-else-if="tab === 'subtitle'">
          <ul v-if="page?.cues?.length" class="subs">
            <li v-for="(cue, i) in page.cues" :key="i">
              <span class="mono at">{{ formatDuration(cue.start) }}</span>
              <span>{{ cue.text }}</span>
            </li>
          </ul>
          <p v-else class="pad muted">本页暂无字幕</p>
        </template>

        <template v-else>
          <pre class="readonly">{{ page?.rawText?.trim() ? page.rawText : '本页暂无提取文字' }}</pre>
          <div class="ed-foot">
            <span class="num">课件原文 {{ rawCharCount }} 字</span>
            <span v-if="page?.rawSource === 'vision'" class="chip chip--outline">读图识别</span>
            <span class="spacer" />
            <span v-if="preflightOnly && page?.rawSource !== 'vision'" class="muted">课件文字层提取</span>
            <el-dropdown
              v-if="total"
              trigger="click"
              placement="top-end"
              :disabled="!!running || !!recognizing"
              @command="refreshRawText"
            >
              <el-button size="small" :loading="!!recognizing" :disabled="!!running">
                重新识别本页 <AppIcon name="chevron-down" :size="12" />
              </el-button>
              <template #dropdown>
                <el-dropdown-menu>
                  <el-dropdown-item command="extract">从课件文件提取</el-dropdown-item>
                  <el-dropdown-item command="vision" :disabled="!page?.imageUrl">读图模型识别</el-dropdown-item>
                </el-dropdown-menu>
              </template>
            </el-dropdown>
          </div>
        </template>
      </template>
    </aside>

    </div>

    <ReadingsDialog v-if="live.currentId" v-model="readingsOpen" :course-id="live.currentId" :voice="voice" @saved="onReadingsSaved" />
    <VoiceCloneDialog v-model="cloneOpen" @created="onVoiceCloned" />
  </div>
</template>

<style scoped>
.editor-shell {
  container-type: inline-size;
  container-name: editor-shell;
  display: flex;
  flex-direction: column;
  height: 100%;
  min-height: 0;
  min-width: 0;
  overflow: hidden;
  background: var(--bg-app);
}

/* 顶部工作区栏：与课程页顶栏同构（左侧折叠按钮 + 课程名，中间切换胶囊） */
.ws-head {
  flex: 0 0 auto;
  min-height: var(--h-topbar);
  display: flex;
  align-items: center;
  gap: var(--sp-3);
  padding: 8px var(--sp-5);
  border-bottom: 1px solid var(--border);
  background: var(--bg-surface);
}

.ws-head-left {
  display: flex;
  align-items: center;
  gap: 10px;
  min-width: 0;
  flex: 1 1 0;
}

.ws-title {
  font-size: var(--fs-lg);
  font-weight: 700;
  color: var(--text-1);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.ws-sub {
  color: var(--text-3);
  font-size: var(--fs-sm);
  max-width: 240px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.ws-head-center {
  flex: 0 0 auto;
  display: flex;
  align-items: center;
  justify-content: center;
}

.ws-head-actions {
  flex: 1 1 0;
  min-width: 0;
  display: flex;
  align-items: center;
  justify-content: flex-end;
  gap: 8px;
}

.ws-head-actions :deep(.el-button > span) {
  display: inline-flex;
  align-items: center;
  gap: 5px;
}

.side-toggle {
  flex: 0 0 auto;
  min-width: 30px;
  height: 30px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 5px;
  padding: 0;
  border: 1px solid var(--border);
  border-radius: var(--r-btn);
  background: var(--bg-elevated);
  color: var(--text-2);
  font-size: var(--fs-sm);
  font-weight: 500;
  white-space: nowrap;
  cursor: pointer;
  transition: background-color var(--dur-fast), border-color var(--dur-fast), color var(--dur-fast);
}

.side-toggle.collapsed {
  padding: 0 9px;
}

.side-toggle:hover {
  background: var(--bg-subtle);
  border-color: var(--border-strong);
  color: var(--text-1);
}

.side-toggle.on {
  background: var(--accent-weak);
  border-color: color-mix(in srgb, var(--accent) 32%, var(--border));
  color: var(--accent);
}

.cmd-tabs {
  display: inline-flex;
  align-items: center;
  gap: 3px;
  padding: 3px;
  border: 1px solid var(--border);
  border-radius: var(--r-pill);
  background: var(--bg-app);
  box-shadow: inset 0 1px 2px rgb(0 0 0 / 4%);
}

.cmd-tab {
  flex: 0 0 auto;
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 5px 12px;
  border: 0;
  border-radius: var(--r-pill);
  background: transparent;
  color: var(--text-2);
  font-size: var(--fs-sm);
  font-weight: 500;
  line-height: 18px;
  white-space: nowrap;
  cursor: pointer;
  transition: color var(--dur-fast), background-color var(--dur-fast), box-shadow var(--dur-fast);
}

.cmd-tab:hover {
  color: var(--text-1);
  background: color-mix(in srgb, var(--bg-subtle) 75%, transparent);
}

.cmd-tab.on {
  background: var(--accent-btn-bg);
  color: var(--accent-btn-text);
  font-weight: 600;
  box-shadow: var(--shadow-1);
}

.cmd-tab.on:hover {
  background: var(--accent-btn-hover);
  color: var(--accent-btn-text);
}

/* 左侧悬浮引导条 + 超大 PPT 舞台 + 可拖拽分隔线 + 宽敞讲义编辑器 */
.editor-page {
  position: relative;
  flex: 1;
  display: grid;
  grid-template-columns: 70px minmax(0, 1fr) 12px var(--notes-w, 460px);
  gap: 0;
  padding: var(--sp-3) var(--sp-4) var(--sp-3) 0;
  min-height: 0;
  min-width: 0;
  overflow: hidden;
  background: var(--bg-app);
}

/* 拖动中：别把界面文字一起选中 */
.editor-page.dragging {
  user-select: none;
  cursor: col-resize;
}

/* ---------------------------------------------------------------- 左侧悬浮引导胶囊（与课件页同构） */

.guide-dock-col {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  padding: 12px 0 12px 10px;
  z-index: 35;
}

.guide-dock {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 6px;
  padding: 8px 6px;
  border: 1px solid var(--border);
  border-radius: 16px;
  background: var(--bg-dock);
  backdrop-filter: blur(10px);
  box-shadow: 0 10px 28px rgba(17, 24, 21, 0.08), 0 1px 3px rgba(17, 24, 21, 0.05);
}

:global(.dark) .guide-dock {
  box-shadow: 0 12px 32px rgba(0, 0, 0, 0.45), 0 0 0 1px rgba(255, 255, 255, 0.05);
}

.dock-item {
  position: relative;
  width: 48px;
  height: 50px;
  padding: 0;
  border: 0;
  border-radius: 11px;
  background: transparent;
  color: var(--text-2);
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 3px;
  font-size: 11px;
  font-weight: 500;
  cursor: pointer;
  transition: background-color var(--dur-fast), color var(--dur-fast), box-shadow var(--dur-fast);
}

.dock-item:hover {
  background: var(--bg-subtle);
  color: var(--text-1);
}

.dock-item.on {
  background: var(--accent-weak);
  color: var(--accent);
  font-weight: 700;
  box-shadow: inset 0 0 0 1px color-mix(in srgb, var(--accent) 24%, transparent);
}

.dock-item--ai {
  color: var(--accent);
}

.dock-item--ai:hover {
  background: var(--accent-weak);
  color: var(--accent);
}

.dock-item--ai.on {
  background: var(--accent-btn-bg);
  color: var(--accent-btn-text);
  box-shadow: none;
}

.dock-div {
  width: 26px;
  height: 1px;
  background: var(--border);
  margin: 2px 0;
}

.dock-dot {
  position: absolute;
  top: 7px;
  right: 8px;
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: var(--warn-fill);
  box-shadow: 0 0 0 1.5px var(--bg-surface);
}

.dock-dot.live {
  background: var(--accent-fill);
}

/* ---------------------------------------------------------------- 左侧悬浮卡片抽屉（页面 / 生成 / AI） */

.ed-float-drawer {
  position: absolute;
  top: 12px;
  bottom: 12px;
  left: 76px;
  z-index: 30;
  width: min(360px, calc(100cqw - 96px));
  display: flex;
  flex-direction: column;
  min-height: 0;
  border: 1px solid var(--border-strong);
  border-radius: var(--r-card);
  background: var(--bg-surface);
  box-shadow: 0 18px 46px rgba(17, 24, 21, 0.16), 0 2px 8px rgba(17, 24, 21, 0.06);
  overflow: hidden;
}

.ed-float-drawer--pages {
  width: min(296px, calc(100cqw - 96px));
}

:global(.dark) .ed-float-drawer {
  box-shadow: 0 20px 52px rgba(0, 0, 0, 0.56), 0 0 0 1px rgba(255, 255, 255, 0.06);
}

.gen-drawer-title {
  font-size: var(--fs-md);
  font-weight: 700;
  color: var(--text-1);
}

.gen-drawer-body {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding: 12px 14px 16px;
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.gen-card {
  display: flex;
  flex-direction: column;
  gap: 9px;
  padding: 12px;
  border: 1px solid var(--border);
  border-radius: var(--r-panel);
  background: var(--bg-elevated);
}

.gen-card-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  font-size: var(--fs-xs);
  font-weight: 700;
  color: var(--text-2);
}

.gen-primary-btn,
.gen-wide-btn {
  width: 100%;
  margin-left: 0 !important;
}

.gen-sub-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 8px;
}

.gen-sub-grid :deep(.el-button) {
  width: 100%;
  margin-left: 0;
}

.gen-param-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  font-size: var(--fs-xs);
}

.gen-param-row .rb-key {
  flex: 0 0 auto;
  white-space: nowrap;
}

.gen-param-ctl {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
}

.gen-voice-block {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.gen-voice-block .voice-select {
  width: 152px;
}

.gen-voice-ops {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: flex-end;
  gap: 6px;
}

.gen-micro-note {
  margin: 2px 0 0;
  color: var(--text-3);
  font-size: 11px;
  line-height: 1.5;
}

/* ---------------------------------------------------------------- 合并后的极简单行底栏 */

.stage-foot {
  flex: 0 0 auto;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px 10px;
  padding: 6px 10px;
  border: 1px solid var(--border);
  border-radius: var(--r-panel);
  background: var(--bg-surface);
  box-shadow: var(--shadow-1);
}

.pager-pill {
  flex: 0 0 auto;
  display: inline-flex;
  align-items: center;
  gap: 1px;
  padding: 2px;
  border: 1px solid var(--btn-border);
  border-radius: var(--r-pill);
  background: var(--btn-bg);
  box-shadow: var(--shadow-btn);
}

.pg-btn {
  width: 24px;
  height: 22px;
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

.pg-btn:hover:not(:disabled) {
  background: var(--bg-subtle);
  color: var(--text-1);
}

.pg-btn:disabled {
  opacity: 0.36;
  cursor: not-allowed;
}

.pg-num {
  display: inline-flex;
  align-items: baseline;
  gap: 2px;
  height: 22px;
  padding: 0 8px;
  border: 0;
  border-radius: var(--r-pill);
  background: transparent;
  color: var(--text-1);
  font-size: 12px;
  white-space: nowrap;
  cursor: pointer;
  transition: background-color var(--dur-fast), color var(--dur-fast);
}

.pg-num:hover,
.pg-num.on {
  background: var(--bg-subtle);
  color: var(--accent);
}

.sf-kind,
.sf-tag {
  flex: 0 0 auto;
}

.sf-metrics {
  margin-left: auto;
  display: inline-flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px 10px;
  font-size: 12px;
  color: var(--text-3);
}

.sf-m {
  white-space: nowrap;
}

.sf-m b {
  color: var(--text-1);
  font-weight: 600;
}

.sf-m em {
  font-style: normal;
  color: var(--text-3);
}

/* ---------------------------------------------------------------- 分隔条（卡片间距内的柔光拖柄） */

.splitter {
  position: relative;
  display: flex;
  align-items: center;
  justify-content: center;
  cursor: col-resize;
  background: transparent;
  outline: none;
}

.splitter .grip {
  position: relative;
  width: 4px;
  height: 44px;
  border-radius: var(--r-pill);
  background: var(--border-strong);
  opacity: 0.55;
  transition: background-color var(--dur-fast), transform var(--dur-fast), opacity var(--dur-fast);
}

.splitter:hover .grip,
.splitter:focus-visible .grip,
.splitter.on .grip {
  background: var(--accent);
  opacity: 1;
  transform: scaleY(1.14);
}

.splitter:focus-visible {
  box-shadow: inset 0 0 0 2px var(--accent-weak);
  border-radius: var(--r-xs);
}

/* ---------------------------------------------------------------- 左：分镜缩略图轨 */

.rail {
  display: flex;
  flex-direction: column;
  min-width: 0;
  min-height: 0;
  margin-right: var(--sp-3);
  overflow: hidden;
  border: 1px solid var(--border);
  border-radius: var(--r-card);
  background: var(--bg-surface);
  box-shadow: var(--shadow-1);
  transition: opacity var(--dur-fast) var(--ease), margin-right var(--dur) var(--ease);
}

.editor-page.rail-off .rail {
  margin-right: 0;
  border-width: 0;
  box-shadow: none;
  opacity: 0;
  pointer-events: none;
  visibility: hidden;
}

.rail-head {
  flex: 0 0 auto;
  min-height: 44px;
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 8px 10px 8px 12px;
  border-bottom: 1px solid var(--border);
  background: var(--bg-elevated);
}

.rail-head .panel-label {
  padding: 0;
}

.count {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-width: 24px;
  padding: 1px 7px;
  border-radius: var(--r-pill);
  background: var(--bg-subtle);
  color: var(--text-2);
  font-size: 11px;
  font-weight: 600;
  line-height: 16px;
}

.rail-rv-filter {
  display: inline-flex;
  align-items: center;
  gap: 3px;
  padding: 1px 7px;
  border: 1px solid color-mix(in srgb, var(--warn-fill) 36%, var(--border));
  border-radius: var(--r-pill);
  background: var(--warn-weak);
  color: var(--warn);
  font-size: 11px;
  font-weight: 700;
  line-height: 16px;
  white-space: nowrap;
  cursor: pointer;
  transition: background-color var(--dur-fast), border-color var(--dur-fast), color var(--dur-fast);
}

.rail-rv-filter:hover {
  border-color: var(--warn-fill);
}

.rail-rv-filter.on {
  background: var(--warn-fill);
  border-color: var(--warn-fill);
  color: #2b1d07;
}

.rail-collapse {
  width: 24px;
  height: 24px;
  flex: 0 0 auto;
  display: grid;
  place-items: center;
  padding: 0;
  border: 1px solid transparent;
  border-radius: var(--r-chip);
  background: transparent;
  color: var(--text-2);
  cursor: pointer;
  transition: background-color var(--dur-fast), border-color var(--dur-fast), color var(--dur-fast);
}

.rail-collapse:hover {
  border-color: var(--border);
  background: var(--bg-elevated);
  color: var(--text-1);
}

.thumbs {
  flex: 1;
  min-height: 0;
  overflow: auto;
  padding: 6px 8px 16px;
}

.group {
  position: sticky;
  top: 0;
  z-index: 2;
  margin: 8px 0 4px;
  padding: 4px 6px;
  border-bottom: 1px solid color-mix(in srgb, var(--border) 70%, transparent);
  border-radius: var(--r-xs) var(--r-xs) 0 0;
  background: color-mix(in srgb, var(--bg-surface) 94%, transparent);
  backdrop-filter: blur(6px);
  color: var(--text-2);
  font-size: 11px;
  font-weight: 700;
  letter-spacing: 0.02em;
  line-height: 1.4;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.group:first-child {
  margin-top: 0;
}

.thumb {
  position: relative;
  display: flex;
  align-items: center;
  gap: 8px;
  width: 100%;
  margin-bottom: 4px;
  padding: 6px 8px;
  border: 1px solid var(--border);
  border-radius: var(--r-btn);
  background: var(--bg-surface);
  text-align: left;
  cursor: pointer;
  transition: border-color var(--dur-fast), background-color var(--dur-fast), box-shadow var(--dur-fast);
}

.thumb:hover {
  border-color: var(--border-strong);
  background: var(--bg-elevated);
}

.thumb.on {
  border-color: var(--accent);
  background: color-mix(in srgb, var(--accent) 10%, var(--bg-surface));
  box-shadow: 0 0 0 1px color-mix(in srgb, var(--accent) 24%, transparent);
}

.thumb.on::before {
  content: '';
  position: absolute;
  left: 0;
  top: 6px;
  bottom: 6px;
  width: 3px;
  border-radius: 0 2px 2px 0;
  background: var(--accent);
}

.thumb .no {
  flex: 0 0 18px;
  text-align: right;
  color: var(--text-3);
  font-size: 11px;
  font-weight: 600;
}

.thumb.on .no {
  color: var(--accent);
  font-weight: 700;
}

.thumb .sheet {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 3px;
}

/* 真缩略图：按 4:3 显示（和课件一致），左边对齐；标题走 title 悬停看全 */
.thumb .thumb-img {
  display: block;
  width: 68px;
  height: 51px;
  object-fit: contain;
  object-position: left center;
  border: 1px solid var(--border);
  border-radius: var(--r-xs);
  background: #fff;
  box-shadow: var(--shadow-1);
}

.thumb.on .thumb-img {
  border-color: color-mix(in srgb, var(--accent) 45%, var(--border));
}

.thumb .sheet b {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--text-1);
  font-size: var(--fs-sm);
  font-weight: 600;
}

.thumb .line {
  display: block;
  height: 3px;
  border-radius: 2px;
  background: var(--border);
}

.thumb .line.short {
  width: 60%;
}

.thumb.has-review:not(.on) {
  border-color: color-mix(in srgb, var(--warn-fill) 42%, var(--border));
  background: color-mix(in srgb, var(--warn-weak) 45%, var(--bg-surface));
}

.thumb .badges {
  flex: 0 0 auto;
  display: flex;
  flex-direction: column;
  align-items: flex-end;
  gap: 4px;
  color: var(--text-3);
}

.thumb .badge-rv {
  padding: 1px 5px;
  border-radius: var(--r-xs);
  background: var(--warn-weak);
  color: var(--warn);
  font-size: 10px;
  font-weight: 700;
  line-height: 15px;
  white-space: nowrap;
}

.thumb .badge-ico {
  display: inline-flex;
  color: var(--text-3);
}

.thumb .dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
}

.thumb .dot.warn {
  background: var(--warn-fill);
}

.thumb .dot.danger {
  background: var(--danger-fill);
}

.rail-empty {
  padding: 16px 10px;
  font-size: var(--fs-sm);
  line-height: 1.8;
  text-align: center;
}

/* ---------------------------------------------------------------- 中：影院画廊舞台 + 控制底座 */

.stage-col {
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
  min-width: 0;
  min-height: 0;
}

/* 影院画廊舞台：**整页可见**——深沉画廊底色衬出 4:3 白底 PPT，等比缩放不裁不滚，与「课件」页舞台同构 */
.stage {
  flex: 1;
  min-height: 0;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: var(--sp-4) var(--sp-5);
  border: 1px solid color-mix(in srgb, var(--border-strong) 45%, #000);
  border-radius: var(--r-card);
  background-color: var(--bg-stage);
  background-image: radial-gradient(ellipse at 50% 42%, rgba(255, 255, 255, 0.04), transparent 72%);
  box-shadow: inset 0 1px 0 rgb(255 255 255 / 6%), var(--shadow-2);
  overflow: hidden;
}

.slide-img {
  max-width: 100%;
  max-height: 100%;
  width: auto;
  height: auto;
  object-fit: contain;
  border: 1px solid rgba(255, 255, 255, 0.1);
  border-radius: var(--r-panel);
  box-shadow: 0 22px 54px rgba(0, 0, 0, 0.48), 0 4px 14px rgba(0, 0, 0, 0.28);
  background: #fff;
}

.hidden-audio {
  display: none;
}

/* 免渲染预检的课件原文预览卡：保持高对比宣纸卡面 */
.slide-text-card {
  width: min(760px, 100%);
  max-height: 100%;
  height: 100%;
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: 18px 22px 14px;
  border: 1px solid var(--border);
  border-radius: var(--r-card);
  background: var(--bg-surface);
  box-shadow: 0 22px 54px rgba(0, 0, 0, 0.42), 0 4px 12px rgba(0, 0, 0, 0.22);
  min-height: 0;
}

.stc-head {
  display: flex;
  align-items: center;
  gap: 8px;
  flex: 0 0 auto;
  min-width: 0;
  padding-bottom: 10px;
  border-bottom: 1px solid var(--border);
}

.stc-sec {
  flex: 0 1 auto;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--text-3);
  font-size: var(--fs-sm);
}

.stc-title {
  margin: 0;
  flex: 0 0 auto;
  color: var(--text-1);
  font-size: var(--fs-lg);
  font-weight: 700;
  line-height: 1.4;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.stc-body {
  flex: 1;
  min-height: 0;
  overflow: auto;
  padding: 14px 16px;
  border-radius: var(--r-btn);
  background: var(--bg-elevated);
  border: 1px solid var(--border);
}

.stc-raw {
  margin: 0;
  color: var(--text-1);
  font-family: inherit;
  font-size: var(--fs-md);
  line-height: 1.85;
  white-space: pre-wrap;
  word-break: break-word;
}

.stc-foot {
  flex: 0 0 auto;
  display: flex;
  align-items: center;
  gap: 6px;
  padding-top: 2px;
  color: var(--text-3);
  font-size: var(--fs-xs);
}

/* 「这一章还没有生成过」：把动作说清楚，别给一堆 0 */
.no-data {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 10px;
  max-width: 460px;
  padding: 28px 24px;
  border: 1px solid var(--border);
  border-radius: var(--r-card);
  background: var(--bg-surface);
  box-shadow: 0 22px 54px rgba(0, 0, 0, 0.42), 0 4px 12px rgba(0, 0, 0, 0.22);
  text-align: center;
  color: var(--text-2);
}

.no-data-icon {
  width: 44px;
  height: 44px;
  display: grid;
  place-items: center;
  border-radius: var(--r-card);
  border: 1px solid var(--border);
  background: var(--accent-weak);
  color: var(--accent);
}

.no-data h2 {
  margin: 0;
  font-size: var(--fs-lg);
  color: var(--text-1);
}

.no-data p {
  margin: 0;
  font-size: var(--fs-md);
  line-height: 1.7;
}

/* ---------------------------------------------------------------- 翻页控制条（与「课件」页同构） */

.controls {
  flex: 0 0 auto;
  display: flex;
  align-items: center;
  gap: 10px;
  min-width: 0;
  padding: 7px 12px;
  border: 1px solid var(--border);
  border-radius: var(--r-panel);
  background: var(--bg-surface);
  box-shadow: var(--shadow-1);
}

.ctrl-transport {
  flex: 0 0 auto;
  display: inline-flex;
  align-items: center;
  gap: 4px;
}

.controls :deep(.el-button) {
  flex-shrink: 0;
}

.controls :deep(.el-button + .el-button) {
  margin-left: 0;
}

.controls :deep(.el-button > span) {
  display: inline-flex;
  align-items: center;
  gap: 5px;
}

.where {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: var(--fs-md);
}

.where-pg {
  display: inline-flex;
  align-items: baseline;
  gap: 2px;
}

.where .topic {
  color: var(--text-2);
}

/* ---------------------------------------------------------------- 底部控制台 */

.under {
  flex: 0 0 auto;
  min-width: 0;
  border: 1px solid var(--border);
  border-radius: var(--r-panel);
  background: var(--bg-surface);
  box-shadow: var(--shadow-1);
  overflow: hidden;
}

.metrics-line {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px 10px;
  flex-wrap: wrap;
  padding: 6px 12px;
  border-bottom: 1px solid var(--border);
  background: var(--bg-elevated);
  font-size: var(--fs-xs);
  color: var(--text-3);
}

.metrics-items {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 5px;
  min-width: 0;
  flex: 1 1 auto;
}

.metrics-line .m {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 2px 8px;
  border: 1px solid var(--border);
  border-radius: var(--r-chip);
  background: var(--bg-surface);
  line-height: 18px;
  white-space: nowrap;
}

.metrics-line .m em {
  font-style: normal;
  color: var(--text-3);
}

.metrics-line .m b {
  color: var(--text-1);
  font-weight: 600;
  font-variant-numeric: tabular-nums;
}

.runbar {
  display: flex;
  flex-direction: column;
  gap: 8px;
  min-width: 0;
  padding: 8px 12px 10px;
}

.rb-actions {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 7px 8px;
}

.rb-actions :deep(.el-button + .el-button) {
  margin-left: 0;
}

.rb-actions :deep(.el-button > span),
.metrics-line :deep(.el-button > span) {
  display: inline-flex;
  align-items: center;
  gap: 5px;
}

.paid {
  margin-left: 4px;
  padding: 0 5px;
  border-radius: var(--r-xs);
  background: var(--bg-subtle);
  color: var(--text-2);
  font-size: 10px;
  font-style: normal;
  line-height: 16px;
}

:deep(.el-button--primary:not(.is-plain)) .paid {
  background: color-mix(in srgb, var(--accent-btn-text) 16%, transparent);
  color: var(--accent-btn-text);
}

:deep(.el-button--primary.is-plain) .paid {
  background: var(--bg-subtle);
  color: var(--text-3);
}

:deep(.el-button--primary.is-plain:hover) .paid {
  background: var(--bg-sunken);
  color: var(--text-2);
}

.params-toggle {
  margin-left: auto;
  flex: 0 0 auto;
  min-height: var(--h-ctl-sm);
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 0 10px;
  border: 1px solid var(--border);
  border-radius: var(--r-btn);
  background: var(--bg-elevated);
  color: var(--text-1);
  font-size: var(--fs-xs);
  font-weight: 600;
  line-height: 1;
  white-space: nowrap;
  cursor: pointer;
  transition: background-color var(--dur-fast), border-color var(--dur-fast), color var(--dur-fast);
}

.params-toggle:hover {
  border-color: var(--border-strong);
  background: var(--bg-subtle);
}

.params-toggle.on {
  border-color: var(--accent);
  background: color-mix(in srgb, var(--accent) 12%, var(--bg-surface));
  color: var(--accent);
}

.param-dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--ok-fill);
  flex: 0 0 auto;
}

.param-dot.warn {
  background: var(--warn-fill);
}

.rb-micro-hint {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 4px 12px;
  padding: 0 2px;
  color: var(--text-3);
  font-size: var(--fs-xs);
  line-height: 1.5;
}

.rb-micro-text {
  min-width: 0;
}

.merge-chap-chk {
  margin-right: 0;
  height: 22px;
}

.merge-chap-chk :deep(.el-checkbox__label) {
  color: var(--text-3);
  font-size: var(--fs-xs);
}

.rb-expand-enter-active,
.rb-expand-leave-active {
  transition: opacity 150ms var(--ease), transform 150ms var(--ease);
}

.rb-expand-enter-from,
.rb-expand-leave-to {
  opacity: 0;
  transform: translateY(-4px);
}

.rb-params {
  display: flex;
  flex-direction: column;
  gap: 7px;
  min-width: 0;
  padding: 9px 12px;
  border: 1px solid var(--border);
  border-radius: var(--r-panel);
  background: var(--bg-elevated);
  font-size: var(--fs-sm);
  color: var(--text-2);
}

.rb-row {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 7px 14px;
  min-width: 0;
}

/* 标签、输入框、单位绑在一起换行，单位不会单独掉到下一行 */
.rb-pair {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  white-space: nowrap;
}

.rb-pair--voice {
  flex-wrap: wrap;
}

.rb-ico {
  color: var(--text-3);
  flex: 0 0 auto;
}

.rb-label {
  font-weight: 600;
  color: var(--text-1);
}

.rb-key {
  font-weight: 500;
  color: var(--text-2);
}

.rb-unit {
  color: var(--text-3);
  font-size: var(--fs-xs);
}

.num-w-md {
  width: 92px;
}

.num-w-sm {
  width: 82px;
}

.voice-select {
  width: 182px;
}

.voice-default-btn {
  padding: 0 6px;
  margin-left: 0;
}

.level-select {
  width: 146px;
}

.rb-checks {
  display: inline-flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}

.rb-checks :deep(.el-checkbox) {
  margin-right: 0;
  height: 24px;
}

.rb-status {
  margin-left: auto;
  display: inline-flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
}

.saved-hint {
  color: var(--text-3);
  font-size: var(--fs-xs);
  white-space: nowrap;
}

.rb-live {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
  padding: 8px 12px;
  border: 1px solid color-mix(in srgb, var(--accent) 28%, var(--border));
  border-radius: var(--r-btn);
  background: var(--accent-weak);
  color: var(--text-1);
  font-size: var(--fs-sm);
}

.rb-live .chip--accent {
  background: var(--bg-surface);
  border: 1px solid color-mix(in srgb, var(--accent) 32%, transparent);
}

.live-stage {
  color: var(--text-1);
  font-weight: 600;
}

.live-pages,
.live-cost {
  color: var(--text-2);
}

.other-job {
  margin: 0;
  font-size: var(--fs-xs);
}

/* ---------------------------------------------------------------- 右：讲义 / 讲稿编辑区（温润纸面，与「课件」页右栏同构） */

.notes-col {
  display: flex;
  flex-direction: column;
  min-width: 0;
  min-height: 0;
  border: 1px solid var(--border);
  border-radius: var(--r-card);
  background: var(--bg-surface);
  box-shadow: var(--shadow-1);
  overflow: hidden;
}

.notes-empty {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 10px;
  height: 100%;
  padding: 24px;
  text-align: center;
  color: var(--text-3);
}

.notes-empty-ico {
  width: 44px;
  height: 44px;
  display: grid;
  place-items: center;
  border-radius: var(--r-card);
  border: 1px solid var(--border);
  background: var(--bg-elevated);
  color: var(--text-3);
}

.notes-empty p {
  margin: 0;
  max-width: 260px;
  line-height: 1.8;
  font-size: var(--fs-sm);
}

.ed-head {
  flex: 0 0 auto;
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  padding: 8px 10px;
  border-bottom: 1px solid var(--border);
  background: var(--bg-elevated);
}

.ed-tabs {
  display: inline-flex;
  align-items: center;
  gap: 2px;
  padding: 2px;
  border: 1px solid var(--border);
  border-radius: var(--r-pill);
  background: var(--bg-app);
}

.ed-tab {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 3px 9px;
  border: 0;
  border-radius: var(--r-pill);
  background: transparent;
  color: var(--text-2);
  font-size: var(--fs-sm);
  font-weight: 500;
  white-space: nowrap;
  cursor: pointer;
  transition: background-color var(--dur-fast), color var(--dur-fast), box-shadow var(--dur-fast);
}

.ed-tab:hover {
  color: var(--text-1);
}

.ed-tab.on {
  background: var(--bg-surface);
  color: var(--accent);
  font-weight: 600;
  box-shadow: var(--shadow-1);
}

.ed-mode {
  display: inline-flex;
  align-items: center;
  gap: 2px;
  padding: 3px;
  border: 0;
  border-radius: var(--r-pill);
  background: var(--bg-subtle);
  flex: 0 0 auto;
}

.ed-mode button {
  padding: 3px 8px;
  border: 0;
  border-radius: var(--r-pill);
  background: transparent;
  color: var(--text-2);
  font-size: var(--fs-xs);
  font-weight: 500;
  white-space: nowrap;
  cursor: pointer;
  transition: background-color var(--dur-fast), color var(--dur-fast), box-shadow var(--dur-fast);
}

.ed-mode button:hover {
  color: var(--text-1);
}

.ed-mode button.on {
  background: var(--bg-surface);
  color: var(--text-1);
  font-weight: 600;
  box-shadow: 0 1px 2px rgba(17, 24, 21, 0.08);
}

.editor-area {
  flex: 1;
  min-height: 0;
  padding: 18px 20px;
  border: 0;
  background: var(--bg-surface);
  color: var(--text-1);
  font-family: inherit;
  font-size: var(--fs-md);
  line-height: 1.88;
  letter-spacing: 0.01em;
  caret-color: var(--accent);
  resize: none;
  outline: none;
}

.editor-area::placeholder {
  color: var(--text-3);
}

.readonly {
  flex: 1;
  min-height: 0;
  margin: 0;
  padding: 18px 20px;
  overflow: auto;
  color: var(--text-1);
  font-family: inherit;
  font-size: var(--fs-md);
  line-height: 1.88;
  white-space: pre-wrap;
  word-break: break-word;
}

.preview {
  flex: 1;
  min-height: 0;
  padding: 18px 20px 24px;
  overflow: auto;
}

.preview h3 {
  margin: 18px 0 9px;
  padding-bottom: 6px;
  border-bottom: 1px solid var(--border);
  color: var(--text-1);
  font-size: var(--fs-lg);
  font-weight: 700;
  line-height: 1.45;
}

.preview h3:first-child {
  margin-top: 0;
}

.preview .p,
.preview .bullet {
  margin: 8px 0;
  color: var(--text-1);
  font-size: var(--fs-md);
  line-height: 1.88;
}

.preview .bullet {
  display: flex;
  align-items: flex-start;
  gap: 9px;
}

.preview .bullet i {
  flex: 0 0 6px;
  width: 6px;
  height: 6px;
  margin-top: 10px;
  border-radius: 50%;
  background: var(--accent);
}

.preview blockquote {
  display: flex;
  align-items: flex-start;
  gap: 10px;
  margin: 12px 0;
  padding: 11px 14px;
  border-left: 3px solid var(--accent-fill);
  border-radius: 0 var(--r-btn) var(--r-btn) 0;
  background: var(--accent-weak);
  color: var(--text-1);
  font-size: var(--fs-md);
  line-height: 1.78;
}

.preview blockquote.extra {
  border-left-color: var(--border-strong);
  background: var(--bg-elevated);
  color: var(--text-2);
}

.preview .ai-tag,
.preview .extra-tag {
  flex: 0 0 auto;
  margin-top: 2px;
  padding: 1px 7px;
  height: 20px;
  border-radius: var(--r-xs);
  font-size: 11px;
  font-weight: 600;
  line-height: 18px;
  white-space: nowrap;
}

.preview .ai-tag {
  background: var(--accent-weak);
  color: var(--accent);
}

.preview .extra-tag {
  border: 1px solid var(--border-strong);
  background: var(--bg-subtle);
  color: var(--text-2);
}

/* 历史版本 / 朗读稿：默认收着，展开后是一行一条的还原列表 */
.history {
  flex: 0 0 auto;
  margin: 0 14px 10px;
  border: 1px solid var(--border);
  border-radius: var(--r-btn);
  background: var(--bg-elevated);
  font-size: var(--fs-sm);
  color: var(--text-2);
}

.history summary {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 7px 10px;
  cursor: pointer;
  list-style: none;
  color: var(--text-2);
  font-weight: 600;
}

.history summary::-webkit-details-marker {
  display: none;
}

.history summary:hover {
  color: var(--text-1);
}

.hist-chev {
  margin-left: auto;
  color: var(--text-3);
  transition: transform var(--dur-fast) var(--ease);
}

.history[open] .hist-chev {
  transform: rotate(180deg);
}

/* 本页待复核：列在讲义编辑框顶上，改完就地标已复核 */
.ed-review {
  flex: 0 0 auto;
  max-height: 28%;
  overflow: auto;
  margin: 0;
  padding: 9px 14px;
  list-style: none;
  display: flex;
  flex-direction: column;
  gap: 7px;
  border-bottom: 1px solid var(--border);
  background: var(--warn-weak);
  font-size: var(--fs-sm);
  line-height: 1.55;
}

.ed-review li {
  display: flex;
  align-items: flex-start;
  gap: 8px;
}

.ed-review .chip {
  flex: 0 0 auto;
}

.ed-review-text {
  flex: 1;
  min-width: 0;
  color: var(--text-1);
  overflow-wrap: anywhere;
}

.ed-review .el-button {
  flex: 0 0 auto;
}

.rev-list {
  margin: 0;
  padding: 4px 10px 8px;
  border-top: 1px solid var(--border);
  list-style: none;
  max-height: 240px;
  overflow: auto;
}

.rev-list li {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 5px 0;
  border-bottom: 1px solid var(--border);
}

.rev-row {
  display: flex;
  align-items: center;
  gap: 8px;
}

.rev-preview {
  margin: 0;
  max-height: 160px;
  overflow: auto;
  padding: 8px 10px;
  border: 1px solid var(--border);
  border-radius: var(--r-xs);
  background: var(--bg-surface);
  color: var(--text-1);
  font-family: inherit;
  font-size: var(--fs-xs);
  line-height: 1.65;
  white-space: pre-wrap;
  word-break: break-word;
}

.rev-list li:last-child {
  border-bottom: 0;
}

.speech-text {
  margin: 0;
  padding: 9px 12px 11px;
  border-top: 1px solid var(--border);
  color: var(--text-2);
  font-size: var(--fs-md);
  line-height: 1.78;
  white-space: pre-wrap;
}

.subs {
  flex: 1;
  min-height: 0;
  margin: 0;
  padding: 12px 16px;
  overflow: auto;
  list-style: none;
}

.subs li {
  display: flex;
  align-items: flex-start;
  gap: 10px;
  padding: 8px 6px;
  border-bottom: 1px solid var(--border);
  border-radius: var(--r-xs);
  color: var(--text-1);
  font-size: var(--fs-md);
  line-height: 1.75;
  transition: background-color var(--dur-fast);
}

.subs li:hover {
  background: var(--bg-elevated);
}

.subs .at {
  flex: 0 0 auto;
  margin-top: 2px;
  padding: 1px 6px;
  border: 1px solid var(--border);
  border-radius: var(--r-xs);
  background: var(--bg-subtle);
  color: var(--text-2);
  font-size: 11px;
  font-weight: 600;
  line-height: 18px;
}

.ed-foot {
  flex: 0 0 auto;
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  padding: 9px 14px;
  border-top: 1px solid var(--border);
  background: var(--bg-elevated);
  color: var(--text-2);
  font-size: var(--fs-sm);
}

.ed-foot :deep(.el-button + .el-button) {
  margin-left: 0;
}

.pad {
  padding: 16px;
}

/* 容器宽度 ≤1200px：把讲义列限制在容器宽度的 38% 给幻灯片留足空间。 */
@container editor-shell (max-width: 1200px) {
  .editor-page {
    grid-template-columns: 70px minmax(0, 1fr) 12px min(var(--notes-w, 460px), 38cqw);
  }
}

/* 容器更窄（≤880px）才上下排：讲义挪到下面占满宽度，分隔线不适用。 */
@container editor-shell (max-width: 880px) {
  .ws-head {
    flex-wrap: wrap;
    row-gap: 8px;
  }

  .ws-head-left {
    flex: 1 1 auto;
  }

  .ws-head-actions {
    flex: 0 0 auto;
  }

  .editor-page {
    grid-template-columns: 64px minmax(0, 1fr);
    grid-template-rows: minmax(420px, 1fr) minmax(240px, 42%);
    row-gap: var(--sp-3);
    overflow: auto;
  }

  .splitter {
    display: none;
  }

  .notes-col {
    grid-column: 2 / -1;
  }
}

.voice-clone-btn {
  padding: 0 6px;
  margin-left: 0;
}

.voice-clone-btn :deep(span) {
  display: inline-flex;
  align-items: center;
  gap: 3px;
}

.voice-opt-tags {
  display: inline-flex;
  align-items: center;
  gap: 4px;
}

.voice-opt-clone {
  font-size: 11px;
  padding: 0 5px;
  line-height: 17px;
  border-radius: var(--r-chip);
  background: var(--accent-weak);
  color: var(--accent);
  font-weight: 600;
}

.ed-ai-btn {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 3px 9px;
  border: 1px solid color-mix(in srgb, var(--accent) 40%, var(--border));
  border-radius: var(--r-pill);
  background: var(--accent-soft);
  color: var(--accent);
  font-size: 11.5px;
  font-weight: 500;
  cursor: pointer;
  white-space: nowrap;
}

.ed-ai-btn:hover {
  background: var(--accent);
  color: #fff;
}

.inline-ai-bar {
  flex: 0 0 auto;
  margin: 8px 12px 0;
  padding: 8px 10px;
  border: 1px solid color-mix(in srgb, var(--accent) 45%, var(--border));
  border-radius: var(--r-card);
  background: color-mix(in srgb, var(--accent-soft) 55%, var(--bg-surface));
  display: flex;
  flex-direction: column;
  gap: 7px;
}

.iab-head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
}

.iab-title {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  font-size: 11.5px;
  font-weight: 600;
  color: var(--accent);
}

.iab-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
  margin-left: 2px;
}

.iab-chip {
  padding: 2px 7px;
  border: 1px solid var(--border);
  border-radius: var(--r-pill);
  background: var(--bg-surface);
  color: var(--text-1);
  font-size: 11px;
  cursor: pointer;
}

.iab-chip:hover:not(:disabled) {
  border-color: var(--accent);
  color: var(--accent);
}

.iab-close {
  margin-left: auto;
  width: 22px;
  height: 22px;
  border: 0;
  border-radius: var(--r-sm);
  background: transparent;
  color: var(--text-2);
  display: grid;
  place-items: center;
  cursor: pointer;
}

.iab-close:hover {
  background: var(--bg-hover);
  color: var(--text-1);
}

.iab-input-row {
  display: flex;
  align-items: center;
  gap: 6px;
}

.iab-input {
  flex: 1;
  min-width: 0;
  padding: 5px 8px;
  border: 1px solid var(--border);
  border-radius: var(--r-sm);
  background: var(--bg-surface);
  color: var(--text-1);
  font: inherit;
  font-size: 12px;
}

.iab-input:focus {
  outline: none;
  border-color: var(--accent);
}

.iab-preview {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding-top: 6px;
  border-top: 1px dashed var(--border);
}

.iab-prev-lbl {
  display: flex;
  align-items: center;
  justify-content: space-between;
  font-size: 11px;
  font-weight: 600;
  color: var(--text-2);
}

.iab-prev-area {
  width: 100%;
  box-sizing: border-box;
  padding: 7px 8px;
  border: 1px solid var(--border);
  border-radius: var(--r-sm);
  background: var(--bg-surface);
  color: var(--text-1);
  font: inherit;
  font-size: 12.5px;
  line-height: 1.6;
  resize: vertical;
}

.iab-prev-ops {
  display: flex;
  justify-content: flex-end;
  gap: 6px;
}
</style>
