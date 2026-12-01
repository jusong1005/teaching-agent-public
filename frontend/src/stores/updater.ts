import { computed, ref } from 'vue'
import { defineStore } from 'pinia'
import { ElMessage } from 'element-plus'

import {
  RELEASES_URL,
  checkAppUpdate,
  isDesktop,
  openExternal,
  type AppUpdateHandle,
} from '@/lib/desktop'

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

function readSkipped(): string {
  try {
    return localStorage.getItem(SKIP_KEY) || ''
  } catch {
    return ''
  }
}

function writeSkipped(ver: string) {
  try {
    if (ver) localStorage.setItem(SKIP_KEY, ver)
    else localStorage.removeItem(SKIP_KEY)
  } catch {
    /* localStorage 不可写时不影响主流程 */
  }
}

export const useUpdaterStore = defineStore('updater', () => {
  const status = ref<UpdateStatus>('idle')
  const dialogOpen = ref(false)
  const version = ref('')
  const currentVersion = ref(__APP_VERSION__)
  const pubDate = ref('')
  const notes = ref('')
  const downloadedBytes = ref(0)
  const totalBytes = ref<number | null>(null)
  const error = ref('')
  const skippedVersion = ref(readSkipped())

  let activeHandle: AppUpdateHandle | null = null

  const hasUpdate = computed(() =>
    ['available', 'downloading', 'ready', 'installing'].includes(status.value) && Boolean(version.value),
  )

  /** 顶栏提醒胶囊：有更新且未被用户跳过（若已在下载或待安装则始终显示） */
  const showBadge = computed(() => {
    if (!isDesktop || !hasUpdate.value) return false
    if (status.value === 'downloading' || status.value === 'ready' || status.value === 'installing') {
      return true
    }
    return version.value !== skippedVersion.value
  })

  const percent = computed(() => {
    if (status.value === 'ready' || status.value === 'installing') return 100
    if (!totalBytes.value || totalBytes.value <= 0) return 0
    return Math.min(99, Math.round((downloadedBytes.value / totalBytes.value) * 100))
  })

  async function replaceHandle(next: AppUpdateHandle | null) {
    const prev = activeHandle
    activeHandle = next
    if (prev && prev !== next) {
      await prev.close()
    }
  }

  /**
   * 检查更新。
   * - `silent: true`（启动后自动检查）：网络异常静默忽略，绝不弹窗打扰备课；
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

    status.value = 'checking'
    error.value = ''
    try {
      const found = await checkAppUpdate(opts.silent ? 10000 : 15000)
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

      if (!opts.silent) {
        // 手动点「检查更新」时，若此前跳过过该版本则主动解除跳过并展示弹窗
        if (skippedVersion.value === found.version) {
          skippedVersion.value = ''
          writeSkipped('')
        }
        dialogOpen.value = true
      }
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err)
      error.value = msg
      status.value = opts.silent ? 'idle' : 'error'
      if (!opts.silent) {
        ElMessage.warning('连接更新源超时或不可用，可点击「前往下载页」在浏览器查看最新版本')
      }
    }
  }

  async function startDownload() {
    if (!activeHandle || status.value === 'downloading' || status.value === 'installing') return
    status.value = 'downloading'
    error.value = ''
    downloadedBytes.value = 0
    totalBytes.value = null
    try {
      await activeHandle.download((p) => {
        downloadedBytes.value = p.downloadedBytes
        totalBytes.value = p.totalBytes
      })
      status.value = 'ready'
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err)
      error.value = msg
      status.value = 'available'
      ElMessage.error(`安装包下载失败：${msg}`)
    }
  }

  async function startInstall() {
    if (!activeHandle || status.value !== 'ready') return
    status.value = 'installing'
    error.value = ''
    try {
      await activeHandle.install()
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err)
      error.value = msg
      status.value = 'ready'
      ElMessage.error(`启动安装程序失败：${msg}`)
    }
  }

  function skipCurrentVersion() {
    if (!version.value) return
    skippedVersion.value = version.value
    writeSkipped(version.value)
    dialogOpen.value = false
    ElMessage.info(`已跳过 v${version.value} 提醒，仍可随时在「设置 → 关于」中检查更新`)
  }

  function openReleasesPage() {
    void openExternal(RELEASES_URL)
  }

  return {
    status,
    dialogOpen,
    version,
    currentVersion,
    pubDate,
    notes,
    downloadedBytes,
    totalBytes,
    error,
    skippedVersion,
    hasUpdate,
    showBadge,
    percent,
    checkUpdate,
    startDownload,
    startInstall,
    skipCurrentVersion,
    openReleasesPage,
  }
})
