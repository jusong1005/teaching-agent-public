<script lang="ts">
const pendingExerciseFocus: { current: { chapterId: string; qid: string } | null } = { current: null }

export interface NewExercisesHandoff {
  chapterIds: string[]
  keys: string[]
  fromExams?: boolean
}
const pendingNewExercises: { current: NewExercisesHandoff | null } = { current: null }

/** 从知识图谱「在习题中定位」跳过来时记录目标章与题号 */
export function focusExercise(chapterId: string, qid: string) {
  pendingExerciseFocus.current = { chapterId, qid }
}

/** 从试卷补题跳转过来时：定位目标范围、切到「未审核」、并置顶标记本批新题 */
export function focusNewExercises(opts: NewExercisesHandoff) {
  pendingNewExercises.current = {
    chapterIds: [...opts.chapterIds],
    keys: [...opts.keys],
    fromExams: opts.fromExams,
  }
}
</script>

<script setup lang="ts">
/** 习题：按课程管理，可以只看一章，也可以看整门课程的全部章。
 *
 *  - 模型出的题一律是未审核，导出 Excel 只带已审核的题；生成和导出按章（习题存在每章自己的 习题.json 里）；
 *  - 右边并排一个课件预览：点题目、页码或知识点，预览换到那一页，知识点在讲义里标出来。
 *    老师提的：点知识点要同时看到题和 PPT，不要跳走。要细看这一页点预览里的「在课件中查看」（留在课程页，切到课件栏）。
 *  - 这一章有知识图谱时，题目下面的标签是 `graph_points`（后端把题目自带的名字对到图谱上），和左栏、知识图谱里的名字一样；
 *    点了翻到那个知识点讲到的页。编辑时知识点只能从图谱里选。
 *    每次读题都重新对一遍，不用单独「关联知识点」（老师提的：要直接同步，不要单独操作；以前那个计费按钮去掉了）。
 */
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'

import AppIcon from '@/components/AppIcon.vue'
import MentionComposer from '@/components/assistant/MentionComposer.vue'
import EmptyState from '@/components/EmptyState.vue'
import PagePreview from '@/components/course/PagePreview.vue'
import {
  ApiError,
  api,
  type ExerciseDifficulty,
  type ExerciseSet,
  type ExerciseStylePreset,
  type GraphPoint,
  type Knowledge,
  type MentionItem,
  type PointExerciseQuota,
  type Question,
  type QuestionType,
} from '@/api/client'
import { EXERCISE_STYLE_OPTIONS, exerciseStyleLabel, exerciseStylePrompt } from '@/lib/exerciseStyle'
import { pageRanges, shortCourseName, stripSectionPrefix } from '@/lib/format'
import { knowledgeLabel } from '@/lib/knowledge'
import { useAssistantStore } from '@/stores/assistant'
import { useLiveStore } from '@/stores/live'
import { useProviderStore } from '@/stores/providers'

const live = useLiveStore()
const assistant = useAssistantStore()
const router = useRouter()
const providers = useProviderStore()

const TYPE_LABEL: Record<QuestionType, string> = {
  single: '单选题',
  multiple: '多选题',
  judge: '判断题',
  blank: '填空题',
  short: '简答题',
}
const ALL = '__all'

interface Item extends Question {
  chapterId: string
}

/** 这门课程里生成过的章 */
const chapters = computed(() => (live.currentGroup?.chapters ?? []).filter((c) => c.summary).map((c) => c.id))
/** 看哪一章（或 ALL = 全部章）。若从试卷补题或知识图谱跳进来，优先切到目标范围 */
const initialNew = pendingNewExercises.current
const initialFocus = pendingExerciseFocus.current
function resolveInitialScope(): string {
  if (initialNew) {
    const valid = initialNew.chapterIds.filter((id) => chapters.value.includes(id))
    if (valid.length === 1) return valid[0]
    if (valid.length > 1) return ALL
  }
  if (initialFocus && chapters.value.includes(initialFocus.chapterId)) return initialFocus.chapterId
  if (chapters.value.includes(live.currentId)) return live.currentId
  return chapters.value[0] ?? ALL
}
const scope = ref(resolveInitialScope())
const single = computed(() => scope.value !== ALL)
const scrollEl = ref<HTMLElement | null>(null)
const recentNewKeys = ref<Set<string>>(new Set())
const returnToExams = ref(false)

function itemKey(q: { chapterId: string; id: string }): string {
  return `${q.chapterId}/${q.id}`
}

function isRecentNew(q: Item): boolean {
  return recentNewKeys.value.has(itemKey(q))
}

function markRecentNew(chapterId: string, addedIds?: string[]) {
  if (!addedIds?.length) return
  const next = new Set(recentNewKeys.value)
  for (const qid of addedIds) next.add(`${chapterId}/${qid}`)
  recentNewKeys.value = next
}

function clearRecentNew(keys: string[]) {
  if (!keys.length || !recentNewKeys.value.size) return
  const next = new Set(recentNewKeys.value)
  let changed = false
  for (const k of keys) {
    if (next.delete(k)) changed = true
  }
  if (changed) recentNewKeys.value = next
}

function backToExams() {
  returnToExams.value = false
  void router.push({ path: '/courses', query: { tab: 'exams' } })
}

type GenMode = 'chapter' | 'quota'

interface ChapterPointOption {
  key: string
  title: string
  label: string
  section: string
  sectionNumber: string
  pages: number[]
  hasPages: boolean
  tags: string[]
  isKey: boolean
}

interface TotalQuotaPreset {
  id: string
  name: string
  counts: QuotaCounts
}

const TOTAL_PRESETS_KEY = 'ta.exerciseTotalPresets'
const DEFAULT_TOTAL_QUOTA_PRESETS: TotalQuotaPreset[] = [
  { id: 'quiz', name: '随堂测', counts: { single: 6, multiple: 2, judge: 2, blank: 0, short: 0 } },
  { id: 'homework', name: '作业', counts: { single: 10, multiple: 4, judge: 6, blank: 0, short: 0 } },
  { id: 'bank', name: '题库', counts: { single: 18, multiple: 8, judge: 8, blank: 4, short: 2 } },
]

function presetCountsTotal(c: QuotaCounts): number {
  return c.single + c.multiple + c.judge + c.blank + c.short
}

function clonePreset(p: TotalQuotaPreset): TotalQuotaPreset {
  return { id: p.id, name: p.name, counts: { ...p.counts } }
}

function loadTotalQuotaPresets(): TotalQuotaPreset[] {
  try {
    const raw = localStorage.getItem(TOTAL_PRESETS_KEY)
    if (!raw) return DEFAULT_TOTAL_QUOTA_PRESETS.map(clonePreset)
    const parsed = JSON.parse(raw)
    if (!Array.isArray(parsed) || !parsed.length) return DEFAULT_TOTAL_QUOTA_PRESETS.map(clonePreset)
    const out: TotalQuotaPreset[] = []
    for (let i = 0; i < parsed.length && out.length < 10; i++) {
      const item = parsed[i]
      if (!item || typeof item !== 'object') continue
      const name = String(item.name ?? '').trim().slice(0, 12)
      const c = item.counts ?? {}
      if (!name) continue
      const counts: QuotaCounts = {
        single: Math.min(60, Math.max(0, Math.round(Number(c.single) || 0))),
        multiple: Math.min(60, Math.max(0, Math.round(Number(c.multiple) || 0))),
        judge: Math.min(60, Math.max(0, Math.round(Number(c.judge) || 0))),
        blank: Math.min(60, Math.max(0, Math.round(Number(c.blank) || 0))),
        short: Math.min(60, Math.max(0, Math.round(Number(c.short) || 0))),
      }
      if (presetCountsTotal(counts) <= 0) continue
      out.push({ id: String(item.id || `custom-${i + 1}`), name, counts })
    }
    return out.length ? out : DEFAULT_TOTAL_QUOTA_PRESETS.map(clonePreset)
  } catch {
    return DEFAULT_TOTAL_QUOTA_PRESETS.map(clonePreset)
  }
}

function saveTotalQuotaPresets(list: TotalQuotaPreset[]) {
  try {
    localStorage.setItem(TOTAL_PRESETS_KEY, JSON.stringify(list))
  } catch {
    /* 忽略本地存储受限 */
  }
}

const totalQuotaPresets = ref<TotalQuotaPreset[]>(loadTotalQuotaPresets())
const presetEditorOpen = ref(false)
const presetDrafts = ref<TotalQuotaPreset[]>([])

function openPresetEditor(appendCurrent = false) {
  const list = totalQuotaPresets.value.map(clonePreset)
  if (appendCurrent && list.length < 10) {
    list.push({
      id: `custom-${Date.now()}`,
      name: '自定义',
      counts: {
        single: clampQuota(totalTargetQuota.single, 60),
        multiple: clampQuota(totalTargetQuota.multiple, 60),
        judge: clampQuota(totalTargetQuota.judge, 60),
        blank: clampQuota(totalTargetQuota.blank, 60),
        short: clampQuota(totalTargetQuota.short, 60),
      },
    })
  }
  presetDrafts.value = list
  presetEditorOpen.value = true
}

function addPresetDraft() {
  if (presetDrafts.value.length >= 10) return
  presetDrafts.value.push({
    id: `custom-${Date.now()}-${presetDrafts.value.length}`,
    name: `方案${presetDrafts.value.length + 1}`,
    counts: {
      single: clampQuota(totalTargetQuota.single, 60),
      multiple: clampQuota(totalTargetQuota.multiple, 60),
      judge: clampQuota(totalTargetQuota.judge, 60),
      blank: clampQuota(totalTargetQuota.blank, 60),
      short: clampQuota(totalTargetQuota.short, 60),
    },
  })
}

function removePresetDraft(idx: number) {
  if (presetDrafts.value.length <= 1) return
  presetDrafts.value.splice(idx, 1)
}

function resetPresetDrafts() {
  presetDrafts.value = DEFAULT_TOTAL_QUOTA_PRESETS.map(clonePreset)
}

function savePresetDrafts() {
  const prevActiveId = activeTotalPresetId.value
  const cleaned: TotalQuotaPreset[] = []
  for (let i = 0; i < presetDrafts.value.length; i++) {
    const d = presetDrafts.value[i]
    const name = d.name.trim().slice(0, 12)
    if (!name) {
      ElMessage.warning(`第 ${i + 1} 个预设名称不能为空`)
      return
    }
    const counts: QuotaCounts = {
      single: clampQuota(d.counts.single, 60),
      multiple: clampQuota(d.counts.multiple, 60),
      judge: clampQuota(d.counts.judge, 60),
      blank: clampQuota(d.counts.blank, 60),
      short: clampQuota(d.counts.short, 60),
    }
    const tot = presetCountsTotal(counts)
    if (tot <= 0 || tot > 120) {
      ElMessage.warning(`「${name}」总题量需在 1～120 道之间`)
      return
    }
    cleaned.push({ id: d.id || `custom-${i + 1}`, name, counts })
  }
  if (!cleaned.length) return
  totalQuotaPresets.value = cleaned
  saveTotalQuotaPresets(cleaned)
  presetEditorOpen.value = false
  // 若修改的是当前正在用的预设，立即把新数量同步到本章并重新均摊
  const updatedActive = prevActiveId ? cleaned.find((p) => p.id === prevActiveId) : null
  if (updatedActive) {
    applyTotalPreset(updatedActive)
  }
  ElMessage.success('已保存题量预设')
}

interface QuotaCounts {
  single: number
  multiple: number
  judge: number
  blank: number
  short: number
}

const PREVIEW_OPEN_KEY = 'ta.exercisesPreviewOpen'
function loadPreviewOpen(): boolean {
  try {
    return localStorage.getItem(PREVIEW_OPEN_KEY) !== 'false'
  } catch {
    return true
  }
}
const previewOpen = ref(loadPreviewOpen())

function setPreviewOpen(next: boolean, persist = true) {
  previewOpen.value = next
  if (persist) {
    try {
      localStorage.setItem(PREVIEW_OPEN_KEY, String(next))
    } catch {
      /* ignore */
    }
  }
}

const sets = ref<Record<string, ExerciseSet>>({})
const loading = ref(false)
const filter = ref<'all' | 'open' | 'reviewed'>('all')
const typeFilter = ref<'all' | QuestionType>('all')
const diffFilter = ref<'all' | ExerciseDifficulty | 'none'>('all')
const pointFilter = ref<string[]>([])
const kpBarExpanded = ref(false)
const form = reactive({ single: 10, multiple: 5, judge: 5, blank: 0, short: 0, pageFrom: 1, pageTo: 1 })
const genOpen = ref(false)
const genMode = ref<GenMode>('quota')
const genDifficulty = ref<'' | ExerciseDifficulty>('')
const DIFFICULTY_OPTIONS: ReadonlyArray<{ value: '' | ExerciseDifficulty; label: string }> = [
  { value: '', label: '均衡' },
  { value: '易', label: '偏易' },
  { value: '中', label: '偏中' },
  { value: '难', label: '偏难' },
]
const stylePreset = ref<ExerciseStylePreset>(providers.exerciseStyle.preset)
const customPrompt = ref(providers.exerciseStyle.customPrompt || exerciseStylePrompt(providers.exerciseStyle.preset))
const savingDefaultStyle = ref(false)
const batchMode = ref(false)
const pickedKeys = ref<string[]>([])
const batchDeleting = ref(false)
const batchAiOpen = ref(false)
const batchAiInstruction = ref('')
const batchAiEditing = ref(false)
const BATCH_AI_PRESETS = [
  '提高题目难度，更侧重理解与分析应用',
  '结合实际工程或生活案例改写题干场景',
  '优化干扰项，使其更具区分度和迷惑性',
  '精简题干表述并补充清晰的逐项解析',
  '降低难度为「易」，聚焦基础概念辨析',
]

function shouldStackOptions(q: { options?: Record<string, string> }, compact = false): boolean {
  const vals = Object.values(q.options ?? {})
  if (!vals.length) return false
  const limit = compact ? 18 : 26
  return vals.some((v) => String(v ?? '').includes('\n') || String(v ?? '').length > limit)
}
const styleModifiedFromDefault = computed(() => {
  const savedPrompt = providers.exerciseStyle.customPrompt.trim() || exerciseStylePrompt(providers.exerciseStyle.preset).trim()
  return stylePreset.value !== providers.exerciseStyle.preset || customPrompt.value.trim() !== savedPrompt
})
watch(
  () => providers.exerciseStyle,
  (val) => {
    stylePreset.value = val.preset
    customPrompt.value = val.customPrompt || exerciseStylePrompt(val.preset)
  },
  { deep: true },
)
function selectStylePreset(preset: ExerciseStylePreset) {
  stylePreset.value = preset
  customPrompt.value = exerciseStylePrompt(preset)
}
async function saveStyleAsDefault() {
  savingDefaultStyle.value = true
  const ok = await providers.setExerciseStyle(stylePreset.value, customPrompt.value)
  savingDefaultStyle.value = false
  if (ok) ElMessage.success('已保存为默认出题要求')
  else ElMessage.error('保存失败')
}

function toggleBatchMode() {
  batchMode.value = !batchMode.value
  pickedKeys.value = []
}

function togglePickQuestion(q: Item) {
  const k = itemKey(q)
  if (pickedKeys.value.includes(k)) {
    pickedKeys.value = pickedKeys.value.filter((x) => x !== k)
  } else {
    pickedKeys.value = [...pickedKeys.value, k]
  }
}

function togglePickAllShown() {
  const visible = shown.value.map(itemKey)
  const allPicked = visible.length > 0 && visible.every((k) => pickedKeys.value.includes(k))
  pickedKeys.value = allPicked ? [] : visible
}

async function runBatchAiEdit() {
  const instruction = batchAiInstruction.value.trim()
  if (!instruction || batchAiEditing.value) return
  const pickedSet = new Set(pickedKeys.value)
  const targets = shown.value.filter((q) => pickedSet.has(itemKey(q)))
  if (!targets.length) return
  if (targets.length > 30) {
    ElMessage.warning('单次批量 AI 编辑最多支持 30 道题，请减少选择数量后重试')
    return
  }
  batchAiEditing.value = true
  try {
    const res = await api.exercisesBatchAiEdit(
      targets.map((q) => ({ chapterId: q.chapterId, id: q.id })),
      instruction,
    )
    batchAiOpen.value = false
    batchAiInstruction.value = ''
    pickedKeys.value = []
    batchMode.value = false
    await load(false)
    live.exerciseVersion += 1
    if (res.failed > 0) {
      ElMessage.warning(`已 AI 修改 ${res.updated} 道习题，另有 ${res.failed} 道未通过校验已保留原题`)
    } else {
      ElMessage.success(`已 AI 修改 ${res.updated} 道习题`)
    }
  } catch (error) {
    ElMessage.error(`批量 AI 编辑失败：${message(error)}`)
  } finally {
    batchAiEditing.value = false
  }
}

const batchReviewing = ref(false)
async function batchSetReviewed(reviewed: boolean) {
  const pickedSet = new Set(pickedKeys.value)
  const targets = shown.value.filter((q) => pickedSet.has(itemKey(q)))
  if (!targets.length || batchReviewing.value) return
  batchReviewing.value = true
  try {
    const res = await api.exercisesBatchReview(
      targets.map((q) => ({ chapterId: q.chapterId, id: q.id })),
      reviewed,
    )
    pickedKeys.value = []
    batchMode.value = false
    await load(false)
    live.exerciseVersion += 1
    ElMessage.success(
      reviewed
        ? `已将 ${res.updated} 道习题标为已审核`
        : `已取消 ${res.updated} 道习题的审核标记`,
    )
  } catch (error) {
    ElMessage.error(`批量更新审核状态失败：${message(error)}`)
  } finally {
    batchReviewing.value = false
  }
}

async function batchDeleteSelected() {
  const pickedSet = new Set(pickedKeys.value)
  const targets = shown.value.filter((q) => pickedSet.has(itemKey(q)))
  if (!targets.length) return
  try {
    await ElMessageBox.confirm(`将删除已选的 ${targets.length} 道习题，删除后不可恢复。`, '批量删除习题', {
      confirmButtonText: '删除',
      cancelButtonText: '取消',
      type: 'warning',
      confirmButtonClass: 'el-button--danger',
    })
  } catch {
    return
  }
  batchDeleting.value = true
  try {
    const res = await api.exercisesBatchDelete(targets.map((q) => ({ chapterId: q.chapterId, id: q.id })))
    pickedKeys.value = []
    batchMode.value = false
    await load(false)
    live.exerciseVersion += 1
    ElMessage.success(`已删除 ${res.deleted} 道习题`)
  } catch (error) {
    ElMessage.error(`批量删除失败：${message(error)}`)
  } finally {
    batchDeleting.value = false
  }
}

const promptMentions = ref<MentionItem[]>([])
function addPromptMention(item: MentionItem) {
  if (promptMentions.value.some((m) => m.id === item.id)) return
  promptMentions.value = [...promptMentions.value, item]
}
function removePromptMention(id: string) {
  promptMentions.value = promptMentions.value.filter((m) => m.id !== id)
}
function clearPromptMentions() {
  promptMentions.value = []
}
watch(
  () => [genOpen.value, scope.value, single.value] as const,
  ([open, cid, isSingle]) => {
    if (!open || !isSingle || !cid) return
    const owner = live.groupOf(cid)
    const gid = owner && !owner.virtual ? owner.id : ''
    void assistant.loadCatalog(gid, cid)
  },
  { immediate: true },
)
let autoInitScope = ''
watch(scope, () => {
  promptMentions.value = []
  quotaDetailOpen.value = false
  autoInitScope = ''
  selectedPointKeys.value = []
  for (const k of Object.keys(quotaMap)) delete quotaMap[k]
})
const chapterKnowledge = ref<Knowledge | null>(null)
const quotaPlanMode = ref<'total' | 'perPoint'>('total')
const quotaDetailOpen = ref(false)
const totalTargetQuota = reactive<QuotaCounts>({ single: 10, multiple: 4, judge: 6, blank: 0, short: 0 })
const defaultQuota = reactive<QuotaCounts>({ single: 1, multiple: 0, judge: 1, blank: 0, short: 0 })
const selectedPointKeys = ref<string[]>([])
const quotaMap = reactive<Record<string, QuotaCounts>>({})

function clampQuota(n: unknown, max = 20): number {
  const val = typeof n === 'number' && Number.isFinite(n) ? Math.round(n) : 0
  return Math.min(max, Math.max(0, val))
}

const chapterPointOptions = computed<ChapterPointOption[]>(() => {
  const k = chapterKnowledge.value
  if (!k) return []
  const out: ChapterPointOption[] = []
  const seen = new Set<string>()
  for (let si = 0; si < k.sections.length; si++) {
    const s = k.sections[si]
    const secName = knowledgeLabel(s)
    const secNum = (s.number ?? '').trim()
    for (let pi = 0; pi < s.points.length; pi++) {
      const p = s.points[pi]
      const title = p.title.trim()
      if (!title) continue
      const baseKey = `${secNum || secName}::${title}`
      const key = seen.has(baseKey) ? `${baseKey}#${si}-${pi}` : baseKey
      seen.add(key)
      const pages = [...new Set(p.pages)].filter((n) => n > 0).sort((a, b) => a - b)
      const tags = (p.tags ?? []).map((t) => t.trim()).filter(Boolean)
      const isKey = tags.some((t) => t === '重点' || t === '难点' || t === '考点')
      out.push({
        key,
        title,
        label: knowledgeLabel(p),
        section: secName,
        sectionNumber: secNum,
        pages,
        hasPages: pages.length > 0,
        tags,
        isKey,
      })
    }
  }
  return out
})

const chapterExistingCountByKey = computed<Record<string, number>>(() => {
  const out: Record<string, number> = {}
  const qs = single.value ? (sets.value[scope.value]?.questions ?? []) : []
  for (const pt of chapterPointOptions.value) {
    const titleNorm = pt.title.trim().toLowerCase()
    const pageSet = new Set(pt.pages)
    let cnt = 0
    for (const q of qs) {
      const qPts = pointTitlesOf(q).map((t) => t.trim().toLowerCase())
      if (qPts.some((t) => t === titleNorm || t.includes(titleNorm) || titleNorm.includes(t))) {
        cnt += 1
      } else if (!qPts.length && typeof q.page === 'number' && pageSet.has(q.page)) {
        cnt += 1
      }
    }
    out[pt.key] = cnt
  }
  return out
})

const chapterExistingTotal = computed(() => (single.value ? (sets.value[scope.value]?.questions?.length ?? 0) : 0))

const chapterPointGroups = computed(() => {
  const groups: { key: string; section: string; points: ChapterPointOption[] }[] = []
  const map = new Map<string, { key: string; section: string; points: ChapterPointOption[] }>()
  for (const pt of chapterPointOptions.value) {
    const gKey = `${pt.sectionNumber}::${pt.section}`
    let g = map.get(gKey)
    if (!g) {
      g = { key: gKey, section: pt.section, points: [] }
      map.set(gKey, g)
      groups.push(g)
    }
    g.points.push(pt)
  }
  return groups
})

const selectablePointOptions = computed(() => chapterPointOptions.value.filter((pt) => pt.hasPages))
const uncoveredPointOptions = computed(() =>
  selectablePointOptions.value.filter((pt) => (chapterExistingCountByKey.value[pt.key] ?? 0) === 0),
)
const keyPointOptions = computed(() => selectablePointOptions.value.filter((pt) => pt.isKey))
const allSelectablePicked = computed(
  () =>
    selectablePointOptions.value.length > 0 &&
    selectablePointOptions.value.every((pt) => selectedPointKeys.value.includes(pt.key)),
)

const selectedQuotaRows = computed(() => {
  const picked = new Set(selectedPointKeys.value)
  return chapterPointOptions.value
    .filter((pt) => pt.hasPages && picked.has(pt.key))
    .map((pt) => {
      const q = quotaMap[pt.key] ?? { single: 1, multiple: 0, judge: 0, blank: 0, short: 0 }
      const s = clampQuota(q.single)
      const m = clampQuota(q.multiple)
      const j = clampQuota(q.judge)
      const b = clampQuota(q.blank)
      const sh = clampQuota(q.short)
      return {
        ...pt,
        single: s,
        multiple: m,
        judge: j,
        blank: b,
        short: sh,
        total: s + m + j + b + sh,
      }
    })
})

const quotaSums = computed(() => {
  let s = 0
  let m = 0
  let j = 0
  let b = 0
  let sh = 0
  for (const row of selectedQuotaRows.value) {
    s += row.single
    m += row.multiple
    j += row.judge
    b += row.blank
    sh += row.short
  }
  return { single: s, multiple: m, judge: j, blank: b, short: sh }
})
const quotaTotal = computed(
  () => quotaSums.value.single + quotaSums.value.multiple + quotaSums.value.judge + quotaSums.value.blank + quotaSums.value.short,
)
const activeQuotaPointCount = computed(() => selectedQuotaRows.value.filter((r) => r.total > 0).length)
const quotaDriftedFromTarget = computed(() => {
  if (quotaPlanMode.value !== 'total' || !selectedQuotaRows.value.length) return false
  const s = quotaSums.value
  return (
    s.single !== totalTargetQuota.single ||
    s.multiple !== totalTargetQuota.multiple ||
    s.judge !== totalTargetQuota.judge ||
    s.blank !== totalTargetQuota.blank ||
    s.short !== totalTargetQuota.short
  )
})
const activeTotalPresetId = computed(() => {
  if (quotaPlanMode.value !== 'total') return ''
  const hit = totalQuotaPresets.value.find(
    (p) =>
      p.counts.single === totalTargetQuota.single &&
      p.counts.multiple === totalTargetQuota.multiple &&
      p.counts.judge === totalTargetQuota.judge &&
      p.counts.blank === totalTargetQuota.blank &&
      p.counts.short === totalTargetQuota.short,
  )
  return hit?.id ?? ''
})
const totalTargetSum = computed(() => presetCountsTotal(totalTargetQuota))

const formTotal = computed(() => form.single + form.multiple + form.judge + form.blank + form.short)

const genPageSummary = computed(() =>
  form.pageFrom === form.pageTo ? `第 ${form.pageFrom} 页` : `第 ${form.pageFrom}–${form.pageTo} 页`,
)
function formatTypeBrief(counts: QuotaCounts, sep = ' / '): string {
  const parts: string[] = []
  if (counts.single) parts.push(`${counts.single} 单选`)
  if (counts.multiple) parts.push(`${counts.multiple} 多选`)
  if (counts.judge) parts.push(`${counts.judge} 判断`)
  if (counts.blank) parts.push(`${counts.blank} 填空`)
  if (counts.short) parts.push(`${counts.short} 简答`)
  return parts.length ? parts.join(sep) : '0 道'
}
const styleTag = computed(() => {
  const parts: string[] = []
  if (genDifficulty.value) parts.push(`偏${genDifficulty.value}`)
  if (stylePreset.value !== 'standard') parts.push(exerciseStyleLabel(stylePreset.value))
  const presetDefault = exerciseStylePrompt(stylePreset.value).trim()
  if (customPrompt.value.trim() && customPrompt.value.trim() !== presetDefault) parts.push('自定义要求')
  if (promptMentions.value.length) parts.push(`@${promptMentions.value.length} 项`)
  return parts.join(' + ')
})
const genSummary = computed(() => {
  const base =
    chapterPointOptions.value.length > 0
      ? selectedQuotaRows.value.length
        ? `待生成：已选 ${selectedQuotaRows.value.length} 个知识点 · 共 ${quotaTotal.value} 道题（${formatTypeBrief(quotaSums.value)}）`
        : `待生成：点「配置参数」勾选知识点并设定题量`
      : `待生成：${formatTypeBrief(form, ' · ')} · ${genPageSummary.value}`
  return styleTag.value ? `${base} · ${styleTag.value}` : base
})

function makeDefaultQuotaInit(): QuotaCounts {
  const s = clampQuota(defaultQuota.single)
  const m = clampQuota(defaultQuota.multiple)
  const j = clampQuota(defaultQuota.judge)
  const b = clampQuota(defaultQuota.blank)
  const sh = clampQuota(defaultQuota.short)
  if (s + m + j + b + sh <= 0) return { single: 1, multiple: 0, judge: 0, blank: 0, short: 0 }
  return { single: s, multiple: m, judge: j, blank: b, short: sh }
}

function isQuotaSelected(key: string): boolean {
  return selectedPointKeys.value.includes(key)
}

function pointTotal(key: string): number {
  const q = quotaMap[key]
  if (!q) return 0
  return clampQuota(q.single) + clampQuota(q.multiple) + clampQuota(q.judge) + clampQuota(q.blank) + clampQuota(q.short)
}

const QUOTA_FIELDS: (keyof QuotaCounts)[] = ['single', 'judge', 'multiple', 'blank', 'short']

/** 按知识点权重（篇幅页数 + 重点/难点标签 + 题库缺口）与小节均衡度，把整章总题量自动摊到已选知识点 */
function distributeTotalToSelected(autoSelectIfEmpty = false) {
  if (autoSelectIfEmpty && !selectedPointKeys.value.length) {
    selectedPointKeys.value = selectablePointOptions.value.map((pt) => pt.key)
  }
  const pickedSet = new Set(selectedPointKeys.value)
  const pts = selectablePointOptions.value.filter((pt) => pickedSet.has(pt.key))
  if (!pts.length) return

  const sectionCounts = new Map<string, number>()
  const sectionAssigned = new Map<string, number>()
  const weights = new Map<string, number>()
  const assignedTotal = new Map<string, number>()
  const existingMap = chapterExistingCountByKey.value

  for (const pt of pts) {
    sectionCounts.set(pt.section, (sectionCounts.get(pt.section) ?? 0) + 1)
    sectionAssigned.set(pt.section, 0)
    const pageBoost = Math.min(2.0, Math.max(0, pt.pages.length - 1) * 0.35)
    const keyBoost = pt.isKey ? 1.0 : 0
    const gapBoost = chapterExistingTotal.value > 0 && (existingMap[pt.key] ?? 0) === 0 ? 0.4 : 0
    weights.set(pt.key, 1.0 + pageBoost + keyBoost + gapBoost)
    assignedTotal.set(pt.key, 0)
    quotaMap[pt.key] = { single: 0, multiple: 0, judge: 0, blank: 0, short: 0 }
  }

  for (const field of QUOTA_FIELDS) {
    const target = clampQuota(totalTargetQuota[field], 60)
    for (let step = 0; step < target; step++) {
      let bestPt: ChapterPointOption | null = null
      let bestScore = -1
      for (const pt of pts) {
        const curType = quotaMap[pt.key][field]
        if (curType >= 20) continue
        const w = weights.get(pt.key) ?? 1.0
        const tot = assignedTotal.get(pt.key) ?? 0
        const secLoad = (sectionAssigned.get(pt.section) ?? 0) / (sectionCounts.get(pt.section) ?? 1)
        const score = w / (1 + tot * 1.15 + curType * 0.45 + secLoad * 0.18)
        if (score > bestScore) {
          bestScore = score
          bestPt = pt
        }
      }
      if (!bestPt) break
      quotaMap[bestPt.key][field] += 1
      assignedTotal.set(bestPt.key, (assignedTotal.get(bestPt.key) ?? 0) + 1)
      sectionAssigned.set(bestPt.section, (sectionAssigned.get(bestPt.section) ?? 0) + 1)
    }
  }
}

function setQuotaPlanMode(mode: 'total' | 'perPoint') {
  if (quotaPlanMode.value === mode) return
  quotaPlanMode.value = mode
  if (mode === 'total') {
    if (selectedPointKeys.value.length) distributeTotalToSelected(false)
  } else if (selectedPointKeys.value.length) {
    applyDefaultToSelected()
  }
}

function setTotalTargetField(field: keyof QuotaCounts, value: number | null | undefined) {
  totalTargetQuota[field] = clampQuota(value, 60)
  distributeTotalToSelected(true)
}

function applyTotalPreset(preset: TotalQuotaPreset) {
  quotaPlanMode.value = 'total'
  totalTargetQuota.single = preset.counts.single
  totalTargetQuota.multiple = preset.counts.multiple
  totalTargetQuota.judge = preset.counts.judge
  totalTargetQuota.blank = preset.counts.blank
  totalTargetQuota.short = preset.counts.short
  distributeTotalToSelected(true)
}

function setDefaultQuotaField(field: keyof QuotaCounts, value: number | null | undefined) {
  defaultQuota[field] = clampQuota(value, 20)
  if (quotaPlanMode.value === 'perPoint' && selectedPointKeys.value.length) {
    applyDefaultToSelected()
  }
}

function sectionSelectablePoints(group: { points: ChapterPointOption[] }): ChapterPointOption[] {
  return group.points.filter((pt) => pt.hasPages)
}

function sectionSelectedCount(group: { points: ChapterPointOption[] }): number {
  const picked = new Set(selectedPointKeys.value)
  return group.points.filter((pt) => pt.hasPages && picked.has(pt.key)).length
}

function isSectionAllSelected(group: { points: ChapterPointOption[] }): boolean {
  const selectable = sectionSelectablePoints(group)
  return selectable.length > 0 && sectionSelectedCount(group) === selectable.length
}

function toggleSectionPoints(group: { points: ChapterPointOption[] }) {
  const selectable = sectionSelectablePoints(group)
  if (!selectable.length) return
  if (isSectionAllSelected(group)) {
    const drop = new Set(selectable.map((pt) => pt.key))
    selectedPointKeys.value = selectedPointKeys.value.filter((k) => !drop.has(k))
    for (const k of drop) delete quotaMap[k]
  } else {
    for (const pt of selectable) {
      if (!selectedPointKeys.value.includes(pt.key)) {
        selectedPointKeys.value.push(pt.key)
      }
      if (quotaPlanMode.value === 'perPoint' && !quotaMap[pt.key]) {
        quotaMap[pt.key] = makeDefaultQuotaInit()
      }
    }
  }
  if (quotaPlanMode.value === 'total') {
    distributeTotalToSelected(false)
  }
}

function selectPointsBySubset(pts: ChapterPointOption[]) {
  const nextKeys = pts.filter((pt) => pt.hasPages).map((pt) => pt.key)
  for (const k of Object.keys(quotaMap)) delete quotaMap[k]
  selectedPointKeys.value = nextKeys
  if (!nextKeys.length) return
  if (quotaPlanMode.value === 'total') {
    distributeTotalToSelected(false)
  } else {
    applyDefaultToSelected()
  }
}

function toggleQuotaPoint(pt: ChapterPointOption) {
  if (!pt.hasPages) return
  const idx = selectedPointKeys.value.indexOf(pt.key)
  if (idx >= 0) {
    selectedPointKeys.value.splice(idx, 1)
    delete quotaMap[pt.key]
  } else {
    selectedPointKeys.value.push(pt.key)
    if (quotaPlanMode.value === 'perPoint') {
      quotaMap[pt.key] = makeDefaultQuotaInit()
    }
  }
  if (quotaPlanMode.value === 'total') {
    distributeTotalToSelected(false)
  }
}

function selectAllQuotaPoints() {
  for (const pt of selectablePointOptions.value) {
    if (!selectedPointKeys.value.includes(pt.key)) {
      selectedPointKeys.value.push(pt.key)
    }
    if (quotaPlanMode.value === 'perPoint' && !quotaMap[pt.key]) {
      quotaMap[pt.key] = makeDefaultQuotaInit()
    }
  }
  if (quotaPlanMode.value === 'total') {
    distributeTotalToSelected(false)
  }
}

function applyDefaultToSelected() {
  const s = clampQuota(defaultQuota.single)
  const m = clampQuota(defaultQuota.multiple)
  const j = clampQuota(defaultQuota.judge)
  const b = clampQuota(defaultQuota.blank)
  const sh = clampQuota(defaultQuota.short)
  for (const row of selectedQuotaRows.value) {
    quotaMap[row.key] = { single: s, multiple: m, judge: j, blank: b, short: sh }
  }
}

function removeQuotaPoint(key: string) {
  const idx = selectedPointKeys.value.indexOf(key)
  if (idx >= 0) selectedPointKeys.value.splice(idx, 1)
  delete quotaMap[key]
}

function clearQuotaPoints() {
  selectedPointKeys.value = []
  for (const k of Object.keys(quotaMap)) delete quotaMap[k]
}

function setPointQuota(key: string, field: keyof QuotaCounts, value: number | null | undefined) {
  const prev = quotaMap[key] ?? makeDefaultQuotaInit()
  quotaMap[key] = { ...prev, [field]: clampQuota(value) }
}

function chipTooltip(pt: ChapterPointOption): string {
  if (!pt.hasPages) {
    return `${pt.section ? `${pt.section} · ` : ''}${pt.label}：该知识点未关联具体课件页，无法单独按页命题`
  }
  const existing = chapterExistingCountByKey.value[pt.key] ?? 0
  const parts = [`${pt.section} · 第 ${pageRanges(pt.pages)} 页`]
  if (pt.tags.length) parts.push(pt.tags.join('/'))
  if (existing > 0) parts.push(`已有 ${existing} 题`)
  const base = parts.join(' · ')
  return isQuotaSelected(pt.key) ? `${base} · 本次 ${pointTotal(pt.key)} 道（点击取消勾选）` : `${base}（点击勾选）`
}

function previewQuotaPoint(pt: ChapterPointOption) {
  if (!single.value || !pt.pages.length) return
  if (!previewOpen.value) setPreviewOpen(true, false)
  selected.value = {
    qid: selected.value?.chapterId === scope.value ? selected.value.qid : '',
    chapterId: scope.value,
    page: pt.pages[0],
    highlight: pt.title,
  }
}

watch(chapterPointOptions, (pts) => {
  genMode.value = pts.length ? 'quota' : 'chapter'
  const selectable = pts.filter((p) => p.hasPages)
  const valid = new Set(selectable.map((p) => p.key))
  selectedPointKeys.value = selectedPointKeys.value.filter((k) => valid.has(k))
  for (const k of Object.keys(quotaMap)) {
    if (!valid.has(k)) delete quotaMap[k]
  }
  const cid = single.value ? scope.value : ''
  if (cid && autoInitScope !== cid && selectable.length > 0 && !selectedPointKeys.value.length) {
    autoInitScope = cid
    selectedPointKeys.value = selectable.map((p) => p.key)
    if (quotaPlanMode.value === 'total') {
      distributeTotalToSelected(false)
    } else {
      applyDefaultToSelected()
    }
  }
})

async function loadChapterKnowledge() {
  if (!single.value || !scope.value) {
    chapterKnowledge.value = null
    return
  }
  const id = scope.value
  try {
    const detail = live.detail
    const k = detail?.id === id && detail.knowledge ? detail.knowledge : await api.knowledge(id)
    if (scope.value === id) chapterKnowledge.value = k
  } catch {
    if (scope.value === id) chapterKnowledge.value = null
  }
}

const scopeIds = computed(() => (single.value ? [scope.value] : chapters.value))
const items = computed<Item[]>(() => {
  const flat = scopeIds.value.flatMap((id) =>
    (sets.value[id]?.questions ?? []).map((q) => ({ ...q, chapterId: id })),
  )
  if (!recentNewKeys.value.size) return flat
  const fresh: Item[] = []
  const older: Item[] = []
  for (const q of flat) {
    if (recentNewKeys.value.has(`${q.chapterId}/${q.id}`)) fresh.push(q)
    else older.push(q)
  }
  return [...fresh, ...older]
})
const recentNewUnreviewedCount = computed(() =>
  items.value.filter((q) => !q.reviewed && isRecentNew(q)).length,
)
function pointTitlesOf(q: Question): string[] {
  if (q.graph_points?.length) return q.graph_points.map((p) => p.title).filter(Boolean)
  return (q.knowledge_points ?? []).map((p) => p.trim()).filter(Boolean)
}

/** 按审核状态、题型与难易度筛选后的基线题池：让知识点筛选胶囊上的题数与下方可见列表始终一致 */
const baseFilteredItems = computed(() =>
  items.value.filter((q) => {
    if (filter.value !== 'all' && (filter.value === 'reviewed') !== q.reviewed) return false
    if (typeFilter.value !== 'all' && q.type !== typeFilter.value) return false
    if (diffFilter.value === 'none' && Boolean(q.difficulty)) return false
    if (diffFilter.value !== 'all' && diffFilter.value !== 'none' && (q.difficulty || '') !== diffFilter.value) return false
    return true
  }),
)

/** 各难易度题数（跟随当前审核状态、题型与知识点筛选实时统计） */
const diffCounts = computed(() => {
  const picked = pointFilter.value.length ? new Set(pointFilter.value) : null
  const c = { total: 0, 易: 0, 中: 0, 难: 0, none: 0 }
  for (const q of items.value) {
    if (filter.value !== 'all' && (filter.value === 'reviewed') !== q.reviewed) continue
    if (typeFilter.value !== 'all' && q.type !== typeFilter.value) continue
    if (picked && !pointTitlesOf(q).some((t) => picked.has(t))) continue
    c.total += 1
    if (q.difficulty === '易') c.易 += 1
    else if (q.difficulty === '中') c.中 += 1
    else if (q.difficulty === '难') c.难 += 1
    else c.none += 1
  }
  return c
})

const pointCounts = computed(() => {
  const counts = new Map<string, number>()
  for (const q of baseFilteredItems.value) {
    const uniq = new Set(pointTitlesOf(q))
    for (const t of uniq) counts.set(t, (counts.get(t) ?? 0) + 1)
  }
  return counts
})

/** 有题的知识点（优先按本章知识图谱顺序排，其余按出现顺序跟在后面） */
const availablePoints = computed(() => {
  const counts = pointCounts.value
  const out: string[] = []
  const seen = new Set<string>()
  if (single.value && chapterPointOptions.value.length) {
    for (const pt of chapterPointOptions.value) {
      if ((counts.get(pt.title) ?? 0) > 0 && !seen.has(pt.title)) {
        seen.add(pt.title)
        out.push(pt.title)
      }
    }
  }
  for (const t of counts.keys()) {
    if (!seen.has(t)) {
      seen.add(t)
      out.push(t)
    }
  }
  return out
})

const KP_BAR_COLLAPSE_LIMIT = 4
const kpBarPoints = computed(() => {
  if (kpBarExpanded.value || availablePoints.value.length <= KP_BAR_COLLAPSE_LIMIT) return availablePoints.value
  // 折叠时优先保证已选中的知识点可见，再按顺序补齐
  const pickedSet = new Set(pointFilter.value)
  const pickedFirst = availablePoints.value.filter((t) => pickedSet.has(t))
  const rest = availablePoints.value.filter((t) => !pickedSet.has(t))
  return [...pickedFirst, ...rest].slice(0, Math.max(KP_BAR_COLLAPSE_LIMIT, pickedFirst.length))
})

watch(availablePoints, (list) => {
  if (!pointFilter.value.length) return
  const valid = new Set(list)
  const next = pointFilter.value.filter((t) => valid.has(t))
  if (next.length !== pointFilter.value.length) pointFilter.value = next
})

const isFiltered = computed(
  () => filter.value !== 'all' || typeFilter.value !== 'all' || diffFilter.value !== 'all' || pointFilter.value.length > 0,
)

const shown = computed(() => {
  const picked = pointFilter.value.length ? new Set(pointFilter.value) : null
  return baseFilteredItems.value.filter((q) => {
    if (picked && !pointTitlesOf(q).some((t) => picked.has(t))) return false
    return true
  })
})

// 切换章节、审核状态、题型、难度或知识点筛选时，自动将勾选集合收敛到当前可见题，防止误删/误改屏幕外隐藏题目
watch(shown, (list) => {
  if (!pickedKeys.value.length) return
  const visible = new Set(list.map(itemKey))
  const pruned = pickedKeys.value.filter((k) => visible.has(k))
  if (pruned.length !== pickedKeys.value.length) pickedKeys.value = pruned
})
const reviewedCount = computed(() => items.value.filter((q) => q.reviewed).length)
const shownUnreviewedCount = computed(() => shown.value.filter((q) => !q.reviewed).length)

function togglePointFilter(title: string) {
  if (pointFilter.value.includes(title)) {
    pointFilter.value = pointFilter.value.filter((t) => t !== title)
  } else {
    pointFilter.value = [...pointFilter.value, title]
  }
}

function filterOnlyPoint(title: string) {
  if (pointFilter.value.length === 1 && pointFilter.value[0] === title) {
    pointFilter.value = []
  } else {
    pointFilter.value = [title]
  }
}

function clearAllFilters() {
  filter.value = 'all'
  typeFilter.value = 'all'
  diffFilter.value = 'all'
  pointFilter.value = []
}
const exportChapterId = computed(() => (single.value ? scope.value : (chapters.value[0] ?? '')))
const exportScope = computed<'chapter' | 'course'>(() => (single.value ? 'chapter' : 'course'))
const pagesOf = (id: string) => sets.value[id]?.pages ?? []
const chapterPages = computed(() => (single.value ? pagesOf(scope.value) : []))
const firstPage = computed(() => chapterPages.value[0] ?? 1)
const lastPage = computed(() => chapterPages.value[chapterPages.value.length - 1] ?? 1)
const hasNotes = computed(() => scopeIds.value.some((id) => pagesOf(id).length))
const generating = computed(() => single.value && live.exerciseGenerating.includes(scope.value))

function message(error: unknown) {
  return error instanceof ApiError ? error.message : String(error)
}

/** 读题。换范围时页码范围重置成全章；刷新和出题后保留老师选的范围 */
async function load(resetRange = true): Promise<boolean> {
  const ids = scopeIds.value
  const key = scope.value
  if (!ids.length) {
    sets.value = {}
    return false
  }
  loading.value = true
  try {
    const results = await Promise.all(ids.map((id) => api.exercises(id).then((set) => [id, set] as const)))
    if (scope.value !== key) return false
    sets.value = Object.fromEntries(results)
    if (resetRange && single.value) {
      form.pageFrom = firstPage.value
      form.pageTo = lastPage.value
      clearQuotaPoints()
      void loadChapterKnowledge()
    }
    keepSelection()
    await applyPendingFocus()
    return true
  } catch (error) {
    ElMessage.error(`读取失败：${message(error)}`)
    return false
  } finally {
    loading.value = false
  }
}

// 左栏换了章：习题跟着换（看全部章时不动）
watch(
  () => live.currentId,
  (id) => {
    if (single.value && id && id !== scope.value) scope.value = id
  },
)
// 换了课程：回到这门课的当前章
watch(
  () => live.currentGroup?.id,
  () => {
    returnToExams.value = false
    recentNewKeys.value = new Set()
    if (!single.value && chapters.value.length) void load()
    else if (single.value && !chapters.value.includes(scope.value)) {
      scope.value = chapters.value.includes(live.currentId) ? live.currentId : (chapters.value[0] ?? ALL)
    }
  },
)
watch(scope, (value) => {
  selected.value = null
  kpBarExpanded.value = false
  if (value !== ALL && value !== live.currentId) void live.selectCourse(value)
  void load()
})
// 章节增删或新章生成完成：同步范围并刷新题库，避免残留已删除章节的旧题
watch(
  () => chapters.value.join(','),
  () => {
    if (single.value && !chapters.value.includes(scope.value)) {
      scope.value = chapters.value.includes(live.currentId) ? live.currentId : (chapters.value[0] ?? ALL)
      return
    }
    void load(false)
  },
)
// 出题或知识图谱更新（不管是不是这一栏发起的）：重读题库与知识点，保证标签实时对齐
watch(() => live.exerciseVersion, () => void load(false))
watch(
  () => live.knowledgeVersion,
  () => {
    void loadChapterKnowledge()
    void load(false)
  },
)

/** 当前章节实时出题进度（由后端 SSE 流推送真实批次与阶段） */
const genProgress = reactive({
  active: false,
  chapterId: '',
  percent: 0,
  done: 0,
  total: 0,
  completedBatches: 0,
  totalBatches: 0,
  stage: '',
  elapsedSec: 0,
})
let genElapsedTimer: number | null = null

function startGenProgress(chapterId: string, total: number, stage: string) {
  stopGenProgress()
  genProgress.active = true
  genProgress.chapterId = chapterId
  genProgress.percent = 4
  genProgress.done = 0
  genProgress.total = total
  genProgress.completedBatches = 0
  genProgress.totalBatches = 0
  genProgress.stage = stage
  genProgress.elapsedSec = 0
  const startedAt = Date.now()
  genElapsedTimer = window.setInterval(() => {
    genProgress.elapsedSec = Math.floor((Date.now() - startedAt) / 1000)
    // 等待单批大模型返回时做轻缓视觉推进（不超过当前批次上界，收到真实批次事件后立刻对齐）
    const ceiling =
      genProgress.totalBatches > 0
        ? Math.min(86, 10 + Math.floor((76 * (genProgress.completedBatches + 0.85)) / genProgress.totalBatches))
        : 65
    if (genProgress.percent < ceiling) {
      genProgress.percent = Math.min(ceiling, genProgress.percent + 1)
    }
  }, 1000)
}

function updateGenProgress(info: {
  percent: number
  stage: string
  done: number
  total: number
  completedBatches: number
  totalBatches: number
}) {
  genProgress.percent = Math.max(genProgress.percent, Math.min(99, info.percent))
  if (info.stage) genProgress.stage = info.stage
  genProgress.done = info.done
  if (info.total > 0) genProgress.total = info.total
  genProgress.completedBatches = info.completedBatches
  genProgress.totalBatches = info.totalBatches
}

function stopGenProgress() {
  if (genElapsedTimer !== null) {
    window.clearInterval(genElapsedTimer)
    genElapsedTimer = null
  }
  genProgress.active = false
}

async function generate() {
  const id = scope.value
  if (!single.value || live.exerciseGenerating.includes(id)) return
  live.exerciseGenerating = [...live.exerciseGenerating, id]
  startGenProgress(id, formTotal.value, `正在准备生成 ${formTotal.value} 道习题…`)
  try {
    const customText = customPrompt.value.trim()
    const result = await api.generateExercisesStream(
      id,
      {
        ...form,
        stylePreset: customText ? 'standard' : stylePreset.value,
        customPrompt: customText,
        difficulty: genDifficulty.value || undefined,
        mentions: promptMentions.value.length ? promptMentions.value : undefined,
      },
      { onProgress: updateGenProgress },
    )
    genProgress.percent = 100
    sets.value = { ...sets.value, [id]: result }
    if (result.added) {
      const addedIds = result.addedIds?.length
        ? result.addedIds
        : result.questions.slice(0, result.added).map((q) => q.id)
      markRecentNew(id, addedIds)
      genOpen.value = false
      if (filter.value === 'reviewed') filter.value = 'all'
      if (typeFilter.value !== 'all' && form[typeFilter.value] === 0) typeFilter.value = 'all'
      if (diffFilter.value !== 'all') diffFilter.value = 'all'
      if (pointFilter.value.length) pointFilter.value = []
      await nextTick()
      const firstNew = shown.value.find((q) => q.chapterId === id && addedIds.includes(q.id))
      if (firstNew) selectQuestion(firstNew)
      scrollEl.value?.scrollTo({ top: 0, behavior: 'smooth' })
      ElMessage.success(`已生成 ${result.added} 道`)
    } else ElMessage.warning(result.notes[0] ?? '未生成新题')
    for (const note of result.added ? result.notes : result.notes.slice(1)) ElMessage.warning(note)
  } catch (error) {
    ElMessage.error(`生成失败：${message(error)}`)
  } finally {
    stopGenProgress()
    live.exerciseGenerating = live.exerciseGenerating.filter((x) => x !== id)
    live.exerciseVersion += 1
  }
}

async function generateByQuotas() {
  const id = scope.value
  if (!single.value || live.exerciseGenerating.includes(id)) return
  const pointQuotas: PointExerciseQuota[] = selectedQuotaRows.value
    .filter((r) => r.total > 0)
    .map((r) => ({
      title: r.title,
      section: r.sectionNumber,
      single: r.single,
      multiple: r.multiple,
      judge: r.judge,
      blank: r.blank,
      short: r.short,
    }))
  const total = quotaTotal.value
  if (!pointQuotas.length || total <= 0 || total > 120) return
  const requestedTitles = [...new Set(pointQuotas.map((p) => p.title))]
  const isSubset = requestedTitles.length > 0 && requestedTitles.length < selectablePointOptions.value.length

  live.exerciseGenerating = [...live.exerciseGenerating, id]
  startGenProgress(id, total, `正在按知识点准备生成 ${total} 道习题…`)
  try {
    const customText = customPrompt.value.trim()
    const result = await api.generateExercisesStream(
      id,
      {
        single: quotaSums.value.single,
        multiple: quotaSums.value.multiple,
        judge: quotaSums.value.judge,
        blank: quotaSums.value.blank,
        short: quotaSums.value.short,
        pointQuotas,
        stylePreset: customText ? 'standard' : stylePreset.value,
        customPrompt: customText,
        difficulty: genDifficulty.value || undefined,
        mentions: promptMentions.value.length ? promptMentions.value : undefined,
      },
      { onProgress: updateGenProgress },
    )
    genProgress.percent = 100
    sets.value = { ...sets.value, [id]: result }
    if (result.added) {
      const addedIds = result.addedIds?.length
        ? result.addedIds
        : result.questions.slice(0, result.added).map((q) => q.id)
      markRecentNew(id, addedIds)
      genOpen.value = false
      if (filter.value === 'reviewed') filter.value = 'all'
      if (typeFilter.value !== 'all' && quotaSums.value[typeFilter.value] === 0) typeFilter.value = 'all'
      if (diffFilter.value !== 'all') diffFilter.value = 'all'
      if (isSubset) {
        const hit = requestedTitles.filter((t) => availablePoints.value.includes(t))
        pointFilter.value = hit
      } else {
        pointFilter.value = []
      }
      await nextTick()
      const firstNew = shown.value.find((q) => q.chapterId === id && addedIds.includes(q.id))
      if (firstNew) selectQuestion(firstNew)
      scrollEl.value?.scrollTo({ top: 0, behavior: 'smooth' })
      ElMessage.success(`已生成 ${result.added} 道`)
    } else ElMessage.warning(result.notes[0] ?? '未生成新题')
    for (const note of result.added ? result.notes : result.notes.slice(1)) ElMessage.warning(note)
  } catch (error) {
    ElMessage.error(`生成失败：${message(error)}`)
  } finally {
    stopGenProgress()
    live.exerciseGenerating = live.exerciseGenerating.filter((x) => x !== id)
    live.exerciseVersion += 1
  }
}

function answerBlanks(q: Question): string[] {
  if (Array.isArray(q.answer)) return q.answer.map((x) => String(x).trim()).filter(Boolean)
  const text = String(q.answer ?? '').trim()
  return text ? [text] : []
}

function answerShort(q: Question): string {
  return Array.isArray(q.answer) ? q.answer.join('\n') : String(q.answer ?? '')
}

async function patch(q: Item, body: Record<string, unknown>) {
  try {
    const set = await api.updateQuestion(q.chapterId, q.id, body)
    sets.value = { ...sets.value, [q.chapterId]: set }
    if (body.reviewed === true || body.delete === true) {
      clearRecentNew([itemKey(q)])
    }
    return true
  } catch (error) {
    ElMessage.error(message(error))
    return false
  }
}

async function remove(q: Item) {
  try {
    await ElMessageBox.confirm('将删除这道题。', '删除习题', {
      confirmButtonText: '删除',
      cancelButtonText: '取消',
      type: 'warning',
      confirmButtonClass: 'el-button--danger',
    })
  } catch {
    return
  }
  if ((await patch(q, { delete: true })) && selected.value?.qid === q.id) selected.value = null
  keepSelection()
}

async function reviewAll() {
  try {
    if (!isFiltered.value) {
      const ids = scopeIds.value.filter((id) => (sets.value[id]?.questions ?? []).some((q) => !q.reviewed))
      const results = await Promise.all(ids.map((id) => api.reviewAllQuestions(id, true).then((set) => [id, set] as const)))
      sets.value = { ...sets.value, ...Object.fromEntries(results) }
      clearRecentNew(items.value.filter((q) => ids.includes(q.chapterId)).map(itemKey))
      return
    }
    const byChapter = new Map<string, string[]>()
    const markedKeys: string[] = []
    for (const q of shown.value) {
      if (q.reviewed) continue
      markedKeys.push(itemKey(q))
      const list = byChapter.get(q.chapterId)
      if (list) list.push(q.id)
      else byChapter.set(q.chapterId, [q.id])
    }
    if (!byChapter.size) return
    const results = await Promise.all(
      [...byChapter.entries()].map(([id, qids]) => api.reviewAllQuestions(id, true, qids).then((set) => [id, set] as const)),
    )
    sets.value = { ...sets.value, ...Object.fromEntries(results) }
    clearRecentNew(markedKeys)
  } catch (error) {
    ElMessage.error(message(error))
  }
}

function isCorrect(q: Question, key: string) {
  return Array.isArray(q.answer) ? q.answer.includes(key) : q.answer === key
}

/* ------------------------------------------------------------ 右侧预览 */

const selected = ref<{ qid: string; chapterId: string; page: number; highlight: string } | null>(null)

/** 题目列表或筛选条件变了：选中的题不在当前可见列表里就切到第一道匹配题，同步更新右侧预览 */
function keepSelection() {
  const list = shown.value
  const current = selected.value
  if (current && list.some((q) => q.id === current.qid && q.chapterId === current.chapterId)) {
    if (pointFilter.value.length === 1 && current.highlight !== pointFilter.value[0]) {
      selected.value = { ...current, highlight: pointFilter.value[0] }
    }
    return
  }
  const first = list.find((q) => q.page) ?? list[0]
  const highlight = pointFilter.value.length === 1 ? pointFilter.value[0] : ''
  selected.value = first
    ? { qid: first.id, chapterId: first.chapterId, page: first.page || pagesOf(first.chapterId)[0] || 1, highlight }
    : null
}

watch(
  () => [shown.value.map((q) => `${q.chapterId}/${q.id}`).join(','), pointFilter.value.join(',')] as const,
  () => keepSelection(),
)

function selectQuestion(q: Item) {
  selected.value = { qid: q.id, chapterId: q.chapterId, page: q.page || pagesOf(q.chapterId)[0] || 1, highlight: '' }
}

function onQuestionClick(q: Item) {
  if (batchMode.value) {
    togglePickQuestion(q)
    return
  }
  selectQuestion(q)
}

async function applyPendingFocus() {
  const handoff = pendingNewExercises.current
  if (handoff) {
    pendingNewExercises.current = null
    if (handoff.keys.length) {
      const next = new Set(recentNewKeys.value)
      for (const k of handoff.keys) next.add(k)
      recentNewKeys.value = next
    }
    returnToExams.value = Boolean(handoff.fromExams)
    filter.value = 'open'
    typeFilter.value = 'all'
    diffFilter.value = 'all'
    pointFilter.value = []
    await nextTick()
    keepSelection()
    scrollEl.value?.scrollTo({ top: 0, behavior: 'smooth' })
    return
  }
  const focus = pendingExerciseFocus.current
  if (!focus) return
  const { chapterId, qid } = focus
  const hit = items.value.find((q) => q.chapterId === chapterId && q.id === qid)
  if (!hit) return
  pendingExerciseFocus.current = null
  filter.value = 'all'
  typeFilter.value = 'all'
  diffFilter.value = 'all'
  pointFilter.value = []
  selectQuestion(hit)
  await nextTick()
  document.querySelector(`[data-qid="${CSS.escape(`${chapterId}/${qid}`)}"]`)?.scrollIntoView({ block: 'center', behavior: 'smooth' })
}

/** 点图谱里的知识点：翻到它讲到的页（题目出处页在里面就停在出处页），讲义里标出它的名字 */
function selectGraphPoint(q: Item, point: GraphPoint) {
  const page = q.page && point.pages.includes(q.page) ? q.page : (point.pages[0] ?? q.page)
  selected.value = { qid: q.id, chapterId: q.chapterId, page: page || pagesOf(q.chapterId)[0] || 1, highlight: point.title }
}

/** 还没有知识图谱时点题目自带的知识点：题目标了页码就用它；没标就到这一章里找主题含这个词的页 */
function selectPoint(q: Item, point: string) {
  let page = q.page
  if (!page && live.detail?.id === q.chapterId) {
    page = live.detail.pageRows.find((r) => r.topic.includes(point))?.index ?? 0
  }
  selected.value = { qid: q.id, chapterId: q.chapterId, page: page || pagesOf(q.chapterId)[0] || 1, highlight: point }
}

function setPreviewPage(page: number) {
  if (selected.value) selected.value = { ...selected.value, page, highlight: selected.value.highlight }
}

/* ------------------------------------------------------------ 编辑 */

const editing = ref<Item | null>(null)
const draft = reactive({
  question: '',
  options: { a: '', b: '', c: '', d: '' } as Record<string, string>,
  single: 'a',
  multiple: [] as string[],
  blankText: '',
  shortText: '',
  explanation: '',
  difficulty: '' as '' | ExerciseDifficulty,
  points: '',
  pointList: [] as string[],
  page: 0,
})
const saving = ref(false)
const aiEditInstruction = ref('')
const aiEditing = ref(false)
/** 编辑的这道题所在章的知识图谱（按节分组的知识点名字）；空 = 这一章还没生成知识点，知识点照旧手填 */
const editCatalog = ref<{ section: string; titles: string[] }[]>([])
const editLastPage = computed(() => {
  const pages = editing.value ? pagesOf(editing.value.chapterId) : []
  return pages[pages.length - 1] ?? 1
})

async function edit(q: Item) {
  // 先取图谱再打开，免得知识点一栏先出手填框、再换成下拉
  const k = q.graph_points ? await api.knowledge(q.chapterId).catch(() => null) : null
  editCatalog.value = k && k.source !== 'auto'
    ? k.sections
        .map((s) => ({ section: stripSectionPrefix(s.title) || s.number || '本节', titles: s.points.map((p) => p.title).filter(Boolean) }))
        .filter((s) => s.titles.length)
    : []
  editing.value = q
  draft.question = q.question
  draft.options = { a: '', b: '', c: '', d: '', ...q.options }
  draft.single = Array.isArray(q.answer) ? (q.answer[0] ?? 'a') : q.answer
  draft.multiple = Array.isArray(q.answer) ? [...q.answer] : [q.answer]
  draft.blankText = q.type === 'blank' ? answerBlanks(q).join('；') : ''
  draft.shortText = q.type === 'short' ? answerShort(q) : ''
  draft.explanation = q.explanation
  draft.difficulty = (q.difficulty || '') as '' | ExerciseDifficulty
  draft.points = q.knowledge_points.join('、')
  draft.pointList = (q.graph_points ?? []).map((p) => p.title)
  draft.page = q.page
  aiEditInstruction.value = ''
  aiEditing.value = false
}

async function runAiEditQuestion() {
  const q = editing.value
  const instruction = aiEditInstruction.value.trim()
  if (!q || !instruction || aiEditing.value) return
  aiEditing.value = true
  try {
    let answer: string | string[] = draft.single
    let options: Record<string, string> = draft.options
    if (q.type === 'multiple') {
      answer = draft.multiple
    } else if (q.type === 'judge') {
      options = q.options
    } else if (q.type === 'blank') {
      options = {}
      answer = draft.blankText.split(/[;；\r\n]+/).map((s) => s.trim()).filter(Boolean)
    } else if (q.type === 'short') {
      options = {}
      answer = draft.shortText.trim()
    }
    const res = await api.aiEditQuestion(q.chapterId, q.id, {
      instruction,
      current: {
        question: draft.question,
        options,
        answer,
        explanation: draft.explanation,
        difficulty: draft.difficulty,
        page: draft.page,
      },
    })
    const next = res.question
    draft.question = next.question
    if (q.type === 'single' || q.type === 'multiple') {
      draft.options = { a: '', b: '', c: '', d: '', ...next.options }
    }
    if (q.type === 'multiple') {
      draft.multiple = Array.isArray(next.answer) ? [...next.answer] : [String(next.answer)]
    } else if (q.type === 'blank') {
      draft.blankText = answerBlanks(next).join('；')
    } else if (q.type === 'short') {
      draft.shortText = answerShort(next)
    } else {
      draft.single = Array.isArray(next.answer) ? (next.answer[0] ?? 'a') : String(next.answer)
    }
    draft.explanation = next.explanation || ''
    if (next.difficulty) draft.difficulty = next.difficulty
    aiEditInstruction.value = ''
    ElMessage.success('已生成修改并填入下方，确认后点「保存」即可')
  } catch (error) {
    ElMessage.error(`AI 修改失败：${message(error)}`)
  } finally {
    aiEditing.value = false
  }
}

async function saveEdit() {
  const q = editing.value
  if (!q) return
  saving.value = true
  let answer: string | string[] = draft.single
  let options: Record<string, string> = draft.options
  if (q.type === 'multiple') {
    answer = draft.multiple
  } else if (q.type === 'judge') {
    options = q.options
  } else if (q.type === 'blank') {
    options = {}
    answer = draft.blankText
      .split(/[;；\r\n]+/)
      .map((s) => s.trim())
      .filter(Boolean)
  } else if (q.type === 'short') {
    options = {}
    answer = draft.shortText.trim()
  }
  const ok = await patch(q, {
    question: draft.question,
    options,
    answer,
    explanation: draft.explanation,
    difficulty: draft.difficulty,
    knowledge_points: editCatalog.value.length ? draft.pointList : draft.points,
    page: draft.page,
  })
  saving.value = false
  if (ok) editing.value = null
}

function scrollToQuestion(chapterId: string, qid: string) {
  void nextTick(() => {
    document.querySelector(`[data-qid="${CSS.escape(`${chapterId}/${qid}`)}"]`)?.scrollIntoView({ block: 'nearest', behavior: 'smooth' })
  })
}

/** 键盘快捷审题：J/K（或 ↑/↓）切题并同步右侧课件预览，R 切换已审核状态 */
function onKeydown(event: KeyboardEvent) {
  if (editing.value || event.ctrlKey || event.metaKey || event.altKey) return
  const target = event.target as HTMLElement | null
  if (target && target.closest('input, textarea, select, [contenteditable="true"], .el-select, .el-overlay, [role="dialog"]')) return
  const list = shown.value
  if (!list.length) return
  const key = event.key.toLowerCase()
  if (key === 'j' || event.key === 'ArrowDown' || key === 'k' || event.key === 'ArrowUp') {
    event.preventDefault()
    const step = key === 'j' || event.key === 'ArrowDown' ? 1 : -1
    const curIdx = selected.value
      ? list.findIndex((q) => q.id === selected.value?.qid && q.chapterId === selected.value?.chapterId)
      : -1
    const nextIdx = curIdx < 0 ? (step > 0 ? 0 : list.length - 1) : Math.min(Math.max(0, curIdx + step), list.length - 1)
    const nextQ = list[nextIdx]
    if (nextQ) {
      selectQuestion(nextQ)
      scrollToQuestion(nextQ.chapterId, nextQ.id)
    }
    return
  }
  if (key === 'r' && selected.value) {
    const cur = list.find((q) => q.id === selected.value?.qid && q.chapterId === selected.value?.chapterId)
    if (!cur) return
    event.preventDefault()
    void patch(cur, { reviewed: !cur.reviewed })
  }
}

onMounted(() => window.addEventListener('keydown', onKeydown))
onBeforeUnmount(() => {
  window.removeEventListener('keydown', onKeydown)
  stopGenProgress()
})

void load()
</script>

<template>
  <EmptyState v-if="!chapters.length" icon="list-tree" title="本课程暂无已生成的课件" />

  <div v-else class="ex" :class="{ 'no-preview': !(previewOpen && (items.length > 0 || Boolean(selected))) }">
    <div class="ex-list">
      <div class="toolbar">
        <div class="toolbar-left">
          <el-select v-model="scope" size="small" class="scope-select">
            <el-option v-if="chapters.length > 1" :value="ALL" label="全部章" />
            <el-option v-for="id in chapters" :key="id" :value="id" :label="id" />
          </el-select>
          <div class="seg" role="tablist" aria-label="审核状态筛选">
            <button type="button" role="tab" :aria-selected="filter === 'all'" :class="{ on: filter === 'all' }" @click="filter = 'all'">全部</button>
            <button type="button" role="tab" :aria-selected="filter === 'open'" :class="{ on: filter === 'open' }" @click="filter = 'open'">未审核</button>
            <button type="button" role="tab" :aria-selected="filter === 'reviewed'" :class="{ on: filter === 'reviewed' }" @click="filter = 'reviewed'">已审核</button>
          </div>
          <el-select v-model="typeFilter" size="small" class="type-select" aria-label="题型筛选">
            <el-option value="all" label="全部题型" />
            <el-option value="single" label="单选题" />
            <el-option value="multiple" label="多选题" />
            <el-option value="judge" label="判断题" />
            <el-option value="blank" label="填空题" />
            <el-option value="short" label="简答题" />
          </el-select>
          <el-select v-model="diffFilter" size="small" class="diff-select" aria-label="难度筛选">
            <el-option value="all" label="全部难度">
              <span class="diff-opt"><span>全部难度</span><em class="num">{{ diffCounts.total }}</em></span>
            </el-option>
            <el-option value="易" label="易">
              <span class="diff-opt"><span>易</span><em class="num">{{ diffCounts.易 }}</em></span>
            </el-option>
            <el-option value="中" label="中">
              <span class="diff-opt"><span>中</span><em class="num">{{ diffCounts.中 }}</em></span>
            </el-option>
            <el-option value="难" label="难">
              <span class="diff-opt"><span>难</span><em class="num">{{ diffCounts.难 }}</em></span>
            </el-option>
            <el-option v-if="diffCounts.none > 0" value="none" label="未标注">
              <span class="diff-opt"><span>未标注</span><em class="num">{{ diffCounts.none }}</em></span>
            </el-option>
          </el-select>
          <span v-if="!availablePoints.length" class="toolbar-stat num">
            <template v-if="shown.length !== items.length">{{ shown.length }} / </template>{{ items.length }} 道 · 已审 {{ reviewedCount }}
          </span>
        </div>
        <div class="toolbar-ops">
          <el-button
            v-if="items.length"
            size="small"
            :type="batchMode ? 'primary' : 'default'"
            :plain="batchMode"
            @click="toggleBatchMode"
          >
            <AppIcon name="list-checks" :size="13" /> {{ batchMode ? '退出批量' : '批量操作' }}
          </el-button>
          <el-button
            v-if="!batchMode"
            size="small"
            :disabled="isFiltered ? !shownUnreviewedCount : (!items.length || reviewedCount === items.length)"
            :title="isFiltered ? '仅将当前筛选结果中的未审核题标为已审核' : '将本范围全部题标为已审核'"
            @click="reviewAll"
          >
            {{ isFiltered ? `标为已审核（${shownUnreviewedCount}）` : '全部标为已审核' }}
          </el-button>
          <el-dropdown v-if="exportChapterId" trigger="click" placement="bottom-end" :disabled="!reviewedCount">
            <el-button size="small" type="primary" plain :disabled="!reviewedCount" :title="reviewedCount ? '导出已审核习题' : '请先将至少 1 道习题标为已审核再导出'">
              <AppIcon name="download" :size="13" /> 导出 <AppIcon name="chevron-down" :size="12" class="drop-caret" />
            </el-button>
            <template #dropdown>
              <el-dropdown-menu>
                <el-dropdown-item class="export-drop-item">
                  <a class="drop-link" :href="api.exercisesExportUrl(exportChapterId, 'xuexitong', exportScope)">
                    学习通 Excel 模板 (.xlsx)
                  </a>
                </el-dropdown-item>
                <el-dropdown-item class="export-drop-item">
                  <a class="drop-link" :href="api.exercisesExportUrl(exportChapterId, 'docx', exportScope)">
                    学习通 Word 智能导入 (.docx)
                  </a>
                </el-dropdown-item>
                <el-dropdown-item class="export-drop-item">
                  <a class="drop-link" :href="api.exercisesExportUrl(exportChapterId, 'txt', exportScope)">
                    智能导入文本 (.txt)
                  </a>
                </el-dropdown-item>
                <el-dropdown-item divided class="export-drop-item">
                  <a class="drop-link" :href="api.exercisesExportUrl(exportChapterId, 'generic', exportScope)">
                    通用表格·含页码 (.xlsx)
                  </a>
                </el-dropdown-item>
              </el-dropdown-menu>
            </template>
          </el-dropdown>
        </div>
      </div>

      <div v-if="batchMode && shown.length" class="batch-bar">
        <div class="batch-left">
          <span class="batch-info num">已选 <b>{{ pickedKeys.length }}</b> / {{ shown.length }} 道</span>
          <el-button size="small" text @click="togglePickAllShown">
            {{ shown.length > 0 && shown.every((q) => pickedKeys.includes(itemKey(q))) ? '取消全选' : '全选当前' }}
          </el-button>
        </div>
        <div class="batch-ops">
          <el-button
            size="small"
            :loading="batchReviewing"
            :disabled="!pickedKeys.length || batchDeleting"
            @click="batchSetReviewed(true)"
          >
            标为已审核（{{ pickedKeys.length }}）
          </el-button>
          <el-button
            size="small"
            :loading="batchReviewing"
            :disabled="!pickedKeys.length || batchDeleting"
            @click="batchSetReviewed(false)"
          >
            取消审核（{{ pickedKeys.length }}）
          </el-button>
          <el-button
            size="small"
            type="primary"
            plain
            :disabled="!pickedKeys.length || batchDeleting || batchReviewing"
            @click="batchAiOpen = true"
          >
            <AppIcon name="sparkles" :size="13" /> 批量 AI 编辑（{{ pickedKeys.length }}）
          </el-button>
          <el-button size="small" type="danger" :loading="batchDeleting" :disabled="!pickedKeys.length" @click="batchDeleteSelected">
            <AppIcon name="trash" :size="13" /> 删除已选（{{ pickedKeys.length }}）
          </el-button>
        </div>
      </div>

      <div v-if="availablePoints.length" class="kp-filter-bar" role="region" aria-label="知识点快捷筛选">
        <span class="kp-bar-head">
          <AppIcon name="funnel" :size="12" />
          <span>知识点</span>
        </span>
        <div class="kp-bar-chips" :class="{ expanded: kpBarExpanded }">
          <button
            type="button"
            class="kp-pill"
            :class="{ on: !pointFilter.length }"
            @click="pointFilter = []"
          >
            <span>全部</span>
            <em class="num">{{ baseFilteredItems.length }}</em>
          </button>
          <button
            v-for="pt in kpBarPoints"
            :key="pt"
            type="button"
            class="kp-pill"
            :class="{ on: pointFilter.includes(pt) }"
            :title="pointFilter.includes(pt) ? `点击取消筛选「${pt}」` : `只看「${pt}」（支持多选）`"
            @click="togglePointFilter(pt)"
          >
            <span class="kp-pill-txt">{{ pt }}</span>
            <em class="num">{{ pointCounts.get(pt) ?? 0 }}</em>
          </button>
        </div>
        <button
          v-if="availablePoints.length > 4"
          type="button"
          class="kp-pill kp-pill--more"
          :title="kpBarExpanded ? '收起知识点列表' : `展开全部 ${availablePoints.length} 个知识点`"
          @click="kpBarExpanded = !kpBarExpanded"
        >
          <span>{{ kpBarExpanded ? '收起' : `展开 (${availablePoints.length})` }}</span>
          <AppIcon :name="kpBarExpanded ? 'chevron-up' : 'chevron-down'" :size="11" />
        </button>
        <button v-if="pointFilter.length" type="button" class="kp-bar-clear" @click="pointFilter = []">
          <AppIcon name="x" :size="11" />
          <span>清空</span>
        </button>
        <span class="toolbar-stat num kp-stat-tail">
          <template v-if="shown.length !== items.length">{{ shown.length }} / </template>{{ items.length }} 道 · 已审 {{ reviewedCount }}
        </span>
      </div>

      <div v-if="returnToExams" class="from-exams-bar">
        <div class="from-exams-main">
          <AppIcon name="sparkles" :size="13" class="from-exams-ico" />
          <span v-if="recentNewUnreviewedCount > 0">
            来自试卷补题 · <b class="num">{{ recentNewUnreviewedCount }}</b> 道新题已置顶，审核后可返回试卷继续组卷
          </span>
          <span v-else>来自试卷补题 · 本批新题已审核完成，可返回试卷继续组卷</span>
        </div>
        <div class="from-exams-ops">
          <el-button size="small" type="primary" plain @click="backToExams">
            <AppIcon name="arrow-left" :size="13" /> 返回试卷
          </el-button>
          <button type="button" class="from-exams-close" title="关闭提示" @click="returnToExams = false">
            <AppIcon name="x" :size="12" />
          </button>
        </div>
      </div>

      <div ref="scrollEl" class="scroll" data-scroll-key="exercises-scroll">
        <EmptyState v-if="!loading && !hasNotes" icon="list-tree" title="暂无讲稿">
          <el-button size="small" type="primary" @click="router.push('/courses?tab=overview&focus=generate')">前往生成</el-button>
        </EmptyState>

        <template v-else>
          <section v-if="single" class="gen-studio" :class="{ open: genOpen }">
            <div class="gen-bar">
              <div class="gen-bar-main">
                <span class="gen-title-wrap">
                  <span class="gen-icon" aria-hidden="true"><AppIcon name="sparkles" :size="13" /></span>
                  <span class="gen-title">{{ chapterPointOptions.length ? '按知识点定量出题' : '生成习题' }}</span>
                </span>
                <span v-if="!genOpen || !chapterPointOptions.length" class="gen-summary num" :title="genSummary">{{ genSummary }}</span>
                <button
                  v-if="!providers.hasOwnKey"
                  type="button"
                  class="gen-key-pill"
                  title="尚未配置 API Key，点击前往设置"
                  @click="router.push('/settings')"
                >
                  <AppIcon name="triangle-alert" :size="12" />
                  <span>未配 Key</span>
                </button>
              </div>
              <div class="gen-bar-actions">
                <button
                  type="button"
                  class="gen-toggle"
                  :class="{ on: genOpen }"
                  :aria-expanded="genOpen"
                  @click="genOpen = !genOpen"
                >
                  <span>配置参数</span>
                  <AppIcon name="chevron-down" :size="13" class="gen-caret" :class="{ open: genOpen }" />
                </button>
                <el-button
                  v-if="genMode === 'chapter' || !chapterPointOptions.length"
                  size="small"
                  type="primary"
                  :plain="!providers.hasOwnKey"
                  class="gen-submit"
                  :loading="generating"
                  :disabled="!formTotal || !providers.hasOwnKey"
                  :title="!providers.hasOwnKey ? '请先到「设置 → 模型服务」填写文本模型 API Key' : undefined"
                  @click="generate"
                >
                  <AppIcon v-if="!generating" name="wand" :size="13" /> 生成<em class="paid">· 计费</em>
                </el-button>
                <el-button
                  v-else-if="!genOpen"
                  size="small"
                  type="primary"
                  :plain="!providers.hasOwnKey"
                  class="gen-submit"
                  :loading="generating"
                  :disabled="quotaTotal <= 0 || quotaTotal > 120 || !providers.hasOwnKey"
                  :title="!providers.hasOwnKey ? '请先到「设置 → 模型服务」填写文本模型 API Key' : undefined"
                  @click="generateByQuotas"
                >
                  <AppIcon v-if="!generating" name="wand" :size="13" /> 生成 {{ quotaTotal }} 道习题<em class="paid">· 计费</em>
                </el-button>
              </div>
            </div>

            <!-- 折叠态下的实时出题进度条 -->
            <div v-if="generating && !genOpen && genProgress.active && genProgress.chapterId === scope" class="gen-prog-strip">
              <div class="gen-prog-head">
                <span class="gen-prog-stage">
                  <AppIcon name="loader" :size="12" class="spin" />
                  <span>{{ genProgress.stage || '正在出题…' }}</span>
                </span>
                <span class="gen-prog-meta num">
                  <template v-if="genProgress.done > 0">已出 {{ genProgress.done }}/{{ genProgress.total }} 题 · </template>
                  {{ genProgress.percent }}% · {{ genProgress.elapsedSec }}s
                </span>
              </div>
              <el-progress :percentage="genProgress.percent" :stroke-width="4" :show-text="false" />
            </div>

            <Transition name="gen-slide">
              <div v-show="genOpen" class="gen-drawer">
                <div v-if="!providers.hasOwnKey" class="setup-nudge">
                  <AppIcon name="info" :size="14" class="nudge-icon" />
                  <span>尚未配置 API Key，无法生成习题</span>
                  <el-button size="small" type="primary" @click="router.push('/settings')">前往设置</el-button>
                </div>

                <div v-if="genMode === 'chapter' || !chapterPointOptions.length" class="gen">
                  <div class="gen-fields">
                    <label class="gen-field">单选题<el-input-number v-model="form.single" :value-on-clear="0" :min="0" :max="30" size="small" controls-position="right" /></label>
                    <label class="gen-field">多选题<el-input-number v-model="form.multiple" :value-on-clear="0" :min="0" :max="30" size="small" controls-position="right" /></label>
                    <label class="gen-field">判断题<el-input-number v-model="form.judge" :value-on-clear="0" :min="0" :max="30" size="small" controls-position="right" /></label>
                    <label class="gen-field">填空题<el-input-number v-model="form.blank" :value-on-clear="0" :min="0" :max="30" size="small" controls-position="right" /></label>
                    <label class="gen-field">简答题<el-input-number v-model="form.short" :value-on-clear="0" :min="0" :max="20" size="small" controls-position="right" /></label>
                    <label class="gen-field gen-range">
                      讲义页码
                      <el-input-number v-model="form.pageFrom" :value-on-clear="firstPage" :min="firstPage" :max="lastPage" size="small" controls-position="right" />
                      <span class="muted">至</span>
                      <el-input-number v-model="form.pageTo" :value-on-clear="lastPage" :min="firstPage" :max="lastPage" size="small" controls-position="right" />
                    </label>
                  </div>
                </div>

                <div v-else class="quota-studio">
                  <!-- ① 批量配额模式与快捷预设栏 -->
                  <div class="qp-batch">
                    <div class="qp-batch-top">
                      <div class="qp-mode-seg" role="tablist" aria-label="配题方式">
                        <button
                          type="button"
                          role="tab"
                          class="qp-mode-btn"
                          :class="{ on: quotaPlanMode === 'total' }"
                          :aria-selected="quotaPlanMode === 'total'"
                          @click="setQuotaPlanMode('total')"
                        >
                          按总题量分配
                        </button>
                        <button
                          type="button"
                          role="tab"
                          class="qp-mode-btn"
                          :class="{ on: quotaPlanMode === 'perPoint' }"
                          :aria-selected="quotaPlanMode === 'perPoint'"
                          @click="setQuotaPlanMode('perPoint')"
                        >
                          每知识点统一
                        </button>
                      </div>

                      <div v-if="quotaPlanMode === 'total'" class="qp-presets" aria-label="题量预设">
                        <button
                          v-for="preset in totalQuotaPresets"
                          :key="preset.id"
                          type="button"
                          class="qp-preset-pill"
                          :class="{ on: activeTotalPresetId === preset.id }"
                          :title="`${preset.name}（${formatTypeBrief(preset.counts)}）`"
                          @click="applyTotalPreset(preset)"
                        >
                          {{ preset.name }} {{ presetCountsTotal(preset.counts) }}题
                        </button>
                        <button
                          type="button"
                          class="qp-preset-edit-btn"
                          title="自定义各预设的题型数量或新增预设"
                          @click="openPresetEditor(false)"
                        >
                          <AppIcon name="pencil" :size="11" /> 自定义
                        </button>
                      </div>

                      <div class="qp-batch-ops">
                        <el-button
                          size="small"
                          :disabled="!selectablePointOptions.length || allSelectablePicked"
                          @click="selectAllQuotaPoints"
                        >
                          全选知识点
                        </el-button>
                        <el-button
                          v-if="chapterExistingTotal > 0 && uncoveredPointOptions.length > 0"
                          size="small"
                          @click="selectPointsBySubset(uncoveredPointOptions)"
                        >
                          选未出题 ({{ uncoveredPointOptions.length }})
                        </el-button>
                        <el-button
                          v-if="keyPointOptions.length > 0"
                          size="small"
                          @click="selectPointsBySubset(keyPointOptions)"
                        >
                          仅选重难点 ({{ keyPointOptions.length }})
                        </el-button>
                        <el-button
                          v-if="selectedQuotaRows.length > 0"
                          size="small"
                          text
                          type="danger"
                          @click="clearQuotaPoints"
                        >
                          清空已选
                        </el-button>
                      </div>
                    </div>

                    <div class="qp-batch-fields">
                      <template v-if="quotaPlanMode === 'total'">
                        <span class="qp-batch-label">本章总题量：</span>
                        <label class="qp-mini-field">
                          <span>单选</span>
                          <el-input-number
                            :model-value="totalTargetQuota.single"
                            :min="0"
                            :max="60"
                            :step="1"
                            :precision="0"
                            :value-on-clear="0"
                            size="small"
                            controls-position="right"
                            @update:model-value="(v: number | null | undefined) => setTotalTargetField('single', v)"
                          />
                        </label>
                        <label class="qp-mini-field">
                          <span>多选</span>
                          <el-input-number
                            :model-value="totalTargetQuota.multiple"
                            :min="0"
                            :max="60"
                            :step="1"
                            :precision="0"
                            :value-on-clear="0"
                            size="small"
                            controls-position="right"
                            @update:model-value="(v: number | null | undefined) => setTotalTargetField('multiple', v)"
                          />
                        </label>
                        <label class="qp-mini-field">
                          <span>判断</span>
                          <el-input-number
                            :model-value="totalTargetQuota.judge"
                            :min="0"
                            :max="60"
                            :step="1"
                            :precision="0"
                            :value-on-clear="0"
                            size="small"
                            controls-position="right"
                            @update:model-value="(v: number | null | undefined) => setTotalTargetField('judge', v)"
                          />
                        </label>
                        <label class="qp-mini-field">
                          <span>填空</span>
                          <el-input-number
                            :model-value="totalTargetQuota.blank"
                            :min="0"
                            :max="60"
                            :step="1"
                            :precision="0"
                            :value-on-clear="0"
                            size="small"
                            controls-position="right"
                            @update:model-value="(v: number | null | undefined) => setTotalTargetField('blank', v)"
                          />
                        </label>
                        <label class="qp-mini-field">
                          <span>简答</span>
                          <el-input-number
                            :model-value="totalTargetQuota.short"
                            :min="0"
                            :max="60"
                            :step="1"
                            :precision="0"
                            :value-on-clear="0"
                            size="small"
                            controls-position="right"
                            @update:model-value="(v: number | null | undefined) => setTotalTargetField('short', v)"
                          />
                        </label>
                        <span class="qp-auto-hint">按课件篇幅与重难点自动均摊</span>
                        <el-button
                          v-if="!activeTotalPresetId && totalTargetSum > 0 && totalTargetSum <= 120"
                          size="small"
                          text
                          type="primary"
                          @click="openPresetEditor(true)"
                        >
                          存为预设
                        </el-button>
                        <el-button
                          v-if="quotaDriftedFromTarget"
                          size="small"
                          text
                          type="primary"
                          @click="distributeTotalToSelected(false)"
                        >
                          重新均摊
                        </el-button>
                      </template>
                      <template v-else>
                        <span class="qp-batch-label">每知识点统一：</span>
                        <label class="qp-mini-field">
                          <span>单选</span>
                          <el-input-number
                            :model-value="defaultQuota.single"
                            :min="0"
                            :max="20"
                            :step="1"
                            :precision="0"
                            :value-on-clear="0"
                            size="small"
                            controls-position="right"
                            @update:model-value="(v: number | null | undefined) => setDefaultQuotaField('single', v)"
                          />
                        </label>
                        <label class="qp-mini-field">
                          <span>多选</span>
                          <el-input-number
                            :model-value="defaultQuota.multiple"
                            :min="0"
                            :max="20"
                            :step="1"
                            :precision="0"
                            :value-on-clear="0"
                            size="small"
                            controls-position="right"
                            @update:model-value="(v: number | null | undefined) => setDefaultQuotaField('multiple', v)"
                          />
                        </label>
                        <label class="qp-mini-field">
                          <span>判断</span>
                          <el-input-number
                            :model-value="defaultQuota.judge"
                            :min="0"
                            :max="20"
                            :step="1"
                            :precision="0"
                            :value-on-clear="0"
                            size="small"
                            controls-position="right"
                            @update:model-value="(v: number | null | undefined) => setDefaultQuotaField('judge', v)"
                          />
                        </label>
                        <label class="qp-mini-field">
                          <span>填空</span>
                          <el-input-number
                            :model-value="defaultQuota.blank"
                            :min="0"
                            :max="20"
                            :step="1"
                            :precision="0"
                            :value-on-clear="0"
                            size="small"
                            controls-position="right"
                            @update:model-value="(v: number | null | undefined) => setDefaultQuotaField('blank', v)"
                          />
                        </label>
                        <label class="qp-mini-field">
                          <span>简答</span>
                          <el-input-number
                            :model-value="defaultQuota.short"
                            :min="0"
                            :max="20"
                            :step="1"
                            :precision="0"
                            :value-on-clear="0"
                            size="small"
                            controls-position="right"
                            @update:model-value="(v: number | null | undefined) => setDefaultQuotaField('short', v)"
                          />
                        </label>
                        <el-button
                          size="small"
                          text
                          type="primary"
                          :disabled="!selectedQuotaRows.length"
                          @click="applyDefaultToSelected"
                        >
                          全部重置为默认
                        </el-button>
                      </template>
                    </div>
                  </div>

                  <!-- ② 知识点点选区（按节快捷勾选 + 芯片网格） -->
                  <div class="qp-tray-box">
                    <div v-for="group in chapterPointGroups" :key="group.key" class="qp-sec-group">
                      <div v-if="group.section && chapterPointGroups.length > 1" class="qp-sec-head">
                        <span class="qp-sec-name" :title="group.section">{{ group.section }}</span>
                        <span v-if="sectionSelectablePoints(group).length" class="qp-sec-meta num">
                          {{ sectionSelectedCount(group) }}/{{ sectionSelectablePoints(group).length }}
                        </span>
                        <button
                          v-if="sectionSelectablePoints(group).length"
                          type="button"
                          class="qp-sec-toggle"
                          @click="toggleSectionPoints(group)"
                        >
                          {{ isSectionAllSelected(group) ? '取消本节' : '全选本节' }}
                        </button>
                      </div>
                      <div class="qp-chips">
                        <button
                          v-for="pt in group.points"
                          :key="pt.key"
                          type="button"
                          class="qp-chip"
                          :class="{
                            on: isQuotaSelected(pt.key),
                            'is-zero': isQuotaSelected(pt.key) && pointTotal(pt.key) === 0,
                            'is-disabled': !pt.hasPages,
                          }"
                          :disabled="!pt.hasPages"
                          :title="chipTooltip(pt)"
                          @click="toggleQuotaPoint(pt)"
                        >
                          <AppIcon v-if="isQuotaSelected(pt.key)" name="check" :size="11" class="qp-chip-check" />
                          <span class="qp-chip-label" :title="chipTooltip(pt)">{{ pt.label }}</span>
                          <span v-if="pt.isKey" class="qp-chip-key" title="重点/难点">重</span>
                          <span v-if="!pt.hasPages" class="qp-chip-empty">(无页码)</span>
                          <span v-else-if="isQuotaSelected(pt.key)" class="qp-chip-quota num">· {{ pointTotal(pt.key) }}道</span>
                        </button>
                      </div>
                    </div>
                  </div>

                  <!-- ③ 已选知识点配额微调表（默认折叠，需精细调整单点题量时展开） -->
                  <div v-if="selectedQuotaRows.length > 0" class="qp-detail">
                    <button
                      type="button"
                      class="qp-detail-head qp-detail-toggle"
                      :aria-expanded="quotaDetailOpen"
                      @click="quotaDetailOpen = !quotaDetailOpen"
                    >
                      <span class="qp-detail-head-l">
                        <AppIcon :name="quotaDetailOpen ? 'chevron-down' : 'chevron-right'" :size="13" />
                        <span class="qp-detail-title">微调单个知识点题量</span>
                        <span class="qp-detail-stat num">
                          已分配 {{ activeQuotaPointCount }}/{{ selectedQuotaRows.length }} 个知识点 · {{ quotaTotal }} 道
                        </span>
                      </span>
                      <span class="qp-detail-hint">
                        {{ quotaDetailOpen ? '收起明细（点击页码可预览讲义）' : '展开逐点微调' }}
                      </span>
                    </button>
                    <div v-show="quotaDetailOpen" class="qp-rows">
                      <div v-for="row in selectedQuotaRows" :key="row.key" class="qp-row">
                        <div class="qp-row-left">
                          <span class="qp-row-title" :title="`${row.section} · ${row.label}`">{{ row.label }}</span>
                          <button
                            v-if="row.pages.length"
                            type="button"
                            class="page-link qp-page-btn num"
                            :class="{
                              active:
                                selected?.chapterId === scope &&
                                selected?.highlight === row.title &&
                                row.pages.includes(selected.page),
                            }"
                            :title="`点击在右侧预览 ${row.section} · 第 ${pageRanges(row.pages)} 页讲义`"
                            @click="previewQuotaPoint(row)"
                          >
                            <AppIcon name="file" :size="11" />
                            第 {{ pageRanges(row.pages) }} 页
                          </button>
                        </div>
                        <div class="qp-row-right">
                          <div class="qp-row-inputs">
                            <label class="qp-cell">
                              <span>单选</span>
                              <el-input-number
                                :model-value="row.single"
                                :min="0"
                                :max="20"
                                :step="1"
                                :precision="0"
                                :value-on-clear="0"
                                size="small"
                                controls-position="right"
                                @update:model-value="(v: number | null | undefined) => setPointQuota(row.key, 'single', v)"
                              />
                            </label>
                            <label class="qp-cell">
                              <span>多选</span>
                              <el-input-number
                                :model-value="row.multiple"
                                :min="0"
                                :max="20"
                                :step="1"
                                :precision="0"
                                :value-on-clear="0"
                                size="small"
                                controls-position="right"
                                @update:model-value="(v: number | null | undefined) => setPointQuota(row.key, 'multiple', v)"
                              />
                            </label>
                            <label class="qp-cell">
                              <span>判断</span>
                              <el-input-number
                                :model-value="row.judge"
                                :min="0"
                                :max="20"
                                :step="1"
                                :precision="0"
                                :value-on-clear="0"
                                size="small"
                                controls-position="right"
                                @update:model-value="(v: number | null | undefined) => setPointQuota(row.key, 'judge', v)"
                              />
                            </label>
                            <label class="qp-cell">
                              <span>填空</span>
                              <el-input-number
                                :model-value="row.blank"
                                :min="0"
                                :max="20"
                                :step="1"
                                :precision="0"
                                :value-on-clear="0"
                                size="small"
                                controls-position="right"
                                @update:model-value="(v: number | null | undefined) => setPointQuota(row.key, 'blank', v)"
                              />
                            </label>
                            <label class="qp-cell">
                              <span>简答</span>
                              <el-input-number
                                :model-value="row.short"
                                :min="0"
                                :max="20"
                                :step="1"
                                :precision="0"
                                :value-on-clear="0"
                                size="small"
                                controls-position="right"
                                @update:model-value="(v: number | null | undefined) => setPointQuota(row.key, 'short', v)"
                              />
                            </label>
                          </div>
                          <div class="qp-row-tail">
                            <span class="qp-subtotal num" :class="{ zero: row.total === 0 }">{{ row.total }} 道</span>
                            <button
                              type="button"
                              class="qp-remove"
                              :title="`移除「${row.label}」`"
                              :aria-label="`移除 ${row.label}`"
                              @click="removeQuotaPoint(row.key)"
                            >
                              ×
                            </button>
                          </div>
                        </div>
                      </div>
                    </div>
                  </div>
                </div>

                <!-- 命题风格、目标难度与教师自定义要求（放在提交按钮上方，符合自上而下配置习惯） -->
                <div class="gen-style-box">
                  <div class="gen-style-head">
                    <span class="gen-style-title">难易度</span>
                    <div class="gen-style-presets" role="radiogroup" aria-label="目标难易度">
                      <button
                        v-for="opt in DIFFICULTY_OPTIONS"
                        :key="opt.value || 'auto'"
                        type="button"
                        class="gen-style-pill"
                        :class="{ on: genDifficulty === opt.value }"
                        @click="genDifficulty = opt.value"
                      >
                        {{ opt.label }}
                      </button>
                    </div>
                  </div>
                  <div class="gen-style-head">
                    <span class="gen-style-title">命题风格与要求</span>
                    <div class="gen-style-presets" role="radiogroup" aria-label="命题风格">
                      <button
                        v-for="opt in EXERCISE_STYLE_OPTIONS"
                        :key="opt.value"
                        type="button"
                        class="gen-style-pill"
                        :class="{ on: stylePreset === opt.value }"
                        :title="opt.desc"
                        @click="selectStylePreset(opt.value)"
                      >
                        {{ opt.label }}
                      </button>
                    </div>
                    <div class="gen-style-tail">
                      <el-button
                        v-if="styleModifiedFromDefault"
                        size="small"
                        text
                        type="primary"
                        :loading="savingDefaultStyle"
                        @click="saveStyleAsDefault"
                      >
                        设为默认
                      </el-button>
                      <el-button
                        v-if="customPrompt.trim() || promptMentions.length"
                        size="small"
                        text
                        @click="customPrompt = ''; clearPromptMentions()"
                      >
                        清空
                      </el-button>
                    </div>
                  </div>
                  <MentionComposer
                    v-model="customPrompt"
                    inline
                    :max-length="1500"
                    :mentions="promptMentions"
                    :catalog="assistant.catalog"
                    :catalog-loading="assistant.catalogLoading"
                    placeholder="点击上方风格预设会自动同步到这里，也可输入 @ 引用课件页、知识点或已有习题，写下你的具体命题要求…"
                    @add-mention="addPromptMention"
                    @remove-mention="removePromptMention"
                    @clear-mentions="clearPromptMentions"
                  />
                </div>

                <!-- 展开态下的实时出题进度条（紧贴提交按钮上方，视线零跳转） -->
                <div v-if="generating && genProgress.active && genProgress.chapterId === scope" class="gen-prog-strip gen-prog-strip--in">
                  <div class="gen-prog-head">
                    <span class="gen-prog-stage">
                      <AppIcon name="loader" :size="12" class="spin" />
                      <span>{{ genProgress.stage || '正在出题…' }}</span>
                    </span>
                    <span class="gen-prog-meta num">
                      <template v-if="genProgress.done > 0">已出 {{ genProgress.done }}/{{ genProgress.total }} 题 · </template>
                      {{ genProgress.percent }}% · 已用 {{ genProgress.elapsedSec }}s
                    </span>
                  </div>
                  <el-progress :percentage="genProgress.percent" :stroke-width="4" :show-text="false" />
                </div>

                <div class="qp-submit-bar">
                  <div class="qp-submit-info">
                    <span class="qp-submit-stat num">
                      已选 <b>{{ selectedQuotaRows.length }}</b> 个知识点 · 合计 <b>{{ quotaTotal }}</b> 道题（{{ formatTypeBrief(quotaSums) }}）
                    </span>
                    <span v-if="quotaTotal > 120" class="qp-over-limit">单次最多 120 道，请分批生成</span>
                  </div>
                  <el-button
                    type="primary"
                    size="small"
                    class="gen-submit"
                    :loading="generating"
                    :disabled="quotaTotal <= 0 || quotaTotal > 120 || !providers.hasOwnKey"
                    :title="!providers.hasOwnKey ? '请先到「设置 → 模型服务」填写文本模型 API Key' : undefined"
                    @click="generateByQuotas"
                  >
                    <AppIcon v-if="!generating" name="wand" :size="13" />
                    {{ generating ? `出题中 ${genProgress.percent}%` : `生成 ${quotaTotal} 道习题` }}<em v-if="!generating" class="paid">计费</em>
                  </el-button>
                </div>
              </div>
            </Transition>
          </section>

          <div v-if="!shown.length" class="none-wrap">
            <p class="none muted">{{ items.length ? '无符合条件的习题' : '暂无习题' }}</p>
            <el-button v-if="items.length && isFiltered" size="small" @click="clearAllFilters">清除筛选</el-button>
          </div>

          <article
            v-for="(q, i) in shown"
            :key="`${q.chapterId}/${q.id}`"
            :data-qid="`${q.chapterId}/${q.id}`"
            class="q"
            :class="{
              on: !batchMode && selected?.qid === q.id && selected?.chapterId === q.chapterId,
              'batch-mode': batchMode,
              'batch-picked': batchMode && pickedKeys.includes(itemKey(q)),
              reviewed: q.reviewed,
              unreviewed: !q.reviewed,
            }"
            @click="onQuestionClick(q)"
          >
            <header class="q-head">
              <input
                v-if="batchMode"
                type="checkbox"
                class="q-batch-check"
                :checked="pickedKeys.includes(itemKey(q))"
                @click.stop="togglePickQuestion(q)"
              />
              <span class="q-idx num">{{ String(i + 1).padStart(2, '0') }}</span>
              <span class="q-meta-inline">
                <span>{{ TYPE_LABEL[q.type] }}</span>
                <template v-if="q.difficulty">
                  <span class="q-dot">·</span>
                  <span :class="q.difficulty === '难' ? 'q-diff-hard' : ''">{{ q.difficulty }}</span>
                </template>
                <template v-if="!single">
                  <span class="q-dot">·</span>
                  <span>{{ shortCourseName(q.chapterId) }}</span>
                </template>
                <template v-if="q.page">
                  <span class="q-dot">·</span>
                  <button type="button" class="page-link num" @click.stop="selectQuestion(q)">第 {{ q.page }} 页</button>
                </template>
              </span>
              <span v-if="!q.reviewed" class="chip chip--warn">未审核</span>
              <span v-else class="q-reviewed-lbl">已审核</span>
              <span v-if="isRecentNew(q)" class="chip chip--accent">新生成</span>
              <span class="spacer" />
              <div class="q-ops">
                <el-button
                  size="small"
                  text
                  :type="q.reviewed ? undefined : 'primary'"
                  title="快捷键 R 切换审核状态；J / K 切换上一题、下一题"
                  @click.stop="patch(q, { reviewed: !q.reviewed })"
                >
                  {{ q.reviewed ? '取消审核' : '标为已审核' }}
                </el-button>
                <el-button size="small" text @click.stop="edit(q)">编辑</el-button>
                <el-button size="small" text class="q-del-btn" @click.stop="remove(q)">删除</el-button>
              </div>
            </header>
            <p class="stem">{{ q.question }}</p>
            <div v-if="q.type === 'blank'" class="ans-box">
              <span class="ans-tag">参考答案</span>
              <div class="ans-blanks">
                <span v-for="(ans, ai) in answerBlanks(q)" :key="ai" class="ans-blank-chip">
                  <em class="num">{{ ai + 1 }}</em>
                  <span>{{ ans }}</span>
                </span>
              </div>
            </div>
            <div v-else-if="q.type === 'short'" class="ans-box ans-box--short">
              <span class="ans-tag">参考答案</span>
              <div class="ans-text">{{ answerShort(q) }}</div>
            </div>
            <ul v-else class="opts" :class="{ 'opts--stack': shouldStackOptions(q, previewOpen) }">
              <li v-for="(text, key) in q.options" :key="key" :class="{ right: isCorrect(q, String(key)) }">
                <b class="opt-key">{{ String(key).toUpperCase() }}</b>
                <span class="opt-text">{{ text }}</span>
                <AppIcon v-if="isCorrect(q, String(key))" name="check" :size="13" class="opt-check" />
              </li>
            </ul>
            <div v-if="q.explanation" class="exp">
              <span class="exp-tag">解析</span>
              <span class="exp-body">{{ q.explanation }}</span>
            </div>
            <div v-if="q.graph_points?.length" class="points">
              <span
                v-for="p in q.graph_points"
                :key="p.title"
                class="point-pill"
                :class="{
                  on: selected?.qid === q.id && selected?.highlight === p.title,
                  filtered: pointFilter.includes(p.title),
                }"
              >
                <button
                  type="button"
                  class="point-main"
                  :title="p.pages.length ? `点击在右侧定位「${p.title}」（第 ${pageRanges(p.pages)} 页）` : `点击在右侧定位「${p.title}」`"
                  @click.stop="selectGraphPoint(q, p)"
                >
                  <AppIcon name="network" :size="11" />
                  <span>{{ p.title }}</span>
                </button>
                <button
                  type="button"
                  class="point-filter-btn"
                  :title="pointFilter.length === 1 && pointFilter[0] === p.title ? '取消只看此知识点' : `只看「${p.title}」的题目`"
                  :aria-label="`只看 ${p.title} 的题目`"
                  @click.stop="filterOnlyPoint(p.title)"
                >
                  <AppIcon name="funnel" :size="10" />
                </button>
              </span>
            </div>
            <div v-else-if="q.knowledge_points.length" class="points">
              <span
                v-for="p in q.knowledge_points"
                :key="p"
                class="point-pill"
                :class="{
                  on: selected?.qid === q.id && selected?.highlight === p,
                  filtered: pointFilter.includes(p),
                }"
              >
                <button
                  type="button"
                  class="point-main"
                  :title="`点击在右侧定位「${p}」`"
                  @click.stop="selectPoint(q, p)"
                >
                  <AppIcon name="network" :size="11" />
                  <span>{{ p }}</span>
                </button>
                <button
                  type="button"
                  class="point-filter-btn"
                  :title="pointFilter.length === 1 && pointFilter[0] === p ? '取消只看此知识点' : `只看「${p}」的题目`"
                  :aria-label="`只看 ${p} 的题目`"
                  @click.stop="filterOnlyPoint(p)"
                >
                  <AppIcon name="funnel" :size="10" />
                </button>
              </span>
            </div>
          </article>
        </template>
      </div>
    </div>

    <button
      v-if="!previewOpen && (items.length > 0 || Boolean(selected))"
      type="button"
      class="preview-edge-tab"
      title="点击展开右侧课件与讲义预览"
      @click="setPreviewOpen(true, true)"
    >
      <AppIcon name="chevron-left" :size="13" />
      <AppIcon name="presentation" :size="13" />
      <span>课件预览</span>
    </button>

    <aside v-if="previewOpen && (items.length > 0 || Boolean(selected))" class="ex-side">
      <div v-if="selected" class="side-frame">
        <PagePreview
          :chapter-id="selected.chapterId"
          :page="selected.page"
          :pages="pagesOf(selected.chapterId)"
          :highlight="selected.highlight"
          closable
          @update:page="setPreviewPage"
          @close="setPreviewOpen(false, true)"
        />
      </div>
      <div v-else class="side-empty">
        <button type="button" class="side-empty-close" title="隐藏课件预览" aria-label="隐藏课件预览" @click="setPreviewOpen(false, true)">
          <AppIcon name="x" :size="14" />
        </button>
        <EmptyState icon="file" title="暂无习题" hint="生成或选择左侧习题后，在此并排预览讲义页码" />
      </div>
    </aside>

    <el-dialog
      :model-value="!!editing"
      title="编辑习题"
      width="min(700px, 92vw)"
      append-to-body
      @update:model-value="(open: boolean) => { if (!open) editing = null }"
    >
      <div v-if="editing" class="ai-edit-bar">
        <AppIcon name="sparkles" :size="14" class="ai-edit-ico" />
        <el-input
          v-model="aiEditInstruction"
          size="small"
          clearable
          maxlength="600"
          :disabled="aiEditing"
          placeholder="输入 AI 修改要求，如：提高难度、换个实际场景、干扰项更有迷惑性…"
          @keydown.enter.prevent="runAiEditQuestion"
        />
        <el-button
          size="small"
          type="primary"
          plain
          :loading="aiEditing"
          :disabled="!aiEditInstruction.trim()"
          @click="runAiEditQuestion"
        >
          AI 修改
        </el-button>
      </div>
      <el-form v-if="editing" label-width="72px" class="edit">
        <el-form-item label="题干">
          <el-input v-model="draft.question" type="textarea" :autosize="{ minRows: 2, maxRows: 5 }" />
        </el-form-item>
        <template v-if="editing.type === 'single' || editing.type === 'multiple'">
          <el-form-item v-for="key in ['a', 'b', 'c', 'd']" :key="key" :label="`选项 ${key.toUpperCase()}`">
            <el-input
              v-model="draft.options[key]"
              type="textarea"
              :autosize="{ minRows: 1, maxRows: 5 }"
              resize="vertical"
            />
          </el-form-item>
        </template>
        <el-form-item :label="editing.type === 'short' ? '参考答案' : '正确答案'">
          <el-checkbox-group v-if="editing.type === 'multiple'" v-model="draft.multiple">
            <el-checkbox v-for="key in ['a', 'b', 'c', 'd']" :key="key" :value="key">{{ key.toUpperCase() }}</el-checkbox>
          </el-checkbox-group>
          <el-input
            v-else-if="editing.type === 'blank'"
            v-model="draft.blankText"
            type="textarea"
            :autosize="{ minRows: 2, maxRows: 4 }"
            placeholder="多个空按顺序用中文分号「；」或换行分隔"
          />
          <el-input
            v-else-if="editing.type === 'short'"
            v-model="draft.shortText"
            type="textarea"
            :autosize="{ minRows: 3, maxRows: 8 }"
            placeholder="输入参考答案与评分要点"
          />
          <el-radio-group v-else v-model="draft.single">
            <el-radio v-for="(text, key) in editing.type === 'judge' ? editing.options : draft.options" :key="key" :value="String(key)">
              {{ editing.type === 'judge' ? text : String(key).toUpperCase() }}
            </el-radio>
          </el-radio-group>
        </el-form-item>
        <el-form-item label="难易度">
          <el-radio-group v-model="draft.difficulty">
            <el-radio value="易">易</el-radio>
            <el-radio value="中">中</el-radio>
            <el-radio value="难">难</el-radio>
          </el-radio-group>
        </el-form-item>
        <el-form-item label="解析">
          <el-input v-model="draft.explanation" type="textarea" :autosize="{ minRows: 2, maxRows: 6 }" />
        </el-form-item>
        <el-form-item label="知识点">
          <el-select
            v-if="editCatalog.length"
            v-model="draft.pointList"
            multiple
            :multiple-limit="3"
            filterable
            placeholder="最多 3 个"
            style="width: 100%"
          >
            <el-option-group v-for="g in editCatalog" :key="g.section" :label="g.section">
              <el-option v-for="t in g.titles" :key="`${g.section}/${t}`" :label="t" :value="t" />
            </el-option-group>
          </el-select>
          <el-input v-else v-model="draft.points" placeholder="以顿号分隔" />
        </el-form-item>
        <el-form-item label="讲义页码">
          <el-input-number v-model="draft.page" :value-on-clear="0" :min="0" :max="editLastPage" size="small" controls-position="right" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="editing = null">取消</el-button>
        <el-button type="primary" :loading="saving" @click="saveEdit">保存</el-button>
      </template>
    </el-dialog>

    <el-dialog
      v-model="batchAiOpen"
      title="批量 AI 编辑习题"
      width="min(560px, 92vw)"
      append-to-body
      :close-on-click-modal="!batchAiEditing"
    >
      <div class="batch-ai-body">
        <p class="batch-ai-tip">
          已选 <b class="num">{{ pickedKeys.length }}</b> 道习题（最多 30 道）。AI 将保持每道题的原有题型不变，并结合对应课件讲稿逐题改写保存。
        </p>
        <div class="batch-ai-presets">
          <button
            v-for="preset in BATCH_AI_PRESETS"
            :key="preset"
            type="button"
            class="batch-ai-chip"
            :class="{ on: batchAiInstruction.trim() === preset }"
            :disabled="batchAiEditing"
            @click="batchAiInstruction = preset"
          >
            {{ preset }}
          </button>
        </div>
        <el-input
          v-model="batchAiInstruction"
          type="textarea"
          :autosize="{ minRows: 3, maxRows: 6 }"
          maxlength="600"
          show-word-limit
          :disabled="batchAiEditing"
          placeholder="输入统一的 AI 修改要求，例如：提高难度、把题干改为机器学习工程场景、补充更详细的解析…"
        />
      </div>
      <template #footer>
        <el-button :disabled="batchAiEditing" @click="batchAiOpen = false">取消</el-button>
        <el-button
          type="primary"
          :loading="batchAiEditing"
          :disabled="!batchAiInstruction.trim() || !pickedKeys.length"
          @click="runBatchAiEdit"
        >
          {{ batchAiEditing ? `正在修改 ${pickedKeys.length} 道题…` : `开始批量修改（${pickedKeys.length} 道）` }}
        </el-button>
      </template>
    </el-dialog>

    <el-dialog
      v-model="presetEditorOpen"
      title="自定义题量预设"
      width="min(680px, 94vw)"
      append-to-body
    >
      <div class="preset-ed">
        <p class="preset-ed-tip">修改后会自动保存在本机，下次打开「按总题量分配」直接复用（每套预设合计 1～120 题）。</p>
        <div class="preset-ed-rows">
          <div v-for="(item, idx) in presetDrafts" :key="item.id" class="preset-ed-row">
            <el-input
              v-model="item.name"
              size="small"
              maxlength="12"
              placeholder="预设名"
              class="preset-ed-name"
            />
            <div class="preset-ed-nums">
              <label class="qp-cell">
                <span>单选</span>
                <el-input-number
                  :model-value="item.counts.single"
                  :min="0"
                  :max="60"
                  :step="1"
                  :precision="0"
                  :value-on-clear="0"
                  size="small"
                  controls-position="right"
                  @update:model-value="(v: number | null | undefined) => { item.counts.single = clampQuota(v, 60) }"
                />
              </label>
              <label class="qp-cell">
                <span>多选</span>
                <el-input-number
                  :model-value="item.counts.multiple"
                  :min="0"
                  :max="60"
                  :step="1"
                  :precision="0"
                  :value-on-clear="0"
                  size="small"
                  controls-position="right"
                  @update:model-value="(v: number | null | undefined) => { item.counts.multiple = clampQuota(v, 60) }"
                />
              </label>
              <label class="qp-cell">
                <span>判断</span>
                <el-input-number
                  :model-value="item.counts.judge"
                  :min="0"
                  :max="60"
                  :step="1"
                  :precision="0"
                  :value-on-clear="0"
                  size="small"
                  controls-position="right"
                  @update:model-value="(v: number | null | undefined) => { item.counts.judge = clampQuota(v, 60) }"
                />
              </label>
              <label class="qp-cell">
                <span>填空</span>
                <el-input-number
                  :model-value="item.counts.blank"
                  :min="0"
                  :max="60"
                  :step="1"
                  :precision="0"
                  :value-on-clear="0"
                  size="small"
                  controls-position="right"
                  @update:model-value="(v: number | null | undefined) => { item.counts.blank = clampQuota(v, 60) }"
                />
              </label>
              <label class="qp-cell">
                <span>简答</span>
                <el-input-number
                  :model-value="item.counts.short"
                  :min="0"
                  :max="60"
                  :step="1"
                  :precision="0"
                  :value-on-clear="0"
                  size="small"
                  controls-position="right"
                  @update:model-value="(v: number | null | undefined) => { item.counts.short = clampQuota(v, 60) }"
                />
              </label>
            </div>
            <span
              class="preset-ed-tot num"
              :class="{ invalid: presetCountsTotal(item.counts) <= 0 || presetCountsTotal(item.counts) > 120 }"
            >
              {{ presetCountsTotal(item.counts) }} 题
            </span>
            <button
              type="button"
              class="qp-remove"
              :disabled="presetDrafts.length <= 1"
              title="删除该预设"
              @click="removePresetDraft(idx)"
            >
              ×
            </button>
          </div>
        </div>
        <div class="preset-ed-add">
          <el-button size="small" :disabled="presetDrafts.length >= 10" @click="addPresetDraft">
            + 新增预设
          </el-button>
          <el-button size="small" text @click="resetPresetDrafts">恢复默认</el-button>
        </div>
      </div>
      <template #footer>
        <el-button @click="presetEditorOpen = false">取消</el-button>
        <el-button type="primary" @click="savePresetDrafts">保存预设</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
.ex {
  position: relative;
  display: grid;
  grid-template-columns: minmax(0, 1fr) clamp(320px, 34%, 420px);
  gap: 0;
  height: 100%;
  min-height: 0;
  padding: 0;
}

.ex.no-preview {
  grid-template-columns: minmax(0, 1fr);
}

.preview-toggle-btn {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  height: 26px;
  padding: 0 11px;
  border-radius: var(--r-pill);
  font-size: 12px;
  font-weight: 600;
  line-height: 1;
  cursor: pointer;
  white-space: nowrap;
  transition: transform var(--dur-fast), box-shadow var(--dur-fast), background-color var(--dur-fast), border-color var(--dur-fast);
}

.preview-toggle-btn.is-closed {
  border: 1.5px solid var(--accent);
  background: var(--accent);
  color: #fff;
  box-shadow: 0 2px 8px color-mix(in srgb, var(--accent) 32%, transparent);
}

.preview-toggle-btn.is-closed:hover {
  filter: brightness(1.07);
  box-shadow: 0 3px 10px color-mix(in srgb, var(--accent) 42%, transparent);
}

.preview-toggle-btn.is-open {
  border: 1.5px solid color-mix(in srgb, var(--accent) 65%, var(--border));
  background: var(--accent-soft);
  color: var(--accent);
}

.preview-toggle-btn.is-open:hover {
  border-color: var(--accent);
  background: color-mix(in srgb, var(--accent) 18%, var(--bg-surface));
}

.pt-dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--accent);
  flex: 0 0 auto;
}

.preview-edge-tab {
  position: absolute;
  top: 50%;
  right: 0;
  transform: translateY(-50%);
  z-index: 8;
  display: inline-flex;
  flex-direction: column;
  align-items: center;
  gap: 5px;
  padding: 10px 6px;
  border: 1.5px solid color-mix(in srgb, var(--accent) 60%, var(--border));
  border-right: 0;
  border-radius: 10px 0 0 10px;
  background: var(--bg-surface);
  color: var(--accent);
  font-size: 11.5px;
  font-weight: 600;
  box-shadow: -2px 2px 10px rgba(15, 23, 42, 0.08);
  cursor: pointer;
  transition: background-color var(--dur-fast), color var(--dur-fast), padding-right var(--dur-fast);
}

.preview-edge-tab span {
  writing-mode: vertical-rl;
  letter-spacing: 0.1em;
}

.preview-edge-tab:hover {
  background: var(--accent);
  color: #fff;
  border-color: var(--accent);
  padding-right: 9px;
}

.ex-list {
  display: flex;
  flex-direction: column;
  min-width: 0;
  min-height: 0;
  border-right: 1px solid var(--border);
}

.ex.no-preview .ex-list {
  border-right: 0;
}

.toolbar {
  flex: 0 0 auto;
  min-height: 44px;
  display: flex;
  flex-wrap: nowrap;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 6px 16px;
  margin-bottom: 0;
  border: 0;
  border-bottom: 1px solid var(--border);
  border-radius: 0;
  background: var(--bg-app);
  box-shadow: none;
}

.toolbar-left {
  flex: 1 1 auto;
  display: flex;
  flex-wrap: nowrap;
  align-items: center;
  gap: 5px;
  min-width: 0;
}

.scope-select {
  flex: 0 1 192px;
  width: 192px;
  min-width: 112px;
  max-width: 100%;
}

.type-select,
.diff-select {
  flex: 0 0 82px;
  width: 82px;
}

@media (max-width: 1220px) {
  .toolbar,
  .toolbar-left {
    flex-wrap: wrap;
  }
}

.point-select {
  flex: 0 1 210px;
  min-width: 156px;
  max-width: 100%;
}

.point-select-icon {
  color: var(--text-3);
}

:global(.kp-opt) {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  width: 100%;
  min-width: 0;
}

:global(.kp-opt-title) {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

:global(.kp-opt-count) {
  flex: 0 0 auto;
  padding: 0 6px;
  border-radius: var(--r-pill);
  background: var(--bg-subtle);
  color: var(--text-2);
  font-size: 11px;
  font-weight: 600;
  line-height: 17px;
}

:global(.kp-opt-count.zero) {
  background: transparent;
  color: var(--text-3);
  font-weight: 400;
}

.kp-filter-bar {
  flex: 0 0 auto;
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 5px 16px;
  margin-bottom: 0;
  border: 0;
  border-bottom: 1px solid var(--border);
  border-radius: 0;
  background: var(--bg-app);
  box-shadow: none;
}

.kp-bar-head {
  flex: 0 0 auto;
  display: inline-flex;
  align-items: center;
  gap: 4px;
  color: var(--text-3);
  font-size: var(--fs-xs);
  font-weight: 500;
  line-height: 18px;
  white-space: nowrap;
}

.kp-bar-chips {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-wrap: nowrap;
  align-items: center;
  gap: 4px;
  overflow-x: auto;
  scrollbar-width: none;
}

.kp-bar-chips::-webkit-scrollbar {
  display: none;
}

.kp-bar-chips.expanded {
  flex-wrap: wrap;
  max-height: 120px;
  overflow-y: auto;
  padding-right: 4px;
  mask-image: none;
  -webkit-mask-image: none;
}

.kp-stat-tail {
  flex: 0 0 auto;
  margin-left: auto;
  padding-left: 8px;
  border-left: 1px solid var(--border);
  height: 18px;
}

.kp-pill {
  flex: 0 0 auto;
  display: inline-flex;
  align-items: center;
  gap: 5px;
  max-width: 220px;
  padding: 2px 8px;
  border: 1px solid transparent;
  border-radius: var(--r-chip);
  background: transparent;
  color: var(--text-2);
  font-size: var(--fs-xs);
  font-weight: 500;
  line-height: 18px;
  white-space: nowrap;
  cursor: pointer;
  transition: border-color var(--dur-fast), background-color var(--dur-fast), color var(--dur-fast);
}

.kp-pill:hover {
  border-color: var(--border);
  background: var(--bg-elevated);
  color: var(--text-1);
}

.kp-pill.on {
  border-color: color-mix(in srgb, var(--accent) 30%, transparent);
  background: var(--accent-weak);
  color: var(--accent);
  font-weight: 600;
}

.kp-pill-txt {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.kp-pill em {
  flex: 0 0 auto;
  padding: 0 5px;
  border-radius: var(--r-pill);
  background: color-mix(in srgb, var(--border) 60%, transparent);
  color: var(--text-3);
  font-size: 11px;
  font-style: normal;
  font-weight: 600;
  line-height: 15px;
}

.kp-pill.on em {
  background: color-mix(in srgb, var(--accent) 18%, transparent);
  color: var(--accent);
}

.kp-pill--more {
  border-color: var(--border);
  background: transparent;
  color: var(--text-2);
}

.kp-bar-clear {
  flex: 0 0 auto;
  display: inline-flex;
  align-items: center;
  gap: 3px;
  padding: 2px 8px;
  border: 1px solid transparent;
  border-radius: var(--r-pill);
  background: transparent;
  color: var(--text-3);
  font-size: var(--fs-xs);
  line-height: 18px;
  cursor: pointer;
  white-space: nowrap;
  transition: color var(--dur-fast), background-color var(--dur-fast), border-color var(--dur-fast);
}

.kp-bar-clear:hover {
  border-color: var(--border);
  background: var(--bg-app);
  color: var(--text-1);
}

.from-exams-bar {
  flex: 0 0 auto;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 8px 12px;
  padding: 7px 12px;
  margin-bottom: var(--sp-3);
  border: 1px solid color-mix(in srgb, var(--accent) 28%, var(--border));
  border-radius: var(--r-card);
  background: color-mix(in srgb, var(--accent-weak) 55%, var(--bg-surface));
  font-size: var(--fs-sm);
  color: var(--text-1);
}

.from-exams-main {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  min-width: 0;
}

.from-exams-ico {
  flex: 0 0 auto;
  color: var(--accent);
}

.from-exams-ops {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}

.from-exams-close {
  width: 24px;
  height: 24px;
  display: grid;
  place-items: center;
  padding: 0;
  border: 0;
  border-radius: var(--r-btn);
  background: transparent;
  color: var(--text-3);
  cursor: pointer;
}

.from-exams-close:hover {
  background: var(--bg-subtle);
  color: var(--text-1);
}

.export-tip-wrap {
  display: inline-flex;
}

.seg {
  display: inline-flex;
  align-items: center;
  height: var(--h-ctl-sm);
  box-sizing: border-box;
  padding: 2px;
  border: 1px solid var(--border);
  border-radius: var(--r-btn);
  background: var(--bg-elevated);
}

.seg button {
  display: inline-flex;
  align-items: center;
  height: 100%;
  padding: 0 8px;
  border: 0;
  border-radius: var(--r-chip);
  background: transparent;
  color: var(--text-2);
  font-size: var(--fs-sm);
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
  box-shadow: inset 0 0 0 1px var(--border-strong), 0 1px 2px rgba(24, 26, 24, 0.06);
}

:global(.dark) .seg button.on {
  background: #28303a;
  color: #f4f6f8;
  box-shadow: inset 0 0 0 1px rgba(255, 255, 255, 0.16);
}

.toolbar-stat {
  display: inline-flex;
  align-items: center;
  height: var(--h-ctl-sm);
  box-sizing: border-box;
  gap: 4px;
  padding: 0 4px;
  border: 0;
  background: transparent;
  color: var(--text-3);
  font-size: var(--fs-xs);
  font-weight: 500;
  line-height: 1;
  white-space: nowrap;
}

.stat-icon {
  color: var(--text-3);
}

.stat-icon.ok {
  color: var(--ok);
}

.toolbar-ops {
  flex: 0 0 auto;
  display: inline-flex;
  flex-wrap: nowrap;
  align-items: center;
  gap: 5px;
  max-width: 100%;
  margin-left: auto;
}

.toolbar-ops .el-button + .el-button {
  margin-left: 0;
}

.batch-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 6px 14px;
  border-bottom: 1px solid var(--border);
  background: var(--bg-elevated);
}

.batch-left {
  display: inline-flex;
  align-items: center;
  gap: 10px;
}

.batch-info {
  font-size: var(--fs-sm);
  color: var(--text-2);
}

.batch-ops {
  display: inline-flex;
  align-items: center;
  gap: 8px;
}

.q-batch-check {
  width: 15px;
  height: 15px;
  cursor: pointer;
  accent-color: var(--accent);
}

.export-actions {
  display: inline-flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  max-width: 100%;
}

.drop-caret {
  margin-left: 4px;
}

:global(.el-dropdown-menu__item.export-drop-item) {
  padding: 0;
}

:global(.el-dropdown-menu__item.export-drop-item .drop-link) {
  display: block;
  width: 100%;
  padding: 6px 14px;
  color: inherit;
  text-decoration: none;
  white-space: nowrap;
}

.scroll {
  flex: 1;
  min-height: 0;
  overflow: auto;
  scrollbar-gutter: stable;
  display: flex;
  flex-direction: column;
  gap: 0;
  padding-right: 0;
}

.ex-side {
  min-width: 0;
  min-height: 0;
}

.side-frame {
  height: 100%;
  min-height: 0;
  border-radius: 0;
  box-shadow: none;
}

.side-empty {
  position: relative;
  height: 100%;
  border: 0;
  border-radius: 0;
  background: var(--bg-elevated);
  color: var(--text-3);
}

.side-empty-close {
  position: absolute;
  top: 8px;
  right: 8px;
  width: 26px;
  height: 26px;
  display: grid;
  place-items: center;
  border: 0;
  border-radius: var(--r-sm);
  background: transparent;
  color: var(--text-3);
  cursor: pointer;
}

.side-empty-close:hover {
  background: var(--bg-hover);
  color: var(--text-1);
}

.muted {
  color: var(--text-3);
  font-size: var(--fs-sm);
}

/* ------------------------------------------------------------ 折叠式 Studio 生成条 */

.gen-studio {
  flex: 0 0 auto;
  border: 0;
  border-bottom: 1px solid var(--border);
  border-radius: 0;
  background: var(--bg-elevated);
  box-shadow: none;
}

.gen-studio.open {
  border-bottom-color: var(--border-strong);
  box-shadow: none;
}

.gen-bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px 10px;
  padding: 6px 16px;
}

.gen-bar-main {
  flex: 1 1 240px;
  min-width: 0;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px 10px;
}

.gen-title-wrap {
  flex: 0 0 auto;
  display: inline-flex;
  align-items: center;
  gap: 7px;
}

.gen-icon {
  width: 24px;
  height: 24px;
  display: grid;
  place-items: center;
  border-radius: var(--r-chip);
  background: var(--accent-weak);
  color: var(--accent);
}

.gen-title {
  color: var(--text-1);
  font-size: var(--fs-md);
  font-weight: 700;
  white-space: nowrap;
}

.gen-summary {
  display: inline-flex;
  align-items: center;
  min-width: 0;
  max-width: 100%;
  padding: 0;
  border: 0;
  background: transparent;
  color: var(--text-3);
  font-size: var(--fs-xs);
  font-weight: 400;
  line-height: 18px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.gen-key-pill {
  flex: 0 0 auto;
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 2px 8px;
  border: 1px solid color-mix(in srgb, var(--warn) 34%, transparent);
  border-radius: var(--r-pill);
  background: var(--warn-weak);
  color: var(--warn);
  font-size: var(--fs-xs);
  font-weight: 600;
  line-height: 18px;
  white-space: nowrap;
  cursor: pointer;
  transition: border-color var(--dur-fast), filter var(--dur-fast);
}

.gen-key-pill:hover {
  border-color: var(--warn);
}

.gen-bar-actions {
  flex: 0 0 auto;
  display: inline-flex;
  align-items: center;
  gap: 6px;
  margin-left: auto;
}

.gen-toggle {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  height: var(--h-ctl-sm);
  padding: 0 11px;
  border: 1px solid var(--btn-border);
  border-radius: var(--r-btn);
  background: var(--btn-bg);
  color: var(--text-1);
  font-size: var(--fs-xs);
  font-weight: 500;
  white-space: nowrap;
  cursor: pointer;
  transition: border-color var(--dur-fast), background-color var(--dur-fast), color var(--dur-fast);
}

.gen-toggle:hover {
  border-color: var(--btn-hover-border);
  background: var(--btn-hover-bg);
  color: var(--text-1);
}

.gen-toggle.on {
  border-color: color-mix(in srgb, var(--accent) 42%, transparent);
  background: var(--accent-weak);
  color: var(--accent);
}

.gen-caret {
  transition: transform var(--dur) var(--ease);
}

.gen-caret.open {
  transform: rotate(180deg);
}

.gen-drawer {
  padding: 14px 24px 16px;
  border-top: 1px solid var(--border);
  background: var(--bg-elevated);
  border-radius: 0;
}

.gen-style-box {
  margin-top: 12px;
  padding-top: 10px;
  border-top: 1px dashed var(--border);
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.gen-style-head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px 10px;
}

.gen-style-title {
  font-size: var(--fs-sm);
  font-weight: 600;
  color: var(--text-1);
}

.gen-style-presets {
  display: inline-flex;
  flex-wrap: wrap;
  gap: 5px;
}

.gen-style-pill {
  padding: 3px 11px;
  border: 1px solid var(--btn-border);
  border-radius: var(--r-pill);
  background: var(--btn-bg);
  color: var(--text-2);
  font-size: var(--fs-xs);
  cursor: pointer;
  transition: border-color var(--dur-fast), color var(--dur-fast), background-color var(--dur-fast);
}

.gen-style-pill:hover {
  border-color: var(--accent);
  color: var(--text-1);
}

.gen-style-pill.on {
  border-color: var(--accent);
  background: var(--accent-soft);
  color: var(--accent);
  font-weight: 600;
}

.gen-style-tail {
  margin-left: auto;
  display: inline-flex;
  align-items: center;
  gap: 4px;
}

.gen-style-desc {
  margin: 0;
  font-size: var(--fs-xs);
}

.gen-style-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 5px;
}

.gen-prompt-chip {
  padding: 3px 10px;
  border: 1px solid var(--border);
  border-radius: var(--r-pill);
  background: var(--bg-surface);
  color: var(--text-2);
  font-size: var(--fs-xs);
  cursor: pointer;
  transition: border-color var(--dur-fast), color var(--dur-fast), background-color var(--dur-fast);
}

.gen-prompt-chip:hover {
  border-color: var(--accent);
  color: var(--accent);
  background: var(--accent-soft);
}

.gen-slide-enter-active,
.gen-slide-leave-active {
  transition: opacity var(--dur) var(--ease), transform var(--dur) var(--ease);
}

.gen-slide-enter-from,
.gen-slide-leave-to {
  opacity: 0;
  transform: translateY(-4px);
}

.setup-nudge {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: var(--sp-3);
  padding: 8px 12px;
  border: 1px solid color-mix(in srgb, var(--warn) 32%, transparent);
  border-radius: var(--r-btn);
  background: var(--warn-weak);
  color: var(--text-1);
  font-size: var(--fs-sm);
}

.nudge-icon {
  flex: 0 0 auto;
  color: var(--warn);
}

.setup-nudge span {
  flex: 1;
  min-width: 0;
}

.gen {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-2) var(--sp-3);
}

.gen-fields {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px 14px;
  min-width: 0;
}

.gen-field {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  color: var(--text-2);
  font-size: var(--fs-sm);
  font-weight: 500;
  white-space: nowrap;
}

.gen-range {
  flex-wrap: wrap;
}

.gen :deep(.el-input-number) {
  width: 82px;
}

.gen-submit {
  flex: 0 0 auto;
}

.gen-mode-seg {
  max-width: 100%;
  flex-wrap: wrap;
}

.gen-mode-seg button {
  display: inline-flex;
  align-items: center;
  gap: 5px;
}

.seg-badge {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-width: 18px;
  height: 16px;
  padding: 0 5px;
  border-radius: var(--r-pill);
  background: var(--bg-subtle);
  color: var(--text-2);
  font-size: 11px;
  font-weight: 600;
  line-height: 16px;
}

.gen-mode-seg button.on .seg-badge {
  background: var(--accent-weak);
  color: var(--accent);
}

/* ------------------------------------------------------------ 按知识点定量出题 */

.quota-studio {
  display: flex;
  flex-direction: column;
  gap: 10px;
  min-width: 0;
}

.qp-batch {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 10px 12px;
  border: 1px solid var(--border);
  border-radius: 14px;
  background: var(--bg-surface);
}

.qp-batch-top {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px 10px;
  min-width: 0;
}

.qp-mode-seg {
  display: inline-flex;
  align-items: center;
  padding: 3px;
  border: 1px solid var(--border);
  border-radius: var(--r-pill);
  background: var(--bg-app);
}

.qp-mode-btn {
  padding: 3px 11px;
  border: 0;
  border-radius: var(--r-pill);
  background: transparent;
  color: var(--text-2);
  font-size: var(--fs-xs);
  font-weight: 500;
  cursor: pointer;
  white-space: nowrap;
  transition: background-color var(--dur-fast), color var(--dur-fast), box-shadow var(--dur-fast);
}

.qp-mode-btn:hover {
  color: var(--text-1);
}

.qp-mode-btn.on {
  background: var(--bg-surface);
  color: var(--accent);
  font-weight: 600;
  box-shadow: 0 1px 2px rgba(0, 0, 0, 0.06);
}

.qp-presets {
  display: inline-flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 5px;
}

.qp-preset-pill {
  padding: 3px 9px;
  border: 1px solid var(--border);
  border-radius: var(--r-pill);
  background: var(--bg-elevated);
  color: var(--text-2);
  font-size: var(--fs-xs);
  font-weight: 500;
  line-height: 18px;
  cursor: pointer;
  white-space: nowrap;
  transition: border-color var(--dur-fast), background-color var(--dur-fast), color var(--dur-fast);
}

.qp-preset-pill:hover {
  border-color: var(--accent);
  color: var(--accent);
  background: var(--bg-surface);
}

.qp-preset-pill.on {
  border-color: var(--accent);
  background: var(--accent-weak);
  color: var(--accent);
  font-weight: 600;
}

.qp-preset-edit-btn {
  display: inline-flex;
  align-items: center;
  gap: 3px;
  padding: 3px 8px;
  border: 1px dashed var(--border-strong);
  border-radius: var(--r-pill);
  background: transparent;
  color: var(--text-3);
  font-size: var(--fs-xs);
  line-height: 18px;
  cursor: pointer;
  white-space: nowrap;
  transition: border-color var(--dur-fast), color var(--dur-fast), background-color var(--dur-fast);
}

.qp-preset-edit-btn:hover {
  border-color: var(--accent);
  color: var(--accent);
  background: var(--accent-weak);
}

.preset-ed {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.preset-ed-tip {
  margin: 0;
  color: var(--text-3);
  font-size: var(--fs-xs);
}

.preset-ed-rows {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.preset-ed-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  padding: 8px 10px;
  border: 1px solid var(--border);
  border-radius: 12px;
  background: var(--bg-elevated);
}

.preset-ed-name {
  width: 96px;
  flex: 0 0 auto;
}

.preset-ed-nums {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  flex: 1 1 auto;
}

.preset-ed-tot {
  min-width: 44px;
  text-align: right;
  font-size: var(--fs-xs);
  font-weight: 600;
  color: var(--accent);
}

.preset-ed-tot.invalid {
  color: var(--danger);
}

.preset-ed-add {
  display: flex;
  align-items: center;
  justify-content: space-between;
}

.qp-batch-fields {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px 8px;
  min-width: 0;
  padding-top: 7px;
  border-top: 1px dashed var(--border);
}

.qp-auto-hint {
  margin-left: 4px;
  color: var(--text-3);
  font-size: 11px;
  white-space: nowrap;
}

.qp-batch-label {
  color: var(--text-1);
  font-size: var(--fs-sm);
  font-weight: 600;
  white-space: nowrap;
}

.qp-mini-field {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  color: var(--text-2);
  font-size: var(--fs-xs);
  font-weight: 500;
  white-space: nowrap;
}

.qp-mini-field :deep(.el-input-number) {
  width: 70px;
}

.qp-mini-field :deep(.el-input__wrapper),
.qp-cell :deep(.el-input__wrapper),
.preset-ed-name :deep(.el-input__wrapper) {
  border-radius: 10px;
}

.qp-mini-field :deep(.el-input-number__increase),
.qp-cell :deep(.el-input-number__increase) {
  border-top-right-radius: 10px;
}

.qp-mini-field :deep(.el-input-number__decrease),
.qp-cell :deep(.el-input-number__decrease) {
  border-bottom-right-radius: 10px;
}

.qp-dot {
  color: var(--text-3);
  user-select: none;
}

.qp-batch-ops {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  margin-left: auto;
}

.qp-batch-ops :deep(.el-button) {
  border-radius: var(--r-pill);
}

.qp-batch-ops :deep(.el-button + .el-button) {
  margin-left: 0;
}

.qp-tray-box {
  max-height: 184px;
  overflow-y: auto;
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 10px 12px;
  border: 1px solid var(--border);
  border-radius: 14px;
  background: var(--bg-surface);
}

.qp-sec-group {
  display: flex;
  flex-direction: column;
  gap: 5px;
  min-width: 0;
}

.qp-sec-group + .qp-sec-group {
  padding-top: 7px;
  border-top: 1px dashed var(--border);
}

.qp-sec-head {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}

.qp-sec-name {
  min-width: 0;
  max-width: 100%;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--text-3);
  font-size: 11px;
  font-weight: 600;
  line-height: 16px;
}

.qp-sec-meta {
  flex: 0 0 auto;
  color: var(--text-3);
  font-size: 11px;
}

.qp-sec-toggle {
  flex: 0 0 auto;
  margin-left: auto;
  padding: 2px 9px;
  border: 1px solid transparent;
  border-radius: var(--r-pill);
  background: transparent;
  color: var(--accent);
  font-size: 11px;
  font-weight: 500;
  cursor: pointer;
  transition: background-color var(--dur-fast), border-color var(--dur-fast);
}

.qp-sec-toggle:hover {
  border-color: color-mix(in srgb, var(--accent) 26%, transparent);
  background: var(--accent-weak);
}

.qp-chips {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  min-width: 0;
}

.qp-chip {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  max-width: 100%;
  min-width: 0;
  padding: 4px 11px;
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

.qp-chip:hover:not(:disabled) {
  border-color: var(--accent);
  background: var(--bg-surface);
  color: var(--accent);
}

.qp-chip.on {
  border-color: var(--accent);
  background: var(--accent-weak);
  color: var(--accent);
  font-weight: 600;
}

.qp-chip.on.is-zero {
  border-style: dashed;
  border-color: color-mix(in srgb, var(--accent) 42%, transparent);
  background: color-mix(in srgb, var(--accent) 5%, var(--bg-surface));
  color: var(--text-2);
  font-weight: 500;
}

.qp-chip-key {
  flex: 0 0 auto;
  padding: 0 4px;
  border-radius: 3px;
  background: color-mix(in srgb, var(--warn-fill) 16%, transparent);
  color: var(--warn);
  font-size: 10px;
  font-weight: 600;
  line-height: 14px;
}

.qp-chip.is-disabled {
  border-style: dashed;
  background: var(--bg-app);
  color: var(--text-3);
  cursor: not-allowed;
}

.qp-chip-check {
  flex: 0 0 auto;
}

.qp-chip-label {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.qp-chip-empty {
  flex: 0 0 auto;
  color: var(--text-3);
  font-size: 11px;
  white-space: nowrap;
}

.qp-chip-quota {
  flex: 0 0 auto;
  font-weight: 700;
  white-space: nowrap;
}

.qp-detail {
  display: flex;
  flex-direction: column;
  border: 1px solid var(--border);
  border-radius: 14px;
  background: var(--bg-surface);
  overflow: hidden;
}

.qp-detail-head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 4px 10px;
  padding: 7px 10px;
  background: var(--bg-app);
}

.qp-detail-toggle {
  width: 100%;
  border: 0;
  text-align: left;
  cursor: pointer;
  color: var(--text-1);
  transition: background-color var(--dur-fast);
}

.qp-detail-toggle:hover {
  background: var(--bg-elevated);
}

.qp-detail-toggle[aria-expanded='true'] {
  border-bottom: 1px solid var(--border);
}

.qp-detail-head-l {
  display: inline-flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  min-width: 0;
}

.qp-detail-stat {
  color: var(--text-3);
  font-size: var(--fs-xs);
  font-weight: 500;
}

.qp-detail-title {
  color: var(--text-2);
  font-size: var(--fs-xs);
  font-weight: 600;
}

.qp-detail-hint {
  color: var(--text-3);
  font-size: 11px;
}

.qp-rows {
  max-height: 260px;
  overflow-y: auto;
  display: flex;
  flex-direction: column;
}

.qp-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 6px 10px;
  padding: 7px 10px;
  min-width: 0;
  transition: background-color var(--dur-fast);
}

.qp-row + .qp-row {
  border-top: 1px solid var(--border);
}

.qp-row:hover {
  background: color-mix(in srgb, var(--bg-subtle) 50%, transparent);
}

.qp-row-left {
  flex: 1 1 150px;
  min-width: 0;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 5px 8px;
}

.qp-row-title {
  min-width: 0;
  max-width: 100%;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--text-1);
  font-size: var(--fs-sm);
  font-weight: 600;
}

.qp-page-btn {
  flex: 0 0 auto;
  padding: 1px 7px;
  line-height: 16px;
}

.qp-page-btn.active {
  border-color: var(--accent);
  background: var(--accent-soft);
}

.qp-row-right {
  flex: 0 1 auto;
  max-width: 100%;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px 10px;
  margin-left: auto;
}

.qp-row-inputs {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px 8px;
}

.qp-cell {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  color: var(--text-2);
  font-size: var(--fs-xs);
  white-space: nowrap;
}

.qp-cell :deep(.el-input-number) {
  width: 64px;
}

.qp-cell :deep(.el-input-number--small .el-input__wrapper) {
  padding-left: 6px;
  padding-right: 24px;
}

.qp-row-tail {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  margin-left: auto;
}

.qp-subtotal {
  min-width: 38px;
  text-align: right;
  color: var(--accent);
  font-size: var(--fs-xs);
  font-weight: 700;
  white-space: nowrap;
}

.qp-subtotal.zero {
  color: var(--text-3);
  font-weight: 500;
}

.qp-remove {
  width: 26px;
  height: 26px;
  padding: 0;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  border: 1px solid transparent;
  border-radius: var(--r-chip);
  background: transparent;
  color: var(--text-3);
  font-size: 15px;
  font-weight: 600;
  line-height: 1;
  cursor: pointer;
  transition: background-color var(--dur-fast), color var(--dur-fast), border-color var(--dur-fast);
}

.qp-remove:hover {
  border-color: color-mix(in srgb, var(--danger) 28%, transparent);
  background: var(--danger-weak);
  color: var(--danger);
}

.qp-submit-bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 8px 12px;
  padding-top: 2px;
}

.qp-submit-info {
  flex: 1 1 220px;
  min-width: 0;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 4px 10px;
}

.qp-submit-stat {
  color: var(--text-2);
  font-size: var(--fs-xs);
  line-height: 1.5;
}

.qp-submit-stat b {
  color: var(--text-1);
  font-weight: 700;
}

.qp-over-limit {
  color: var(--danger);
  font-size: var(--fs-xs);
  font-weight: 600;
  white-space: nowrap;
}

.paid {
  margin-left: 4px;
  padding: 0;
  background: transparent;
  color: inherit;
  opacity: 0.72;
  font-size: 11px;
  font-weight: 400;
  font-style: normal;
  line-height: 1;
}

.none-wrap {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 10px;
  padding: var(--sp-5) 0;
}

.none {
  margin: 0;
  text-align: center;
}

/* ------------------------------------------------------------ 开放式习题条目（去卡片化 + 去左侧粗竖条） */

.q {
  padding: 22px 24px;
  border: 0;
  border-bottom: 1px solid var(--border);
  border-radius: 0;
  background: transparent;
  box-shadow: none;
  cursor: pointer;
  transition: background-color var(--dur-fast) var(--ease);
}

.q:hover {
  background: color-mix(in srgb, var(--bg-elevated) 55%, transparent);
}

.q.on {
  background: color-mix(in srgb, var(--accent) 4%, var(--bg-elevated));
}

.q.batch-mode {
  user-select: none;
}

.q.batch-picked {
  background: color-mix(in srgb, var(--accent) 7%, var(--bg-elevated));
}

.q-head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px 8px;
}

.q-idx {
  display: inline-flex;
  align-items: center;
  color: var(--text-3);
  font-family: var(--font-mono);
  font-size: var(--fs-xs);
  font-weight: 600;
}

.q.on .q-idx {
  color: var(--text-1);
  font-weight: 700;
}

.q-meta-inline {
  display: inline-flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 5px;
  font-size: var(--fs-xs);
  color: var(--text-3);
}

.q-dot {
  opacity: 0.55;
}

.q-diff-hard {
  color: var(--warn);
  font-weight: 600;
}

.q-reviewed-lbl {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  font-size: var(--fs-xs);
  font-weight: 500;
  color: var(--ok);
}

.q-reviewed-lbl::before {
  content: '';
  width: 5px;
  height: 5px;
  border-radius: 50%;
  background: currentColor;
}

.q-ops {
  display: inline-flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 2px;
}

.q-ops .el-button + .el-button {
  margin-left: 0;
}

.q-del-btn {
  color: var(--text-3);
}

.q-del-btn:hover {
  color: var(--danger);
}

.page-link {
  display: inline-flex;
  align-items: center;
  padding: 0;
  border: 0;
  background: transparent;
  color: var(--text-2);
  font-size: var(--fs-xs);
  font-weight: 500;
  cursor: pointer;
  transition: color var(--dur-fast);
}

.page-link:hover {
  color: var(--accent);
  text-decoration: underline;
}

.stem {
  margin: 10px 0 12px;
  color: var(--text-1);
  font-size: var(--fs-emph);
  font-weight: 600;
  line-height: 1.65;
  letter-spacing: -0.005em;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}

.opts {
  margin: 0;
  padding: 0;
  list-style: none;
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 8px;
}

.opts--stack {
  grid-template-columns: minmax(0, 1fr);
}

.opts li {
  display: flex;
  align-items: flex-start;
  gap: 9px;
  min-width: 0;
  padding: 9px 12px;
  border: 1px solid var(--border);
  border-radius: var(--r-btn);
  background: var(--bg-surface);
  color: color-mix(in srgb, var(--text-1) 88%, var(--text-2));
  font-size: var(--fs-md);
  line-height: 1.55;
  transition: border-color var(--dur-fast), background-color var(--dur-fast);
}

.opt-key {
  flex: 0 0 auto;
  width: 20px;
  height: 20px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  border: 1px solid var(--border);
  border-radius: var(--r-chip);
  background: var(--bg-elevated);
  color: var(--text-2);
  font-family: var(--font-mono);
  font-size: 11px;
  font-weight: 700;
  margin-top: 1px;
}

.opt-text {
  flex: 1;
  min-width: 0;
  white-space: pre-wrap;
  word-break: break-word;
  overflow-wrap: anywhere;
}

.opt-check {
  flex: 0 0 auto;
  margin-top: 4px;
  color: var(--ok);
}

.opts li.right {
  border-color: color-mix(in srgb, var(--ok) 38%, transparent);
  background: var(--ok-weak);
  color: var(--ok);
  font-weight: 500;
}

.opts li.right .opt-key {
  border-color: color-mix(in srgb, var(--ok) 36%, transparent);
  background: color-mix(in srgb, var(--ok) 18%, transparent);
  color: var(--ok);
}

.ans-box {
  display: flex;
  align-items: flex-start;
  gap: 9px;
  padding: 9px 12px;
  border: 1px solid color-mix(in srgb, var(--ok) 34%, transparent);
  border-radius: var(--r-btn);
  background: var(--ok-weak);
  color: var(--text-1);
  font-size: var(--fs-sm);
  line-height: 1.65;
}

.ans-tag {
  flex: 0 0 auto;
  padding: 1px 6px;
  border-radius: var(--r-xs);
  background: color-mix(in srgb, var(--ok) 18%, transparent);
  color: var(--ok);
  font-size: var(--fs-xs);
  font-weight: 700;
  line-height: 18px;
  margin-top: 1px;
}

.ans-blanks {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  flex: 1;
  min-width: 0;
}

.ans-blank-chip {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 1px 9px 1px 4px;
  border: 1px solid color-mix(in srgb, var(--ok) 32%, transparent);
  border-radius: var(--r-pill);
  background: var(--bg-surface);
  color: var(--text-1);
  font-weight: 500;
}

.ans-blank-chip em {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-width: 17px;
  height: 17px;
  padding: 0 4px;
  border-radius: var(--r-pill);
  background: color-mix(in srgb, var(--ok) 18%, transparent);
  color: var(--ok);
  font-size: 11px;
  font-style: normal;
  font-weight: 700;
}

.ans-text {
  flex: 1;
  min-width: 0;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}

:global(.ex-validate-alert .el-message-box__message) {
  white-space: pre-line;
  max-height: 360px;
  overflow-y: auto;
}

.exp {
  display: flex;
  align-items: flex-start;
  gap: 9px;
  margin: 12px 0 0;
  padding: 10px 13px;
  border: 1px solid var(--border);
  border-radius: var(--r-btn);
  background: var(--bg-elevated);
  color: var(--text-2);
  font-size: var(--fs-sm);
  line-height: 1.65;
}

.exp-tag {
  flex: 0 0 auto;
  padding: 1px 6px;
  border-radius: var(--r-xs);
  background: var(--accent-weak);
  color: var(--accent);
  font-size: var(--fs-xs);
  font-weight: 700;
  line-height: 18px;
  margin-top: 1px;
}

.exp-body {
  flex: 1;
  min-width: 0;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}

.points {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  margin-top: 10px;
  padding-top: 9px;
  border-top: 1px dashed var(--border);
}

.point-pill {
  display: inline-flex;
  align-items: center;
  max-width: 100%;
  border: 1px solid var(--border);
  border-radius: var(--r-chip);
  background: var(--bg-elevated);
  color: var(--text-2);
  overflow: hidden;
  transition: border-color var(--dur-fast), background-color var(--dur-fast), color var(--dur-fast);
}

.point-pill:hover {
  border-color: color-mix(in srgb, var(--accent) 55%, var(--border));
  background: var(--bg-surface);
}

.point-pill.on,
.point-pill.filtered {
  border-color: var(--accent);
  background: var(--accent-weak);
  color: var(--accent);
}

.point-main {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  min-width: 0;
  padding: 2px 7px 2px 9px;
  border: 0;
  background: transparent;
  color: inherit;
  font-size: var(--fs-xs);
  font-weight: 500;
  line-height: 18px;
  cursor: pointer;
}

.point-main:hover {
  color: var(--accent);
}

.point-filter-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 26px;
  height: 26px;
  padding: 0;
  border: 0;
  border-left: 1px solid color-mix(in srgb, var(--border) 80%, transparent);
  background: transparent;
  color: var(--text-3);
  cursor: pointer;
  transition: background-color var(--dur-fast), color var(--dur-fast);
}

.point-filter-btn:hover {
  background: var(--accent-weak);
  color: var(--accent);
}

.point-pill.filtered .point-filter-btn {
  border-left-color: color-mix(in srgb, var(--accent) 30%, transparent);
  background: color-mix(in srgb, var(--accent) 14%, transparent);
  color: var(--accent);
}

:global(.diff-opt) {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  width: 100%;
}

:global(.diff-opt em) {
  font-style: normal;
  font-size: 11px;
  color: var(--text-3);
}

.diff-chip.diff--easy {
  background: color-mix(in srgb, var(--ok-fill) 14%, transparent);
  color: var(--ok-text, #15803d);
  border-color: color-mix(in srgb, var(--ok-fill) 35%, transparent);
}

.diff-chip.diff--mid {
  background: var(--bg-subtle);
  color: var(--text-2);
  border-color: var(--border);
}

.diff-chip.diff--hard {
  background: color-mix(in srgb, var(--warn-fill) 16%, transparent);
  color: var(--warn-text, #b45309);
  border-color: color-mix(in srgb, var(--warn-fill) 40%, transparent);
}

.ai-edit-bar {
  display: flex;
  align-items: center;
  gap: 8px;
  margin: var(--sp-3) var(--sp-5) 0;
  padding: 8px 10px;
  border: 1px solid color-mix(in srgb, var(--accent) 26%, var(--border));
  border-radius: var(--r-card);
  background: var(--accent-soft);
}

.ai-edit-ico {
  flex: 0 0 auto;
  color: var(--accent);
}

.edit {
  padding: var(--sp-4) var(--sp-5) 0;
}

.batch-ai-body {
  display: flex;
  flex-direction: column;
  gap: 12px;
  padding: var(--sp-2) var(--sp-1) 0;
}

.batch-ai-tip {
  margin: 0;
  font-size: var(--fs-sm);
  line-height: 1.55;
  color: var(--text-2);
}

.batch-ai-presets {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.batch-ai-chip {
  padding: 4px 10px;
  border: 1px solid var(--border);
  border-radius: var(--r-pill);
  background: var(--bg-surface);
  color: var(--text-2);
  font-size: 12px;
  line-height: 1.4;
  cursor: pointer;
  transition: border-color var(--dur-fast), background-color var(--dur-fast), color var(--dur-fast);
}

.batch-ai-chip:hover:not(:disabled),
.batch-ai-chip.on {
  border-color: color-mix(in srgb, var(--accent) 45%, transparent);
  background: var(--accent-soft);
  color: var(--accent);
}

.batch-ai-chip:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}

@media (max-width: 1100px) {
  .ex {
    grid-template-columns: minmax(0, 1fr);
    height: auto;
  }

  .scroll {
    overflow: visible;
  }

  .ex-side {
    height: 560px;
  }
}

@media (max-width: 720px) {
  .opts {
    grid-template-columns: 1fr;
  }
}
.gen-prog-strip {
  padding: 9px 14px 10px;
  border-top: 1px solid var(--border);
  background: color-mix(in srgb, var(--accent) 4%, var(--bg-surface));
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.gen-prog-strip--in {
  margin-top: 10px;
  border: 1px solid color-mix(in srgb, var(--accent) 24%, var(--border));
  border-radius: var(--r-btn);
}

.gen-prog-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  font-size: var(--fs-xs);
}

.gen-prog-stage {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
  color: var(--text-1);
  font-weight: 500;
}

.gen-prog-stage span {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.gen-prog-meta {
  flex: 0 0 auto;
  color: var(--text-2);
}

.spin {
  animation: ex-spin 0.9s linear infinite;
}

@keyframes ex-spin {
  to {
    transform: rotate(360deg);
  }
}
</style>
