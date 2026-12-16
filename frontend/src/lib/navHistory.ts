/** 浏览器式历史位置记忆与恢复（配合标题栏 ← / →、快捷键与系统前进后退）。
 *
 *  应用里几乎所有页面都是内层容器滚动（`.editorial-scroll`、`.page-body`、`.scroll` 等），
 *  Vue Router 默认的 window `scrollBehavior` 对内层滚动无效；且返回上一页时组件会重新挂载、
 *  数据可能异步到达，单次 `nextTick` 设 `scrollTop` 会被零高度钳位回 0。
 *
 *  这里按 Vue Router 写进 `window.history.state.position` 的唯一历史槽位编号做快照：
 *  - 离开前（`beforeEach`）：把当前页所有 `[data-scroll-key]` 容器的滚动偏移、
 *    当前选中的课程/章节，以及页面注册的细粒度视图状态（如知识图谱视角与展开路径）存入当前槽位；
 *  - 前进/后退时（`popstate`：`beforeEach` 里 `history.state.position !== activePos`）：
 *    在 `afterEach` 里恢复课程/章节上下文、向目标视图投放待恢复状态，并用短时 MutationObserver +
 *    ResizeObserver + rAF 循环持续把各滚动容器精准恢复到目标偏移；一旦用户主动滚动或点击即立刻停止让权。
 */
import { nextTick } from 'vue'
import type { Router } from 'vue-router'

export interface ScrollOffset {
  top: number
  left: number
}

export interface HistoryContext {
  groupId?: string
  courseId?: string
}

export interface HistorySnapshot {
  fullPath: string
  scrolls: Record<string, ScrollOffset>
  windowX: number
  windowY: number
  context?: HistoryContext
  extras: Record<string, unknown>
}

interface ViewStateHook {
  capture: () => unknown
}

const MAX_SNAPSHOTS = 80
const RESTORE_TIMEOUT_MS = 1400

const snapshotsByPos = new Map<number, HistorySnapshot>()
const snapshotsByPath = new Map<string, HistorySnapshot>()
const viewHooks = new Map<string, ViewStateHook>()
const pendingViewStates = new Map<string, unknown>()

let activePos: number | null = null
let navIsPop = false
let explicitPop = false
let cancelActiveRestore: (() => void) | null = null
let installed = false

function readHistoryPosition(): number | null {
  try {
    const pos = (window.history.state as { position?: unknown } | null)?.position
    return typeof pos === 'number' && Number.isFinite(pos) ? pos : null
  } catch {
    return null
  }
}

function pruneMap<K, V>(map: Map<K, V>) {
  while (map.size > MAX_SNAPSHOTS) {
    const firstKey = map.keys().next().value
    if (firstKey === undefined) break
    map.delete(firstKey)
  }
}

function captureDomScrolls(): Record<string, ScrollOffset> {
  const scrolls: Record<string, ScrollOffset> = {}
  const nodes = document.querySelectorAll<HTMLElement>('[data-scroll-key]')
  for (const el of nodes) {
    const key = el.dataset.scrollKey
    if (!key) continue
    // 只记当前可见容器；跳过 display:none / 尚未展开的容器，避免覆盖同类可见容器
    if (el.offsetParent === null && el.clientHeight === 0 && el.clientWidth === 0) continue
    scrolls[key] = { top: el.scrollTop, left: el.scrollLeft }
  }
  return scrolls
}

function captureExtras(): Record<string, unknown> {
  const extras: Record<string, unknown> = {}
  for (const [key, hook] of viewHooks.entries()) {
    try {
      const val = hook.capture()
      if (val !== undefined && val !== null) extras[key] = val
    } catch {
      /* 单个视图采集失败不影响整体导航 */
    }
  }
  return extras
}

function cancelPendingRestore() {
  if (cancelActiveRestore) {
    cancelActiveRestore()
    cancelActiveRestore = null
  }
}

function startScrollRestore(snapshot: HistorySnapshot) {
  cancelPendingRestore()

  const entries = Object.entries(snapshot.scrolls).filter(([, pos]) => pos.top > 0 || pos.left > 0)
  const hasWindowScroll = snapshot.windowX > 0 || snapshot.windowY > 0
  if (!entries.length && !hasWindowScroll) return

  const settled = new Set<string>()
  let stopped = false
  let rafId = 0
  let timerId = 0
  let mo: MutationObserver | null = null
  let ro: ResizeObserver | null = null
  const observedEls = new Set<HTMLElement>()

  const cleanup = () => {
    if (stopped) return
    stopped = true
    if (rafId) window.cancelAnimationFrame(rafId)
    if (timerId) window.clearTimeout(timerId)
    mo?.disconnect()
    ro?.disconnect()
    window.removeEventListener('wheel', onUserInteract, true)
    window.removeEventListener('touchstart', onUserInteract, true)
    window.removeEventListener('pointerdown', onUserInteract, true)
    window.removeEventListener('keydown', onUserKey, true)
    if (cancelActiveRestore === cleanup) cancelActiveRestore = null
  }

  const onUserInteract = () => {
    cleanup()
  }

  const onUserKey = (e: KeyboardEvent) => {
    if (['ArrowUp', 'ArrowDown', 'PageUp', 'PageDown', 'Home', 'End', ' '].includes(e.key)) {
      cleanup()
    }
  }

  const applyOnce = () => {
    if (stopped) return
    if (hasWindowScroll) {
      window.scrollTo({ left: snapshot.windowX, top: snapshot.windowY, behavior: 'instant' as ScrollBehavior })
    }
    let allDone = true
    for (const [key, target] of entries) {
      if (settled.has(key)) continue
      const candidates = document.querySelectorAll<HTMLElement>(`[data-scroll-key="${key}"]`)
      let el: HTMLElement | null = null
      for (const c of candidates) {
        if (c.offsetParent !== null || c.clientHeight > 0 || c.clientWidth > 0) {
          el = c
          break
        }
      }
      if (!el) {
        allDone = false
        continue
      }
      if (ro && !observedEls.has(el)) {
        observedEls.add(el)
        ro.observe(el)
        if (el.firstElementChild instanceof HTMLElement) {
          observedEls.add(el.firstElementChild)
          ro.observe(el.firstElementChild)
        }
      }

      const maxTop = Math.max(0, el.scrollHeight - el.clientHeight)
      const maxLeft = Math.max(0, el.scrollWidth - el.clientWidth)
      const wantTop = target.top
      const wantLeft = target.left

      if (wantTop > 0) el.scrollTop = Math.min(wantTop, maxTop)
      if (wantLeft > 0) el.scrollLeft = Math.min(wantLeft, maxLeft)

      const topReached = wantTop <= 0 || (maxTop >= wantTop - 4 && Math.abs(el.scrollTop - wantTop) <= 4)
      const leftReached = wantLeft <= 0 || (maxLeft >= wantLeft - 4 && Math.abs(el.scrollLeft - wantLeft) <= 4)
      if (topReached && leftReached) {
        settled.add(key)
      } else {
        allDone = false
      }
    }
    if (allDone) cleanup()
  }

  const scheduleApply = () => {
    if (stopped) return
    if (rafId) window.cancelAnimationFrame(rafId)
    rafId = window.requestAnimationFrame(() => {
      rafId = 0
      applyOnce()
    })
  }

  cancelActiveRestore = cleanup
  window.addEventListener('wheel', onUserInteract, { capture: true, passive: true })
  window.addEventListener('touchstart', onUserInteract, { capture: true, passive: true })
  window.addEventListener('pointerdown', onUserInteract, { capture: true, passive: true })
  window.addEventListener('keydown', onUserKey, true)

  if (typeof MutationObserver !== 'undefined') {
    mo = new MutationObserver(scheduleApply)
    mo.observe(document.body, { childList: true, subtree: true })
  }
  if (typeof ResizeObserver !== 'undefined') {
    ro = new ResizeObserver(scheduleApply)
  }

  void nextTick(() => {
    applyOnce()
    scheduleApply()
  })
  // 兜底窗口：超时后做最后一次贴近恢复并清理监听，防止内容变短时死等
  timerId = window.setTimeout(() => {
    applyOnce()
    cleanup()
  }, RESTORE_TIMEOUT_MS)
}

/** 标题栏返回/前进按钮调用，作为 popstate 检测的显式兜底 */
export function markPopNavigation() {
  explicitPop = true
}

/** 注册当前页面的细粒度视图状态采集器（组件卸载时调用返回的注销函数） */
export function registerViewStateHook(key: string, capture: () => unknown): () => void {
  viewHooks.set(key, { capture })
  return () => {
    const cur = viewHooks.get(key)
    if (cur?.capture === capture) viewHooks.delete(key)
  }
}

/** 目标视图挂载后取出待恢复的细粒度状态（仅在前进/后退时有值，取出即消费） */
export function consumePendingViewState<T = unknown>(key: string): T | null {
  if (!pendingViewStates.has(key)) return null
  const val = pendingViewStates.get(key) as T
  pendingViewStates.delete(key)
  return val
}

export function installNavHistory(
  router: Router,
  options: {
    getContext?: () => HistoryContext
    restoreContext?: (ctx: HistoryContext, fullPath: string) => void | Promise<void>
  } = {},
) {
  if (installed) return
  installed = true
  activePos = readHistoryPosition()

  router.beforeEach((_to, from) => {
    cancelPendingRestore()
    if (from.matched.length > 0) {
      const snap: HistorySnapshot = {
        fullPath: from.fullPath,
        scrolls: captureDomScrolls(),
        windowX: window.scrollX || 0,
        windowY: window.scrollY || 0,
        context: options.getContext?.(),
        extras: captureExtras(),
      }
      if (activePos !== null) {
        snapshotsByPos.set(activePos, snap)
        pruneMap(snapshotsByPos)
      }
      snapshotsByPath.set(from.fullPath, snap)
      pruneMap(snapshotsByPath)
    }

    // 浏览器后退/前进（含 TitleBar 按钮、Alt+←、鼠标侧键）在进入 beforeEach 前
    // 已经把 window.history.state.position 切到了目标槽位，因此可 100% 同步判定。
    const curPos = readHistoryPosition()
    navIsPop = curPos !== null && activePos !== null && curPos !== activePos
  })

  router.afterEach((to, _from, failure) => {
    if (failure) {
      navIsPop = false
      explicitPop = false
      return
    }
    const targetPos = readHistoryPosition()
    const shouldRestore = navIsPop || explicitPop
    navIsPop = false
    explicitPop = false
    activePos = targetPos

    pendingViewStates.clear()
    if (!shouldRestore) return

    const snap =
      (targetPos !== null ? snapshotsByPos.get(targetPos) : undefined) ??
      snapshotsByPath.get(to.fullPath)
    if (!snap) return

    for (const [k, v] of Object.entries(snap.extras)) {
      pendingViewStates.set(k, v)
    }

    const restoreAll = () => {
      startScrollRestore(snap)
    }

    if (snap.context && options.restoreContext) {
      const maybePromise = options.restoreContext(snap.context, to.fullPath)
      if (maybePromise && typeof (maybePromise as Promise<void>).then === 'function') {
        void (maybePromise as Promise<void>).finally(restoreAll)
        return
      }
    }
    restoreAll()
  })
}
