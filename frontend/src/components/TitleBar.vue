<script setup lang="ts">
/** 自绘标题栏：左侧品牌标识 + 历史前进后退 + 当前位置，右侧全局快速检索、任务进度、更新提示与主题快捷切换。 */
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessageBox } from 'element-plus'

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
import { markPopNavigation } from '@/lib/navHistory'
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
const canBack = ref(false)
const canForward = ref(false)

function syncHistoryState() {
  const st = window.history.state as { back?: string | null; forward?: string | null } | null
  canBack.value = Boolean(st?.back)
  canForward.value = Boolean(st?.forward)
}

function goBack() {
  if (!canBack.value) return
  markPopNavigation()
  router.back()
}

function goForward() {
  if (!canForward.value) return
  markPopNavigation()
  router.forward()
}

function onHistoryKeydown(event: KeyboardEvent) {
  const target = event.target
  if (target instanceof Element && target.closest('input, textarea, select, [contenteditable="true"]')) return
  const backHit = (event.altKey && !event.ctrlKey && !event.metaKey && event.key === 'ArrowLeft') || (isMac && event.metaKey && !event.altKey && event.key === '[')
  const fwdHit = (event.altKey && !event.ctrlKey && !event.metaKey && event.key === 'ArrowRight') || (isMac && event.metaKey && !event.altKey && event.key === ']')
  if (backHit && canBack.value) {
    event.preventDefault()
    markPopNavigation()
    router.back()
  } else if (fwdHit && canForward.value) {
    event.preventDefault()
    markPopNavigation()
    router.forward()
  }
}

let stopWatching: () => void = () => {}
let stopAfterEach: () => void = () => {}
onMounted(async () => {
  syncHistoryState()
  stopAfterEach = router.afterEach(() => {
    window.setTimeout(syncHistoryState, 0)
  })
  window.addEventListener('popstate', syncHistoryState)
  window.addEventListener('keydown', onHistoryKeydown)
  stopWatching = isMac
    ? await watchFullscreen((value) => (fullscreen.value = value))
    : await watchMaximized((value) => (maximized.value = value))
})
onBeforeUnmount(() => {
  stopAfterEach()
  window.removeEventListener('popstate', syncHistoryState)
  window.removeEventListener('keydown', onHistoryKeydown)
  stopWatching()
})

const themeIcon = computed(() => (ui.theme === 'dark' ? 'moon' : ui.theme === 'light' ? 'sun' : 'monitor'))
const themeLabel = computed(() => (ui.theme === 'dark' ? '深色' : ui.theme === 'light' ? '浅色' : '跟随系统'))

function cycleTheme() {
  const order: ThemeMode[] = ['light', 'dark', 'system']
  ui.setTheme(order[(order.indexOf(ui.theme) + 1) % order.length])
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
  if (route.name === 'slides') return '编辑讲稿'
  return (route.meta.title as string) ?? ''
})

async function onUpdateChipClick() {
  if (updater.status === 'ready') {
    if (live.scriptDirty || live.notesDirty) {
      try {
        await ElMessageBox.confirm(
          '当前页面有未保存的讲义或讲稿修改，立即重启安装会丢失这些改动。',
          '有未保存的修改',
          { confirmButtonText: '放弃修改并重启', cancelButtonText: '返回保存', type: 'warning' },
        )
      } catch {
        return
      }
    }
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
      <button
        v-if="!ui.showRail"
        type="button"
        class="nav-hist-btn"
        title="显示左侧导航"
        aria-label="显示左侧导航"
        @click="ui.setShowRail(true)"
      >
        <AppIcon name="panel-left" :size="15" />
      </button>
      <img class="mark" src="/logo.png" alt="" data-tauri-drag-region draggable="false" />
      <span class="app-name" data-tauri-drag-region>Lectio</span>
    </div>
    <span class="divider" data-tauri-drag-region />
    <div class="nav-history" role="group" aria-label="页面历史导航">
      <button
        type="button"
        class="nav-hist-btn"
        :disabled="!canBack"
        :title="isMac ? '返回上一页 (⌘[ / Alt+←)' : '返回上一页 (Alt+←)'"
        aria-label="返回上一页"
        @click="goBack"
      >
        <AppIcon name="arrow-left" :size="15" />
      </button>
      <button
        type="button"
        class="nav-hist-btn"
        :disabled="!canForward"
        :title="isMac ? '前进下一页 (⌘] / Alt+→)' : '前进下一页 (Alt+→)'"
        aria-label="前进下一页"
        @click="goForward"
      >
        <AppIcon name="arrow-right" :size="15" />
      </button>
    </div>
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
  background: var(--bg-elevated);
  border-bottom: 1px solid var(--border);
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

.nav-history {
  display: inline-flex;
  align-items: center;
  gap: 2px;
  -webkit-app-region: no-drag;
}

.nav-hist-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 26px;
  height: 26px;
  padding: 0;
  border: 0;
  border-radius: 6px;
  background: transparent;
  color: var(--text-2);
  cursor: pointer;
  transition: background-color var(--dur-fast), color var(--dur-fast), opacity var(--dur-fast);
}

.nav-hist-btn:hover:not(:disabled) {
  background: var(--bg-subtle);
  color: var(--text-1);
}

.nav-hist-btn:disabled {
  color: var(--text-3);
  opacity: 0.38;
  cursor: default;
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
  height: 28px;
  padding: 0 6px 0 10px;
  border: 1px solid var(--border);
  border-radius: var(--r-btn);
  background: var(--bg-app);
  color: var(--text-3);
  font-size: var(--fs-xs);
  cursor: pointer;
  transition: border-color var(--dur-fast), background-color var(--dur-fast), color var(--dur-fast);
}

.search-trigger:hover {
  border-color: var(--border-strong);
  background: var(--bg-surface);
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
  height: 26px;
  padding: 0 10px;
  border-radius: var(--r-btn);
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
