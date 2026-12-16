<script setup lang="ts">
/** 课程页左栏：当前这门课程的章 → 节 → 知识点 → 页码。
 *
 *  课程列表在左侧导航里（`IconRail.vue`），这里只列当前课程的章（一章 = 一个 PPT）。
 *  生成过的章能选中看课件、习题、概览；导入了还没生成的章标「未生成」，选中后右边给生成按钮。
 *  选中的章下面展开知识图谱里的知识点：节（1.1 数字媒体技术概述　第3–18页）→ 知识点（媒质与媒介　第4–5页）。
 *  老师要的是按知识图谱的知识点把 PPT 划分好、写出每个知识点对应第几页，可以有空知识点（标「—」）。
 *  节从课件的标题编号读；知识点由模型按节从讲义里抽（「生成知识点」，计费），
 *  「编辑知识点」里可以改名字、改页码、加空知识点（后端 `lectio/knowledge.py`）。
 *  第一版拿 1.1.1 这样的小节标题当知识点，老师说不对：要的是知识图谱里的知识点。
 */
import { computed, reactive, ref } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'

import AppIcon from '@/components/AppIcon.vue'
import BatchEditChaptersDialog from '@/components/BatchEditChaptersDialog.vue'
import ContextMenu from '@/components/ContextMenu.vue'
import MetaLine from '@/components/MetaLine.vue'
import KnowledgeDialog from '@/components/course/KnowledgeDialog.vue'
import { ApiError, api, type KnowledgePoint, type KnowledgeSection, type KnowledgeVideo, type ReviewFlag } from '@/api/client'
import { useCourseMenu } from '@/lib/courseMenu'
import { divider, type MenuEntry } from '@/lib/menu'
import { formatCount, pageRanges } from '@/lib/format'
import { knowledgeLabel, matchKnowledgeVideo, runGenerateKnowledge } from '@/lib/knowledge'
import { UNASSIGNED, useLiveStore, type ChapterItem } from '@/stores/live'

const props = defineProps<{
  /** 选中的章：生成过的就是 live.currentId，未生成的是它的 id */
  selected: string
  /** 课件栏当前停在第几页（高亮它所在的知识点）；不在课件栏是 0 */
  page: number
}>()

const emit = defineEmits<{
  pick: [chapter: ChapterItem]
  page: [target: number | { page: number; pointTitle?: string; playVideo?: boolean }]
  import: []
  run: [chapter: ChapterItem, kind: 'full' | 'notes' | 'render']
  remove: [chapter: ChapterItem]
  collapse: []
}>()

const live = useLiveStore()
const router = useRouter()
const filter = ref('')
const listEl = ref<HTMLElement | null>(null)
const batchEditOpen = ref(false)

const group = computed(() => live.currentGroup)
const chapters = computed(() => {
  const all = group.value?.chapters ?? []
  const keyword = filter.value.trim()
  return keyword ? all.filter((c) => chapterTitle(c).includes(keyword)) : all
})

function chapterTitle(c: ChapterItem) {
  return (c.summary?.title || c.id).replace(/\.(pptx?|pdf)$/i, '')
}

function pick(chapter: ChapterItem) {
  emit('pick', chapter)
}

/* ------------------------------------------------------------ 待复核 */

interface ReviewPageGroup {
  page: number
  flags: ReviewFlag[]
  kinds: string[]
  summary: string
  tooltip: string
}

const reviewOpen = ref(true)

const reviewFlags = computed<ReviewFlag[]>(() => {
  if (live.detail?.id === props.selected) return live.detail.reviewFlags ?? []
  const ch = (group.value?.chapters ?? []).find((c) => c.id === props.selected)
  return ch?.summary?.reviewFlags ?? []
})

const reviewGroups = computed<ReviewPageGroup[]>(() => {
  const byPage = new Map<number, ReviewFlag[]>()
  for (const f of reviewFlags.value) {
    if (!f.page) continue
    const list = byPage.get(f.page)
    if (list) list.push(f)
    else byPage.set(f.page, [f])
  }
  return [...byPage.entries()]
    .sort((a, b) => a[0] - b[0])
    .map(([page, flags]) => {
      const kinds = [...new Set(flags.map((f) => f.kind).filter(Boolean))]
      const first = flags[0]
      const summary = first?.detail?.trim() || kinds.join('、') || '需复核'
      const tooltip = flags.map((f) => `${f.kind}：${f.detail}`).join('\n')
      return { page, flags, kinds, summary, tooltip }
    })
})

const reviewPageSet = computed(() => new Set(reviewGroups.value.map((g) => g.page)))

function sectionReviewCount(section: KnowledgeSection): number {
  const set = reviewPageSet.value
  if (!set.size) return 0
  const pages = new Set([...section.pages, ...section.points.flatMap((p) => p.pages)])
  let n = 0
  for (const pg of pages) if (set.has(pg)) n += 1
  return n
}

function pointReviewCount(p: KnowledgePoint): number {
  const set = reviewPageSet.value
  if (!set.size || !p.pages.length) return 0
  let n = 0
  for (const pg of p.pages) if (set.has(pg)) n += 1
  return n
}

function onReviewChipClick(chapter: ChapterItem) {
  if (chapter.id === props.selected) {
    reviewOpen.value = !reviewOpen.value
  } else {
    reviewOpen.value = true
    emit('pick', chapter)
  }
}

function onReviewPageClick(page: number) {
  emit('page', { page })
}

function openReviewEditor(page: number) {
  if (!props.selected) return
  void router.push(`/courses/${encodeURIComponent(props.selected)}/slides/${page}`)
}

/* ------------------------------------------------------------ 知识点 */

const knowledge = computed(() => (live.detail?.id === props.selected ? (live.detail?.knowledge ?? null) : null))
const knowledgeVideos = computed<KnowledgeVideo[]>(() =>
  live.detail?.id === props.selected ? (live.detail?.knowledgeVideos ?? []) : [],
)
const editOpen = ref(false)

const label = knowledgeLabel

function pointVideo(p: KnowledgePoint): KnowledgeVideo | null {
  return matchKnowledgeVideo(knowledgeVideos.value, { title: p.title, label: label(p), pages: p.pages })
}

function onPointClick(p: KnowledgePoint) {
  const kv = pointVideo(p)
  const targetPage = p.pages.length ? Math.min(...p.pages) : (kv?.pages[0] ?? 0)
  if (!targetPage && !kv) return
  emit('page', { page: targetPage, pointTitle: p.title })
}

function onPointPlay(p: KnowledgePoint) {
  const kv = pointVideo(p)
  const targetPage = p.pages.length ? Math.min(...p.pages) : (kv?.pages[0] ?? 0)
  if (!targetPage && !kv) return
  emit('page', { page: targetPage, pointTitle: p.title, playVideo: true })
}

function pagesText(pages: number[]) {
  return pages.length ? `第${pageRanges(pages)}页` : ''
}

function firstPage(section: KnowledgeSection): number | null {
  const all = [...section.pages, ...section.points.flatMap((p) => p.pages)]
  return all.length ? Math.min(...all) : null
}

function isPointHit(p: KnowledgePoint): boolean {
  return props.page > 0 && p.pages.includes(props.page)
}

/** 当前页讲到的知识点都高亮；一个都没有就高亮它所在的节。
 *  封面、目录这类不属于任何节的页不单列一行：目录照课件顺序排，没有知识点的页就空着 */
const hasHitPoint = computed(() =>
  props.page > 0 && Boolean(knowledge.value?.sections.some((s) => s.points.some((p) => p.pages.includes(props.page)))),
)
function isSectionHit(s: KnowledgeSection): boolean {
  if (props.page <= 0 || hasHitPoint.value) return false
  return s.pages.includes(props.page) || s.points.some((p) => p.pages.includes(props.page))
}

const generating = computed(() => live.knowledgeGenerating.includes(props.selected))
function generate() {
  void runGenerateKnowledge(props.selected, knowledge.value)
}

/** 知识点整体折叠 + 按节独立折叠（多节默认只展当前页所在节或第 1 节，避免 40 条长列表刷屏） */
const kpOpen = ref(true)
const expandedSections = ref<Record<string, boolean>>({})

function sectionKey(section: KnowledgeSection, idx: number): string {
  return `${props.selected}::${idx}::${section.number || section.title}`
}

const totalPointCount = computed(() =>
  (knowledge.value?.sections ?? []).reduce((sum, s) => sum + s.points.length, 0),
)

const defaultSectionIndex = computed(() => {
  const secs = knowledge.value?.sections ?? []
  if (secs.length <= 1) return 0
  if (props.page > 0) {
    const idx = secs.findIndex(
      (s) => s.pages.includes(props.page) || s.points.some((p) => p.pages.includes(props.page)),
    )
    if (idx >= 0) return idx
  }
  return 0
})

function isSectionExpanded(section: KnowledgeSection, idx: number): boolean {
  const key = sectionKey(section, idx)
  if (key in expandedSections.value) return expandedSections.value[key]
  const secs = knowledge.value?.sections ?? []
  if (secs.length <= 1) return true
  return idx === defaultSectionIndex.value
}

function toggleSection(section: KnowledgeSection, idx: number) {
  const key = sectionKey(section, idx)
  expandedSections.value = {
    ...expandedSections.value,
    [key]: !isSectionExpanded(section, idx),
  }
}

function onSectionClick(section: KnowledgeSection, idx: number) {
  const key = sectionKey(section, idx)
  if (section.points.length && !isSectionExpanded(section, idx)) {
    expandedSections.value = { ...expandedSections.value, [key]: true }
  }
  const target = firstPage(section)
  if (target !== null) emit('page', target)
}

const allSectionsExpanded = computed(() => {
  const secs = knowledge.value?.sections ?? []
  return secs.length > 0 && secs.every((s, idx) => isSectionExpanded(s, idx))
})

function toggleAllSections() {
  const secs = knowledge.value?.sections ?? []
  if (!secs.length) return
  const nextVal = !allSectionsExpanded.value
  const next = { ...expandedSections.value }
  secs.forEach((s, idx) => {
    next[sectionKey(s, idx)] = nextVal
  })
  expandedSections.value = next
}

/* ------------------------------------------------------------ 菜单 */

const NEW_GROUP = '__new'
const moveOpen = ref(false)
const moveChapters = ref<string[]>([])
const moveTarget = ref('')
const newName = ref('')
const moving = ref(false)

function openMove(ids: string[]) {
  moveChapters.value = ids
  const current = live.groupOf(ids[0])
  // 从未归类里移：多半是要放进某门课程，默认选第一门（还没有课程就默认新建）
  const others = live.catalog.courses.filter((c) => c.id !== current?.id)
  moveTarget.value = others[0]?.id ?? NEW_GROUP
  newName.value = ''
  moveOpen.value = true
}

const {
  menu: chapterMenu,
  items: chapterMenuItems,
  title: chapterMenuTitle,
  hint: chapterMenuHint,
  openForCourse,
  openFromButton,
  select: runChapterMenu,
  onClose: onChapterMenuClose,
} = useCourseMenu({ list: listEl, onMove: (id) => openMove([id]) })

/** 未生成的章的菜单（生成过的章用上面那套） */
const other = reactive({ open: false, x: 0, y: 0, chapter: null as ChapterItem | null })

const otherItems = computed<MenuEntry[]>(() => [
  { key: 'full', label: '一键生成到视频', icon: 'film' },
  { key: 'notes', label: '生成讲稿', icon: 'wand' },
  { key: 'render', label: '解析并渲染画面', icon: 'presentation' },
  { key: 'move', label: '移到课程…', icon: 'folder' },
  divider(),
  { key: 'remove', label: '移除', icon: 'trash', danger: true },
])

function openChapterMenu(chapter: ChapterItem, event: MouseEvent, fromButton = false) {
  if (chapter.summary) {
    if (fromButton) openFromButton(chapter.id, event)
    else openForCourse(chapter.id, event)
    emit('pick', chapter)
    return
  }
  other.chapter = chapter
  if (fromButton) {
    const rect = (event.currentTarget as HTMLElement).getBoundingClientRect()
    other.x = rect.right - 4
    other.y = rect.bottom + 4
  } else {
    other.x = event.clientX
    other.y = event.clientY
  }
  other.open = true
  emit('pick', chapter)
}

function runOther(key: string) {
  const chapter = other.chapter
  if (!chapter) return
  if (key === 'full' || key === 'notes' || key === 'render') emit('run', chapter, key)
  else if (key === 'move') openMove([chapter.id])
  else if (key === 'remove') emit('remove', chapter)
}

/** 键盘：↑↓ 在章之间移动（并选中），Shift+F10 / 菜单键对当前这一章弹出菜单 */
function onTreeKeydown(event: KeyboardEvent) {
  const target = event.target as HTMLElement | null
  const row = target?.closest<HTMLElement>('.chapter-row')
  if (!row || !target?.classList.contains('chapter')) return
  const id = row.dataset.courseId ?? ''
  const chapter = group.value?.chapters.find((c) => c.id === id)
  if ((event.shiftKey && event.key === 'F10') || event.key === 'ContextMenu') {
    event.preventDefault()
    const rect = row.getBoundingClientRect()
    if (chapter) openChapterMenu(chapter, new MouseEvent('contextmenu', { clientX: rect.left + 20, clientY: rect.top + rect.height / 2 }))
    return
  }
  if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
    event.preventDefault()
    const buttons = [...(listEl.value?.querySelectorAll<HTMLElement>('.chapter') ?? [])]
    const next = buttons[buttons.indexOf(target) + (event.key === 'ArrowDown' ? 1 : -1)]
    next?.focus()
    next?.click()
  }
}

function message(error: unknown) {
  return error instanceof ApiError ? error.message : String(error)
}

/** 「移到课程」对话框的选项：已有课程、新建课程、未归类 */
const moveOptions = computed(() => [
  ...live.catalog.courses.map((c) => ({ value: c.id, label: c.name })),
  { value: NEW_GROUP, label: '新建课程' },
  { value: UNASSIGNED, label: '未归类' },
])

async function confirmMove() {
  if (moveTarget.value === NEW_GROUP && !newName.value.trim()) {
    ElMessage.warning('请输入课程名')
    return
  }
  moving.value = true
  try {
    let target = moveTarget.value
    if (target === NEW_GROUP) {
      const result = await api.createCatalogCourse(newName.value.trim(), moveChapters.value)
      live.catalog = { courses: result.courses, unassigned: result.unassigned }
      target = result.course.id
    } else {
      live.catalog = await api.assignChapters(moveChapters.value, target === UNASSIGNED ? '' : target)
    }
    await live.selectGroup(target)
    moveOpen.value = false
    ElMessage.success('已移动')
  } catch (error) {
    ElMessage.error(`移动失败：${message(error)}`)
  } finally {
    moving.value = false
  }
}
</script>

<template>
  <div class="tree-top">
    <div class="tree-top-title">
      <span class="tree-heading">章节目录</span>
      <span v-if="group?.chapters.length" class="tree-count num">{{ group.chapters.length }}</span>
    </div>
    <div class="tree-top-ops">
      <button
        v-if="group?.chapters.length"
        type="button"
        class="tree-batch-btn"
        title="多选课件进行批量删除或移动"
        @click="batchEditOpen = true"
      >
        <AppIcon name="list-checks" :size="12" />
        <span>多选删除</span>
      </button>
      <button
        type="button"
        class="tree-collapse"
        title="收起章节目录"
        aria-label="收起章节目录"
        @click="emit('collapse')"
      >
        <AppIcon name="panel" :size="14" />
      </button>
    </div>
  </div>

  <div class="tree-search">
    <el-input v-model="filter" size="small" placeholder="搜索章" clearable>
      <template #prefix>
        <AppIcon name="search" :size="13" />
      </template>
    </el-input>
  </div>

  <div ref="listEl" class="tree" data-scroll-key="course-tree" role="tree" :aria-label="group?.name ?? '课程'" @keydown="onTreeKeydown">
    <div
      v-for="c in chapters"
      :key="c.id"
      class="chapter-row"
      role="treeitem"
      :class="{ 'menu-on': (chapterMenu.open && chapterMenu.courseId === c.id) || (other.open && other.chapter?.id === c.id) }"
      :data-course-id="c.id"
    >
      <button
        type="button"
        class="chapter"
        :class="{ on: c.id === selected, pending: !c.summary }"
        @click="pick(c)"
        @contextmenu.prevent.stop="openChapterMenu(c, $event)"
      >
        <span class="cn" :title="chapterTitle(c)">{{ chapterTitle(c) }}</span>
        <MetaLine
          v-if="c.summary?.pages"
          :parts="[`${c.summary.pages} 页`, c.summary.time, `${formatCount(c.summary.chars)} 字`]"
        />
        <span v-else class="cm chip chip--outline">未生成</span>
        <span
          v-if="c.summary && ((c.summary.artifacts.knowledgeVideos ?? 0) > 0 || c.summary.artifacts.video || c.summary.reviewFlags.length)"
          class="marks"
        >
          <span v-if="(c.summary.artifacts.knowledgeVideos ?? 0) > 0" class="chip chip--ok num">
            微课 {{ c.summary.artifacts.knowledgeVideos }}段
          </span>
          <span v-else-if="c.summary.artifacts.video" class="chip chip--ok">视频</span>
          <span
            v-if="c.summary.reviewFlags.length"
            class="chip chip--warn rv-chip"
            role="button"
            :title="c.id === selected ? (reviewOpen ? '收起待复核列表' : '展开待复核列表') : '查看本章待复核页面'"
            @click.stop="onReviewChipClick(c)"
          >
            待复核 {{ c.summary.reviewFlags.length }}
          </span>
        </span>
      </button>
      <button type="button" class="more" tabindex="-1" title="更多" aria-haspopup="menu" @click.stop="openChapterMenu(c, $event, true)">
        <AppIcon name="ellipsis" :size="14" />
      </button>

      <div v-if="c.id === selected && reviewGroups.length" class="rv" role="group" aria-label="待复核页面">
        <div class="rv-head">
          <button
            type="button"
            class="rv-head-toggle"
            :aria-expanded="reviewOpen"
            :title="reviewOpen ? '收起待复核' : '展开待复核'"
            @click="reviewOpen = !reviewOpen"
          >
            <AppIcon :name="reviewOpen ? 'chevron-down' : 'chevron-right'" :size="13" />
            <AppIcon name="triangle-alert" :size="12" />
            <span>待复核</span>
            <span class="rv-count num">{{ reviewFlags.length }}</span>
          </button>
          <span class="rv-pages-hint num">{{ reviewGroups.length }} 页</span>
        </div>
        <div v-show="reviewOpen" class="rv-list">
          <div v-for="g in reviewGroups" :key="`rv-${g.page}`" class="rv-item-row">
            <button
              type="button"
              class="rv-row"
              :class="{ on: page === g.page }"
              :title="`第 ${g.page} 页\n${g.tooltip}`"
              @click="onReviewPageClick(g.page)"
            >
              <span class="rv-pg num">第{{ g.page }}页</span>
              <span class="rv-kind">{{ g.kinds[0] || '复核' }}</span>
              <span class="rv-detail">{{ g.summary }}</span>
              <span v-if="g.flags.length > 1" class="rv-more num">×{{ g.flags.length }}</span>
            </button>
            <button
              type="button"
              class="rv-edit"
              :title="`去编辑第 ${g.page} 页讲稿`"
              :aria-label="`编辑第 ${g.page} 页讲稿`"
              @click.stop="openReviewEditor(g.page)"
            >
              <AppIcon name="pencil" :size="11" />
            </button>
          </div>
        </div>
      </div>

      <div v-if="c.id === selected && knowledge" class="kp" role="group" aria-label="知识点">
        <div class="kp-head">
          <button
            type="button"
            class="kp-head-toggle"
            :aria-expanded="kpOpen"
            :title="kpOpen ? '收起知识点' : '展开知识点'"
            @click="kpOpen = !kpOpen"
          >
            <AppIcon :name="kpOpen ? 'chevron-down' : 'chevron-right'" :size="13" />
            <AppIcon name="list-tree" :size="12" />
            <span>知识点</span>
            <span v-if="totalPointCount || knowledge.sections.length" class="kp-count num">
              {{ totalPointCount || knowledge.sections.length }}
            </span>
          </button>
          <div class="kp-head-actions" @click.stop>
            <button
              v-if="kpOpen && knowledge.sections.length > 1"
              type="button"
              class="kp-all-btn"
              :title="allSectionsExpanded ? '全部收起' : '展开全部'"
              @click="toggleAllSections"
            >
              {{ allSectionsExpanded ? '全部收起' : '展开全部' }}
            </button>
            <button type="button" class="kp-edit" title="编辑知识点" @click="editOpen = true">
              <AppIcon name="pencil" :size="13" />
            </button>
          </div>
        </div>

        <div v-show="kpOpen" class="kp-list">
          <div v-for="(s, si) in knowledge.sections" :key="`s${si}`" class="kp-sec-group">
            <div class="kp-sec-row">
              <button
                v-if="s.points.length"
                type="button"
                class="kp-sec-chev"
                :aria-expanded="isSectionExpanded(s, si)"
                :title="isSectionExpanded(s, si) ? '收起本节' : '展开本节'"
                @click.stop="toggleSection(s, si)"
              >
                <AppIcon :name="isSectionExpanded(s, si) ? 'chevron-down' : 'chevron-right'" :size="12" />
              </button>
              <span v-else class="kp-sec-chev-spacer" aria-hidden="true" />
              <button
                type="button"
                class="kp-row kp-sec"
                :class="{ on: isSectionHit(s), empty: firstPage(s) === null }"
                :title="`${label(s)}${s.pages.length ? `  ${pagesText(s.pages)}` : ''}`"
                @click="onSectionClick(s, si)"
              >
                <span class="kn" :title="label(s)">{{ label(s) }}</span>
                <span
                  v-if="sectionReviewCount(s)"
                  class="kp-rv-badge num"
                  :title="`本节含 ${sectionReviewCount(s)} 页待复核`"
                >
                  复核 {{ sectionReviewCount(s) }}
                </span>
                <span
                  v-if="s.points.length && !isSectionExpanded(s, si)"
                  class="kp-sec-cnt num"
                  :title="`包含 ${s.points.length} 个知识点`"
                >
                  {{ s.points.length }}
                </span>
                <span v-if="s.pages.length" class="kpg num">{{ pagesText(s.pages) }}</span>
              </button>
            </div>
            <div v-if="s.points.length && isSectionExpanded(s, si)" class="kp-pts">
              <div v-for="(p, pi) in s.points" :key="`p${si}-${pi}`" class="kp-pt-row">
                <button
                  type="button"
                  class="kp-row kp-pt"
                  :class="{ on: isPointHit(p), empty: !p.pages.length && !pointVideo(p) }"
                  :title="[label(p), p.pages.length ? pagesText(p.pages) : '无对应页', pointReviewCount(p) ? `含 ${pointReviewCount(p)} 页待复核` : '', pointVideo(p) ? `微课：${pointVideo(p)!.title}` : '', p.brief].filter(Boolean).join('\n')"
                  @click="onPointClick(p)"
                >
                  <span class="kn" :title="label(p)">{{ label(p) }}</span>
                  <span
                    v-if="pointReviewCount(p)"
                    class="kp-rv-dot"
                    :title="`含 ${pointReviewCount(p)} 页待复核`"
                  />
                  <span class="kpg num" :class="{ empty: !p.pages.length }">{{ p.pages.length ? pagesText(p.pages) : '—' }}</span>
                </button>
                <button
                  v-if="pointVideo(p)"
                  type="button"
                  class="kp-play"
                  :title="`播放微课：${pointVideo(p)!.title}`"
                  aria-label="播放该知识点微课视频"
                  @click.stop="onPointPlay(p)"
                >
                  <AppIcon name="play" :size="11" />
                </button>
              </div>
            </div>
          </div>

          <div v-if="knowledge.source === 'auto'" class="kp-gen">
            <el-button size="small" type="primary" plain :loading="generating" @click="generate">
              <AppIcon v-if="!generating" name="sparkles" :size="13" /> {{ generating ? '正在生成知识点' : '生成知识点' }}<em class="paid">计费</em>
            </el-button>
          </div>
        </div>
      </div>
    </div>

    <div v-if="!chapters.length" class="none">
      <template v-if="filter.trim()">没有匹配的章</template>
      <el-button v-else size="small" @click="emit('import')"><AppIcon name="upload" :size="13" /> 导入课件</el-button>
    </div>
  </div>

  <KnowledgeDialog
    v-if="knowledge"
    v-model="editOpen"
    :chapter-id="selected"
    :knowledge="knowledge"
  />

  <ContextMenu
    v-model:open="chapterMenu.open"
    :x="chapterMenu.x"
    :y="chapterMenu.y"
    :items="chapterMenuItems"
    :title="chapterMenuTitle"
    :hint="chapterMenuHint"
    @select="runChapterMenu"
    @close="onChapterMenuClose"
  />
  <ContextMenu
    v-model:open="other.open"
    :x="other.x"
    :y="other.y"
    :items="otherItems"
    :title="other.chapter ? chapterTitle(other.chapter) : ''"
    hint="未生成"
    @select="runOther"
  />

  <el-dialog v-model="moveOpen" title="移到课程" width="420px" append-to-body>
    <div class="move">
      <el-select v-model="moveTarget" size="small" style="width: 100%">
        <el-option v-for="o in moveOptions" :key="o.value" :label="o.label" :value="o.value" />
      </el-select>
      <el-input v-if="moveTarget === NEW_GROUP" v-model="newName" size="small" placeholder="课程名" maxlength="60" />
    </div>
    <template #footer>
      <el-button size="small" @click="moveOpen = false">取消</el-button>
      <el-button size="small" type="primary" :loading="moving" @click="confirmMove">移动</el-button>
    </template>
  </el-dialog>

  <BatchEditChaptersDialog v-model="batchEditOpen" :initial-group-id="group?.id ?? ''" />
</template>

<style scoped>
.tree-top {
  flex: 0 0 auto;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  min-height: 44px;
  padding: 8px var(--sp-3) 6px 14px;
  border-bottom: 1px solid var(--border);
  background: var(--bg-elevated);
}

.tree-top-title {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
}

.tree-heading {
  color: var(--text-1);
  font-size: var(--fs-xs);
  font-weight: 700;
  letter-spacing: 0.04em;
  white-space: nowrap;
}

.tree-count {
  padding: 0 6px;
  border-radius: var(--r-pill);
  background: var(--bg-subtle);
  color: var(--text-2);
  font-size: 11px;
  font-weight: 600;
  line-height: 17px;
}

.tree-top-ops {
  display: inline-flex;
  align-items: center;
  gap: 2px;
}

.tree-collapse {
  width: 26px;
  height: 26px;
  display: grid;
  place-items: center;
  padding: 0;
  border: 1px solid transparent;
  border-radius: var(--r-btn);
  background: transparent;
  color: var(--text-2);
  cursor: pointer;
  transition: background-color var(--dur-fast), border-color var(--dur-fast), color var(--dur-fast);
}

.tree-collapse:hover {
  background: var(--bg-surface);
  border-color: var(--border);
  color: var(--text-1);
}

.tree-batch-btn {
  display: inline-flex;
  align-items: center;
  gap: 3px;
  padding: 3px 7px;
  border: 1px solid var(--border);
  border-radius: 6px;
  background: var(--bg-surface);
  color: var(--text-2);
  font-size: 11px;
  cursor: pointer;
}

.tree-batch-btn:hover {
  border-color: var(--accent);
  color: var(--accent);
  background: var(--accent-weak);
}

.tree-search {
  padding: var(--sp-2) var(--sp-3);
  border-bottom: 1px solid var(--border);
  background: var(--bg-elevated);
}

.tree-search :deep(.el-input__wrapper) {
  background: var(--bg-surface);
}

.tree {
  flex: 1;
  min-height: 0;
  overflow: auto;
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: var(--sp-2) var(--sp-2) var(--sp-3);
}

.chapter-row {
  position: relative;
}

.chapter {
  display: flex;
  flex-direction: column;
  gap: 4px;
  width: 100%;
  padding: 9px 32px 9px 12px;
  border: 1px solid transparent;
  border-radius: var(--r-panel);
  background: transparent;
  text-align: left;
  cursor: pointer;
  transition: background-color var(--dur-fast), border-color var(--dur-fast), box-shadow var(--dur-fast);
}

.chapter:hover,
.chapter-row.menu-on .chapter {
  background: var(--bg-surface);
  border-color: var(--border);
}

.chapter.on {
  background: var(--bg-surface);
  border-color: var(--border);
  box-shadow: var(--shadow-1), inset 2.5px 0 0 var(--text-1);
}

.cn {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--text-1);
  font-size: var(--fs-md);
  font-weight: 600;
  line-height: 1.4;
}

.chapter.on .cn {
  font-weight: 700;
  color: var(--text-1);
}

.chapter.pending .cn {
  color: var(--text-2);
  font-weight: 500;
}

.cm {
  align-self: flex-start;
  margin-top: 1px;
}

.marks {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
  margin-top: 2px;
}

.more {
  position: absolute;
  top: 8px;
  right: 6px;
  width: 24px;
  height: 24px;
  display: grid;
  place-items: center;
  padding: 0;
  border: 1px solid transparent;
  border-radius: var(--r-chip);
  background: transparent;
  color: var(--text-3);
  cursor: pointer;
  opacity: 0;
  pointer-events: none;
  transition: opacity var(--dur-fast), background-color var(--dur-fast), border-color var(--dur-fast), color var(--dur-fast);
}

.chapter-row:hover > .more,
.chapter-row:focus-within > .more,
.chapter-row.menu-on > .more {
  opacity: 1;
  pointer-events: auto;
}

.more:hover {
  background: var(--bg-surface);
  border-color: var(--border);
  color: var(--text-1);
}

/* ------------------------------------------------------------ 待复核 */

.rv-chip {
  cursor: pointer;
  transition: filter var(--dur-fast);
}

.rv-chip:hover {
  filter: brightness(0.95);
}

.rv {
  display: flex;
  flex-direction: column;
  gap: 3px;
  margin: 5px 0 6px 10px;
  padding: 4px 0 3px 8px;
  border-left: 1.5px solid color-mix(in srgb, var(--warn-fill) 52%, var(--border));
}

.rv-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
  padding: 2px 4px 3px 2px;
}

.rv-head-toggle {
  flex: 1 1 auto;
  min-width: 0;
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 3px 6px;
  border: 0;
  border-radius: var(--r-chip);
  background: transparent;
  color: var(--warn);
  font-size: var(--fs-xs);
  font-weight: 700;
  cursor: pointer;
  text-align: left;
  transition: background-color var(--dur-fast);
}

.rv-head-toggle:hover {
  background: var(--warn-weak);
}

.rv-count {
  padding: 0 5px;
  border-radius: var(--r-pill);
  background: var(--warn-weak);
  color: var(--warn);
  font-size: 10px;
  font-weight: 700;
  line-height: 15px;
}

.rv-pages-hint {
  flex: 0 0 auto;
  color: var(--text-3);
  font-size: 11px;
  white-space: nowrap;
}

.rv-list {
  display: flex;
  flex-direction: column;
  gap: 2px;
  max-height: 220px;
  overflow: auto;
  padding-right: 2px;
}

.rv-item-row {
  display: flex;
  align-items: center;
  gap: 2px;
  min-width: 0;
}

.rv-row {
  flex: 1 1 auto;
  min-width: 0;
  display: flex;
  align-items: center;
  gap: 5px;
  padding: 5px 7px;
  border: 1px solid transparent;
  border-radius: var(--r-chip);
  background: transparent;
  color: var(--text-2);
  font-size: var(--fs-sm);
  text-align: left;
  cursor: pointer;
  transition: background-color var(--dur-fast), border-color var(--dur-fast), color var(--dur-fast);
}

.rv-row:hover {
  background: var(--warn-weak);
  color: var(--text-1);
}

.rv-row.on {
  background: var(--warn-weak);
  border-color: color-mix(in srgb, var(--warn-fill) 40%, var(--border));
  color: var(--text-1);
}

.rv-pg {
  flex: 0 0 auto;
  padding: 1px 5px;
  border-radius: var(--r-xs);
  background: var(--warn-weak);
  color: var(--warn);
  font-size: 11px;
  font-weight: 700;
  line-height: 15px;
  white-space: nowrap;
}

.rv-row.on .rv-pg {
  background: var(--warn-fill);
  color: #2b1d07;
}

.rv-kind {
  flex: 0 0 auto;
  color: var(--warn);
  font-size: 11px;
  font-weight: 600;
  white-space: nowrap;
}

.rv-detail {
  flex: 1 1 auto;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--text-2);
  font-size: 11px;
}

.rv-more {
  flex: 0 0 auto;
  color: var(--warn);
  font-size: 10px;
  font-weight: 700;
}

.rv-edit {
  flex: 0 0 auto;
  width: 26px;
  height: 26px;
  display: grid;
  place-items: center;
  padding: 0;
  border: 1px solid transparent;
  border-radius: var(--r-chip);
  background: transparent;
  color: var(--text-3);
  opacity: 0.65;
  cursor: pointer;
  transition: opacity var(--dur-fast), background-color var(--dur-fast), border-color var(--dur-fast), color var(--dur-fast);
}

.rv-item-row:hover .rv-edit,
.rv-edit:hover,
.rv-edit:focus-visible {
  opacity: 1;
  background: var(--bg-surface);
  border-color: var(--border);
  color: var(--accent);
}

.kp-rv-badge {
  flex: 0 0 auto;
  align-self: flex-start;
  margin-top: 2px;
  padding: 0 5px;
  border-radius: var(--r-pill);
  background: var(--warn-weak);
  color: var(--warn);
  font-size: 10px;
  font-weight: 700;
  line-height: 15px;
  white-space: nowrap;
}

.kp-rv-dot {
  flex: 0 0 auto;
  align-self: center;
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--warn-fill);
}

/* ------------------------------------------------------------ 知识点 */

.kp {
  display: flex;
  flex-direction: column;
  gap: 3px;
  margin: 5px 0 8px 10px;
  padding: 4px 0 2px 8px;
  border-left: 1px solid var(--border);
}

.kp-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 4px;
  padding: 2px 2px 4px;
}

.kp-head-toggle {
  flex: 1 1 auto;
  min-width: 0;
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 3px 6px;
  border: 0;
  border-radius: var(--r-chip);
  background: transparent;
  color: var(--text-2);
  font-size: var(--fs-xs);
  font-weight: 600;
  cursor: pointer;
  text-align: left;
  transition: background-color var(--dur-fast), color var(--dur-fast);
}

.kp-head-toggle:hover {
  background: var(--bg-subtle);
  color: var(--text-1);
}

.kp-count {
  padding: 0 5px;
  border-radius: var(--r-pill);
  background: var(--bg-subtle);
  color: var(--text-2);
  font-size: 10px;
  font-weight: 600;
  line-height: 15px;
}

.kp-head-actions {
  flex: 0 0 auto;
  display: inline-flex;
  align-items: center;
  gap: 3px;
}

.kp-all-btn {
  padding: 2px 6px;
  border: 1px solid transparent;
  border-radius: var(--r-chip);
  background: transparent;
  color: var(--text-2);
  font-size: 11px;
  font-weight: 500;
  line-height: 16px;
  white-space: nowrap;
  cursor: pointer;
  transition: background-color var(--dur-fast), border-color var(--dur-fast), color var(--dur-fast);
}

.kp-all-btn:hover {
  background: var(--bg-surface);
  border-color: var(--border);
  color: var(--accent);
}

.kp-edit {
  width: 26px;
  height: 26px;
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

.kp-edit:hover {
  background: var(--bg-surface);
  border-color: var(--border);
  color: var(--accent);
}

.kp-list {
  display: flex;
  flex-direction: column;
  gap: 3px;
}

.kp-sec-group {
  display: flex;
  flex-direction: column;
  gap: 1px;
}

.kp-sec-row {
  display: flex;
  align-items: flex-start;
  gap: 2px;
  min-width: 0;
}

.kp-sec-chev,
.kp-sec-chev-spacer {
  flex: 0 0 auto;
  width: 26px;
  height: 26px;
  margin-top: 1px;
}

.kp-sec-chev {
  display: grid;
  place-items: center;
  padding: 0;
  border: 0;
  border-radius: var(--r-chip);
  background: transparent;
  color: var(--text-2);
  cursor: pointer;
  transition: background-color var(--dur-fast), color var(--dur-fast);
}

.kp-sec-chev:hover {
  background: var(--bg-subtle);
  color: var(--accent);
}

.kp-pts {
  display: flex;
  flex-direction: column;
  gap: 1px;
  margin-left: 8px;
  padding-left: 6px;
  border-left: 1px dashed var(--border);
}

.kp-pt-row {
  display: flex;
  align-items: center;
  gap: 2px;
  min-width: 0;
}

.kp-pt-row .kp-pt {
  flex: 1 1 auto;
}

.kp-play {
  flex: 0 0 auto;
  width: 26px;
  height: 26px;
  display: grid;
  place-items: center;
  padding: 0;
  border: 1px solid transparent;
  border-radius: var(--r-chip);
  background: transparent;
  color: var(--text-3);
  opacity: 0.72;
  cursor: pointer;
  transition: opacity var(--dur-fast), background-color var(--dur-fast), border-color var(--dur-fast), color var(--dur-fast);
}

.kp-pt-row:hover .kp-play,
.kp-play:hover,
.kp-play:focus-visible {
  opacity: 1;
  background: var(--bg-subtle);
  border-color: transparent;
  color: var(--text-1);
}

.kp-row {
  position: relative;
  display: flex;
  align-items: baseline;
  gap: 6px;
  width: 100%;
  min-width: 0;
  padding: 5px 7px;
  border: 0;
  border-radius: var(--r-chip);
  background: transparent;
  color: var(--text-2);
  font-size: var(--fs-sm);
  text-align: left;
  cursor: pointer;
  transition: background-color var(--dur-fast), color var(--dur-fast);
}

.kp-sec {
  flex: 1 1 auto;
  min-width: 0;
  color: var(--text-1);
  font-weight: 700;
}

button.kp-row:hover {
  background: var(--bg-subtle);
  color: var(--text-1);
}

.kp-pt {
  padding-left: 16px;
}

.kp-pt::before {
  content: '';
  position: absolute;
  left: 6px;
  top: 12px;
  width: 4px;
  height: 4px;
  border-radius: 50%;
  background: var(--border-strong);
  transition: background-color var(--dur-fast);
}

.kp-pt.on::before {
  background: var(--accent);
}

.kp-row.on {
  background: var(--accent-weak);
  color: var(--accent);
  font-weight: 600;
}

.kp-row.empty {
  cursor: default;
}

.kp-pt.empty .kn,
.kp-sec.empty .kn {
  color: var(--text-3);
}

button.kp-row.empty:hover {
  background: transparent;
}

.kp-sec-cnt {
  flex: 0 0 auto;
  align-self: flex-start;
  margin-top: 2px;
  padding: 0 5px;
  border-radius: var(--r-pill);
  background: var(--bg-subtle);
  color: var(--text-2);
  font-size: 10px;
  font-weight: 600;
  line-height: 15px;
}

/* 知识点名字要看全：放不下就折成两行，再长才省略 */
.kn {
  flex: 1;
  min-width: 0;
  display: -webkit-box;
  -webkit-box-orient: vertical;
  -webkit-line-clamp: 2;
  line-clamp: 2;
  overflow: hidden;
  line-height: 1.45;
  word-break: break-all;
}

.kpg {
  flex: 0 0 auto;
  align-self: flex-start;
  margin-top: 1px;
  padding: 1px 6px;
  border-radius: var(--r-pill);
  background: var(--bg-subtle);
  color: var(--text-2);
  font-size: 11px;
  font-weight: 500;
  line-height: 16px;
  white-space: nowrap;
}

.kpg.empty {
  padding: 1px 4px;
  background: transparent;
  color: var(--text-3);
}

.kp-row.on .kpg {
  background: var(--bg-surface);
  color: var(--accent);
  font-weight: 600;
}

.kp-gen {
  padding: 8px 4px 2px;
}

.kp-gen .el-button {
  width: 100%;
}

.paid {
  margin-left: 6px;
  padding: 0 5px;
  border-radius: var(--r-xs);
  background: var(--bg-subtle);
  color: var(--text-3);
  font-size: 10px;
  font-style: normal;
  line-height: 16px;
}

.none {
  margin: 8px 10px;
  color: var(--text-3);
  font-size: var(--fs-sm);
}

.move {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: 4px 4px 0;
}
</style>
