<script setup lang="ts">
/** 一章的概览：统计、生成任务、输出文件与导出、时长分配、分页明细、需关注页面、语速。
 *
 *  以前这些就是整个课程页（一门课 = 一个 PPT）。课程改成「一门课程装几章」以后，
 *  它成了课程工作台里「概览」这一栏，内容和动作都没变，只看当前选中的这一章。
 *  `?focus=generate` 照样滚到「生成」卡（任务页、右键菜单、编辑器的「前往生成」都用它）。
 */
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'

import AppIcon from '@/components/AppIcon.vue'
import StatusDot from '@/components/StatusDot.vue'
import VoiceCloneDialog from '@/components/VoiceCloneDialog.vue'
import VoicePreviewButton from '@/components/VoicePreviewButton.vue'
import { rememberPage } from '@/components/course/SlidesPane.vue'
import { ApiError, api, fileUrl, type ClonedVoice, type JobKind, type SectionLevel, type SlidePageKind } from '@/api/client'
import { formatCount, formatDuration, pageRanges, stripSectionPrefix } from '@/lib/format'
import { knowledgeLabel, matchKnowledgeVideo } from '@/lib/knowledge'
import { ensureRenderer } from '@/lib/renderer'
import { normalizeVoiceInput, pickVoice, voiceDisplayName, voiceEngine } from '@/lib/voices'
import { useLiveStore } from '@/stores/live'
import { useProviderStore } from '@/stores/providers'

const live = useLiveStore()
const providers = useProviderStore()
const router = useRouter()
const route = useRoute()

const course = computed(() => live.currentCourse)
const detail = computed(() => live.detail)

const kpVideosCount = computed(
  () => (course.value?.artifacts.knowledgeVideos ?? 0) || (detail.value?.knowledgeVideos?.length ?? 0),
)
const kpVideosMb = computed(() => {
  const fromArtifacts = course.value?.artifacts.knowledgeVideosMb
  if (typeof fromArtifacts === 'number' && fromArtifacts > 0) return fromArtifacts
  const list = detail.value?.knowledgeVideos ?? []
  return list.length ? Number(list.reduce((sum, v) => sum + (v.sizeMb || 0), 0).toFixed(1)) : 0
})

/** 本章是否已生成视频（微课或整章视频）：未生成视频时界面隐藏时长相关展示 */
const hasAnyVideo = computed(() => Boolean(course.value?.artifacts.video || kpVideosCount.value > 0))

const PAGE_KIND_OPTIONS: { value: SlidePageKind; label: string }[] = [
  { value: 'content', label: '正文页' },
  { value: 'cover', label: '封面页' },
  { value: 'toc', label: '目录/过渡页' },
  { value: 'ending', label: '小结/致谢页' },
]

const savingKindPage = ref<number | null>(null)
const previewPageIndex = ref<number | null>(null)
const previewRows = computed(() => detail.value?.pageRows ?? [])
const previewPos = computed(() =>
  previewPageIndex.value == null ? -1 : previewRows.value.findIndex((r) => r.index === previewPageIndex.value),
)
const previewRow = computed(() => (previewPos.value >= 0 ? previewRows.value[previewPos.value] : null))
const previewOpen = computed({
  get: () => previewRow.value !== null,
  set: (open: boolean) => {
    if (!open) previewPageIndex.value = null
  },
})

function openSlidePreview(pageIndex: number) {
  previewPageIndex.value = pageIndex
}

function stepSlidePreview(delta: number) {
  const rows = previewRows.value
  const pos = previewPos.value
  if (pos < 0 || !rows.length) return
  const next = pos + delta
  if (next >= 0 && next < rows.length) {
    previewPageIndex.value = rows[next].index
  }
}

function onPreviewKeydown(e: KeyboardEvent) {
  if (!previewOpen.value) return
  if (e.key === 'ArrowLeft') {
    e.preventDefault()
    stepSlidePreview(-1)
  } else if (e.key === 'ArrowRight') {
    e.preventDefault()
    stepSlidePreview(1)
  }
}

async function changePageKind(pageIndex: number, nextKind: SlidePageKind) {
  const cid = course.value?.id
  if (!cid) return
  savingKindPage.value = pageIndex
  try {
    const res = await api.setPageKind(cid, pageIndex, nextKind)
    await live.reloadDetail()
    ElMessage.success(`第 ${pageIndex} 页已设为「${res.pageKindLabel}」`)
  } catch (err) {
    ElMessage.error(err instanceof ApiError ? err.message : '修改页面分类失败')
  } finally {
    savingKindPage.value = null
  }
}

/** 产物清单 + 每一项的导出 / 下载入口（壳里落到「导出位置」，浏览器里按浏览器的下载设置） */
const artifacts = computed(() => {
  const c = course.value
  const a = c?.artifacts
  if (!c || !a) return []
  const kpCount = kpVideosCount.value
  const kpMb = kpVideosMb.value
  const hasAnyVideo = Boolean(a.video || kpCount > 0)
  const videoParts: string[] = []
  if (kpCount > 0) videoParts.push(`微课 ${kpCount} 段${kpMb ? ` · ${kpMb} MB` : ''}`)
  if (a.video) videoParts.push(`整章 ${a.videoMb} MB`)
  return [
    { name: '讲稿', ok: a.speech, detail: `${a.speechDir} 页`, exportKind: a.speechDir ? ('script' as const) : null },
    {
      name: '视频',
      ok: hasAnyVideo,
      detail: videoParts.length ? videoParts.join(' / ') : '未生成',
      downloads: [
        ...(kpCount > 0
          ? [
              {
                label: kpMb ? `打包下载微课 (.zip · ${kpMb} MB)` : '打包下载微课 (.zip)',
                href: api.knowledgeVideosZipUrl(c.id),
                title: `一键打包下载全部 ${kpCount} 段知识点微课视频（.zip${kpMb ? `，共 ${kpMb} MB` : ''}）`,
                primary: true,
              },
            ]
          : []),
        ...(a.video
          ? [
              {
                label: '整章视频',
                href: api.downloadUrl(c.id, 'video'),
                title: `下载整章单文件视频 video.mp4（${a.videoMb} MB）`,
              },
            ]
          : []),
      ],
    },
  ] as {
    name: string
    ok: boolean
    detail: string
    exportKind?: 'notes' | 'script' | null
    downloads?: { label: string; href: string; title?: string; primary?: boolean }[]
  }[]
})

/** 按知识点汇总页码、时长与微课视频下载入口 */
interface KnowledgeOverviewRow {
  key: string
  section: string
  title: string
  pages: number[]
  startPage: number
  seconds: number
  chars: number
  sizeMb: number
  videoUrl: string
  mergedPoints?: string[]
  videoSeconds?: number
}

const detailLoading = computed(
  () => live.detailLoading || (Boolean(course.value) && detail.value?.id !== course.value?.id),
)

const totalKnowledgePoints = computed(() => {
  const k = detail.value?.knowledge
  if (!k) return 0
  return k.sections.reduce((sum, s) => sum + s.points.length, 0)
})

const knowledgeOverviewRows = computed<KnowledgeOverviewRow[]>(() => {
  const d = detail.value
  if (!d) return []
  const pageMap = new Map((d.pageRows ?? []).map((r) => [r.index, r]))
  const videos = d.knowledgeVideos ?? []
  const k = d.knowledge
  const hasPoints = Boolean(k?.sections.some((s) => s.points.length > 0))

  if (videos.length && !hasPoints) {
    return videos.map((kv) => ({
      key: `kv-${kv.index}`,
      section: stripSectionPrefix(kv.section),
      title: kv.title,
      pages: kv.pages,
      startPage: kv.pages.length ? Math.min(...kv.pages) : 0,
      seconds: kv.seconds,
      chars: kv.pages.reduce((sum, p) => sum + (pageMap.get(p)?.chars ?? 0), 0),
      sizeMb: kv.sizeMb,
      videoUrl: kv.videoUrl,
      mergedPoints: kv.points,
      videoSeconds: kv.seconds,
    }))
  }

  if (!k || !hasPoints) return []
  const out: KnowledgeOverviewRow[] = []
  const byVideo = new Map<string, KnowledgeOverviewRow>()
  k.sections.forEach((s, si) => {
    const secLabel = knowledgeLabel(s)
    s.points.forEach((p, pi) => {
      const title = knowledgeLabel(p)
      const matchedVideo = matchKnowledgeVideo(videos, { title: p.title, label: title, pages: p.pages })
      if (matchedVideo?.videoUrl) {
        const existing = byVideo.get(matchedVideo.videoUrl)
        if (existing) {
          // 多个短知识点合并成同一段微课视频：合并到同一张卡片，避免重复下载与重复计入时长
          const mergedPages = [...new Set([...existing.pages, ...p.pages])].sort((a, b) => a - b)
          existing.pages = mergedPages
          existing.startPage = mergedPages.length ? mergedPages[0] : existing.startPage
          existing.chars = mergedPages.reduce((sum, pg) => sum + (pageMap.get(pg)?.chars ?? 0), 0)
          return
        }
      }
      const pages = matchedVideo?.pages?.length ? [...new Set([...matchedVideo.pages, ...p.pages])].sort((a, b) => a - b) : p.pages
      const pageSeconds = pages.reduce((sum, pg) => sum + (pageMap.get(pg)?.seconds ?? 0), 0)
      const pageChars = pages.reduce((sum, pg) => sum + (pageMap.get(pg)?.chars ?? 0), 0)
      const isMerged = Boolean(matchedVideo?.points && matchedVideo.points.length > 1)
      const row: KnowledgeOverviewRow = {
        key: matchedVideo?.videoUrl ? `kv-${matchedVideo.index}` : `kp-${si}-${pi}`,
        section: secLabel,
        title: isMerged ? matchedVideo!.title : title,
        pages,
        startPage: pages.length ? Math.min(...pages) : 0,
        seconds: matchedVideo?.seconds || pageSeconds,
        chars: pageChars,
        sizeMb: matchedVideo?.sizeMb ?? 0,
        videoUrl: matchedVideo?.videoUrl ?? '',
        mergedPoints: matchedVideo?.points,
        videoSeconds: matchedVideo?.seconds,
      }
      if (matchedVideo?.videoUrl) byVideo.set(matchedVideo.videoUrl, row)
      out.push(row)
    })
  })
  return out
})

async function jumpToSlide(pageNo: number, autoplay = false) {
  if (!course.value || !pageNo) return
  rememberPage(course.value.id, pageNo)
  await router.push({
    path: '/courses',
    query: { ...route.query, tab: 'slides', ...(autoplay ? { play: '1' } : {}) },
  })
}

/**
 * 「这一门到底跑过流水线没有」。
 *
 * 没有 pacing.json 的课（只跑过预检、或只剩一个空目录）**没有时长账**：
 * 目标时长、讲够没讲够、超预算页数都不存在。以前界面把后端填的默认值当事实，
 * 显示成「目标 90 分钟 / 达标 / 按 0 字每分钟」——数字是编的，老师会被误导。
 */
const hasPacing = computed(() => Boolean(course.value?.artifacts?.pacing))

/** 预计时长卡片的小字：超了就说超了；内容撑不满整章上限时写「内容约够 N 分钟」（讲稿不再凑时长） */
const timeDelta = computed(() => {
  const c = course.value
  if (!c || !hasPacing.value) return '未生成'
  if (c.chapterLimited === false) {
    return c.minKpMinutes && c.minKpMinutes > 0
      ? `单知识点 ${c.minKpMinutes}~${c.sectionMinutes} 分钟`
      : `单知识点上限 ${c.sectionMinutes} 分钟`
  }
  if (c.chapterOver) return '超出上限'
  if (c.contentLimited && c.contentMinutes) return `内容约够 ${Math.round(c.contentMinutes)} 分钟`
  return `上限 ${Math.round(c.targetMinutes)} 分钟`
})

/** Token 用量：仅展示 API 真实返回的输入/输出 token 数 */
const tokenRecorded = computed(() => {
  const c = course.value?.cost
  if (!c) return false
  return c.promptTokens > 0 || c.completionTokens > 0
})

const totalTokens = computed(() => {
  const c = course.value?.cost
  return c ? c.promptTokens + c.completionTokens : 0
})

function jobTokenText(job: { promptTokens?: number; completionTokens?: number }): string {
  const p = job.promptTokens ?? 0
  const c = job.completionTokens ?? 0
  if (p <= 0 && c <= 0) return ''
  return `${formatCount(p)} 输入 · ${formatCount(c)} 输出`
}

/** 顶部指标与提示用的需关注数量（复核项 + 失败页 + 超出 10% 以上页） */
const issueTotal = computed(() => {
  const d = detail.value
  if (!d) return 0
  const rows = d.pageRows ?? []
  return (d.reviewFlags?.length ?? 0) + rows.filter((p) => p.error).length + rows.filter((p) => p.severe).length
})

/* ------------------------------------------------------------ 生成任务 */

/** 「生成」这张卡：顶部「生成」按钮、右键「生成…」、别的页面的「前往生成」都滚到它 */
const generateEl = ref<HTMLElement | null>(null)
const jobPpt = ref('')
const jobChapter = ref(1)
const targetMinutes = ref(45)
const minKpMinutes = ref(1)
const sectionMinutes = ref(3)
const speechRate = ref(244)
const sectionLevel = ref<SectionLevel>(4)
const voiceOptions = computed(() => providers.currentTtsVoices)
const voice = ref(providers.defaultVoice)
/** 本章是否单独指定过音色；未指定且无匹配引擎的已有音频时，自动跟随全局默认音色 */
const voiceCustom = ref(false)
const savingDefaultVoice = ref(false)
const cloneOpen = ref(false)
const isDefaultVoice = computed(() => Boolean(voice.value) && voice.value === providers.defaultVoice)

function courseHasMatchingAudio(): boolean {
  const audio = live.currentCourse?.audioVoice
  return Boolean(audio && providers.ttsEngine && voiceEngine(audio) === providers.ttsEngine)
}
const qualityCheck = ref(false)
const noResume = ref(false)
const mergeChapterVideo = ref(false)
const titleBar = ref(false)
const settingsReady = ref(false)
let saveSettingsTimer = 0
const pendingKind = ref('')
const openLogId = ref('')
const openLog = ref<string[]>([])
let pollTimer: number | undefined

/** 这门课的课件路径（生成过就有）；不知道时才让老师填 */
const knownSource = computed(() => live.jobSources[live.currentId] || '')
const sourceName = computed(() => knownSource.value.split(/[\\/]/).pop() ?? '')
const sourceIsZip = computed(() => knownSource.value.toLowerCase().endsWith('.zip'))
const sourceChapterPpt = computed(() => {
  const title = course.value?.title ?? ''
  return title ? live.pptNameOf(title) : sourceName.value
})
/** 章号只对课件包有意义（zip 里按「第N章」挑）；单个 PPT 不显示，免得老师以为要填对 */
const chapterNeeded = computed(() => (jobPpt.value.trim() || knownSource.value).toLowerCase().endsWith('.zip'))

/**
 * 换章时同步章节号与已保存的 runSettings（整章时长、分组层级、音色、语速、质量检查）
 */
watch(
  () => live.currentCourse?.id,
  async (id) => {
    settingsReady.value = false
    const n = Number(/第\s*(\d+)\s*章/.exec(id ?? '')?.[1])
    if (n >= 1 && n <= 99) jobChapter.value = n
    const c = live.currentCourse
    if (!id || !c) return
    const hasCoursePacing = Boolean(c.artifacts?.pacing)
    targetMinutes.value = Math.round((hasCoursePacing ? c.targetMinutes : 0) || 45)
    minKpMinutes.value = typeof c.minKpMinutes === 'number' ? c.minKpMinutes : 1
    sectionMinutes.value = hasCoursePacing && c.sectionMinutes ? c.sectionMinutes : 3
    speechRate.value = Math.round(c.speechRateStandard || 244)
    sectionLevel.value =
      hasCoursePacing && (c.sectionLevel === 2 || c.sectionLevel === 3 || c.sectionLevel === 4)
        ? c.sectionLevel
        : 4
    voiceCustom.value = false
    voice.value = pickVoice(providers.ttsEngine, c.audioVoice, providers.defaultVoice)
    qualityCheck.value = false
    noResume.value = false
    mergeChapterVideo.value = false
    titleBar.value = false
    try {
      const saved = await api.runSettings(id)
      if (live.currentCourse?.id !== id) return
      if (saved.targetMinutes) targetMinutes.value = saved.targetMinutes
      if (saved.sectionMinutes) sectionMinutes.value = saved.sectionMinutes
      if (typeof saved.minKpMinutes === 'number') minKpMinutes.value = saved.minKpMinutes
      if (saved.speechRate) speechRate.value = saved.speechRate
      if (saved.sectionLevel === 2 || saved.sectionLevel === 3 || saved.sectionLevel === 4) {
        sectionLevel.value = saved.sectionLevel
      }
      if (saved.voice && (!providers.ttsEngine || voiceEngine(saved.voice) === providers.ttsEngine)) {
        voiceCustom.value = true
        voice.value = saved.voice
      } else {
        voice.value = pickVoice(providers.ttsEngine, c.audioVoice, providers.defaultVoice)
      }
      if (saved.qualityCheck !== undefined) qualityCheck.value = saved.qualityCheck
      if (saved.titleBar !== undefined) titleBar.value = saved.titleBar
    } catch {
      /* 忽略网络错误，沿用默认值 */
    }
    settingsReady.value = true
  },
  { immediate: true },
)

watch(
  () => providers.ttsEngine,
  (eng) => {
    if (!voiceCustom.value && !courseHasMatchingAudio()) {
      voice.value = providers.defaultVoice
      return
    }
    voice.value = pickVoice(eng, voice.value, providers.defaultVoice)
  },
)

watch(
  () => providers.defaultVoice,
  (def) => {
    if (!voiceCustom.value && !courseHasMatchingAudio()) {
      voice.value = def
    }
  },
)

function scheduleSaveSettings() {
  if (!settingsReady.value || !live.currentId) return
  window.clearTimeout(saveSettingsTimer)
  const id = live.currentId
  saveSettingsTimer = window.setTimeout(async () => {
    try {
      await api.saveRunSettings(id, {
        targetMinutes: targetMinutes.value || undefined,
        sectionMinutes: sectionMinutes.value || undefined,
        minKpMinutes: sectionLevel.value === 4 ? minKpMinutes.value : undefined,
        speechRate: speechRate.value || undefined,
        sectionLevel: sectionLevel.value,
        voice: voiceCustom.value ? voice.value : undefined,
        qualityCheck: qualityCheck.value,
        titleBar: titleBar.value,
      })
    } catch (error) {
      ElMessage.error(`参数保存失败：${error instanceof ApiError ? error.message : String(error)}`)
    }
  }, 600)
}

watch(minKpMinutes, (minVal) => {
  if (!settingsReady.value || sectionLevel.value !== 4) return
  if (minVal > sectionMinutes.value) sectionMinutes.value = minVal
})

watch(sectionMinutes, (maxVal) => {
  if (!settingsReady.value || sectionLevel.value !== 4) return
  if (maxVal < minKpMinutes.value) minKpMinutes.value = maxVal
})

watch([targetMinutes, sectionMinutes, minKpMinutes, speechRate, sectionLevel, qualityCheck, titleBar], () => {
  scheduleSaveSettings()
})

function onVoiceChange(value?: unknown) {
  if (typeof value === 'string') {
    const normalized = normalizeVoiceInput(providers.ttsEngine, value)
    if (normalized) voice.value = normalized
  }
  voiceCustom.value = true
  scheduleSaveSettings()
}

function onVoiceCloned(v: ClonedVoice) {
  voice.value = v.id
  voiceCustom.value = true
  scheduleSaveSettings()
}

async function setAsDefaultVoice() {
  const target = voice.value
  if (!target || target === providers.defaultVoice || savingDefaultVoice.value) return
  savingDefaultVoice.value = true
  const ok = await providers.setDefaultVoice(target)
  savingDefaultVoice.value = false
  if (!ok) {
    ElMessage.error('默认音色保存失败')
    return
  }
  if (!courseHasMatchingAudio()) {
    voiceCustom.value = false
    scheduleSaveSettings()
  }
  ElMessage.success(`已将「${voiceDisplayName(target)}」设为默认音色`)
}

/** 生成卡上的按钮：「重新合成单页」只在讲义编辑器里用；音频与视频合二为一为「生成音视频」；文本预检与渲染画面合二为一为「解析并渲染画面」 */
const genKinds = computed(() => {
  const hasMedia = live.jobKinds.some((k) => k.id === 'media')
  const hasRender = live.jobKinds.some((k) => k.id === 'render')
  const list = live.jobKinds.filter((k) => {
    if (k.id === 'page') return false
    if (hasMedia && (k.id === 'tts' || k.id === 'video')) return false
    if (hasRender && k.id === 'dry-run') return false
    return true
  })
  const order: Record<string, number> = { full: 0, notes: 1, media: 2, tts: 3, video: 4, render: 5, 'dry-run': 6 }
  return [...list].sort((a, b) => (order[a.id] ?? 9) - (order[b.id] ?? 9))
})

/** 主按钮与次要工具分离：概览页只常驻核心生成动作 */
const primaryGenKinds = computed(() => genKinds.value.filter((k) => !['dry-run', 'render'].includes(k.id)))

/** 参数区默认折叠（与讲稿编辑器一致），缺少源路径时自动展开 */
const paramsOpen = ref(false)
const showAllJobs = ref(false)

const paramsSummary = computed(() => {
  const voiceName = voiceDisplayName(voice.value)
  const pacing =
    sectionLevel.value === 4
      ? minKpMinutes.value > 0
        ? `每知识点 ${minKpMinutes.value}~${sectionMinutes.value} 分钟`
        : `每知识点 ≤${sectionMinutes.value} 分钟`
      : `目标 ${targetMinutes.value}分`
  return [voiceName, pacing].filter(Boolean).join(' · ')
})

function isKindPaid(kind: JobKind): boolean {
  return Boolean(kind.paid || kind.id === 'media' || kind.id === 'tts' || kind.id === 'notes' || kind.id === 'full')
}

function kindNote(kind: JobKind): string {
  if (kind.id === 'media') return `${kind.note || '合成音频并生成微课视频'}（未改动页自动复用）`
  if (kind.id === 'tts') return `${kind.note || '合成逐页音频'}（语音合成按字数计费）`
  return kind.note
}

/** 按钮名跟着产物走：还没有就是「生成」，有了是「重新生成」，分页视频做了一半是「继续生成」 */
function kindLabel(kind: JobKind): string {
  const a = course.value?.artifacts
  const hasVideos = Boolean(a?.video || (a?.knowledgeVideos ?? 0) > 0)
  if (kind.id === 'full') return hasVideos ? '重新一键生成视频' : '一键生成到视频'
  if (!a) return kind.title
  if (kind.id === 'notes') return a.speech || a.notes ? '重新生成讲稿' : '生成讲稿'
  if (kind.id === 'media') return hasVideos ? '重新生成音视频' : a.clips ? '继续生成音视频' : '生成音视频'
  if (kind.id === 'tts') return a.audio ? '重新生成音频' : '生成音频'
  if (kind.id === 'video') return hasVideos ? '重新生成视频' : a.clips ? '继续生成视频' : '生成视频'
  return kind.title
}

/** 这门课最近的任务（默认只展示最新 1 条，减少信息噪音；全部记录在「任务」页） */
const courseJobs = computed(() => live.jobs.filter((j) => j.courseId === live.currentId).slice(0, 5))
const visibleJobs = computed(() => (showAllJobs.value ? courseJobs.value : courseJobs.value.slice(0, 1)))
const batchGroup = computed(() => live.currentGroup)
const batchChapterCount = computed(() => batchGroup.value?.chapters.length ?? 0)
const batchGroupId = computed(() => batchGroup.value?.id ?? '')
const batchScopeLabel = computed(() =>
  batchGroup.value?.virtual ? `全部未归类 · ${batchChapterCount.value} 章` : `全课程 · ${batchChapterCount.value} 章`,
)
const genScope = ref<'chapter' | 'course'>('chapter')
const isBatchScope = computed(() => batchChapterCount.value > 1 && genScope.value === 'course')
watch(
  () => [batchChapterCount.value, batchGroupId.value] as const,
  ([count]) => {
    if (count <= 1) genScope.value = 'chapter'
  },
)
const batchHasAudio = computed(() =>
  Boolean(batchGroup.value?.chapters.length) &&
  Boolean(batchGroup.value?.chapters.every((chapter) => Boolean(chapter.summary?.artifacts.audio))),
)
const batchHasSpeechOrNotes = computed(() =>
  Boolean(batchGroup.value?.chapters.length) &&
  Boolean(
    batchGroup.value?.chapters.every(
      (chapter) => Boolean(chapter.summary?.artifacts.speech || chapter.summary?.artifacts.notes),
    ),
  ),
)
const reviewPageSet = computed(() => new Set((detail.value?.reviewFlags ?? []).map((r) => r.page)))
const activeWatchTimers = new Set<number>()

function scopeActionLabel(kind: JobKind): string {
  if (!isBatchScope.value) return kindLabel(kind)
  const n = batchChapterCount.value
  if (kind.id === 'full') return `一键生成 ${n} 章`
  if (kind.id === 'notes') return `生成 ${n} 章讲稿`
  if (kind.id === 'media') return `生成 ${n} 章音视频`
  if (kind.id === 'video') return `合成 ${n} 章视频`
  return `全课程${kindLabel(kind)}`
}

onMounted(() => {
  // 有任务在跑时每 1.5 秒刷一次进度（进度来自进程日志，只能轮询）
  pollTimer = window.setInterval(() => {
    if (live.runningJobs.length) void live.loadJobs()
  }, 1500)
  window.addEventListener('keydown', onPreviewKeydown)
  void focusGenerate()
})

onBeforeUnmount(() => {
  if (pollTimer) window.clearInterval(pollTimer)
  for (const tid of activeWatchTimers) window.clearInterval(tid)
  activeWatchTimers.clear()
  window.clearTimeout(saveSettingsTimer)
  window.removeEventListener('keydown', onPreviewKeydown)
})

/** `?focus=generate`：滚到生成卡，然后把参数去掉（下次再点同一个入口才会再触发） */
async function focusGenerate() {
  if (route.query.focus !== 'generate') return
  await nextTick()
  const deadline = Date.now() + 6000
  while (!generateEl.value && Date.now() < deadline) {
    await new Promise((r) => window.setTimeout(r, 150))
    await nextTick()
  }
  scrollToGenerate()
  // 去掉 focus 时留在「概览」：`/courses?focus=generate` 本来没带 tab，去掉以后会回到默认的「课件」
  const { focus: _focus, ...rest } = route.query
  void router.replace({ query: { ...rest, tab: 'overview' } })
}

function scrollToGenerate() {
  generateEl.value?.scrollIntoView({ block: 'start', behavior: 'smooth' })
}

watch(
  () => route.query.focus,
  () => void focusGenerate(),
)

function jobStatusText(status: string) {
  return (
    {
      queued: '排队中',
      running: '进行中',
      done: '已完成',
      failed: '失败',
      stopped: '已停止',
      'cost-capped': '已停止',
      interrupted: '已中断',
    }[status] ?? status
  )
}

function jobChip(status: string) {
  if (status === 'done') return 'chip--ok'
  if (status === 'running' || status === 'queued') return 'chip--accent'
  if (status === 'cost-capped' || status === 'stopped' || status === 'interrupted') return 'chip--warn'
  return 'chip--danger'
}

async function startJob(kind: JobKind, batchGroupId = '') {
  const isBatch = Boolean(batchGroupId)
  if ((kind.id === 'media' || kind.id === 'tts' || kind.id === 'full') && providers.ttsProblem) {
    ElMessage.warning(`${providers.ttsProblem}，请在「设置 → 模型服务 → 语音合成」中配置`)
    return
  }
  if (kind.id === 'video' && course.value?.hasAudio) {
    const stalePages = course.value.audioStalePages ?? 0
    const curVoice = course.value.audioVoice || ''
    const voiceMismatch = Boolean(curVoice && voice.value && curVoice !== voice.value)
    if (stalePages > 0 || voiceMismatch) {
      const reasons: string[] = []
      if (voiceMismatch) {
        const curName = voiceDisplayName(curVoice)
        const nextName = voiceDisplayName(voice.value)
        reasons.push(`现有音频是「${curName}」（与所选「${nextName}」不同）`)
      }
      if (stalePages > 0) {
        reasons.push(`有 ${stalePages} 页讲稿在音频合成后已更新`)
      }
      try {
        await ElMessageBox.confirm(
          `${reasons.join('，且')}。「重新生成视频」不会重新合成音频，只会沿用现有旧音频拼接画面。建议先「重新生成音频」，再合成视频。`,
          '现有音频不是最新',
          { confirmButtonText: '仍只合成视频', cancelButtonText: '取消', type: 'warning' },
        )
      } catch {
        return
      }
    }
  }
  pendingKind.value = isBatch ? `batch:${kind.id}` : kind.id
  const payload: Record<string, unknown> = { kind: kind.id, courseId: live.currentId }

  // 若初始加载尚未完成，先读取当前保存的 runSettings 以免参数脱节
  if (!settingsReady.value && live.currentId) {
    try {
      const saved = await api.runSettings(live.currentId)
      if (saved.targetMinutes) targetMinutes.value = saved.targetMinutes
      if (saved.sectionMinutes) sectionMinutes.value = saved.sectionMinutes
      if (typeof saved.minKpMinutes === 'number') minKpMinutes.value = saved.minKpMinutes
      if (saved.speechRate) speechRate.value = saved.speechRate
      if (saved.sectionLevel === 2 || saved.sectionLevel === 3 || saved.sectionLevel === 4) {
        sectionLevel.value = saved.sectionLevel
      }
      voice.value = pickVoice(providers.ttsEngine, saved.voice, voice.value, providers.defaultVoice)
      if (saved.qualityCheck !== undefined) qualityCheck.value = saved.qualityCheck
      if (saved.titleBar !== undefined) titleBar.value = saved.titleBar
    } catch {
      /* 使用当前值 */
    }
  }

  if (kind.id === 'render' || kind.id === 'dry-run' || kind.id === 'notes' || kind.id === 'full') {
    await live.loadJobKinds()
    if (isBatch) {
      const chapters = batchGroup.value?.chapters ?? []
      const hasUnrendered = chapters.some((ch) => !ch.summary || !ch.summary.pages)
      const probePpt =
        chapters.find((ch) => /\.pptx?$/i.test(ch.imported?.path || live.jobSources[ch.id] || ''))?.imported?.path ||
        chapters
          .map((ch) => ch.imported?.path || live.jobSources[ch.id] || '')
          .find((p) => /\.pptx?$/i.test(p)) ||
        live.source?.zip ||
        ''
      if (live.source?.zip) payload.ppt = live.source.zip
      if (hasUnrendered && probePpt && !(await ensureRenderer(kind.id, probePpt))) {
        pendingKind.value = ''
        return
      }
    } else {
      payload.ppt = jobPpt.value.trim() || knownSource.value || live.source?.zip || ''
      if (!payload.ppt) {
        ElMessage.warning('请填写课件路径')
        pendingKind.value = ''
        return
      }
      if (String(payload.ppt).toLowerCase().endsWith('.zip')) payload.chapter = jobChapter.value
      // 已经出过图的课用缓存，不需要渲染引擎；一页图都没有（或显式点渲染）时才要先检查渲染引擎
      const rendered = kind.id !== 'render' && live.detail?.pageRows?.some((r) => r.hasImage)
      if (!rendered && payload.ppt && !(await ensureRenderer(kind.id, String(payload.ppt)))) {
        pendingKind.value = ''
        return
      }
    }
  }

  if (kind.id === 'notes' || kind.id === 'full') {
    // 按知识点分段不限整章时长，不传
    if (targetMinutes.value && sectionLevel.value !== 4) payload.chapterMinutes = Number(targetMinutes.value)
    if (sectionMinutes.value) payload.sectionMinutes = Number(sectionMinutes.value)
    if (speechRate.value) payload.speechRate = Number(speechRate.value)
    payload.sectionLevel = sectionLevel.value
    payload.qualityCheck = qualityCheck.value
    if (noResume.value) {
      payload.noResume = true
    } else if (!isBatch && failedPagesCount.value > 0) {
      // 界面上重新生成且存在上次失败页时，自动重跑失败页，同时复用已成功的页
      payload.retryFailed = true
    }
  }

  if (kind.id === 'media' || kind.id === 'tts' || kind.id === 'full') {
    payload.voice = voice.value
  }

  if (kind.id === 'full' || kind.id === 'media' || kind.id === 'video') {
    payload.minKpMinutes = Number(minKpMinutes.value)
    if (titleBar.value) payload.titleBar = true
    if (mergeChapterVideo.value) {
      payload.mergeChapterVideo = true
      payload.noChapterVideo = false
    } else {
      payload.noChapterVideo = true
    }
  }

  if (isBatch) {
    const result = await live.startBatchJob(batchGroupId, payload as never)
    pendingKind.value = ''
    if (!result) {
      ElMessage.error(`启动失败：${live.error || '未知错误'}`)
      return
    }
    ElMessage.success(`已开始批量生成：共 ${result.total} 章`)
    watchBatchDone(
      result.jobs.map((j) => j.id),
      kind.title,
    )
  } else {
    const job = await live.startJob(payload as never)
    pendingKind.value = ''
    if (!job) {
      ElMessage.error(`启动失败：${live.error || '未知错误'}`)
      return
    }
    ElMessage.success(`已开始：${job.title}`)
    watchJobDone(job.id)
  }
}

/** 存在失败页的统计与首条报错，供顶部醒目提示与自动重试使用 */
const failedPageRows = computed(() => (live.detail?.pageRows ?? []).filter((r) => Boolean(r.error)))
const failedPagesCount = computed(() => Math.max(course.value?.failedPages ?? 0, failedPageRows.value.length))
const firstFailedReason = computed(() => {
  const raw = (failedPageRows.value[0]?.error ?? '').trim()
  return raw.length > 140 ? `${raw.slice(0, 140)}…` : raw
})

async function retryFailedPages() {
  const notesKind = live.jobKinds.find((k) => k.id === 'notes')
  if (!notesKind) {
    ElMessage.warning('当前无法发起重试，请稍后刷新')
    return
  }
  await startJob(notesKind)
}

/** 盯住这一个任务，跑完/失败给一条提示：免费任务七八秒就结束，老师一低头就错过了 */
function watchJobDone(id: string) {
  const timer = window.setInterval(() => {
    const done = live.jobs.find((j) => j.id === id)
    if (!done || done.status === 'running' || done.status === 'queued') return
    window.clearInterval(timer)
    activeWatchTimers.delete(timer)
    if (done.status === 'done') {
      if (done.note && done.note.includes('失败')) {
        ElMessage.warning({ message: `${done.title}：${done.note}`, duration: 6000 })
      } else {
        ElMessage.success(`任务完成：${done.title}（${done.elapsedSeconds}s）`)
      }
    } else if (done.status === 'failed') ElMessage.error(`任务失败：${done.title}`)
    else ElMessage.warning(`任务已停止：${done.title}${done.note ? `（${done.note}）` : ''}`)
  }, 1500)
  activeWatchTimers.add(timer)
  window.setTimeout(() => {
    window.clearInterval(timer)
    activeWatchTimers.delete(timer)
  }, 30 * 60 * 1000)
}

/** 盯住整批章节任务，全部结束时给一条汇总提示，而不是第一章跑完就误报结束 */
function watchBatchDone(ids: string[], label: string) {
  if (!ids.length) return
  const idSet = new Set(ids)
  const timer = window.setInterval(() => {
    const matched = live.jobs.filter((j) => idSet.has(j.id))
    if (matched.length < ids.length) return
    if (matched.some((j) => j.status === 'running' || j.status === 'queued')) return
    window.clearInterval(timer)
    activeWatchTimers.delete(timer)
    const okCount = matched.filter((j) => j.status === 'done').length
    const failCount = matched.filter((j) => j.status === 'failed').length
    const stopCount = matched.length - okCount - failCount
    if (failCount === 0 && stopCount === 0) {
      ElMessage.success(`批量${label}完成：共 ${okCount} 章`)
    } else {
      const parts = [`${okCount} 章完成`]
      if (failCount) parts.push(`${failCount} 章失败`)
      if (stopCount) parts.push(`${stopCount} 章已停止`)
      ElMessage.warning(`批量${label}结束：${parts.join('，')}`)
    }
  }, 2000)
  activeWatchTimers.add(timer)
  window.setTimeout(() => {
    window.clearInterval(timer)
    activeWatchTimers.delete(timer)
  }, 4 * 60 * 60 * 1000)
}

async function stopJob(id: string) {
  const job = await live.stopJob(id)
  ElMessage.warning(job?.note ?? '已请求停止')
}

async function toggleLog(id: string) {
  if (openLogId.value === id) {
    openLogId.value = ''
    return
  }
  const detail = await live.jobDetail(id)
  openLog.value = detail?.log ?? []
  openLogId.value = id
}

const scrollEl = ref<HTMLElement | null>(null)
const activeSection = ref('sec-head')

const outlineSections = computed(() => {
  const list = [
    { id: 'sec-head', label: '章节概览' },
    { id: 'sec-generate', label: '生成与控制' },
    { id: 'sec-exports', label: '输出文件' },
  ]
  if (knowledgeOverviewRows.value.length) {
    list.push({ id: 'sec-micro', label: hasAnyVideo.value ? '知识点微课' : '知识点列表' })
  }
  list.push({ id: 'sec-pages', label: '分页明细' })
  return list
})

function scrollToSection(id: string) {
  const container = scrollEl.value
  if (!container) return
  const target = container.querySelector<HTMLElement>(`#${id}`)
  if (!target) return
  activeSection.value = id
  target.scrollIntoView({ block: 'start', behavior: 'smooth' })
}

function onEditorialScroll() {
  const container = scrollEl.value
  if (!container) return
  const top = container.getBoundingClientRect().top + 100
  let current = outlineSections.value[0]?.id ?? 'sec-head'
  for (const s of outlineSections.value) {
    const el = container.querySelector<HTMLElement>(`#${s.id}`)
    if (el && el.getBoundingClientRect().top <= top) current = s.id
  }
  activeSection.value = current
}

function openPage(index: number) {
  if (!live.currentId) return
  void router.push(`/courses/${encodeURIComponent(live.currentId)}/slides/${index}`)
}

function onPageRowDblClick(row: { index: number }, column: { columnKey?: string } | undefined, event: Event) {
  if (column?.columnKey === 'thumb' || column?.columnKey === 'kind') return
  const target = event?.target as HTMLElement | null
  if (target?.closest('.thumb-cell, .kind-cell')) return
  openPage(row.index)
}

defineExpose({ scrollToGenerate })
</script>

<template>
  <div v-if="course" class="editorial-wrap">
    <div ref="scrollEl" class="editorial-scroll" data-scroll-key="overview-scroll" @scroll.passive="onEditorialScroll">
      <article class="editorial-doc">
        <!-- 1. 杂志式章节封面头 + 纯排版指标带（零卡片套框） -->
        <header id="sec-head" class="course-head">
          <div class="head-eyebrow">
            <span class="eyebrow-tag">智慧教案</span>
            <span class="eyebrow-sep">·</span>
            <span v-if="(course.artifacts.knowledgeVideos ?? 0) > 0" class="eyebrow-ok num">
              微课 {{ course.artifacts.knowledgeVideos }} 段已合成
            </span>
            <span v-else-if="course.artifacts.video" class="eyebrow-ok">已成片</span>
            <span v-else-if="!hasPacing" class="eyebrow-muted">未生成</span>
            <span v-else class="eyebrow-muted">已生成讲稿</span>
            <template v-if="issueTotal">
              <span class="eyebrow-sep">·</span>
              <button type="button" class="eyebrow-warn num" @click="scrollToSection('sec-pages')">
                {{ issueTotal }} 项需关注
              </button>
            </template>
          </div>

          <div class="head-title-row">
            <h2 :title="live.pptNameFor(course.title) ?? course.title">{{ course.title }}</h2>
            <div class="head-cta">
              <el-button v-if="course.pages" size="small" @click="openPage(1)">
                <AppIcon name="pencil" :size="13" /> 编辑讲稿
              </el-button>
              <el-button v-else size="small" @click="scrollToGenerate">
                <AppIcon name="wand" :size="13" /> 前往生成
              </el-button>
            </div>
          </div>

          <p v-if="sourceName" class="head-source" :title="knownSource">
            源文件：{{ sourceIsZip ? `${sourceChapterPpt}（${sourceName}）` : sourceName }}
          </p>

          <!-- 纯排版数据带（无视频时隐藏预计时长，3 列等宽） -->
          <div class="stats" :class="{ 'stats--3': !hasAnyVideo }">
            <div class="metric">
              <span class="metric-label">页数</span>
              <span class="metric-val num">{{ course.pages }} 页</span>
              <span class="metric-sub num">{{ formatCount(course.chars) }} 字讲稿</span>
            </div>
            <div v-if="hasAnyVideo" class="metric">
              <span class="metric-label">视频时长</span>
              <span class="metric-val num">{{ course.time }}</span>
              <span class="metric-sub" :class="hasPacing ? (course.chapterOver ? 'is-warn' : 'is-ok') : ''">
                {{ timeDelta }}
              </span>
            </div>
            <div class="metric">
              <span class="metric-label">Token 用量</span>
              <span class="metric-val num">{{ tokenRecorded ? formatCount(totalTokens) : '无记录' }}</span>
              <span
                v-if="tokenRecorded"
                class="metric-sub num"
                :title="`${formatCount(course.cost.promptTokens)} 输入 · ${formatCount(course.cost.completionTokens)} 输出`"
              >
                {{ formatCount(course.cost.promptTokens) }} 输入 · {{ formatCount(course.cost.completionTokens) }} 输出
              </span>
              <span v-else class="metric-sub">本机未产生计费记录</span>
            </div>
            <div class="metric">
              <span class="metric-label">质量复核</span>
              <span class="metric-val num">{{ issueTotal }}</span>
              <span class="metric-sub" :class="issueTotal ? 'is-warn' : 'is-ok'">
                {{ issueTotal ? `${issueTotal} 项需关注` : '全部正常' }}
                <template v-if="course.usedVision"> · 含 {{ course.usedVision }} 页图像识别</template>
              </span>
            </div>
          </div>
        </header>

        <div v-if="!providers.hasOwnKey" class="setup-nudge">
          <AppIcon name="info" :size="15" class="nudge-ico" />
          <span>尚未配置 API Key，无法生成</span>
          <el-button size="small" type="primary" @click="router.push('/settings')">前往设置</el-button>
        </div>

        <div v-if="failedPagesCount > 0" class="failed-nudge">
          <AppIcon name="circle-alert" :size="15" class="failed-nudge-ico" />
          <div class="failed-nudge-body">
            <b>上次生成有 {{ failedPagesCount }} 页失败</b>
            <span v-if="firstFailedReason" class="failed-nudge-reason" :title="failedPageRows[0]?.error">
              {{ firstFailedReason }}
            </span>
          </div>
          <div class="failed-nudge-actions">
            <el-button v-if="providers.hasOwnKey" size="small" @click="router.push('/settings')">检查模型设置</el-button>
            <el-button
              size="small"
              type="danger"
              plain
              :disabled="!!live.activeJob || !providers.hasOwnKey"
              :title="!providers.hasOwnKey ? '请先到「设置 → 模型服务」填写文本模型 API Key' : undefined"
              :loading="live.starting && pendingKind === 'notes'"
              @click="retryFailedPages"
            >
              重试 {{ failedPagesCount }} 页失败页
            </el-button>
          </div>
        </div>

        <!-- 2. 生成与参数控制 -->
        <section id="sec-generate" ref="generateEl" class="ed-sec gen-anchor">
          <div class="sec-head">
            <h3>生成</h3>
            <div v-if="batchChapterCount > 1" class="gen-scope" role="radiogroup" aria-label="生成范围">
              <button
                type="button"
                class="gen-scope-btn"
                :class="{ on: !isBatchScope }"
                role="radio"
                :aria-checked="!isBatchScope"
                @click="genScope = 'chapter'"
              >
                仅本章
              </button>
              <button
                type="button"
                class="gen-scope-btn"
                :class="{ on: isBatchScope }"
                role="radio"
                :aria-checked="isBatchScope"
                @click="genScope = 'course'"
              >
                {{ batchScopeLabel }}
              </button>
            </div>
          </div>

          <div class="gen-row">
            <el-button
              v-for="kind in primaryGenKinds"
              :key="kind.id"
              size="small"
              :type="kind.id === 'full' && providers.hasOwnKey ? 'primary' : (isKindPaid(kind) || kind.id === 'video' ? 'primary' : 'default')"
              :plain="kind.id !== 'full' || !providers.hasOwnKey"
              :loading="live.starting && pendingKind === (isBatchScope ? `batch:${kind.id}` : kind.id)"
              :disabled="
                !!live.activeJob ||
                ((kind.id === 'full' || kind.id === 'notes') && !providers.hasOwnKey) ||
                (kind.id === 'video' && (isBatchScope ? !batchHasAudio : !course.artifacts.audio)) ||
                (kind.id === 'media' && (isBatchScope ? !batchHasSpeechOrNotes : !course.artifacts.speech && !course.artifacts.notes))
              "
              :title="
                (kind.id === 'full' || kind.id === 'notes') && !providers.hasOwnKey
                  ? '请先到「设置 → 模型服务」填写文本模型 API Key'
                  : isBatchScope
                    ? `对「${batchGroup?.name ?? '当前课程'}」中的全部 ${batchChapterCount} 个章节执行${kind.title}`
                    : kindNote(kind)
              "
              @click="startJob(kind, isBatchScope ? batchGroupId : '')"
            >
              <AppIcon v-if="kind.id === 'full'" name="film" :size="13" />
              <AppIcon v-else-if="kind.id === 'notes'" name="pencil" :size="13" />
              <AppIcon v-else-if="kind.id === 'video' || kind.id === 'media'" name="monitor-play" :size="13" />
              {{ scopeActionLabel(kind) }}<em v-if="isKindPaid(kind)" class="paid">· 计费</em>
            </el-button>
            <button
              type="button"
              class="params-toggle"
              :class="{ on: paramsOpen }"
              :aria-expanded="paramsOpen"
              @click="paramsOpen = !paramsOpen"
            >
              <AppIcon name="sliders" :size="13" />
              <span class="num">参数 · {{ paramsSummary }}</span>
              <AppIcon :name="paramsOpen ? 'chevron-up' : 'chevron-down'" :size="13" />
            </button>
          </div>

          <div v-if="paramsOpen || !knownSource" class="gen-tray">
            <div class="gen-form">
              <el-input
                v-if="!knownSource"
                v-model="jobPpt"
                size="small"
                placeholder="课件路径（.ppt / .pptx / .pdf / .zip）"
                clearable
                style="max-width: 280px"
              />
              <span v-if="chapterNeeded" class="gf-pair">
                <span class="gf-lbl">章号</span>
                <el-input-number v-model="jobChapter" :value-on-clear="1" :min="1" :max="99" size="small" controls-position="right" style="width: 88px" />
              </span>
              <span class="gf-pair" title="默认按知识点切分微课；历史章节也可在此切换回按知识点">
                <span class="gf-lbl">分段方式</span>
                <el-select v-model="sectionLevel" size="small" style="width: 102px">
                  <el-option :value="4" label="按知识点" />
                  <el-option :value="2" label="按节" />
                  <el-option :value="3" label="按小节" />
                </el-select>
              </span>
              <span v-if="sectionLevel !== 4" class="gf-pair">
                <span class="gf-lbl">整章目标时长</span>
                <el-input-number v-model="targetMinutes" :value-on-clear="45" :min="5" :max="240" :step="5" size="small" controls-position="right" style="width: 86px" />
                <span class="gf-unit">分钟</span>
              </span>
              <span v-if="sectionLevel === 4" class="gf-pair" title="短于此时长的知识点自动并入同节相邻知识点；设为 0 表示不合并">
                <span class="gf-lbl">单知识点下限</span>
                <el-input-number v-model="minKpMinutes" :value-on-clear="1" :min="0" :max="30" :step="0.5" size="small" controls-position="right" style="width: 86px" />
                <span class="gf-unit">分钟</span>
              </span>
              <span class="gf-pair">
                <span class="gf-lbl">{{ sectionLevel === 4 ? '单知识点上限' : '单节上限' }}</span>
                <el-input-number v-model="sectionMinutes" :value-on-clear="3" :min="0.5" :max="120" :step="0.5" size="small" controls-position="right" style="width: 86px" />
                <span class="gf-unit">分钟</span>
              </span>
            </div>
            <div class="gen-form">
              <span v-if="voiceOptions.length" class="gf-pair">
                <span class="gf-lbl">音色</span>
                <el-select
                  v-model="voice"
                  size="small"
                  style="width: 156px"
                  :filterable="providers.ttsEngine === 'openai'"
                  :allow-create="providers.ttsEngine === 'openai'"
                  default-first-option
                  @change="onVoiceChange"
                >
                  <template #label="{ label }">
                    <span class="gf-selected" :title="String(label ?? '')">{{ label }}</span>
                  </template>
                  <el-option v-for="v in voiceOptions" :key="v.id" :value="v.id" :label="v.name">
                    <span class="voice-opt">
                      <span>{{ v.name }}</span>
                      <span class="voice-opt-tags">
                        <span v-if="v.cloned" class="voice-opt-clone">我的声音</span>
                        <span v-if="v.id === providers.defaultVoice" class="voice-opt-default">默认</span>
                      </span>
                    </span>
                  </el-option>
                </el-select>
                <VoicePreviewButton :voice="voice" />
                <span
                  v-if="isDefaultVoice"
                  class="voice-default-tag"
                  title="新建或未单独指定音色的章节默认使用此音色"
                >当前默认</span>
                <el-button
                  v-else
                  size="small"
                  text
                  type="primary"
                  class="voice-default-btn"
                  :loading="savingDefaultVoice"
                  @click="setAsDefaultVoice"
                >设为默认</el-button>
                <el-button
                  v-if="providers.ttsEngine === 'qwen' && providers.ttsReady"
                  size="small"
                  text
                  class="voice-clone-btn"
                  title="录制或上传 10~20 秒清晰人声，复刻为个人专属音色"
                  @click="cloneOpen = true"
                >
                  <AppIcon name="mic" :size="13" /> 复刻声音
                </el-button>
              </span>
              <span v-else class="chip chip--warn" :title="providers.ttsProblem">未配置语音合成</span>
              <span class="gf-checks">
                <el-checkbox v-model="mergeChapterVideo" size="small" title="除各知识点独立微课外，额外拼出一份完整整章合集 MP4">同时合成整章合集视频</el-checkbox>
                <el-checkbox v-model="noResume" size="small" title="忽略已有讲稿缓存，强制全部重新生成">忽略缓存重算</el-checkbox>
              </span>
            </div>
          </div>

          <div v-if="live.activeJob" class="job-live">
            <div class="job-head">
              <span class="chip chip--accent">{{ live.activeJob.title }}</span>
              <span class="mono">{{ live.activeJob.progress.stage || '启动中' }}</span>
              <span class="num">
                {{ live.activeJob.progress.done ?? 0 }}/{{ live.activeJob.progress.total ?? '?' }}
              </span>
              <span v-if="jobTokenText(live.activeJob)" class="num muted">{{ jobTokenText(live.activeJob) }}</span>
              <span class="spacer"></span>
              <el-button size="small" @click="stopJob(live.activeJob.id)">停止</el-button>
            </div>
            <el-progress :percentage="live.activeJob.progress.percent ?? 0" :stroke-width="6" :show-text="false" />
            <p class="job-note">{{ live.activeJob.note || '进行中' }}</p>
          </div>

          <p v-for="j in live.otherJobs" :key="j.id" class="job-note">
            另一门课正在运行：{{ j.courseId }} · {{ j.title }}
            <span v-if="j.progress.total" class="num">{{ j.progress.done ?? 0 }}/{{ j.progress.total }}</span>
          </p>

          <div v-if="courseJobs.length" class="job-list">
            <template v-for="job in visibleJobs" :key="job.id">
              <button class="job" @click="toggleLog(job.id)">
                <span class="chip" :class="jobChip(job.status)">{{ jobStatusText(job.status) }}</span>
                <span class="jt" :title="job.title">{{ job.title }}</span>
                <span class="num">{{ job.elapsedSeconds }}s</span>
                <span v-if="jobTokenText(job)" class="num muted">{{ jobTokenText(job) }}</span>
                <span class="muted">{{ job.startedAt.slice(5, 16) }}</span>
              </button>
              <pre v-if="openLogId === job.id" class="job-log">{{ openLog.join('\n') || '暂无日志' }}</pre>
            </template>
            <button
              v-if="courseJobs.length > 1"
              type="button"
              class="jobs-more"
              @click="showAllJobs = !showAllJobs"
            >
              {{ showAllJobs ? '收起历史记录' : `展开更早的 ${courseJobs.length - 1} 条记录` }}
            </button>
          </div>
          <p v-else class="tip">暂无任务记录</p>
        </section>

        <!-- 3. 输出文件（紧跟生成，方便第一时间导出 Word / 字幕 / 微课 / 学习通） -->
        <section id="sec-exports" class="ed-sec">
          <div class="sec-head">
            <h3>输出文件</h3>
            <span v-if="detail?.directory" class="sec-hint" :title="detail.directory">已保存在本机课程目录</span>
          </div>
          <div class="arts">
            <div v-for="a in artifacts" :key="a.name" class="art" :class="{ ok: a.ok }">
              <div class="art-top">
                <span class="art-name">
                  <StatusDot :status="a.ok ? 'done' : 'pending'" />
                  <span class="an">{{ a.name }}</span>
                </span>
                <span class="ad num" :title="a.detail">{{ a.detail }}</span>
              </div>
              <div v-if="a.exportKind || (a.downloads && a.downloads.length)" class="art-ops">
                <template v-if="a.exportKind">
                  <a class="exp" :href="api.exportUrl(course.id, a.exportKind, 'docx')">导出 Word</a>
                  <a class="exp" :href="api.exportUrl(course.id, a.exportKind, 'md')">导出 Markdown</a>
                </template>
                <a
                  v-for="d in a.downloads ?? []"
                  :key="d.label"
                  class="exp"
                  :class="{ 'exp--primary': d.primary }"
                  :href="d.href"
                  :title="d.title"
                >
                  <AppIcon v-if="d.primary" name="download" :size="12" />
                  {{ d.label }}
                </a>
              </div>
            </div>
          </div>
        </section>

        <!-- 4. 知识点列表 / 微课视频（未生成视频时不展示时长与播放按钮） -->
        <section v-if="knowledgeOverviewRows.length" id="sec-micro" class="ed-sec">
          <div class="sec-head">
            <h3>{{ hasAnyVideo ? '知识点时长与微课视频' : '知识点列表' }}</h3>
            <span class="sec-hint num">
              {{ totalKnowledgePoints || knowledgeOverviewRows.length }} 个知识点{{ kpVideosCount ? ` · 已合成 ${kpVideosCount} 段微课${kpVideosMb ? `（${kpVideosMb} MB）` : ''}` : '' }}
            </span>
          </div>

          <div class="kp-list">
            <div v-for="kp in knowledgeOverviewRows" :key="kp.key" class="kp-item">
              <div class="kp-main" :class="{ 'kp-main--clickable': kp.startPage > 0 }" @click="kp.startPage && jumpToSlide(kp.startPage)">
                <button
                  v-if="kp.startPage && kp.videoUrl"
                  type="button"
                  class="kp-play-dot"
                  :title="`播放微课：${kp.title}（第 ${kp.startPage} 页）`"
                  @click.stop="jumpToSlide(kp.startPage, true)"
                >
                  <AppIcon name="play" :size="11" />
                </button>
                <div class="kp-info">
                  <div class="kp-title-line">
                    <span class="kp-title" :title="kp.title">{{ kp.title }}</span>
                    <span v-if="kp.section" class="kp-sec" :title="kp.section">{{ kp.section }}</span>
                  </div>
                  <div class="kp-meta num">
                    <span>{{ kp.pages.length ? `第 ${pageRanges(kp.pages)} 页` : '—' }}</span>
                    <template v-if="hasAnyVideo || kp.videoUrl">
                      <span>·</span>
                      <span>{{ kp.seconds ? formatDuration(kp.seconds) : '—' }}</span>
                    </template>
                    <template v-if="kp.videoUrl">
                      <span>·</span>
                      <span>{{ kp.sizeMb.toFixed(1) }} MB</span>
                    </template>
                  </div>
                </div>
                <div class="kp-ops" @click.stop>
                  <a
                    v-if="kp.videoUrl"
                    class="ed-accent-link"
                    :href="api.knowledgeVideoDownloadUrl(course.id, kp.videoUrl, `${course.title}-${kp.title}.mp4`)"
                    :download="`${course.title}-${kp.title}.mp4`"
                    :title="`下载微课视频：${kp.title}（${kp.sizeMb.toFixed(1)} MB）`"
                  >
                    下载微课
                  </a>
                </div>
              </div>
              <div v-if="kp.mergedPoints && kp.mergedPoints.length > 1" class="kp-merged">
                <span class="kp-merged-lbl num">
                  合并微课<template v-if="hasAnyVideo || kp.videoUrl"> · 共 {{ formatDuration(kp.videoSeconds || kp.seconds) }}</template> · 含 {{ kp.mergedPoints.length }} 个知识点：
                </span>
                <span v-for="pt in kp.mergedPoints" :key="pt" class="chip chip--outline" :title="pt">
                  {{ pt }}
                </span>
              </div>
            </div>
          </div>
        </section>

        <!-- 5. 分页明细（无框通栏表格，含缩略图悬停预览与点击大图校对分类） -->
        <section id="sec-pages" class="ed-sec" data-check="pages">
          <div class="sec-head">
            <h3>分页明细</h3>
            <div class="sec-head-right">
              <span class="sec-hint num">共 {{ detail?.pageRows?.length ?? course.pages }} 页 · 悬停缩略图看画面，双击行编辑讲稿</span>
              <el-button
                v-if="previewRows.some((r) => r.imageUrl)"
                size="small"
                text
                type="primary"
                @click="openSlidePreview(previewRows[0].index)"
              >
                <AppIcon name="eye" :size="13" /> 逐页预览校对
              </el-button>
            </div>
          </div>
          <el-table
            v-loading="detailLoading && !(detail?.pageRows?.length)"
            :data="detail?.pageRows ?? []"
            size="small"
            class="ed-table"
            style="width: 100%"
            @row-dblclick="onPageRowDblClick"
          >
            <el-table-column prop="index" label="页" width="46" />
            <el-table-column label="画面" width="84" column-key="thumb">
              <template #default="{ row }">
                <div class="thumb-cell" @click.stop @dblclick.stop>
                  <el-popover
                    v-if="row.imageUrl"
                    trigger="hover"
                    placement="right"
                    :show-after="120"
                    :hide-after="40"
                    :width="368"
                    popper-class="slide-thumb-popover"
                  >
                    <template #reference>
                      <button
                        type="button"
                        class="pg-thumb-btn"
                        :aria-label="`预览第 ${row.index} 页画面`"
                        @click="openSlidePreview(row.index)"
                      >
                        <img :src="fileUrl(row.imageUrl)" :alt="`第 ${row.index} 页`" loading="lazy" />
                      </button>
                    </template>
                    <div class="thumb-pop">
                      <img :src="fileUrl(row.imageUrl)" :alt="`第 ${row.index} 页`" class="thumb-pop-img" />
                      <div class="thumb-pop-meta">
                        <span class="thumb-pop-pg num">第 {{ row.index }} 页</span>
                        <span class="thumb-pop-topic">{{ row.topic || '点击缩略图进入大图校对分类' }}</span>
                      </div>
                    </div>
                  </el-popover>
                  <span v-else class="pg-thumb-empty">无图</span>
                </div>
              </template>
            </el-table-column>
            <el-table-column label="页面分类" width="132" column-key="kind">
              <template #default="{ row }">
                <div class="kind-cell" @click.stop @dblclick.stop>
                  <el-select
                    :model-value="row.pageKind || 'content'"
                    size="small"
                    class="kind-select"
                    :class="{ 'kind-select--accent': row.pageKind && row.pageKind !== 'content' }"
                    :disabled="savingKindPage === row.index"
                    aria-label="修改页面分类"
                    @change="(val: SlidePageKind) => changePageKind(row.index, val)"
                  >
                    <el-option v-for="opt in PAGE_KIND_OPTIONS" :key="opt.value" :label="opt.label" :value="opt.value" />
                  </el-select>
                </div>
              </template>
            </el-table-column>
            <el-table-column prop="chars" label="字数" width="66" />
            <el-table-column prop="budget" label="字数上限" width="80" />
            <el-table-column v-if="hasAnyVideo" label="时长" width="68">
              <template #default="{ row }">{{ formatDuration(row.seconds) }}</template>
            </el-table-column>
            <el-table-column label="状态" width="144">
              <template #default="{ row }">
                <span class="cell-chips">
                  <span v-if="row.error" class="chip chip--danger" :title="row.error">生成失败</span>
                  <span v-else-if="reviewPageSet.has(row.index)" class="chip chip--warn" title="该页存在需人工复核的条目，双击行进入编辑页查看">待复核</span>
                  <span v-else-if="row.severe" class="chip chip--warn">超出 10% 以上</span>
                  <span v-else-if="row.over" class="chip chip--outline" title="超出字数上限 10% 以内，生成流程不做压缩">略超</span>
                  <span v-else class="chip chip--ok">正常</span>
                  <span v-if="row.usedVision" class="chip chip--outline">图像识别</span>
                </span>
              </template>
            </el-table-column>
            <el-table-column prop="topic" label="主题" min-width="140" show-overflow-tooltip />
          </el-table>
        </section>
      </article>
    </div>

    <!-- 右侧隐形书签刻度（平时仅细横线，悬停平滑展开本章大纲） -->
    <nav class="editorial-minimap" aria-label="本章大纲">
      <div class="minimap-panel">
        <div class="minimap-title">本章大纲</div>
        <button
          v-for="s in outlineSections"
          :key="s.id"
          type="button"
          class="minimap-link"
          :class="{ on: activeSection === s.id }"
          @click="scrollToSection(s.id)"
        >
          {{ s.label }}
        </button>
      </div>
      <div class="minimap-dashes" aria-hidden="true">
        <span
          v-for="s in outlineSections"
          :key="s.id"
          class="minimap-dash"
          :class="{ on: activeSection === s.id }"
        />
      </div>
    </nav>

    <VoiceCloneDialog v-model="cloneOpen" @created="onVoiceCloned" />

    <!-- PPT 大图预览与快捷分类校对弹窗 -->
    <el-dialog
      v-model="previewOpen"
      width="min(800px, 92vw)"
      append-to-body
      class="slide-preview-dialog"
      :show-close="true"
    >
      <template #header>
        <div v-if="previewRow" class="sp-head">
          <span class="sp-pg num">第 {{ previewRow.index }} / {{ previewRows.length }} 页</span>
          <span class="sp-topic" :title="previewRow.topic">{{ previewRow.topic || '页面预览与分类校对' }}</span>
          <el-button
            size="small"
            text
            type="primary"
            class="sp-edit-link"
            @click="previewOpen = false; openPage(previewRow.index)"
          >
            编辑讲稿 →
          </el-button>
        </div>
      </template>

      <div v-if="previewRow" class="sp-body">
        <div class="sp-stage">
          <button
            type="button"
            class="sp-nav sp-nav--prev"
            :disabled="previewPos <= 0"
            aria-label="上一页"
            @click="stepSlidePreview(-1)"
          >
            <AppIcon name="chevron-left" :size="18" />
          </button>
          <img
            v-if="previewRow.imageUrl"
            :src="fileUrl(previewRow.imageUrl)"
            :alt="`第 ${previewRow.index} 页`"
            class="sp-img"
          />
          <div v-else class="sp-empty">本页暂无渲染画面</div>
          <button
            type="button"
            class="sp-nav sp-nav--next"
            :disabled="previewPos < 0 || previewPos >= previewRows.length - 1"
            aria-label="下一页"
            @click="stepSlidePreview(1)"
          >
            <AppIcon name="chevron-right" :size="18" />
          </button>
        </div>

        <div class="sp-bar">
          <div class="sp-kind-group" role="radiogroup" aria-label="选择页面分类">
            <span class="sp-kind-lbl">页面分类</span>
            <button
              v-for="opt in PAGE_KIND_OPTIONS"
              :key="opt.value"
              type="button"
              role="radio"
              class="sp-kind-pill"
              :class="{ on: (previewRow.pageKind || 'content') === opt.value }"
              :aria-checked="(previewRow.pageKind || 'content') === opt.value"
              :disabled="savingKindPage === previewRow.index"
              @click="changePageKind(previewRow.index, opt.value)"
            >
              {{ opt.label }}
            </button>
          </div>
          <div class="sp-meta num">
            <span>讲稿 {{ previewRow.chars }} / {{ previewRow.budget }} 字</span>
            <span v-if="previewRow.severe" class="chip chip--warn">超出 10% 以上</span>
            <span v-else-if="previewRow.over" class="chip chip--outline">略超</span>
            <span v-else class="chip chip--ok">正常</span>
          </div>
        </div>
      </div>
    </el-dialog>
  </div>
</template>

<style scoped>
/* ============================================================================
 * 方案二 + A：无框单栏教案长卷 + 右侧悬停刻度 + 底部浅色磨砂悬浮胶囊
 * ==========================================================================*/

.editorial-wrap {
  position: relative;
  flex: 1;
  min-height: 0;
  height: 100%;
  display: flex;
  flex-direction: column;
  background: var(--bg-app);
}

.editorial-scroll {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding: 0 28px;
}

.editorial-doc {
  max-width: 920px;
  width: 100%;
  margin: 0 auto;
  padding: 30px 0 64px;
  display: flex;
  flex-direction: column;
  gap: 0;
}

/* ---------------------------------------------------------- 杂志式章节头 */

.course-head {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.head-eyebrow {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  font-size: var(--fs-xs);
}

.eyebrow-tag {
  color: var(--accent);
  font-weight: 700;
  letter-spacing: 0.04em;
}

.eyebrow-sep {
  color: var(--text-3);
}

.eyebrow-ok {
  color: var(--ok);
  font-weight: 600;
}

.eyebrow-muted {
  color: var(--text-3);
}

.eyebrow-warn {
  padding: 0;
  border: 0;
  background: transparent;
  color: var(--warn);
  font-size: var(--fs-xs);
  font-weight: 600;
  cursor: pointer;
}

.eyebrow-warn:hover {
  text-decoration: underline;
}

.head-title-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  flex-wrap: wrap;
}

.head-title-row h2 {
  margin: 0;
  flex: 1 1 260px;
  font-family: var(--font-serif);
  font-size: 28px;
  font-weight: 600;
  line-height: 1.28;
  letter-spacing: -0.02em;
  color: var(--text-1);
  overflow-wrap: anywhere;
}

.head-cta {
  flex: 0 0 auto;
}

.head-source {
  margin: 0;
  color: var(--text-3);
  font-size: var(--fs-xs);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

/* 4 列开放数据带（零卡片套框，仅上下 1px 建筑细线与内部轻竖线；无视频时自动 3 列） */
.stats {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 16px 20px;
  margin-top: 14px;
  padding: 20px 0;
  border-top: 1px solid var(--border);
  border-bottom: 1px solid var(--border);
  background: transparent;
  align-items: start;
}

.stats--3 {
  grid-template-columns: repeat(3, minmax(0, 1fr));
}

.kp-main--clickable {
  cursor: pointer;
}

.kind-cell {
  display: inline-flex;
  align-items: center;
}

.kind-select {
  width: 108px;
}

.kind-select :deep(.el-select__wrapper) {
  min-height: 24px;
  padding: 1px 8px;
  border-radius: var(--r-pill);
  font-size: 11px;
  box-shadow: 0 0 0 1px var(--border) inset;
  background: var(--bg-surface);
}

.kind-select--accent :deep(.el-select__wrapper) {
  box-shadow: 0 0 0 1px color-mix(in srgb, var(--accent) 40%, transparent) inset;
  background: var(--accent-weak);
  color: var(--accent);
}

.kind-select--accent :deep(.el-select__selected-item) {
  color: var(--accent);
  font-weight: 500;
}

.metric {
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 5px;
}

.metric + .metric {
  padding-left: 20px;
  border-left: 1px solid var(--border);
}

.metric-label {
  font-size: var(--fs-xs);
  color: var(--text-3);
  font-weight: 500;
}

.metric-val {
  font-family: var(--font-serif);
  font-size: 25px;
  font-weight: 600;
  line-height: 1.15;
  letter-spacing: -0.02em;
  color: var(--text-1);
}

.metric-sub {
  font-size: var(--fs-xs);
  color: var(--text-3);
  line-height: 1.45;
  overflow-wrap: anywhere;
}

.metric-sub.is-ok {
  color: var(--ok);
  font-weight: 500;
}

.metric-sub.is-warn {
  color: var(--warn);
  font-weight: 500;
}

@media (max-width: 900px) {
  .stats {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
  .metric:nth-child(odd) {
    padding-left: 0;
    border-left: 0;
  }
}

/* ---------------------------------------------------------- 开放式建筑章节区块（去卡片化） */

.ed-sec {
  display: flex;
  flex-direction: column;
  gap: 14px;
  padding: 24px 0;
  border-bottom: 1px solid var(--border);
  background: transparent;
  scroll-margin-top: 24px;
}

.ed-sec:last-child {
  border-bottom: 0;
}

.sec-head {
  display: flex;
  align-items: baseline;
  flex-wrap: wrap;
  gap: 8px 12px;
}

.sec-head h3 {
  margin: 0;
  font-size: var(--fs-emph);
  font-weight: 600;
  color: var(--text-1);
  flex: 0 0 auto;
}

.sec-hint {
  color: var(--text-3);
  font-size: var(--fs-xs);
  min-width: 0;
  line-height: 1.5;
  overflow-wrap: anywhere;
}

.sec-hint.mono {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  max-width: 480px;
}

.sec-spacer {
  flex: 1;
}

.ed-link-primary {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  color: var(--accent);
  font-size: var(--fs-xs);
  font-weight: 600;
  text-decoration: none;
  white-space: nowrap;
}

.ed-link-primary:hover {
  text-decoration: underline;
}

.setup-nudge {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-top: 16px;
  padding: 11px 14px;
  border: 1px solid color-mix(in srgb, var(--warn) 28%, var(--border));
  border-radius: var(--r-btn);
  background: var(--warn-weak);
  color: var(--text-1);
  font-size: var(--fs-md);
}

.nudge-ico {
  flex: 0 0 auto;
  color: var(--warn);
}

.setup-nudge span {
  flex: 1;
}

.failed-nudge {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-top: 16px;
  padding: 11px 14px;
  border: 1px solid color-mix(in srgb, var(--danger) 28%, var(--border));
  border-radius: var(--r-btn);
  background: var(--danger-weak);
  color: var(--text-1);
  font-size: var(--fs-md);
}

.failed-nudge-ico {
  flex: 0 0 auto;
  color: var(--danger, #dc2626);
}

.failed-nudge-body {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.failed-nudge-body b {
  color: var(--danger, #dc2626);
  font-weight: 600;
}

.failed-nudge-reason {
  font-size: var(--fs-xs);
  color: var(--text-2);
  word-break: break-all;
}

.failed-nudge-actions {
  flex: 0 0 auto;
  display: flex;
  align-items: center;
  gap: 8px;
}

/* ---------------------------------------------------------- 生成任务与参数 */

.gen-scope {
  display: inline-flex;
  align-items: center;
  padding: 2px;
  border: 1px solid var(--border);
  border-radius: var(--r-btn);
  background: var(--bg-subtle);
  gap: 2px;
}

.gen-scope-btn {
  min-height: 24px;
  padding: 0 10px;
  border: 0;
  border-radius: calc(var(--r-btn) - 2px);
  background: transparent;
  color: var(--text-2);
  font-size: var(--fs-xs);
  font-weight: 500;
  font-variant-numeric: tabular-nums;
  cursor: pointer;
  user-select: none;
  transition: background-color var(--dur-fast), color var(--dur-fast);
}

.gen-scope-btn:hover {
  color: var(--text-1);
}

.gen-scope-btn.on {
  background: var(--bg-elevated);
  color: var(--text-1);
  box-shadow: 0 1px 2px color-mix(in srgb, var(--text-1) 8%, transparent);
}

.gen-row {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.gen-row :deep(.el-button + .el-button) {
  margin-left: 0;
}

.gen-row .paid {
  margin-left: 3px;
  padding: 0;
  border: 0;
  background: transparent;
  color: inherit;
  opacity: 0.82;
  font-size: 11px;
  font-weight: 500;
  font-style: normal;
  line-height: 1;
}

.gen-row :deep(.el-button--primary.is-plain) .paid {
  color: var(--text-3);
  opacity: 1;
}

.gen-row :deep(.el-button--primary.is-plain:hover) .paid {
  color: var(--text-2);
}

.params-toggle {
  margin-left: auto;
  flex: 0 0 auto;
  min-height: var(--h-ctl-sm);
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 0 11px;
  border: 1px solid var(--btn-border);
  border-radius: var(--r-btn);
  background: var(--btn-bg);
  box-shadow: var(--shadow-btn);
  color: var(--text-2);
  font-size: var(--fs-xs);
  font-weight: 600;
  line-height: 1;
  white-space: nowrap;
  cursor: pointer;
  transition: background-color var(--dur-fast), color var(--dur-fast), border-color var(--dur-fast), box-shadow var(--dur-fast);
}

.params-toggle:hover {
  color: var(--text-1);
  background: var(--btn-hover-bg);
  border-color: var(--btn-hover-border);
  box-shadow: var(--shadow-btn-hover);
}

.params-toggle.on {
  background: var(--accent-weak);
  border-color: color-mix(in srgb, var(--accent) 36%, transparent);
  color: var(--accent);
}

.gen-tray {
  padding: 14px 16px;
  border: 1px solid var(--border);
  border-radius: var(--r-panel);
  background: var(--bg-elevated);
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.gen-form {
  display: flex;
  align-items: center;
  gap: 8px 14px;
  flex-wrap: wrap;
}

.gf-pair {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  white-space: nowrap;
  flex: 0 0 auto;
}

.gf-lbl,
.gf-unit {
  color: var(--text-2);
  font-size: var(--fs-sm);
}

.gf-selected {
  display: block;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.voice-default-btn,
.voice-clone-btn {
  padding: 0 6px;
  margin-left: 0;
}

.voice-clone-btn :deep(span) {
  display: inline-flex;
  align-items: center;
  gap: 3px;
}

.voice-opt-tags {
  display: inline-flex;
  align-items: center;
  gap: 4px;
}

.voice-opt-clone {
  font-size: 11px;
  padding: 0 5px;
  line-height: 17px;
  border-radius: var(--r-chip);
  background: var(--accent-weak);
  color: var(--accent);
  font-weight: 600;
}

.gf-checks {
  display: inline-flex;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
}

.gen-micro-text {
  margin: 0;
  padding-top: 8px;
  border-top: 1px dashed var(--border);
  color: var(--text-3);
  font-size: var(--fs-xs);
  line-height: 1.5;
}

.job-live {
  padding: 12px 14px;
  border: 1px solid color-mix(in srgb, var(--accent) 26%, var(--border));
  background: var(--accent-weak);
  border-radius: var(--r-btn);
}

.job-head {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-bottom: 8px;
  font-size: var(--fs-sm);
  color: var(--text-2);
}

.job-head .spacer {
  flex: 1;
}

.job-note {
  margin: 6px 0 0;
  color: var(--text-2);
  font-size: var(--fs-sm);
  line-height: 1.6;
}

.job-list {
  border-top: 1px solid var(--border);
}

.job {
  display: flex;
  align-items: center;
  gap: 10px;
  width: 100%;
  padding: 9px 6px;
  border: 0;
  border-bottom: 1px solid var(--border);
  background: transparent;
  text-align: left;
  cursor: pointer;
  color: var(--text-2);
  font-size: var(--fs-sm);
  transition: background-color var(--dur-fast);
}

.job:last-of-type {
  border-bottom: 0;
}

.job:hover {
  background: var(--bg-elevated);
}

.job:hover .jt {
  color: var(--accent);
}

.job .jt {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-weight: 600;
  color: var(--text-1);
}

.job-log {
  margin: 8px 0;
  max-height: 240px;
  overflow: auto;
  padding: 10px 12px;
  border: 1px solid var(--border);
  border-radius: var(--r-btn);
  background: var(--bg-elevated);
  color: var(--text-2);
  font-family: var(--font-mono, ui-monospace, monospace);
  font-size: var(--fs-xs);
  line-height: 1.7;
  white-space: pre-wrap;
}

.jobs-more {
  display: block;
  width: 100%;
  padding: 8px 6px 2px;
  border: 0;
  background: transparent;
  color: var(--text-3);
  font-size: var(--fs-xs);
  text-align: center;
  cursor: pointer;
}

.jobs-more:hover {
  color: var(--accent);
}

/* ---------------------------------------------------------- 知识点与微课（播客行流） */

.kp-list {
  display: flex;
  flex-direction: column;
}

.kp-item {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 13px 6px;
  border-bottom: 1px solid var(--border);
  transition: background-color var(--dur-fast);
}

.kp-item:hover {
  background: var(--bg-elevated);
}

.kp-main {
  display: flex;
  align-items: center;
  gap: 12px;
}

.kp-play-dot {
  flex: 0 0 auto;
  width: 28px;
  height: 28px;
  display: grid;
  place-items: center;
  padding: 0;
  border: 1px solid var(--border-strong);
  border-radius: 50%;
  background: var(--bg-surface);
  color: var(--text-1);
  cursor: pointer;
  transition: background-color var(--dur-fast), border-color var(--dur-fast), color var(--dur-fast), transform var(--dur-fast);
}

.kp-play-dot:hover {
  background: var(--accent-btn-bg);
  border-color: var(--accent-btn-bg);
  color: var(--accent-btn-text);
  transform: scale(1.04);
}

.kp-info {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 3px;
}

.kp-title-line {
  display: flex;
  align-items: baseline;
  flex-wrap: wrap;
  gap: 6px 10px;
}

.kp-title {
  font-size: var(--fs-md);
  font-weight: 600;
  color: var(--text-1);
  overflow-wrap: anywhere;
}

.kp-sec {
  font-size: var(--fs-xs);
  color: var(--text-3);
  max-width: 220px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.kp-meta {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: var(--fs-xs);
  color: var(--text-3);
}

.kp-ops {
  flex: 0 0 auto;
  display: inline-flex;
  align-items: center;
  gap: 14px;
}

.ed-text-btn {
  padding: 0;
  border: 0;
  background: transparent;
  color: var(--text-2);
  font-size: var(--fs-xs);
  font-weight: 500;
  cursor: pointer;
  white-space: nowrap;
}

.ed-text-btn:hover {
  color: var(--text-1);
}

.ed-accent-link {
  display: inline-flex;
  align-items: center;
  height: 26px;
  padding: 0 10px;
  border: 1px solid var(--btn-border);
  border-radius: var(--r-btn);
  background: var(--btn-bg);
  color: var(--text-1);
  font-size: var(--fs-xs);
  font-weight: 500;
  text-decoration: none;
  white-space: nowrap;
  transition: background-color var(--dur-fast), border-color var(--dur-fast), color var(--dur-fast);
}

.ed-accent-link:hover {
  background: var(--btn-hover-bg);
  border-color: var(--btn-hover-border);
  color: var(--text-1);
  text-decoration: none;
}

.kp-merged {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 5px 6px;
  padding-left: 40px;
  font-size: var(--fs-xs);
}

.kp-merged-lbl {
  color: var(--text-3);
}

.kp-merged .chip {
  max-width: 100%;
  white-space: normal;
  line-height: 1.4;
}

/* ---------------------------------------------------------- 时长分配 */

.pacing-rows {
  display: grid;
  grid-template-columns: minmax(100px, max-content) minmax(120px, 1fr) max-content 46px;
  column-gap: 14px;
}

.pacing-rows > :deep(.row) {
  grid-column: 1 / -1;
  display: grid;
  grid-template-columns: subgrid;
}

/* ---------------------------------------------------------- 输出文件（扁平双列菜单） */

.arts {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  column-gap: 32px;
}

@media (max-width: 720px) {
  .arts {
    grid-template-columns: minmax(0, 1fr);
  }
}

.art {
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: 4px 0;
  font-size: var(--fs-md);
}

.art + .art {
  padding-left: 28px;
  border-left: 1px solid var(--border);
}

@media (max-width: 720px) {
  .art + .art {
    padding-left: 0;
    padding-top: 16px;
    border-left: 0;
    border-top: 1px solid var(--border);
  }
}

.art-top {
  display: flex;
  align-items: center;
  gap: 8px;
}

.art-name {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  flex: 0 0 auto;
  white-space: nowrap;
}

.art .an {
  font-weight: 600;
  color: var(--text-1);
}

.art .ad {
  margin-left: auto;
  min-width: 0;
  color: var(--text-3);
  font-size: var(--fs-xs);
  text-align: right;
  overflow-wrap: anywhere;
}

.art-ops {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px 8px;
}

.exp {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  max-width: 100%;
  height: var(--h-ctl-sm);
  padding: 0 11px;
  border: 1px solid var(--btn-border);
  border-radius: var(--r-btn);
  background: var(--btn-bg);
  color: var(--text-1);
  font-size: var(--fs-xs);
  font-weight: 500;
  text-decoration: none;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  transition: background-color var(--dur-fast), border-color var(--dur-fast), color var(--dur-fast);
}

.exp:hover {
  background: var(--btn-hover-bg);
  border-color: var(--btn-hover-border);
  color: var(--text-1);
  text-decoration: none;
}

.exp--primary {
  border-color: var(--btn-border);
  background: var(--btn-bg);
  color: var(--text-1);
  font-weight: 500;
}

.exp--primary:hover {
  background: var(--btn-hover-bg);
  border-color: var(--btn-hover-border);
  color: var(--accent);
  text-decoration: none;
}

/* ---------------------------------------------------------- 需关注 / 已复核 */

.issue-groups {
  display: flex;
  flex-direction: column;
  gap: 18px;
}

.issue-group {
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.ig-head {
  display: flex;
  align-items: center;
  gap: 8px;
  padding-bottom: 6px;
}

.ig-head .chip {
  display: inline-flex;
  align-items: center;
  gap: 4px;
}

.ig-count {
  flex: 1;
  color: var(--text-3);
  font-size: var(--fs-sm);
}

.issues {
  display: flex;
  flex-direction: column;
  border-top: 1px solid var(--border);
}

.issue-row {
  display: flex;
  align-items: center;
  gap: 6px;
  border-bottom: 1px solid var(--border);
}

.issue-row .issue {
  flex: 1;
  min-width: 0;
}

.issue {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 9px 6px;
  border: 0;
  background: transparent;
  text-align: left;
  cursor: pointer;
  color: var(--text-2);
  font-size: var(--fs-md);
  transition: background-color var(--dur-fast), color var(--dur-fast);
}

.issue:hover {
  background: var(--bg-elevated);
  color: var(--text-1);
}

.issue .p {
  font-weight: 600;
  color: var(--text-1);
  white-space: nowrap;
}

.issue .t {
  flex: 1;
  min-width: 0;
  color: var(--text-3);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.issue.more {
  justify-content: center;
  color: var(--text-3);
  font-size: var(--fs-xs);
}

.resolved-block {
  margin-top: 10px;
  padding-top: 10px;
  border-top: 1px dashed var(--border);
}

.resolved-head {
  font-size: var(--fs-xs);
  font-weight: 600;
  color: var(--text-3);
  margin-bottom: 4px;
}

.flag {
  display: flex;
  align-items: center;
  gap: 8px;
  width: 100%;
  border-bottom: 1px solid var(--border);
}

.flag:last-child {
  border-bottom: 0;
}

.flag-main {
  flex: 1;
  min-width: 0;
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 9px 4px;
  border: 0;
  background: transparent;
  text-align: left;
  cursor: pointer;
  color: var(--text-2);
  font-size: var(--fs-md);
}

.flag-main:hover .p {
  color: var(--accent);
}

.flag .chip,
.flag .p,
.flag .muted {
  flex: 0 0 auto;
  white-space: nowrap;
}

.flag .t {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--text-2);
  font-size: var(--fs-sm);
}

/* ---------------------------------------------------------- 分页明细无框表 */

.ed-table {
  --el-table-bg-color: transparent;
  --el-table-tr-bg-color: transparent;
  --el-table-header-bg-color: transparent;
  --el-table-row-hover-bg-color: var(--bg-elevated);
}

[data-check='pages'] :deep(.el-table__body tr) {
  cursor: pointer;
}

.cell-chips {
  display: inline-flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 4px;
}

.sec-head-right {
  display: inline-flex;
  align-items: center;
  gap: 10px;
}

.thumb-cell {
  display: inline-flex;
  align-items: center;
}

.pg-thumb-btn {
  display: block;
  width: 60px;
  height: 36px;
  padding: 0;
  border: 1px solid var(--border);
  border-radius: 5px;
  background: var(--bg-elevated);
  overflow: hidden;
  cursor: zoom-in;
  transition: border-color var(--dur-fast), transform var(--dur-fast), box-shadow var(--dur-fast);
}

.pg-thumb-btn:hover {
  border-color: var(--accent);
  box-shadow: 0 2px 8px color-mix(in srgb, var(--accent) 18%, transparent);
  transform: scale(1.04);
}

.pg-thumb-btn img {
  display: block;
  width: 100%;
  height: 100%;
  object-fit: cover;
}

.pg-thumb-empty {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 60px;
  height: 36px;
  border: 1px dashed var(--border);
  border-radius: 5px;
  font-size: 10px;
  color: var(--text-3);
}

.thumb-pop {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.thumb-pop-img {
  display: block;
  width: 100%;
  max-height: 240px;
  object-fit: contain;
  border-radius: 6px;
  border: 1px solid var(--border);
  background: var(--bg-elevated);
}

.thumb-pop-meta {
  display: flex;
  align-items: baseline;
  gap: 8px;
  font-size: 12px;
  line-height: 1.4;
}

.thumb-pop-pg {
  flex: 0 0 auto;
  font-weight: 600;
  color: var(--text-1);
}

.thumb-pop-topic {
  flex: 1;
  min-width: 0;
  color: var(--text-3);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.sp-head {
  display: flex;
  align-items: center;
  gap: 10px;
  padding-right: 24px;
  min-width: 0;
}

.sp-pg {
  flex: 0 0 auto;
  font-weight: 700;
  font-size: var(--fs-sm);
  color: var(--text-1);
}

.sp-topic {
  flex: 1;
  min-width: 0;
  font-size: var(--fs-sm);
  color: var(--text-2);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.sp-edit-link {
  flex: 0 0 auto;
}

.sp-body {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.sp-stage {
  position: relative;
  display: flex;
  align-items: center;
  justify-content: center;
  min-height: 320px;
  padding: 12px 48px;
  border: 1px solid var(--border);
  border-radius: 10px;
  background: var(--bg-elevated);
}

.sp-img {
  display: block;
  max-width: 100%;
  max-height: 56vh;
  object-fit: contain;
  border-radius: 6px;
  box-shadow: var(--shadow-1);
}

.sp-empty {
  color: var(--text-3);
  font-size: var(--fs-sm);
}

.sp-nav {
  position: absolute;
  top: 50%;
  transform: translateY(-50%);
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 34px;
  height: 34px;
  border: 1px solid var(--border);
  border-radius: 50%;
  background: var(--bg-surface);
  color: var(--text-1);
  cursor: pointer;
  transition: border-color var(--dur-fast), background-color var(--dur-fast), opacity var(--dur-fast);
}

.sp-nav--prev {
  left: 10px;
}

.sp-nav--next {
  right: 10px;
}

.sp-nav:hover:not(:disabled) {
  border-color: var(--accent);
  color: var(--accent);
}

.sp-nav:disabled {
  opacity: 0.32;
  cursor: default;
}

.sp-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 10px 14px;
  padding-top: 2px;
}

.sp-kind-group {
  display: inline-flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
}

.sp-kind-lbl {
  font-size: var(--fs-xs);
  color: var(--text-3);
  margin-right: 2px;
}

.sp-kind-pill {
  padding: 5px 12px;
  border: 1px solid var(--border);
  border-radius: var(--r-pill);
  background: var(--bg-surface);
  color: var(--text-2);
  font-size: 12px;
  font-weight: 500;
  cursor: pointer;
  transition: border-color var(--dur-fast), background-color var(--dur-fast), color var(--dur-fast);
}

.sp-kind-pill:hover:not(:disabled) {
  border-color: color-mix(in srgb, var(--accent) 45%, transparent);
  color: var(--text-1);
}

.sp-kind-pill.on {
  border-color: var(--accent);
  background: var(--accent-weak);
  color: var(--accent);
  font-weight: 600;
}

.sp-kind-pill:disabled {
  opacity: 0.55;
  cursor: wait;
}

.sp-meta {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  font-size: var(--fs-xs);
  color: var(--text-2);
}

.tip {
  margin: 4px 0 0;
  color: var(--text-3);
  font-size: var(--fs-sm);
}

/* ---------------------------------------------------------- 右侧隐形悬停书签刻度 */

.editorial-minimap {
  position: absolute;
  right: 16px;
  top: 50%;
  transform: translateY(-50%);
  z-index: 25;
  display: flex;
  align-items: center;
}

@media (max-width: 1120px) {
  .editorial-minimap {
    display: none;
  }
}

.minimap-panel {
  margin-right: 10px;
  padding: 10px 12px;
  border: 1px solid var(--border);
  border-radius: 12px;
  background: color-mix(in srgb, var(--bg-surface) 95%, transparent);
  backdrop-filter: blur(12px);
  box-shadow: var(--shadow-2);
  display: flex;
  flex-direction: column;
  gap: 4px;
  opacity: 0;
  pointer-events: none;
  transform: translateX(6px);
  transition: opacity 150ms ease, transform 150ms ease;
}

.editorial-minimap:hover .minimap-panel,
.editorial-minimap:focus-within .minimap-panel {
  opacity: 1;
  pointer-events: auto;
  transform: translateX(0);
}

.minimap-title {
  padding: 0 6px 4px;
  font-size: 11px;
  font-weight: 700;
  color: var(--text-3);
  white-space: nowrap;
}

.minimap-link {
  padding: 4px 8px;
  border: 0;
  border-radius: 6px;
  background: transparent;
  color: var(--text-2);
  font-size: var(--fs-xs);
  text-align: left;
  white-space: nowrap;
  cursor: pointer;
  transition: background-color var(--dur-fast), color var(--dur-fast);
}

.minimap-link:hover {
  background: var(--bg-subtle);
  color: var(--text-1);
}

.minimap-link.on {
  color: var(--accent);
  font-weight: 600;
}

.minimap-dashes {
  display: flex;
  flex-direction: column;
  align-items: flex-end;
  gap: 10px;
  padding: 12px 6px 12px 14px;
  cursor: pointer;
}

.minimap-dash {
  width: 14px;
  height: 2px;
  border-radius: 999px;
  background: var(--border-strong);
  transition: width var(--dur-fast), background-color var(--dur-fast);
}

:global(.dark) .minimap-dash {
  background: rgba(255, 255, 255, 0.28);
}

.minimap-dash.on {
  width: 22px;
  background: var(--accent);
}
.gen-tray .gen-form > .gf-pair:first-child .gf-lbl {
  min-width: 56px;
}

.voice-default-tag {
  display: inline-flex;
  align-items: center;
  padding: 0 6px;
  height: 22px;
  border-radius: var(--r-pill);
  background: var(--bg-subtle);
  color: var(--text-3);
  font-size: 11px;
  font-weight: 500;
  white-space: nowrap;
}
</style>
