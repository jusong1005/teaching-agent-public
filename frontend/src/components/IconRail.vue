<script setup lang="ts">
/** 左侧 52px 极细图标轨 + 可呼出磨砂课程目录抽屉（完整保留课程树、拖拽归类、右键菜单与批量编辑）。 */
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { NavigationFailureType, isNavigationFailure, useRoute, useRouter } from 'vue-router'

import AppIcon from '@/components/AppIcon.vue'
import BatchEditChaptersDialog from '@/components/BatchEditChaptersDialog.vue'
import ContextMenu from '@/components/ContextMenu.vue'
import { rememberedPage } from '@/components/course/SlidesPane.vue'
import { createGroup, deleteChapter, deleteGroup, moveChapterToGroup, renameGroup, ungroupGroup } from '@/lib/courseGroups'
import { divider, type MenuEntry } from '@/lib/menu'
import { setupSeen } from '@/lib/setup'
import { useLiveStore, type ChapterItem, type CourseGroup } from '@/stores/live'
import { useProviderStore } from '@/stores/providers'
import { useUpdaterStore } from '@/stores/updater'

const route = useRoute()
const router = useRouter()
const live = useLiveStore()
const providers = useProviderStore()
const updater = useUpdaterStore()
const showSetupRailBtn = computed(() => !providers.hasOwnKey && !setupSeen() && route.path !== '/setup')

const TAB_KEY = 'ta.courseTab'
const PIN_KEY = 'ta.courseDrawerPinned'
type ModuleId = 'overview' | 'slides' | 'editor' | 'exercises' | 'exams' | 'graph'

function loadPinned(): boolean {
  try {
    return localStorage.getItem(PIN_KEY) === '1'
  } catch {
    return false
  }
}

function savePinned(v: boolean) {
  try {
    localStorage.setItem(PIN_KEY, v ? '1' : '0')
  } catch {
    /* ignore */
  }
}

const COURSE_MODULES: { id: ModuleId; label: string; icon: string }[] = [
  { id: 'overview', label: '概览', icon: 'gauge' },
  { id: 'slides', label: '课件', icon: 'presentation' },
  { id: 'editor', label: '编辑讲稿', icon: 'pencil' },
  { id: 'exercises', label: '习题', icon: 'graduation' },
  { id: 'exams', label: '试卷', icon: 'file' },
  { id: 'graph', label: '知识图谱', icon: 'network' },
]

const VALID_TABS = new Set(['overview', 'slides', 'exercises', 'exams', 'graph'])

const drawerPinned = ref(loadPinned())
const drawerOpen = ref(drawerPinned.value)

function toggleDrawer(force?: boolean) {
  const next = typeof force === 'boolean' ? force : !drawerOpen.value
  drawerOpen.value = next
  if (!next && drawerPinned.value) {
    drawerPinned.value = false
    savePinned(false)
  }
}

/** 左侧图标轨点击「课程」：在非课程页时直接跳回课程页，在课程页时才开关目录抽屉 */
function onCoursesRailClick() {
  if (!onCourses.value) {
    void router.push('/courses')
    if (!drawerPinned.value) drawerOpen.value = true
    return
  }
  toggleDrawer()
}

function togglePin() {
  const next = !drawerPinned.value
  drawerPinned.value = next
  savePinned(next)
  if (next) drawerOpen.value = true
}

function closeDrawer(force = false) {
  if (!force && drawerPinned.value) return
  drawerOpen.value = false
  if (force && drawerPinned.value) {
    drawerPinned.value = false
    savePinned(false)
  }
}

function onGlobalKeyDown(e: KeyboardEvent) {
  if (e.key === 'Escape' && drawerOpen.value && !drawerPinned.value && !menu.open && !chapterMenu.open) {
    drawerOpen.value = false
  }
}

onMounted(() => window.addEventListener('keydown', onGlobalKeyDown))
onBeforeUnmount(() => window.removeEventListener('keydown', onGlobalKeyDown))

const onCourses = computed(() => route.path.startsWith('/courses'))
const onCoursePage = computed(() => route.path === '/courses')
const onSlideEditor = computed(() => route.name === 'slides')
const showModules = computed(() => live.online && live.groups.length > 0)

watch(
  () => route.fullPath,
  () => {
    if (!drag.active && !drawerPinned.value) drawerOpen.value = false
  },
)

const activeModule = computed<ModuleId | ''>(() => {
  if (onSlideEditor.value) return 'editor'
  if (!onCoursePage.value) return ''
  if (route.query.focus === 'generate') return 'overview'
  const q = String(route.query.tab ?? '')
  if (VALID_TABS.has(q)) return q as ModuleId
  return 'overview'
})

function open(path: string) {
  closeDrawer()
  if (document.activeElement instanceof HTMLElement) document.activeElement.blur()
  if (route.fullPath !== path) void router.push(path)
}

function triggerImport() {
  closeDrawer()
  const g = live.currentGroup
  const target = g && !g.virtual ? g.id : '-'
  void router.push({ path: '/courses', query: { ...(onCoursePage.value ? route.query : {}), import: target } })
}

/** 当前选中的课程分组下可进入编辑讲稿的章节（防止切到全未生成课程时串台打开另一门课） */
const editorChapterId = computed(() => {
  const group = live.currentGroup
  if (!group) return ''
  if (live.currentId && group.chapters.some((c) => c.id === live.currentId && Boolean(c.summary))) {
    return live.currentId
  }
  return group.chapters.find((c) => Boolean(c.summary))?.id ?? ''
})

function openModule(id: ModuleId) {
  closeDrawer()
  if (id === 'editor') {
    const cid = editorChapterId.value
    if (!cid) return
    const targetPage = rememberedPage(cid)
    void router.push(`/courses/${encodeURIComponent(cid)}/slides/${targetPage}`)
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
  // 先路由跳转（若在讲稿编辑页且有未保存改动，让路由守卫先拦截），确认放行后再改 store，避免提前清空 scriptDirty
  if (!onCoursePage.value) {
    const nav = await router.push({ path: '/courses', query: { tab: 'overview' } })
    if (isNavigationFailure(nav, NavigationFailureType.aborted)) return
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
  closeDrawer()
  if (onCoursePage.value) {
    void router.push({ path: '/courses', query: { tab: 'overview' } })
  }
}

async function openChapter(group: CourseGroup, chapter: ChapterItem) {
  const targetRoute = chapter.summary
    ? onSlideEditor.value
      ? `/courses/${encodeURIComponent(chapter.id)}/slides/${rememberedPage(chapter.id)}`
      : onCoursePage.value && activeModule.value === 'graph'
        ? { path: '/courses', query: { tab: 'slides', chapter: chapter.id } }
        : onCoursePage.value && activeModule.value !== 'exams'
          ? { query: { ...route.query, chapter: chapter.id } }
          : { path: '/courses', query: { tab: 'overview', chapter: chapter.id } }
    : { path: '/courses', query: { tab: 'overview', chapter: chapter.id } }

  if (onSlideEditor.value && chapter.id !== String(route.params.courseId ?? '')) {
    const nav = await router.push(targetRoute)
    if (isNavigationFailure(nav, NavigationFailureType.aborted)) return
  }

  if (live.currentGroup?.id !== group.id) await live.selectGroup(group.id)
  expandedGroups.value = { ...expandedGroups.value, [group.id]: true }
  closeDrawer()

  if (chapter.summary) {
    if (live.currentId !== chapter.id) await live.selectCourse(chapter.id)
    if (onSlideEditor.value) return
    if (onCoursePage.value && activeModule.value === 'graph') {
      try {
        localStorage.setItem(TAB_KEY, 'slides')
      } catch {
        /* ignore */
      }
      void router.push(targetRoute)
      return
    }
    if (onCoursePage.value && activeModule.value !== 'exams') {
      void router.replace(targetRoute)
    } else {
      try {
        localStorage.setItem(TAB_KEY, 'overview')
      } catch {
        /* ignore */
      }
      void router.push(targetRoute)
    }
    return
  }
  try {
    localStorage.setItem(TAB_KEY, 'overview')
  } catch {
    /* ignore */
  }
  if (!onSlideEditor.value) void router.push(targetRoute)
}

async function newGroup() {
  if (await createGroup()) {
    closeDrawer()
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
    items.push({ key: 'batch-edit', label: '批量管理章节…', icon: 'list-checks' })
  }
  items.push(divider())
  items.push({ key: 'ungroup', label: '解散课程（保留内容）', icon: 'folder', disabled: g?.virtual })
  items.push({ key: 'delete', label: '删除课程及全部内容', icon: 'trash', danger: true, disabled: g?.virtual })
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
    const target = { path: '/courses', query: { ...(onCoursePage.value ? route.query : {}), import: group.virtual ? '-' : group.id } }
    if (!onCoursePage.value) {
      const nav = await router.push(target)
      if (isNavigationFailure(nav, NavigationFailureType.aborted)) return
    }
    await live.selectGroup(group.id)
    closeDrawer()
    if (onCoursePage.value) void router.push(target)
  } else if (key === 'rename') await renameGroup(group)
  else if (key === 'batch-edit') openBatchEdit(group.id)
  else if (key === 'ungroup') await ungroupGroup(group)
  else if (key === 'delete') {
    const editingId = onSlideEditor.value ? String(route.params.courseId ?? '') : ''
    const inDeleted = editingId && group.chapters.some((c) => c.id === editingId)
    await deleteGroup(group)
    if (inDeleted && !live.groups.some((g) => g.id === group.id)) {
      void router.push('/courses')
    }
  }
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
  items.push({ key: 'batch-edit', label: '批量管理章节…', icon: 'list-checks' })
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

const running = computed(() => live.runningJobs.length)
</script>

<template>
  <nav class="rail" :class="{ pinned: drawerPinned && drawerOpen }" aria-label="主导航">
    <!-- 左侧 68px 图标 + 文字导航轨 -->
    <div class="rail-strip">
      <div class="rail-top">
        <button
          type="button"
          class="strip-btn"
          :class="{ on: drawerOpen || onCourses }"
          :aria-expanded="drawerOpen"
          :title="onCourses ? '课程目录' : '返回课程工作台'"
          :aria-label="onCourses ? '课程目录' : '返回课程工作台'"
          @click="onCoursesRailClick"
        >
          <AppIcon name="library" :size="18" />
          <span class="strip-lbl">课程</span>
        </button>

        <button
          type="button"
          class="strip-btn"
          :class="{ on: route.path === '/ask' }"
          title="自由提问（独立 AI 对话页）"
          aria-label="自由提问"
          @click="open('/ask')"
        >
          <AppIcon name="messages" :size="17" />
          <span class="strip-lbl">提问</span>
        </button>

        <button
          type="button"
          class="strip-btn"
          title="导入课件"
          aria-label="导入课件"
          @click="triggerImport"
        >
          <AppIcon name="upload" :size="17" />
          <span class="strip-lbl">导入</span>
        </button>

        <button
          type="button"
          class="strip-btn"
          :class="{ on: route.path === '/tasks' }"
          title="任务"
          aria-label="任务"
          @click="open('/tasks')"
        >
          <AppIcon name="list-checks" :size="17" />
          <span class="strip-lbl">任务</span>
          <span v-if="running" class="strip-badge num">{{ running }}</span>
        </button>
      </div>

      <div class="rail-bottom">
        <button
          v-if="showSetupRailBtn"
          type="button"
          class="strip-btn"
          :class="{ on: route.path === '/setup' }"
          title="初始设置"
          aria-label="初始设置"
          @click="open('/setup')"
        >
          <AppIcon name="rocket" :size="17" />
          <span class="strip-lbl">引导</span>
        </button>
        <button
          type="button"
          class="strip-btn"
          :class="{ on: route.name === 'settings' }"
          :title="updater.showBadge ? `设置 · 发现新版本 v${updater.version}` : '设置'"
          aria-label="设置"
          @click="open('/settings')"
        >
          <AppIcon name="settings" :size="17" />
          <span class="strip-lbl">设置</span>
          <span v-if="updater.showBadge" class="strip-upd-dot" aria-hidden="true" />
        </button>
      </div>
    </div>

    <!-- 点击抽屉外部区域关闭（固定模式下无遮罩，可直接操作右侧内容区） -->
    <div v-if="drawerOpen && !drawerPinned" class="rail-backdrop" aria-hidden="true" @click="closeDrawer()" />

    <!-- 可呼出/可固定课程目录抽屉（常驻 DOM 以兼容右键检查与平滑动效） -->
    <aside
      class="rail-drawer"
      :class="{ open: drawerOpen, pinned: drawerPinned && drawerOpen }"
      :aria-hidden="!drawerOpen || undefined"
    >
      <div class="drawer-head">
        <span class="drawer-title">课程目录</span>
        <div class="drawer-head-ops">
          <button
            v-if="live.online && live.groups.length"
            type="button"
            class="drawer-batch-btn"
            title="批量管理章节：多选移动、批量生成或批量删除"
            @click="openBatchEdit(live.currentGroup?.id ?? '')"
          >
            <AppIcon name="list-checks" :size="13" />
            <span>批量管理</span>
          </button>
          <button
            type="button"
            class="drawer-pin"
            :class="{ on: drawerPinned }"
            :aria-pressed="drawerPinned"
            :title="drawerPinned ? '取消固定（改为浮层弹出）' : '固定课程目录栏'"
            :aria-label="drawerPinned ? '取消固定课程目录栏' : '固定课程目录栏'"
            @click="togglePin"
          >
            <AppIcon :name="drawerPinned ? 'pin-off' : 'pin'" :size="14" />
          </button>
          <button type="button" class="drawer-close" title="收起课程目录" aria-label="收起课程目录" @click="closeDrawer(true)">
            <AppIcon name="x" :size="15" />
          </button>
        </div>
      </div>

      <div class="drawer-action">
        <button
          type="button"
          class="course-add-btn"
          :class="{ 'drop-target': drag.active && drag.overNew }"
          data-drop-new="1"
          @click="newGroup"
        >
          <AppIcon name="folder-plus" :size="14" />
          <span>{{ drag.active && drag.overNew ? '松开新建课程并移入' : '新建课程' }}</span>
        </button>
      </div>

      <div class="drawer-body">
        <div v-if="live.online && live.groups.length" class="courses" :class="{ 'is-dragging': drag.active }" role="list" aria-label="课程">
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
                <span class="cname" :title="g.name">{{ g.name }}</span>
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
                <span
                  class="ch-dot"
                  :class="
                    !ch.summary
                      ? 'is-pending'
                      : ch.summary.reviewFlags.length
                        ? 'is-warn'
                        : 'is-ok'
                  "
                />
                <span class="ch-name" :title="chapterLabel(ch)">{{ chapterLabel(ch) }}</span>
                <span v-if="!ch.summary" class="ch-tag">未生成</span>
              </button>
            </div>
          </div>
        </div>
        <p v-else class="drawer-empty">{{ live.online ? '暂无课程，可先导入课件或新建课程' : '本机服务未连接' }}</p>

        <div v-if="showModules" class="drawer-section">
          <div class="drawer-section-label">
            <span>当前课程视图</span>
            <span v-if="live.currentGroup" class="drawer-cur-name" :title="live.currentGroup.name">
              {{ live.currentGroup.name }}
            </span>
          </div>
          <div class="drawer-mods">
            <button
              v-for="m in COURSE_MODULES"
              :key="m.id"
              type="button"
              class="drawer-mod"
              :class="{ on: activeModule === m.id }"
              :disabled="m.id === 'editor' && !editorChapterId"
              :title="m.id === 'editor' && !editorChapterId ? '当前课程暂无已生成或已解析章节' : undefined"
              @click="openModule(m.id)"
            >
              <AppIcon :name="m.icon" :size="15" />
              <span>{{ m.label }}</span>
            </button>
          </div>
        </div>
      </div>
    </aside>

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
  z-index: 60;
}

.rail.pinned {
  width: calc(var(--w-rail) + var(--w-drawer));
}

.rail-strip {
  width: var(--w-rail);
  flex: 0 0 auto;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: space-between;
  padding: 12px 0;
  background: var(--bg-rail);
  border-right: 1px solid var(--border);
  box-shadow: var(--edge-right);
  position: relative;
  z-index: 62;
  user-select: none;
}

.rail-top,
.rail-bottom {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 8px;
}

.strip-btn {
  position: relative;
  width: 52px;
  min-height: 44px;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 3px;
  padding: 5px 2px;
  border: 0;
  border-radius: 7px;
  background: transparent;
  color: var(--text-2);
  cursor: pointer;
}

.strip-lbl {
  font-size: 11px;
  line-height: 1.15;
  font-weight: 500;
  letter-spacing: 0.01em;
}

.drawer-head-ops {
  display: inline-flex;
  align-items: center;
  gap: 4px;
}

.drawer-batch-btn {
  flex: 0 0 auto;
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 3px 8px;
  border: 1px solid var(--border);
  border-radius: 6px;
  background: var(--bg-surface);
  color: var(--text-2);
  font-size: 11px;
  white-space: nowrap;
  cursor: pointer;
  transition: background-color var(--dur-fast), color var(--dur-fast), border-color var(--dur-fast);
}

.drawer-batch-btn:hover {
  border-color: var(--accent);
  color: var(--accent);
  background: var(--accent-weak);
}

.strip-btn:hover {
  background: color-mix(in srgb, var(--text-1) 6%, transparent);
  color: var(--text-1);
}

.strip-btn.on,
.strip-btn.on:hover {
  background: var(--bg-app);
  color: var(--accent);
  box-shadow: inset 0 0 0 1px var(--border);
}

.strip-btn.on .strip-lbl {
  font-weight: 600;
}

.strip-badge {
  position: absolute;
  top: 2px;
  right: 2px;
  min-width: 15px;
  height: 15px;
  padding: 0 4px;
  border: 1px solid var(--accent-btn-border);
  border-radius: 999px;
  background: var(--accent-btn-bg);
  color: var(--accent-btn-text);
  font-size: 10px;
  font-weight: 700;
  line-height: 13px;
  text-align: center;
}

.strip-upd-dot {
  position: absolute;
  top: 5px;
  right: 5px;
  width: 8px;
  height: 8px;
  border-radius: 50%;
  background: #e11d48;
  box-shadow: 0 0 0 2px var(--bg-elevated);
}

.rail-backdrop {
  position: fixed;
  top: var(--h-titlebar);
  right: 0;
  bottom: 0;
  left: calc(var(--w-rail) + var(--w-drawer));
  z-index: 55;
  background: transparent;
}

.rail-drawer {
  position: absolute;
  top: 0;
  bottom: 0;
  left: var(--w-rail);
  width: var(--w-drawer);
  min-height: 0;
  z-index: 60;
  display: flex;
  flex-direction: column;
  background: color-mix(in srgb, var(--bg-elevated) 95%, transparent);
  backdrop-filter: blur(14px);
  border-right: 1px solid var(--border);
  box-shadow: var(--shadow-pop);
  transform: translateX(-100%);
  opacity: 0;
  pointer-events: none;
  transition: transform var(--dur) var(--ease), opacity 160ms ease;
}

.rail-drawer.open {
  transform: translateX(0);
  opacity: 1;
  pointer-events: auto;
}

.rail-drawer.pinned {
  position: static;
  flex: 0 0 auto;
  background: var(--bg-elevated);
  backdrop-filter: none;
  box-shadow: none;
  transform: none;
  transition: none;
}

.drawer-head {
  flex: 0 0 auto;
  height: 46px;
  padding: 0 12px 0 16px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  border-bottom: 1px solid var(--border);
}

.drawer-title {
  flex: 0 0 auto;
  font-size: var(--fs-md);
  font-weight: 700;
  color: var(--text-1);
  white-space: nowrap;
}

.drawer-pin,
.drawer-close {
  width: 26px;
  height: 26px;
  display: grid;
  place-items: center;
  padding: 0;
  border: 0;
  border-radius: 6px;
  background: transparent;
  color: var(--text-3);
  cursor: pointer;
  transition: background-color var(--dur-fast), color var(--dur-fast);
}

.drawer-pin:hover,
.drawer-close:hover {
  background: var(--bg-subtle);
  color: var(--text-1);
}

.drawer-pin.on {
  background: var(--accent-weak);
  color: var(--accent);
}

.drawer-body {
  flex: 1 1 auto;
  min-height: 0;
  overflow-y: auto;
  padding: 12px;
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.drawer-empty {
  margin: 12px 4px;
  color: var(--text-3);
  font-size: var(--fs-sm);
  line-height: 1.6;
}

.courses {
  display: flex;
  flex-direction: column;
  gap: 4px;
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

.courses.is-dragging .chapter-item {
  cursor: grabbing;
}

.course-row {
  position: relative;
}

.course {
  width: 100%;
  height: 32px;
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 0 28px 0 8px;
  border: 0;
  border-radius: 8px;
  background: transparent;
  color: var(--text-1);
  font-size: var(--fs-sm);
  font-weight: 600;
  text-align: left;
  white-space: nowrap;
  overflow: hidden;
  cursor: pointer;
  transition: background-color var(--dur-fast), color var(--dur-fast);
}

.course:hover,
.course-row.menu-on .course {
  background: color-mix(in srgb, var(--text-1) 5%, transparent);
}

.course.on {
  background: var(--accent-weak);
  color: var(--accent);
}

.course.virtual {
  color: var(--text-2);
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
  color: var(--accent);
}

.cdot {
  width: 5px;
  height: 5px;
  margin: 0 5px;
  border-radius: 50%;
  background: var(--border-strong);
  flex: 0 0 auto;
}

.cname {
  flex: 1;
  min-width: 0;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.ccount {
  flex: 0 0 auto;
  font-size: 11px;
  font-weight: 500;
  color: var(--text-3);
}

.course-row:hover .ccount,
.course-row:focus-within .ccount,
.course-row.menu-on .ccount {
  visibility: hidden;
}

.more {
  position: absolute;
  top: 4px;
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

.course-row:hover .more,
.course-row:focus-within .more,
.course-row.menu-on .more {
  opacity: 1;
  pointer-events: auto;
}

.more:hover {
  background: var(--bg-subtle);
  color: var(--text-1);
}

.course-chapters {
  display: flex;
  flex-direction: column;
  gap: 1px;
  margin: 2px 0 4px 13px;
  padding-left: 9px;
  border-left: 1px solid var(--border);
}

.chapter-item {
  width: 100%;
  height: 30px;
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 0 8px;
  border: 0;
  border-radius: 7px;
  background: transparent;
  color: var(--text-2);
  font-size: var(--fs-sm);
  text-align: left;
  white-space: nowrap;
  overflow: hidden;
  cursor: pointer;
  transition: background-color var(--dur-fast), color var(--dur-fast);
}

.chapter-item:hover {
  background: color-mix(in srgb, var(--text-1) 5%, transparent);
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

.chapter-item.dragging {
  opacity: 0.36;
}

.ch-dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  flex: 0 0 auto;
}

.ch-dot.is-ok {
  background: var(--ok-fill);
}

.ch-dot.is-warn {
  background: var(--warn-fill);
}

.ch-dot.is-pending {
  background: var(--border-strong);
}

.ch-name {
  flex: 1;
  min-width: 0;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.ch-tag {
  flex: 0 0 auto;
  color: var(--text-3);
  font-size: 11px;
}

.drawer-section {
  padding-top: 12px;
  border-top: 1px solid var(--border);
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.drawer-section-label {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 0 6px;
  font-size: 11px;
  font-weight: 700;
  color: var(--text-3);
}

.drawer-section-label > span:first-child {
  flex: 0 0 auto;
  white-space: nowrap;
}

.drawer-cur-name {
  flex: 0 1 auto;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-weight: 500;
  color: var(--accent);
}

.drawer-mods {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 4px;
}

.drawer-mod {
  height: 32px;
  display: flex;
  align-items: center;
  gap: 7px;
  padding: 0 9px;
  border: 0;
  border-radius: 7px;
  background: transparent;
  color: var(--text-2);
  font-size: var(--fs-sm);
  cursor: pointer;
  transition: background-color var(--dur-fast), color var(--dur-fast);
}

.drawer-mod:hover:not(:disabled) {
  background: color-mix(in srgb, var(--text-1) 5%, transparent);
  color: var(--text-1);
}

.drawer-mod.on {
  background: var(--accent-weak);
  color: var(--accent);
  font-weight: 600;
}

.drawer-mod:disabled {
  opacity: 0.42;
  cursor: not-allowed;
}

.drawer-action {
  flex: 0 0 auto;
  padding: 10px 12px;
  border-bottom: 1px solid var(--border);
}

.course-add-btn {
  width: 100%;
  height: 34px;
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 6px;
  border: 1px dashed var(--border-strong);
  border-radius: 8px;
  background: transparent;
  color: var(--text-2);
  font-size: var(--fs-sm);
  font-weight: 600;
  cursor: pointer;
  transition: border-color var(--dur-fast), color var(--dur-fast), background-color var(--dur-fast);
}

.course-add-btn:hover,
.course-add-btn.drop-target {
  border-color: var(--accent);
  background: var(--accent-weak);
  color: var(--accent);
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
  border: 1px solid color-mix(in srgb, var(--accent-fill, #05855e) 55%, transparent);
  box-shadow: 0 10px 28px rgba(15, 23, 42, 0.16);
  color: var(--text-1, #13201b);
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
  background: var(--accent-btn-bg, #1c2220);
  color: var(--accent-btn-text, #fff);
  font-size: 11px;
  font-weight: 600;
}
</style>
