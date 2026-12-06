<script setup lang="ts">
/** 右侧可停靠/可拉宽「AI 备课共创助手」抽屉：支持 `@` 自由提问、讲稿/讲义改写预览落盘、出题草稿入库、快捷切模型与个人提示词模板库。 */
import { computed, nextTick, reactive, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'

import AppIcon from '@/components/AppIcon.vue'
import MentionComposer from '@/components/assistant/MentionComposer.vue'
import type {
  AssistantDraftQuestion,
  AssistantMessage,
  AssistantMode,
  AssistantScriptDraft,
  ExerciseStylePreset,
  PromptTemplate,
  QuestionType,
  RewriteTarget,
} from '@/api/client'
import { detectExerciseIntent, detectRewriteIntent } from '@/lib/assistantIntent'
import { EXERCISE_STYLE_OPTIONS, exerciseStyleLabel } from '@/lib/exerciseStyle'
import { useAssistantStore } from '@/stores/assistant'
import { useLiveStore } from '@/stores/live'
import { useProviderStore } from '@/stores/providers'

const props = withDefaults(
  defineProps<{
    /** 内嵌到课件页 / 编辑讲义页的左侧单抽屉中：占满容器，不显示右侧拖拽条与停靠切换 */
    embedded?: boolean
    /** 场景提示：editor（编辑讲义页）使用更紧凑、聚焦本页改稿的空态卡片 */
    context?: 'default' | 'editor'
    /** 作为独立工作区模块时启用顶栏拖拽换位与一键放大 */
    draggablePanel?: boolean
    maximized?: boolean
  }>(),
  { embedded: false, context: 'default', draggablePanel: false, maximized: false },
)

const emit = defineEmits<{
  close: []
  'drag-start': [event: MouseEvent]
  'toggle-maximize': []
}>()

function onHeadMouseDown(event: MouseEvent) {
  if (!props.draggablePanel) return
  const target = event.target as HTMLElement | null
  if (target?.closest('button, input, a, select')) return
  emit('drag-start', event)
}

function onHeadDblClick(event: MouseEvent) {
  if (!props.draggablePanel) return
  const target = event.target as HTMLElement | null
  if (target?.closest('button, input, a, select')) return
  emit('toggle-maximize')
}

const assistant = useAssistantStore()
const live = useLiveStore()
const providers = useProviderStore()
const router = useRouter()

const scrollEl = ref<HTMLElement | null>(null)
const drawerEl = ref<HTMLElement | null>(null)
const dragging = ref(false)
const importFileInput = ref<HTMLInputElement | null>(null)

/** 记录每条消息里哪些草稿（题目或改写页）处于取消勾选状态（key = `${msgId}:${draftId}`） */
const uncheckedMap = reactive<Record<string, boolean>>({})
/** 记录哪些草稿题展开了参考答案与解析 */
const expandedDraftMap = reactive<Record<string, boolean>>({})
/** 记录哪些改写卡片展开了原文对比 */
const showBeforeMap = reactive<Record<string, boolean>>({})
/** 记录老师在改写卡片里手动微调后的正文（key = `${msgId}:${draftId}`） */
const editedRewriteMap = reactive<Record<string, string>>({})
/** 改写讲义时是否勾选同步更新口播讲稿 */
const syncScriptOnApply = reactive<Record<string, boolean>>({})
/** 记录哪些已发送消息展开了完整 `@` 引用列表 / 来源列表 */
const expandedMsgMentions = reactive<Record<string, boolean>>({})
const expandedMsgSources = reactive<Record<string, boolean>>({})

/* ------------------------------------------------------------ 提示词模板库弹窗状态 */
const tplDialogOpen = ref(false)
const tplFilter = ref<'all' | 'custom' | 'builtin'>('all')
const tplEditorOpen = ref(false)
const tplSaving = ref(false)
const tplForm = reactive<{
  id: string
  name: string
  category: string
  mode: AssistantMode
  target: RewriteTarget
  stylePreset: ExerciseStylePreset | ''
  prompt: string
}>({
  id: '',
  name: '',
  category: '',
  mode: 'ask',
  target: 'script',
  stylePreset: '',
  prompt: '',
})

const TYPE_LABEL: Record<QuestionType, string> = {
  single: '单选题',
  multiple: '多选题',
  judge: '判断题',
  blank: '填空题',
  short: '简答题',
}

const MODE_LABEL: Record<AssistantMode, string> = {
  ask: '自由提问',
  rewrite: '改写讲稿',
  exercise: '出题草稿',
}

const currentGroupId = computed(() => {
  const g = live.currentGroup
  if (!g) return ''
  return g.virtual ? '__unassigned' : g.id
})

const currentChapterId = computed(() => live.currentId || '')
const currentPageNo = computed(() => live.page?.index || 0)
const currentPageTopic = computed(() => {
  const row = live.detail?.pageRows?.find((r) => r.index === currentPageNo.value)
  return (row?.topic || live.page?.topic || '').trim()
})
const currentChapterTitle = computed(() =>
  (live.currentCourse?.title || currentChapterId.value).replace(/\.(pptx?|pdf)$/i, ''),
)

const historyScope = computed(() => currentGroupId.value || currentChapterId.value || '__global')

const scopeName = computed(() => {
  const g = live.currentGroup
  if (g && !g.virtual) return g.name
  if (live.currentCourse?.title) return live.currentCourse.title.replace(/\.(pptx?|pdf)$/i, '')
  return '当前课程'
})

const nudgeDismissed = ref(false)
watch(
  () => [assistant.draftText.trim(), assistant.mode] as const,
  ([txt]) => {
    if (!txt) nudgeDismissed.value = false
  },
)

const looksLikeExercise = computed(() => !nudgeDismissed.value && detectExerciseIntent(assistant.draftText))

const looksLikeRewrite = computed(() => !nudgeDismissed.value && detectRewriteIntent(assistant.draftText))

const placeholderText = computed(() => {
  if (assistant.mode === 'exercise') {
    return '输入 @知识点 再描述出题要求，如「帮我生成一些更难的题目，主要面向研究生的」…'
  }
  if (assistant.mode === 'rewrite') {
    const tgt = assistant.rewriteTarget === 'script' ? '口播讲稿' : '课件讲义'
    return `输入 @知识点 / @第N页 描述${tgt}改写要求，如「讲得更详细并补一个生活类比」「精简压缩 25%」…`
  }
  return '输入 @知识点 / @第N页 自由提问，如「给研究生补充前沿案例」「梳理学生常见误区」…'
})

const submitLabel = computed(() => {
  if (assistant.mode === 'exercise') return '生成草稿题'
  if (assistant.mode === 'rewrite') return '生成改写'
  return '发送'
})

/* ------------------------------------------------------------ 快捷模型切换器 */

interface ModelChoice {
  value: string
  providerId: string
  model: string
  label: string
}

interface ModelGroup {
  providerId: string
  providerName: string
  options: ModelChoice[]
}

const defaultTextModelLabel = computed(() => {
  const p = providers.textProvider ?? providers.defaultProvider
  if (!p) return '默认模型'
  return `默认 · ${p.textModel || p.name}`
})

const modelGroups = computed<ModelGroup[]>(() => {
  const groups: ModelGroup[] = []
  for (const p of providers.configured) {
    const seen = new Set<string>()
    const opts: ModelChoice[] = []
    const pushModel = (m: string) => {
      const clean = (m || '').trim()
      if (!clean || seen.has(clean)) return
      seen.add(clean)
      opts.push({
        value: `${p.id}::${clean}`,
        providerId: p.id,
        model: clean,
        label: clean,
      })
    }
    if (p.textModel) pushModel(p.textModel)
    const remote = providers.remoteModels[p.id] ?? []
    for (const rm of remote.slice(0, 30)) pushModel(rm)
    if (opts.length) {
      groups.push({ providerId: p.id, providerName: p.name, options: opts })
    }
  }
  return groups
})

const modelSelectValue = computed({
  get(): string {
    if (!assistant.selectedProviderId && !assistant.selectedModel) return ''
    const wanted = `${assistant.selectedProviderId}::${assistant.selectedModel}`
    const exists = modelGroups.value.some((g) => g.options.some((o) => o.value === wanted))
    return exists ? wanted : ''
  },
  set(val: string) {
    if (!val) {
      assistant.setModelOverride('', '')
      return
    }
    const sep = val.indexOf('::')
    if (sep > 0) {
      assistant.setModelOverride(val.slice(0, sep), val.slice(sep + 2))
    }
  },
})

// 若保存的模型所属服务商已删掉或清掉 Key，自动回退默认
watch(modelGroups, (groups) => {
  if (!assistant.selectedProviderId) return
  const ok = groups.some((g) => g.providerId === assistant.selectedProviderId)
  if (!ok) assistant.setModelOverride('', '')
})

// 抽屉打开或切换课程/章节/知识图谱更新时刷新可 @ 索引、对话历史与模板库
watch(
  () => [props.embedded || assistant.open, currentGroupId.value, currentChapterId.value, live.knowledgeVersion, live.exerciseVersion] as const,
  ([open, gid, cid]) => {
    if (!open || !live.online) return
    void assistant.loadCatalog(gid, cid, true)
    void assistant.loadHistory(historyScope.value)
    void assistant.loadTemplates()
  },
  { immediate: true },
)

watch(
  () => [
    assistant.messages.length,
    assistant.streamingText.length,
    assistant.generatingExercises,
    assistant.rewriting,
  ],
  async () => {
    await nextTick()
    if (scrollEl.value) {
      scrollEl.value.scrollTop = scrollEl.value.scrollHeight
    }
  },
)

function closeDrawer() {
  assistant.setOpen(false)
  emit('close')
}

function startResize(event: MouseEvent) {
  event.preventDefault()
  dragging.value = true
  const startX = event.clientX
  const startW = drawerEl.value ? Math.round(drawerEl.value.getBoundingClientRect().width) : assistant.width
  const maxAllowed = Math.min(620, Math.max(320, Math.round(window.innerWidth * 0.42)))
  const move = (e: MouseEvent) => {
    assistant.setWidth(Math.min(maxAllowed, startW + (startX - e.clientX)))
  }
  const up = () => {
    dragging.value = false
    document.removeEventListener('mousemove', move)
    document.removeEventListener('mouseup', up)
  }
  document.addEventListener('mousemove', move)
  document.addEventListener('mouseup', up)
}

async function onClearHistory() {
  if (!assistant.messages.length) return
  try {
    await ElMessageBox.confirm('将清空当前课程的 AI 备课助手记录（不影响已入库的习题与讲义）。', '清空对话记录', {
      confirmButtonText: '清空',
      cancelButtonText: '取消',
      type: 'warning',
    })
  } catch {
    return
  }
  await assistant.clearHistory(historyScope.value)
}

function sendNow() {
  if (!providers.hasOwnKey) {
    void router.push('/settings')
    return
  }
  void assistant.send({
    scope: historyScope.value,
    groupId: currentGroupId.value,
    chapterId: currentChapterId.value,
    activePage: currentPageNo.value,
  })
}

function useStarter(
  mode: AssistantMode,
  prompt: string,
  opts?: { preset?: ExerciseStylePreset | ''; target?: RewriteTarget; preferCurrentPage?: boolean },
) {
  assistant.setMode(mode)
  if (opts?.preset !== undefined) assistant.exercisePresetOverride = opts.preset
  if (opts?.target) assistant.setRewriteTarget(opts.target)
  if (!assistant.draftMentions.length) {
    if (opts?.preferCurrentPage && currentChapterId.value && currentPageNo.value) {
      const topic = currentPageTopic.value
      assistant.addMention({
        id: `page:${currentChapterId.value}:${currentPageNo.value}`,
        kind: 'page',
        label: topic ? `第 ${currentPageNo.value} 页 · ${topic.slice(0, 22)}` : `第 ${currentPageNo.value} 页`,
        sub: currentChapterTitle.value,
        chapterId: currentChapterId.value,
        chapterTitle: currentChapterTitle.value,
        page: currentPageNo.value,
        topic,
      })
    } else {
      const firstPoint = assistant.catalog?.points[0]
      if (firstPoint) assistant.addMention(firstPoint)
    }
  }
  assistant.draftText = prompt
  assistant.focusToken += 1
}

/* ------------------------------------------------------------ 草稿类型区分与交互 */

function isScriptDraft(item: AssistantDraftQuestion | AssistantScriptDraft): item is AssistantScriptDraft {
  return 'after' in item && 'before' in item && 'target' in item
}

function exerciseDraftsOf(msg: AssistantMessage): AssistantDraftQuestion[] {
  if (msg.mode === 'rewrite') return []
  return (msg.drafts ?? []).filter((d): d is AssistantDraftQuestion => !isScriptDraft(d))
}

function scriptDraftsOf(msg: AssistantMessage): AssistantScriptDraft[] {
  return (msg.drafts ?? []).filter(isScriptDraft)
}

function draftKey(msgId: string, draftId: string): string {
  return `${msgId}:${draftId}`
}

function isDraftChecked(msgId: string, draft: AssistantDraftQuestion): boolean {
  if (draft.imported) return false
  return !uncheckedMap[draftKey(msgId, draft.draftId)]
}

function toggleDraftCheck(msgId: string, draft: AssistantDraftQuestion) {
  if (draft.imported) return
  const k = draftKey(msgId, draft.draftId)
  uncheckedMap[k] = !uncheckedMap[k]
}

function pendingDraftsOf(msg: AssistantMessage): AssistantDraftQuestion[] {
  return exerciseDraftsOf(msg).filter((d) => !d.imported)
}

function selectedDraftsOf(msg: AssistantMessage): AssistantDraftQuestion[] {
  return exerciseDraftsOf(msg).filter((d) => isDraftChecked(msg.id, d))
}

async function importSelected(msg: AssistantMessage) {
  const picked = selectedDraftsOf(msg)
  if (!picked.length) return
  const chapterId = picked[0].chapterId || currentChapterId.value
  await assistant.importDrafts(msg.id, chapterId, picked)
}

async function importSingle(msg: AssistantMessage, draft: AssistantDraftQuestion) {
  const chapterId = draft.chapterId || currentChapterId.value
  await assistant.importDrafts(msg.id, chapterId, [draft])
}

/* ------------------------------------------------------------ 改写讲稿/讲义卡片交互 */

function rewriteTextOf(msgId: string, item: AssistantScriptDraft): string {
  const k = draftKey(msgId, item.draftId)
  return editedRewriteMap[k] !== undefined ? editedRewriteMap[k] : item.after
}

function setRewriteText(msgId: string, item: AssistantScriptDraft, val: string) {
  editedRewriteMap[draftKey(msgId, item.draftId)] = val
}

function isRewriteChecked(msgId: string, item: AssistantScriptDraft): boolean {
  if (item.applied) return false
  return !uncheckedMap[draftKey(msgId, item.draftId)]
}

function toggleRewriteCheck(msgId: string, item: AssistantScriptDraft) {
  if (item.applied) return
  const k = draftKey(msgId, item.draftId)
  uncheckedMap[k] = !uncheckedMap[k]
}

function pendingRewritesOf(msg: AssistantMessage): AssistantScriptDraft[] {
  return scriptDraftsOf(msg).filter((it) => !it.applied)
}

function selectedRewritesOf(msg: AssistantMessage): AssistantScriptDraft[] {
  return scriptDraftsOf(msg).filter((it) => isRewriteChecked(msg.id, it))
}

function deltaLabel(item: AssistantScriptDraft, currentText: string): string {
  const diff = currentText.trim().length - item.beforeChars
  if (diff === 0) return '字数不变'
  return diff > 0 ? `+${diff} 字` : `${diff} 字`
}

async function applySingleRewrite(msg: AssistantMessage, item: AssistantScriptDraft) {
  const editedText = rewriteTextOf(msg.id, item)
  await assistant.applyScriptDrafts(
    msg.id,
    [{ ...item, editedText }],
    item.target === 'notes' && Boolean(syncScriptOnApply[msg.id]),
  )
}

async function applySelectedRewrites(msg: AssistantMessage) {
  const picked = selectedRewritesOf(msg)
  if (!picked.length) return
  const hasNotes = picked.some((it) => it.target === 'notes')
  await assistant.applyScriptDrafts(
    msg.id,
    picked.map((it) => ({ ...it, editedText: rewriteTextOf(msg.id, it) })),
    hasNotes && Boolean(syncScriptOnApply[msg.id]),
  )
}

async function openSlideForRewrite(item: AssistantScriptDraft) {
  if (item.chapterId && item.chapterId !== live.currentId) {
    await live.selectCourse(item.chapterId)
  }
  await router.push({
    name: 'slides',
    params: { courseId: item.chapterId || live.currentId, pageNo: String(item.page) },
  })
}

/* ------------------------------------------------------------ 提示词模板库操作 */

const filteredTemplates = computed(() => {
  if (tplFilter.value === 'custom') return assistant.templates.filter((t) => !t.builtin)
  if (tplFilter.value === 'builtin') return assistant.templates.filter((t) => t.builtin)
  return assistant.templates
})

const customTemplateCount = computed(() => assistant.templates.filter((t) => !t.builtin).length)

function openTemplatesDialog(prefillFromDraft = false) {
  void assistant.loadTemplates(true)
  tplDialogOpen.value = true
  if (prefillFromDraft) {
    openNewTemplateForm(true)
  } else {
    tplEditorOpen.value = false
  }
}

function openNewTemplateForm(fromCurrentDraft = false) {
  tplForm.id = ''
  tplForm.name = ''
  tplForm.mode = fromCurrentDraft ? assistant.mode : 'ask'
  tplForm.target = fromCurrentDraft ? assistant.rewriteTarget : 'script'
  tplForm.stylePreset = fromCurrentDraft ? assistant.exercisePresetOverride : ''
  tplForm.category =
    tplForm.mode === 'exercise' ? '出题' : tplForm.mode === 'rewrite' ? '改稿' : '备课'
  tplForm.prompt = fromCurrentDraft ? assistant.draftText.trim() : ''
  tplEditorOpen.value = true
}

function editTemplate(tpl: PromptTemplate) {
  tplForm.id = tpl.builtin ? '' : tpl.id
  tplForm.name = tpl.builtin ? `${tpl.name}（副本）` : tpl.name
  tplForm.category = tpl.category
  tplForm.mode = tpl.mode
  tplForm.target = tpl.target || 'script'
  tplForm.stylePreset = tpl.stylePreset || ''
  tplForm.prompt = tpl.prompt
  tplEditorOpen.value = true
}

async function submitTemplateForm() {
  if (!tplForm.name.trim() || !tplForm.prompt.trim()) {
    ElMessage.warning('请填写模板名称与提示词内容')
    return
  }
  tplSaving.value = true
  try {
    const ok = await assistant.saveTemplate({
      id: tplForm.id || undefined,
      name: tplForm.name.trim(),
      category: tplForm.category.trim(),
      mode: tplForm.mode,
      target: tplForm.mode === 'rewrite' ? tplForm.target : '',
      stylePreset: tplForm.mode === 'exercise' ? tplForm.stylePreset : '',
      prompt: tplForm.prompt.trim(),
    })
    if (ok) {
      tplEditorOpen.value = false
    }
  } finally {
    tplSaving.value = false
  }
}

function useTemplateItem(tpl: PromptTemplate) {
  assistant.applyTemplate(tpl)
  tplDialogOpen.value = false
  ElMessage.success(`已套用模板「${tpl.name}」`)
}

function exportTemplatesJson() {
  const custom = assistant.templates.filter((t) => !t.builtin)
  const list = custom.length ? custom : assistant.templates
  const payload = {
    source: 'Lectio Prompt Templates',
    exportedAt: new Date().toISOString(),
    templates: list.map(({ name, category, mode, target, stylePreset, prompt }) => ({
      name,
      category,
      mode,
      target,
      stylePreset,
      prompt,
    })),
  }
  const blob = new Blob([JSON.stringify(payload, null, 2)], { type: 'application/json;charset=utf-8' })
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = 'lectio-prompt-templates.json'
  a.click()
  URL.revokeObjectURL(url)
  ElMessage.success(`已导出 ${list.length} 条模板，可直接发给同事导入`)
}

function triggerImportTemplates() {
  importFileInput.value?.click()
}

async function onImportTemplatesFile(event: Event) {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  input.value = ''
  if (!file) return
  try {
    const raw = await file.text()
    const parsed = JSON.parse(raw) as unknown
    const items = Array.isArray(parsed)
      ? parsed
      : parsed && typeof parsed === 'object' && Array.isArray((parsed as { templates?: unknown[] }).templates)
        ? (parsed as { templates: unknown[] }).templates
        : []
    if (!items.length) {
      ElMessage.warning('JSON 文件里没有找到有效的模板列表')
      return
    }
    await assistant.importTemplates(items)
  } catch {
    ElMessage.error('模板 JSON 文件解析失败，请确认文件格式正确')
  }
}

function formatDraftAnswer(q: AssistantDraftQuestion): string {
  if (q.type === 'judge') {
    const raw = Array.isArray(q.answer) ? String(q.answer[0] ?? '') : String(q.answer ?? '')
    return raw.toLowerCase() === 'a' || raw === '正确' ? '正确' : '错误'
  }
  if (q.type === 'blank') {
    return Array.isArray(q.answer) ? q.answer.join('；') : String(q.answer ?? '')
  }
  if (q.type === 'short') {
    return Array.isArray(q.answer) ? q.answer.join('\n') : String(q.answer ?? '')
  }
  if (Array.isArray(q.answer)) return q.answer.map((a) => String(a).toUpperCase()).join('')
  return String(q.answer ?? '').toUpperCase()
}

function isCorrectOpt(q: AssistantDraftQuestion, key: string): boolean {
  const k = key.toLowerCase()
  if (Array.isArray(q.answer)) return q.answer.map((a) => String(a).toLowerCase()).includes(k)
  return String(q.answer ?? '').toLowerCase() === k
}

function goExercisesPage() {
  void router.push({ path: '/courses', query: { tab: 'exercises' } })
}

/* ------------------------------------------------------------ 轻量安全 Markdown 渲染 */

function escapeHtml(raw: string): string {
  return raw
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;')
}

function formatInline(line: string): string {
  return escapeHtml(line)
    .replace(/`([^`\n]+)`/g, '<code>$1</code>')
    .replace(/\*\*([^*\n]+)\*\*/g, '<strong>$1</strong>')
}

function renderMarkdown(raw: string): string {
  const src = String(raw || '').replace(/\r\n/g, '\n')
  if (!src.trim()) return ''
  const parts = src.split(/(```[\s\S]*?```)/g)
  const out: string[] = []
  for (const part of parts) {
    if (part.startsWith('```') && part.endsWith('```')) {
      const inner = part.replace(/^```[^\n]*\n?/, '').replace(/\n?```$/, '')
      out.push(`<pre class="md-pre"><code>${escapeHtml(inner)}</code></pre>`)
      continue
    }
    const lines = part.split('\n')
    let inUl = false
    let inOl = false
    const closeLists = () => {
      if (inUl) {
        out.push('</ul>')
        inUl = false
      }
      if (inOl) {
        out.push('</ol>')
        inOl = false
      }
    }
    for (const line of lines) {
      const trimmed = line.trim()
      if (!trimmed) {
        closeLists()
        continue
      }
      const h = /^(#{1,4})\s+(.+)$/.exec(trimmed)
      if (h) {
        closeLists()
        const lvl = Math.min(4, Math.max(3, h[1].length + 1))
        out.push(`<h${lvl} class="md-h">${formatInline(h[2])}</h${lvl}>`)
        continue
      }
      const ul = /^[-*•]\s+(.+)$/.exec(trimmed)
      if (ul) {
        if (inOl) {
          out.push('</ol>')
          inOl = false
        }
        if (!inUl) {
          out.push('<ul class="md-list">')
          inUl = true
        }
        out.push(`<li>${formatInline(ul[1])}</li>`)
        continue
      }
      const ol = /^\d+[.、)]\s+(.+)$/.exec(trimmed)
      if (ol) {
        if (inUl) {
          out.push('</ul>')
          inUl = false
        }
        if (!inOl) {
          out.push('<ol class="md-list">')
          inOl = true
        }
        out.push(`<li>${formatInline(ol[1])}</li>`)
        continue
      }
      closeLists()
      out.push(`<p class="md-p">${formatInline(trimmed)}</p>`)
    }
    closeLists()
  }
  return out.join('')
}
</script>

<template>
  <aside
    v-if="props.embedded || assistant.open"
    ref="drawerEl"
    class="ai-drawer"
    :class="{ dragging, overlay: !props.embedded && assistant.isOverlay, embedded: props.embedded }"
    :style="props.embedded ? undefined : { width: `min(${assistant.width}px, max(320px, 42vw))` }"
    aria-label="AI 备课共创助手"
  >
    <div v-if="!props.embedded" class="ai-resizer" title="左右拖动调整面板宽度" @mousedown="startResize" />

    <!-- 顶栏 -->
    <header
      class="ai-head"
      :class="{ 'is-draggable': props.draggablePanel }"
      :title="props.draggablePanel ? '按住顶栏可拖拽换位 · 双击放大专注' : undefined"
      @mousedown="onHeadMouseDown"
      @dblclick="onHeadDblClick"
    >
      <div class="ai-head-left">
        <span v-if="props.draggablePanel" class="ai-drag-grip" aria-hidden="true">
          <AppIcon name="grip" :size="13" />
        </span>
        <span class="ai-badge" aria-hidden="true">
          <AppIcon name="sparkles" :size="14" />
        </span>
        <div class="ai-titles">
          <h2>AI 备课助手</h2>
          <span class="ai-scope" :title="scopeName">{{ scopeName }}</span>
        </div>
      </div>
      <div class="ai-head-ops">
        <button
          v-if="!props.embedded"
          type="button"
          class="dock-chip-btn"
          :class="{ pinned: !assistant.isOverlay }"
          :title="assistant.isOverlay ? '当前：浮层覆盖（不挤压 PPT），点击固定为并排停靠' : '当前：并排停靠，点击切回浮层覆盖'"
          :aria-label="assistant.isOverlay ? '固定为并排停靠' : '切回浮层覆盖'"
          @click="assistant.toggleDockMode()"
        >
          <AppIcon :name="assistant.isOverlay ? 'pin-off' : 'pin'" :size="13" />
          <span>{{ assistant.isOverlay ? '浮层' : '停靠' }}</span>
        </button>
        <button
          type="button"
          class="tpl-chip-btn"
          title="打开个人提示词模板库（支持导入导出共享）"
          @click="openTemplatesDialog(false)"
        >
          <AppIcon name="book-marked" :size="13" />
          <span>模板库</span>
        </button>
        <button
          v-if="assistant.messages.length"
          type="button"
          class="icon-btn"
          title="清空本课程对话记录"
          aria-label="清空对话记录"
          @click="onClearHistory"
        >
          <AppIcon name="trash" :size="14" />
        </button>
        <button
          v-if="props.draggablePanel"
          type="button"
          class="icon-btn"
          :title="props.maximized ? '还原工作区（Esc）' : '放大此工作区（双击顶栏）'"
          :aria-label="props.maximized ? '还原工作区' : '放大 AI 助手'"
          @click="emit('toggle-maximize')"
        >
          <AppIcon :name="props.maximized ? 'minimize' : 'maximize'" :size="13" />
        </button>
        <button
          type="button"
          class="icon-btn"
          title="收起 AI 助手（Ctrl+J）"
          aria-label="收起 AI 助手"
          @click="closeDrawer"
        >
          <AppIcon name="x" :size="15" />
        </button>
      </div>
    </header>

    <!-- 三模式切换条 -->
    <div class="ai-mode-bar" role="tablist" aria-label="助手模式">
      <div class="ai-mode-seg">
        <button
          type="button"
          class="seg-btn"
          :class="{ on: assistant.mode === 'ask' }"
          @click="assistant.setMode('ask')"
        >
          自由提问
        </button>
        <button
          type="button"
          class="seg-btn"
          :class="{ on: assistant.mode === 'rewrite' }"
          @click="assistant.setMode('rewrite')"
        >
          改写讲稿
        </button>
        <button
          type="button"
          class="seg-btn"
          :class="{ on: assistant.mode === 'exercise' }"
          @click="assistant.setMode('exercise')"
        >
          出题草稿
        </button>
      </div>
    </div>

    <!-- 未配置 Key 提示条 -->
    <div v-if="!providers.hasOwnKey" class="ai-key-banner">
      <AppIcon name="triangle-alert" :size="14" />
      <span>尚未配置文本模型 API Key，请先完成设置</span>
      <el-button size="small" type="primary" link @click="router.push('/settings')">去设置</el-button>
    </div>

    <!-- 消息流 -->
    <div ref="scrollEl" class="ai-body">
      <div
        v-if="!assistant.messages.length && !assistant.streaming && !assistant.generatingExercises && !assistant.rewriting"
        class="ai-empty"
        :class="{ 'ai-empty--editor': props.context === 'editor' }"
      >
        <template v-if="props.context === 'editor'">
          <div class="ai-empty-hero ai-empty-hero--editor">
            <span v-if="currentPageNo" class="editor-page-pill">
              <AppIcon name="sparkles" :size="12" />
              <span class="editor-page-pill-txt">
                第 {{ currentPageNo }} 页<template v-if="currentPageTopic"> · {{ currentPageTopic }}</template>
              </span>
            </span>
            <h3>用 <code>@</code> 引用本页或知识点协同改稿</h3>
            <p class="muted">改写结果可对比原文后一键写回讲义或口播讲稿</p>
          </div>
          <div class="ai-starters">
            <button
              type="button"
              class="starter-card"
              @click="
                useStarter('rewrite', '把本页课件讲义扩充得更透彻，补充一个贴切案例并优化承上启下的过渡。', {
                  target: 'notes',
                  preferCurrentPage: true,
                })
              "
            >
              <span class="st-tag">改写本页讲义 · 补充实例与过渡</span>
              <span class="st-txt">@本页 扩充讲义要点、补课堂案例，对比后一键写回</span>
            </button>
            <button
              type="button"
              class="starter-card"
              @click="
                useStarter('rewrite', '把本页口播讲稿润色得更自然顺口，贴近课堂现场口吻，篇幅与原时长大致相当。', {
                  target: 'script',
                  preferCurrentPage: true,
                })
              "
            >
              <span class="st-tag">润色口播讲稿 · 更自然顺口</span>
              <span class="st-txt">@本页 优化口播节奏与衔接，保留核心知识点</span>
            </button>
            <button
              type="button"
              class="starter-card"
              @click="
                useStarter('ask', '帮我剖析本页内容学生最容易混淆的地方，并补充 1~2 个适合课堂互动的提问或案例。', {
                  preferCurrentPage: true,
                })
              "
            >
              <span class="st-tag">教学深化 · 剖析学生易混淆点</span>
              <span class="st-txt">@本页 梳理教学重难点、易错点与课堂互动设计</span>
            </button>
          </div>
        </template>
        <template v-else>
          <div class="ai-empty-hero">
            <AppIcon name="sparkles" :size="20" class="hero-ico" />
            <h3>用 <code>@</code> 精准引用知识点，自由共创备课</h3>
            <p class="muted">
              可同时引用多个知识点、课件页、章节或已有习题，自由追问、直接改写讲稿/讲义并写回，或按自定义难度生成可一键入库的草稿题。
            </p>
          </div>
          <div class="ai-starters">
            <button
              type="button"
              class="starter-card"
              @click="
                useStarter('rewrite', '把这几页口播讲稿讲得更详细透彻一些，补充一个直观例子，保持自然口语。', {
                  target: 'script',
                })
              "
            >
              <span class="st-tag">改写讲稿 · 预览并写回</span>
              <span class="st-txt">@知识点 逐页改写口播讲稿，对比确认后一键应用到磁盘</span>
            </button>
            <button
              type="button"
              class="starter-card"
              @click="
                useStarter(
                  'exercise',
                  '帮我生成一些跟这个知识点相关的更难的题目，主要是面向研究生的，侧重原理推导与综合分析。',
                  { preset: 'graduate' },
                )
              "
            >
              <span class="st-tag">出题草稿 · 研究生拔高</span>
              <span class="st-txt">@知识点 生成面向研究生的更难题目（可一键加入题库）</span>
            </button>
            <button
              type="button"
              class="starter-card"
              @click="
                useStarter('exercise', '帮我围绕这个知识点出 5 道更接地气、偏实际应用和工程场景的题目，少考死记硬背。', {
                  preset: 'practical',
                })
              "
            >
              <span class="st-tag">出题草稿 · 接地气实用</span>
              <span class="st-txt">@知识点 结合工程/生活实际场景命制实用型习题</span>
            </button>
            <button
              type="button"
              class="starter-card"
              @click="useStarter('ask', '帮我剖析这个知识点学生最容易混淆的地方，并补充 2 个适合课堂互动的真实案例。')"
            >
              <span class="st-tag">自由提问 · 教学深化</span>
              <span class="st-txt">@知识点 剖析教学重难点与易错点，补充课堂案例</span>
            </button>
          </div>
        </template>
      </div>

      <template v-for="msg in assistant.messages" :key="msg.id">
        <!-- 用户消息 -->
        <div v-if="msg.role === 'user'" class="msg msg--user">
          <div v-if="msg.mentions?.length" class="msg-mentions">
            <span
              v-for="m in expandedMsgMentions[msg.id] || msg.mentions.length <= 3 ? msg.mentions : msg.mentions.slice(0, 2)"
              :key="m.id"
              class="msg-at"
            >
              @{{ m.label }}
            </span>
            <button
              v-if="msg.mentions.length > 3"
              type="button"
              class="msg-at-more num"
              @click="expandedMsgMentions[msg.id] = !expandedMsgMentions[msg.id]"
            >
              {{ expandedMsgMentions[msg.id] ? '收起' : `+${msg.mentions.length - 2} 项` }}
            </button>
          </div>
          <div class="msg-bubble msg-bubble--user">
            <span v-if="msg.mode === 'exercise'" class="mode-pill">出题</span>
            <span v-else-if="msg.mode === 'rewrite'" class="mode-pill">改稿</span>
            {{ msg.content }}
          </div>
        </div>

        <!-- 助手消息 -->
        <div v-else class="msg msg--ai">
          <button
            v-if="msg.sources?.length"
            type="button"
            class="msg-sources msg-sources-btn"
            :class="{ open: expandedMsgSources[msg.id] }"
            :title="msg.sources.map((s) => s.label).join('、')"
            @click="expandedMsgSources[msg.id] = !expandedMsgSources[msg.id]"
          >
            <AppIcon name="link" :size="11" />
            <span class="msg-sources-txt">
              已引用（{{ msg.sources.length }}）：{{ msg.sources.map((s) => s.label).join('、') }}
            </span>
          </button>
          <div class="msg-bubble msg-bubble--ai">
            <div class="md-body" v-html="renderMarkdown(msg.content)" />

            <!-- 逐页讲稿 / 讲义改写预览卡片 -->
            <div v-if="scriptDraftsOf(msg).length" class="draft-wrap">
              <div class="draft-list">
                <article
                  v-for="item in scriptDraftsOf(msg)"
                  :key="item.draftId"
                  class="draft-card rw-card"
                  :class="{ imported: item.applied }"
                >
                  <div class="dc-head">
                    <label class="dc-check-wrap">
                      <input
                        type="checkbox"
                        :checked="isRewriteChecked(msg.id, item)"
                        :disabled="item.applied"
                        @change="toggleRewriteCheck(msg.id, item)"
                      />
                      <span class="dc-no num">第 {{ item.page }} 页</span>
                    </label>
                    <span class="chip chip--outline">{{ item.target === 'script' ? '口播讲稿' : '课件讲义' }}</span>
                    <span class="rw-chars num">
                      {{ item.beforeChars }} → {{ rewriteTextOf(msg.id, item).trim().length }} 字
                      <em>({{ deltaLabel(item, rewriteTextOf(msg.id, item)) }})</em>
                    </span>
                    <span v-if="item.applied" class="imported-tag">
                      <AppIcon name="circle-check" :size="12" /> 已写回
                    </span>
                    <el-button
                      v-else
                      size="small"
                      type="primary"
                      link
                      class="dc-one-btn"
                      :loading="assistant.applyingKey === `${msg.id}:${item.draftId}`"
                      @click="applySingleRewrite(msg, item)"
                    >
                      应用到本页
                    </el-button>
                  </div>

                  <div v-if="item.topic" class="rw-topic muted">{{ item.chapterTitle }} · {{ item.topic }}</div>

                  <div class="rw-tools">
                    <button
                      type="button"
                      class="dc-exp-toggle"
                      @click="showBeforeMap[draftKey(msg.id, item.draftId)] = !showBeforeMap[draftKey(msg.id, item.draftId)]"
                    >
                      {{ showBeforeMap[draftKey(msg.id, item.draftId)] ? '收起原文对比' : '对比改写前原文' }}
                    </button>
                    <button type="button" class="dc-exp-toggle" @click="openSlideForRewrite(item)">
                      定位本页 →
                    </button>
                  </div>

                  <div v-if="showBeforeMap[draftKey(msg.id, item.draftId)]" class="rw-before-box">
                    <div class="rw-before-lbl">修改前（{{ item.beforeChars }} 字）</div>
                    <p>{{ item.before || '（该页原内容为空）' }}</p>
                  </div>

                  <textarea
                    class="rw-editor"
                    rows="5"
                    :disabled="item.applied"
                    :value="rewriteTextOf(msg.id, item)"
                    @input="setRewriteText(msg.id, item, ($event.target as HTMLTextAreaElement).value)"
                  />
                </article>
              </div>

              <div class="draft-bar">
                <template v-if="pendingRewritesOf(msg).length">
                  <div class="rw-bar-left">
                    <el-button
                      size="small"
                      type="primary"
                      :disabled="!selectedRewritesOf(msg).length"
                      :loading="Boolean(assistant.applyingKey && assistant.applyingKey.startsWith(`${msg.id}:`))"
                      @click="applySelectedRewrites(msg)"
                    >
                      <AppIcon name="check" :size="13" />
                      一键应用（已选 {{ selectedRewritesOf(msg).length }} / {{ pendingRewritesOf(msg).length }} 页）
                    </el-button>
                    <label
                      v-if="pendingRewritesOf(msg).some((it) => it.target === 'notes')"
                      class="rw-sync-opt"
                    >
                      <input v-model="syncScriptOnApply[msg.id]" type="checkbox" />
                      <span>同步重写讲稿</span>
                    </label>
                  </div>
                </template>
                <span v-else class="all-imported muted">本批改写已全部安全写回（原稿已自动备份）</span>
              </div>
            </div>

            <!-- 结构化草稿题卡片 -->
            <div v-else-if="exerciseDraftsOf(msg).length" class="draft-wrap">
              <div class="draft-list">
                <article
                  v-for="(q, idx) in exerciseDraftsOf(msg)"
                  :key="q.draftId"
                  class="draft-card"
                  :class="{ imported: q.imported }"
                >
                  <div class="dc-head">
                    <label class="dc-check-wrap">
                      <input
                        type="checkbox"
                        :checked="isDraftChecked(msg.id, q)"
                        :disabled="q.imported"
                        @change="toggleDraftCheck(msg.id, q)"
                      />
                      <span class="dc-no num">#{{ idx + 1 }}</span>
                    </label>
                    <span class="chip chip--outline">{{ TYPE_LABEL[q.type] ?? q.type }}</span>
                    <span
                      v-if="q.difficulty"
                      class="diff-pill"
                      :class="`d--${q.difficulty}`"
                    >
                      {{ q.difficulty }}
                    </span>
                    <span v-if="q.imported" class="imported-tag">
                      <AppIcon name="circle-check" :size="12" /> 已入库
                    </span>
                    <el-button
                      v-else
                      size="small"
                      type="primary"
                      link
                      class="dc-one-btn"
                      :loading="assistant.importingKey === `${msg.id}:${q.draftId}`"
                      @click="importSingle(msg, q)"
                    >
                      加入题库
                    </el-button>
                  </div>

                  <p class="dc-stem">{{ q.question }}</p>

                  <ul v-if="q.options && Object.keys(q.options).length" class="dc-opts">
                    <li
                      v-for="(txt, key) in q.options"
                      :key="key"
                      :class="{ right: isCorrectOpt(q, String(key)) }"
                    >
                      <b>{{ String(key).toUpperCase() }}.</b>
                      <span>{{ txt }}</span>
                    </li>
                  </ul>

                  <div class="dc-meta-row">
                    <div class="dc-kps">
                      <span v-for="kp in q.knowledge_points" :key="kp" class="kp-mini">{{ kp }}</span>
                    </div>
                    <button
                      type="button"
                      class="dc-exp-toggle"
                      @click="expandedDraftMap[draftKey(msg.id, q.draftId)] = !expandedDraftMap[draftKey(msg.id, q.draftId)]"
                    >
                      {{ expandedDraftMap[draftKey(msg.id, q.draftId)] ? '收起答案解析' : '查看答案与解析' }}
                    </button>
                  </div>

                  <div v-if="expandedDraftMap[draftKey(msg.id, q.draftId)]" class="dc-answer-box">
                    <div class="dc-ans-line"><b>参考答案：</b><span>{{ formatDraftAnswer(q) }}</span></div>
                    <div v-if="q.explanation" class="dc-exp-line"><b>解析：</b><span>{{ q.explanation }}</span></div>
                  </div>
                </article>
              </div>

              <div class="draft-bar">
                <template v-if="pendingDraftsOf(msg).length">
                  <el-button
                    size="small"
                    type="primary"
                    :disabled="!selectedDraftsOf(msg).length"
                    :loading="Boolean(assistant.importingKey && assistant.importingKey.startsWith(`${msg.id}:`))"
                    @click="importSelected(msg)"
                  >
                    <AppIcon name="plus" :size="13" />
                    一键加入题库（已选 {{ selectedDraftsOf(msg).length }} / {{ pendingDraftsOf(msg).length }} 道）
                  </el-button>
                </template>
                <span v-else class="all-imported muted">本批草稿题已全部加入题库</span>
                <el-button size="small" link type="primary" @click="goExercisesPage">前往习题审核 →</el-button>
              </div>
            </div>

            <div v-if="msg.costCny > 0" class="msg-foot muted num">本次约 ¥{{ msg.costCny.toFixed(4) }}</div>
          </div>
        </div>
      </template>

      <!-- 流式输出中的回复 -->
      <div v-if="assistant.streaming" class="msg msg--ai">
        <div v-if="assistant.streamingSources.length" class="msg-sources">
          <AppIcon name="link" :size="11" />
          <span>已引用：{{ assistant.streamingSources.map((s) => s.label).join('、') }}</span>
        </div>
        <div class="msg-bubble msg-bubble--ai">
          <div v-if="assistant.streamingText" class="md-body" v-html="renderMarkdown(assistant.streamingText)" />
          <div v-else class="ai-typing muted">
            <AppIcon name="loader" :size="13" class="spin" /> 正在结合引用上下文思考…
          </div>
        </div>
      </div>

      <!-- 出题草稿生成中 -->
      <div v-if="assistant.generatingExercises" class="msg msg--ai">
        <div class="msg-bubble msg-bubble--ai">
          <div class="ai-typing muted">
            <AppIcon name="loader" :size="13" class="spin" /> 正在按你的要求命题并执行质检验算，请稍候…
          </div>
        </div>
      </div>

      <!-- 改写讲稿 / 讲义生成中 -->
      <div v-if="assistant.rewriting" class="msg msg--ai">
        <div class="msg-bubble msg-bubble--ai">
          <div class="ai-typing muted">
            <AppIcon name="loader" :size="13" class="spin" />
            正在逐页改写{{ assistant.rewriteTarget === 'script' ? '口播讲稿' : '课件讲义' }}并生成对比预览，请稍候…
          </div>
        </div>
      </div>
    </div>

    <!-- 底部输入区 -->
    <footer class="ai-foot">
      <!-- 自由提问下检测到出题/改稿意图时，一键切到可落盘模式 -->
      <div v-if="assistant.mode === 'ask' && looksLikeExercise" class="mode-nudge">
        <span>检测到你想出题：切到「出题草稿」可生成结构化题目并一键加入题库</span>
        <div class="nudge-actions">
          <button type="button" class="nudge-btn" @click="assistant.setMode('exercise')">切换模式</button>
          <button type="button" class="nudge-close" title="忽略本次提示" aria-label="忽略提示" @click="nudgeDismissed = true">
            <AppIcon name="x" :size="12" />
          </button>
        </div>
      </div>
      <div v-else-if="assistant.mode === 'ask' && looksLikeRewrite" class="mode-nudge">
        <span>想要直接修改讲稿？切到「改写讲稿」可逐页对比并一键写回</span>
        <div class="nudge-actions">
          <button type="button" class="nudge-btn" @click="assistant.setMode('rewrite')">切到改稿</button>
          <button type="button" class="nudge-close" title="忽略本次提示" aria-label="忽略提示" @click="nudgeDismissed = true">
            <AppIcon name="x" :size="12" />
          </button>
        </div>
      </div>

      <!-- 改写模式下的目标切换条 -->
      <div v-if="assistant.mode === 'rewrite'" class="ex-preset-strip">
        <span class="strip-lbl">改写目标：</span>
        <button
          type="button"
          class="strip-pill"
          :class="{ on: assistant.rewriteTarget === 'script' }"
          @click="assistant.setRewriteTarget('script')"
        >
          口播讲稿
        </button>
        <button
          type="button"
          class="strip-pill"
          :class="{ on: assistant.rewriteTarget === 'notes' }"
          @click="assistant.setRewriteTarget('notes')"
        >
          课件讲义
        </button>
        <span v-if="!assistant.draftMentions.length && currentPageNo > 0" class="strip-hint muted">
          未 @ 时改写当前第 {{ currentPageNo }} 页
        </span>
      </div>

      <!-- 出题草稿模式下的快捷风格条 -->
      <div v-if="assistant.mode === 'exercise'" class="ex-preset-strip">
        <span class="strip-lbl">风格：</span>
        <button
          type="button"
          class="strip-pill"
          :class="{ on: assistant.exercisePresetOverride === '' }"
          :title="`跟随默认（${exerciseStyleLabel(providers.exerciseStyle.preset)}）`"
          @click="assistant.exercisePresetOverride = ''"
        >
          跟随默认
        </button>
        <button
          v-for="opt in EXERCISE_STYLE_OPTIONS"
          :key="opt.value"
          type="button"
          class="strip-pill"
          :class="{ on: assistant.exercisePresetOverride === opt.value }"
          :title="opt.desc"
          @click="assistant.exercisePresetOverride = opt.value"
        >
          {{ opt.shortLabel }}
        </button>
      </div>

      <!-- 快捷模型切换 + 存为提示词模板 -->
      <div class="ai-tool-row">
        <label class="model-pick" title="临时切换本次对话/改稿/出题使用的服务商与模型">
          <AppIcon name="cpu" :size="12" />
          <select v-model="modelSelectValue" class="model-select" aria-label="切换模型">
            <option value="">{{ defaultTextModelLabel }}</option>
            <optgroup v-for="g in modelGroups" :key="g.providerId" :label="g.providerName">
              <option v-for="opt in g.options" :key="opt.value" :value="opt.value">
                {{ g.providerName }} · {{ opt.label }}
              </option>
            </optgroup>
          </select>
        </label>
        <button
          v-if="assistant.draftText.trim()"
          type="button"
          class="tool-mini-btn"
          title="将当前指令保存为个人常用模板"
          @click="openTemplatesDialog(true)"
        >
          <AppIcon name="plus" :size="12" />
          存为模板
        </button>
      </div>

      <MentionComposer
        v-model="assistant.draftText"
        :mentions="assistant.draftMentions"
        :catalog="assistant.catalog"
        :catalog-loading="assistant.catalogLoading"
        :busy="assistant.busy"
        :streaming="assistant.streaming"
        :placeholder="placeholderText"
        :submit-label="submitLabel"
        :focus-token="assistant.focusToken"
        @add-mention="assistant.addMention($event)"
        @remove-mention="assistant.removeMention($event)"
        @clear-mentions="assistant.clearMentions()"
        @submit="sendNow"
        @stop="assistant.stopStreaming()"
      />
    </footer>

    <!-- 个人提示词模板库弹窗 -->
    <el-dialog
      v-model="tplDialogOpen"
      title="个人提示词模板库"
      width="580px"
      append-to-body
      destroy-on-close
    >
      <div class="tpl-dlg">
        <div class="tpl-top">
          <div class="tpl-tabs">
            <button type="button" class="strip-pill" :class="{ on: tplFilter === 'all' }" @click="tplFilter = 'all'">
              全部 ({{ assistant.templates.length }})
            </button>
            <button
              type="button"
              class="strip-pill"
              :class="{ on: tplFilter === 'custom' }"
              @click="tplFilter = 'custom'"
            >
              我的模板 ({{ customTemplateCount }})
            </button>
            <button
              type="button"
              class="strip-pill"
              :class="{ on: tplFilter === 'builtin' }"
              @click="tplFilter = 'builtin'"
            >
              系统内置
            </button>
          </div>
          <div class="tpl-top-ops">
            <el-button size="small" @click="exportTemplatesJson">
              <AppIcon name="download" :size="13" /> 导出 JSON
            </el-button>
            <el-button size="small" @click="triggerImportTemplates">
              <AppIcon name="upload" :size="13" /> 导入
            </el-button>
            <el-button size="small" type="primary" @click="openNewTemplateForm(false)">
              <AppIcon name="plus" :size="13" /> 新建模板
            </el-button>
            <input
              ref="importFileInput"
              type="file"
              accept=".json,application/json"
              class="sr-only"
              @change="onImportTemplatesFile"
            />
          </div>
        </div>

        <!-- 新建 / 编辑模板表单 -->
        <div v-if="tplEditorOpen" class="tpl-form">
          <div class="tpl-form-row">
            <el-input v-model="tplForm.name" size="small" placeholder="模板名称（如：期末高频易错题）" maxlength="40" />
            <el-select v-model="tplForm.mode" size="small" style="width: 118px">
              <el-option value="ask" label="自由提问" />
              <el-option value="rewrite" label="改写讲稿" />
              <el-option value="exercise" label="出题草稿" />
            </el-select>
            <el-select v-if="tplForm.mode === 'rewrite'" v-model="tplForm.target" size="small" style="width: 112px">
              <el-option value="script" label="口播讲稿" />
              <el-option value="notes" label="课件讲义" />
            </el-select>
            <el-select
              v-else-if="tplForm.mode === 'exercise'"
              v-model="tplForm.stylePreset"
              size="small"
              style="width: 118px"
            >
              <el-option value="" label="跟随默认风格" />
              <el-option
                v-for="opt in EXERCISE_STYLE_OPTIONS"
                :key="opt.value"
                :value="opt.value"
                :label="opt.shortLabel"
              />
            </el-select>
          </div>
          <el-input
            v-model="tplForm.prompt"
            type="textarea"
            :rows="3"
            maxlength="2000"
            show-word-limit
            placeholder="输入可复用的指令正文（套用时会自动切到对应模式并填入输入框）"
          />
          <div class="tpl-form-actions">
            <el-button size="small" @click="tplEditorOpen = false">取消</el-button>
            <el-button size="small" type="primary" :loading="tplSaving" @click="submitTemplateForm">保存模板</el-button>
          </div>
        </div>

        <!-- 模板列表 -->
        <div class="tpl-list">
          <div v-if="!filteredTemplates.length" class="tpl-empty muted">
            暂无自定义模板，点击右上角「新建模板」或在输入框点击「存为模板」沉淀你的常用备课指令。
          </div>
          <article v-for="tpl in filteredTemplates" :key="tpl.id" class="tpl-card">
            <div class="tpl-card-head">
              <div class="tpl-card-title">
                <strong>{{ tpl.name }}</strong>
                <span class="chip chip--outline">{{ MODE_LABEL[tpl.mode] }}</span>
                <span v-if="tpl.mode === 'rewrite' && tpl.target" class="tpl-sub-tag">
                  {{ tpl.target === 'script' ? '口播讲稿' : '课件讲义' }}
                </span>
                <span v-if="tpl.builtin" class="tpl-sub-tag">内置</span>
              </div>
              <div class="tpl-card-ops">
                <el-button size="small" type="primary" plain @click="useTemplateItem(tpl)">套用</el-button>
                <el-button size="small" link @click="editTemplate(tpl)">
                  {{ tpl.builtin ? '复制编辑' : '编辑' }}
                </el-button>
                <el-button v-if="!tpl.builtin" size="small" link type="danger" @click="assistant.deleteTemplate(tpl.id)">
                  删除
                </el-button>
              </div>
            </div>
            <p class="tpl-prompt">{{ tpl.prompt }}</p>
          </article>
        </div>
      </div>
    </el-dialog>
  </aside>
</template>

<style scoped>
.ai-drawer {
  position: relative;
  flex: 0 0 auto;
  display: flex;
  flex-direction: column;
  min-height: 0;
  border-left: 1px solid var(--border);
  background: var(--bg-surface);
  box-shadow: var(--edge-left);
  z-index: 20;
}

.ai-drawer.embedded {
  width: 100%;
  height: 100%;
  flex: 1 1 auto;
  border-left: 0;
  box-shadow: none;
  z-index: 1;
}

.ai-drawer.overlay {
  position: absolute;
  top: 0;
  right: 0;
  bottom: 0;
  z-index: 60;
  border-left: 1px solid var(--border-strong);
  box-shadow: -12px 0 36px rgba(15, 29, 24, 0.14), -2px 0 8px rgba(15, 29, 24, 0.06);
}

:global(.dark) .ai-drawer.embedded {
  width: 100%;
  height: 100%;
  flex: 1 1 auto;
  border-left: 0;
  box-shadow: none;
  z-index: 1;
}

.ai-drawer.overlay {
  box-shadow: -14px 0 42px rgba(0, 0, 0, 0.52), -2px 0 10px rgba(0, 0, 0, 0.3);
}

.ai-drawer.dragging {
  user-select: none;
}

.ai-resizer {
  position: absolute;
  top: 0;
  bottom: 0;
  left: -3px;
  width: 6px;
  cursor: col-resize;
  z-index: 5;
}

.ai-resizer:hover {
  background: color-mix(in srgb, var(--accent) 26%, transparent);
}

.ai-head {
  flex: 0 0 auto;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
  padding: 9px 10px;
  border-bottom: 1px solid var(--border);
  background: var(--bg-surface);
}

.ai-head.is-draggable {
  cursor: grab;
  user-select: none;
}

.ai-head.is-draggable:active {
  cursor: grabbing;
}

.ai-drag-grip {
  display: inline-flex;
  align-items: center;
  color: var(--text-3);
  opacity: 0.6;
  margin-right: -3px;
  transition: opacity var(--dur-fast), color var(--dur-fast);
}

.ai-head.is-draggable:hover .ai-drag-grip {
  opacity: 1;
  color: var(--text-2);
}

.ai-head-left {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}

.ai-badge {
  width: 26px;
  height: 26px;
  border-radius: 8px;
  display: grid;
  place-items: center;
  background: var(--accent-soft);
  color: var(--accent);
  flex: 0 0 auto;
}

.ai-titles {
  display: flex;
  flex-direction: column;
  min-width: 0;
}

.ai-titles h2 {
  margin: 0;
  font-size: var(--fs-md);
  font-weight: 600;
  line-height: 1.25;
  white-space: nowrap;
}

.ai-scope {
  font-size: 11px;
  color: var(--text-3);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  max-width: 150px;
}

.ai-head-ops {
  display: flex;
  align-items: center;
  gap: 4px;
  flex: 0 0 auto;
}

.ai-mode-seg {
  display: inline-flex;
  padding: 2px;
  border-radius: var(--r-pill);
  background: var(--bg-subtle);
}

.seg-btn {
  padding: 3px 9px;
  border: 0;
  border-radius: var(--r-pill);
  background: transparent;
  color: var(--text-2);
  font-size: 11.5px;
  cursor: pointer;
  white-space: nowrap;
}

.seg-btn.on {
  background: var(--bg-surface);
  color: var(--text-1);
  font-weight: 600;
  box-shadow: 0 1px 2px rgba(0, 0, 0, 0.08);
}

.icon-btn {
  width: 26px;
  height: 26px;
  display: grid;
  place-items: center;
  border: 0;
  border-radius: var(--r-sm);
  background: transparent;
  color: var(--text-2);
  cursor: pointer;
}

.icon-btn:hover {
  background: var(--bg-hover);
  color: var(--text-1);
}

.ai-key-banner {
  flex: 0 0 auto;
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 7px 12px;
  background: color-mix(in srgb, #c67227 12%, transparent);
  color: #b46117;
  font-size: var(--fs-xs);
  border-bottom: 1px solid var(--border);
}

.ai-body {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding: 12px;
  display: flex;
  flex-direction: column;
  gap: 12px;
  background: var(--bg-app);
}

.ai-empty {
  margin: auto 0;
  display: flex;
  flex-direction: column;
  gap: 12px;
  padding: 8px 2px;
}

.ai-empty-hero {
  text-align: center;
  padding: 6px 8px;
}

.ai-empty--editor {
  gap: 10px;
  padding: 4px 0;
}

.ai-empty-hero--editor {
  padding: 4px 4px 2px;
}

.editor-page-pill {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  max-width: 100%;
  margin-bottom: 8px;
  padding: 3px 10px;
  border-radius: var(--r-pill);
  background: var(--accent-weak);
  color: var(--accent);
  font-size: 11.5px;
  font-weight: 600;
}

.editor-page-pill-txt {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.hero-ico {
  color: var(--accent);
  margin-bottom: 6px;
}

.ai-empty-hero h3 {
  margin: 0 0 6px;
  font-size: var(--fs-md);
  font-weight: 600;
}

.ai-empty-hero h3 code {
  padding: 1px 5px;
  border-radius: 4px;
  background: var(--accent-soft);
  color: var(--accent);
}

.ai-empty-hero p {
  margin: 0;
  font-size: var(--fs-xs);
  line-height: 1.6;
}

.ai-starters {
  display: flex;
  flex-direction: column;
  gap: 7px;
}

.starter-card {
  display: flex;
  flex-direction: column;
  gap: 3px;
  padding: 9px 11px;
  border: 1px solid var(--border);
  border-radius: var(--r-card);
  background: var(--bg-surface);
  text-align: left;
  cursor: pointer;
  transition: border-color var(--dur-fast), transform var(--dur-fast);
}

.starter-card:hover {
  border-color: var(--accent);
}

.st-tag {
  font-size: 11px;
  font-weight: 600;
  color: var(--accent);
}

.st-txt {
  font-size: var(--fs-xs);
  color: var(--text-2);
  line-height: 1.45;
}

.msg {
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.msg--user {
  align-items: flex-end;
}

.msg--ai {
  align-items: stretch;
}

.msg-mentions {
  display: flex;
  flex-wrap: wrap;
  justify-content: flex-end;
  gap: 4px;
}

.msg-at {
  padding: 1px 7px;
  border-radius: var(--r-pill);
  background: var(--accent-soft);
  color: var(--accent);
  font-size: 11px;
  font-weight: 500;
}

.msg-sources {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  font-size: 11px;
  color: var(--text-3);
  padding: 0 2px;
}

.msg-bubble {
  border-radius: var(--r-card);
  padding: 9px 12px;
  font-size: var(--fs-sm);
  line-height: 1.6;
  word-break: break-word;
}

.msg-bubble--user {
  max-width: 90%;
  background: var(--accent);
  color: #fff;
  white-space: pre-wrap;
}

.mode-pill {
  display: inline-block;
  margin-right: 5px;
  padding: 0 5px;
  border-radius: 4px;
  background: rgba(255, 255, 255, 0.22);
  font-size: 11px;
  font-weight: 600;
}

.msg-bubble--ai {
  background: var(--bg-surface);
  border: 1px solid var(--border);
  color: var(--text-1);
}

.md-body :deep(.md-p) {
  margin: 0 0 6px;
}
.md-body :deep(.md-p:last-child) {
  margin-bottom: 0;
}
.md-body :deep(.md-h) {
  margin: 8px 0 4px;
  font-size: var(--fs-sm);
  font-weight: 600;
}
.md-body :deep(.md-list) {
  margin: 4px 0 6px;
  padding-left: 18px;
}
.md-body :deep(.md-list li) {
  margin: 2px 0;
}
.md-body :deep(code) {
  padding: 1px 4px;
  border-radius: 4px;
  background: var(--bg-subtle);
  font-size: 0.9em;
}
.md-body :deep(.md-pre) {
  margin: 6px 0;
  padding: 8px 10px;
  border-radius: var(--r-sm);
  background: var(--bg-subtle);
  overflow-x: auto;
  font-size: 12px;
}

.draft-wrap {
  margin-top: 10px;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.draft-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.draft-card {
  padding: 9px 10px;
  border: 1px solid var(--border);
  border-radius: var(--r-sm);
  background: var(--bg-elevated);
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.draft-card.imported {
  opacity: 0.8;
  border-style: dashed;
}

.dc-head {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
}

.dc-check-wrap {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  cursor: pointer;
}

.dc-no {
  font-size: 11px;
  color: var(--text-3);
  font-weight: 600;
}

.diff-pill {
  padding: 1px 6px;
  border-radius: var(--r-pill);
  font-size: 11px;
  font-weight: 600;
  background: var(--bg-subtle);
  color: var(--text-2);
}
.diff-pill.d--难 {
  background: color-mix(in srgb, #b44b60 15%, transparent);
  color: #b44b60;
}
.diff-pill.d--中 {
  background: color-mix(in srgb, #c67227 14%, transparent);
  color: #b46117;
}
.diff-pill.d--易 {
  background: color-mix(in srgb, #2d865e 14%, transparent);
  color: #2d865e;
}

.imported-tag {
  margin-left: auto;
  display: inline-flex;
  align-items: center;
  gap: 3px;
  font-size: 11px;
  color: #2d865e;
  font-weight: 600;
}

.dc-one-btn {
  margin-left: auto;
  padding: 0 4px;
}

.dc-stem {
  margin: 0;
  font-size: var(--fs-sm);
  line-height: 1.55;
  white-space: pre-wrap;
}

.dc-opts {
  margin: 0;
  padding: 0;
  list-style: none;
  display: flex;
  flex-direction: column;
  gap: 3px;
  font-size: var(--fs-xs);
}

.dc-opts li {
  display: flex;
  gap: 5px;
  color: var(--text-2);
}

.dc-opts li.right {
  color: #1b785c;
  font-weight: 600;
}
:global(.dark) .dc-opts li.right {
  color: #4dd4a6;
}

.dc-meta-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
}

.dc-kps {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
}

.kp-mini {
  padding: 1px 6px;
  border-radius: var(--r-pill);
  background: var(--bg-subtle);
  color: var(--text-3);
  font-size: 10.5px;
}

.dc-exp-toggle {
  border: 0;
  background: transparent;
  color: var(--accent);
  font-size: 11px;
  cursor: pointer;
  padding: 0;
  white-space: nowrap;
}

.dc-answer-box {
  padding: 7px 9px;
  border-radius: var(--r-sm);
  background: var(--bg-surface);
  border: 1px solid var(--border);
  font-size: var(--fs-xs);
  display: flex;
  flex-direction: column;
  gap: 4px;
  white-space: pre-wrap;
}

.draft-bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding-top: 4px;
}

.all-imported {
  font-size: var(--fs-xs);
}

.msg-foot {
  margin-top: 6px;
  font-size: 10.5px;
  text-align: right;
}

.ai-typing {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: var(--fs-xs);
}

.spin {
  animation: ai-spin 1s linear infinite;
}

@keyframes ai-spin {
  to {
    transform: rotate(360deg);
  }
}

.ai-foot {
  flex: 0 0 auto;
  padding: 8px 10px 10px;
  border-top: 1px solid var(--border);
  background: var(--bg-surface);
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.mode-nudge {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 5px 8px;
  border-radius: var(--r-sm);
  background: var(--accent-soft);
  color: var(--accent);
  font-size: 11.5px;
}

.nudge-actions {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  flex: 0 0 auto;
}

.nudge-btn {
  border: 0;
  border-radius: var(--r-pill);
  padding: 2px 8px;
  background: var(--accent);
  color: #fff;
  font-size: 11px;
  cursor: pointer;
  white-space: nowrap;
}

.nudge-close {
  width: 20px;
  height: 20px;
  display: grid;
  place-items: center;
  border: 0;
  border-radius: 50%;
  background: transparent;
  color: var(--accent);
  opacity: 0.72;
  cursor: pointer;
}

.nudge-close:hover {
  opacity: 1;
  background: color-mix(in srgb, var(--accent) 14%, transparent);
}

.ex-preset-strip {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 4px;
}

.strip-lbl {
  font-size: 11px;
  color: var(--text-3);
}

.strip-pill {
  padding: 2px 8px;
  border: 1px solid var(--border);
  border-radius: var(--r-pill);
  background: var(--bg-subtle);
  color: var(--text-2);
  font-size: 11px;
  cursor: pointer;
}

.strip-pill.on {
  border-color: var(--accent);
  background: var(--accent-soft);
  color: var(--accent);
  font-weight: 600;
}

.strip-hint {
  margin-left: auto;
  font-size: 11px;
}

.ai-mode-bar {
  flex: 0 0 auto;
  padding: 6px 12px;
  border-bottom: 1px solid var(--border);
  background: var(--bg-surface);
}

.ai-mode-bar .ai-mode-seg {
  display: grid;
  grid-template-columns: repeat(3, 1fr);
  width: 100%;
}

.ai-mode-bar .seg-btn {
  text-align: center;
  padding: 4px 6px;
}

.dock-chip-btn,
.tpl-chip-btn {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 3px 7px;
  border: 1px solid var(--border);
  border-radius: var(--r-pill);
  background: var(--bg-subtle);
  color: var(--text-2);
  font-size: 11.5px;
  white-space: nowrap;
  cursor: pointer;
  transition: border-color var(--dur-fast), color var(--dur-fast), background-color var(--dur-fast);
}

.dock-chip-btn:hover,
.tpl-chip-btn:hover {
  border-color: var(--accent);
  color: var(--accent);
}

.dock-chip-btn.pinned {
  border-color: color-mix(in srgb, var(--accent) 45%, transparent);
  background: var(--accent-soft);
  color: var(--accent);
  font-weight: 600;
}

.ai-tool-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.model-pick {
  flex: 1 1 auto;
  display: inline-flex;
  align-items: center;
  gap: 5px;
  min-width: 0;
  max-width: 72%;
  padding: 2px 8px;
  border: 1px solid var(--border);
  border-radius: var(--r-pill);
  background: var(--bg-subtle);
  color: var(--text-2);
  font-size: 11px;
}

.model-select {
  flex: 1 1 auto;
  min-width: 0;
  border: 0;
  background: transparent;
  color: var(--text-1);
  font-size: 11px;
  font-family: inherit;
  outline: none;
  max-width: 100%;
  text-overflow: ellipsis;
  cursor: pointer;
}

.tool-mini-btn {
  display: inline-flex;
  align-items: center;
  gap: 3px;
  padding: 2px 8px;
  border: 1px solid var(--border);
  border-radius: var(--r-pill);
  background: transparent;
  color: var(--text-2);
  font-size: 11px;
  cursor: pointer;
  white-space: nowrap;
}

.tool-mini-btn:hover {
  border-color: var(--accent);
  color: var(--accent);
}

/* 改写讲稿 / 讲义预览卡片 */
.rw-chars {
  font-size: 11px;
  color: var(--text-2);
}

.rw-chars em {
  font-style: normal;
  color: var(--accent);
  margin-left: 2px;
}

.rw-topic {
  font-size: 11px;
  margin-bottom: 4px;
}

.rw-tools {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 6px;
}

.rw-before-box {
  margin-bottom: 6px;
  padding: 7px 9px;
  border-radius: var(--r-sm);
  border: 1px dashed var(--border);
  background: var(--bg-subtle);
  font-size: 12px;
  line-height: 1.55;
  color: var(--text-2);
}

.rw-before-lbl {
  font-size: 10.5px;
  font-weight: 600;
  color: var(--text-3);
  margin-bottom: 3px;
}

.rw-before-box p {
  margin: 0;
  white-space: pre-wrap;
}

.rw-editor {
  width: 100%;
  box-sizing: border-box;
  padding: 7px 9px;
  border: 1px solid var(--border);
  border-radius: var(--r-sm);
  background: var(--bg-surface);
  color: var(--text-1);
  font: inherit;
  font-size: 12.5px;
  line-height: 1.6;
  resize: vertical;
}

.rw-editor:focus {
  outline: none;
  border-color: var(--accent);
}

.rw-editor:disabled {
  opacity: 0.72;
  background: var(--bg-subtle);
}

.rw-bar-left {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 10px;
}

.rw-sync-opt {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  font-size: 11.5px;
  color: var(--text-2);
  cursor: pointer;
}

/* 提示词模板库弹窗 */
.tpl-dlg {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.tpl-top {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.tpl-tabs,
.tpl-top-ops {
  display: flex;
  align-items: center;
  gap: 6px;
}

.tpl-form {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 10px 12px;
  border: 1px solid var(--accent);
  border-radius: var(--r-card);
  background: var(--bg-subtle);
}

.tpl-form-row {
  display: flex;
  align-items: center;
  gap: 8px;
}

.tpl-form-actions {
  display: flex;
  justify-content: flex-end;
  gap: 6px;
}

.tpl-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
  max-height: 52vh;
  overflow-y: auto;
}

.tpl-empty {
  padding: 20px 12px;
  text-align: center;
  font-size: var(--fs-sm);
}

.tpl-card {
  padding: 10px 12px;
  border: 1px solid var(--border);
  border-radius: var(--r-card);
  background: var(--bg-surface);
}

.tpl-card-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin-bottom: 5px;
}

.tpl-card-title {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  font-size: var(--fs-sm);
}

.tpl-sub-tag {
  font-size: 11px;
  padding: 1px 6px;
  border-radius: var(--r-pill);
  background: var(--bg-subtle);
  color: var(--text-3);
}

.tpl-card-ops {
  display: flex;
  align-items: center;
  gap: 4px;
  flex: 0 0 auto;
}

.tpl-prompt {
  margin: 0;
  font-size: 12.5px;
  line-height: 1.55;
  color: var(--text-2);
  white-space: pre-wrap;
}

.sr-only {
  position: absolute;
  width: 1px;
  height: 1px;
  overflow: hidden;
  clip: rect(0 0 0 0);
  white-space: nowrap;
}

.msg-at-more {
  border: 1px solid var(--border);
  border-radius: var(--r-pill);
  padding: 1px 7px;
  background: var(--bg-surface);
  color: var(--text-2);
  font-size: 11px;
  cursor: pointer;
}

.msg-at-more:hover {
  border-color: var(--accent);
  color: var(--accent);
}

.msg-sources-btn {
  border: 0;
  padding: 0;
  background: transparent;
  text-align: left;
  cursor: pointer;
  max-width: 100%;
}

.msg-sources-btn .msg-sources-txt {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.msg-sources-btn.open .msg-sources-txt {
  white-space: normal;
  word-break: break-word;
}

@media (max-width: 1120px) {
  .ai-drawer {
    position: absolute;
    top: 0;
    right: 0;
    bottom: 0;
    max-width: calc(100vw - 56px);
    box-shadow: var(--shadow-2);
  }
}
</style>
