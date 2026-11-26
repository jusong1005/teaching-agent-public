<script setup lang="ts">
/** 左侧导航：松石青工作室主导航 + 可收起课程列表 + 底部设置区。 */
import { computed, onBeforeUnmount, reactive, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import AppIcon from '@/components/AppIcon.vue'
import BatchEditChaptersDialog from '@/components/BatchEditChaptersDialog.vue'
import ContextMenu from '@/components/ContextMenu.vue'
import { rememberedPage } from '@/components/course/SlidesPane.vue'
import { createGroup, deleteChapter, deleteGroup, moveChapterToGroup, renameGroup } from '@/lib/courseGroups'
import { divider, type MenuEntry } from '@/lib/menu'
import { useLiveStore, type ChapterItem, type CourseGroup } from '@/stores/live'

const route = useRoute()
const router = useRouter()
const live = useLiveStore()

const TAB_KEY = 'ta.courseTab'
type ModuleId = 'overview' | 'slides' | 'editor' | 'exercises' | 'exams' | 'graph'

const COURSE_MODULES: { id: ModuleId; label: string; icon: string }[] = [
  { id: 'overview', label: '概览', icon: 'gauge' },
  { id: 'slides', label: '课件', icon: 'presentation' },
  { id: 'editor', label: '编辑讲义', icon: 'pencil' },
  { id: 'exercises', label: '习题', icon: 'graduation' },
  { id: 'exams', label: '试卷', icon: 'file' },
  { id: 'graph', label: '知识图谱', icon: 'network' },
]

const VALID_TABS = new Set(['overview', 'slides', 'exercises', 'exams', 'graph'])

const COURSES_OPEN_KEY = 'ta.rail.coursesOpen'

function initialCoursesOpen(): boolean {
  try {
    const saved = localStorage.getItem(COURSES_OPEN_KEY)
    if (saved !== null) return saved !== '0'
  } catch {
    /* ignore */
  }
  return true
}

const coursesOpen = ref(initialCoursesOpen())

function toggleCourses() {
  coursesOpen.value = !coursesOpen.value
  try {
    localStorage.setItem(COURSES_OPEN_KEY, coursesOpen.value ? '1' : '0')
  } catch {
    /* ignore */
  }
}

const onCourses = computed(() => route.path.startsWith('/courses'))
const onCoursePage = computed(() => route.path === '/courses')
const onSlideEditor = computed(() => route.name === 'slides')
const canExpandCourses = computed(() => !mini.value && live.online)
const showCourses = computed(() => canExpandCourses.value && coursesOpen.value)
const showModules = computed(() => live.online && live.groups.length > 0)

function onCoursesHeaderClick() {
  if (canExpandCourses.value && onCourses.value) {
    toggleCourses()
    return
  }
  try {
    localStorage.setItem(TAB_KEY, 'overview')
  } catch {
    /* ignore */
  }
  void router.push({ path: '/courses', query: { tab: 'overview' } })
}

const activeModule = computed<ModuleId | ''>(() => {
  if (onSlideEditor.value) return 'editor'
  if (!onCoursePage.value) return ''
  if (route.query.focus === 'generate') return 'overview'
  const q = String(route.query.tab ?? '')
  if (VALID_TABS.has(q)) return q as ModuleId
  return 'overview'
})

function open(path: string) {
  if (route.fullPath !== path) void router.push(path)
}

function openModule(id: ModuleId) {
  if (id === 'editor') {
    if (!live.currentId) return
    const targetPage = rememberedPage(live.currentId)
    void router.push(`/courses/${encodeURIComponent(live.currentId)}/slides/${targetPage}`)
    return
  }
  try {
    localStorage.setItem(TAB_KEY, id)
  } catch {
    /* ignore */
  }
  if (onCoursePage.value) {
    const { play: _play, focus: _focus, ...rest } = route.query
    void router.replace({ query: { ...rest, tab: id } })
  } else {
    void router.push({ path: '/courses', query: { tab: id } })
  }
}

/** 每门课程下的 PPT / 章节子目录展开状态（当前选中课程默认展开） */
const expandedGroups = ref<Record<string, boolean>>({})

function isGroupExpanded(group: CourseGroup): boolean {
  if (!group.chapters.length) return false
  if (group.id in expandedGroups.value) return expandedGroups.value[group.id]
  return live.currentGroup?.id === group.id
}

function toggleGroupExpand(group: CourseGroup) {
  if (!group.chapters.length) return
  expandedGroups.value = {
    ...expandedGroups.value,
    [group.id]: !isGroupExpanded(group),
  }
}

function chapterLabel(ch: ChapterItem): string {
  return (ch.summary?.title || ch.id).replace(/\.(pptx?|pdf)$/i, '')
}

async function openGroup(group: CourseGroup) {
  if (onCoursePage.value && live.currentGroup?.id === group.id) {
    if (group.chapters.length) toggleGroupExpand(group)
    return
  }
  await live.selectGroup(group.id)
  if (group.chapters.length) {
    expandedGroups.value = { ...expandedGroups.value, [group.id]: true }
  }
  try {
    localStorage.setItem(TAB_KEY, 'overview')
  } catch {
    /* ignore */
  }
  void router.push({ path: '/courses', query: { tab: 'overview' } })
}

async function openChapter(group: CourseGroup, chapter: ChapterItem) {
  if (live.currentGroup?.id !== group.id) await live.selectGroup(group.id)
  expandedGroups.value = { ...expandedGroups.value, [group.id]: true }
  if (chapter.summary) {
    if (live.currentId !== chapter.id) await live.selectCourse(chapter.id)
    if (onSlideEditor.value) {
      void router.push(`/courses/${encodeURIComponent(chapter.id)}/slides/${rememberedPage(chapter.id)}`)
      return
    }
    if (onCoursePage.value && activeModule.value === 'graph') {
      try {
        localStorage.setItem(TAB_KEY, 'slides')
      } catch {
        /* ignore */
      }
      void router.push({ path: '/courses', query: { tab: 'slides', chapter: chapter.id } })
      return
    }
    if (onCoursePage.value && activeModule.value !== 'exams') {
      void router.replace({ query: { ...route.query, chapter: chapter.id } })
    } else {
      try {
        localStorage.setItem(TAB_KEY, 'overview')
      } catch {
        /* ignore */
      }
      void router.push({ path: '/courses', query: { tab: 'overview', chapter: chapter.id } })
    }
    return
  }
  try {
    localStorage.setItem(TAB_KEY, 'overview')
  } catch {
    /* ignore */
  }
  void router.push({ path: '/courses', query: { tab: 'overview', chapter: chapter.id } })
}

async function newGroup() {
  if (await createGroup()) {
    if (!onCoursePage.value) void router.push('/courses')
  }
}

const menu = reactive({ open: false, x: 0, y: 0, group: null as CourseGroup | null })

const menuItems = computed<MenuEntry[]>(() => {
  const g = menu.group
  const items: MenuEntry[] = [
    { key: 'import', label: '导入课件…', icon: 'upload' },
    { key: 'rename', label: '重命名', icon: 'pencil', disabled: g?.virtual },
  ]
  if (g && g.chapters.length > 0) {
    items.push({ key: 'batch-edit', label: '批量编辑课件…', icon: 'list-checks' })
  }
  items.push(divider())
  items.push({ key: 'delete', label: '删除课程', icon: 'trash', danger: true, disabled: g?.virtual })
  return items
})

function openMenu(group: CourseGroup, event: MouseEvent, fromButton = false) {
  chapterMenu.open = false
  menu.group = group
  if (fromButton) {
    const rect = (event.currentTarget as HTMLElement).getBoundingClientRect()
    menu.x = rect.right - 4
    menu.y = rect.bottom + 4
  } else {
    menu.x = event.clientX
    menu.y = event.clientY
  }
  menu.open = true
}

const batchEdit = reactive({
  open: false,
  groupId: '',
  selectedIds: [] as string[],
})

function openBatchEdit(groupId = '', selectedIds: string[] = []) {
  batchEdit.groupId = groupId
  batchEdit.selectedIds = selectedIds
  batchEdit.open = true
}

function onBatchDeleted(ids: string[]) {
  if (onSlideEditor.value && ids.includes(String(route.params.courseId ?? ''))) {
    void router.push('/courses')
  }
}

function onBatchMoved(targetGroupId: string) {
  if (targetGroupId) expandedGroups.value = { ...expandedGroups.value, [targetGroupId]: true }
}

async function runMenu(key: string) {
  const group = menu.group
  if (!group) return
  if (key === 'import') {
    await live.selectGroup(group.id)
    void router.push({ path: '/courses', query: { ...(onCoursePage.value ? route.query : {}), import: group.virtual ? '-' : group.id } })
  } else if (key === 'rename') await renameGroup(group)
  else if (key === 'batch-edit') openBatchEdit(group.id)
  else if (key === 'delete') await deleteGroup(group)
}

/* ---------------------------------------------------------- 拖拽课件跨课程移动 + 课件右键移动 */

const DRAG_THRESHOLD = 6
let suppressChapterClick = false

const drag = reactive({
  pending: false,
  active: false,
  startX: 0,
  startY: 0,
  x: 0,
  y: 0,
  chapter: null as ChapterItem | null,
  fromGroup: null as CourseGroup | null,
  overGroupId: '',
  overNew: false,
})

const dropTargetGroup = computed(() =>
  drag.overGroupId ? live.groups.find((g) => g.id === drag.overGroupId) ?? null : null,
)

function updateDropHit(clientX: number, clientY: number) {
  const els = document.elementsFromPoint(clientX, clientY)
  let hitGroup = ''
  let hitNew = false
  for (const el of els) {
    if (!(el instanceof HTMLElement)) continue
    const groupEl = el.closest('[data-drop-group]') as HTMLElement | null
    if (groupEl) {
      const gid = groupEl.dataset.dropGroup || ''
      if (gid && gid !== drag.fromGroup?.id) {
        hitGroup = gid
      }
      break
    }
    const newEl = el.closest('[data-drop-new]') as HTMLElement | null
    if (newEl) {
      hitNew = true
      break
    }
  }
  drag.overGroupId = hitGroup
  drag.overNew = hitNew
}

function cleanupDragListeners() {
  window.removeEventListener('pointermove', onWindowPointerMove)
  window.removeEventListener('pointerup', onWindowPointerUp)
  window.removeEventListener('pointercancel', cancelDrag)
  window.removeEventListener('keydown', onDragKeyDown)
  document.body.style.userSelect = ''
  document.body.style.cursor = ''
}

function resetDragState() {
  drag.pending = false
  drag.active = false
  drag.chapter = null
  drag.fromGroup = null
  drag.overGroupId = ''
  drag.overNew = false
}

function cancelDrag() {
  cleanupDragListeners()
  resetDragState()
}

function onDragKeyDown(event: KeyboardEvent) {
  if (event.key === 'Escape') cancelDrag()
}

function onWindowPointerMove(event: PointerEvent) {
  if (!drag.pending && !drag.active) return
  if (!drag.active) {
    const dx = event.clientX - drag.startX
    const dy = event.clientY - drag.startY
    if (dx * dx + dy * dy < DRAG_THRESHOLD * DRAG_THRESHOLD) return
    drag.active = true
    suppressChapterClick = true
    document.body.style.userSelect = 'none'
    document.body.style.cursor = 'grabbing'
  }
  drag.x = event.clientX
  drag.y = event.clientY
  updateDropHit(event.clientX, event.clientY)
}

async function onWindowPointerUp(event: PointerEvent) {
  const wasActive = drag.active
  const chapter = drag.chapter
  const fromGroup = drag.fromGroup
  if (wasActive) updateDropHit(event.clientX, event.clientY)
  const targetId = drag.overGroupId
  const dropToNew = drag.overNew
  cleanupDragListeners()
  resetDragState()

  if (wasActive) {
    window.setTimeout(() => {
      suppressChapterClick = false
    }, 80)
  }
  if (!wasActive || !chapter || !fromGroup) return

  if (dropToNew) {
    const newId = await createGroup([chapter.id])
    if (newId) {
      expandedGroups.value = { ...expandedGroups.value, [newId]: true }
    }
    return
  }
  if (!targetId || targetId === fromGroup.id) return
  const targetGroup = live.groups.find((g) => g.id === targetId)
  if (!targetGroup) return
  const ok = await moveChapterToGroup(chapter.id, chapterLabel(chapter), targetGroup)
  if (ok) {
    expandedGroups.value = { ...expandedGroups.value, [targetGroup.id]: true }
  }
}

function onChapterPointerDown(group: CourseGroup, chapter: ChapterItem, event: PointerEvent) {
  if (event.button !== 0) return
  drag.pending = true
  drag.active = false
  drag.startX = event.clientX
  drag.startY = event.clientY
  drag.x = event.clientX
  drag.y = event.clientY
  drag.chapter = chapter
  drag.fromGroup = group
  drag.overGroupId = ''
  drag.overNew = false
  window.addEventListener('pointermove', onWindowPointerMove)
  window.addEventListener('pointerup', onWindowPointerUp)
  window.addEventListener('pointercancel', cancelDrag)
  window.addEventListener('keydown', onDragKeyDown)
}

function onChapterClick(group: CourseGroup, chapter: ChapterItem) {
  if (suppressChapterClick) {
    suppressChapterClick = false
    return
  }
  void openChapter(group, chapter)
}

onBeforeUnmount(cancelDrag)

/** 课件行右键菜单：方便无拖拽场景下移至其他课程 */
const chapterMenu = reactive({
  open: false,
  x: 0,
  y: 0,
  group: null as CourseGroup | null,
  chapter: null as ChapterItem | null,
})

const chapterMenuItems = computed<MenuEntry[]>(() => {
  const from = chapterMenu.group
  const ch = chapterMenu.chapter
  if (!from || !ch) return []
  const targets = live.groups.filter((g) => g.id !== from.id)
  const items: MenuEntry[] = targets.map((g) => ({
    key: `move:${g.id}`,
    label: `移至「${g.name}」`,
    icon: 'folder',
  }))
  if (items.length) items.push(divider())
  items.push({ key: 'move-new', label: '移至新建课程…', icon: 'folder-plus' })
  items.push({ key: 'batch-edit', label: '批量编辑课件…', icon: 'list-checks' })
  items.push(divider())
  items.push({ key: 'delete', label: '删除课件', icon: 'trash', danger: true })
  return items
})

function openChapterMenu(group: CourseGroup, chapter: ChapterItem, event: MouseEvent) {
  menu.open = false
  chapterMenu.group = group
  chapterMenu.chapter = chapter
  chapterMenu.x = event.clientX
  chapterMenu.y = event.clientY
  chapterMenu.open = true
}

async function runChapterMenu(key: string) {
  const chapter = chapterMenu.chapter
  if (!chapter) return
  if (key === 'delete') {
    const deleted = await deleteChapter(chapter)
    if (deleted && onSlideEditor.value && String(route.params.courseId ?? '') === chapter.id) {
      void router.push('/courses')
    }
    return
  }
  if (key === 'batch-edit') {
    openBatchEdit(chapterMenu.group?.id ?? '', [chapter.id])
    return
  }
  if (key === 'move-new') {
    const newId = await createGroup([chapter.id])
    if (newId) expandedGroups.value = { ...expandedGroups.value, [newId]: true }
    return
  }
  if (key.startsWith('move:')) {
    const targetId = key.slice(5)
    const targetGroup = live.groups.find((g) => g.id === targetId)
    if (!targetGroup) return
    const ok = await moveChapterToGroup(chapter.id, chapterLabel(chapter), targetGroup)
    if (ok) expandedGroups.value = { ...expandedGroups.value, [targetGroup.id]: true }
  }
}

const MINI_KEY = 'ta.rail.mini'

function initialMini(): boolean {
  try {
    const saved = localStorage.getItem(MINI_KEY)
    if (saved !== null) return saved === '1'
  } catch {
    /* ignore */
  }
  return window.innerWidth < 1100
}

const mini = ref(initialMini())

function toggleMini() {
  mini.value = !mini.value
  try {
    localStorage.setItem(MINI_KEY, mini.value ? '1' : '0')
  } catch {
    /* ignore */
  }
}

const running = computed(() => live.runningJobs.length)
</script>

<template>
  <nav class="rail" :class="{ mini }">
    <div class="rail-main">
      <div v-if="!mini" class="rail-section">工作区</div>
      <div class="rail-head-row">
        <button
          type="button"
          class="rail-btn rail-btn--courses"
          :class="{ on: onCourses && !canExpandCourses && !showModules, parent: onCourses && canExpandCourses }"
          :aria-expanded="canExpandCourses ? coursesOpen : undefined"
          :title="mini ? '课程' : (coursesOpen ? '收起课程列表' : '展开课程列表')"
          @click="onCoursesHeaderClick"
        >
          <AppIcon name="library" :size="17" />
          <span class="text">课程</span>
          <span v-if="canExpandCourses && !coursesOpen && live.groups.length" class="courses-cnt num">{{ live.groups.length }}</span>
          <span
            v-if="canExpandCourses"
            class="courses-chev"
            :class="{ open: coursesOpen }"
            :title="coursesOpen ? '收起课程列表' : '展开课程列表'"
            @click.stop="toggleCourses"
          >
            <AppIcon name="chevron-right" :size="14" />
          </span>
        </button>
      </div>

      <div v-if="showCourses" class="courses" :class="{ 'is-dragging': drag.active }" role="list" aria-label="课程">
        <div
          v-for="g in live.groups"
          :key="g.id"
          class="course-group"
          :class="{ 'drop-target': drag.active && drag.overGroupId === g.id }"
          :data-drop-group="g.id"
          role="listitem"
        >
          <div class="course-row" :class="{ 'menu-on': menu.open && menu.group?.id === g.id }">
            <button
              type="button"
              class="course"
              :class="{ on: onCourses && live.currentGroup?.id === g.id, virtual: g.virtual }"
              :aria-expanded="g.chapters.length ? isGroupExpanded(g) : undefined"
              :title="g.name"
              @click="openGroup(g)"
              @contextmenu.prevent="openMenu(g, $event)"
            >
              <span
                v-if="g.chapters.length"
                class="c-chev"
                :class="{ open: isGroupExpanded(g) }"
                :title="isGroupExpanded(g) ? '收起课件列表' : '展开课件列表'"
                @click.stop="toggleGroupExpand(g)"
              >
                <AppIcon name="chevron-right" :size="12" />
              </span>
              <span v-else class="cdot" />
              <span class="cname">{{ g.name }}</span>
              <span class="ccount num">{{ g.chapters.length }}</span>
            </button>
            <button type="button" class="more" tabindex="-1" title="更多" aria-haspopup="menu" @click.stop="openMenu(g, $event, true)">
              <AppIcon name="ellipsis" :size="14" />
            </button>
          </div>

          <div
            v-if="g.chapters.length && isGroupExpanded(g)"
            class="course-chapters"
            role="group"
            :aria-label="`${g.name} 的课件`"
          >
            <button
              v-for="ch in g.chapters"
              :key="ch.id"
              type="button"
              class="chapter-item"
              :class="{
                on: onCourses && live.currentGroup?.id === g.id && live.currentId === ch.id && Boolean(ch.summary),
                pending: !ch.summary,
                dragging: drag.active && drag.chapter?.id === ch.id,
              }"
              :title="`${chapterLabel(ch)}${ch.summary ? '' : '（未生成）'} · 拖动可移入其他课程`"
              @pointerdown="onChapterPointerDown(g, ch, $event)"
              @click="onChapterClick(g, ch)"
              @contextmenu.prevent="openChapterMenu(g, ch, $event)"
            >
              <AppIcon :name="ch.summary ? 'presentation' : 'file'" :size="12" class="ch-ico" />
              <span class="ch-name">{{ chapterLabel(ch) }}</span>
              <span v-if="!ch.summary" class="ch-tag">未生成</span>
              <span
                v-else-if="ch.summary.reviewFlags.length"
                class="ch-warn-dot"
                :title="`待复核 ${ch.summary.reviewFlags.length} 项`"
              />
            </button>
          </div>
        </div>
        <button
          type="button"
          class="course add"
          :class="{ 'drop-target': drag.active && drag.overNew }"
          data-drop-new="1"
          @click="newGroup"
        >
          <AppIcon name="folder-plus" :size="14" />
          <span class="cname">{{ drag.active && drag.overNew ? '松开新建课程并移入' : '新建课程' }}</span>
        </button>
      </div>

      <div v-if="showModules" class="rail-group">
        <div v-if="!mini" class="rail-section rail-section--cur">
          <span>当前课程</span>
          <span v-if="!coursesOpen && live.currentGroup" class="rail-cur-name" :title="live.currentGroup.name">
            {{ live.currentGroup.name }}
          </span>
        </div>
        <div v-else class="rail-sep" />
        <button
          v-for="m in COURSE_MODULES"
          :key="m.id"
          type="button"
          class="rail-btn rail-mod"
          :class="{ on: activeModule === m.id }"
          :disabled="m.id === 'editor' && !live.currentId"
          :title="mini ? m.label : undefined"
          @click="openModule(m.id)"
        >
          <AppIcon :name="m.icon" :size="16" />
          <span class="text">{{ m.label }}</span>
        </button>
      </div>

      <div v-if="!mini" class="rail-section rail-section--sys">系统</div>
      <div v-else class="rail-sep" />
      <button
        class="rail-btn"
        :class="{ on: route.path === '/tasks' }"
        :title="mini ? '任务' : undefined"
        @click="open('/tasks')"
      >
        <AppIcon name="list-checks" :size="17" />
        <span class="text">任务</span>
        <span v-if="running" class="badge num">{{ running }}</span>
      </button>
    </div>

    <div class="rail-foot">
      <button class="rail-btn" :class="{ on: route.path === '/setup' }" :title="mini ? '初始设置' : undefined" @click="open('/setup')">
        <AppIcon name="rocket" :size="16" />
        <span class="text">初始设置</span>
      </button>
      <button
        class="rail-btn"
        :class="{ on: route.name === 'settings' }"
        :title="mini ? '设置' : undefined"
        @click="open('/settings')"
      >
        <AppIcon name="settings" :size="16" />
        <span class="text">设置</span>
      </button>
      <button class="rail-btn fold" :title="mini ? '展开导航' : undefined" @click="toggleMini">
        <AppIcon :name="mini ? 'chevron-right' : 'chevron-left'" :size="16" />
        <span class="text">收起导航</span>
      </button>
    </div>

    <ContextMenu
      v-model:open="menu.open"
      :x="menu.x"
      :y="menu.y"
      :items="menuItems"
      :title="menu.group?.name ?? ''"
      :hint="menu.group ? `${menu.group.chapters.length} 章` : ''"
      @select="runMenu"
    />

    <ContextMenu
      v-model:open="chapterMenu.open"
      :x="chapterMenu.x"
      :y="chapterMenu.y"
      :items="chapterMenuItems"
      :title="chapterMenu.chapter ? chapterLabel(chapterMenu.chapter) : ''"
      :hint="chapterMenu.group ? `当前在「${chapterMenu.group.name}」` : ''"
      @select="runChapterMenu"
    />

    <Teleport to="body">
      <div
        v-if="drag.active && drag.chapter"
        class="rail-drag-ghost"
        :style="{ left: `${drag.x + 14}px`, top: `${drag.y + 12}px` }"
      >
        <AppIcon :name="drag.chapter.summary ? 'presentation' : 'file'" :size="13" />
        <span class="ghost-title">{{ chapterLabel(drag.chapter) }}</span>
        <span v-if="dropTargetGroup" class="ghost-target">→ 移至「{{ dropTargetGroup.name }}」</span>
        <span v-else-if="drag.overNew" class="ghost-target">→ 新建课程并移入</span>
      </div>
    </Teleport>

    <BatchEditChaptersDialog
      v-model="batchEdit.open"
      :initial-group-id="batchEdit.groupId"
      :initial-selected-ids="batchEdit.selectedIds"
      @deleted="onBatchDeleted"
      @moved="onBatchMoved"
    />
  </nav>
</template>

<style scoped>
.rail {
  width: var(--w-rail);
  flex: 0 0 auto;
  display: flex;
  flex-direction: column;
  justify-content: space-between;
  padding: 10px 10px 10px;
  background: var(--bg-rail);
  transition: width var(--dur) var(--ease);
  overflow: hidden;
}

.rail.mini {
  width: var(--w-rail-mini);
  padding-left: 8px;
  padding-right: 8px;
}

.rail-main {
  flex: 1 1 auto;
  min-height: 0;
  overflow-y: auto;
  display: flex;
  flex-direction: column;
  gap: 3px;
}

.rail-section {
  padding: 2px 10px 4px;
  font-size: 11px;
  font-weight: 700;
  letter-spacing: 0.08em;
  color: var(--text-3);
}

.rail-section--sys {
  margin-top: 6px;
}

.rail-section--cur {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
}

.rail-cur-name {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 11px;
  font-weight: 500;
  letter-spacing: 0;
  color: var(--accent);
}

.rail-head-row {
  position: relative;
}

.rail-btn--courses {
  padding-right: 8px;
}

.courses-cnt {
  margin-left: auto;
  padding: 0 5px;
  border-radius: 999px;
  background: color-mix(in srgb, var(--text-1) 7%, transparent);
  color: var(--text-3);
  font-size: 11px;
  font-weight: 600;
  line-height: 17px;
}

.courses-chev {
  margin-left: auto;
  width: 22px;
  height: 22px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  border-radius: 6px;
  color: var(--text-3);
  transition: transform var(--dur-fast) var(--ease), background-color var(--dur-fast), color var(--dur-fast);
}

.courses-cnt + .courses-chev {
  margin-left: 2px;
}

.courses-chev.open {
  transform: rotate(90deg);
}

.courses-chev:hover {
  background: color-mix(in srgb, var(--text-1) 8%, transparent);
  color: var(--text-1);
}

.rail-group {
  display: flex;
  flex-direction: column;
  gap: 2px;
  margin-top: 2px;
}

.rail-sep {
  height: 1px;
  margin: 4px 6px;
  background: var(--border);
}

.rail-mod {
  height: 32px;
  font-size: var(--fs-sm);
}

.rail-btn:disabled {
  opacity: 0.42;
  cursor: not-allowed;
}

.rail-btn:disabled:hover {
  background: transparent;
  color: var(--text-2);
}

.rail-foot {
  flex: 0 0 auto;
  display: flex;
  flex-direction: column;
  gap: 2px;
  padding-top: 8px;
  border-top: 1px solid var(--border);
}

.rail-btn {
  position: relative;
  width: 100%;
  height: 36px;
  flex: 0 0 auto;
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 0 11px;
  border: 0;
  border-radius: var(--r-btn);
  background: transparent;
  color: var(--text-2);
  font-size: var(--fs-md);
  white-space: nowrap;
  cursor: pointer;
  transition: background-color var(--dur-fast), color var(--dur-fast), box-shadow var(--dur-fast);
}

.rail.mini .rail-btn {
  justify-content: center;
  padding: 0;
}

.rail.mini .text {
  display: none;
}

.rail-btn:hover {
  background: color-mix(in srgb, var(--text-1) 6%, transparent);
  color: var(--text-1);
}

.rail-btn.on {
  background: var(--accent-fill);
  color: var(--text-inverse);
  font-weight: 600;
  box-shadow: var(--shadow-1);
}

.rail-btn.parent {
  color: var(--text-1);
  font-weight: 700;
}

.courses {
  flex: 0 1 auto;
  min-height: 0;
  max-height: min(42vh, 300px);
  overflow-y: auto;
  display: flex;
  flex-direction: column;
  gap: 2px;
  margin: 2px 0 6px 16px;
  padding-left: 9px;
  border-left: 1px solid var(--border-strong);
}

.course-group {
  display: flex;
  flex-direction: column;
  gap: 2px;
  border-radius: 8px;
  transition: background-color var(--dur-fast), box-shadow var(--dur-fast);
}

.course-group.drop-target {
  background: var(--accent-weak);
  box-shadow: inset 0 0 0 1.5px var(--accent-fill);
}

.course-group.drop-target > .course-row > .course:not(.on) {
  color: var(--accent);
  font-weight: 600;
}

.course.add.drop-target {
  background: var(--accent-weak);
  box-shadow: inset 0 0 0 1.5px var(--accent-fill);
}

.chapter-item.dragging {
  opacity: 0.36;
}

.courses.is-dragging .chapter-item {
  cursor: grabbing;
}

.course-row {
  position: relative;
}

.course {
  width: 100%;
  height: 31px;
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 0 28px 0 7px;
  border: 0;
  border-radius: 7px;
  background: transparent;
  color: var(--text-2);
  font-size: var(--fs-sm);
  text-align: left;
  white-space: nowrap;
  cursor: pointer;
  transition: background-color var(--dur-fast), color var(--dur-fast);
}

.c-chev {
  width: 16px;
  height: 16px;
  flex: 0 0 auto;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  border-radius: 4px;
  color: var(--text-3);
  transition: transform var(--dur-fast) var(--ease), color var(--dur-fast);
}

.c-chev.open {
  transform: rotate(90deg);
}

.course.on .c-chev {
  color: rgba(255, 255, 255, 0.85);
}

.cdot {
  width: 5px;
  height: 5px;
  margin: 0 5px;
  border-radius: 50%;
  background: var(--border-strong);
  flex: 0 0 auto;
}

.course-chapters {
  display: flex;
  flex-direction: column;
  gap: 1px;
  margin: 1px 0 3px 12px;
  padding-left: 7px;
  border-left: 1px dashed var(--border-strong);
}

.chapter-item {
  width: 100%;
  height: 27px;
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 0 7px;
  border: 0;
  border-radius: 6px;
  background: transparent;
  color: var(--text-2);
  font-size: 12px;
  text-align: left;
  white-space: nowrap;
  cursor: pointer;
  transition: background-color var(--dur-fast), color var(--dur-fast);
}

.chapter-item:hover {
  background: color-mix(in srgb, var(--text-1) 6%, transparent);
  color: var(--text-1);
}

.chapter-item.on {
  background: var(--accent-weak);
  color: var(--accent);
  font-weight: 600;
}

.chapter-item.pending {
  color: var(--text-3);
}

.ch-ico {
  flex: 0 0 auto;
  opacity: 0.78;
}

.chapter-item.on .ch-ico {
  opacity: 1;
}

.ch-name {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
}

.ch-tag {
  flex: 0 0 auto;
  padding: 0 4px;
  border-radius: 4px;
  background: color-mix(in srgb, var(--text-1) 6%, transparent);
  color: var(--text-3);
  font-size: 10px;
  line-height: 15px;
}

.ch-warn-dot {
  flex: 0 0 auto;
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--warn-fill);
}

.course:hover,
.course-row.menu-on .course {
  background: color-mix(in srgb, var(--text-1) 6%, transparent);
  color: var(--text-1);
}

.course.on {
  background: var(--accent-fill);
  color: var(--text-inverse);
  font-weight: 600;
  box-shadow: var(--shadow-1);
}

.course.on .cdot {
  background: var(--text-inverse);
}

.course.on .ccount {
  background: rgba(0, 0, 0, 0.24);
  color: var(--text-inverse);
}

.course.virtual {
  color: var(--text-2);
}

.course.virtual.on {
  color: var(--text-inverse);
}

.cname {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
}

.ccount {
  flex: 0 0 auto;
  padding: 0 5px;
  border-radius: 999px;
  background: color-mix(in srgb, var(--text-1) 7%, transparent);
  color: var(--text-3);
  font-size: 11px;
  font-weight: 600;
  line-height: 17px;
}

.course.on .ccount {
  background: rgba(0, 0, 0, 0.24);
}

.course-row:hover .ccount,
.course-row:focus-within .ccount,
.course-row.menu-on .ccount {
  visibility: hidden;
}

.more {
  position: absolute;
  top: 3px;
  right: 4px;
  width: 24px;
  height: 24px;
  display: grid;
  place-items: center;
  padding: 0;
  border: 0;
  border-radius: 6px;
  background: transparent;
  color: var(--text-3);
  cursor: pointer;
  opacity: 0;
  pointer-events: none;
}

.course.on + .more {
  color: rgba(255, 255, 255, 0.85);
}

.course-row:hover .more,
.course-row:focus-within .more,
.course-row.menu-on .more {
  opacity: 1;
  pointer-events: auto;
}

.more:hover {
  background: var(--border);
  color: var(--text-1);
}

.course.add {
  margin-top: 2px;
  padding-right: 10px;
  color: var(--accent);
  font-weight: 600;
}

.course.add .cname {
  flex: 0 1 auto;
}

.course.add:hover {
  background: var(--accent-weak);
  color: var(--accent);
}

.fold {
  color: var(--text-3);
}

.badge {
  margin-left: auto;
  min-width: 20px;
  height: 18px;
  padding: 0 6px;
  border-radius: 999px;
  background: var(--accent-weak);
  color: var(--accent);
  font-size: 11px;
  font-weight: 700;
  line-height: 18px;
  text-align: center;
}

.rail-btn.on .badge {
  background: rgba(0, 0, 0, 0.24);
  color: var(--text-inverse);
}

.rail.mini .badge {
  position: absolute;
  top: 2px;
  right: 2px;
  min-width: 16px;
  height: 16px;
  padding: 0 4px;
  line-height: 16px;
  font-size: 10px;
  background: var(--bg-surface);
  box-shadow: 0 0 0 1px var(--border);
}
</style>

<style>
.rail-drag-ghost {
  position: fixed;
  z-index: 9999;
  pointer-events: none;
  display: inline-flex;
  align-items: center;
  gap: 7px;
  max-width: 340px;
  padding: 6px 11px;
  border-radius: 9px;
  background: var(--bg-surface, #fff);
  border: 1px solid color-mix(in srgb, var(--accent-fill, #0f766e) 55%, transparent);
  box-shadow: 0 10px 28px rgba(15, 23, 42, 0.16);
  color: var(--text-1, #0f172a);
  font-size: 12px;
  font-weight: 500;
  white-space: nowrap;
}

.rail-drag-ghost .ghost-title {
  max-width: 165px;
  overflow: hidden;
  text-overflow: ellipsis;
}

.rail-drag-ghost .ghost-target {
  padding: 1px 7px;
  border-radius: 999px;
  background: var(--accent-fill, #0f766e);
  color: #fff;
  font-size: 11px;
  font-weight: 600;
}
</style>
