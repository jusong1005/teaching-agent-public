<script setup lang="ts">
import { h, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElButton, ElMessage, ElMessageBox, ElNotification } from 'element-plus'

import { ApiError, api } from '@/api/client'
import { dedupBatchPdfs } from '@/lib/importDedup'
import { ensureRenderer } from '@/lib/renderer'
import { clearSetupSeen, markSetupSeen, setupSeen } from '@/lib/setup'
import CommandPalette from '@/components/CommandPalette.vue'
import IconRail from '@/components/IconRail.vue'
import StartupSplash from '@/components/StartupSplash.vue'
import TitleBar from '@/components/TitleBar.vue'
import UpdateBanner from '@/components/UpdateBanner.vue'
import UpdateDialog from '@/components/UpdateDialog.vue'
import {
  chooseExportDir,
  dataDirBusy,
  desktopBackendInitiallyReady,
  getBackendStatus,
  guardClose,
  guardFirstExport,
  hideWindow,
  isDesktop,
  isMac,
  onBackendBoot,
  onExport,
  onFilesDropped,
  revealInFolder,
  setTrayTooltip,
  updatingInstall,
  type ExportEvent,
} from '@/lib/desktop'
import { useAssistantStore } from '@/stores/assistant'
import { useLiveStore } from '@/stores/live'
import { useProviderStore } from '@/stores/providers'
import { useUiStore } from '@/stores/ui'
import { useUpdaterStore } from '@/stores/updater'

const ui = useUiStore()
const assistant = useAssistantStore()
const providers = useProviderStore()
const live = useLiveStore()
const updater = useUpdaterStore()
const router = useRouter()
const route = useRoute()

/** 一级页面的顺序，对应 Ctrl+1~4，和左侧导航从上到下的顺序一致：课程 / 自由提问 / 任务 / 设置。 */
const RAIL_ROUTES = ['/courses', '/ask', '/tasks', '/settings']

function onKey(e: KeyboardEvent) {
  if (!(e.ctrlKey || e.metaKey)) return
  const target = e.target as HTMLElement | null
  const typing = target && (target.tagName === 'INPUT' || target.tagName === 'TEXTAREA')

  // Ctrl+K 搜索（输入框里也生效）
  if (e.key.toLowerCase() === 'k' && !e.shiftKey && !e.altKey) {
    e.preventDefault()
    ui.toggleSearch()
    return
  }

  // Ctrl+J：在课件/编辑页切换本场景 AI，其余页面跳至「自由提问」独立页
  if (e.key.toLowerCase() === 'j' && !e.shiftKey && !e.altKey) {
    e.preventDefault()
    if (assistant.hasEmbeddedHost) {
      assistant.toggle()
    } else {
      void router.push('/ask')
    }
    return
  }

  // Ctrl+, 打开设置（唯一一处设置）
  if (e.key === ',') {
    e.preventDefault()
    void router.push('/settings')
    return
  }

  // Ctrl+1~3 切一级页面；在输入框里不抢键
  const n = Number(e.key)
  if (!typing && n >= 1 && n <= RAIL_ROUTES.length) {
    e.preventDefault()
    void router.push(RAIL_ROUTES[n - 1])
  }
}

/* -------------------------------------------------- 窗口全局拖放：拖文件导入、直接提示生成 */

const dropHover = ref(false)
const COURSEWARE = /\.(pptx?|pdf|zip|7z|rar|tar|tar\.gz|tgz|tar\.bz2|tbz2|tar\.xz|txz)$/i
const SLIDE_IMAGE = /\.(png|jpe?g|webp|bmp)$/i

async function startDroppedJob(kind: 'notes' | 'full', pptPath: string) {
  if (kind === 'full' && providers.ttsProblem) {
    ElMessage.warning(`${providers.ttsProblem}，请先在「设置 → 模型服务」中配置语音合成`)
    return
  }
  if (!(await ensureRenderer(kind, pptPath))) return
  const job = await live.startJob({
    kind,
    ppt: pptPath,
    sectionLevel: 4,
    sectionMinutes: 3,
    minKpMinutes: kind === 'full' ? 1 : undefined,
    qualityCheck: false,
    voice: kind === 'full' ? providers.defaultVoice : undefined,
    noChapterVideo: kind === 'full' ? true : undefined,
  })
  if (!job) {
    ElMessage.error(live.error || '任务启动失败')
    return
  }
  ElMessage.success(`已开始：${job.title}`)
}

async function finishDroppedImport(
  importedPaths: string[],
  needRenderPaths: string[],
  count: number,
  skippedPdfs = 0,
) {
  await Promise.all([live.loadCourses(), live.loadImported(), live.loadCatalog()])
  if (needRenderPaths.length) void live.renderImported(needRenderPaths)
  const firstPath = importedPaths[0] || ''
  const firstName = firstPath.split(/[\\/]/).pop() ?? ''
  const firstStem = firstName.replace(/\.(pptx?|pdf)$/i, '')
  await router.push({ path: '/courses', query: firstStem ? { tab: 'slides', chapter: firstStem } : { tab: 'slides' } })

  if (!firstPath) return
  const noteTitle = count === 1 ? `已导入「${firstStem || firstName}」` : `已导入 ${count} 份课件`
  const skipNote = skippedPdfs > 0 ? `已自动跳过 ${skippedPdfs} 份同名 PDF 副本，` : ''
  const subText = needRenderPaths.length
    ? `${skipNote}正在后台渲染课件画面，现在就可以直接发起生成：`
    : `${skipNote}课件画面已就绪，现在就可以直接发起生成：`
  const handle = ElNotification({
    type: 'success',
    title: noteTitle,
    duration: 12000,
    message: h('div', { style: 'display:flex;flex-direction:column;gap:8px;' }, [
      h('span', subText),
      h('div', { style: 'display:flex;gap:8px;flex-wrap:wrap;' }, [
        h(
          ElButton,
          {
            size: 'small',
            onClick: () => {
              handle.close()
              void startDroppedJob('notes', firstPath)
            },
          },
          () => '生成讲稿',
        ),
        h(
          ElButton,
          {
            size: 'small',
            type: 'primary',
            onClick: () => {
              handle.close()
              void startDroppedJob('full', firstPath)
            },
          },
          () => '一键生成到视频',
        ),
      ]),
    ]),
  })
}

function currentDropDestination() {
  return live.currentGroup && !live.currentGroup.virtual ? { courseId: live.currentGroup.id } : {}
}

/** 桌面端：把 PPT / PDF / 幻灯片图片拖进窗口 = 立刻导入并弹出生成提示 */
async function importDropped(paths: string[]) {
  const rawFiles = paths.filter((p) => COURSEWARE.test(p))
  const images = paths.filter((p) => SLIDE_IMAGE.test(p))
  if (!rawFiles.length && !images.length) {
    ElMessage.warning('只能导入 .ppt / .pptx / .pdf、幻灯片图片（.png / .jpg / .webp），或课件压缩包（.zip / .7z / .rar / .tar.gz）')
    return
  }
  const { kept: files, skippedPdfs: batchSkippedPdfs } = dedupBatchPdfs(rawFiles, (p) => p)
  const to = currentDropDestination()
  let ok = 0
  let skippedPdfs = batchSkippedPdfs
  const importedPaths: string[] = []
  const needRenderPaths: string[] = []
  for (const path of files) {
    try {
      const result = await api.importLocal(path, to)
      const list = result.files ?? [result]
      ok += list.length
      skippedPdfs += result.skippedDuplicatePdfs ?? 0
      for (const item of list) {
        if (item.path) {
          importedPaths.push(item.path)
          needRenderPaths.push(item.path)
        }
      }
    } catch (error) {
      const name = path.split(/[\\/]/).pop()
      ElMessage.error(`「${name}」导入失败：${error instanceof ApiError ? error.message : String(error)}`)
    }
  }
  if (images.length) {
    try {
      const result = await api.importLocalImages(images, '', to)
      ok += 1
      if (result.path) importedPaths.push(result.path)
    } catch (error) {
      ElMessage.error(`幻灯片图片导入失败：${error instanceof ApiError ? error.message : String(error)}`)
    }
  }
  if (!ok) return
  await finishDroppedImport(importedPaths, needRenderPaths, ok, skippedPdfs)
}

/** 浏览器端：直接把 PPT 拖进主窗口也走同样的自动导入与生成提示闭环 */
async function importDroppedBrowserFiles(fileList: File[]) {
  const rawFiles = fileList.filter((f) => COURSEWARE.test(f.name))
  const images = fileList.filter((f) => SLIDE_IMAGE.test(f.name))
  if (!rawFiles.length && !images.length) {
    ElMessage.warning('只能导入 .ppt / .pptx / .pdf、幻灯片图片（.png / .jpg / .webp），或课件压缩包')
    return
  }
  const { kept: files, skippedPdfs: batchSkippedPdfs } = dedupBatchPdfs(rawFiles, (f) => f.name)
  const to = currentDropDestination()
  let ok = 0
  let skippedPdfs = batchSkippedPdfs
  const importedPaths: string[] = []
  const needRenderPaths: string[] = []
  for (const file of files) {
    try {
      const result = await api.importCourseware(file, to)
      const list = result.files ?? [result]
      ok += list.length
      skippedPdfs += result.skippedDuplicatePdfs ?? 0
      for (const item of list) {
        if (item.path) {
          importedPaths.push(item.path)
          needRenderPaths.push(item.path)
        }
      }
    } catch (error) {
      ElMessage.error(`「${file.name}」导入失败：${error instanceof ApiError ? error.message : String(error)}`)
    }
  }
  if (images.length) {
    try {
      const name = images[0].name.replace(SLIDE_IMAGE, '').replace(/[-_\s]*\d+$/, '').trim() || '图片课件'
      const result = await api.importImages(images, name.slice(0, 60), to)
      ok += 1
      if (result.path) importedPaths.push(result.path)
    } catch (error) {
      ElMessage.error(`幻灯片图片导入失败：${error instanceof ApiError ? error.message : String(error)}`)
    }
  }
  if (!ok) return
  await finishDroppedImport(importedPaths, needRenderPaths, ok, skippedPdfs)
}

/**
 * 有任务在跑时关窗口（×、Alt+F4、托盘菜单「退出」）：先问一句。
 * - 「隐藏到托盘」：窗口藏起来，任务接着跑；点托盘图标或再打开一次程序就回来；
 * - 「仍然关闭」：任务中断，已完成的页面留在缓存里，下次重新运行接着做；
 * - 弹窗的 × 或 Esc：哪儿也不去。
 */
async function confirmClose(): Promise<boolean> {
  if (updatingInstall.value) return true
  if (dataDirBusy.value) {
    ElMessage.warning('正在更改数据目录，完成后再关闭')
    return false
  }
  if (live.notesDirty || live.scriptDirty) {
    try {
      await ElMessageBox.confirm(
        '当前页面有未保存的讲义或讲稿修改，直接关闭会丢失这些改动。',
        '有未保存的修改',
        { confirmButtonText: '放弃修改并关闭', cancelButtonText: '返回保存', type: 'warning' },
      )
    } catch {
      return false
    }
  }
  const running = live.runningJobs
  if (!running.length) return true
  const names = running.map((j) => `${j.courseId} · ${j.title}`).join('、')
  const hideHint = isMac
    ? `还有任务在运行：${names}。隐藏到后台后任务继续运行（点击程序坞或顶部菜单栏图标可回到窗口）；关闭会中断任务，已完成的页面会保留，下次重新运行会接着做。`
    : `还有任务在运行：${names}。隐藏到托盘后任务继续运行；关闭会中断任务，已完成的页面会保留，下次重新运行会接着做。`
  try {
    await ElMessageBox.confirm(
      hideHint,
      '还有任务在运行',
      { confirmButtonText: isMac ? '隐藏到后台' : '隐藏到托盘', cancelButtonText: '仍然关闭', distinguishCancelAndClose: true, type: 'warning' },
    )
    await hideWindow()
    return false
  } catch (action) {
    return action === 'cancel'
  }
}

/** 托盘提示：有任务在跑时写上几个（窗口藏到托盘以后，鼠标停在图标上就知道还在跑） */
watch(
  () => live.runningJobs.length,
  (n) => void setTrayTooltip(n ? `Lectio · ${n} 个任务在运行` : 'Lectio'),
)

/**
 * 导出 / 下载的提示。壳里 WebView2 不显示下载栏，以前点了「导出 Word」像没反应，
 * 老师连点几次，下载文件夹里多出一串 (1) (2)。现在开始时说一声，结束时给「打开所在文件夹」。
 */
function exportStarted(e: ExportEvent) {
  ElMessage.info(`正在导出：${e.name ?? '文件'}`)
}

function exportFinished(e: ExportEvent) {
  if (!e.success || !e.path) {
    ElMessage.error(`导出失败：${e.name ?? e.url}`)
    return
  }
  const path = e.path
  ElNotification({
    type: 'success',
    title: '已导出',
    duration: 6000,
    message: h('div', { class: 'export-note' }, [
      h('div', { class: 'export-path', title: path }, path),
      h(ElButton, { size: 'small', type: 'primary', link: true, onClick: () => void revealInFolder(path) }, () =>
        isMac ? '在访达中显示' : '打开所在文件夹',
      ),
    ]),
  })
}

/**
 * 还没选导出位置时，导出链接的点击由 guardFirstExport 先拦下来问老师存哪（老师要求不要默认存到 C 盘的「下载」）。
 * 万一有没拦到的下载，壳会把它取消并发 export-choose-dir：这里也问一次，但不替老师重新发起，
 * 请他再点一次。脚本重新发起的下载会被 WebView2 当成「自动下载多个文件」弹权限框。
 */
let choosing = false
async function exportChooseDir() {
  if (choosing) return
  choosing = true
  try {
    const dir = await chooseExportDir(null)
    if (!dir) {
      ElMessage.info('已取消导出：没有选择导出位置')
      return
    }
    ElMessage.success(`导出位置：${dir}，再点一次导出就会存到这里`)
  } catch (error) {
    ElMessage.error(`设置导出位置失败：${error instanceof Error ? error.message : String(error)}`)
  } finally {
    choosing = false
  }
}

const cleanups: Array<() => void> = []

onMounted(async () => {
  if (!isDesktop) {
    let dragDepth = 0
    const hasFileDrag = (e: DragEvent) =>
      Boolean(e.dataTransfer?.types && Array.from(e.dataTransfer.types).includes('Files')) && !document.querySelector('.el-dialog')
    const onDragEnter = (e: DragEvent) => {
      if (!hasFileDrag(e)) return
      e.preventDefault()
      dragDepth += 1
      dropHover.value = true
    }
    const onDragOver = (e: DragEvent) => {
      if (!hasFileDrag(e)) return
      e.preventDefault()
      dropHover.value = true
    }
    const onDragLeave = (e: DragEvent) => {
      if (!dropHover.value) return
      dragDepth = Math.max(0, dragDepth - 1)
      if (dragDepth === 0 || !e.relatedTarget) dropHover.value = false
    }
    const onDropWindow = (e: DragEvent) => {
      if (!hasFileDrag(e)) return
      e.preventDefault()
      dragDepth = 0
      dropHover.value = false
      const dropped = e.dataTransfer?.files ? Array.from(e.dataTransfer.files) : []
      if (dropped.length) void importDroppedBrowserFiles(dropped)
    }
    window.addEventListener('dragenter', onDragEnter)
    window.addEventListener('dragover', onDragOver)
    window.addEventListener('dragleave', onDragLeave)
    window.addEventListener('drop', onDropWindow)
    cleanups.push(() => {
      window.removeEventListener('dragenter', onDragEnter)
      window.removeEventListener('dragover', onDragOver)
      window.removeEventListener('dragleave', onDragLeave)
      window.removeEventListener('drop', onDropWindow)
    })
    return
  }
  cleanups.push(await onFilesDropped({ drop: (paths) => void importDropped(paths), hover: (v) => (dropHover.value = v) }))
  cleanups.push(await guardClose(confirmClose))
  cleanups.push(await onExport({ started: exportStarted, finished: exportFinished, chooseDir: exportChooseDir }))
  cleanups.push(
    guardFirstExport({
      chosen: (dir) => ElMessage.success(`导出位置：${dir}（可在设置 → 数据目录里更改）`),
      cancelled: () => ElMessage.info('已取消导出：没有选择导出位置'),
      failed: (error) => ElMessage.error(`设置导出位置失败：${error instanceof Error ? error.message : String(error)}`),
    }),
  )
  // 刚完成升级首次启动时弹出明确确认，让老师知道软件已经更新到新版
  const upgraded = updater.consumeJustUpdated()
  if (upgraded) {
    ElNotification({
      type: 'success',
      title: `Lectio 已更新至 v${upgraded.to}`,
      duration: 8000,
      message: h('div', { style: 'display:flex;flex-direction:column;gap:6px;' }, [
        h('span', `已从 v${upgraded.from} 升级完成，本地课程、课件与 API Key 配置均已完整保留。`),
        h(
          ElButton,
          { size: 'small', type: 'primary', link: true, style: 'align-self:flex-start;padding:0;', onClick: () => updater.openReleasesPage() },
          () => '查看本版更新说明',
        ),
      ]),
    })
  }
  // 启动 2 秒后静默并发探测新版本，之后每 4 小时定时巡检一次；
  // 若启动时网络抖动失败，updater store 会自动退避重试，联网恢复或窗口切回前台也会立即补查
  const updateTimer = window.setTimeout(() => void updater.checkUpdate({ silent: true }), 2000)
  const updateInterval = window.setInterval(() => void updater.checkUpdate({ silent: true }), 4 * 60 * 60 * 1000)
  const onOnline = () => updater.ensureCheckedSoon()
  const onVisible = () => {
    if (document.visibilityState === 'visible') updater.ensureCheckedSoon()
  }
  window.addEventListener('online', onOnline)
  document.addEventListener('visibilitychange', onVisible)
  cleanups.push(() => {
    window.clearTimeout(updateTimer)
    window.clearInterval(updateInterval)
    window.removeEventListener('online', onOnline)
    document.removeEventListener('visibilitychange', onVisible)
  })
})
onBeforeUnmount(() => cleanups.forEach((stop) => stop()))

const booting = ref(!desktopBackendInitiallyReady)
let bootstrapped = false
let bootFallbackTimer: number | undefined

async function bootstrapBackendData() {
  if (bootstrapped) return
  bootstrapped = true
  if (bootFallbackTimer) {
    window.clearInterval(bootFallbackTimer)
    bootFallbackTimer = undefined
  }
  // 服务商配置（不含明文 Key）从本地配置读回来并同步后端
  providers.load()
  // 探本机后端：界面的一切数据都来自它（连不上就显示空状态与启动命令）
  await live.connect()
  // 第一次打开（或清掉数据目录 / 切换到全新空数据目录）：先问本机服务当前数据目录是否完成过初始设置，
  // 避免 WebView2 卸载残留的 localStorage 跳过初始设置。
  if (route.path === '/' || route.path === '/courses') await maybeShowSetup()
  booting.value = false
}

function onResize() {
  assistant.syncViewport(window.innerWidth)
}

onMounted(async () => {
  // 主题 / 密度 / 跟随系统 的初始化与应用都在 store 里，第一时间生效避免闪屏
  ui.init()
  assistant.syncViewport(window.innerWidth)
  window.addEventListener('keydown', onKey)
  window.addEventListener('resize', onResize)

  if (!booting.value) {
    void bootstrapBackendData()
    return
  }

  // 桌面冷启动并行模式：先显示柔和过渡屏，后端就绪事件一到立即无缝拉数进入工作台
  live.status = 'connecting'
  const stopBoot = await onBackendBoot({
    ready: () => void bootstrapBackendData(),
    failed: () => void bootstrapBackendData(),
  })
  cleanups.push(stopBoot)

  // 主动查一次状态，避免在窗口挂载前已发出的 backend-ready 事件被错过
  const current = await getBackendStatus()
  if (current === 'ready' || current === 'failed') {
    void bootstrapBackendData()
    return
  }

  // 兜底巡检：极少数情况下若事件未送达，定时复查壳状态确保绝不卡在启动屏
  bootFallbackTimer = window.setInterval(async () => {
    const st = await getBackendStatus()
    if (st === 'ready' || st === 'failed') {
      void bootstrapBackendData()
    }
  }, 1500)
  cleanups.push(() => {
    if (bootFallbackTimer) {
      window.clearInterval(bootFallbackTimer)
      bootFallbackTimer = undefined
    }
  })
})

/**
 * 以当前数据目录（agent.db）里的状态为准判断是否进入初始设置：
 * - 已经有服务商配了 Key，或当前数据目录明确记过 setupDone：跳过向导；
 * - 当前数据目录既没有 Key 也没有 setupDone：即使 WebView2 缓存里留着旧的 localStorage 标记，也重进向导；
 * - 连不上本机服务（或旧版后端无 setupDone 字段）时回退到本地 localStorage 标记。
 */
async function maybeShowSetup() {
  try {
    const saved = await api.providers()
    if (saved.setupDone || saved.providers.some((p) => p.hasKey)) {
      markSetupSeen()
      return
    }
    if (typeof saved.setupDone === 'boolean') {
      clearSetupSeen()
      if (route.path === '/' || route.path === '/courses') void router.replace('/setup')
      return
    }
  } catch {
    /* 本机服务还没起来：回退到本地标记 */
  }
  if (setupSeen()) return
  if (route.path === '/' || route.path === '/courses') void router.replace('/setup')
}

onBeforeUnmount(() => {
  window.removeEventListener('keydown', onKey)
  window.removeEventListener('resize', onResize)
})
</script>

<template>
  <div class="app-shell">
    <TitleBar />
    <UpdateBanner />
    <div class="app-main">
      <IconRail v-if="ui.showRail" />
      <!-- 顶部标签栏 2026-11-17 删了：一级页面只剩课程、任务、设置，都在左侧导航里；
           讲义编辑器从课程页打开，页头有「返回课件」 -->
      <div class="workspace">
        <StartupSplash v-if="booting" />
        <router-view v-else />
      </div>
    </div>
    <CommandPalette v-model:open="ui.searchOpen" />
    <UpdateDialog />
    <!-- 桌面壳：拖着课件悬在窗口上时的提示 -->
    <div v-if="dropHover" class="drop-overlay">
      <div class="drop-card">松开即可导入课件（.ppt / .pptx / .pdf、幻灯片图片，或压缩包）</div>
    </div>
  </div>
</template>

<style scoped>
/* 通知是挂在 body 上的，scoped 样式够不着，用 :global */
:global(.export-note .export-path) {
  margin-bottom: 4px;
  font-size: 12px;
  color: var(--text-2);
  word-break: break-all;
}

.drop-overlay {
  position: fixed;
  inset: 0;
  z-index: 3000;
  display: grid;
  place-items: center;
  background: rgba(37, 99, 235, 0.12);
  border: 2px dashed var(--accent);
  pointer-events: none;
}

.drop-card {
  padding: 14px 20px;
  border-radius: 10px;
  background: var(--bg-surface);
  color: var(--text-1);
  font-size: var(--fs-md);
  box-shadow: var(--shadow-2);
}
</style>
