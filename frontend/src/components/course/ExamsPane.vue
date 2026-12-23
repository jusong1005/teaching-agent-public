<script lang="ts">
import type { QuestionType } from '@/api/client'

interface SavedBlueprint {
  title: string
  subtitle: string
  examMode: string
  durationMinutes: number
  targetScore: number
  abMode: boolean
  maxOverlapRate: number
  includeUnreviewed: boolean
  chapters: string[]
  chapterWeights: Record<string, number>
  sections: { type: QuestionType; count: number; scoreEach: number }[]
}

/** 记住每门课正在编辑的组卷蓝图，方便跳去习题页审核补题后再返回接着组卷 */
const savedBlueprints = new Map<string, SavedBlueprint>()
</script>

<script setup lang="ts">
/** 试卷工作台（课程级）：组卷蓝图、库存缺口补题与倍增备题、AB 卷切换、卷面预览与精调、多格式归档导出。 */
import { computed, reactive, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'

import AppIcon from '@/components/AppIcon.vue'
import EmptyState from '@/components/EmptyState.vue'
import { focusNewExercises } from '@/components/course/ExercisesPane.vue'
import {
  ApiError,
  api,
  type ExamCandidate,
  type ExamGapReport,
  type ExamInventory,
  type ExamItem,
  type ExamQuestion,
  type ExamSectionBlueprint,
} from '@/api/client'
import { shortCourseName } from '@/lib/format'
import { useProviderStore } from '@/stores/providers'

const props = defineProps<{
  groupId: string
  groupName: string
  exams: ExamItem[]
  selectedId: string
  creating: boolean
  inventory: ExamInventory | null
}>()

const emit = defineEmits<{
  created: [exam: ExamItem, exams: ExamItem[], inventory: ExamInventory]
  updated: [exam: ExamItem, exams: ExamItem[]]
  inventoryUpdated: [inventory: ExamInventory]
  cancelCreate: []
  openCreate: []
}>()

const router = useRouter()
const providers = useProviderStore()

const TYPE_ORDER: QuestionType[] = ['single', 'multiple', 'judge', 'blank', 'short']
const TYPE_LABEL: Record<QuestionType, string> = {
  single: '单选题',
  multiple: '多选题',
  judge: '判断题',
  blank: '填空题',
  short: '简答题',
}
const CN_NUM = ['一', '二', '三', '四', '五', '六', '七', '八', '九', '十']

function errMsg(error: unknown): string {
  return error instanceof ApiError ? error.message : String(error)
}

/* ------------------------------------------------------------ 1. 组卷蓝图（新建试卷） */

const blueprint = reactive({
  title: '',
  subtitle: '',
  examMode: '闭卷',
  durationMinutes: 120,
  targetScore: 100,
  abMode: false,
  maxOverlapRate: 0,
  includeUnreviewed: false,
  chapters: [] as string[],
  chapterWeights: {} as Record<string, number>,
  sections: [
    { type: 'single' as QuestionType, count: 15, scoreEach: 2 },
    { type: 'multiple' as QuestionType, count: 5, scoreEach: 4 },
    { type: 'judge' as QuestionType, count: 10, scoreEach: 1 },
    { type: 'blank' as QuestionType, count: 5, scoreEach: 2 },
    { type: 'short' as QuestionType, count: 3, scoreEach: 10 },
  ] as ExamSectionBlueprint[],
})

const gapReport = ref<ExamGapReport | null>(null)
const gapLoading = ref(false)
const chaptersCollapsed = ref(false)

const selectedChapterItems = computed(() => {
  const chosen = new Set(blueprint.chapters)
  return (props.inventory?.chapters ?? [])
    .filter((c) => chosen.has(c.id))
    .map((c) => ({
      ...c,
      weight: blueprint.chapterWeights[c.id] ?? 1,
    }))
})
const filling = ref(false)
const generating = ref(false)
const lastFill = ref<{ added: number; chapters: string[]; keys: string[] } | null>(null)
let restoringBlueprint = false

function snapshotBlueprint(): SavedBlueprint {
  return {
    title: blueprint.title,
    subtitle: blueprint.subtitle,
    examMode: blueprint.examMode,
    durationMinutes: blueprint.durationMinutes,
    targetScore: blueprint.targetScore,
    abMode: blueprint.abMode,
    maxOverlapRate: blueprint.maxOverlapRate,
    includeUnreviewed: blueprint.includeUnreviewed,
    chapters: [...blueprint.chapters],
    chapterWeights: { ...blueprint.chapterWeights },
    sections: blueprint.sections.map((s) => ({ ...s })),
  }
}

function defaultSections(): ExamSectionBlueprint[] {
  return [
    { type: 'single', count: 15, scoreEach: 2 },
    { type: 'multiple', count: 5, scoreEach: 4 },
    { type: 'judge', count: 10, scoreEach: 1 },
    { type: 'blank', count: 5, scoreEach: 2 },
    { type: 'short', count: 3, scoreEach: 10 },
  ]
}

const activeSections = computed(() => blueprint.sections.filter((s) => s.count > 0))
const blueprintQuestionTotal = computed(() => blueprint.sections.reduce((acc, s) => acc + Math.max(0, Number(s.count) || 0), 0))
const blueprintScoreTotal = computed(() => {
  const sum = blueprint.sections.reduce(
    (acc, s) => acc + Math.max(0, Number(s.count) || 0) * Math.max(0, Number(s.scoreEach) || 0),
    0,
  )
  return Number.isInteger(sum) ? sum : Number(sum.toFixed(1))
})
const scoreDelta = computed(() => Number((blueprintScoreTotal.value - blueprint.targetScore).toFixed(1)))

function initBlueprintDefaults() {
  restoringBlueprint = true
  try {
    const chIds = (props.inventory?.chapters ?? []).map((c) => c.id)
    const saved = props.groupId ? savedBlueprints.get(props.groupId) : undefined
    if (saved) {
      blueprint.title = saved.title
      blueprint.subtitle = saved.subtitle
      blueprint.examMode = saved.examMode
      blueprint.durationMinutes = saved.durationMinutes
      blueprint.targetScore = saved.targetScore
      blueprint.abMode = saved.abMode
      blueprint.maxOverlapRate = saved.maxOverlapRate
      blueprint.includeUnreviewed = saved.includeUnreviewed
      if (chIds.length) {
        const valid = new Set(chIds)
        const kept = saved.chapters.filter((id) => valid.has(id))
        blueprint.chapters = kept.length ? kept : [...chIds]
      } else {
        blueprint.chapters = [...saved.chapters]
      }
      const w: Record<string, number> = { ...saved.chapterWeights }
      for (const id of chIds) if (!(id in w)) w[id] = 1
      blueprint.chapterWeights = w
      blueprint.sections = saved.sections.map((s) => ({ ...s }))
      return
    }
    blueprint.title = `${props.groupName} 期末试卷`
    blueprint.subtitle = ''
    blueprint.examMode = '闭卷'
    blueprint.durationMinutes = 120
    blueprint.targetScore = 100
    blueprint.abMode = false
    blueprint.maxOverlapRate = 0
    blueprint.includeUnreviewed = false
    blueprint.chapters = [...chIds]
    const w: Record<string, number> = {}
    for (const id of chIds) w[id] = 1
    blueprint.chapterWeights = w
    blueprint.sections = defaultSections()
  } finally {
    restoringBlueprint = false
  }
}

let gapSeq = 0
async function refreshGaps() {
  if (!props.groupId) return
  const seq = ++gapSeq
  if (!blueprint.chapters.length || !activeSections.value.length) {
    gapReport.value = null
    return
  }
  gapLoading.value = true
  try {
    const res = await api.examGaps(props.groupId, {
      chapters: blueprint.chapters,
      sections: activeSections.value,
      abMode: blueprint.abMode,
      maxOverlapRate: blueprint.maxOverlapRate,
      includeUnreviewed: blueprint.includeUnreviewed,
    })
    if (seq === gapSeq) gapReport.value = res
  } catch {
    if (seq === gapSeq) gapReport.value = null
  } finally {
    if (seq === gapSeq) gapLoading.value = false
  }
}

watch(
  () => [props.groupId, props.groupName] as const,
  () => {
    lastFill.value = null
    chaptersCollapsed.value = false
    initBlueprintDefaults()
    void refreshGaps()
  },
  { immediate: true },
)

watch(
  blueprint,
  () => {
    if (restoringBlueprint || !props.groupId) return
    savedBlueprints.set(props.groupId, snapshotBlueprint())
  },
  { deep: true },
)

watch(
  () => props.inventory,
  (inv) => {
    if (!inv) return
    const valid = new Set(inv.chapters.map((c) => c.id))
    blueprint.chapters = blueprint.chapters.filter((id) => valid.has(id))
    if (!blueprint.chapters.length && inv.chapters.length) {
      blueprint.chapters = inv.chapters.map((c) => c.id)
    }
    for (const c of inv.chapters) {
      if (!(c.id in blueprint.chapterWeights)) blueprint.chapterWeights[c.id] = 1
    }
    void refreshGaps()
  },
)

function toggleChapter(id: string) {
  const idx = blueprint.chapters.indexOf(id)
  if (idx >= 0) blueprint.chapters.splice(idx, 1)
  else blueprint.chapters.push(id)
}

function selectAllChapters() {
  blueprint.chapters = (props.inventory?.chapters ?? []).map((c) => c.id)
}

function clearChapters() {
  blueprint.chapters = []
}

watch(
  () => [
    blueprint.chapters.join(','),
    blueprint.abMode,
    blueprint.maxOverlapRate,
    blueprint.includeUnreviewed,
    blueprint.sections.map((s) => `${s.type}:${s.count}:${s.scoreEach}`).join(','),
  ],
  () => {
    if (props.creating || !activeExam.value) void refreshGaps()
  },
)

function gapFor(type: QuestionType) {
  return gapReport.value?.byType.find((r) => r.type === type) ?? null
}

const totalShortage = computed(() => gapReport.value?.totalShortage ?? 0)
const canCheckGaps = computed(() => blueprint.chapters.length > 0 && blueprintQuestionTotal.value > 0)
const genDisabledReason = computed(() => {
  if (!blueprint.chapters.length) return '请先勾选至少 1 个考查章节'
  if (!blueprintQuestionTotal.value) return '请先配置至少 1 种题型的题量'
  if (gapLoading.value) return '正在核算题库库存…'
  if (!gapReport.value) return '未能获取题库库存，请稍后重试'
  if (totalShortage.value > 0) return `题库尚缺 ${totalShortage.value} 道题，请点击「补齐缺口题」或勾选「包含未审核习题」`
  return undefined
})

async function fillGaps(multiplier = 1) {
  if (!props.groupId || filling.value) return
  if (!providers.hasOwnKey) {
    ElMessage.warning('尚未配置 API Key，请先在设置中配置')
    return
  }
  if (!blueprint.chapters.length || !activeSections.value.length) {
    ElMessage.warning('请先选择考查章节和题型数量')
    return
  }
  if (multiplier > 1) {
    try {
      await ElMessageBox.confirm(
        `将按当前蓝图目标题量的 ${multiplier} 倍自动补充题库（用于学习通随机抽卷），按模型用量计费。是否继续？`,
        `按蓝图 ${multiplier} 倍备题库`,
        { confirmButtonText: '开始补充', cancelButtonText: '取消', type: 'info' },
      )
    } catch {
      return
    }
  }
  filling.value = true
  try {
    const weights: Record<string, number> = {}
    for (const cid of blueprint.chapters) {
      const w = Number(blueprint.chapterWeights[cid] ?? 0)
      if (Number.isFinite(w) && w > 0) weights[cid] = w
    }
    const res = await api.fillExamGaps(props.groupId, {
      chapters: blueprint.chapters,
      chapterWeights: Object.keys(weights).length ? weights : undefined,
      sections: activeSections.value,
      abMode: blueprint.abMode,
      maxOverlapRate: blueprint.maxOverlapRate,
      includeUnreviewed: blueprint.includeUnreviewed,
      multiplier,
    })
    emit('inventoryUpdated', res.inventory)
    let autoIncluded = false
    if (res.added > 0 && !blueprint.includeUnreviewed) {
      // 补出来的题默认未审核：自动勾选「包含未审核习题」，让缺口立即归零并解锁「生成试卷」，防止重复点补题扣费
      blueprint.includeUnreviewed = true
      autoIncluded = true
    }
    await refreshGaps()
    if (res.added > 0) {
      const byChapter = res.addedIdsByChapter ?? {}
      const keys: string[] = []
      for (const [ch, ids] of Object.entries(byChapter)) {
        for (const qid of ids) keys.push(`${ch}/${qid}`)
      }
      const filledChapters = Object.keys(byChapter).length
        ? Object.keys(byChapter)
        : Object.keys(res.byChapter ?? {})
      lastFill.value = { added: res.added, chapters: filledChapters, keys }
      ElMessage.success(
        autoIncluded
          ? `已补充 ${res.added} 道新题并自动勾选「包含未审核习题」，可直接生成试卷`
          : `已补充 ${res.added} 道新题（默认未审核）`,
      )
    } else {
      ElMessage.info(res.notes[0] ?? '当前题库数量已满足要求')
    }
    for (const note of res.added ? res.notes : res.notes.slice(1)) {
      ElMessage.warning(note)
    }
  } catch (error) {
    ElMessage.error(`补题失败：${errMsg(error)}`)
  } finally {
    filling.value = false
  }
}

async function generatePaper() {
  if (!props.groupId || generating.value) return
  if (!blueprint.title.trim()) {
    ElMessage.warning('请输入试卷标题')
    return
  }
  if (!blueprint.chapters.length) {
    ElMessage.warning('请至少选择 1 个考查章节')
    return
  }
  if (!activeSections.value.length) {
    ElMessage.warning('请至少配置 1 种题型数量')
    return
  }
  if (blueprint.targetScore > 0 && Math.abs(blueprintScoreTotal.value - blueprint.targetScore) > 0.01) {
    try {
      await ElMessageBox.confirm(
        `当前各题型合计 ${blueprintScoreTotal.value} 分，与目标总分 ${blueprint.targetScore} 分不一致。是否仍按 ${blueprintScoreTotal.value} 分生成试卷？`,
        '总分与目标不一致',
        { confirmButtonText: `仍按 ${blueprintScoreTotal.value} 分生成`, cancelButtonText: '返回调整分值', type: 'warning' },
      )
    } catch {
      return
    }
  }
  generating.value = true
  try {
    const res = await api.generateExam(props.groupId, {
      title: blueprint.title.trim(),
      subtitle: blueprint.subtitle.trim(),
      examMode: blueprint.examMode,
      durationMinutes: blueprint.durationMinutes,
      totalScore: blueprintScoreTotal.value,
      abMode: blueprint.abMode,
      maxOverlapRate: blueprint.maxOverlapRate,
      includeUnreviewed: blueprint.includeUnreviewed,
      chapters: blueprint.chapters,
      chapterWeights: blueprint.chapterWeights,
      sections: activeSections.value,
    })
    emit('created', res.exam, res.exams, res.inventory)
    savedBlueprints.delete(props.groupId)
    lastFill.value = null
    activeVariant.value = 'A'
    ElMessage.success(res.exam.abMode ? '已生成 A/B 两套试卷' : '已生成试卷')
  } catch (error) {
    ElMessage.error(`生成试卷失败：${errMsg(error)}`)
  } finally {
    generating.value = false
  }
}

function reviewFilledExercises() {
  const info = lastFill.value
  if (!info) return
  if (props.groupId) savedBlueprints.set(props.groupId, snapshotBlueprint())
  focusNewExercises({
    chapterIds: info.chapters,
    keys: info.keys,
    fromExams: true,
  })
  void router.push({ path: '/courses', query: { tab: 'exercises' } })
}

/* ------------------------------------------------------------ 2. 卷面预览与精调 */

const activeExam = computed<ExamItem | null>(() => {
  if (props.creating) return null
  return props.exams.find((e) => e.id === props.selectedId) ?? props.exams[0] ?? null
})

const showBuilder = computed(() => props.creating || !activeExam.value)
const activeVariant = ref<'A' | 'B'>('A')
const viewMode = ref<'teacher' | 'student'>('teacher')
const mutating = ref(false)

watch(
  () => activeExam.value?.id,
  () => {
    activeVariant.value = 'A'
  },
)

const currentVariantObj = computed(() => {
  const ex = activeExam.value
  if (!ex) return null
  if (activeVariant.value === 'B' && ex.variants.B) return ex.variants.B
  return ex.variants.A
})

const groupedQuestions = computed(() => {
  const qs = currentVariantObj.value?.questions ?? []
  const byType = new Map<QuestionType, ExamQuestion[]>()
  for (const t of TYPE_ORDER) byType.set(t, [])
  for (const q of qs) {
    const arr = byType.get(q.type)
    if (arr) arr.push(q)
    else byType.set(q.type, [q])
  }
  const groups: {
    index: number
    cnIndex: string
    type: QuestionType
    label: string
    questions: ExamQuestion[]
    scoreSum: number
  }[] = []
  let idx = 0
  for (const t of TYPE_ORDER) {
    const list = byType.get(t) ?? []
    if (!list.length) continue
    const scoreSum = list.reduce((acc, q) => acc + (Number(q.score) || 0), 0)
    groups.push({
      index: idx,
      cnIndex: CN_NUM[idx] ?? String(idx + 1),
      type: t,
      label: TYPE_LABEL[t] ?? t,
      questions: list,
      scoreSum: Number.isInteger(scoreSum) ? scoreSum : Number(scoreSum.toFixed(1)),
    })
    idx += 1
  }
  return groups
})

const currentSummary = computed(() => {
  const ex = activeExam.value
  if (!ex) return null
  if (activeVariant.value === 'B' && ex.stats.variantB) return ex.stats.variantB
  return ex.stats.variantA
})

const abScoreDiff = computed(() => {
  const ex = activeExam.value
  if (!ex || !ex.abMode || !ex.stats.variantB) return null
  const a = ex.stats.variantA.totalScore
  const b = ex.stats.variantB.totalScore
  return Math.abs(a - b) > 0.01 ? { a, b } : null
})

function isCorrectOption(q: ExamQuestion, key: string): boolean {
  return Array.isArray(q.answer) ? q.answer.includes(key) : q.answer === key
}

function formatBlankAnswers(q: ExamQuestion): string[] {
  if (Array.isArray(q.answer)) return q.answer.map((x) => String(x).trim()).filter(Boolean)
  const s = String(q.answer ?? '').trim()
  return s ? [s] : []
}

function formatShortAnswer(q: ExamQuestion): string {
  return Array.isArray(q.answer) ? q.answer.join('\n') : String(q.answer ?? '')
}

async function patchCurrentExam(payload: Record<string, unknown>, okMessage?: string) {
  const ex = activeExam.value
  if (!ex || mutating.value) return false
  mutating.value = true
  try {
    const res = await api.updateExam(props.groupId, ex.id, payload)
    if (res.exam) emit('updated', res.exam, res.exams)
    if (okMessage) ElMessage.success(okMessage)
    return true
  } catch (error) {
    ElMessage.error(errMsg(error))
    return false
  } finally {
    mutating.value = false
  }
}

function moveQuestion(uid: string, direction: 'up' | 'down') {
  void patchCurrentExam({ action: 'move', variant: activeVariant.value, uid, direction })
}

function updateQuestionScore(uid: string, score: number | null | undefined) {
  const val = Number(score)
  if (!Number.isFinite(val) || val <= 0 || val > 100) return
  void patchCurrentExam({ action: 'score', variant: activeVariant.value, uid, score: val })
}

async function removeQuestion(q: ExamQuestion) {
  try {
    await ElMessageBox.confirm('将从当前试卷中移出该题（原题库中的习题不受影响）。', '移出题目', {
      confirmButtonText: '移出',
      cancelButtonText: '取消',
      type: 'warning',
    })
  } catch {
    return
  }
  await patchCurrentExam({ action: 'remove', variant: activeVariant.value, uid: q.uid }, '已移出')
}

/* ------------------------------------------------------------ 3. 单题替换 / 添加题目弹窗 */

const swapOpen = ref(false)
const swapMode = ref<'replace' | 'add'>('replace')
const swapTarget = ref<ExamQuestion | null>(null)
const addTypeFilter = ref<QuestionType | ''>('')
const addScore = ref(2)
const swapCandidates = ref<ExamCandidate[]>([])
const swapLoading = ref(false)
const swapFilter = ref('')

const filteredCandidates = computed(() => {
  const kw = swapFilter.value.trim().toLowerCase()
  return swapCandidates.value.filter((c) => {
    if (swapMode.value === 'add' && addTypeFilter.value && c.type !== addTypeFilter.value) return false
    if (!kw) return true
    return (
      c.question.toLowerCase().includes(kw) ||
      c.chapter.toLowerCase().includes(kw) ||
      c.knowledge_points.some((p) => p.toLowerCase().includes(kw))
    )
  })
})

function hasSharedPoint(c: ExamCandidate): boolean {
  const targetPts = new Set(swapTarget.value?.knowledge_points ?? [])
  return c.knowledge_points.some((p) => targetPts.has(p))
}

function candidateAnswerText(c: ExamCandidate): string {
  if (c.type === 'judge') {
    const val = Array.isArray(c.answer) ? c.answer[0] : c.answer
    return String(val).toLowerCase() === 'a' ? '正确' : '错误'
  }
  if (c.type === 'single' || c.type === 'multiple') {
    const arr = Array.isArray(c.answer) ? c.answer : [c.answer]
    return arr.map((x) => String(x || '').toUpperCase()).filter(Boolean).join('、')
  }
  if (Array.isArray(c.answer)) return c.answer.filter(Boolean).join('；')
  return String(c.answer ?? '').trim()
}

function defaultScoreForType(t: QuestionType): number {
  const sec = activeExam.value?.sections?.find((s) => s.type === t)
  if (sec && sec.scoreEach > 0) return sec.scoreEach
  return t === 'short' ? 10 : t === 'multiple' ? 3 : 2
}

async function openSwap(q: ExamQuestion) {
  const ex = activeExam.value
  if (!ex) return
  swapMode.value = 'replace'
  swapTarget.value = q
  swapFilter.value = ''
  swapCandidates.value = []
  swapOpen.value = true
  swapLoading.value = true
  try {
    const res = await api.examCandidates(props.groupId, ex.id, activeVariant.value, q.uid)
    swapCandidates.value = res.candidates
  } catch (error) {
    ElMessage.error(`加载候选题失败：${errMsg(error)}`)
  } finally {
    swapLoading.value = false
  }
}

async function openAddQuestion() {
  const ex = activeExam.value
  if (!ex) return
  swapMode.value = 'add'
  swapTarget.value = null
  addTypeFilter.value = ''
  addScore.value = defaultScoreForType('single')
  swapFilter.value = ''
  swapCandidates.value = []
  swapOpen.value = true
  swapLoading.value = true
  try {
    const res = await api.examCandidates(props.groupId, ex.id, activeVariant.value)
    swapCandidates.value = res.candidates
  } catch (error) {
    ElMessage.error(`加载题库候选题失败：${errMsg(error)}`)
  } finally {
    swapLoading.value = false
  }
}

watch(addTypeFilter, (t) => {
  if (swapMode.value === 'add' && t) addScore.value = defaultScoreForType(t)
})

async function pickCandidate(cand: ExamCandidate) {
  if (swapMode.value === 'add') {
    const score = Number(addScore.value) > 0 ? Number(addScore.value) : defaultScoreForType(cand.type)
    const ok = await patchCurrentExam(
      {
        action: 'add',
        variant: activeVariant.value,
        candidateId: cand.id,
        candidateChapter: cand.chapter,
        score,
      },
      `已加入 ${activeVariant.value} 卷（${score} 分）`,
    )
    if (ok) {
      swapCandidates.value = swapCandidates.value.filter(
        (c) => !(c.id === cand.id && c.chapter === cand.chapter),
      )
    }
    return
  }
  const target = swapTarget.value
  if (!target) return
  const ok = await patchCurrentExam(
    {
      action: 'replace',
      variant: activeVariant.value,
      uid: target.uid,
      candidateId: cand.id,
      candidateChapter: cand.chapter,
    },
    '已替换题目',
  )
  if (ok) swapOpen.value = false
}

/* ------------------------------------------------------------ 4. 编辑卷头弹窗 */

const metaOpen = ref(false)
const metaDraft = reactive({
  title: '',
  subtitle: '',
  examMode: '闭卷',
  durationMinutes: 120,
})

function openMetaEdit() {
  const ex = activeExam.value
  if (!ex) return
  metaDraft.title = ex.title
  metaDraft.subtitle = ex.subtitle
  metaDraft.examMode = ex.examMode
  metaDraft.durationMinutes = ex.durationMinutes
  metaOpen.value = true
}

async function saveMeta() {
  if (!metaDraft.title.trim()) {
    ElMessage.warning('试卷标题不能为空')
    return
  }
  const ok = await patchCurrentExam(
    {
      title: metaDraft.title.trim(),
      subtitle: metaDraft.subtitle.trim(),
      examMode: metaDraft.examMode,
      durationMinutes: metaDraft.durationMinutes,
    },
    '已更新卷头信息',
  )
  if (ok) metaOpen.value = false
}
</script>

<template>
  <EmptyState
    v-if="!inventory || !inventory.chapters.length"
    icon="file"
    title="本课程暂无已生成的章节"
    hint="请先导入课件并生成讲义与习题，再进行课程组卷"
  />

  <!-- ① 新建试卷 / 组卷蓝图 -->
  <div v-else-if="showBuilder" class="builder-wrap">
    <div class="builder-scroll" data-scroll-key="exams-builder">
      <div class="builder">
      <div class="b-head">
        <div>
          <h2 class="b-title">新建课程试卷</h2>
          <p class="b-sub">
            按蓝图从本课程题库均衡抽题，支持单卷与 AB 卷重复率控制，导出打印版与学习通导入包
          </p>
        </div>
        <el-button v-if="exams.length" size="small" @click="emit('cancelCreate')">返回试卷预览</el-button>
      </div>

      <!-- 卡片一：基本设置 -->
      <section class="card">
        <h3 class="card-title">卷面设置</h3>
        <div class="form-grid">
          <label class="field field--wide">
            <span>试卷标题</span>
            <el-input v-model="blueprint.title" size="small" maxlength="80" placeholder="例如：数字媒体技术期末考试试卷" />
          </label>
          <label class="field field--wide">
            <span>副标题</span>
            <el-input v-model="blueprint.subtitle" size="small" maxlength="80" placeholder="可选，如 2026-2027 学年第一学期" />
          </label>
          <label class="field">
            <span>考试形式</span>
            <el-select v-model="blueprint.examMode" size="small">
              <el-option value="闭卷" label="闭卷" />
              <el-option value="开卷" label="开卷" />
              <el-option value="上机" label="上机" />
            </el-select>
          </label>
          <label class="field">
            <span>考试时长（分钟）</span>
            <el-input-number v-model="blueprint.durationMinutes" :min="15" :max="300" :step="15" size="small" :controls="false" />
          </label>
          <label class="field">
            <span>目标总分</span>
            <el-input-number v-model="blueprint.targetScore" :min="10" :max="300" :step="10" size="small" :controls="false" />
          </label>
          <label class="field">
            <span>试卷套数</span>
            <div class="seg">
              <button type="button" :class="{ on: !blueprint.abMode }" @click="blueprint.abMode = false">单卷</button>
              <button type="button" :class="{ on: blueprint.abMode }" @click="blueprint.abMode = true">AB 卷</button>
            </div>
          </label>
          <label v-if="blueprint.abMode" class="field">
            <span>AB 卷最大重复率</span>
            <el-select v-model="blueprint.maxOverlapRate" size="small">
              <el-option :value="0" label="0%（完全不重复）" />
              <el-option :value="0.1" label="不超过 10%" />
              <el-option :value="0.2" label="不超过 20%" />
            </el-select>
          </label>
          <label class="field field--check">
            <el-checkbox v-model="blueprint.includeUnreviewed" size="small">包含未审核习题</el-checkbox>
          </label>
        </div>
      </section>

      <!-- 卡片二：考查章节 -->
      <section class="card">
        <div class="card-head">
          <button
            type="button"
            class="card-title-toggle"
            :aria-expanded="!chaptersCollapsed"
            @click="chaptersCollapsed = !chaptersCollapsed"
          >
            <h3 class="card-title">考查章节</h3>
          </button>
          <div class="card-ops">
            <span class="muted num">已选 {{ blueprint.chapters.length }} / {{ inventory.chapters.length }} 章</span>
            <template v-if="!chaptersCollapsed">
              <span class="ops-sep" aria-hidden="true" />
              <el-button size="small" text @click="selectAllChapters">全选</el-button>
              <el-button size="small" text @click="clearChapters">清空</el-button>
            </template>
            <el-button size="small" @click="chaptersCollapsed = !chaptersCollapsed">
              <AppIcon :name="chaptersCollapsed ? 'chevron-down' : 'chevron-up'" :size="13" />
              {{ chaptersCollapsed ? '展开修改' : '收起' }}
            </el-button>
          </div>
        </div>
        <div v-if="chaptersCollapsed" class="ch-summary">
          <template v-if="selectedChapterItems.length">
            <button
              v-for="ch in selectedChapterItems"
              :key="ch.id"
              type="button"
              class="ch-summary-chip"
              :title="`点击展开修改章节（${ch.id} · 权重 ${ch.weight}）`"
              @click="chaptersCollapsed = false"
            >
              <span class="ch-summary-name">{{ ch.id }}</span>
              <span v-if="ch.weight > 1" class="ch-summary-w num">×{{ ch.weight }}</span>
            </button>
          </template>
          <span v-else class="muted">暂未选择考查章节，点击右上角「展开修改」勾选</span>
        </div>
        <template v-else>
          <div class="ch-grid">
            <div
              v-for="ch in inventory.chapters"
              :key="ch.id"
              class="ch-item"
              :class="{ on: blueprint.chapters.includes(ch.id) }"
              @click="toggleChapter(ch.id)"
            >
              <div class="ch-main">
                <el-checkbox :model-value="blueprint.chapters.includes(ch.id)" @click.stop @change="toggleChapter(ch.id)" />
                <span class="ch-name" :title="ch.id">{{ ch.id }}</span>
              </div>
              <div class="ch-meta num">
                <span>已审 {{ ch.reviewedSum }} / 共 {{ ch.totalSum }} 题</span>
                <span v-if="ch.knowledgePoints"> · {{ ch.knowledgePoints }} 知识点</span>
              </div>
              <div class="ch-weight" :class="{ hidden: !blueprint.chapters.includes(ch.id) }" @click.stop>
                <span>权重</span>
                <el-input-number
                  v-model="blueprint.chapterWeights[ch.id]"
                  :min="1"
                  :max="10"
                  :step="1"
                  size="small"
                  :controls="false"
                  :disabled="!blueprint.chapters.includes(ch.id)"
                />
              </div>
            </div>
          </div>
        </template>
      </section>

      <!-- 卡片三：题型与分值蓝图 -->
      <section class="card">
        <div class="card-head">
          <h3 class="card-title">题型与分值</h3>
          <div class="score-pill num" :class="scoreDelta === 0 ? 'ok' : 'warn'">
            <span>当前总计 {{ blueprintQuestionTotal }} 题 · {{ blueprintScoreTotal }} 分</span>
            <span v-if="scoreDelta !== 0">（与目标差 {{ scoreDelta > 0 ? `+${scoreDelta}` : scoreDelta }} 分）</span>
          </div>
        </div>

        <table class="bp-table">
          <thead>
            <tr>
              <th>题型</th>
              <th>每套题数</th>
              <th>每题分值</th>
              <th>小计</th>
              <th>当前库存</th>
              <th>{{ blueprint.abMode ? 'AB 卷需用' : '需用题量' }}</th>
              <th>状态</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="sec in blueprint.sections" :key="sec.type">
              <td class="bp-type">{{ TYPE_LABEL[sec.type] }}</td>
              <td>
                <el-input-number v-model="sec.count" :min="0" :max="60" :step="1" size="small" :controls="false" />
              </td>
              <td>
                <el-input-number v-model="sec.scoreEach" :min="0.5" :max="50" :step="0.5" :precision="1" size="small" :controls="false" />
              </td>
              <td class="num bp-sub">
                {{ Number(((sec.count || 0) * (sec.scoreEach || 0)).toFixed(1)) }} 分
              </td>
              <td class="num">
                <template v-if="sec.count === 0">—</template>
                <template v-else-if="gapFor(sec.type)">{{ gapFor(sec.type)!.available }} 道</template>
                <template v-else>…</template>
              </td>
              <td class="num">
                <template v-if="sec.count === 0">—</template>
                <template v-else-if="gapFor(sec.type)">{{ gapFor(sec.type)!.needed }} 道</template>
                <template v-else>…</template>
              </td>
              <td>
                <span v-if="sec.count === 0" class="muted">不选</span>
                <span v-else-if="gapLoading && !gapFor(sec.type)" class="muted">核对中</span>
                <span v-else-if="(gapFor(sec.type)?.shortage ?? 0) > 0" class="chip chip--warn num">
                  缺 {{ gapFor(sec.type)!.shortage }} 道
                </span>
                <span v-else class="chip chip--ok">充足</span>
              </td>
            </tr>
          </tbody>
        </table>

        <div v-if="lastFill && lastFill.added > 0" class="fill-banner">
          <div class="fill-banner-main">
            <AppIcon name="sparkles" :size="14" class="fill-ico" />
            <span>
              已补充 <b class="num">{{ lastFill.added }}</b> 道新题（涉及 {{ lastFill.chapters.length }} 份课件，默认未审核），已置顶在习题页
            </span>
          </div>
          <div class="fill-banner-ops">
            <el-button size="small" type="primary" plain @click="reviewFilledExercises">
              去习题页审核新题 <AppIcon name="arrow-right" :size="13" />
            </el-button>
            <button type="button" class="fill-close" title="关闭提示" @click="lastFill = null">
              <AppIcon name="x" :size="13" />
            </button>
          </div>
        </div>
      </section>
      </div>
    </div>

    <div class="bp-foot">
      <div class="bp-foot-inner">
        <div class="bp-foot-left">
          <template v-if="!blueprint.chapters.length">
            <span class="shortage-note">
              <AppIcon name="info" :size="14" />
              请至少勾选 1 个考查章节
            </span>
          </template>
          <template v-else-if="!blueprintQuestionTotal">
            <span class="shortage-note">
              <AppIcon name="info" :size="14" />
              请至少配置 1 种题型的题量
            </span>
          </template>
          <template v-else-if="gapLoading">
            <span class="muted">正在核算题库库存…</span>
          </template>
          <template v-else-if="!gapReport">
            <span class="shortage-note">
              <AppIcon name="triangle-alert" :size="14" />
              未能获取题库库存，请稍后重试
            </span>
          </template>
          <template v-else-if="totalShortage > 0">
            <span class="shortage-note">
              <AppIcon name="triangle-alert" :size="14" />
              题库尚缺 {{ totalShortage }} 道题，可一键按蓝图补齐，或勾选「包含未审核习题」
            </span>
          </template>
          <template v-else-if="canCheckGaps">
            <span class="ready-note">
              <AppIcon name="circle-check" :size="14" />
              题库库存充足，可直接生成试卷
            </span>
          </template>
        </div>
        <div class="bp-foot-ops">
          <el-button
            v-if="gapReport && totalShortage > 0"
            key="fill"
            size="small"
            type="primary"
            :loading="filling"
            @click="fillGaps(1)"
          >
            <AppIcon name="sparkles" :size="13" /> 补齐缺口题<em class="paid">· 计费</em>
          </el-button>
          <el-button
            v-if="gapReport && totalShortage > 0"
            key="gen-blocked"
            size="small"
            disabled
            :title="genDisabledReason"
          >
            <AppIcon name="wand" :size="13" /> 生成试卷
          </el-button>
          <el-button
            v-else
            key="gen-ready"
            size="small"
            type="primary"
            :loading="generating"
            :disabled="Boolean(genDisabledReason)"
            :title="genDisabledReason"
            @click="generatePaper"
          >
            <AppIcon name="wand" :size="13" /> 生成试卷
          </el-button>
        </div>
      </div>
    </div>
  </div>

  <!-- ② 试卷预览与精调工作台 -->
  <div v-else-if="activeExam" class="paper-wrap">
    <div class="paper-bar">
      <div class="paper-bar-left">
        <div v-if="activeExam.abMode && activeExam.variants.B" class="seg" role="tablist" aria-label="卷别切换">
          <button type="button" role="tab" :aria-selected="activeVariant === 'A'" :class="{ on: activeVariant === 'A' }" @click="activeVariant = 'A'">
            A 卷
          </button>
          <button type="button" role="tab" :aria-selected="activeVariant === 'B'" :class="{ on: activeVariant === 'B' }" @click="activeVariant = 'B'">
            B 卷
          </button>
        </div>
        <div class="seg" role="tablist" aria-label="预览视角">
          <button type="button" role="tab" :aria-selected="viewMode === 'teacher'" :class="{ on: viewMode === 'teacher' }" @click="viewMode = 'teacher'">
            答案解析视角
          </button>
          <button type="button" role="tab" :aria-selected="viewMode === 'student'" :class="{ on: viewMode === 'student' }" @click="viewMode = 'student'">
            学生视角
          </button>
        </div>
        <span v-if="currentSummary" class="stat-pill num">
          {{ currentSummary.count }} 题 · {{ currentSummary.totalScore }} 分 · 覆盖 {{ activeExam.stats.knowledgeCoverage.covered }} / {{ activeExam.stats.knowledgeCoverage.total }} 知识点
        </span>
        <span v-if="activeExam.abMode" class="chip" :class="activeExam.stats.overlapRate <= activeExam.maxOverlapRate ? 'chip--ok' : 'chip--warn'">
          AB 卷重复率 {{ Math.round(activeExam.stats.overlapRate * 100) }}%
        </span>
        <span v-if="abScoreDiff" class="chip chip--warn num" title="A 卷与 B 卷当前总分不一致，请核对单题分值或增删题目">
          A {{ abScoreDiff.a }} 分 / B {{ abScoreDiff.b }} 分（不等）
        </span>
      </div>
      <div class="paper-bar-ops">
        <el-button size="small" :disabled="mutating" @click="openAddQuestion">
          <AppIcon name="plus" :size="13" /> 添加题目
        </el-button>
        <el-button size="small" @click="emit('openCreate')">
          新建试卷
        </el-button>
        <el-button size="small" @click="openMetaEdit">
          <AppIcon name="pencil" :size="13" /> 编辑卷头
        </el-button>
        <el-dropdown trigger="click" placement="bottom-end">
          <el-button size="small" type="primary">
            <AppIcon name="download" :size="13" /> 导出试卷 <AppIcon name="chevron-down" :size="12" class="caret" />
          </el-button>
          <template #dropdown>
            <el-dropdown-menu>
              <el-dropdown-item class="export-drop-item">
                <a class="drop-link" :href="api.examExportUrl(groupId, activeExam.id, 'bundle', activeVariant)">
                  {{ activeExam.abMode ? 'A/B 卷完整归档包 (.zip)' : '完整归档包 (.zip)' }}
                </a>
              </el-dropdown-item>
              <el-dropdown-item divided class="export-drop-item">
                <a class="drop-link" :href="api.examExportUrl(groupId, activeExam.id, 'student', activeVariant)">
                  {{ activeExam.abMode ? `${activeVariant}卷 · 学生卷 (.docx)` : '学生卷 (.docx)' }}
                </a>
              </el-dropdown-item>
              <el-dropdown-item class="export-drop-item">
                <a class="drop-link" :href="api.examExportUrl(groupId, activeExam.id, 'teacher', activeVariant)">
                  {{ activeExam.abMode ? `${activeVariant}卷 · 答案解析卷 (.docx)` : '答案解析卷 (.docx)' }}
                </a>
              </el-dropdown-item>
              <el-dropdown-item class="export-drop-item">
                <a class="drop-link" :href="api.examExportUrl(groupId, activeExam.id, 'blueprint', activeVariant)">
                  {{ activeExam.abMode ? `${activeVariant}卷 · 双向细目表 (.xlsx)` : '双向细目表 (.xlsx)' }}
                </a>
              </el-dropdown-item>
              <el-dropdown-item divided class="export-drop-item">
                <a class="drop-link" :href="api.examExportUrl(groupId, activeExam.id, 'xuexitong-docx', activeVariant)">
                  {{ activeExam.abMode ? `${activeVariant}卷 · 学习通 Word 智能导入 (.docx)` : '学习通 Word 智能导入 (.docx)' }}
                </a>
              </el-dropdown-item>
              <el-dropdown-item class="export-drop-item">
                <a class="drop-link" :href="api.examExportUrl(groupId, activeExam.id, 'xuexitong-xlsx', activeVariant)">
                  {{ activeExam.abMode ? `${activeVariant}卷 · 学习通导入表格 (.xlsx)` : '学习通导入表格 (.xlsx)' }}
                </a>
              </el-dropdown-item>
              <el-dropdown-item class="export-drop-item">
                <a class="drop-link" :href="api.examExportUrl(groupId, activeExam.id, 'xuexitong-txt', activeVariant)">
                  {{ activeExam.abMode ? `${activeVariant}卷 · 学习通智能导入文本 (.txt)` : '学习通智能导入文本 (.txt)' }}
                </a>
              </el-dropdown-item>
            </el-dropdown-menu>
          </template>
        </el-dropdown>
      </div>
    </div>

    <div class="paper-scroll" data-scroll-key="exams-paper">
      <div class="paper-sheet">
        <!-- 卷头 -->
        <header class="sheet-head">
          <h2 class="sheet-title">
            {{ activeExam.title }}
            <span v-if="activeExam.abMode" class="sheet-variant">（{{ currentVariantObj?.label ?? `${activeVariant}卷` }}）</span>
          </h2>
          <p v-if="activeExam.subtitle" class="sheet-sub">{{ activeExam.subtitle }}</p>
          <div class="sheet-meta num">
            <span>考试形式：{{ activeExam.examMode }}</span>
            <span>考试时长：{{ activeExam.durationMinutes }} 分钟</span>
            <span>满分：{{ currentSummary?.totalScore ?? activeExam.totalScore }} 分</span>
          </div>
          <div v-if="viewMode === 'student'" class="student-line">
            <span>学院：____________</span>
            <span>专业班级：____________</span>
            <span>姓名：__________</span>
            <span>学号：______________</span>
          </div>
        </header>

        <!-- 按题型分大题 -->
        <section v-for="grp in groupedQuestions" :key="grp.type" class="sec-block">
          <div class="sec-head">
            <h3>{{ grp.cnIndex }}、{{ grp.label }}</h3>
            <span class="sec-meta num">共 {{ grp.questions.length }} 题，共 {{ grp.scoreSum }} 分</span>
          </div>

          <article v-for="(q, qi) in grp.questions" :key="q.uid" class="pq">
            <div class="pq-top">
              <div class="pq-head-left">
                <span class="pq-no num">{{ qi + 1 }}.</span>
                <span class="chip chip--outline">{{ shortCourseName(q.chapter) }}</span>
                <span v-for="pt in q.knowledge_points.slice(0, 3)" :key="pt" class="chip">{{ pt }}</span>
              </div>
              <div class="pq-ops">
                <label class="pq-score">
                  <el-input-number
                    :model-value="q.score"
                    :min="0.5"
                    :max="100"
                    :step="0.5"
                    :precision="1"
                    :disabled="mutating"
                    size="small"
                    controls-position="right"
                    @change="(val: number | undefined) => updateQuestionScore(q.uid, val)"
                  />
                  <span>分</span>
                </label>
                <el-button
                  size="small"
                  text
                  :disabled="qi === 0 || mutating"
                  title="上移"
                  @click="moveQuestion(q.uid, 'up')"
                >
                  <AppIcon name="chevron-up" :size="14" />
                </el-button>
                <el-button
                  size="small"
                  text
                  :disabled="qi === grp.questions.length - 1 || mutating"
                  title="下移"
                  @click="moveQuestion(q.uid, 'down')"
                >
                  <AppIcon name="chevron-down" :size="14" />
                </el-button>
                <el-button size="small" text type="primary" :disabled="mutating" @click="openSwap(q)">
                  <AppIcon name="rotate-cw" :size="12" /> 换一题
                </el-button>
                <el-button size="small" text type="danger" :disabled="mutating" @click="removeQuestion(q)">移出</el-button>
              </div>
            </div>

            <p class="pq-stem">{{ q.question }} <span class="pq-inline-score num">（{{ q.score }} 分）</span></p>

            <!-- 选择/判断题选项 -->
            <ul
              v-if="q.type === 'single' || q.type === 'multiple' || q.type === 'judge'"
              class="pq-opts"
              :class="{ 'pq-opts--stack': Object.values(q.options ?? {}).some((v) => String(v ?? '').includes('\n') || String(v ?? '').length > 26) }"
            >
              <li
                v-for="(text, key) in q.options"
                :key="key"
                :class="{ right: viewMode === 'teacher' && isCorrectOption(q, String(key)) }"
              >
                <b>{{ String(key).toUpperCase() }}.</b>
                <span>{{ text }}</span>
                <AppIcon v-if="viewMode === 'teacher' && isCorrectOption(q, String(key))" name="check" :size="13" class="ok-ico" />
              </li>
            </ul>

            <!-- 简答题学生答题留白 -->
            <div v-else-if="q.type === 'short' && viewMode === 'student'" class="student-space">
              <div class="space-line" />
              <div class="space-line" />
              <div class="space-line" />
            </div>

            <!-- 教师视角：参考答案与解析 -->
            <div v-if="viewMode === 'teacher'" class="pq-answer">
              <div v-if="q.type === 'blank'" class="ans-row">
                <span class="ans-label">参考答案</span>
                <span>{{ formatBlankAnswers(q).join('；') }}</span>
              </div>
              <div v-else-if="q.type === 'short'" class="ans-row">
                <span class="ans-label">参考答案</span>
                <span class="ans-pre">{{ formatShortAnswer(q) }}</span>
              </div>
              <div v-if="q.explanation" class="ans-row">
                <span class="ans-label exp">解析</span>
                <span class="ans-pre">{{ q.explanation }}</span>
              </div>
            </div>
          </article>
        </section>
      </div>
    </div>

    <!-- 替换 / 添加题目弹窗 -->
    <el-dialog
      v-model="swapOpen"
      :title="swapMode === 'add' ? `向 ${activeVariant} 卷添加题目` : '替换题目'"
      width="720px"
      append-to-body
    >
      <div class="swap-body">
        <div v-if="swapMode === 'replace' && swapTarget" class="swap-cur">
          <span class="chip chip--outline">{{ TYPE_LABEL[swapTarget.type] }}</span>
          <span class="swap-cur-text">{{ swapTarget.question }}</span>
        </div>
        <div class="swap-controls">
          <el-select v-if="swapMode === 'add'" v-model="addTypeFilter" size="small" style="width: 120px" aria-label="筛选题型">
            <el-option value="" label="全部题型" />
            <el-option value="single" label="单选题" />
            <el-option value="multiple" label="多选题" />
            <el-option value="judge" label="判断题" />
            <el-option value="blank" label="填空题" />
            <el-option value="short" label="简答题" />
          </el-select>
          <span v-if="swapMode === 'add'" class="swap-score-ctl">
            <span class="muted">加入分值</span>
            <el-input-number v-model="addScore" :min="0.5" :max="100" :step="0.5" :precision="1" size="small" controls-position="right" style="width: 88px" />
            <span class="muted">分</span>
          </span>
          <el-input v-model="swapFilter" size="small" placeholder="搜索候选题干、章节或知识点" clearable style="flex: 1; min-width: 180px">
            <template #prefix><AppIcon name="search" :size="13" /></template>
          </el-input>
        </div>
        <div v-if="swapLoading" class="swap-empty muted">加载候选题中…</div>
        <div v-else-if="!filteredCandidates.length" class="swap-empty muted">
          {{ swapMode === 'add' ? '暂无可加入本卷的题库候选题' : '暂无可替换的同题型候选题' }}
          <el-button size="small" text type="primary" @click="router.push('/courses?tab=exercises')">前往习题库补充</el-button>
        </div>
        <div v-else class="swap-list">
          <div v-for="cand in filteredCandidates" :key="`${cand.chapter}::${cand.id}`" class="swap-card">
            <div class="swap-card-top">
              <span v-if="swapMode === 'add'" class="chip chip--accent">{{ TYPE_LABEL[cand.type] ?? cand.type }}</span>
              <span class="chip chip--outline">{{ shortCourseName(cand.chapter) }}</span>
              <span v-if="swapMode === 'replace' && hasSharedPoint(cand)" class="chip chip--ok">同知识点推荐</span>
              <span v-if="cand.usedInOtherVariant" class="chip chip--warn">另一套卷已选用</span>
              <span v-for="pt in cand.knowledge_points.slice(0, 2)" :key="pt" class="chip">{{ pt }}</span>
              <span class="spacer" />
              <el-button size="small" type="primary" plain :loading="mutating" @click="pickCandidate(cand)">
                {{ swapMode === 'add' ? '加入本卷' : '替换' }}
              </el-button>
            </div>
            <p class="swap-stem">{{ cand.question }}</p>
            <ul v-if="(cand.type === 'single' || cand.type === 'multiple') && cand.options && Object.keys(cand.options).length" class="swap-opts">
              <li v-for="(txt, k) in cand.options" :key="k">
                <b>{{ String(k).toUpperCase() }}.</b> {{ txt }}
              </li>
            </ul>
            <div class="swap-ans">
              <span><b>参考答案：</b>{{ candidateAnswerText(cand) }}</span>
              <span v-if="cand.explanation" class="swap-exp"><b>解析：</b>{{ cand.explanation }}</span>
            </div>
          </div>
        </div>
      </div>
    </el-dialog>

    <!-- 编辑卷头弹窗 -->
    <el-dialog v-model="metaOpen" title="编辑卷头信息" width="480px" append-to-body>
      <el-form label-width="84px">
        <el-form-item label="试卷标题">
          <el-input v-model="metaDraft.title" maxlength="80" />
        </el-form-item>
        <el-form-item label="副标题">
          <el-input v-model="metaDraft.subtitle" maxlength="80" placeholder="可选" />
        </el-form-item>
        <el-form-item label="考试形式">
          <el-select v-model="metaDraft.examMode" style="width: 100%">
            <el-option value="闭卷" label="闭卷" />
            <el-option value="开卷" label="开卷" />
            <el-option value="上机" label="上机" />
          </el-select>
        </el-form-item>
        <el-form-item label="考试时长">
          <el-input-number v-model="metaDraft.durationMinutes" :min="15" :max="300" :step="15" controls-position="right" />
          <span class="muted" style="margin-left: 8px">分钟</span>
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="metaOpen = false">取消</el-button>
        <el-button type="primary" :loading="mutating" @click="saveMeta">保存</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
.builder-wrap {
  height: 100%;
  display: flex;
  flex-direction: column;
  overflow: hidden;
}

.builder-scroll {
  flex: 1;
  min-height: 0;
  overflow: auto;
  scrollbar-gutter: stable;
  padding: var(--sp-5) var(--sp-6) var(--sp-6);
}

.builder {
  max-width: 980px;
  margin: 0 auto;
  display: flex;
  flex-direction: column;
  gap: var(--sp-4);
}

.b-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
}

.b-title {
  margin: 0;
  color: var(--text-1);
  font-family: var(--font-serif);
  font-size: 24px;
  font-weight: 600;
  letter-spacing: -0.02em;
}

.b-sub {
  margin: 4px 0 0;
  color: var(--text-3);
  font-size: var(--fs-sm);
}

.card {
  padding: 22px 0;
  border: 0;
  border-top: 1px solid var(--border);
  border-radius: 0;
  background: transparent;
  box-shadow: none;
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.card-head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.card-title {
  margin: 0;
  color: var(--text-1);
  font-size: var(--fs-md);
  font-weight: 700;
}

.card-ops {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}

.form-grid {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 12px 16px;
}

.form-grid :deep(.el-input-number) {
  width: 100%;
}

.form-grid :deep(.el-input-number .el-input__inner) {
  text-align: left;
}

.field {
  display: flex;
  flex-direction: column;
  gap: 5px;
  color: var(--text-2);
  font-size: var(--fs-xs);
  font-weight: 600;
}

.field--wide {
  grid-column: span 3;
}

.field--check {
  justify-content: flex-end;
  padding-bottom: 3px;
}

.card-title-toggle {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 0;
  border: 0;
  background: transparent;
  color: var(--text-2);
  cursor: pointer;
}

.card-title-toggle:hover {
  color: var(--accent);
}

.card-ops :deep(.el-button > span),
.ch-foot :deep(.el-button > span) {
  display: inline-flex;
  align-items: center;
  gap: 4px;
}

.ops-sep {
  width: 1px;
  height: 12px;
  background: var(--border-strong);
  margin: 0 2px;
}

.ch-summary {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
}

.ch-summary-chip {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  max-width: 100%;
  padding: 3px 9px;
  border: 1px solid color-mix(in srgb, var(--accent) 32%, var(--border));
  border-radius: var(--r-chip);
  background: var(--accent-weak);
  color: var(--text-1);
  font-size: var(--fs-xs);
  cursor: pointer;
  transition: border-color var(--dur-fast), background-color var(--dur-fast);
}

.ch-summary-chip:hover {
  border-color: var(--accent);
  background: var(--accent-weak);
}

.ch-summary-name {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.ch-summary-w {
  color: var(--accent);
  font-weight: 600;
}

.ch-foot {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  gap: 10px;
  padding-top: 2px;
}

.ch-grid {
  display: flex;
  flex-direction: column;
  border-top: 1px solid var(--border);
}

.ch-item {
  display: flex;
  align-items: center;
  gap: 16px;
  min-height: 46px;
  padding: 8px 10px;
  border: 0;
  border-bottom: 1px solid var(--border);
  border-radius: 0;
  background: transparent;
  cursor: pointer;
  user-select: none;
  transition: background-color var(--dur-fast);
}

.ch-item:last-child {
  border-bottom: 0;
}

.ch-item:hover {
  background: var(--bg-elevated);
}

.ch-item.on {
  background: color-mix(in srgb, var(--accent) 4%, transparent);
}

.ch-item.on:hover {
  background: color-mix(in srgb, var(--accent) 7%, transparent);
}

.ch-main {
  flex: 1 1 200px;
  display: flex;
  align-items: center;
  gap: 10px;
  min-width: 0;
}

.ch-name {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--text-2);
  font-size: var(--fs-sm);
  font-weight: 500;
}

.ch-item.on .ch-name {
  color: var(--text-1);
  font-weight: 600;
}

.ch-meta {
  flex: 0 0 auto;
  color: var(--text-3);
  font-size: var(--fs-xs);
  white-space: nowrap;
}

.ch-weight {
  flex: 0 0 auto;
  display: inline-flex;
  align-items: center;
  gap: 6px;
  color: var(--text-3);
  font-size: var(--fs-xs);
  transition: opacity var(--dur-fast);
}

.ch-weight.hidden {
  opacity: 0;
  pointer-events: none;
}

.ch-weight :deep(.el-input-number) {
  width: 52px;
}

.ch-weight :deep(.el-input__wrapper) {
  padding-inline: 8px;
}

.ch-weight :deep(.el-input__inner) {
  text-align: center;
}

@media (max-width: 720px) {
  .ch-item {
    flex-wrap: wrap;
    gap: 6px 12px;
    padding: 10px 6px;
  }

  .ch-meta {
    padding-left: 24px;
  }
}

.score-pill {
  padding: 2px 9px;
  border-radius: var(--r-chip);
  font-size: var(--fs-xs);
  font-weight: 600;
}

.score-pill.ok {
  background: var(--ok-weak);
  color: var(--ok);
}

.score-pill.warn {
  background: var(--warn-weak);
  color: var(--warn);
}

.bp-table {
  width: 100%;
  table-layout: fixed;
  border-collapse: collapse;
  font-size: var(--fs-sm);
}

.bp-table th {
  padding: 8px 10px;
  border-bottom: 1px solid var(--border);
  text-align: left;
  color: var(--text-3);
  font-size: var(--fs-xs);
  font-weight: 600;
}

.bp-table th:nth-child(1) { width: 11%; }
.bp-table th:nth-child(2) { width: 16%; }
.bp-table th:nth-child(3) { width: 16%; }
.bp-table th:nth-child(4) { width: 13%; }
.bp-table th:nth-child(5) { width: 14%; }
.bp-table th:nth-child(6) { width: 14%; }
.bp-table th:nth-child(7) { width: 16%; }

.bp-table td {
  height: 44px;
  padding: 6px 10px;
  border-bottom: 1px solid var(--border);
  color: var(--text-2);
  vertical-align: middle;
}

.bp-table :deep(.el-input-number) {
  width: 80px;
}

.bp-table :deep(.el-input__inner) {
  text-align: left;
}

.bp-type {
  color: var(--text-1);
  font-weight: 600;
}

.bp-sub {
  color: var(--text-1);
  font-weight: 600;
}

.bp-foot {
  flex: 0 0 auto;
  min-height: 54px;
  display: flex;
  align-items: center;
  border-top: 1px solid var(--border);
  background: var(--bg-app);
  padding: 10px var(--sp-6);
}

.bp-foot-inner {
  width: 100%;
  max-width: 980px;
  margin: 0 auto;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
}

.bp-foot-left {
  font-size: var(--fs-xs);
}

.shortage-note {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  color: var(--warn);
  font-weight: 600;
}

.ready-note {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  color: var(--ok);
  font-weight: 600;
}

.bp-foot-ops {
  display: inline-flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}

.bp-foot-ops .el-button + .el-button {
  margin-left: 0;
}

.fill-banner {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 8px 12px;
  padding: 9px 12px;
  border: 1px solid color-mix(in srgb, var(--accent) 28%, var(--border));
  border-radius: var(--r-panel);
  background: color-mix(in srgb, var(--accent-weak) 55%, var(--bg-surface));
  color: var(--text-1);
  font-size: var(--fs-sm);
}

.fill-banner-main {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  min-width: 0;
}

.fill-ico {
  flex: 0 0 auto;
  color: var(--accent);
}

.fill-banner-ops {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}

.fill-close {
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

.fill-close:hover {
  background: var(--bg-subtle);
  color: var(--text-1);
}

/* ------------------------------------------------------------ 卷面预览 */

.paper-wrap {
  display: flex;
  flex-direction: column;
  height: 100%;
  min-height: 0;
  padding: 0;
  gap: 0;
}

.paper-bar {
  flex: 0 0 auto;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 8px 12px;
  padding: 10px 24px;
  border: 0;
  border-bottom: 1px solid var(--border);
  border-radius: 0;
  background: var(--bg-app);
  box-shadow: none;
}

.paper-bar-left,
.paper-bar-ops {
  display: inline-flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}

.paper-bar-ops .el-button + .el-button {
  margin-left: 0;
}

.stat-pill {
  padding: 2px 9px;
  border: 0;
  border-radius: var(--r-chip);
  background: var(--bg-elevated);
  color: var(--text-2);
  font-size: var(--fs-xs);
}

.seg {
  display: inline-flex;
  align-items: center;
  padding: 2px;
  border: 1px solid var(--border);
  border-radius: var(--r-btn);
  background: var(--bg-elevated);
  align-self: flex-start;
}

.seg button {
  padding: 3px 11px;
  border: 0;
  border-radius: var(--r-chip);
  background: transparent;
  color: var(--text-2);
  font-size: var(--fs-sm);
  font-weight: 500;
  line-height: 20px;
  cursor: pointer;
  white-space: nowrap;
  transition: background-color var(--dur-fast), color var(--dur-fast);
}

.seg button:hover {
  color: var(--text-1);
}

.seg button.on {
  background: var(--bg-surface);
  color: var(--accent);
  font-weight: 600;
  box-shadow: var(--shadow-1);
}

.paper-scroll {
  flex: 1;
  min-height: 0;
  overflow: auto;
  padding-right: 4px;
}

.paper-sheet {
  max-width: 920px;
  margin: 0 auto;
  padding: 28px 36px 48px;
  border: 0;
  border-radius: 0;
  background: transparent;
  box-shadow: none;
}

.sheet-head {
  text-align: center;
  padding-bottom: 18px;
  margin-bottom: 22px;
  border-bottom: 1.5px solid var(--border-strong);
}

.sheet-title {
  margin: 0;
  color: var(--text-1);
  font-family: var(--font-serif);
  font-size: 22px;
  font-weight: 600;
}

.sheet-variant {
  color: var(--accent);
}

.sheet-sub {
  margin: 6px 0 0;
  color: var(--text-2);
  font-size: var(--fs-md);
}

.sheet-meta {
  display: flex;
  flex-wrap: wrap;
  justify-content: center;
  gap: 18px;
  margin-top: 10px;
  color: var(--text-2);
  font-size: var(--fs-sm);
}

.student-line {
  display: flex;
  flex-wrap: wrap;
  justify-content: center;
  gap: 16px;
  margin-top: 14px;
  padding-top: 12px;
  border-top: 1px dashed var(--border);
  color: var(--text-2);
  font-size: var(--fs-sm);
}

.sec-block + .sec-block {
  margin-top: 24px;
}

.sec-head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 10px;
  padding-bottom: 8px;
  margin-bottom: 10px;
  border-bottom: 1px solid var(--border);
}

.sec-head h3 {
  margin: 0;
  color: var(--text-1);
  font-size: var(--fs-emph);
  font-weight: 700;
}

.sec-meta {
  color: var(--text-3);
  font-size: var(--fs-xs);
}

.pq {
  padding: 16px 0;
  border: 0;
  border-bottom: 1px solid var(--border);
  border-radius: 0;
  background: transparent;
  margin-bottom: 0;
}

.pq-top {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 6px 10px;
  margin-bottom: 8px;
}

.pq-head-left {
  display: inline-flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
}

.pq-no {
  font-weight: 700;
  color: var(--text-1);
}

.pq-ops {
  display: inline-flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 2px;
}

.pq-ops .el-button + .el-button {
  margin-left: 0;
}

.pq-score {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  margin-right: 4px;
  color: var(--text-2);
  font-size: var(--fs-xs);
}

.pq-score :deep(.el-input-number) {
  width: 72px;
}

.pq-stem {
  margin: 0 0 10px;
  color: var(--text-1);
  font-size: var(--fs-md);
  font-weight: 500;
  line-height: 1.65;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}

.pq-inline-score {
  color: var(--text-3);
  font-size: var(--fs-sm);
  font-weight: 400;
}

.pq-opts {
  margin: 0;
  padding: 0;
  list-style: none;
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 6px 12px;
}

.pq-opts--stack {
  grid-template-columns: minmax(0, 1fr);
}

.pq-opts li {
  display: flex;
  align-items: flex-start;
  gap: 6px;
  min-width: 0;
  padding: 6px 10px;
  border: 1px solid var(--border);
  border-radius: var(--r-btn);
  background: var(--bg-surface);
  color: var(--text-2);
  font-size: var(--fs-sm);
  line-height: 1.55;
}

.pq-opts li span {
  flex: 1;
  min-width: 0;
  white-space: pre-wrap;
  word-break: break-word;
  overflow-wrap: anywhere;
}

.pq-opts li.right {
  border-color: color-mix(in srgb, var(--ok) 40%, transparent);
  background: var(--ok-weak);
  color: var(--ok);
  font-weight: 600;
}

.ok-ico {
  margin-left: auto;
  flex: 0 0 auto;
  margin-top: 3px;
}

.student-space {
  display: flex;
  flex-direction: column;
  gap: 20px;
  padding: 12px 4px 8px;
}

.space-line {
  border-bottom: 1px dashed var(--border-strong);
  height: 1px;
}

.pq-answer {
  margin-top: 10px;
  padding: 8px 12px;
  border-radius: var(--r-btn);
  border: 1px solid var(--border);
  background: var(--bg-surface);
  display: flex;
  flex-direction: column;
  gap: 6px;
  font-size: var(--fs-sm);
  color: var(--text-2);
  line-height: 1.6;
}

.ans-row {
  display: flex;
  align-items: flex-start;
  gap: 8px;
}

.ans-label {
  flex: 0 0 auto;
  padding: 1px 6px;
  border-radius: var(--r-xs);
  background: var(--ok-weak);
  color: var(--ok);
  font-size: var(--fs-xs);
  font-weight: 700;
}

.ans-label.exp {
  background: var(--accent-weak);
  color: var(--accent);
}

.ans-pre {
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}

/* ------------------------------------------------------------ 换题弹窗 */

.swap-body {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.swap-cur {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  padding: 10px 12px;
  border-radius: var(--r-panel);
  background: var(--bg-app);
  border: 1px solid var(--border);
  font-size: var(--fs-sm);
  color: var(--text-1);
}

.swap-cur-text {
  line-height: 1.5;
}

.swap-empty {
  padding: 24px 0;
  text-align: center;
  font-size: var(--fs-sm);
}

.swap-list {
  max-height: 380px;
  overflow-y: auto;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.swap-card {
  padding: 10px 12px;
  border: 1px solid var(--border);
  border-radius: var(--r-panel);
  background: var(--bg-surface);
}

.swap-card-top {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  margin-bottom: 6px;
}

.swap-stem {
  margin: 0;
  color: var(--text-1);
  font-size: var(--fs-sm);
  line-height: 1.55;
}

.swap-controls {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}

.swap-score-ctl {
  display: inline-flex;
  align-items: center;
  gap: 5px;
}

.swap-opts {
  margin: 6px 0 0;
  padding: 0;
  list-style: none;
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 3px 12px;
  color: var(--text-2);
  font-size: var(--fs-xs);
  line-height: 1.5;
}

.swap-ans {
  margin-top: 6px;
  padding-top: 6px;
  border-top: 1px dashed var(--border);
  display: flex;
  flex-direction: column;
  gap: 2px;
  color: var(--text-2);
  font-size: var(--fs-xs);
  line-height: 1.5;
}

.swap-exp {
  color: var(--text-3);
}

.caret {
  margin-left: 4px;
}

.paid {
  margin-left: 3px;
  padding: 0;
  background: transparent;
  color: currentColor;
  opacity: 0.82;
  font-size: 11px;
  font-weight: 400;
  font-style: normal;
  line-height: 1;
}

.muted {
  color: var(--text-3);
  font-size: var(--fs-xs);
}

@media (max-width: 860px) {
  .form-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
  .field--wide {
    grid-column: span 2;
  }
  .pq-opts {
    grid-template-columns: 1fr;
  }
}
</style>
