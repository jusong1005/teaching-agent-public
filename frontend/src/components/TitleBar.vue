<script setup lang="ts">
/** 自绘标题栏：左侧品牌标识 + 当前位置，右侧全局快速检索、当前课件切换、主题快捷切换与设置入口。 */
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import AppIcon from '@/components/AppIcon.vue'
import {
  closeWindow,
  isDesktop,
  isMac,
  minimizeWindow,
  toggleMaximizeWindow,
  watchFullscreen,
  watchMaximized,
} from '@/lib/desktop'
import { useLiveStore } from '@/stores/live'
import { useUiStore, type ThemeMode } from '@/stores/ui'
import { useUpdaterStore } from '@/stores/updater'

const ui = useUiStore()
const live = useLiveStore()
const updater = useUpdaterStore()
const route = useRoute()
const router = useRouter()

const maximized = ref(false)
const fullscreen = ref(false)
let stopWatching: () => void = () => {}
onMounted(async () => {
  stopWatching = isMac
    ? await watchFullscreen((value) => (fullscreen.value = value))
    : await watchMaximized((value) => (maximized.value = value))
})
onBeforeUnmount(() => stopWatching())

const themeIcon = computed(() => (ui.theme === 'dark' ? 'moon' : ui.theme === 'light' ? 'sun' : 'monitor'))
const themeLabel = computed(() => (ui.theme === 'dark' ? '深色' : ui.theme === 'light' ? '浅色' : '跟随系统'))

function cycleTheme() {
  const order: ThemeMode[] = ['light', 'dark', 'system']
  ui.setTheme(order[(order.indexOf(ui.theme) + 1) % order.length])
}

async function switchCourse(id: string) {
  if (id === '__manage') {
    await router.push('/courses')
    return
  }
  if (id === live.currentId) return
  if (route.name === 'slides') {
    await router.push({ name: 'slides', params: { courseId: id, pageNo: 1 } })
    return
  }
  await live.selectCourse(id)
}

const running = computed(() => live.runningJobs)
const runningTitle = computed(() => running.value.map((j) => `${j.courseId} · ${j.title}`).join('\n'))
const runningText = computed(() => {
  const jobs = running.value
  if (jobs.length !== 1) return `${jobs.length} 个任务进行中`
  const job = jobs[0]
  const step = job.progress.total ? ` ${job.progress.done ?? 0}/${job.progress.total}` : ''
  return `${job.title}${step}`
})

const where = computed(() => {
  if (route.name === 'slides') {
    const title = (live.currentCourse?.title ?? String(route.params.courseId ?? '')).replace(/\.(pptx?|pdf)$/i, '')
    return `${title} · 第 ${live.page?.index ?? route.params.pageNo ?? 1} 页`
  }
  return (route.meta.title as string) ?? ''
})

function onUpdateChipClick() {
  if (updater.status === 'ready') {
    updater.requestInstall()
  } else if (updater.status !== 'installing') {
    updater.dialogOpen = true
  }
}
</script>

<template>
  <header
    class="titlebar"
    :class="{
      desktop: isDesktop,
      'mac-desktop': isDesktop && isMac,
      'mac-fullscreen': isDesktop && isMac && fullscreen,
    }"
    :data-tauri-drag-region="isDesktop || undefined"
  >
    <div class="brand" data-tauri-drag-region>
      <img class="mark" src="/logo.png" alt="" data-tauri-drag-region draggable="false" />
      <span class="app-name" data-tauri-drag-region>Lectio</span>
    </div>
    <span class="divider" data-tauri-drag-region />
    <span class="where" data-tauri-drag-region>{{ where }}</span>

    <span class="spacer" data-tauri-drag-region />

    <button
      type="button"
      class="search-trigger"
      :title="isMac ? '快速搜索页面、课程、讲义页 (⌘K)' : '快速搜索页面、课程、讲义页 (Ctrl+K)'"
      @click="ui.setSearchOpen(true)"
    >
      <AppIcon name="search" :size="13" />
      <span class="search-placeholder">搜索课程、页面…</span>
      <span class="kbd">{{ isMac ? '⌘ K' : 'Ctrl K' }}</span>
    </button>

    <button
      v-if="running.length"
      class="chip chip--accent job-chip"
      :title="runningTitle"
      data-check="running-jobs"
      @click="router.push('/tasks')"
    >
      <AppIcon name="loader" :size="12" class="spin" />
      <span class="job-text">{{ runningText }}</span>
    </button>

    <!-- 当前课件：保留 .chip 以满足标题栏课件名检查 -->
    <el-dropdown
      v-if="live.online && live.courses.length"
      trigger="click"
      placement="bottom-end"
      max-height="60vh"
      @command="switchCourse"
    >
      <button
        class="chip source-chip"
        :title="live.currentCourse ? `切换当前课件（${live.pptNameOf(live.currentCourse.title)}）` : '切换当前课件'"
      >
        <span class="live-dot" />
        <span class="source-name">{{ live.sourceLabel }}</span>
        <AppIcon name="chevron-down" :size="12" />
      </button>
      <template #dropdown>
        <el-dropdown-menu>
          <template v-for="(g, gi) in live.groups" :key="g.id">
            <el-dropdown-item disabled :divided="gi > 0" class="group-head">{{ g.name }}</el-dropdown-item>
            <el-dropdown-item
              v-for="c in g.chapters.filter((x) => x.summary)"
              :key="c.id"
              :command="c.id"
              :class="{ 'is-current': c.id === live.currentId }"
              :title="live.pptNameOf(c.summary?.title ?? c.id)"
            >
              {{ (c.summary?.title || c.id).replace(/\.(pptx?|pdf)$/i, '') }}
            </el-dropdown-item>
          </template>
          <el-dropdown-item command="__manage" divided>管理课程…</el-dropdown-item>
        </el-dropdown-menu>
      </template>
    </el-dropdown>
    <button v-else class="chip" :class="live.online ? 'chip--ok' : 'chip--outline'" @click="router.push('/courses')">
      {{ live.sourceLabel }}
    </button>

    <button
      v-if="updater.showTitlebarChip"
      type="button"
      class="chip update-chip"
      :class="{ 'is-ready': updater.status === 'ready' || updater.status === 'installing' }"
      :disabled="updater.status === 'installing'"
      :title="
        updater.status === 'installing'
          ? '正在重启并安装更新…'
          : updater.status === 'ready'
            ? running.length
              ? `新版本 v${updater.version} 已就绪（当前有任务运行中，点击查看并安装）`
              : `新版本 v${updater.version} 已就绪，点击立即重启安装`
            : `发现新版本 v${updater.version}，点击查看更新详情`
      "
      @click="onUpdateChipClick"
    >
      <span v-if="updater.status === 'available'" class="upd-dot" aria-hidden="true" />
      <AppIcon v-if="updater.status === 'downloading' || updater.status === 'installing'" name="loader" :size="12" class="spin" />
      <AppIcon v-else-if="updater.status === 'ready'" name="rocket" :size="12" />
      <AppIcon v-else name="download" :size="12" />
      <span v-if="updater.status === 'downloading'">更新 {{ updater.percent }}%</span>
      <span v-else-if="updater.status === 'installing'">正在重启…</span>
      <span v-else-if="updater.status === 'ready'">重启安装 v{{ updater.version }}</span>
      <span v-else>更新 v{{ updater.version }}</span>
    </button>

    <button class="tb-btn" :title="`主题：${themeLabel}`" @click="cycleTheme">
      <AppIcon :name="themeIcon" :size="15" />
    </button>
    <button
      class="tb-btn"
      :class="{ on: route.name === 'settings' }"
      :title="updater.showBadge ? `设置 · 有新版本 v${updater.version}` : isMac ? '设置 (⌘,)' : '设置 (Ctrl+,)'"
      @click="router.push('/settings')"
    >
      <AppIcon name="settings" :size="15" />
    </button>

    <div v-if="isDesktop && !isMac" class="win-controls">
      <button class="win-btn" title="最小化" aria-label="最小化" @click="minimizeWindow">
        <svg width="10" height="10" viewBox="0 0 10 10" aria-hidden="true"><path d="M0 5h10" stroke="currentColor" /></svg>
      </button>
      <button
        class="win-btn"
        :title="maximized ? '还原' : '最大化'"
        :aria-label="maximized ? '还原' : '最大化'"
        @click="toggleMaximizeWindow"
      >
        <svg v-if="maximized" width="10" height="10" viewBox="0 0 10 10" aria-hidden="true">
          <path d="M2.5 0.5h7v7M0.5 2.5h7v7h-7z" fill="none" stroke="currentColor" />
        </svg>
        <svg v-else width="10" height="10" viewBox="0 0 10 10" aria-hidden="true">
          <rect x="0.5" y="0.5" width="9" height="9" fill="none" stroke="currentColor" />
        </svg>
      </button>
      <button class="win-btn close" title="关闭" aria-label="关闭" @click="closeWindow">
        <svg width="10" height="10" viewBox="0 0 10 10" aria-hidden="true"><path d="M0 0l10 10M10 0L0 10" stroke="currentColor" /></svg>
      </button>
    </div>
  </header>
</template>

<style scoped>
.titlebar {
  position: relative;
  z-index: 10;
  height: var(--h-titlebar);
  flex: 0 0 auto;
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 0 12px 0 14px;
  background: var(--bg-topbar);
  border-bottom: 1px solid var(--border);
  box-shadow: var(--edge-bottom);
  user-select: none;
  transition: padding-left var(--dur-fast) var(--ease);
}

.brand {
  display: inline-flex;
  align-items: center;
  gap: 8px;
}

.mark {
  width: 22px;
  height: 22px;
  border-radius: 5px;
  display: block;
  -webkit-user-drag: none;
}

.app-name {
  font-weight: 700;
  font-size: var(--fs-md);
  letter-spacing: -0.02em;
  color: var(--text-1);
}

.divider {
  width: 1px;
  height: 14px;
  margin: 0 2px;
  background: var(--border);
}

.where {
  color: var(--text-3);
  font-size: var(--fs-sm);
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.search-trigger {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  height: 26px;
  padding: 0 6px 0 10px;
  border: 1px solid transparent;
  border-radius: var(--r-btn);
  background: var(--btn-bg);
  color: var(--text-3);
  font-size: var(--fs-xs);
  cursor: pointer;
  transition: border-color var(--dur-fast), background-color var(--dur-fast), color var(--dur-fast);
}

.search-trigger:hover {
  background: var(--btn-hover-bg);
  color: var(--text-2);
}

.search-placeholder {
  white-space: nowrap;
}

@media (max-width: 960px) {
  .search-placeholder {
    display: none;
  }
}

.source-chip {
  max-width: 280px;
  height: 26px;
  padding: 0 9px;
  border: 1px solid transparent;
  background: var(--btn-bg);
  color: var(--text-1);
  font-weight: 600;
  transition: background-color var(--dur-fast);
}

.source-chip:hover {
  background: var(--btn-hover-bg);
}

.live-dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--ok-fill);
  flex: 0 0 auto;
}

.job-chip {
  max-width: 250px;
  height: 26px;
  gap: 5px;
  cursor: pointer;
}

.job-text {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.spin {
  flex: 0 0 auto;
  animation: spin 1s linear infinite;
}

@keyframes spin {
  to {
    transform: rotate(360deg);
  }
}

:global(.el-dropdown-menu__item.group-head) {
  color: var(--text-3) !important;
  font-size: var(--fs-xs);
  font-weight: 700;
  cursor: default;
}

.source-name {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
}

.source-chip :deep(svg) {
  flex: 0 0 auto;
  color: var(--text-3);
}

.tb-btn {
  position: relative;
  width: 28px;
  height: 28px;
  display: grid;
  place-items: center;
  border: 0;
  border-radius: var(--r-btn);
  background: transparent;
  color: var(--text-2);
  cursor: pointer;
  transition: background-color var(--dur-fast), color var(--dur-fast);
}

.tb-upd-dot {
  position: absolute;
  top: 4px;
  right: 4px;
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: #e11d48;
  box-shadow: 0 0 0 1.5px var(--bg-topbar);
}

.update-chip {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 3px 10px;
  border-radius: 999px;
  border: 1px solid var(--accent-btn-border);
  background: var(--accent-btn-bg);
  color: var(--accent-btn-text);
  font-size: var(--fs-xs);
  font-weight: 600;
  cursor: pointer;
  transition: filter var(--dur-fast), transform var(--dur-fast);
}

.update-chip:hover {
  filter: brightness(1.08);
}

.update-chip.is-ready {
  border-color: var(--ok);
  background: var(--ok);
  color: #fff;
}

.upd-dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: #fde047;
  box-shadow: 0 0 0 2px rgba(253, 224, 71, 0.3);
}

.tb-btn:hover {
  background: var(--bg-subtle);
  color: var(--text-1);
}

.tb-btn.on {
  background: var(--accent-weak);
  color: var(--accent);
}

.titlebar.desktop:not(.mac-desktop) {
  padding-right: 0;
}

.titlebar.mac-desktop:not(.mac-fullscreen) {
  padding-left: 82px;
}

.win-controls {
  display: flex;
  align-self: stretch;
  margin-left: 4px;
}

.win-btn {
  width: 46px;
  display: grid;
  place-items: center;
  border: 0;
  background: transparent;
  color: var(--text-2);
  cursor: default;
}

.win-btn:hover {
  background: var(--bg-subtle);
  color: var(--text-1);
}

.win-btn.close:hover {
  background: #c42b1c;
  color: #fff;
}
</style>
