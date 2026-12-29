import { computed, h, ref } from 'vue'
import { defineStore } from 'pinia'
import { ElButton, ElMessage, ElNotification, type NotificationHandle } from 'element-plus'

import {
  RELEASES_URL,
  checkAppUpdate,
  isDesktop,
  openExternal,
  type AppUpdateHandle,
} from '@/lib/desktop'
import { useLiveStore } from '@/stores/live'

export type UpdateStatus =
  | 'idle'
  | 'checking'
  | 'available'
  | 'up-to-date'
  | 'downloading'
  | 'ready'
  | 'installing'
  | 'error'

const SKIP_KEY = 'ta.skippedUpdateVersion'
const LAST_VERSION_KEY = 'ta.lastRunningVersion'
/** 静默检查失败后的退避重试间隔：15s → 60s → 5min，避免偶发网络/代理抖动后干等 4 小时 */
const SILENT_RETRY_DELAYS_MS = [15_000, 60_000, 5 * 60_000]
/** 断网恢复 / 切回窗口 / 进入关于页自动补查的最小节流间隔 */
const AUTO_RECHECK_MIN_GAP_MS = 30_000

function readStorage(key: string): string {
  try {
    return localStorage.getItem(key) || ''
  } catch {
    return ''
  }
}

function writeStorage(key: string, val: string) {
  try {
    if (val) localStorage.setItem(key, val)
    else localStorage.removeItem(key)
  } catch {
    /* localStorage 不可写时不影响主流程 */
  }
}

/** 简单语义化版本比较（`0.3.3` > `0.3.2` 返回正数） */
function compareSemver(a: string, b: string): number {
  const pa = a.replace(/^v/i, '').split('.').map((n) => parseInt(n, 10) || 0)
  const pb = b.replace(/^v/i, '').split('.').map((n) => parseInt(n, 10) || 0)
  const len = Math.max(pa.length, pb.length)
  for (let i = 0; i < len; i++) {
    const diff = (pa[i] ?? 0) - (pb[i] ?? 0)
    if (diff !== 0) return diff
  }
  return 0
}

export const useUpdaterStore = defineStore('updater', () => {
  const status = ref<UpdateStatus>('idle')
  const dialogOpen = ref(false)
  const bannerDismissed = ref(false)
  const version = ref('')
  const currentVersion = ref(__APP_VERSION__)
  const pubDate = ref('')
  const notes = ref('')
  const downloadedBytes = ref(0)
  const totalBytes = ref<number | null>(null)
  const error = ref('')
  const skippedVersion = ref(readStorage(SKIP_KEY))
  /** 本次运行期间是否已成功连通更新源完成过一次有效检查 */
  const lastCheckedOk = ref(false)

  let activeHandle: AppUpdateHandle | null = null
  let readyNotification: NotificationHandle | null = null
  let retryTimer: number | undefined
  let silentRetryIndex = 0
  let lastAttemptAt = 0

  function closeReadyNotification() {
    readyNotification?.close()
    readyNotification = null
  }

  function clearRetryTimer() {
    if (retryTimer !== undefined) {
      window.clearTimeout(retryTimer)
      retryTimer = undefined
    }
  }

  function scheduleSilentRetry() {
    clearRetryTimer()
    const delay = SILENT_RETRY_DELAYS_MS[silentRetryIndex]
    if (delay === undefined) return
    silentRetryIndex += 1
    retryTimer = window.setTimeout(() => {
      retryTimer = undefined
      if (!lastCheckedOk.value && !hasUpdate.value) {
        void checkUpdate({ silent: true })
      }
    }, delay)
  }

  const hasUpdate = computed(() =>
    ['available', 'downloading', 'ready', 'installing'].includes(status.value) && Boolean(version.value),
  )

  /** 顶栏提醒胶囊与角标：有更新且未被用户跳过（若已在下载或待安装则始终显示） */
  const showBadge = computed(() => {
    if (!isDesktop || !hasUpdate.value) return false
    if (status.value === 'downloading' || status.value === 'ready' || status.value === 'installing') {
      return true
    }
    return version.value !== skippedVersion.value
  })

  /** 顶部全局醒目更新横幅：有未跳过更新且本次启动未手动收起时显示 */
  const showBanner = computed(() => showBadge.value && !bannerDismissed.value)

  /** 标题栏紧凑更新胶囊：仅在用户手动收起顶部横幅后接力展示，避免与横幅上下同时叠出两个大按钮 */
  const showTitlebarChip = computed(() => showBadge.value && !showBanner.value)

  const percent = computed(() => {
    if (status.value === 'ready' || status.value === 'installing') return 100
    if (!totalBytes.value || totalBytes.value <= 0) return 0
    return Math.min(99, Math.round((downloadedBytes.value / totalBytes.value) * 100))
  })

  /** 供顶部细横幅展示的单行摘要 */
  const shortNote = computed(() => {
    const first = notes.value
      .split(/\r?\n/)
      .map((l) => l.replace(/^[-*•\s]+/, '').trim())
      .find(Boolean)
    return first ? (first.length > 48 ? `${first.slice(0, 48)}…` : first) : '覆盖升级仅更新程序本体，课程与配置完整保留'
  })

  async function replaceHandle(next: AppUpdateHandle | null) {
    closeReadyNotification()
    const prev = activeHandle
    activeHandle = next
    if (prev && prev !== next) {
      await prev.close()
    }
  }

  /**
   * 检测是否为刚升级后的首次启动：若上次运行版本号低于当前版本号，返回 `{ from, to }` 供界面弹出升级成功确认。
   */
  function consumeJustUpdated(): { from: string; to: string } | null {
    const prev = readStorage(LAST_VERSION_KEY)
    writeStorage(LAST_VERSION_KEY, __APP_VERSION__)
    if (prev && compareSemver(__APP_VERSION__, prev) > 0) {
      return { from: prev, to: __APP_VERSION__ }
    }
    return null
  }

  /**
   * 检查更新。
   * - `silent: true`（启动后自动检查与定时巡检）：网络异常静默忽略，发现新版本时自动点亮顶部横幅、顶栏按钮与红点角标；
   * - `silent: false`（设置页手动点击）：给出明确反馈，若发现新版自动打开更新详情弹窗。
   */
  async function checkUpdate(opts: { silent?: boolean } = {}) {
    if (!isDesktop) {
      if (!opts.silent) openReleasesPage()
      return
    }
    if (status.value === 'checking' || status.value === 'downloading' || status.value === 'installing') {
      if (!opts.silent && hasUpdate.value) dialogOpen.value = true
      return
    }
    if (status.value === 'ready' && activeHandle) {
      if (!opts.silent) dialogOpen.value = true
      return
    }

    const prevFoundVersion = version.value
    clearRetryTimer()
    lastAttemptAt = Date.now()
    status.value = 'checking'
    error.value = ''
    try {
      const found = await checkAppUpdate(opts.silent ? 10000 : 15000)
      lastCheckedOk.value = true
      silentRetryIndex = 0
      if (!found) {
        await replaceHandle(null)
        version.value = ''
        notes.value = ''
        pubDate.value = ''
        status.value = 'up-to-date'
        if (!opts.silent) ElMessage.success(`当前已是最新版本（v${__APP_VERSION__}）`)
        return
      }

      await replaceHandle(found)
      currentVersion.value = found.currentVersion || __APP_VERSION__
      version.value = found.version
      pubDate.value = found.date || ''
      notes.value = (found.body || '').trim()
      downloadedBytes.value = 0
      totalBytes.value = null
      status.value = 'available'

      // 发现更高新版本时重新展开顶部横幅
      if (found.version !== prevFoundVersion) {
        bannerDismissed.value = false
      }

      if (!opts.silent) {
        // 手动点「检查更新」时，若此前跳过过该版本则主动解除跳过并展示弹窗
        if (skippedVersion.value === found.version) {
          skippedVersion.value = ''
          writeStorage(SKIP_KEY, '')
        }
        bannerDismissed.value = false
        dialogOpen.value = true
      }
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err)
      error.value = msg
      status.value = opts.silent ? 'idle' : 'error'
      if (opts.silent) {
        scheduleSilentRetry()
      } else if (/target.*not found|platform.*was not found/i.test(msg)) {
        ElMessage.warning('新版本当前平台的安装包仍在云端构建中，请几分钟后再试或点击「发布页面」查看')
      } else {
        ElMessage.warning('连接更新源超时或不可用，请稍后重试或点击「发布页面」在浏览器下载')
      }
    }
  }

  /**
   * 断网恢复、窗口切回前台或打开「设置 → 关于」时调用：
   * 若本次启动尚未成功连通更新源，则自动补查一次（带 30 秒节流）。
   */
  function ensureCheckedSoon() {
    if (!isDesktop || lastCheckedOk.value || hasUpdate.value) return
    if (status.value === 'checking' || status.value === 'downloading' || status.value === 'installing') return
    if (Date.now() - lastAttemptAt < AUTO_RECHECK_MIN_GAP_MS) return
    silentRetryIndex = 0
    void checkUpdate({ silent: true })
  }

  async function startDownload() {
    if (!activeHandle || status.value === 'downloading' || status.value === 'installing') return
    status.value = 'downloading'
    bannerDismissed.value = false
    error.value = ''
    downloadedBytes.value = 0
    totalBytes.value = null
    try {
      await activeHandle.download((p) => {
        downloadedBytes.value = p.downloadedBytes
        totalBytes.value = p.totalBytes
      })
      status.value = 'ready'
      bannerDismissed.value = false
      if (!dialogOpen.value) {
        const ver = version.value
        const runningCount = useLiveStore().runningJobs.length
        closeReadyNotification()
        readyNotification = ElNotification({
          type: 'success',
          title: `Lectio v${ver} 已下载就绪`,
          duration: 0,
          onClose: () => {
            readyNotification = null
          },
          message: h('div', { style: 'display:flex;flex-direction:column;gap:8px;' }, [
            h(
              'span',
              runningCount > 0
                ? `当前有 ${runningCount} 个生成任务正在运行，建议完成后再重启安装。`
                : '安装包已通过签名校验，重启后约 3～5 秒完成覆盖升级。',
            ),
            h('div', { style: 'display:flex;gap:8px;' }, [
              h(
                ElButton,
                {
                  size: 'small',
                  type: 'primary',
                  onClick: () => {
                    requestInstall()
                  },
                },
                () => (runningCount > 0 ? '查看并安装' : '立即重启安装'),
              ),
            ]),
          ]),
        })
      }
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err)
      error.value = msg
      status.value = 'available'
      ElMessage.error(`安装包下载失败：${msg}`)
    }
  }

  /**
   * 统一响应所有「立即重启安装」入口：
   * - 无后台任务在跑时直接关闭提示并执行重启安装，不再二次弹窗；
   * - 仅在当前有生成任务运行时打开详情弹窗提醒用户确认，避免误中断任务。
   */
  function requestInstall() {
    if (!activeHandle || status.value !== 'ready') return
    closeReadyNotification()
    if (useLiveStore().runningJobs.length > 0) {
      dialogOpen.value = true
      return
    }
    void startInstall()
  }

  async function startInstall() {
    if (!activeHandle || status.value !== 'ready') return
    closeReadyNotification()
    status.value = 'installing'
    error.value = ''
    ElMessage.info('正在重启并安装更新…')
    try {
      await activeHandle.install()
      // 正常情况下 Windows NSIS / macOS request_restart 会立即退出当前进程；
      // 若系统安全策略暂缓拉起新实例，给明确提示并避免按钮永久转圈
      window.setTimeout(() => {
        if (status.value === 'installing') {
          status.value = 'ready'
          ElMessage.success('新版本已安装完成，若未自动重启请退出软件后重新打开')
        }
      }, 6000)
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err)
      error.value = msg
      status.value = 'ready'
      ElMessage.error(`启动安装程序失败：${msg}`)
    }
  }

  function dismissBanner() {
    bannerDismissed.value = true
  }

  function skipCurrentVersion() {
    if (!version.value) return
    skippedVersion.value = version.value
    writeStorage(SKIP_KEY, version.value)
    bannerDismissed.value = true
    dialogOpen.value = false
    ElMessage.info(`已跳过 v${version.value} 提醒，仍可随时在「设置 → 关于」中检查更新`)
  }

  function openReleasesPage() {
    void openExternal(RELEASES_URL)
  }

  return {
    status,
    dialogOpen,
    bannerDismissed,
    version,
    currentVersion,
    pubDate,
    notes,
    shortNote,
    downloadedBytes,
    totalBytes,
    error,
    skippedVersion,
    lastCheckedOk,
    hasUpdate,
    showBadge,
    showBanner,
    showTitlebarChip,
    percent,
    consumeJustUpdated,
    checkUpdate,
    ensureCheckedSoon,
    startDownload,
    requestInstall,
    startInstall,
    dismissBanner,
    skipCurrentVersion,
    openReleasesPage,
  }
})
