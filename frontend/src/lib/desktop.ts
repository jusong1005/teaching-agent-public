/**
 * 桌面壳（Tauri 2）相关的一切都收在这里。
 *
 * 同一份前端既跑在浏览器里（`pnpm dev`），也跑在桌面壳里。浏览器里这些函数全部是空操作，
 * 所以页面代码不用到处判断"现在是不是桌面端"。Tauri 的包用动态 import：
 * 浏览器里根本不加载它们。
 *
 * 壳在创建窗口前会注入 `window.__LECTIO_API_BASE__`：本机服务实际监听的地址
 * （8765 被别的程序占了时，壳会换一个空闲端口）。
 */

declare global {
  interface Window {
    __LECTIO_API_BASE__?: string
    __LECTIO_API_TOKEN__?: string
    __LECTIO_PLATFORM__?: string
    __LECTIO_BACKEND_READY__?: boolean
    __TAURI_INTERNALS__?: unknown
  }
}

/** 是否运行在桌面壳里 */
export const isDesktop = typeof window !== 'undefined' && '__TAURI_INTERNALS__' in window

/** 窗口打开瞬间本机服务是否已经就绪（浏览器端或复用既有后端时为 true，无需显示启动过渡） */
export const desktopBackendInitiallyReady =
  !isDesktop || (typeof window !== 'undefined' && window.__LECTIO_BACKEND_READY__ !== false)

/** 是否运行在 macOS（桌面壳优先读取壳注入的 __LECTIO_PLATFORM__，浏览器回退读取系统 UA） */
export const isMac =
  typeof window !== 'undefined' &&
  (window.__LECTIO_PLATFORM__
    ? window.__LECTIO_PLATFORM__ === 'macos'
    : typeof navigator !== 'undefined' && /mac|iphone|ipad|ipod/i.test(navigator.platform || navigator.userAgent))

/** 壳注入的本机服务地址（不在壳里时为 undefined） */
export const desktopApiBase: string | undefined =
  typeof window !== 'undefined' ? window.__LECTIO_API_BASE__ : undefined

async function currentWindow() {
  const { getCurrentWindow } = await import('@tauri-apps/api/window')
  return getCurrentWindow()
}

export async function minimizeWindow() {
  if (isDesktop) await (await currentWindow()).minimize()
}

export async function toggleMaximizeWindow() {
  if (isDesktop) await (await currentWindow()).toggleMaximize()
}

/** 关窗口：会经过 `onCloseRequested`（有任务在跑时先问一句） */
export async function closeWindow() {
  if (isDesktop) await (await currentWindow()).close()
}

/** 窗口是否最大化，以及它变化时通知（标题栏的「最大化 / 还原」图标跟着变） */
export async function watchMaximized(onChange: (maximized: boolean) => void): Promise<() => void> {
  if (!isDesktop) return () => {}
  const win = await currentWindow()
  onChange(await win.isMaximized())
  return win.onResized(async () => onChange(await win.isMaximized()))
}

/** 窗口是否处于全屏状态（macOS 原生全屏时红绿灯自动收起，顶栏左侧无需再留白） */
export async function watchFullscreen(onChange: (fullscreen: boolean) => void): Promise<() => void> {
  if (!isDesktop) return () => {}
  const win = await currentWindow()
  onChange(await win.isFullscreen())
  return win.onResized(async () => onChange(await win.isFullscreen()))
}

/**
 * 关闭前确认。`ask()` 返回 false 就不关。
 * Alt+F4、任务栏右键关闭、标题栏的 × 都走这里。
 */
export async function guardClose(ask: () => Promise<boolean>): Promise<() => void> {
  if (!isDesktop) return () => {}
  const win = await currentWindow()
  return win.onCloseRequested(async (event) => {
    if (!(await ask())) event.preventDefault()
  })
}

export interface FileDropHandlers {
  drop: (paths: string[]) => void
  hover?: (over: boolean) => void
}

/**
 * 桌面端原生文件拖放监听栈（后进先出）：
 * Tauri 启用原生拖放时会拦截整个窗口的 drop 事件，网页内的 `@drop` 不会触发。
 * 改为栈式分发后，弹窗（如「复刻我的声音」）打开时推入栈顶即可独占拖拽事件，
 * 避免底层的全局课件导入监听误拦音频等非课件文件；弹窗关闭后自动交回底层。
 */
const dropStack: FileDropHandlers[] = []
let detachNativeDrop: (() => void) | null = null
let attachingNativeDrop: Promise<void> | null = null

async function ensureNativeDropListener() {
  if (detachNativeDrop || attachingNativeDrop) {
    await attachingNativeDrop
    return
  }
  attachingNativeDrop = (async () => {
    const { getCurrentWebview } = await import('@tauri-apps/api/webview')
    const unlisten = await getCurrentWebview().onDragDropEvent((event) => {
      const top = dropStack[dropStack.length - 1]
      if (!top) return
      const payload = event.payload
      if (payload.type === 'enter' || payload.type === 'over') top.hover?.(true)
      else if (payload.type === 'leave') top.hover?.(false)
      else if (payload.type === 'drop') {
        top.hover?.(false)
        top.drop(payload.paths)
      }
    })
    if (dropStack.length === 0) {
      unlisten()
    } else {
      detachNativeDrop = unlisten
    }
  })()
  try {
    await attachingNativeDrop
  } finally {
    attachingNativeDrop = null
  }
}

/** 把文件拖进窗口：回调拿到的是**完整路径**（浏览器里拿不到，所以只有桌面端有这个功能） */
export async function onFilesDropped(handlers: FileDropHandlers): Promise<() => void> {
  if (!isDesktop) return () => {}
  // 新接管者压栈前，先清掉下层可能停留的悬停遮罩
  dropStack[dropStack.length - 1]?.hover?.(false)
  dropStack.push(handlers)
  await ensureNativeDropListener()
  let removed = false
  return () => {
    if (removed) return
    removed = true
    handlers.hover?.(false)
    const idx = dropStack.lastIndexOf(handlers)
    if (idx !== -1) dropStack.splice(idx, 1)
    if (dropStack.length === 0 && detachNativeDrop) {
      detachNativeDrop()
      detachNativeDrop = null
    }
  }
}

/** 在资源管理器里打开并选中这个文件夹 / 文件 */
export async function revealInFolder(path: string) {
  if (!isDesktop) return
  const { revealItemInDir } = await import('@tauri-apps/plugin-opener')
  await revealItemInDir(path)
}

/**
 * 用系统默认浏览器打开网页。桌面壳里 `window.open` 什么都不会发生，要走 opener 插件；
 * 能打开哪些网址由 capabilities/default.json 限定（现在只有 LibreOffice 官网）。
 */
export async function openExternal(url: string) {
  if (!isDesktop) {
    window.open(url, '_blank', 'noopener')
    return
  }
  const { openUrl } = await import('@tauri-apps/plugin-opener')
  await openUrl(url)
}

/** 藏到托盘（任务继续跑）：点托盘图标、再次双击程序图标都会把窗口拿回来 */
export async function hideWindow() {
  if (isDesktop) await (await currentWindow()).hide()
}

/** 托盘图标的提示文字（有任务在跑时写上几个，窗口藏起来以后看一眼就知道还在跑） */
export async function setTrayTooltip(text: string) {
  if (!isDesktop) return
  try {
    const { TrayIcon } = await import('@tauri-apps/api/tray')
    const tray = await TrayIcon.getById('main')
    await tray?.setTooltip(text)
  } catch {
    /* 托盘还没建好或者被系统禁用：不影响别的 */
  }
}

/* -------------------------------------------------------------- 数据目录（安装版） */

/** 壳眼里的数据目录：`changeable` = 能不能在界面里改（只有安装版、而且本机服务是壳自己起的） */
export interface DataDirInfo {
  path: string
  changeable: boolean
}

/** 选好新位置后壳先看一眼：`move` 搬现有数据过去（空文件夹），`switch` 那里已经有数据，直接用它 */
export interface DataDirPlan {
  path: string
  mode: 'move' | 'switch'
  /** 要搬的数据有多大（字节）；`switch` 时为 0 */
  bytes: number
}

export async function getDataDir(): Promise<DataDirInfo | null> {
  if (!isDesktop) return null
  const { invoke } = await import('@tauri-apps/api/core')
  return invoke<DataDirInfo>('data_dir_info')
}

/** 弹文件夹选择框选数据目录的新位置；取消返回 null */
export async function pickDataDir(current?: string | null): Promise<string | null> {
  if (!isDesktop) return null
  const { open } = await import('@tauri-apps/plugin-dialog')
  const picked = await open({ directory: true, multiple: false, defaultPath: current || undefined, title: '选择数据目录的新位置' })
  return !picked || Array.isArray(picked) ? null : picked
}

/** 新位置能不能用、要怎么换（不动任何文件）；不能用时抛出原因 */
export async function inspectDataDir(path: string): Promise<DataDirPlan> {
  const { invoke } = await import('@tauri-apps/api/core')
  return invoke<DataDirPlan>('inspect_data_dir', { path })
}

/** 正在换数据目录：这时关窗口会把搬了一半的数据留在两处，关闭前确认（App.vue）据此拦下 */
export const dataDirBusy = { value: false }

/** 换数据目录：壳停掉本机服务 → 搬数据（或直接切过去）→ 记下新位置 → 在同一个端口重新起本机服务 */
export async function changeDataDir(path: string): Promise<string> {
  const { invoke } = await import('@tauri-apps/api/core')
  dataDirBusy.value = true
  try {
    return await invoke<string>('change_data_dir', { path })
  } finally {
    dataDirBusy.value = false
  }
}

/**
 * 复制文字到剪贴板，成功返回 true。
 *
 * 桌面壳里走系统剪贴板（Tauri 插件）：网页的 `navigator.clipboard` 要求窗口**有焦点**，
 * 窗口不在前台时会直接失败（实测：后台驱动窗口时三个「复制」全部报「复制失败」）。
 * 浏览器里照旧用 `navigator.clipboard`。
 */
export async function copyText(text: string): Promise<boolean> {
  if (isDesktop) {
    try {
      const { writeText } = await import('@tauri-apps/plugin-clipboard-manager')
      await writeText(text)
      return true
    } catch {
      /* 插件不可用时退回网页接口 */
    }
  }
  try {
    await navigator.clipboard.writeText(text)
    return true
  } catch {
    return false
  }
}

/* -------------------------------------------------------------- 导出位置与导出通知 */

/** 导出 / 下载的事件：壳在开始和结束时各发一次（见 desktop/src-tauri/src/exports.rs） */
export interface ExportEvent {
  url: string
  path: string | null
  name: string | null
  success: boolean
}

/**
 * 导出位置的缓存。点导出链接时要当场决定拦不拦（preventDefault 只能同步调），所以记一份：
 * null = 还没问过壳，'' = 还没选过，其余是选好的文件夹。
 */
let exportDirCache: string | null = null

/** 当前导出位置（壳里才有；还没选过是空字符串；浏览器里由浏览器自己的下载设置决定，返回 null） */
export async function getExportDir(): Promise<string | null> {
  if (!isDesktop) return null
  const { invoke } = await import('@tauri-apps/api/core')
  exportDirCache = await invoke<string>('get_export_dir')
  return exportDirCache
}

/** 弹出文件夹选择框改导出位置；取消返回 null */
export async function chooseExportDir(current?: string | null): Promise<string | null> {
  if (!isDesktop) return null
  const { open } = await import('@tauri-apps/plugin-dialog')
  const picked = await open({
    directory: true,
    multiple: false,
    defaultPath: current || undefined,
    title: '选择导出位置（之后的导出都存到这里，可以在设置里改）',
  })
  if (!picked || Array.isArray(picked)) return null
  const { invoke } = await import('@tauri-apps/api/core')
  exportDirCache = await invoke<string>('set_export_dir', { path: picked })
  return exportDirCache
}

/** 课程/导学/习题/试卷的导出与下载链接 */
const DOWNLOAD_LINK = /\/api\/(?:courses\/[^/]+\/(?:export\/|download\/|exercises\/export|companion\/export)|exercises\/export|catalog\/courses\/[^/]+\/exams\/[^/]+\/export)/

/**
 * 第一次导出：先问导出位置，再发起下载。
 *
 * 以前是壳先把下载取消，问完老师再由前端用脚本重新发起。WebView2 只放行一次没有用户点击的下载，
 * 重新发起的那次被当成「自动下载多个文件」，弹出「http://tauri.localhost 想要下载多个文件」；
 * 老师点了「阻止」，之后的导出就全被拦掉。现在在点击时拦下：没选过导出位置就先选，选好只下载一次。
 */
export function guardFirstExport(handlers: {
  chosen?: (dir: string) => void
  cancelled?: () => void
  failed?: (error: unknown) => void
}): () => void {
  if (!isDesktop) return () => {}
  void getExportDir().catch(() => undefined)
  let busy = false
  const onClick = (event: MouseEvent) => {
    if (event.defaultPrevented || event.button !== 0 || exportDirCache) return
    const link = event.target instanceof Element ? (event.target.closest('a[href]') as HTMLAnchorElement | null) : null
    if (!link || !DOWNLOAD_LINK.test(link.href)) return
    event.preventDefault()
    if (busy) return
    busy = true
    const url = link.href
    void (async () => {
      try {
        // 缓存是刚启动时读的，可能已经过时：先问一次壳
        const existing = await getExportDir()
        const dir = existing || (await chooseExportDir(null))
        if (!dir) {
          handlers.cancelled?.()
          return
        }
        if (!existing) handlers.chosen?.(dir)
        // 这时缓存里已经有导出位置，这次点击不会再被拦，壳把文件存进去
        const a = document.createElement('a')
        a.href = url
        document.body.appendChild(a)
        a.click()
        a.remove()
      } catch (error) {
        handlers.failed?.(error)
      } finally {
        busy = false
      }
    })()
  }
  document.addEventListener('click', onClick, true)
  return () => document.removeEventListener('click', onClick, true)
}

/** 订阅导出开始 / 结束，以及「还没选导出位置」（壳先取消这次下载，等前端问完老师再重新发起） */
export async function onExport(handlers: {
  started?: (e: ExportEvent) => void
  finished?: (e: ExportEvent) => void
  chooseDir?: (e: ExportEvent) => void
}): Promise<() => void> {
  if (!isDesktop) return () => {}
  const { listen } = await import('@tauri-apps/api/event')
  const stops = await Promise.all([
    listen<ExportEvent>('export-started', (e) => handlers.started?.(e.payload)),
    listen<ExportEvent>('export-finished', (e) => handlers.finished?.(e.payload)),
    listen<ExportEvent>('export-choose-dir', (e) => handlers.chooseDir?.(e.payload)),
  ])
  return () => stops.forEach((stop) => stop())
}

export type BackendBootState = 'ready' | 'starting' | 'failed'

/** 主动查询壳层当前本机服务启动状态（防止前端挂载前错过 backend-ready 事件） */
export async function getBackendStatus(): Promise<BackendBootState> {
  if (!isDesktop) return 'ready'
  try {
    const { invoke } = await import('@tauri-apps/api/core')
    return await invoke<BackendBootState>('backend_status')
  } catch {
    return 'ready'
  }
}

/** 订阅桌面壳的本机服务冷启动完成 / 失败事件 */
export async function onBackendBoot(handlers: {
  ready?: () => void
  failed?: (reason: string) => void
}): Promise<() => void> {
  if (!isDesktop) return () => {}
  const { listen } = await import('@tauri-apps/api/event')
  const stops = await Promise.all([
    listen<number>('backend-ready', () => handlers.ready?.()),
    listen<string>('backend-failed', (e) => handlers.failed?.(String(e.payload ?? ''))),
  ])
  return () => stops.forEach((stop) => stop())
}

/* -------------------------------------------------------------- 应用内自动更新 */

/** 公开库 Releases 页面（优先走 Gitea，应用内下载缓慢或浏览器模式下手动获取安装包兜底） */
export const RELEASES_URL = 'https://gitea.com/jusong1005/teaching-agent-public/releases'

/** 正在执行重启安装更新：窗口关闭守卫（App.vue）据此直接放行，避免拦住安装器退出壳进程 */
export const updatingInstall = { value: false }

export interface UpdateProgress {
  phase: 'started' | 'progress' | 'finished'
  downloadedBytes: number
  totalBytes: number | null
}

export interface AppUpdateHandle {
  currentVersion: string
  version: string
  date?: string
  body?: string
  download: (onProgress?: (p: UpdateProgress) => void) => Promise<void>
  install: () => Promise<void>
  close: () => Promise<void>
}

interface RustUpdateInfo {
  currentVersion: string
  version: string
  date?: string | null
  body?: string | null
}

type RustDownloadEvent =
  | { phase: 'started'; totalBytes?: number | null }
  | { phase: 'progress'; chunkLength: number; totalBytes?: number | null }
  | { phase: 'finished' }

/**
 * 检查是否有新版本可用；无更新或非桌面环境返回 null。
 * 走 Rust 端加固命令：Gitea 优先的多源并发竞速探测（同时覆盖直连与系统代理模式），
 * 下载阶段默认优先直连 Gitea Release 并在失败时自动跨源切换兜底，最终由 tauri-plugin-updater 完成 Ed25519 签名校验。
 */
export async function checkAppUpdate(timeoutMs = 10000): Promise<AppUpdateHandle | null> {
  if (!isDesktop) return null
  const { Channel, invoke } = await import('@tauri-apps/api/core')
  const info = await invoke<RustUpdateInfo | null>('check_app_update', { timeoutMs })
  if (!info) return null

  let downloaded = 0
  let total: number | null = null

  return {
    currentVersion: info.currentVersion,
    version: info.version,
    date: info.date ?? undefined,
    body: info.body ?? undefined,
    async download(onProgress) {
      downloaded = 0
      total = null
      const onEvent = new Channel<RustDownloadEvent>()
      onEvent.onmessage = (event) => {
        if (event.phase === 'started') {
          downloaded = 0
          total = event.totalBytes ?? null
          onProgress?.({ phase: 'started', downloadedBytes: 0, totalBytes: total })
        } else if (event.phase === 'progress') {
          downloaded += event.chunkLength
          if (event.totalBytes != null) total = event.totalBytes
          onProgress?.({ phase: 'progress', downloadedBytes: downloaded, totalBytes: total })
        } else if (event.phase === 'finished') {
          onProgress?.({ phase: 'finished', downloadedBytes: downloaded, totalBytes: total })
        }
      }
      await invoke('download_app_update', { onEvent })
    },
    async install() {
      updatingInstall.value = true
      try {
        await invoke('install_app_update')
      } catch (error) {
        updatingInstall.value = false
        throw error
      }
    },
    async close() {
      try {
        await invoke('clear_app_update')
      } catch {
        /* 已释放时忽略 */
      }
    },
  }
}
