<script setup lang="ts">
/** 课程页：一门课程装几章课件（一章 = 一个 PPT），讲义、习题、播放都在课程里面。
 *
 *  课程列表和「新建课程」在左侧导航里（`IconRail.vue`）。
 *  左栏是当前课程的章 → 节 → 知识点 → 页码（`components/course/CourseTree.vue`），右边四栏：
 *  - 课件：PPT 预览与播放（原来的「播放器」页）；
 *  - 习题：按课程管理，右侧并排课件预览（原来的「习题」页）；
 *  - 知识图谱：课程 → 章 → 节 → 知识点（环形 / 树形），点知识点看讲到它的 PPT 页和考它的习题；
 *  - 概览：这一章的统计、生成、输出文件、时长分配、分页明细……（原来的整个课程页）。
 *  当前栏写在地址里（`?tab=`），`?focus=generate` 打开概览并滚到「生成」卡，
 *  `?import=<课程 id>` 打开导入对话框（左侧导航里课程的右键菜单「导入课件…」）。
 *  老师提的：课程应该是大课程，不应该直接是每一个 PPT。
 */
import { computed, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'

import AppIcon from '@/components/AppIcon.vue'
import EmptyState from '@/components/EmptyState.vue'
import ImportCoursewareDialog from '@/components/ImportCoursewareDialog.vue'
import ShellPage from '@/components/ShellPage.vue'
import ChapterOverview from '@/components/course/ChapterOverview.vue'
import CourseTree from '@/components/course/CourseTree.vue'
import ExamSidebar from '@/components/course/ExamSidebar.vue'
import ExamsPane from '@/components/course/ExamsPane.vue'
import ExercisesPane from '@/components/course/ExercisesPane.vue'
import GraphPane from '@/components/course/GraphPane.vue'
import SlidesPane from '@/components/course/SlidesPane.vue'
import { API_BASE, ApiError, api, type ExamInventory, type ExamItem, type ImportResult } from '@/api/client'
import { isDesktop } from '@/lib/desktop'
import { ensureRenderer } from '@/lib/renderer'
import { UNASSIGNED, useLiveStore, type ChapterItem } from '@/stores/live'
import { useProviderStore } from '@/stores/providers'

const live = useLiveStore()
const providers = useProviderStore()
const route = useRoute()
const router = useRouter()

type Tab = 'slides' | 'exercises' | 'exams' | 'graph' | 'overview'
const TABS: { id: Tab; label: string; icon: string }[] = [
  { id: 'overview', label: '概览', icon: 'gauge' },
  { id: 'slides', label: '课件', icon: 'presentation' },
  { id: 'exercises', label: '习题', icon: 'graduation' },
  { id: 'exams', label: '试卷', icon: 'file' },
  { id: 'graph', label: '知识图谱', icon: 'network' },
]
const TAB_KEY = 'ta.courseTab'
const TREE_OPEN_KEY = 'ta.courseTreeOpen'

function loadSideOpen(): boolean {
  try {
    return localStorage.getItem(TREE_OPEN_KEY) !== 'false'
  } catch {
    return true
  }
}

const sideOpen = ref(loadSideOpen())
/** 试卷页在无试卷时临时收起左栏（不覆盖用户偏好，有试卷时自动恢复） */
const autoCollapsedExamEmpty = ref(false)

function toggleSide() {
  autoCollapsedExamEmpty.value = false
  sideOpen.value = !sideOpen.value
  try {
    localStorage.setItem(TREE_OPEN_KEY, String(sideOpen.value))
  } catch {
    /* 存不了不影响使用 */
  }
}

const tab = computed<Tab>(() => {
  if (route.query.focus === 'generate') return 'overview'
  const value = String(route.query.tab ?? '')
  return TABS.some((t) => t.id === value) ? (value as Tab) : 'overview'
})

function setTab(next: Tab) {
  try {
    localStorage.setItem(TAB_KEY, next)
  } catch {
    /* 存不了不影响使用 */
  }
  const { play: _play, focus: _focus, ...rest } = route.query
  if (tab.value === next) return
  void router.push({ query: { ...rest, tab: next } })
}

/* ------------------------------------------------------------ 选中的章 */

/** 选中的是还没生成的章：右边给生成按钮（生成过的章就是 live.currentId） */
const pendingId = ref('')
const group = computed(() => live.currentGroup)
const pending = computed<ChapterItem | null>(() => {
  if (!pendingId.value) return null
  return group.value?.chapters.find((c) => c.id === pendingId.value && !c.summary) ?? null
})
const selectedId = computed(() => (pending.value ? pending.value.id : live.currentId))
/** 当前这一章在不在当前课程里（从别处换过课程时可能还没跟上） */
const chapterInGroup = computed(() => Boolean(group.value?.chapters.some((c) => c.id === live.currentId && c.summary)))

function pick(chapter: ChapterItem) {
  if (chapter.summary) {
    pendingId.value = ''
    if (chapter.id !== live.currentId) void live.selectCourse(chapter.id)
  } else {
    pendingId.value = chapter.id
  }
}

// 当前正在看的未生成章刚刚后台渲染/生成出产物：立刻接管选中，不要跳回课程第 1 章
watch(
  () => [pendingId.value, group.value?.chapters.map((c) => `${c.id}:${c.summary ? 1 : 0}`).join('|')] as const,
  ([pid]) => {
    if (!pid) return
    const ready = group.value?.chapters.find((c) => c.id === pid && Boolean(c.summary))
    if (ready) {
      pendingId.value = ''
      if (live.currentId !== ready.id) void live.selectCourse(ready.id)
    }
  },
)

// 当前课程里没有当前这一章：选这门课的第一章（生成过的优先）
watch(
  () => [group.value?.id, group.value?.chapters.length, live.currentId] as const,
  () => {
    const g = group.value
    if (!g || pending.value || chapterInGroup.value) return
    const first = g.chapters.find((c) => c.summary)
    if (first) void live.selectCourse(first.id)
    else if (g.chapters[0]) pendingId.value = g.chapters[0].id
  },
  { immediate: true },
)

// 从标题栏、搜索换了章：不再停在未生成的那一章上
watch(
  () => live.currentId,
  () => {
    if (pendingId.value && live.groupOf(live.currentId)?.id === group.value?.id) pendingId.value = ''
  },
)

// 从左侧导航课程子目录（或拖入导入后）点击具体章节（含已生成与未生成）
watch(
  () => [route.query.chapter, group.value?.id, live.groups.length] as const,
  ([cid]) => {
    if (typeof cid !== 'string' || !cid) return
    const owner = live.groupOf(cid)
    if (owner && owner.id !== group.value?.id) void live.selectGroup(owner.id)
    const chapter = (owner ?? group.value)?.chapters.find((c) => c.id === cid)
    if (!chapter) return
    pick(chapter)
    const { chapter: _chapter, ...rest } = route.query
    void router.replace({ query: rest })
  },
  { immediate: true },
)

/* ------------------------------------------------------------ 课件栏：知识点跳转、播放 */

const jump = ref<{ page: number; pointTitle?: string; playVideo?: boolean } | null>(null)
/** 课件栏当前停在第几页（左栏高亮它所在的知识点） */
const currentPage = ref(0)

function goSection(target: number | { page: number; pointTitle?: string; playVideo?: boolean }) {
  jump.value = typeof target === 'number' ? { page: target } : { ...target }
  if (tab.value !== 'slides') setTab('slides')
}

/** 右键菜单「播放」：`?play=1` 进来，课件栏开始放，然后把参数去掉 */
const autoplay = ref(false)
watch(
  () => route.query.play,
  (value) => {
    if (value !== '1') return
    autoplay.value = true
    const { play: _play, ...rest } = route.query
    void router.replace({ query: { ...rest, tab: 'slides' } })
  },
  { immediate: true },
)

/* ------------------------------------------------------------ 导入、刷新 */

const importOpen = ref(false)
const importCourse = ref('')

function openImport(groupId?: string) {
  importCourse.value = groupId ?? (group.value && !group.value.virtual ? group.value.id : '')
  importOpen.value = true
}

// 左侧导航「导入课件…」：`?import=<课程 id>`（未归类是 `-`），打开对话框后把参数去掉
watch(
  () => route.query.import,
  (value) => {
    if (typeof value !== 'string' || !value) return
    openImport(value === '-' ? '' : value)
    const { import: _import, ...rest } = route.query
    void router.replace({ query: rest })
  },
  { immediate: true },
)

async function onImported(result: ImportResult) {
  await live.connect()
  const first = (result.files ?? [result])[0]
  const stem = first.chapterId || first.name.replace(/\.(pptx?|pdf)$/i, '')
  const placed = result.catalogCourse?.id ?? (live.groupOf(stem)?.id ?? UNASSIGNED)
  await live.selectGroup(placed)
  const chapter = live.groupOf(stem)?.chapters.find((c) => c.id === stem)
  if (chapter) pick(chapter)
  // 导入完直接切到「课件」栏，无需先生成讲义就能直接浏览 PPT 画面
  if (tab.value !== 'slides') setTab('slides')
}

async function rescan() {
  await live.connect()
  ElMessage.success(live.online ? `已刷新：${live.catalog.courses.length} 门课程` : `本机服务未连接（${API_BASE}）`)
}

const offlineHint = computed(() =>
  isDesktop ? '请关闭 Lectio 后重新打开' : live.error && live.error !== '本机服务未连接' ? live.error : undefined,
)

/* ------------------------------------------------------------ 未生成的章 */

const pendingScope = ref<'chapter' | 'course'>('chapter')
const pendingGroupChapterCount = computed(() => live.currentGroup?.chapters.length ?? 0)
const isPendingBatch = computed(() => pendingGroupChapterCount.value > 1 && pendingScope.value === 'course')
const pendingScopeBatchLabel = computed(() =>
  live.currentGroup?.virtual ? `全部未归类 · ${pendingGroupChapterCount.value} 章` : `全课程 · ${pendingGroupChapterCount.value} 章`,
)
const groupHasGenerated = computed(() => Boolean(group.value?.chapters.some((c) => Boolean(c.summary))))

watch(
  () => [pendingGroupChapterCount.value, group.value?.id] as const,
  ([count]) => {
    if (count <= 1) pendingScope.value = 'chapter'
    else pendingScope.value = 'chapter'
  },
)

/** 始终针对「指定单章」发起生成（供目录树右键菜单等单章入口使用，绝不受待生成页全课程开关污染） */
async function runPendingChapter(chapter: ChapterItem, kind: 'full' | 'notes' | 'render') {
  if (live.starting) return
  const file = chapter.imported
  if (!file) return
  if (kind === 'full' && providers.ttsProblem) {
    ElMessage.warning(`${providers.ttsProblem}，请先在「设置 → 模型服务」中配置语音合成`)
    return
  }
  if (!(await ensureRenderer(kind, file.path))) return
  const job = await live.startJob({
    kind,
    ppt: file.path,
    // 按知识点分段（sectionLevel = 4）不限整章时长，不传 chapterMinutes
    sectionLevel: kind !== 'render' ? 4 : undefined,
    sectionMinutes: kind !== 'render' ? 3 : undefined,
    qualityCheck: kind !== 'render' ? false : undefined,
    voice: kind === 'full' ? providers.defaultVoice : undefined,
    noChapterVideo: kind === 'full' ? true : undefined,
  })
  if (!job) {
    ElMessage.error(live.error || '任务启动失败')
    return
  }
  ElMessage.success(kind === 'render' ? `已开始解析并渲染画面：${file.name}` : `已开始生成：${file.name}`)
}

async function runPending(chapter: ChapterItem, kind: 'full' | 'notes' | 'render') {
  if (live.starting) return
  if (isPendingBatch.value && kind !== 'render' && live.currentGroup) {
    if (kind === 'full' && providers.ttsProblem) {
      ElMessage.warning(`${providers.ttsProblem}，请先在「设置 → 模型服务」中配置语音合成`)
      return
    }
    const chapters = live.currentGroup.chapters
    const probePath =
      chapters.find((ch) => /\.pptx?$/i.test(ch.imported?.path || ''))?.imported?.path ||
      chapters.find((ch) => ch.imported?.path)?.imported?.path ||
      ''
    if (probePath && !(await ensureRenderer(kind, probePath))) return
    const batch = await live.startBatchJob(live.currentGroup.id, {
      kind,
      sectionLevel: 4,
      sectionMinutes: 3,
      qualityCheck: false,
      voice: kind === 'full' ? providers.defaultVoice : undefined,
      noChapterVideo: kind === 'full' ? true : undefined,
    })
    if (!batch) {
      ElMessage.error(live.error || '批量任务启动失败')
      return
    }
    ElMessage.success(`已开始批量生成：共 ${batch.total} 章`)
    return
  }
  await runPendingChapter(chapter, kind)
}

async function removePending(chapter: ChapterItem) {
  const file = chapter.imported
  if (!file) return
  try {
    await ElMessageBox.confirm(`将移除导入的「${file.name}」。`, '移除课件', {
      confirmButtonText: '移除',
      cancelButtonText: '取消',
      type: 'warning',
      confirmButtonClass: 'el-button--danger',
    })
  } catch {
    return
  }
  try {
    await api.deleteImported(file.name)
    pendingId.value = ''
    await live.connect()
    ElMessage.success('已移除')
  } catch (error) {
    ElMessage.error(`移除失败：${error instanceof ApiError ? error.message : String(error)}`)
  }
}

/** 未生成的章正在跑任务（解析并渲染画面、生成讲义）：显示进度 */
const pendingJob = computed(() =>
  pending.value
    ? live.jobs.find((j) => (j.status === 'running' || j.status === 'queued') && j.courseId === pending.value?.id)
    : undefined,
)
const pendingRenderQueued = computed(() => Boolean(pending.value && live.isRenderPending(pending.value.id)))

/* ------------------------------------------------------------ 课程试卷（tab === 'exams'） */

const exams = ref<ExamItem[]>([])
const examInventory = ref<ExamInventory | null>(null)
const examLoading = ref(false)
const selectedExamId = ref('')
const examCreating = ref(false)

async function loadExams() {
  const g = group.value
  if (!live.online || !g) {
    exams.value = []
    examInventory.value = null
    return
  }
  const gid = g.virtual ? '__unassigned' : g.id
  examLoading.value = true
  try {
    const res = await api.exams(gid)
    exams.value = res.exams
    examInventory.value = res.inventory
    if (res.exams.length) {
      if (!res.exams.some((e) => e.id === selectedExamId.value)) {
        selectedExamId.value = res.exams[0].id
      }
      if (autoCollapsedExamEmpty.value) {
        autoCollapsedExamEmpty.value = false
        sideOpen.value = true
      }
    } else {
      selectedExamId.value = ''
      examCreating.value = true
      if (tab.value === 'exams' && sideOpen.value) {
        sideOpen.value = false
        autoCollapsedExamEmpty.value = true
      }
    }
  } catch (error) {
    ElMessage.error(`读取试卷失败：${error instanceof ApiError ? error.message : String(error)}`)
  } finally {
    examLoading.value = false
  }
}

watch(
  () => [tab.value, group.value?.id, live.online, live.exerciseVersion] as const,
  ([t, gid, online]) => {
    if (t === 'exams' && gid && online) {
      void loadExams()
    }
  },
  { immediate: true },
)

function selectExam(examId: string) {
  examCreating.value = false
  selectedExamId.value = examId
}

function startCreateExam() {
  examCreating.value = true
}

function onExamCreated(exam: ExamItem, list: ExamItem[], inventory: ExamInventory) {
  exams.value = list
  examInventory.value = inventory
  selectedExamId.value = exam.id
  examCreating.value = false
  if ((autoCollapsedExamEmpty.value || list.length === 1) && list.length > 0) {
    autoCollapsedExamEmpty.value = false
    sideOpen.value = true
  }
}

function onExamUpdated(exam: ExamItem, list: ExamItem[]) {
  exams.value = list
  selectedExamId.value = exam.id
}

async function onExamDelete(exam: ExamItem) {
  const g = group.value
  if (!g) return
  const gid = g.virtual ? '__unassigned' : g.id
  try {
    const res = await api.updateExam(gid, exam.id, { delete: true })
    exams.value = res.exams
    if (selectedExamId.value === exam.id) {
      selectedExamId.value = res.exams[0]?.id ?? ''
      if (!res.exams.length) examCreating.value = true
    }
    ElMessage.success('已删除试卷')
  } catch (error) {
    ElMessage.error(`删除失败：${error instanceof ApiError ? error.message : String(error)}`)
  }
}

/* ------------------------------------------------------------ 概览栏 */

onMounted(() => {
  if (live.status === 'idle' || live.status === 'offline') void live.connect()
})

const pageTitle = computed(() => (live.online && group.value ? group.value.name : '课程'))
const hasAnything = computed(() => live.groups.length > 0)
/** 课件栏已加载真实章时：章节目录收进 SlidesPane 左侧悬浮引导条，不再常驻 ShellPage 左栏 */
const showWorkspaceTabs = computed(
  () =>
    live.online &&
    hasAnything.value &&
    Boolean(group.value?.chapters.length) &&
    !pending.value &&
    Boolean(live.currentCourse) &&
    chapterInGroup.value,
)
const slidesImmersive = computed(() => showWorkspaceTabs.value && tab.value === 'slides')
/** 仅「试卷」和尚未进入沉浸课件页的「课件」保留 ShellPage 左侧栏；概览/习题/知识图谱全宽显示 */
const showSidePanel = computed(() => tab.value === 'exams' || (tab.value === 'slides' && !slidesImmersive.value))

watch(tab, (t) => {
  if (t !== 'exams' && autoCollapsedExamEmpty.value) {
    autoCollapsedExamEmpty.value = false
    sideOpen.value = loadSideOpen()
  }
})
const activeExamTitle = computed(() => {
  if (examCreating.value) return '新建试卷'
  return exams.value.find((e) => e.id === selectedExamId.value)?.title ?? '试卷'
})
const pageSub = computed(() => {
  if (!live.online) return '本机服务未连接'
  if (tab.value === 'exams' && group.value) return activeExamTitle.value
  if (tab.value === 'graph') return '知识图谱'
  if (pending.value) return pending.value.id.replace(/\.(pptx?|pdf)$/i, '')
  if (live.currentCourse && chapterInGroup.value) {
    const chName = live.currentCourse.title.replace(/\.(pptx?|pdf)$/i, '')
    return chName !== pageTitle.value ? chName : ''
  }
  return ''
})
const activeGroupChapters = computed(() => group.value?.chapters ?? [])
function switchGroupFromHead(groupId: string) {
  if (!groupId || groupId === group.value?.id) return
  void live.selectGroup(groupId)
}
function switchChapterFromHead(chapterId: string) {
  const ch = activeGroupChapters.value.find((c) => c.id === chapterId)
  if (ch) pick(ch)
}

</script>

<template>
  <ShellPage :title="pageTitle" :sub="pageSub" :side-collapsed="!sideOpen" flush>
    <template v-if="live.online && hasAnything && group" #head-title>
      <el-dropdown v-if="live.groups.length > 1" trigger="click" placement="bottom-start" @command="switchGroupFromHead">
        <button type="button" class="ws-head-pick ws-head-pick--course" :title="`切换课程：${pageTitle}`">
          <span class="ws-head-pick-txt">{{ pageTitle }}</span>
          <AppIcon name="chevron-down" :size="14" class="ws-head-pick-ico" />
        </button>
        <template #dropdown>
          <el-dropdown-menu>
            <el-dropdown-item
              v-for="g in live.groups"
              :key="g.id"
              :command="g.id"
              :class="{ 'is-active-item': g.id === group.id }"
            >
              <span>{{ g.name }}</span>
              <span class="muted num" style="margin-left: 10px">{{ g.chapters.length }} 章</span>
            </el-dropdown-item>
          </el-dropdown-menu>
        </template>
      </el-dropdown>
      <h1 v-else :title="pageTitle">{{ pageTitle }}</h1>

      <template v-if="activeGroupChapters.length > 1 && tab !== 'exams' && tab !== 'graph' && tab !== 'exercises'">
        <span class="ws-head-sep" aria-hidden="true">/</span>
        <el-dropdown trigger="click" placement="bottom-start" @command="switchChapterFromHead">
          <button type="button" class="ws-head-pick ws-head-pick--chapter" :title="pageSub ? `切换章节：${pageSub}` : '切换章节'">
            <span class="ws-head-pick-txt">{{ pageSub || '选择章节' }}</span>
            <AppIcon name="chevron-down" :size="13" class="ws-head-pick-ico" />
          </button>
          <template #dropdown>
            <el-dropdown-menu>
              <el-dropdown-item
                v-for="ch in activeGroupChapters"
                :key="ch.id"
                :command="ch.id"
                :class="{ 'is-active-item': ch.id === selectedId }"
              >
                <span>{{ (ch.summary?.title || ch.id).replace(/\.(pptx?|pdf)$/i, '') }}</span>
                <span v-if="!ch.summary" class="muted" style="margin-left: 8px; font-size: 11px">未生成</span>
              </el-dropdown-item>
            </el-dropdown-menu>
          </template>
        </el-dropdown>
      </template>
      <template v-else-if="pageSub">
        <span class="ws-head-sep" aria-hidden="true">/</span>
        <span class="ws-head-sub" :title="pageSub">{{ pageSub }}</span>
      </template>
    </template>

    <template v-if="live.online && hasAnything && showSidePanel" #head-lead>
      <button
        type="button"
        class="side-toggle"
        :class="{ on: sideOpen, 'side-toggle--labeled': tab === 'exams' }"
        :aria-expanded="sideOpen"
        :title="tab === 'exams' ? (sideOpen ? '收起试卷清单' : '展开试卷清单') : (sideOpen ? '收起章节目录' : '展开章节目录')"
        @click="toggleSide"
      >
        <AppIcon name="panel" :size="15" />
        <span v-if="tab === 'exams'">试卷清单<template v-if="exams.length"> · {{ exams.length }}</template></span>
      </button>
    </template>

    <template v-if="live.online && hasAnything && Boolean(group?.chapters.length)" #head-center>
      <nav class="ws-tabs" aria-label="课程视图">
        <button
          v-for="t in TABS"
          :key="t.id"
          type="button"
          class="ws-tab"
          :class="{ on: tab === t.id }"
          @click="setTab(t.id)"
        >
          {{ t.label }}
        </button>
      </nav>
    </template>

    <ImportCoursewareDialog v-model="importOpen" :course="importCourse" @imported="onImported" />

    <template v-if="live.online && hasAnything && showSidePanel" #side>
      <ExamSidebar
        v-if="tab === 'exams'"
        :exams="exams"
        :selected-id="selectedExamId"
        :creating="examCreating"
        :loading="examLoading"
        @select="selectExam"
        @create="startCreateExam"
        @delete="onExamDelete"
        @collapse="toggleSide"
      />
      <CourseTree
        v-else
        :selected="pending || chapterInGroup ? selectedId : ''"
        :page="tab === 'slides' ? currentPage : 0"
        @pick="pick"
        @page="goSection"
        @import="openImport()"
        @run="runPending"
        @remove="removePending"
        @collapse="toggleSide"
      />
    </template>

    <EmptyState v-if="!live.online" icon="server" title="本机服务未连接" :hint="offlineHint">
      <el-button size="small" type="primary" @click="rescan">重新连接</el-button>
    </EmptyState>

    <EmptyState v-else-if="!hasAnything" icon="upload" title="暂无课件">
      <el-button size="small" type="primary" @click="openImport()">导入课件</el-button>
    </EmptyState>

    <EmptyState v-else-if="!group?.chapters.length" icon="upload" title="本课程暂无课件">
      <el-button size="small" type="primary" @click="openImport()">导入课件</el-button>
    </EmptyState>

    <div v-else-if="tab === 'exams' && group" class="ws">
      <div class="ws-pane ws-pane--exams">
        <ExamsPane
          :group-id="group.virtual ? '__unassigned' : group.id"
          :group-name="group.name"
          :exams="exams"
          :selected-id="selectedExamId"
          :creating="examCreating"
          :inventory="examInventory"
          @created="onExamCreated"
          @updated="onExamUpdated"
          @inventory-updated="examInventory = $event"
          @cancel-create="examCreating = false"
          @open-create="startCreateExam"
        />
      </div>
    </div>

    <!-- 课程级视图（习题 / 知识图谱）：即使当前选中了未生成的新章，只要本课程已有已生成章节就应正常打开，不卡死在待生成页 -->
    <div v-else-if="(tab === 'exercises' || tab === 'graph') && groupHasGenerated" class="ws">
      <div class="ws-pane" :class="`ws-pane--${tab}`">
        <ExercisesPane v-if="tab === 'exercises'" />
        <GraphPane v-else />
      </div>
    </div>

    <!-- 还没生成的章：只有导入的 PPT，没有页面可看 -->
    <div v-else-if="pending" class="pending">
      <div class="pending-card">
        <div class="pending-badge" aria-hidden="true">
          <AppIcon name="presentation" :size="24" />
        </div>
        <h2 :title="pending.id">{{ pending.id.replace(/\.(pptx?|pdf)$/i, '') }}</h2>
        <p v-if="pending.imported" class="pending-meta muted num">
          {{ pending.imported.sizeMb >= 1 ? `${pending.imported.sizeMb.toFixed(1)} MB` : `${Math.round(pending.imported.sizeBytes / 1024)} KB` }}
          · 导入于 {{ pending.imported.modifiedAt }}
        </p>
        <div v-if="pendingJob" class="pending-job">
          <span class="chip chip--accent">{{ pendingJob.title }}</span>
          <span class="mono">{{ pendingJob.progress.stage || '启动中' }}</span>
          <el-progress :percentage="pendingJob.progress.percent ?? 0" :stroke-width="6" :show-text="false" style="flex: 1" />
        </div>
        <div v-else-if="pendingRenderQueued" class="pending-job">
          <span class="chip chip--accent">正在自动渲染画面</span>
          <span class="mono">排队渲染中，现在也可以直接生成讲稿或视频</span>
        </div>
        <div v-if="pendingGroupChapterCount > 1 && (!pendingJob || pendingJob.kind === 'render')" class="pending-scope" role="radiogroup" aria-label="生成范围">
          <button
            type="button"
            class="pending-scope-btn"
            :class="{ on: !isPendingBatch }"
            role="radio"
            :aria-checked="!isPendingBatch"
            @click="pendingScope = 'chapter'"
          >
            仅本章
          </button>
          <button
            type="button"
            class="pending-scope-btn"
            :class="{ on: isPendingBatch }"
            role="radio"
            :aria-checked="isPendingBatch"
            @click="pendingScope = 'course'"
          >
            {{ pendingScopeBatchLabel }}
          </button>
        </div>
        <div v-if="!pendingJob || pendingJob.kind === 'render'" class="pending-ops">
          <el-button size="small" type="primary" :loading="live.starting" :disabled="live.starting || (!pending.imported && !isPendingBatch)" @click="runPending(pending, 'full')">
            <AppIcon name="film" :size="13" />
            {{ isPendingBatch ? `一键生成全部 ${pendingGroupChapterCount} 章` : '一键生成到视频' }}<em class="paid">计费</em>
          </el-button>
          <el-button size="small" type="primary" plain :loading="live.starting" :disabled="live.starting || (!pending.imported && !isPendingBatch)" @click="runPending(pending, 'notes')">
            <AppIcon name="wand" :size="13" />
            {{ isPendingBatch ? `生成全部 ${pendingGroupChapterCount} 章讲稿` : '生成讲稿' }}<em class="paid">计费</em>
          </el-button>
          <el-button
            v-if="!isPendingBatch && !pendingJob && !pendingRenderQueued"
            size="small"
            :disabled="live.starting || !pending.imported"
            @click="runPending(pending, 'render')"
          >
            <AppIcon name="presentation" :size="13" /> 解析并渲染画面
          </el-button>
          <el-button v-if="!isPendingBatch" size="small" text type="danger" :disabled="live.starting || !pending.imported" @click="removePending(pending)">移除</el-button>
        </div>
      </div>
    </div>

    <div v-else-if="live.currentCourse && chapterInGroup" class="ws">
      <div class="ws-pane" :class="`ws-pane--${tab}`">
        <SlidesPane
          v-if="tab === 'slides'"
          :jump="jump"
          :autoplay="autoplay"
          @page="currentPage = $event"
          @autoplayed="autoplay = false"
        >
          <template #tree="{ close }">
            <CourseTree
              :selected="pending || chapterInGroup ? selectedId : ''"
              :page="currentPage"
              @pick="pick"
              @page="goSection"
              @import="openImport()"
              @run="runPendingChapter"
              @remove="removePending"
              @collapse="close"
            />
          </template>
        </SlidesPane>
        <ExercisesPane v-else-if="tab === 'exercises'" />
        <GraphPane v-else-if="tab === 'graph'" />
        <ChapterOverview v-else />
      </div>
    </div>

    <EmptyState v-else icon="presentation" title="加载中" />
  </ShellPage>
</template>

<style scoped>
.side-toggle {
  flex: 0 0 auto;
  width: 30px;
  height: 30px;
  display: grid;
  place-items: center;
  padding: 0;
  border: 1px solid var(--btn-border);
  border-radius: var(--r-btn);
  background: var(--btn-bg);
  box-shadow: var(--shadow-btn);
  color: var(--text-2);
  cursor: pointer;
  transition: background-color var(--dur-fast), border-color var(--dur-fast), color var(--dur-fast), box-shadow var(--dur-fast);
}

.side-toggle--labeled {
  width: auto;
  padding: 0 10px;
  display: inline-flex;
  align-items: center;
  gap: 5px;
  font-size: var(--fs-xs);
  font-weight: 500;
  white-space: nowrap;
}

.side-toggle:hover {
  background: var(--btn-hover-bg);
  border-color: var(--btn-hover-border);
  box-shadow: var(--shadow-btn-hover);
  color: var(--text-1);
}

.side-toggle.on {
  background: var(--bg-surface);
  border-color: var(--btn-hover-border);
  color: var(--text-1);
}

.cmd-gen-btn {
  flex: 0 0 auto;
}

.ws {
  display: flex;
  flex-direction: column;
  height: 100%;
  min-height: 0;
}

.ws-pane {
  flex: 1;
  min-height: 0;
  overflow: auto;
}

.ws-pane--overview {
  overflow: hidden;
  display: flex;
  flex-direction: column;
  position: relative;
}

/* 课件、习题、试卷、知识图谱几栏自己管滚动 */
.ws-pane--slides,
.ws-pane--exercises,
.ws-pane--exams,
.ws-pane--graph {
  overflow: hidden;
}

.ws-tabs {
  display: inline-flex;
  align-items: stretch;
  gap: 22px;
  height: 100%;
}

.ws-tab {
  position: relative;
  display: inline-flex;
  align-items: center;
  min-height: 44px;
  padding: 0 2px;
  border: 0;
  background: transparent;
  color: var(--text-2);
  font-size: var(--fs-md);
  font-weight: 500;
  white-space: nowrap;
  cursor: pointer;
  user-select: none;
  transition: color var(--dur-fast);
}

.ws-tab:hover {
  color: var(--text-1);
}

.ws-tab.on {
  color: var(--text-1);
  font-weight: 600;
}

.ws-tab.on::after {
  content: '';
  position: absolute;
  left: 0;
  right: 0;
  bottom: -1px;
  height: 2px;
  background: var(--accent);
}

@media (max-width: 1100px) {
  .ws-pane--exercises {
    overflow: auto;
  }
}

.pending {
  display: grid;
  place-items: center;
  height: 100%;
  padding: var(--sp-5);
}

.pending-card {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 10px;
  width: min(560px, 100%);
  padding: 28px 20px;
  color: var(--text-3);
  text-align: center;
}

.pending-badge {
  width: 54px;
  height: 54px;
  display: grid;
  place-items: center;
  border-radius: var(--r-card);
  border: 1px solid color-mix(in srgb, var(--accent) 24%, transparent);
  background: var(--accent-weak);
  color: var(--accent);
}

.pending-card h2 {
  margin: 4px 0 0;
  color: var(--text-1);
  font-size: var(--fs-lg);
  line-height: 1.4;
  word-break: break-word;
}

.pending-meta {
  margin: 0;
}

.pending-scope {
  display: inline-flex;
  align-items: center;
  padding: 2px;
  margin-top: 6px;
  border: 1px solid var(--border);
  border-radius: var(--r-btn);
  background: var(--bg-subtle);
  gap: 2px;
}

.pending-scope-btn {
  min-height: 24px;
  padding: 0 10px;
  border: 0;
  border-radius: calc(var(--r-btn) - 2px);
  background: transparent;
  color: var(--text-2);
  font-size: var(--fs-xs);
  font-weight: 500;
  font-variant-numeric: tabular-nums;
  cursor: pointer;
  user-select: none;
  transition: background-color var(--dur-fast), color var(--dur-fast);
}

.pending-scope-btn:hover {
  color: var(--text-1);
}

.pending-scope-btn.on {
  background: var(--bg-elevated);
  color: var(--text-1);
  box-shadow: 0 1px 2px color-mix(in srgb, var(--text-1) 8%, transparent);
}

.pending-ops,
.pending-job {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  width: 100%;
  margin-top: 10px;
  padding-top: 14px;
  border-top: 1px solid var(--border);
  justify-content: center;
}

.pending-ops :deep(.el-button + .el-button) {
  margin-left: 0;
}

.pending-job {
  padding: 10px 12px;
  border-top: 0;
  border: 1px solid color-mix(in srgb, var(--accent) 26%, transparent);
  border-radius: var(--r-panel);
  background: var(--accent-weak);
  color: var(--text-2);
  font-size: var(--fs-sm);
}

.muted {
  color: var(--text-3);
  font-size: var(--fs-sm);
}

.paid {
  margin-left: 6px;
  padding: 0 5px;
  border-radius: var(--r-xs);
  background: color-mix(in srgb, var(--accent-btn-text) 16%, transparent);
  color: var(--accent-btn-text);
  font-size: 10px;
  font-style: normal;
  line-height: 16px;
}

.pending-ops :deep(.el-button--primary.is-plain) .paid {
  background: var(--bg-subtle);
  color: var(--text-3);
}

.pending-ops :deep(.el-button--primary.is-plain:hover) .paid {
  background: var(--bg-sunken);
  color: var(--text-2);
}
.ws-head-pick {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  min-width: 0;
  max-width: 260px;
  padding: 3px 7px;
  margin: -3px -7px;
  border: 1px solid transparent;
  border-radius: var(--r-btn);
  background: transparent;
  cursor: pointer;
  transition: background-color var(--dur-fast), border-color var(--dur-fast), color var(--dur-fast);
}

.ws-head-pick:hover {
  background: var(--bg-subtle);
  border-color: var(--border);
}

.ws-head-pick--course {
  color: var(--text-1);
  font-size: var(--fs-lg);
  font-weight: 700;
}

.ws-head-pick--chapter {
  color: var(--text-2);
  font-size: var(--fs-sm);
  font-weight: 500;
}

.ws-head-pick--chapter:hover {
  color: var(--text-1);
}

.ws-head-pick-txt {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.ws-head-pick-ico {
  flex: 0 0 auto;
  color: var(--text-3);
}

.ws-head-sep {
  flex: 0 0 auto;
  color: var(--border-strong);
  font-size: var(--fs-sm);
  user-select: none;
}

.ws-head-sub {
  color: var(--text-3);
  font-size: var(--fs-sm);
  min-width: 0;
  max-width: 240px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
</style>
