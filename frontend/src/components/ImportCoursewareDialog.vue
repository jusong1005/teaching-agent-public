<script setup lang="ts">
/** 导入本地课件：选一个 .ppt / .pptx 或课件压缩包，放进哪门课程 → 传到本机服务 → 直接用它起一个任务。
 *
 *  为什么是"上传"：界面在浏览器里，`<input type=file>` **拿不到完整路径**；
 *  而服务就在本机，把文件收下来最省事——老师不用去找路径、也不用先手动拷到 data/。
 *  收下来的文件落在 `data/imported/`（同名不覆盖），随后用绝对路径起任务。
 *
 *  压缩包（.zip / .7z / .rar / .tar.gz）是"一章一个 ppt"的整包课件：服务端导入时就拆开，
 *  只取里面的 PPT，每章一份独立课件；包里的其他文件不要。
 *  课程：默认放进当前课程；压缩包默认按包名新建一门课程（老师打一个包通常就是一门课）。
 *  这里列出拆出来的章，选一章可以马上生成，其余的之后在左栏里点。
 */
import { computed, onBeforeUnmount, ref, watch } from 'vue'

/** 能导入的文件：PPT / PDF 课件、幻灯片图片（多选），或装着课件/图片的压缩包 */
const ACCEPT = '.ppt,.pptx,.pdf,.png,.jpg,.jpeg,.webp,.bmp,.zip,.7z,.rar,.tar,.gz,.tgz,.bz2,.tbz2,.xz,.txz'
const ACCEPT_RE = /\.(pptx?|pdf|zip|7z|rar|tar|tar\.gz|tgz|tar\.bz2|tbz2|tar\.xz|txz)$/i
const IMAGE_RE = /\.(png|jpe?g|webp|bmp)$/i
import { ElMessage } from 'element-plus'

import AppIcon from '@/components/AppIcon.vue'
import { ApiError, api, type ImportResult, type SectionLevel } from '@/api/client'
import { isDesktop, onFilesDropped } from '@/lib/desktop'
import { chapterNumberOf, sectionLevelLabel } from '@/lib/format'
import { dedupBatchPdfs } from '@/lib/importDedup'
import { ensureRenderer } from '@/lib/renderer'
import { useLiveStore } from '@/stores/live'
import { useProviderStore } from '@/stores/providers'

const props = defineProps<{
  modelValue: boolean
  /** 默认放进哪门课程（空 = 未归类） */
  course?: string
}>()
const emit = defineEmits<{ 'update:modelValue': [boolean]; imported: [ImportResult] }>()

const live = useLiveStore()
const providers = useProviderStore()

const fileInput = ref<HTMLInputElement | null>(null)
const pickedFiles = ref<File[]>([])
const picked = computed(() => pickedFiles.value[0] ?? null)
const pickedImages = ref<File[]>([])
const imageChapterName = ref('')
const dragOver = ref(false)
const result = ref<ImportResult | null>(null)
const uploading = ref(false)
const starting = ref('')
const error = ref('')
const hasPicked = computed(() => pickedFiles.value.length > 0 || pickedImages.value.length > 0)

/** 时长与语速：导入后直接生成时要用的口径（默认按知识点划分短视频：单知识点 1~3 分钟，不限整章时长；
 *  改成按节 / 按小节分段才有整章目标时长，默认 45 分钟） */
const targetMinutes = ref(45)
const sectionLevel = ref<SectionLevel>(4)
const minKpMinutes = ref(1)
const sectionMinutes = ref(3)
const paramsOpen = ref(false)

watch(minKpMinutes, (minVal) => {
  if (sectionLevel.value === 4 && minVal > sectionMinutes.value) {
    sectionMinutes.value = minVal
  }
})
watch(sectionMinutes, (maxVal) => {
  if (sectionLevel.value === 4 && maxVal < minKpMinutes.value) {
    minKpMinutes.value = maxVal
  }
})
/** 批量导入时「全部已导入课件」的选项值 */
const ALL_IMPORTED = '__all__'
/** 课件包拆出来的哪一章（存的是那一章的完整路径，或 ALL_IMPORTED 表示本次导入的全部课件） */
const chapterPath = ref('')

const zipFiles = computed(() => result.value?.files ?? [])
const isBatchSelection = computed(() => zipFiles.value.length > 1 && chapterPath.value === ALL_IMPORTED)

function chapterIdOf(item: ImportResult): string {
  return item.chapterId || fileBaseName(item.path || item.name).replace(/\.(pptx?|pdf|zip)$/i, '')
}

/** 分段下拉里示例编号用的章号：课件包看下面选中的那一章（全选时取第一章），单个课件看文件名 */
const exampleChapter = computed(() =>
  chapterNumberOf(
    (isBatchSelection.value
      ? zipFiles.value[0]?.name
      : zipFiles.value.find((f) => f.path === chapterPath.value)?.name) ??
      result.value?.name ??
      picked.value?.name,
  ),
)

/** 放进哪门课程：已有课程的 id / NEW_COURSE / NO_COURSE（未归类）。不用空串：下拉框会把它当成没选 */
const NEW_COURSE = '__new'
const NO_COURSE = '__none'
const dest = ref(NO_COURSE)
const newCourse = ref('')
/** 同一弹窗内新建课程部分上传成功后记住该课程 ID，失败重试时续传到同一门课而非新建同名重课 */
const createdCourseId = ref('')
const destOptions = computed(() => [
  ...live.catalog.courses.map((c) => ({ value: c.id, label: c.name })),
  { value: NEW_COURSE, label: '新建课程' },
  { value: NO_COURSE, label: '未归类' },
])
const ARCHIVE_RE = /\.(zip|7z|rar|tar|tar\.gz|tgz|tar\.bz2|tbz2|tar\.xz|txz)$/i
const sizeText = computed(() => {
  const bytes = pickedImages.value.length
    ? pickedImages.value.reduce((sum, f) => sum + f.size, 0)
    : pickedFiles.value.reduce((sum, f) => sum + f.size, 0)
  if (!bytes) return ''
  const mb = bytes / 1024 / 1024
  return mb >= 1 ? `${mb.toFixed(1)} MB` : `${Math.max(1, Math.round(bytes / 1024))} KB`
})

const pickedTitle = computed(() => {
  if (pickedImages.value.length) return `已选 ${pickedImages.value.length} 张幻灯片图片`
  if (pickedFiles.value.length > 1) return `已选 ${pickedFiles.value.length} 份课件（${pickedFiles.value[0].name} 等）`
  return picked.value?.name ?? ''
})

/** 这次导入里已经起了生成任务或已排进后台渲染的课件 */
const startedPaths = new Set<string>()
const queuedPaths = new Set<string>()

/** 当前选中的导入课件对应的章节 ID（去掉扩展名；全选时取第一章做参考） */
const currentChapterId = computed(() => {
  if (isBatchSelection.value) {
    const first = zipFiles.value[0]
    return first ? chapterIdOf(first) : ''
  }
  const pickedItem = zipFiles.value.find((f) => f.path === chapterPath.value)
  if (pickedItem) return chapterIdOf(pickedItem)
  if (result.value?.chapterId) return result.value.chapterId
  const path = chapterPath.value || result.value?.path || ''
  return (path.split(/[\\/]/).pop() ?? '').replace(/\.(pptx?|pdf|zip)$/i, '')
})

/** 当前导入课件的后台自动转图状态 */
const renderStatus = computed<'rendering' | 'ready' | 'idle'>(() => {
  const data = result.value
  if (!data) return 'idle'
  if (isBatchSelection.value) {
    const ids = zipFiles.value.map(chapterIdOf).filter(Boolean)
    if (ids.some((id) => live.isRenderPending(id))) return 'rendering'
    if (
      ids.length &&
      ids.every((id) =>
        live.jobs.some((j) => j.courseId === id && j.kind === 'render' && j.status === 'done') ||
        (live.detail?.id === id && live.detail.pageRows.some((r) => r.hasImage)),
      )
    ) {
      return 'ready'
    }
    return 'idle'
  }
  const cid = currentChapterId.value
  if (cid && live.isRenderPending(cid)) return 'rendering'
  if (cid && live.detail?.id === cid && live.detail.pageRows.some((r) => r.hasImage)) return 'ready'
  // 刚导完但还没查到 detail（例如 PDF 图片包已自带画面）：若没有在转图队列中，多半已就绪
  const finishedRender = live.jobs.some((j) => j.courseId === cid && j.kind === 'render' && j.status === 'done')
  if (finishedRender || (pickedImages.value.length > 0 && data.name.toLowerCase().endsWith('.pdf'))) return 'ready'
  return 'idle'
})

/** 兜底：若还有未排渲染也未起生成任务的课件，补排一次 */
function renderRest() {
  const data = result.value
  if (!data) return
  const paths = (data.files ?? [data]).map((f) => f.path).filter((p) => !startedPaths.has(p) && !queuedPaths.has(p))
  if (paths.length) {
    for (const p of paths) queuedPaths.add(p)
    void live.renderImported(paths)
  }
}

let stopDesktopDrop: (() => void) | null = null
let desktopDropGen = 0

function releaseDesktopDrop() {
  desktopDropGen += 1
  if (stopDesktopDrop) {
    stopDesktopDrop()
    stopDesktopDrop = null
  }
  dragOver.value = false
}

async function attachDesktopDrop() {
  if (!isDesktop) return
  releaseDesktopDrop()
  const gen = desktopDropGen
  const stop = await onFilesDropped({
    hover: (over) => {
      if (!uploading.value && !result.value) dragOver.value = over
    },
    drop: (paths) => {
      void handleDesktopDrop(paths)
    },
  })
  if (gen !== desktopDropGen) {
    stop()
    return
  }
  stopDesktopDrop = stop
}

function compareChapterName(a: string, b: string): number {
  const na = chapterNumberOf(a)
  const nb = chapterNumberOf(b)
  if (na !== null && nb !== null && na !== nb) return na - nb
  if (na !== null && nb === null) return -1
  if (na === null && nb !== null) return 1
  return a.localeCompare(b, 'zh-CN', { numeric: true })
}

function fileBaseName(pathOrName: string): string {
  return pathOrName.split(/[\\/]/).pop() || pathOrName
}

async function handleDesktopDrop(paths: string[]) {
  dragOver.value = false
  if (uploading.value || result.value || !paths.length) return
  const rawFiles = paths.filter((p) => ACCEPT_RE.test(p)).sort((a, b) => compareChapterName(fileBaseName(a), fileBaseName(b)))
  const images = paths.filter((p) => IMAGE_RE.test(p)).sort((a, b) => compareChapterName(fileBaseName(a), fileBaseName(b)))
  if (!rawFiles.length && !images.length) {
    error.value = '仅支持 .ppt、.pptx、.pdf、幻灯片图片（.png / .jpg / .webp），或课件压缩包'
    return
  }
  if (rawFiles.length && images.length) {
    error.value = '请只拖入幻灯片图片，或只拖入单个 PPT / PDF / 压缩包，不要混合拖入'
    return
  }
  const { kept: files, skippedPdfs: batchSkippedPdfs } = dedupBatchPdfs(rawFiles, fileBaseName)
  const firstPath = files[0] ?? images[0]
  const firstName = firstPath.split(/[\\/]/).pop() || ''
  if (files.length && ARCHIVE_RE.test(firstName) && !props.course && dest.value === NO_COURSE) {
    dest.value = NEW_COURSE
    newCourse.value = firstName.replace(ARCHIVE_RE, '').slice(0, 60)
  }
  if (dest.value === NEW_COURSE && !newCourse.value.trim()) {
    error.value = '请先输入新课程名，再拖入课件'
    return
  }
  const to =
    dest.value === NEW_COURSE
      ? createdCourseId.value
        ? { courseId: createdCourseId.value }
        : { newCourse: newCourse.value.trim() }
      : dest.value !== NO_COURSE
        ? { courseId: dest.value }
        : {}
  uploading.value = true
  error.value = ''
  try {
    let data: ImportResult
    let skippedPdfs = batchSkippedPdfs
    if (images.length) {
      data = await api.importLocalImages(images, imageChapterName.value.trim(), to)
    } else if (files.length === 1) {
      data = await api.importLocal(files[0], to)
      skippedPdfs += data.skippedDuplicatePdfs ?? 0
    } else {
      let curTo = to
      const items: ImportResult[] = []
      let first: ImportResult | null = null
      for (const f of files) {
        const one = await api.importLocal(f, curTo)
        if (!first) first = one
        skippedPdfs += one.skippedDuplicatePdfs ?? 0
        if (one.catalogCourse?.id) {
          createdCourseId.value = one.catalogCourse.id
          curTo = { courseId: one.catalogCourse.id }
        }
        items.push(...(one.files ?? [one]))
      }
      const totalBytes = items.reduce((sum, item) => sum + (item.sizeBytes || 0), 0)
      data = {
        ...first!,
        name: `${items.length} 份课件`,
        sizeBytes: totalBytes,
        sizeMb: Math.round((totalBytes / 1024 / 1024) * 1000) / 1000,
        files: items,
      }
    }
    if (skippedPdfs > 0) data = { ...data, skippedDuplicatePdfs: skippedPdfs }
    result.value = data
    chapterPath.value = data.files && data.files.length > 1 ? ALL_IMPORTED : (data.files?.[0]?.path ?? data.path)
    const allPaths = (data.files ?? [data]).map((f) => f.path).filter(Boolean)
    for (const p of allPaths) queuedPaths.add(p)
    void live.renderImported(allPaths)
    const skipSuffix = skippedPdfs > 0 ? `（已自动跳过 ${skippedPdfs} 份同名 PDF）` : ''
    ElMessage.success((data.files ? `已导入 ${data.files.length} 份课件` : `已导入 ${data.name}`) + skipSuffix)
    emit('imported', data)
  } catch (err) {
    error.value = err instanceof ApiError ? err.message : String(err)
  } finally {
    uploading.value = false
  }
}

watch(
  () => props.modelValue,
  (open) => {
    if (!open) {
      releaseDesktopDrop()
      renderRest()
    }
    if (open) {
      startedPaths.clear()
      queuedPaths.clear()
      pickedFiles.value = []
      pickedImages.value = []
      imageChapterName.value = ''
      dragOver.value = false
      result.value = null
      error.value = ''
      dest.value = props.course && live.catalog.courses.some((c) => c.id === props.course) ? props.course : NO_COURSE
      newCourse.value = ''
      createdCourseId.value = ''
      void attachDesktopDrop()
    }
  },
  { immediate: true },
)

onBeforeUnmount(() => {
  releaseDesktopDrop()
})

function choose() {
  fileInput.value?.click()
}

function applyFiles(list: FileList | File[] | null | undefined) {
  const files = list ? Array.from(list) : []
  pickedFiles.value = []
  pickedImages.value = []
  imageChapterName.value = ''
  result.value = null
  error.value = ''
  if (!files.length) return

  const imgs = files.filter((f) => IMAGE_RE.test(f.name)).sort((a, b) => compareChapterName(a.name, b.name))
  if (imgs.length > 0 && imgs.length === files.length) {
    pickedImages.value = imgs
    const firstStem = imgs[0].name.replace(IMAGE_RE, '')
    const guessed = firstStem.replace(/[-_\s]*\d+$/, '').trim()
    imageChapterName.value = (guessed || firstStem || '图片课件').slice(0, 60)
    return
  }
  if (imgs.length > 0 && imgs.length !== files.length) {
    error.value = '请只选择幻灯片图片，或只选择 PPT / PDF / 压缩包，不要混合选择'
    return
  }

  const invalid = files.find((f) => !ACCEPT_RE.test(f.name))
  if (invalid) {
    error.value = '仅支持 .ppt、.pptx、.pdf、幻灯片图片（.png / .jpg / .webp），或课件压缩包'
    return
  }
  pickedFiles.value = [...files].sort((a, b) => compareChapterName(a.name, b.name))
  // 单个压缩包：没指定课程时按包名新建一门
  if (files.length === 1 && ARCHIVE_RE.test(files[0].name) && !props.course) {
    dest.value = NEW_COURSE
    newCourse.value = files[0].name.replace(ARCHIVE_RE, '').slice(0, 60)
  }
}

function onPicked(event: Event) {
  const input = event.target as HTMLInputElement
  applyFiles(input.files)
  input.value = ''
}

function onDrop(event: DragEvent) {
  dragOver.value = false
  applyFiles(event.dataTransfer?.files)
  if (!error.value && pickedFiles.value.length && !pickedImages.value.length && (dest.value !== NEW_COURSE || newCourse.value.trim())) {
    void upload()
  }
}

async function upload() {
  if (!hasPicked.value) return
  if (dest.value === NEW_COURSE && !newCourse.value.trim()) {
    error.value = '请输入课程名'
    return
  }
  if (pickedImages.value.length && !imageChapterName.value.trim()) {
    error.value = '请输入课件名称'
    return
  }
  uploading.value = true
  error.value = ''
  try {
    const to =
      dest.value === NEW_COURSE
        ? createdCourseId.value
          ? { courseId: createdCourseId.value }
          : { newCourse: newCourse.value.trim() }
        : dest.value !== NO_COURSE
          ? { courseId: dest.value }
          : {}
    let data: ImportResult
    let skippedPdfs = 0
    if (pickedImages.value.length) {
      data = await api.importImages(pickedImages.value, imageChapterName.value.trim(), to)
    } else {
      const { kept: filesToUpload, skippedPdfs: batchSkipped } = dedupBatchPdfs(pickedFiles.value, (f) => f.name)
      skippedPdfs += batchSkipped
      if (filesToUpload.length === 1) {
        data = await api.importCourseware(filesToUpload[0], to)
        skippedPdfs += data.skippedDuplicatePdfs ?? 0
      } else {
        let curTo = to
        const items: ImportResult[] = []
        let first: ImportResult | null = null
        for (const f of filesToUpload) {
          const one = await api.importCourseware(f, curTo)
          if (!first) first = one
          skippedPdfs += one.skippedDuplicatePdfs ?? 0
          if (one.catalogCourse?.id) {
            createdCourseId.value = one.catalogCourse.id
            curTo = { courseId: one.catalogCourse.id }
          }
          items.push(...(one.files ?? [one]))
        }
        const totalBytes = items.reduce((sum, item) => sum + (item.sizeBytes || 0), 0)
        data = {
          ...first!,
          name: `${items.length} 份课件`,
          sizeBytes: totalBytes,
          sizeMb: Math.round((totalBytes / 1024 / 1024) * 1000) / 1000,
          files: items,
        }
      }
    }
    if (skippedPdfs > 0) data = { ...data, skippedDuplicatePdfs: skippedPdfs }
    result.value = data
    chapterPath.value = data.files && data.files.length > 1 ? ALL_IMPORTED : (data.files?.[0]?.path ?? data.path)
    // 导入成功立刻排队后台渲染画面，不等待关闭弹窗，让老师无需生成讲义也能直接看到 PPT 画面
    const allPaths = (data.files ?? [data]).map((f) => f.path).filter(Boolean)
    for (const p of allPaths) queuedPaths.add(p)
    void live.renderImported(allPaths)
    const skipSuffix = skippedPdfs > 0 ? `（已自动跳过 ${skippedPdfs} 份同名 PDF）` : ''
    ElMessage.success((data.files ? `已导入 ${data.files.length} 份课件` : `已导入 ${data.name}`) + skipSuffix)
    emit('imported', data)
  } catch (err) {
    error.value = err instanceof ApiError ? err.message : String(err)
  } finally {
    uploading.value = false
  }
}

/** 只导入不生成：关闭后直接在课件页翻看 PPT */
function close() {
  emit('update:modelValue', false)
}

/** 导入完直接起任务：单份走单章任务；导入多份且保持默认「全部」时，走课程级批量接口依次生成全部章节 */
async function start(kind: 'notes' | 'full') {
  const data = result.value
  if (!data) return
  if (kind === 'full' && providers.ttsProblem) {
    error.value = `${providers.ttsProblem}，请先在「设置 → 模型服务」中配置语音合成`
    return
  }

  const commonParams = {
    kind,
    chapterMinutes: sectionLevel.value !== 4 ? Number(targetMinutes.value) : undefined,
    sectionLevel: sectionLevel.value,
    sectionMinutes: Number(sectionMinutes.value),
    minKpMinutes: kind === 'full' && sectionLevel.value === 4 ? Number(minKpMinutes.value) : undefined,
    qualityCheck: false,
    voice: kind === 'full' ? providers.defaultVoice : undefined,
    noChapterVideo: kind === 'full' ? true : undefined,
  }

  if (isBatchSelection.value) {
    // 混合导入 PPT 与 PDF 时，优先挑一份 PPT 校验渲染引擎，避免首份是 PDF 跳过 Office/LibreOffice 检查
    const probePath =
      zipFiles.value.find((f) => /\.pptx?$/i.test(f.path || f.name))?.path ?? zipFiles.value[0]?.path ?? ''
    if (probePath && !(await ensureRenderer(kind, probePath))) return
    const chapterIds = zipFiles.value.map(chapterIdOf).filter(Boolean)
    if (!chapterIds.length) {
      error.value = '没有可生成的章节'
      return
    }
    starting.value = kind
    try {
      const batch = await live.startBatchJob(data.catalogCourse?.id ?? '', {
        ...commonParams,
        chapterIds,
      })
      if (!batch) {
        error.value = live.error || '批量任务启动失败'
        return
      }
      for (const f of zipFiles.value) {
        if (f.path) startedPaths.add(f.path)
      }
      ElMessage.success(`已开始批量生成：共 ${batch.total} 章`)
      close()
    } finally {
      starting.value = ''
    }
    return
  }

  const pickedItem = data.files?.find((f) => f.path === chapterPath.value)
  const pptPath = pickedItem?.path ?? (data.files ? chapterPath.value : data.path)
  if (!(await ensureRenderer(kind, pptPath))) return
  starting.value = kind
  try {
    const job = await live.startJob({
      ...commonParams,
      ppt: pptPath,
      courseId: pickedItem ? chapterIdOf(pickedItem) : data.chapterId || undefined,
    })
    if (!job) {
      error.value = live.error || '任务启动失败'
      return
    }
    startedPaths.add(pptPath)
    ElMessage.success(`已开始：${job.title}`)
    close()
  } finally {
    starting.value = ''
  }
}
</script>

<template>
  <el-dialog
    :model-value="modelValue"
    title="导入课件"
    width="min(580px, 92vw)"
    class="import-dialog"
    :close-on-click-modal="!uploading && !starting"
    :close-on-press-escape="!uploading && !starting"
    @update:model-value="emit('update:modelValue', $event)"
  >
    <div class="body stack">
      <!-- ① 选文件 -->
      <div
        class="pick"
        :class="{ on: hasPicked && !error, over: dragOver, errbox: !!error }"
        @dragover.prevent="dragOver = true"
        @dragleave.prevent="dragOver = false"
        @drop.prevent="onDrop"
      >
        <input
          ref="fileInput"
          class="hidden"
          type="file"
          multiple
          :accept="ACCEPT"
          @change="onPicked"
        />
        <button type="button" class="pick-btn" @click="choose">
          <span class="pick-ico">
            <AppIcon :name="hasPicked && !error ? (pickedImages.length ? 'image' : 'presentation') : 'upload'" :size="20" />
          </span>
          <span class="pick-main">
            <span class="pt" :title="pickedTitle || undefined">
              {{ pickedTitle || '点击选择或拖拽课件文件到此处' }}
            </span>
            <span class="ps-sub">
              {{
                pickedImages.length
                  ? '将按文件名自然顺序合成为课件（点击可重选）'
                  : picked
                    ? '点击可更换其他课件、图片或压缩包'
                    : '支持 .ppt / .pptx / .pdf / 压缩包，或直接多选幻灯片图片'
              }}
            </span>
          </span>
          <span v-if="sizeText" class="ps mono num">{{ sizeText }}</span>
        </button>
        <p v-if="error" class="err">
          <AppIcon name="circle-alert" :size="14" />
          <span>{{ error }}</span>
        </p>
      </div>

      <div v-if="!result && pickedImages.length" class="dest">
        <span class="dest-lbl">
          <AppIcon name="presentation" :size="15" class="dest-ico" />
          <span>课件名称</span>
        </span>
        <el-input
          v-model="imageChapterName"
          size="small"
          placeholder="输入章节或课件名称（如：第1章 雷锋精神）"
          maxlength="60"
          style="flex: 1; min-width: 0"
        />
      </div>

      <div v-if="!result" class="dest">
        <span class="dest-lbl">
          <AppIcon name="folder" :size="15" class="dest-ico" />
          <span>所属课程</span>
        </span>
        <el-select v-model="dest" size="small" style="width: 196px">
          <el-option v-for="o in destOptions" :key="o.value" :label="o.label" :value="o.value" />
        </el-select>
        <el-input
          v-if="dest === NEW_COURSE"
          v-model="newCourse"
          size="small"
          placeholder="输入新课程名称"
          maxlength="60"
          style="flex: 1; min-width: 0"
        />
      </div>

      <!-- ② 上传结果 -->
      <div v-if="result" class="done">
        <div class="done-banner">
          <span class="done-ico"><AppIcon name="circle-check" :size="16" /></span>
          <span class="done-text" :title="result.name">
            已导入 <b>{{ result.name }}</b>
          </span>
          <span class="done-size mono num">
            {{ result.sizeMb >= 1 ? `${result.sizeMb.toFixed(1)} MB` : `${Math.round(result.sizeBytes / 1024)} KB` }}
          </span>
        </div>

        <p v-if="renderStatus === 'rendering'" class="render-hint render-hint--busy">
          <AppIcon name="presentation" :size="14" />
          <span>正在后台自动转换课件画面（PPT → PDF → 图片，免费且不调用模型），点击「直接查看课件」即可浏览</span>
        </p>
        <p v-else-if="renderStatus === 'ready'" class="render-hint render-hint--ok">
          <AppIcon name="circle-check" :size="14" />
          <span>课件画面已就绪，点击「直接查看课件」即可浏览，无需先生成讲稿</span>
        </p>

        <div v-if="zipFiles.length" class="chapters">
          <p class="cl">
            已导入 {{ zipFiles.length }} 份独立课件<template v-if="result.catalogCourse">，归入课程「{{ result.catalogCourse.name }}」</template>
          </p>
          <el-select v-model="chapterPath" size="small" style="width: 100%">
            <el-option
              v-if="zipFiles.length > 1"
              :value="ALL_IMPORTED"
              :label="`全部 ${zipFiles.length} 份课件（依次批量生成）`"
            />
            <el-option v-for="f in zipFiles" :key="f.path" :label="f.name" :value="f.path" />
          </el-select>
        </div>

        <div class="gen-tray">
          <div class="gen-head">
            <AppIcon name="sliders" :size="13" class="gen-ico" />
            <span class="num">
              默认参数：{{ sectionLevel === 4 ? `按知识点 · ${minKpMinutes}~${sectionMinutes} 分钟` : `目标 ${targetMinutes} 分钟 · 单节上限 ${sectionMinutes} 分钟` }}
            </span>
            <button type="button" class="gen-param-toggle" @click="paramsOpen = !paramsOpen">
              {{ paramsOpen ? '收起' : '调整参数' }}
              <AppIcon :name="paramsOpen ? 'chevron-up' : 'chevron-down'" :size="12" />
            </button>
          </div>
          <div v-if="paramsOpen" class="gen">
            <span v-if="sectionLevel !== 4" class="gen-pair">
              <span class="lbl">目标时长</span>
              <el-input-number v-model="targetMinutes" :value-on-clear="45" :min="1" :max="600" size="small" controls-position="right" style="width: 90px" />
              <span class="unit">分钟</span>
            </span>
            <span class="gen-pair">
              <span class="lbl">分段</span>
              <el-select v-model="sectionLevel" size="small" style="width: 122px">
                <el-option :value="2" :label="sectionLevelLabel(2, exampleChapter)" />
                <el-option :value="3" :label="sectionLevelLabel(3, exampleChapter)" />
                <el-option :value="4" label="按知识点" />
              </el-select>
            </span>
            <span v-if="sectionLevel === 4" class="gen-pair" title="短于此时长的知识点自动并入同节相邻知识点；设为 0 表示不合并">
              <span class="lbl">单知识点下限</span>
              <el-input-number v-model="minKpMinutes" :value-on-clear="1" :min="0" :max="30" :step="0.5" size="small" controls-position="right" style="width: 84px" />
              <span class="unit">分钟</span>
            </span>
            <span class="gen-pair">
              <span class="lbl">{{ sectionLevel === 4 ? '单知识点上限' : '单节上限' }}</span>
              <el-input-number v-model="sectionMinutes" :value-on-clear="3" :min="0.5" :max="120" :step="0.5" size="small" controls-position="right" style="width: 84px" />
              <span class="unit">分钟</span>
            </span>
          </div>
        </div>
      </div>
    </div>

    <template #footer>
      <div class="imp-footer">
        <el-button size="small" @click="close">
          <AppIcon v-if="result" name="presentation" :size="13" />
          {{ result ? '直接查看课件' : '取消' }}
        </el-button>
        <el-button v-if="!result" size="small" type="primary" :loading="uploading" :disabled="!hasPicked || !!error" @click="upload">
          {{ uploading ? '上传中' : '导入' }}
        </el-button>
        <template v-else>
          <el-button size="small" type="primary" plain :loading="starting === 'notes'" :disabled="Boolean(starting)" @click="start('notes')">
            <AppIcon name="wand" :size="13" />
            {{ isBatchSelection ? `生成全部 ${zipFiles.length} 章讲稿` : '生成讲稿' }}<em class="paid">计费</em>
          </el-button>
          <el-button size="small" type="primary" :loading="starting === 'full'" :disabled="Boolean(starting)" @click="start('full')">
            <AppIcon name="film" :size="13" />
            {{ isBatchSelection ? `一键生成全部 ${zipFiles.length} 章` : '一键生成到视频' }}<em class="paid">计费</em>
          </el-button>
        </template>
      </div>
    </template>
  </el-dialog>
</template>

<style scoped>
.body {
  display: flex;
  flex-direction: column;
}

.gen-param-toggle {
  margin-left: auto;
  display: inline-flex;
  align-items: center;
  gap: 3px;
  border: 0;
  background: transparent;
  color: var(--accent);
  font-size: 12px;
  cursor: pointer;
  padding: 0;
}

.pick {
  border: 1.5px dashed var(--border-strong);
  border-radius: var(--r-card);
  padding: 14px 16px;
  background: var(--bg-elevated);
  transition: border-color var(--dur-fast), background-color var(--dur-fast), box-shadow var(--dur-fast);
}

.pick:hover,
.pick.over {
  border-color: var(--accent);
  background: var(--accent-weak);
}

.pick.over {
  box-shadow: 0 0 0 3px var(--focus-ring);
}

.pick.on {
  border-style: solid;
  border-color: var(--accent);
  background: var(--accent-weak);
}

.pick.errbox {
  border-style: solid;
  border-color: var(--danger);
  background: var(--danger-weak);
}

.hidden {
  display: none;
}

.pick-btn {
  display: flex;
  align-items: center;
  gap: 12px;
  width: 100%;
  padding: 2px;
  border: 0;
  background: transparent;
  cursor: pointer;
  color: var(--text-1);
  text-align: left;
}

.pick-ico {
  width: 44px;
  height: 44px;
  flex: 0 0 auto;
  display: grid;
  place-items: center;
  border: 1px solid var(--border);
  border-radius: var(--r-panel);
  background: var(--bg-surface);
  color: var(--accent);
  box-shadow: var(--shadow-1);
  transition: background-color var(--dur-fast), border-color var(--dur-fast), color var(--dur-fast);
}

.pick.on .pick-ico {
  border-color: var(--accent-btn-border);
  background: var(--accent-btn-bg);
  color: var(--accent-btn-text);
}

.pick-main {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 3px;
}

.pick-btn .pt {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--text-1);
  font-size: var(--fs-md);
  font-weight: 600;
}

.pick-btn .ps-sub {
  color: var(--text-2);
  font-size: var(--fs-xs);
  line-height: 1.45;
}

.pick-btn .ps {
  flex: 0 0 auto;
  padding: 3px 10px;
  border: 1px solid var(--border);
  border-radius: var(--r-pill);
  background: var(--bg-surface);
  color: var(--text-1);
  font-size: var(--fs-xs);
  font-weight: 600;
}

.err {
  display: flex;
  align-items: center;
  gap: 6px;
  margin: 10px 0 0;
  padding: 7px 10px;
  border-radius: var(--r-btn);
  background: var(--bg-surface);
  border: 1px solid color-mix(in srgb, var(--danger) 35%, var(--border));
  color: var(--danger);
  font-size: var(--fs-xs);
}

.dest {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
  padding: 11px 14px;
  border: 1px solid var(--border);
  border-radius: var(--r-panel);
  background: var(--bg-elevated);
  font-size: var(--fs-sm);
}

.dest-lbl {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  flex: 0 0 auto;
  color: var(--text-1);
  font-weight: 600;
  white-space: nowrap;
}

.dest-ico {
  color: var(--accent);
}

.done {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.done-banner {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 11px 14px;
  border: 1px solid color-mix(in srgb, var(--ok) 30%, var(--border));
  border-radius: var(--r-panel);
  background: var(--ok-weak);
  color: var(--text-1);
  font-size: var(--fs-md);
}

.done-ico {
  display: inline-flex;
  color: var(--ok);
  flex: 0 0 auto;
}

.done-text {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.done-size {
  flex: 0 0 auto;
  padding: 2px 9px;
  border: 1px solid var(--border);
  border-radius: var(--r-pill);
  background: var(--bg-surface);
  color: var(--text-1);
  font-size: var(--fs-xs);
  font-weight: 600;
}

.render-hint {
  display: flex;
  align-items: center;
  gap: 7px;
  margin: 0;
  padding: 8px 12px;
  border-radius: var(--r-btn);
  border: 1px solid var(--border);
  font-size: var(--fs-xs);
  line-height: 1.45;
}

.render-hint--busy {
  background: var(--accent-weak);
  border-color: color-mix(in srgb, var(--accent) 28%, var(--border));
  color: var(--accent);
}

.render-hint--ok {
  background: var(--ok-weak);
  border-color: color-mix(in srgb, var(--ok) 28%, var(--border));
  color: var(--ok);
}

.render-hint--warn {
  background: var(--warn-weak);
  border-color: color-mix(in srgb, var(--warn) 32%, var(--border));
  color: var(--warn);
}

.chapters {
  padding: 12px 14px;
  border: 1px solid var(--border);
  border-radius: var(--r-panel);
  background: var(--bg-elevated);
}

.chapters .cl {
  margin: 0 0 8px;
  color: var(--text-1);
  font-size: var(--fs-xs);
  font-weight: 600;
}

.gen-tray {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: 12px 14px;
  border: 1px solid var(--border);
  border-radius: var(--r-panel);
  background: var(--bg-elevated);
}

.gen-head {
  display: flex;
  align-items: center;
  gap: 6px;
  color: var(--text-1);
  font-size: var(--fs-xs);
  font-weight: 600;
}

.gen-ico {
  color: var(--accent);
}

.gen {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px 14px;
  color: var(--text-2);
  font-size: var(--fs-sm);
}

.gen-pair {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  white-space: nowrap;
}

.gen .lbl {
  color: var(--text-2);
  font-weight: 500;
}

.gen .unit {
  color: var(--text-3);
  font-size: var(--fs-xs);
}

.imp-footer {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  flex-wrap: wrap;
  gap: 8px;
}

.imp-footer :deep(.el-button + .el-button) {
  margin-left: 0;
}

.imp-footer :deep(.el-button > span) {
  display: inline-flex;
  align-items: center;
  gap: 5px;
}

.imp-footer .paid {
  margin-left: 4px;
  padding: 0 5px;
  border-radius: var(--r-xs);
  background: color-mix(in srgb, var(--accent-btn-text) 16%, transparent);
  color: var(--accent-btn-text);
  font-size: 10px;
  font-style: normal;
  line-height: 16px;
}

.imp-footer :deep(.el-button--primary.is-plain) .paid {
  background: var(--bg-subtle);
  color: var(--text-3);
}

.imp-footer :deep(.el-button--primary.is-plain:hover) .paid {
  background: var(--bg-sunken);
  color: var(--text-2);
}
</style>
