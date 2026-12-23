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
  QuestionType,
  RewriteTarget,
} from '@/api/client'
import { copyText } from '@/lib/desktop'
import { detectExerciseIntent, detectRewriteIntent } from '@/lib/assistantIntent'
import { EXERCISE_STYLE_OPTIONS, exerciseStyleLabel } from '@/lib/exerciseStyle'
import { makeChapterSessionScope, useAssistantStore } from '@/stores/assistant'
import { useLiveStore } from '@/stores/live'
import { useProviderStore } from '@/stores/providers'

const props = withDefaults(
  defineProps<{
    /** 内嵌到课件页 / 编辑讲稿页 / 自由提问页中：占满容器，不显示右侧拖拽条 */
    embedded?: boolean
    /** 独立整页模式（自由提问页）：隐藏顶栏关闭按钮，展开阅读宽度 */
    fullPage?: boolean
    /** 锁定单一模式：课件/编辑页 = rewrite，习题页 = exercise，自由提问页 = ask */
    lockedMode?: AssistantMode
    /** 外部指定当前章节（如自由提问页手动切换 PPT） */
    chapterOverride?: string
    /** 外部指定会话作用域（由独立提问页左侧历史目录托管） */
    scopeOverride?: string
    /** 隐藏内置历史目录按钮（独立提问页已在左侧常驻目录） */
    hideHistoryBar?: boolean
    /** 场景提示：editor（编辑讲稿页）使用聚焦本页改稿的空态卡片 */
    context?: 'default' | 'editor'
    /** 兼容保留，不再启用拖拽放大 */
    draggablePanel?: boolean
    maximized?: boolean
  }>(),
  {
    embedded: false,
    fullPage: false,
    lockedMode: undefined,
    chapterOverride: '',
    scopeOverride: '',
    hideHistoryBar: false,
    context: 'default',
    draggablePanel: false,
    maximized: false,
  },
)

const emit = defineEmits<{
  close: []
  'drag-start': [event: MouseEvent]
  'toggle-maximize': []
  'history-updated': []
}>()

const assistant = useAssistantStore()
const live = useLiveStore()
const providers = useProviderStore()
const router = useRouter()

const scrollEl = ref<HTMLElement | null>(null)
const drawerEl = ref<HTMLElement | null>(null)
const dragging = ref(false)
/** 内置轻量历史目录浮层（抽屉内切换同一 PPT 的多条对话 + 多选删除） */
const historyPanelOpen = ref(false)
const historyManageMode = ref(false)
const pickedSessionScopes = ref<string[]>([])
const localSessionScope = ref('')
const msgSelectMode = ref(false)
const pickedMsgIds = ref<string[]>([])
const lastPickedMsgId = ref('')
const deletingMsgs = ref(false)

function toggleMsgSelectMode() {
  msgSelectMode.value = !msgSelectMode.value
  pickedMsgIds.value = []
  lastPickedMsgId.value = ''
}

/** 找到某条用户提问紧跟在后面的配对 AI 回答 ID（含提问本身） */
function pairedTurnIds(userMsgId: string): string[] {
  const list = assistant.messages
  const idx = list.findIndex((m) => m.id === userMsgId)
  if (idx < 0) return [userMsgId]
  const out = [list[idx].id]
  if (list[idx].role === 'user') {
    for (let i = idx + 1; i < list.length && list[i].role !== 'user'; i += 1) {
      out.push(list[i].id)
    }
  }
  return out
}

/** 找到某条 AI 回答对应的上一条用户提问 ID（没有则返回空） */
function parentUserMsgId(aiMsgId: string): string {
  const list = assistant.messages
  const idx = list.findIndex((m) => m.id === aiMsgId)
  if (idx <= 0 || list[idx].role === 'user') return ''
  for (let i = idx - 1; i >= 0; i -= 1) {
    if (list[i].role === 'user') return list[i].id
  }
  return ''
}

function expandWithPairedReplies(ids: string[]): string[] {
  const out = new Set<string>()
  for (const id of ids) {
    for (const pid of pairedTurnIds(id)) out.add(pid)
  }
  return [...out]
}

function onMsgSelectClick(msgId: string, event: MouseEvent) {
  if (!msgSelectMode.value) return
  event.preventDefault()
  event.stopPropagation()
  if (event.shiftKey && lastPickedMsgId.value) {
    const allIds = assistant.messages.map((m) => m.id)
    const a = allIds.indexOf(lastPickedMsgId.value)
    const b = allIds.indexOf(msgId)
    if (a >= 0 && b >= 0) {
      const range = allIds.slice(Math.min(a, b), Math.max(a, b) + 1)
      pickedMsgIds.value = expandWithPairedReplies([...pickedMsgIds.value, ...range])
      lastPickedMsgId.value = msgId
      return
    }
  }
  const msg = assistant.messages.find((m) => m.id === msgId)
  if (msg?.role === 'user') {
    const group = pairedTurnIds(msgId)
    const groupSet = new Set(group)
    if (pickedMsgIds.value.includes(msgId)) {
      pickedMsgIds.value = pickedMsgIds.value.filter((id) => !groupSet.has(id))
    } else {
      pickedMsgIds.value = [...new Set([...pickedMsgIds.value, ...group])]
    }
  } else {
    const parentId = parentUserMsgId(msgId)
    if (parentId && pickedMsgIds.value.includes(parentId)) {
      const groupSet = new Set(pairedTurnIds(parentId))
      pickedMsgIds.value = pickedMsgIds.value.filter((id) => !groupSet.has(id))
    } else if (pickedMsgIds.value.includes(msgId)) {
      pickedMsgIds.value = pickedMsgIds.value.filter((id) => id !== msgId)
    } else {
      pickedMsgIds.value = [...pickedMsgIds.value, msgId]
    }
  }
  lastPickedMsgId.value = msgId
}

function togglePickAllMsgs() {
  const all = assistant.messages.map((m) => m.id)
  pickedMsgIds.value = pickedMsgIds.value.length === all.length ? [] : all
}

async function deletePickedMessages() {
  if (!pickedMsgIds.value.length || deletingMsgs.value) return
  try {
    await ElMessageBox.confirm(`将删除已选的 ${pickedMsgIds.value.length} 条对话消息，删除后不可恢复。`, '删除选定对话', {
      confirmButtonText: '删除',
      cancelButtonText: '取消',
      type: 'warning',
      confirmButtonClass: 'el-button--danger',
    })
  } catch {
    return
  }
  deletingMsgs.value = true
  try {
    await assistant.deleteMessages([...pickedMsgIds.value])
    pickedMsgIds.value = []
    lastPickedMsgId.value = ''
    msgSelectMode.value = false
    emit('history-updated')
  } finally {
    deletingMsgs.value = false
  }
}

/** 记录每条消息里哪些草稿（题目或改写页）处于取消勾选状态（key = `${msgId}:${draftId}`） */
const uncheckedMap = reactive<Record<string, boolean>>({})
/** 记录哪些草稿题展开了参考答案与解析 */
const expandedDraftMap = reactive<Record<string, boolean>>({})
/** 记录哪些改写卡片展开了原文对比 */
const showBeforeMap = reactive<Record<string, boolean>>({})
/** 记录老师在改写卡片里手动微调后的正文（key = `${msgId}:${draftId}`） */
const editedRewriteMap = reactive<Record<string, string>>({})
/** 改写讲稿统一直接写回口播讲稿 */
const syncScriptOnApply = reactive<Record<string, boolean>>({})
/** 记录哪些已发送消息展开了完整 `@` 引用列表 / 来源列表 */
const expandedMsgMentions = reactive<Record<string, boolean>>({})
const expandedMsgSources = reactive<Record<string, boolean>>({})

const TYPE_LABEL: Record<QuestionType, string> = {
  single: '单选题',
  multiple: '多选题',
  judge: '判断题',
  blank: '填空题',
  short: '简答题',
}

const currentChapterId = computed(() => (props.chapterOverride || live.currentId || '').trim())
const currentGroupId = computed(() => {
  if (props.chapterOverride) {
    const g = live.groupOf(props.chapterOverride)
    if (g) return g.virtual ? '__unassigned' : g.id
  }
  const g = live.currentGroup
  if (!g) return ''
  return g.virtual ? '__unassigned' : g.id
})
const currentPageNo = computed(() => (props.chapterOverride && props.chapterOverride !== live.currentId ? 0 : live.page?.index || 0))
const currentPageTopic = computed(() => {
  const row = live.detail?.pageRows?.find((r) => r.index === currentPageNo.value)
  return (row?.topic || live.page?.topic || '').trim()
})
const currentChapterTitle = computed(() => {
  const cid = currentChapterId.value
  const match = live.courses.find((c) => c.id === cid)
  return (match?.title || cid || '当前课件').replace(/\.(pptx?|pdf)$/i, '')
})

const effectiveMode = computed<AssistantMode>(() => props.lockedMode ?? assistant.mode)

watch(
  () => props.lockedMode,
  (m) => {
    if (m) {
      assistant.setMode(m)
      if (m === 'rewrite') assistant.setRewriteTarget('script')
    }
  },
  { immediate: true },
)

/** 每个 PPT（单章）独立隔离 AI 历史作用域 */
const defaultChapterScope = computed(() => {
  const cid = currentChapterId.value || '__global'
  const tag = props.lockedMode || 'main'
  return `ch:${cid}::${tag}`
})

watch(
  [currentChapterId, effectiveMode],
  ([cid, mode]) => {
    assistant.switchDraftBucket(mode, cid)
    localSessionScope.value = defaultChapterScope.value
    historyPanelOpen.value = false
    historyManageMode.value = false
    pickedSessionScopes.value = []
    msgSelectMode.value = false
    pickedMsgIds.value = []
    lastPickedMsgId.value = ''
  },
  { immediate: true },
)

const historyScope = computed(() => props.scopeOverride || localSessionScope.value || defaultChapterScope.value)

const drawerTitle = computed(() => {
  if (effectiveMode.value === 'rewrite') return 'AI 改写讲稿'
  if (effectiveMode.value === 'exercise') return 'AI 自由出题'
  return '自由提问'
})

const scopeName = computed(() => currentChapterTitle.value)

const nudgeDismissed = ref(false)
watch(
  () => [assistant.draftText.trim(), assistant.mode] as const,
  ([txt]) => {
    if (!txt) nudgeDismissed.value = false
  },
)

const looksLikeExercise = computed(() => !props.lockedMode && !nudgeDismissed.value && detectExerciseIntent(assistant.draftText))

const looksLikeRewrite = computed(() => !props.lockedMode && !nudgeDismissed.value && detectRewriteIntent(assistant.draftText))

const placeholderText = computed(() => {
  if (effectiveMode.value === 'exercise') {
    return '输入 @知识点 描述出题要求，如「面向研究生出 5 道原理推导题」…'
  }
  if (effectiveMode.value === 'rewrite') {
    return '输入 @知识点 / @第N页 描述口播讲稿改写要求，如「讲得更通俗并补一个生活案例」…'
  }
  return '输入 @知识点 / @第N页 自由提问，如「给研究生补充前沿案例」「梳理学生常见误区」…'
})

const submitLabel = computed(() => {
  if (effectiveMode.value === 'exercise') return '生成草稿题'
  if (effectiveMode.value === 'rewrite') return '生成改写'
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

const activeModelLabel = computed(() => {
  const val = modelSelectValue.value
  if (!val) return defaultTextModelLabel.value
  for (const g of modelGroups.value) {
    const hit = g.options.find((o) => o.value === val)
    if (hit) return hit.label
  }
  return defaultTextModelLabel.value
})

const modelMenuOpen = ref(false)
const modelQuery = ref('')
const modelSearchEl = ref<HTMLInputElement | null>(null)

const filteredModelGroups = computed<ModelGroup[]>(() => {
  const q = modelQuery.value.trim().toLowerCase()
  if (!q) return modelGroups.value
  return modelGroups.value
    .map((g) => {
      const groupHit = g.providerName.toLowerCase().includes(q)
      const opts = groupHit ? g.options : g.options.filter((o) => o.label.toLowerCase().includes(q))
      return { ...g, options: opts }
    })
    .filter((g) => g.options.length > 0)
})

const showDefaultModelOption = computed(() => {
  const q = modelQuery.value.trim().toLowerCase()
  return !q || defaultTextModelLabel.value.toLowerCase().includes(q)
})

function pickModelOption(val: string) {
  modelSelectValue.value = val
  modelMenuOpen.value = false
}

watch(modelMenuOpen, async (open) => {
  if (!open) {
    modelQuery.value = ''
    return
  }
  await nextTick()
  modelSearchEl.value?.focus()
})

// 若保存的模型所属服务商已删掉或清掉 Key，自动回退默认
watch(modelGroups, (groups) => {
  if (!assistant.selectedProviderId) return
  const ok = groups.some((g) => g.providerId === assistant.selectedProviderId)
  if (!ok) assistant.setModelOverride('', '')
})

// 抽屉打开或切换章节/会话/图谱时刷新可 @ 索引与本 PPT 对话历史
watch(
  () =>
    [
      props.embedded || assistant.open,
      currentGroupId.value,
      currentChapterId.value,
      historyScope.value,
      live.knowledgeVersion,
      live.exerciseVersion,
    ] as const,
  ([open, gid, cid, sc]) => {
    if (!open || !live.online) return
    if (props.lockedMode) {
      assistant.setMode(props.lockedMode)
      if (props.lockedMode === 'rewrite') assistant.setRewriteTarget('script')
    }
    void assistant.loadCatalog(gid, cid, true)
    void assistant.loadHistory(sc, true)
    if (!props.hideHistoryBar) {
      void assistant.loadSessions(cid, props.lockedMode ?? '')
    }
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
  const maxAllowed = Math.max(360, window.innerWidth - 220)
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

function createNewLocalSession() {
  assistant.stopStreaming()
  localSessionScope.value = makeChapterSessionScope(currentChapterId.value)
  assistant.historyScope = localSessionScope.value
  assistant.messages = []
  historyPanelOpen.value = false
  assistant.focusToken += 1
}

function selectLocalSession(scope: string) {
  if (scope !== localSessionScope.value) assistant.stopStreaming()
  localSessionScope.value = scope
  historyPanelOpen.value = false
  void assistant.loadHistory(scope, true)
}

function togglePickedSession(scope: string) {
  if (pickedSessionScopes.value.includes(scope)) {
    pickedSessionScopes.value = pickedSessionScopes.value.filter((s) => s !== scope)
  } else {
    pickedSessionScopes.value = [...pickedSessionScopes.value, scope]
  }
}

async function deletePickedSessions() {
  if (!pickedSessionScopes.value.length) return
  try {
    await ElMessageBox.confirm(`将删除已选的 ${pickedSessionScopes.value.length} 条 AI 历史对话。`, '批量删除历史记录', {
      confirmButtonText: '删除',
      cancelButtonText: '取消',
      type: 'warning',
    })
  } catch {
    return
  }
  const deleting = [...pickedSessionScopes.value]
  await assistant.deleteSessions(deleting, currentChapterId.value, props.lockedMode ?? '')
  pickedSessionScopes.value = []
  historyManageMode.value = false
  if (deleting.includes(localSessionScope.value)) {
    localSessionScope.value = assistant.sessions[0]?.scope || defaultChapterScope.value
  }
}

async function onClearHistory() {
  if (!assistant.messages.length) return
  try {
    await ElMessageBox.confirm('将清空当前这条对话记录（不影响已入库的习题与讲稿）。', '清空对话记录', {
      confirmButtonText: '清空',
      cancelButtonText: '取消',
      type: 'warning',
    })
  } catch {
    return
  }
  await assistant.clearHistory(historyScope.value)
  if (!props.hideHistoryBar) {
    void assistant.loadSessions(currentChapterId.value, props.lockedMode ?? '')
  }
  emit('history-updated')
}

async function sendNow() {
  if (!providers.hasOwnKey) {
    ElMessage.warning('尚未配置文本模型 API Key，请先在「设置 → 模型服务」中配置')
    return
  }
  if (props.lockedMode) {
    assistant.setMode(props.lockedMode)
    if (props.lockedMode === 'rewrite') assistant.setRewriteTarget('script')
  }
  await assistant.send({
    scope: historyScope.value,
    groupId: currentGroupId.value,
    chapterId: currentChapterId.value,
    activePage: currentPageNo.value,
  })
  if (!props.hideHistoryBar) {
    void assistant.loadSessions(currentChapterId.value, props.lockedMode ?? '')
  }
  emit('history-updated')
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
  // 先走路由跳转让编辑页未保存守卫生效，再由 SlideEditorView 路由 watch 切换章节
  await router.push({
    name: 'slides',
    params: { courseId: item.chapterId || live.currentId, pageNo: String(item.page) },
  })
}

/* ------------------------------------------------------------ 提示词模板库操作 */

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

async function copyAssistantMsg(msg: AssistantMessage) {
  const text = (msg.content || '').trim()
  if (!text) return
  if (await copyText(text)) ElMessage.success('回答已复制')
  else ElMessage.warning('复制失败，请手动选中复制')
}

async function regenerateAssistantMsg(msg: AssistantMessage) {
  if (assistant.busy) return
  if (!providers.hasOwnKey) {
    ElMessage.warning('请先到「设置 → 模型服务」填写文本模型 API Key')
    return
  }
  await assistant.regenerateForMessage(msg.id, {
    scope: historyScope.value,
    groupId: currentGroupId.value,
    chapterId: currentChapterId.value,
    activePage: currentPageNo.value,
  })
  emit('history-updated')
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
      if (/^([-*_])\1{2,}$/.test(trimmed)) {
        closeLists()
        out.push('<hr class="md-hr" />')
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
    :class="{ dragging, overlay: !props.embedded && assistant.isOverlay, embedded: props.embedded, 'full-page': props.fullPage }"
    :style="props.embedded ? undefined : { width: `${assistant.width}px` }"
    :aria-label="drawerTitle"
  >
    <div v-if="!props.embedded" class="ai-resizer" title="左右拖动调整面板宽度" @mousedown="startResize" />

    <!-- 顶栏（极简：标题 + 历史目录 + 新建 + 清空/关闭） -->
    <header
      class="ai-head"
      :class="{ 'is-draggable': props.draggablePanel }"
      :title="props.draggablePanel ? '按住可拖拽至左侧或右侧停靠' : undefined"
      @mousedown="props.draggablePanel && emit('drag-start', $event)"
    >
      <div class="ai-head-left">
        <span v-if="props.draggablePanel" class="ai-drag-grip" aria-hidden="true">
          <AppIcon name="grip" :size="14" />
        </span>
        <span class="ai-badge" aria-hidden="true">
          <AppIcon name="sparkles" :size="14" />
        </span>
        <div class="ai-titles">
          <h2 v-if="!props.fullPage">{{ drawerTitle }}</h2>
          <span class="ai-scope" :class="{ 'is-primary': props.fullPage }" :title="scopeName">{{ scopeName }}</span>
        </div>
      </div>
      <div class="ai-head-ops">
        <button
          v-if="!props.hideHistoryBar"
          type="button"
          class="tpl-chip-btn"
          :class="{ on: historyPanelOpen }"
          title="查看当前课件的 AI 历史对话目录"
          @click="historyPanelOpen = !historyPanelOpen"
        >
          <AppIcon name="history" :size="13" />
          <span>历史</span>
        </button>
        <button
          v-if="assistant.messages.length"
          type="button"
          class="tpl-chip-btn"
          :class="{ on: msgSelectMode }"
          title="进入选择模式，左键点击对话选中后批量删除（支持 Shift 连选）"
          @click="toggleMsgSelectMode"
        >
          <AppIcon name="list-checks" :size="13" />
          <span>{{ msgSelectMode ? '取消' : '选择' }}</span>
        </button>
        <button
          v-if="!props.hideHistoryBar"
          type="button"
          class="icon-btn"
          title="新建对话"
          aria-label="新建对话"
          @click="createNewLocalSession"
        >
          <AppIcon name="plus" :size="14" />
        </button>
        <button
          v-if="assistant.messages.length && !msgSelectMode"
          type="button"
          class="icon-btn"
          title="清空当前对话"
          aria-label="清空当前对话"
          @click="onClearHistory"
        >
          <AppIcon name="trash" :size="14" />
        </button>
        <button
          v-if="!props.fullPage"
          type="button"
          class="icon-btn"
          title="收起"
          aria-label="收起"
          @click="closeDrawer"
        >
          <AppIcon name="x" :size="15" />
        </button>
      </div>
    </header>

    <!-- 抽屉内轻量历史目录（按当前 PPT 隔离，支持多选删除） -->
    <div v-if="!props.hideHistoryBar && historyPanelOpen" class="ai-hist-panel">
      <div class="ai-hist-head">
        <span class="ai-hist-title">本课件历史目录（{{ assistant.sessions.length }}）</span>
        <div class="ai-hist-ops">
          <button
            v-if="assistant.sessions.length"
            type="button"
            class="ai-hist-link"
            @click="historyManageMode = !historyManageMode; pickedSessionScopes = []"
          >
            {{ historyManageMode ? '取消' : '多选删除' }}
          </button>
          <button
            v-if="historyManageMode && pickedSessionScopes.length"
            type="button"
            class="ai-hist-link danger"
            @click="deletePickedSessions"
          >
            删除 ({{ pickedSessionScopes.length }})
          </button>
        </div>
      </div>
      <div v-if="!assistant.sessions.length" class="ai-hist-empty muted">暂无历史对话</div>
      <div v-else class="ai-hist-list">
        <button
          v-for="s in assistant.sessions"
          :key="s.scope"
          type="button"
          class="ai-hist-item"
          :class="{ on: s.scope === historyScope }"
          @click="historyManageMode ? togglePickedSession(s.scope) : selectLocalSession(s.scope)"
        >
          <input
            v-if="historyManageMode"
            type="checkbox"
            :checked="pickedSessionScopes.includes(s.scope)"
            @click.stop="togglePickedSession(s.scope)"
          />
          <span class="ai-hist-name" :title="s.title">{{ s.title }}</span>
          <span class="ai-hist-cnt num">{{ s.messageCount }}条</span>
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
    <div ref="scrollEl" class="ai-body" data-scroll-key="ai-body">
      <div
        v-if="!assistant.messages.length && !assistant.streaming && !assistant.generatingExercises && !assistant.rewriting"
        class="ai-empty"
        :class="{ 'ai-empty--editor': props.context === 'editor' }"
      >
        <template v-if="effectiveMode === 'rewrite'">
          <div class="ai-empty-hero ai-empty-hero--editor">
            <span v-if="currentPageNo" class="editor-page-pill">
              <AppIcon name="sparkles" :size="12" />
              <span class="editor-page-pill-txt">
                第 {{ currentPageNo }} 页<template v-if="currentPageTopic"> · {{ currentPageTopic }}</template>
              </span>
            </span>
            <h3>用 <code>@</code> 引用本页或知识点改写讲稿</h3>
            <p class="muted">对比原文后可一键写回口播讲稿</p>
          </div>
          <div class="ai-starters">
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
                useStarter('rewrite', '把这几页口播讲稿讲得更透彻一些，补充一个直观的生活或工程例子，保持自然口语。', {
                  target: 'script',
                  preferCurrentPage: Boolean(currentPageNo),
                })
              "
            >
              <span class="st-tag">扩写讲稿 · 补充直观案例</span>
              <span class="st-txt">@知识点 逐页扩写口播讲稿，对比后一键写回</span>
            </button>
            <button
              type="button"
              class="starter-card"
              @click="
                useStarter('rewrite', '精简压缩口播讲稿约 25%，删去重复解释和空话，保留核心逻辑。', {
                  target: 'script',
                  preferCurrentPage: Boolean(currentPageNo),
                })
              "
            >
              <span class="st-tag">精简讲稿 · 压缩篇幅</span>
              <span class="st-txt">提炼主干表达，控制微课时长</span>
            </button>
          </div>
        </template>
        <template v-else-if="effectiveMode === 'exercise'">
          <div class="ai-empty-hero">
            <AppIcon name="sparkles" :size="18" class="hero-ico" />
            <h3>用 <code>@</code> 引用知识点按需自由出题</h3>
            <p class="muted">描述难度、题型与场景要求，生成草稿题后可一键加入题库。</p>
          </div>
          <div class="ai-starters">
            <button
              type="button"
              class="starter-card"
              @click="
                useStarter(
                  'exercise',
                  '帮我生成 5 道面向研究生的更难题目，侧重原理推导与综合分析。',
                  { preset: 'graduate' },
                )
              "
            >
              <span class="st-tag">研究生拔高出题</span>
              <span class="st-txt">@知识点 侧重原理推导、边界条件与综合分析</span>
            </button>
            <button
              type="button"
              class="starter-card"
              @click="
                useStarter('exercise', '围绕所选知识点出 5 道更接地气、偏工程实践场景的题目，少考死记硬背。', {
                  preset: 'practical',
                })
              "
            >
              <span class="st-tag">接地气 · 实战场景出题</span>
              <span class="st-txt">@知识点 结合真实业务或代码情境命题</span>
            </button>
          </div>
        </template>
        <template v-else>
          <div class="ai-empty-hero">
            <AppIcon name="sparkles" :size="20" class="hero-ico" />
            <h3>围绕当前课件自由提问</h3>
            <p class="muted">输入 <code>@</code> 引用本章知识点、课件页或已有习题，支持教学深化、案例拓展与备课探讨</p>
          </div>
          <div class="ai-starters">
            <button
              type="button"
              class="starter-card"
              @click="useStarter('ask', '帮我剖析这个知识点学生最容易混淆的地方，并补充 2 个适合课堂互动的真实案例。')"
            >
              <span class="st-tag">剖析易混点 · 课堂互动案例</span>
              <span class="st-txt">@知识点 梳理教学重难点与高频误区</span>
            </button>
            <button
              type="button"
              class="starter-card"
              @click="useStarter('ask', '结合这个知识点，帮我补充面向研究生的学术前沿延伸与思考题思路。')"
            >
              <span class="st-tag">前沿延伸 · 教学拔高</span>
              <span class="st-txt">@知识点 拓展学科背景、工程演进与研讨切入点</span>
            </button>
          </div>
        </template>
      </div>

      <template v-for="msg in assistant.messages" :key="msg.id">
        <!-- 用户消息 -->
        <div
          v-if="msg.role === 'user'"
          class="msg msg--user"
          :class="{ selectable: msgSelectMode, picked: msgSelectMode && pickedMsgIds.includes(msg.id) }"
          @click.capture="onMsgSelectClick(msg.id, $event)"
        >
          <span v-if="msgSelectMode" class="msg-sel-check" :class="{ on: pickedMsgIds.includes(msg.id) }">
            <AppIcon v-if="pickedMsgIds.includes(msg.id)" name="check" :size="11" :stroke="2.6" />
          </span>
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
        <div
          v-else
          class="msg msg--ai"
          :class="{ selectable: msgSelectMode, picked: msgSelectMode && pickedMsgIds.includes(msg.id) }"
          @click.capture="onMsgSelectClick(msg.id, $event)"
        >
          <span v-if="msgSelectMode" class="msg-sel-check" :class="{ on: pickedMsgIds.includes(msg.id) }">
            <AppIcon v-if="pickedMsgIds.includes(msg.id)" name="check" :size="11" :stroke="2.6" />
          </span>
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

            <div v-if="!msgSelectMode && msg.content.trim()" class="msg-ai-ops">
              <button type="button" class="msg-op-btn" title="复制本条回答" @click="copyAssistantMsg(msg)">
                <AppIcon name="copy" :size="12" />
                <span>复制</span>
              </button>
              <button
                type="button"
                class="msg-op-btn"
                title="按上一条提问重新生成回答"
                :disabled="assistant.busy"
                @click="regenerateAssistantMsg(msg)"
              >
                <AppIcon name="rotate-cw" :size="12" />
                <span>重新生成</span>
              </button>
            </div>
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
          <details v-if="assistant.streamingReasoning" class="ai-reasoning" :open="!assistant.streamingText">
            <summary class="ai-reasoning-head">
              <AppIcon :name="assistant.streamingText ? 'sparkles' : 'loader'" :size="12" :class="{ spin: !assistant.streamingText }" />
              <span>{{ assistant.streamingText ? '已深度思考' : '正在深度思考…' }}</span>
            </summary>
            <div class="ai-reasoning-body">{{ assistant.streamingReasoning }}</div>
          </details>
          <div v-if="assistant.streamingText" class="md-body" v-html="renderMarkdown(assistant.streamingText)" />
          <div v-else-if="!assistant.streamingReasoning" class="ai-typing muted">
            <AppIcon name="loader" :size="13" class="spin" />
            {{ assistant.deepThinking ? '正在深度思考…' : '正在结合引用上下文思考…' }}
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

    <!-- 选择删除底栏 -->
    <div v-if="msgSelectMode" class="msg-select-bar">
      <div class="msb-left">
        <span class="msb-cnt num">已选 <b>{{ pickedMsgIds.length }}</b> / {{ assistant.messages.length }} 条</span>
        <button type="button" class="ai-hist-link" @click="togglePickAllMsgs">
          {{ pickedMsgIds.length === assistant.messages.length ? '取消全选' : '全选' }}
        </button>
      </div>
      <div class="msb-ops">
        <el-button size="small" @click="toggleMsgSelectMode">取消</el-button>
        <el-button
          size="small"
          type="danger"
          :disabled="!pickedMsgIds.length"
          :loading="deletingMsgs"
          @click="deletePickedMessages"
        >
          删除 ({{ pickedMsgIds.length }})
        </el-button>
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

      <!-- 非锁定模式下：模式切换条放在底部输入区上方 -->
      <div v-if="!props.lockedMode" class="ai-mode-bar ai-mode-bar--foot" role="tablist" aria-label="助手模式">
        <div class="ai-mode-seg">
          <button type="button" class="seg-btn" :class="{ on: assistant.mode === 'ask' }" @click="assistant.setMode('ask')">
            自由提问
          </button>
          <button type="button" class="seg-btn" :class="{ on: assistant.mode === 'rewrite' }" @click="assistant.setMode('rewrite')">
            改写讲稿
          </button>
          <button type="button" class="seg-btn" :class="{ on: assistant.mode === 'exercise' }" @click="assistant.setMode('exercise')">
            出题草稿
          </button>
        </div>
      </div>

      <!-- 改写讲稿提示 -->
      <div v-if="effectiveMode === 'rewrite' && !assistant.draftMentions.length && currentPageNo > 0" class="ex-preset-strip">
        <span class="strip-hint muted">未 @ 时默认改写当前第 {{ currentPageNo }} 页口播讲稿</span>
      </div>

      <!-- 出题草稿模式下的快捷风格条 -->
      <div v-if="effectiveMode === 'exercise'" class="ex-preset-strip">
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
      >
        <template #foot-left>
          <el-popover
            v-model:visible="modelMenuOpen"
            placement="top-start"
            trigger="click"
            :width="272"
            :show-arrow="false"
            :offset="8"
            popper-class="ai-model-popover"
          >
            <template #reference>
              <button
                type="button"
                class="model-pick"
                :class="{ open: modelMenuOpen }"
                title="临时切换本次使用的服务商与模型"
              >
                <AppIcon name="cpu" :size="13" />
                <span class="model-label">{{ activeModelLabel }}</span>
                <AppIcon name="chevron-down" :size="12" class="model-caret" />
              </button>
            </template>

            <div class="mp-wrap">
              <div class="mp-search">
                <input
                  ref="modelSearchEl"
                  v-model="modelQuery"
                  type="text"
                  class="mp-input"
                  placeholder="搜索模型..."
                  aria-label="搜索模型"
                />
              </div>
              <div class="mp-list" role="listbox" aria-label="选择模型">
                <button
                  v-if="showDefaultModelOption"
                  type="button"
                  class="mp-opt"
                  :class="{ on: !modelSelectValue }"
                  role="option"
                  :aria-selected="!modelSelectValue"
                  @click="pickModelOption('')"
                >
                  <span class="mp-opt-name">{{ defaultTextModelLabel }}</span>
                  <AppIcon v-if="!modelSelectValue" name="check" :size="14" class="mp-check" />
                </button>

                <template v-for="g in filteredModelGroups" :key="g.providerId">
                  <div class="mp-group-head">{{ g.providerName }}</div>
                  <button
                    v-for="opt in g.options"
                    :key="opt.value"
                    type="button"
                    class="mp-opt"
                    :class="{ on: opt.value === modelSelectValue }"
                    role="option"
                    :aria-selected="opt.value === modelSelectValue"
                    @click="pickModelOption(opt.value)"
                  >
                    <span class="mp-opt-name" :title="opt.label">{{ opt.label }}</span>
                    <AppIcon v-if="opt.value === modelSelectValue" name="check" :size="14" class="mp-check" />
                  </button>
                </template>

                <p v-if="!showDefaultModelOption && !filteredModelGroups.length" class="mp-empty">
                  未找到匹配的模型
                </p>
              </div>
            </div>
          </el-popover>
          <button
            type="button"
            class="think-toggle"
            :class="{ on: assistant.deepThinking }"
            :aria-pressed="assistant.deepThinking"
            title="仅为 AI 助手开启深度思考（回答更深入，首字略慢，不影响讲稿生成速度）"
            @click="assistant.toggleDeepThinking()"
          >
            <AppIcon name="sparkles" :size="12" />
            <span>深度思考</span>
          </button>
        </template>
      </MentionComposer>
    </footer>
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
  background: var(--bg-app);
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

.ai-drawer.full-page .ai-body {
  width: 100%;
  padding: 28px max(24px, calc((100% - 820px) / 2)) 16px;
  mask-image: linear-gradient(to bottom, transparent 0, transparent 14px, #000 52px, #000 100%);
  -webkit-mask-image: linear-gradient(to bottom, transparent 0, transparent 14px, #000 52px, #000 100%);
}

.ai-drawer.full-page .ai-foot {
  max-width: 868px;
  width: 100%;
  margin-inline: auto;
  padding-inline: 24px;
  border-top: 0;
  padding-top: 4px;
}

.ai-hist-panel {
  border-bottom: 1px solid var(--border);
  background: var(--bg-elevated);
  padding: 8px 12px;
  display: flex;
  flex-direction: column;
  gap: 6px;
  max-height: 220px;
}

.ai-hist-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.ai-hist-title {
  font-size: 12px;
  font-weight: 600;
  color: var(--text-2);
}

.ai-hist-ops {
  display: inline-flex;
  align-items: center;
  gap: 8px;
}

.ai-hist-link {
  border: 0;
  background: transparent;
  color: var(--accent);
  font-size: 12px;
  cursor: pointer;
  padding: 0;
}

.ai-hist-link.danger {
  color: var(--danger);
}

.ai-hist-list {
  display: flex;
  flex-direction: column;
  gap: 3px;
  overflow-y: auto;
}

.ai-hist-item {
  display: flex;
  align-items: center;
  gap: 6px;
  width: 100%;
  padding: 5px 8px;
  border: 0;
  border-radius: 7px;
  background: transparent;
  color: var(--text-2);
  font-size: 12px;
  text-align: left;
  cursor: pointer;
}

.ai-hist-item:hover {
  background: var(--bg-hover);
  color: var(--text-1);
}

.ai-hist-item.on {
  background: var(--accent-weak);
  color: var(--accent);
  font-weight: 600;
}

.ai-hist-name {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.ai-hist-cnt {
  flex: 0 0 auto;
  font-size: 11px;
  color: var(--text-3);
}

.ai-hist-empty {
  font-size: 12px;
  padding: 4px 0;
}

.ai-mode-bar--foot {
  border-bottom: 0;
  padding: 0 0 6px;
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

:global(.dark) .ai-drawer.overlay {
  box-shadow: -14px 0 42px rgba(0, 0, 0, 0.52), -2px 0 10px rgba(0, 0, 0, 0.3);
}

.ai-drawer.dragging {
  user-select: none;
}

.ai-resizer {
  position: absolute;
  top: 0;
  bottom: 0;
  left: -5px;
  width: 10px;
  cursor: col-resize;
  z-index: 5;
}

.ai-resizer::after {
  content: '';
  position: absolute;
  top: 0;
  bottom: 0;
  left: 50%;
  width: 3px;
  transform: translateX(-50%);
  border-radius: 2px;
  background: transparent;
  transition: background-color var(--dur-fast);
}

.ai-resizer:hover::after {
  background: color-mix(in srgb, var(--accent) 42%, transparent);
}

.ai-head {
  flex: 0 0 auto;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
  min-height: 46px;
  padding: 8px 14px;
  border-bottom: 1px solid var(--border);
  background: var(--bg-app);
}

.ai-head.is-draggable {
  cursor: grab;
  user-select: none;
}

.ai-head.is-draggable:active {
  cursor: grabbing;
}

.ai-drag-grip {
  flex: 0 0 auto;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 22px;
  height: 22px;
  border: 1px solid var(--border-strong);
  border-radius: 6px;
  background: var(--bg-subtle);
  color: var(--text-2);
  transition: background-color var(--dur-fast), border-color var(--dur-fast), color var(--dur-fast);
}

.ai-head.is-draggable:hover .ai-drag-grip {
  border-color: color-mix(in srgb, var(--accent) 45%, var(--border));
  background: var(--accent-soft);
  color: var(--accent);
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

.ai-scope.is-primary {
  font-size: var(--fs-md);
  font-weight: 600;
  color: var(--text-1);
  max-width: 360px;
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
  border: 1px solid var(--border);
  border-radius: var(--r-btn);
  background: var(--bg-elevated);
}

.seg-btn {
  padding: 3px 9px;
  border: 0;
  border-radius: var(--r-chip);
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
  box-shadow: 0 1px 2px rgba(24, 26, 24, 0.06);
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
  padding: 18px 14px 14px;
  display: flex;
  flex-direction: column;
  gap: 14px;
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
  font-family: var(--font-serif);
  font-size: 20px;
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
  padding: 10px 12px;
  border: 1px solid var(--border);
  border-radius: var(--r-btn);
  background: transparent;
  text-align: left;
  cursor: pointer;
  transition: border-color var(--dur-fast), background-color var(--dur-fast);
}

.starter-card:hover {
  border-color: var(--border-strong);
  background: var(--bg-elevated);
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
  border-radius: var(--r-chip);
  background: var(--accent-weak);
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
  border-radius: var(--r-btn);
  padding: 10px 13px;
  font-size: var(--fs-md);
  line-height: 1.68;
  word-break: break-word;
}

.msg-bubble--user {
  max-width: 88%;
  background: var(--bg-elevated);
  border: 1px solid var(--border-strong);
  color: var(--text-1);
  white-space: pre-wrap;
}

.mode-pill {
  display: inline-block;
  margin-right: 6px;
  padding: 0 6px;
  border-radius: var(--r-xs);
  background: var(--accent-weak);
  color: var(--accent);
  font-size: 11px;
  font-weight: 600;
}

.msg-bubble--ai {
  background: transparent;
  border: 0;
  border-bottom: 1px solid var(--border);
  border-radius: 0;
  padding: 6px 2px 16px;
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

.md-body :deep(.md-hr) {
  margin: 12px 0;
  border: 0;
  border-top: 1px solid var(--border);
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

.msg.selectable {
  position: relative;
  padding-left: 26px;
  cursor: pointer;
  user-select: none;
  border-radius: 10px;
  transition: background-color var(--dur-fast);
}

.msg.selectable:hover {
  background: color-mix(in srgb, var(--accent) 5%, transparent);
}

.msg.selectable.picked {
  background: color-mix(in srgb, var(--accent) 10%, transparent);
}

.msg-sel-check {
  position: absolute;
  left: 4px;
  top: 8px;
  width: 16px;
  height: 16px;
  border: 1.5px solid var(--border-strong);
  border-radius: 4px;
  background: var(--bg-surface);
  display: inline-flex;
  align-items: center;
  justify-content: center;
  color: #fff;
}

.msg-sel-check.on {
  border-color: var(--accent);
  background: var(--accent);
}

.msg-select-bar {
  flex: 0 0 auto;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 8px 14px;
  border-top: 1px solid var(--border);
  background: var(--bg-elevated);
}

.msb-left,
.msb-ops {
  display: inline-flex;
  align-items: center;
  gap: 8px;
}

.msb-cnt {
  font-size: 12px;
  color: var(--text-2);
}

.ai-foot {
  flex: 0 0 auto;
  padding: 10px 14px 12px;
  border-top: 1px solid var(--border);
  background: var(--bg-app);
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
  width: 24px;
  height: 24px;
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
  border-radius: var(--r-chip);
  background: var(--bg-surface);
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
  height: 26px;
  padding: 0 9px;
  border: 1px solid var(--btn-border);
  border-radius: var(--r-btn);
  background: var(--btn-bg);
  color: var(--text-1);
  font-size: 11.5px;
  font-weight: 500;
  white-space: nowrap;
  cursor: pointer;
  transition: border-color var(--dur-fast), color var(--dur-fast), background-color var(--dur-fast);
}

.dock-chip-btn:hover,
.tpl-chip-btn:hover {
  border-color: var(--btn-hover-border);
  background: var(--btn-hover-bg);
  color: var(--text-1);
}

.dock-chip-btn.pinned {
  border-color: color-mix(in srgb, var(--accent) 45%, transparent);
  background: var(--accent-soft);
  color: var(--accent);
  font-weight: 600;
}

.model-pick {
  position: relative;
  flex: 0 1 auto;
  display: inline-flex;
  align-items: center;
  gap: 5px;
  min-width: 0;
  max-width: 240px;
  padding: 3px 8px;
  border: 0;
  border-radius: var(--r-btn);
  background: transparent;
  color: var(--text-2);
  font-size: 12px;
  cursor: pointer;
  transition: background-color var(--dur-fast) var(--ease), color var(--dur-fast) var(--ease);
}

.model-pick:hover,
.model-pick.open {
  background: var(--bg-subtle);
  color: var(--text-1);
}

.model-label {
  flex: 0 1 auto;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.model-caret {
  flex: 0 0 auto;
  color: var(--text-3);
  pointer-events: none;
  transition: transform var(--dur-fast);
}

.model-pick.open .model-caret {
  transform: rotate(180deg);
}

:global(.el-popover.el-popper.ai-model-popover) {
  padding: 0;
  border-radius: 14px;
  border: 1px solid var(--border);
  background: var(--bg-surface);
  box-shadow: var(--shadow-pop);
  overflow: hidden;
}

:global(.ai-model-popover .mp-wrap) {
  display: flex;
  flex-direction: column;
}

:global(.ai-model-popover .mp-search) {
  padding: 10px 14px 8px;
  border-bottom: 1px solid color-mix(in srgb, var(--border) 75%, transparent);
}

:global(.ai-model-popover .mp-input) {
  width: 100%;
  border: 0;
  outline: 0;
  background: transparent;
  color: var(--text-1);
  font-size: 13px;
  line-height: 1.4;
}

:global(.ai-model-popover .mp-input::placeholder) {
  color: var(--text-3);
}

:global(.ai-model-popover .mp-list) {
  max-height: 292px;
  overflow-y: auto;
  padding: 6px;
  display: flex;
  flex-direction: column;
  gap: 2px;
}

:global(.ai-model-popover .mp-group-head) {
  padding: 9px 10px 4px;
  font-size: 11.5px;
  font-weight: 600;
  color: var(--text-3);
  user-select: none;
}

:global(.ai-model-popover .mp-opt) {
  width: 100%;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 8px 10px;
  border: 0;
  border-radius: 9px;
  background: transparent;
  color: var(--text-1);
  font-size: 13px;
  font-weight: 450;
  text-align: left;
  cursor: pointer;
  transition: background-color var(--dur-fast), color var(--dur-fast);
}

:global(.ai-model-popover .mp-opt:hover) {
  background: var(--bg-subtle);
}

:global(.ai-model-popover .mp-opt.on) {
  background: color-mix(in srgb, var(--bg-subtle) 85%, transparent);
  font-weight: 500;
}

:global(.ai-model-popover .mp-opt-name) {
  flex: 1 1 auto;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

:global(.ai-model-popover .mp-check) {
  flex: 0 0 auto;
  color: var(--text-1);
}

:global(.ai-model-popover .mp-empty) {
  margin: 14px 0;
  text-align: center;
  font-size: 12px;
  color: var(--text-3);
}

.think-toggle {
  flex: 0 0 auto;
  display: inline-flex;
  align-items: center;
  gap: 4px;
  height: 24px;
  padding: 0 8px;
  border: 1px solid transparent;
  border-radius: var(--r-btn);
  background: transparent;
  color: var(--text-3);
  font-size: 12px;
  font-weight: 500;
  white-space: nowrap;
  cursor: pointer;
  transition: background-color var(--dur-fast), color var(--dur-fast), border-color var(--dur-fast);
}

.think-toggle:hover {
  background: var(--bg-subtle);
  color: var(--text-1);
}

.think-toggle.on {
  background: var(--accent-weak);
  border-color: color-mix(in srgb, var(--accent) 30%, transparent);
  color: var(--accent);
  font-weight: 600;
}

.ai-reasoning {
  margin-bottom: 10px;
  padding: 6px 10px;
  border-left: 2px solid color-mix(in srgb, var(--accent) 45%, var(--border));
  border-radius: 0 var(--r-xs) var(--r-xs) 0;
  background: var(--bg-subtle);
}

.ai-reasoning-head {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  font-size: 12px;
  font-weight: 500;
  color: var(--text-2);
  cursor: pointer;
  user-select: none;
  list-style: none;
}

.ai-reasoning-body {
  margin-top: 6px;
  font-size: 12px;
  line-height: 1.65;
  color: var(--text-3);
  white-space: pre-wrap;
  word-break: break-word;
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
.msg-ai-ops {
  margin-top: 8px;
  padding-top: 6px;
  border-top: 1px solid var(--border);
  display: flex;
  align-items: center;
  gap: 8px;
}

.msg-op-btn {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 2px 6px;
  border: 0;
  border-radius: var(--r-xs);
  background: transparent;
  color: var(--text-3);
  font-size: var(--fs-xs);
  cursor: pointer;
  transition: background-color var(--dur-fast), color var(--dur-fast);
}

.msg-op-btn:hover:not(:disabled) {
  background: var(--bg-subtle);
  color: var(--text-1);
}

.msg-op-btn:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}
</style>
