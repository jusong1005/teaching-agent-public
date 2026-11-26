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
import ProgressRow from '@/components/ProgressRow.vue'
import SectionCard from '@/components/SectionCard.vue'
import StatCard from '@/components/StatCard.vue'
import StatusDot from '@/components/StatusDot.vue'
import VoicePreviewButton from '@/components/VoicePreviewButton.vue'
import { rememberPage } from '@/components/course/SlidesPane.vue'
import { ApiError, api, fileUrl, type JobKind, type SectionLevel } from '@/api/client'
import { chapterNumberOf, formatCount, formatDuration, pageRanges, sectionLevelLabel, stripSectionPrefix } from '@/lib/format'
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
const hasSplitPoints = computed(() =>
  Boolean(detail.value?.knowledge?.sections?.some((s) => s.points.some((p) => p.pages.length > 0))),
)

const kpVideosCount = computed(
  () => (course.value?.artifacts.knowledgeVideos ?? 0) || (detail.value?.knowledgeVideos?.length ?? 0),
)
const kpVideosMb = computed(() => {
  const fromArtifacts = course.value?.artifacts.knowledgeVideosMb
  if (typeof fromArtifacts === 'number' && fromArtifacts > 0) return fromArtifacts
  const list = detail.value?.knowledgeVideos ?? []
  return list.length ? Number(list.reduce((sum, v) => sum + (v.sizeMb || 0), 0).toFixed(1)) : 0
})

/** 产物清单 + 每一项的导出 / 下载入口（壳里落到「导出位置」，浏览器里按浏览器的下载设置） */
const artifacts = computed(() => {
  const c = course.value
  const a = c?.artifacts
  if (!c || !a) return []
  const kpCount = kpVideosCount.value
  const kpMb = kpVideosMb.value
  const hasAnyVideo = Boolean(a.video || kpCount > 0)
  const videoParts: string[] = []
  if (kpCount > 0) videoParts.push(`微课 ${kpCount}段${kpMb ? ` · ${kpMb} MB` : ''}`)
  if (a.video) videoParts.push(`整章 ${a.videoMb} MB`)
  return [
    { name: '讲义', ok: a.notes, detail: `${a.notesDir} 页`, exportKind: a.notesDir ? ('notes' as const) : null },
    { name: '讲稿', ok: a.speech, detail: `${a.speechDir} 页`, exportKind: a.speechDir ? ('script' as const) : null },
    {
      name: '音频',
      ok: a.audio > 0,
      detail: `${a.audio} 段`,
      downloads: a.audio > 0 ? [{ label: '打包下载', href: api.downloadUrl(c.id, 'audio'), title: '打包下载全部音频 (.zip)' }] : [],
    },
    {
      name: '字幕',
      ok: a.subtitles > 0,
      detail: `${a.subtitles} 页${a.srt ? '' : ' · 无字幕文件'}`,
      downloads: a.srt
        ? [
            { label: '下载 SRT', href: api.downloadUrl(c.id, 'srt'), title: '下载 SRT 字幕文件' },
            { label: '下载 VTT', href: api.downloadUrl(c.id, 'vtt'), title: '下载 VTT 字幕文件' },
          ]
        : [],
    },
    {
      name: '分页视频',
      ok: a.clips > 0,
      detail: `${a.clips} 个`,
      downloads: a.clips > 0 ? [{ label: '打包下载', href: api.downloadUrl(c.id, 'clips'), title: '打包下载分页视频 (.zip)' }] : [],
    },
    {
      name: '视频',
      ok: hasAnyVideo,
      detail: videoParts.length ? videoParts.join(' / ') : '未生成',
      downloads: [
        ...(kpCount > 0
          ? [
              {
                label: kpMb ? `一键打包微课 (.zip · ${kpMb} MB)` : '一键打包微课 (.zip)',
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
        ...(a.video || a.clips > 0
          ? [
              {
                label: '按节打包（学习通）',
                href: api.downloadUrl(c.id, 'videos-by-section'),
                title: '按节合并打包下载（适合导入学习通）',
              },
              ...(hasSplitPoints.value
                ? [
                    {
                      label: '按知识点打包',
                      href: api.downloadUrl(c.id, 'videos-by-point'),
                      title: '按知识点打包下载视频 (.zip)',
                    },
                  ]
                : []),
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

/** 后端算的时长账（pacing.json），不是前端自己算的 */
const sectionRows = computed(() =>
  (detail.value?.sections ?? []).map((s) => ({
    label: s.label || (s.section === '未编号' ? '封面与目录' : stripSectionPrefix(s.section)) || '目录/过渡页',
    seconds: s.seconds,
    target: s.target_minutes * 60,
    text: `${s.time} / ${s.target_minutes.toFixed(1)} 分 · ${s.page_count} 页`
      + (s.squeezed && s.budget_ratio ? ` · 时间偏紧（讲义的 ${Math.round(s.budget_ratio * 100)}%）` : ''),
  })),
)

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

async function jumpToSlide(pageNo: number) {
  if (!course.value || !pageNo) return
  rememberPage(course.value.id, pageNo)
  await router.replace({ path: '/courses', query: { ...route.query, tab: 'slides' } })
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

/** 需关注的一页；待复核的带复核项 id，可以就地「标记已复核」 */
interface IssueItem {
  page: number
  text: string
  flagId?: string
}

/** 需要留意的页：真实复核项 + 真实超支，按「要怎么处理」分组。
 *  讲得比字数上限短不算问题：时长是上限，讲稿按内容写，不再凑字数 */
const issueGroups = computed<{ id: string; label: string; tone: string; icon: string; action: string; items: IssueItem[] }[]>(() => {
  const d = detail.value
  if (!d) return []
  const rows = d.pageRows ?? []
  const review = (d.reviewFlags ?? []).map((f) => ({ page: f.page, text: `${f.kind}：${f.detail}`, flagId: f.id }))
  const failed = rows.filter((p) => p.error).map((p) => ({ page: p.index, text: p.error }))
  const severe = rows
    .filter((p) => p.severe)
    .map((p) => ({ page: p.index, text: `超出字数上限 10% 以上（${p.chars}/${p.budget} 字）` }))
  return [
    {
      id: 'failed',
      label: '待处理',
      tone: 'danger',
      icon: 'triangle-alert',
      action: '处理第一页',
      items: failed,
    },
    {
      id: 'review',
      label: '待复核',
      tone: 'warn',
      icon: 'circle-check',
      action: '复核第一页',
      items: review,
    },
    {
      id: 'over',
      label: '超出 10% 以上',
      tone: 'warn',
      icon: 'timer',
      action: '查看第一页',
      items: severe,
    },
  ].filter((g) => g.items.length > 0)
})

const issueTotal = computed(() => issueGroups.value.reduce((sum, g) => sum + g.items.length, 0))
const ISSUE_PREVIEW = 3
const expandedGroup = ref('')

async function markReview(id: string, resolved: boolean) {
  if (!(await live.markReview(id, resolved))) ElMessage.error(`操作失败：${live.error || '未知错误'}`)
}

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
/** 分段下拉里示例编号用的章号：从这一章的名字里认 */
const exampleChapter = computed(() => chapterNumberOf(course.value?.title))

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

/** 主按钮与次要工具分离：概览页只常驻核心生成动作，解析并渲染画面收进「更多操作」，避免视觉拥挤 */
const primaryGenKinds = computed(() => genKinds.value.filter((k) => !['dry-run', 'render'].includes(k.id)))
const extraGenKinds = computed(() => genKinds.value.filter((k) => ['dry-run', 'render'].includes(k.id)))

/** 参数区默认折叠（与讲义编辑器一致），缺少源路径时自动展开 */
const paramsOpen = ref(false)
const showAllJobs = ref(false)

const paramsSummary = computed(() => {
  const voiceName = voiceDisplayName(voice.value)
  const pacing =
    sectionLevel.value === 4
      ? minKpMinutes.value > 0
        ? `每知识点 ${minKpMinutes.value}~${sectionMinutes.value}分`
        : `每知识点 ≤${sectionMinutes.value}分`
      : `目标 ${targetMinutes.value}分`
  return [voiceName, pacing].filter(Boolean).join(' · ')
})

function runExtraKind(kindId: string) {
  const found = extraGenKinds.value.find((k) => k.id === kindId)
  if (found) void startJob(found)
}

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
  if (kind.id === 'notes') return a.notes ? '重新生成讲义与讲稿' : '生成讲义与讲稿'
  if (kind.id === 'media') return hasVideos ? '重新生成音视频' : a.clips ? '继续生成音视频' : '生成音视频'
  if (kind.id === 'tts') return a.audio ? '重新生成音频' : '生成音频'
  if (kind.id === 'video') return hasVideos ? '重新生成视频' : a.clips ? '继续生成视频' : '生成视频'
  return kind.title
}

/** 这门课最近的任务（默认只展示最新 1 条，减少信息噪音；全部记录在「任务」页） */
const courseJobs = computed(() => live.jobs.filter((j) => j.courseId === live.currentId).slice(0, 5))
const visibleJobs = computed(() => (showAllJobs.value ? courseJobs.value : courseJobs.value.slice(0, 1)))

onMounted(() => {
  // 有任务在跑时每 1.5 秒刷一次进度（进度来自进程日志，只能轮询）
  pollTimer = window.setInterval(() => {
    if (live.runningJobs.length) void live.loadJobs()
  }, 1500)
  void focusGenerate()
})

onBeforeUnmount(() => {
  if (pollTimer) window.clearInterval(pollTimer)
  window.clearTimeout(saveSettingsTimer)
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
  if (status === 'running') return 'chip--accent'
  if (status === 'cost-capped' || status === 'stopped' || status === 'interrupted') return 'chip--warn'
  return 'chip--danger'
}

async function startJob(kind: JobKind) {
  if ((kind.id === 'media' || kind.id === 'tts' || kind.id === 'full') && providers.ttsProblem) {
    ElMessage.warning(`${providers.ttsProblem}，请在「设置 → 模型服务 → 模型分配」中配置`)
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
  pendingKind.value = kind.id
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
    payload.ppt = jobPpt.value.trim() || knownSource.value || live.source?.zip || ''
    if (!payload.ppt) {
      ElMessage.warning('请填写课件路径')
      pendingKind.value = ''
      return
    }
    if (String(payload.ppt).toLowerCase().endsWith('.zip')) payload.chapter = jobChapter.value
    // 已经出过图的课用缓存，不需要渲染引擎；一页图都没有（或显式点渲染）时才要先检查渲染引擎
    const rendered = kind.id !== 'render' && live.detail?.pageRows?.some((r) => r.hasImage)
    if (!rendered && !(await ensureRenderer(kind.id, String(payload.ppt)))) {
      pendingKind.value = ''
      return
    }
  }

  if (kind.id === 'notes' || kind.id === 'full') {
    // 按知识点分段不限整章时长，不传
    if (targetMinutes.value && sectionLevel.value !== 4) payload.chapterMinutes = Number(targetMinutes.value)
    if (sectionMinutes.value) payload.sectionMinutes = Number(sectionMinutes.value)
    if (speechRate.value) payload.speechRate = Number(speechRate.value)
    payload.sectionLevel = sectionLevel.value
    payload.qualityCheck = qualityCheck.value
    if (noResume.value) payload.noResume = true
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

  const job = await live.startJob(payload as never)
  pendingKind.value = ''
  if (!job) {
    ElMessage.error(`启动失败：${live.error || '未知错误'}`)
    return
  }
  ElMessage.success(`已开始：${job.title}`)
  watchJobDone(job.id)
}

/** 盯住这一个任务，跑完/失败给一条提示：免费任务七八秒就结束，老师一低头就错过了 */
function watchJobDone(id: string) {
  const timer = window.setInterval(() => {
    const done = live.jobs.find((j) => j.id === id)
    if (!done || done.status === 'running') return
    window.clearInterval(timer)
    if (done.status === 'done') ElMessage.success(`任务完成：${done.title}（${done.elapsedSeconds}s）`)
    else if (done.status === 'failed') ElMessage.error(`任务失败：${done.title}`)
    else ElMessage.warning(`任务已停止：${done.title}${done.note ? `（${done.note}）` : ''}`)
  }, 1500)
  window.setTimeout(() => window.clearInterval(timer), 30 * 60 * 1000)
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

/* ------------------------------------------------------------ 语速 */

/** 声明值与现行标准差多少（同一口径的重复测量差不算"换过口径"） */
const rateGap = computed(() => {
  const declared = course.value?.speechRateDeclared
  const standard = course.value?.speechRateStandard
  if (!declared || !standard) return ''
  const percent = ((declared - standard) / standard) * 100
  if (Math.abs(percent) < 0.5) return '一致'
  return `${percent > 0 ? '+' : ''}${percent.toFixed(1)}%`
})

async function measureSpeechRate() {
  const report = await live.measureSpeechRate()
  if (!report) {
    ElMessage.error(`实测失败：${live.error || '未知错误'}`)
    return
  }
  if (!report.pages) ElMessage.warning(report.notes[0] ?? '暂无可实测的音频')
  else if (report.verdict === 'consistent') ElMessage.success(`实测语速 ${report.effectiveRate} 字/分钟，与设定语速一致（${report.pages} 页）`)
  else ElMessage.warning(`实测语速 ${report.effectiveRate} 字/分钟，与设定语速 ${report.declaredRate} 不一致${report.notes[0] ? `：${report.notes[0]}` : ''}`)
}

function openPage(index: number) {
  if (!live.currentId) return
  void router.push(`/courses/${encodeURIComponent(live.currentId)}/slides/${index}`)
}

defineExpose({ scrollToGenerate })
</script>

<template>
  <div v-if="course" class="stack body">
    <div class="course-head">
      <div class="hero-main">
        <div class="hero-title-row">
          <h2 :title="live.pptNameFor(course.title) ?? course.title">{{ course.title }}</h2>
          <span v-if="(course.artifacts.knowledgeVideos ?? 0) > 0" class="chip chip--ok num">
            微课 {{ course.artifacts.knowledgeVideos }}段
          </span>
          <span v-else-if="course.artifacts.video" class="chip chip--ok">
            已成片
          </span>
          <span v-else-if="!hasPacing" class="chip chip--outline">未生成</span>
        </div>
        <p v-if="sourceName" class="hero-sub muted" :title="knownSource">
          源文件：{{ sourceIsZip ? `${sourceChapterPpt}（${sourceName}）` : sourceName }}
        </p>
      </div>
      <div class="hero-cta">
        <!-- 还没生成过的空壳：别把人送进一个什么都没有的编辑器 -->
        <el-button v-if="course.pages" type="primary" @click="openPage(1)">
          <AppIcon name="pencil" :size="14" /> 编辑讲义
        </el-button>
        <el-button v-else type="primary" @click="scrollToGenerate">
          <AppIcon name="wand" :size="14" /> 前往生成
        </el-button>
      </div>
    </div>

    <div v-if="!providers.hasOwnKey" class="setup-nudge">
        <AppIcon name="info" :size="15" class="nudge-ico" />
        <span>尚未配置 API Key，无法生成</span>
        <el-button size="small" type="primary" @click="router.push('/settings')">前往设置</el-button>
      </div>

      <div class="stats">
        <StatCard
          label="页数"
          :value="String(course.pages)"
          :sub="`${formatCount(course.chars)} 字讲稿`"
          icon="presentation"
        />
        <StatCard
          label="预计时长"
          :value="course.time"
          :sub="hasPacing && course.speechRateOutdated ? '语速标准已更新' : undefined"
          :delta="timeDelta"
          :delta-tone="hasPacing ? (course.chapterOver ? 'warn' : 'ok') : 'muted'"
          icon="timer"
        />
        <StatCard
          label="Token 用量"
          :value="tokenRecorded ? formatCount(totalTokens) : '无记录'"
          :sub="
            tokenRecorded
              ? `${formatCount(course.cost.promptTokens)} 输入 · ${formatCount(course.cost.completionTokens)} 输出`
              : undefined
          "
          icon="cpu"
        />
        <StatCard
          label="质量复核"
          :value="String(issueTotal)"
          :sub="course.usedVision ? `含 ${course.usedVision} 页图像识别` : undefined"
          :delta="issueTotal ? `${issueTotal} 项需关注` : '全部正常'"
          :delta-tone="issueTotal ? 'warn' : 'ok'"
          icon="circle-check"
        />
      </div>

      <!-- 生成：核心动作常驻一行，详细参数默认折叠（与讲义编辑器一致），降低首屏密度 -->
      <div ref="generateEl" class="gen-anchor">
        <SectionCard title="生成">
          <template #actions>
            <el-button size="small" text @click="router.push('/tasks')">全部任务 →</el-button>
          </template>
          <div class="gen-row">
            <el-button
              v-for="kind in primaryGenKinds"
              :key="kind.id"
              size="small"
              :type="kind.id === 'full' ? 'primary' : (isKindPaid(kind) || kind.id === 'video' ? 'primary' : 'default')"
              :plain="kind.id !== 'full' && (isKindPaid(kind) || kind.id === 'video')"
              :loading="live.starting && pendingKind === kind.id"
              :disabled="!!live.activeJob || (kind.id === 'video' && !course.artifacts.audio) || (kind.id === 'media' && (!course.artifacts.speech && !course.artifacts.notes))"
              :title="kindNote(kind)"
              @click="startJob(kind)"
            >
              <AppIcon v-if="kind.id === 'full'" name="film" :size="13" />
              <AppIcon v-else-if="kind.id === 'video' || kind.id === 'media'" name="monitor-play" :size="13" />
              {{ kindLabel(kind) }}<em v-if="isKindPaid(kind)" class="paid">计费</em>
            </el-button>
            <el-dropdown
              v-if="extraGenKinds.length"
              trigger="click"
              :disabled="!!live.activeJob"
              @command="runExtraKind"
            >
              <el-button size="small" :disabled="!!live.activeJob">
                更多操作 <AppIcon name="chevron-down" :size="12" style="margin-left: 3px" />
              </el-button>
              <template #dropdown>
                <el-dropdown-menu>
                  <el-dropdown-item v-for="kind in extraGenKinds" :key="kind.id" :command="kind.id">
                    {{ kindLabel(kind) }}
                  </el-dropdown-item>
                </el-dropdown-menu>
              </template>
            </el-dropdown>
            <button
              type="button"
              class="params-toggle"
              :class="{ on: paramsOpen }"
              :aria-expanded="paramsOpen"
              @click="paramsOpen = !paramsOpen"
            >
              <AppIcon name="sliders" :size="13" />
              <span class="num">参数设置 · {{ paramsSummary }}</span>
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
              <span class="gf-pair">
                <span class="gf-lbl">划分</span>
                <el-select v-model="sectionLevel" size="small" style="width: 136px">
                  <template #label="{ label }">
                    <span class="gf-selected" :title="String(label ?? '')">{{ label }}</span>
                  </template>
                  <el-option :value="2" :label="sectionLevelLabel(2, exampleChapter)" />
                  <el-option :value="3" :label="sectionLevelLabel(3, exampleChapter)" />
                  <el-option :value="4" label="按知识点" />
                </el-select>
              </span>
              <span v-if="sectionLevel !== 4" class="gf-pair">
                <span class="gf-lbl">目标时长</span>
                <el-input-number v-model="targetMinutes" :value-on-clear="45" :min="1" :max="600" size="small" controls-position="right" style="width: 90px" />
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
              <span class="gf-pair">
                <span class="gf-lbl">语速</span>
                <el-input-number v-model="speechRate" :value-on-clear="244" :min="60" :max="600" :step="1" size="small" controls-position="right" style="width: 88px" />
                <span class="gf-unit">字/分</span>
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
                      <span v-if="v.id === providers.defaultVoice" class="voice-opt-default">默认</span>
                    </span>
                  </el-option>
                </el-select>
                <VoicePreviewButton :voice="voice" />
                <span
                  v-if="isDefaultVoice"
                  class="chip chip--outline"
                  title="新建或未单独指定音色的章节默认使用此音色"
                >默认</span>
                <el-button
                  v-else
                  size="small"
                  text
                  type="primary"
                  class="voice-default-btn"
                  :loading="savingDefaultVoice"
                  @click="setAsDefaultVoice"
                >设为默认</el-button>
              </span>
              <span v-else class="chip chip--warn" :title="providers.ttsProblem">未配置语音合成</span>
              <span class="gf-checks">
                <el-checkbox v-model="qualityCheck" size="small">质量检查</el-checkbox>
                <el-checkbox v-model="noResume" size="small" title="忽略已有讲义与讲稿缓存，强制全部重新生成">忽略缓存重算</el-checkbox>
                <el-checkbox v-model="titleBar" size="small" title="在视频画面顶部叠加章节与当前知识点标题条">视频顶部标题条</el-checkbox>
                <el-checkbox
                  v-model="mergeChapterVideo"
                  size="small"
                  title="勾选后除按知识点微课短视频外，额外合并一份整章单文件 video.mp4"
                >
                  合并整章视频
                </el-checkbox>
              </span>
            </div>
            <p class="gen-micro-text">
              <template v-if="minKpMinutes > 0">
                按知识点生成独立短视频：≥{{ minKpMinutes }} 分钟独立成片，不足自动并入同节相邻知识点。
              </template>
              <template v-else>
                按知识点生成独立短视频：不合并短知识点，每个知识点独立成片。
              </template>
            </p>
          </div>
          <!-- 这门课正在跑的 -->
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
          <!-- 别的课在跑：只提示，不挡这门课（不同课程的任务可以同时进行） -->
          <p v-for="j in live.otherJobs" :key="j.id" class="job-note">
            另一门课正在运行：{{ j.courseId }} · {{ j.title }}
            <span v-if="j.progress.total" class="num">{{ j.progress.done ?? 0 }}/{{ j.progress.total }}</span>
          </p>
          <!-- 这门课最近的任务：默认只展最新 1 条，减少信息噪音 -->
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
        </SectionCard>
      </div>

      <SectionCard title="输出文件" :hint="detail?.directory ?? ''">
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
      </SectionCard>

      <SectionCard
        title="时长分配"
        data-check="pacing"
        :hint="
          hasPacing
            ? course.chapterLimited === false
              ? (course.minKpMinutes && course.minKpMinutes > 0
                  ? `单知识点 ${course.minKpMinutes}~${course.sectionMinutes} 分钟`
                  : `单知识点上限 ${course.sectionMinutes} 分钟`)
              : `整章上限 ${course.targetMinutes} 分钟${course.contentLimited && course.contentMinutes ? ` · 内容约够 ${Math.round(course.contentMinutes)} 分钟` : ''} · ${course.sectionLevel === 4 ? '单知识点上限' : '单节上限'} ${course.sectionMinutes} 分钟 · 生效上限 ${course.effectiveSectionMinutes} 分钟${course.sectionLimitBinding ? ' · 受上限限制' : ''}`
            : ''
        "
      >
        <ProgressRow
          v-for="row in sectionRows"
          :key="row.label"
          :label="row.label"
          :value="row.seconds"
          :target="row.target"
          :value-text="row.text"
        />
        <p v-if="!sectionRows.length" class="tip">{{ detailLoading ? '加载中' : '暂无时长数据' }}</p>
      </SectionCard>

      <SectionCard
        v-if="knowledgeOverviewRows.length"
        title="知识点时长与微课视频"
        :hint="`${totalKnowledgePoints || knowledgeOverviewRows.length} 个知识点${kpVideosCount ? ` · 已合成 ${kpVideosCount} 段微课${kpVideosMb ? `（${kpVideosMb} MB）` : ''}` : ''}`"
      >
        <template #actions>
          <a
            v-if="kpVideosCount > 0"
            class="exp exp--primary"
            :href="api.knowledgeVideosZipUrl(course.id)"
            :title="`一键打包下载全部 ${kpVideosCount} 段微课视频（.zip${kpVideosMb ? `，共 ${kpVideosMb} MB` : ''}）`"
          >
            <AppIcon name="download" :size="13" /> 打包下载全部微课 (.zip)
          </a>
        </template>
        <div class="kp-table">
          <div v-for="kp in knowledgeOverviewRows" :key="kp.key" class="kp-item">
            <div class="kp-main">
              <span class="kp-sec muted" :title="kp.section">{{ kp.section }}</span>
              <span class="kp-title" :title="kp.title">{{ kp.title }}</span>
              <span class="kp-pages num muted">{{ kp.pages.length ? `第 ${pageRanges(kp.pages)} 页` : '—' }}</span>
              <span class="kp-dur num">{{ kp.seconds ? formatDuration(kp.seconds) : '—' }}</span>
              <span class="kp-ops">
                <button v-if="kp.startPage" type="button" class="link-btn" @click="jumpToSlide(kp.startPage)">查看课件</button>
                <a
                  v-if="kp.videoUrl"
                  class="exp"
                  :href="fileUrl(kp.videoUrl)"
                  :download="`${course.title}-${kp.title}.mp4`"
                  :title="`下载微课视频：${kp.title}（${kp.sizeMb.toFixed(1)} MB）`"
                >
                  下载微课（{{ kp.sizeMb.toFixed(1) }} MB）
                </a>
              </span>
            </div>
            <div v-if="kp.mergedPoints && kp.mergedPoints.length > 1" class="kp-merged">
              <span class="kp-merged-lbl num">
                合并微课 · 共 {{ formatDuration(kp.videoSeconds || kp.seconds) }} · 含 {{ kp.mergedPoints.length }} 个知识点：
              </span>
              <span
                v-for="pt in kp.mergedPoints"
                :key="pt"
                class="chip chip--outline"
                :title="pt"
              >
                {{ pt }}
              </span>
            </div>
          </div>
        </div>
      </SectionCard>

      <div class="two-col">
        <SectionCard title="分页明细" data-check="pages">
          <el-table
            v-loading="detailLoading && !(detail?.pageRows?.length)"
            :data="detail?.pageRows ?? []"
            size="small"
            style="width: 100%"
            @row-click="(row: { index: number }) => openPage(row.index)"
          >
            <el-table-column prop="index" label="页" width="48" />
            <el-table-column label="页面分类" width="112">
              <template #default="{ row }">
                <span
                  class="chip"
                  :class="row.pageKind && row.pageKind !== 'content' ? 'chip--accent' : 'chip--outline'"
                >
                  {{ row.pageKindLabel || '正文页' }}
                </span>
              </template>
            </el-table-column>
            <el-table-column prop="chars" label="字数" width="60" />
            <el-table-column prop="budget" label="字数上限" width="76" />
            <el-table-column label="时长" width="64">
              <template #default="{ row }">{{ formatDuration(row.seconds) }}</template>
            </el-table-column>
            <el-table-column label="状态" width="128">
              <template #default="{ row }">
                <span class="cell-chips">
                  <span v-if="row.severe" class="chip chip--warn">超出 10% 以上</span>
                  <span v-else-if="row.over" class="chip chip--outline" title="超出字数上限 10% 以内，生成流程不做压缩">略超</span>
                  <span v-else class="chip chip--ok">正常</span>
                  <span v-if="row.usedVision" class="chip chip--outline">图像识别</span>
                </span>
              </template>
            </el-table-column>
            <el-table-column prop="topic" label="主题" min-width="120" show-overflow-tooltip />
          </el-table>
        </SectionCard>

        <SectionCard title="需关注页面">
          <template #actions>
            <span class="chip" :class="issueTotal ? 'chip--warn' : 'chip--ok'">{{ issueTotal }} 项</span>
          </template>

          <div v-if="issueGroups.length" class="issue-groups">
            <div v-for="g in issueGroups" :key="g.id" class="issue-group">
              <div class="ig-head">
                <span class="chip" :class="`chip--${g.tone}`">
                  <AppIcon :name="g.icon" :size="11" />{{ g.label }}
                </span>
                <span class="ig-count num">{{ g.items.length }} 页</span>
                <el-button size="small" text type="primary" @click="openPage(g.items[0].page)">
                  {{ g.action }} →
                </el-button>
              </div>
              <div class="issues">
                <div
                  v-for="(it, i) in g.items.slice(0, expandedGroup === g.id ? g.items.length : ISSUE_PREVIEW)"
                  :key="`${g.id}-${it.page}-${i}`"
                  class="issue-row"
                >
                  <button class="issue" @click="openPage(it.page)">
                    <span class="p num">第 {{ it.page }} 页</span>
                    <span class="t" :title="it.text">{{ it.text }}</span>
                    <AppIcon name="chevron-right" :size="14" />
                  </button>
                  <el-button v-if="it.flagId" size="small" text type="primary" @click="markReview(it.flagId, true)">
                    标记已复核
                  </el-button>
                </div>
                <button
                  v-if="g.items.length > ISSUE_PREVIEW"
                  class="issue more"
                  @click="expandedGroup = expandedGroup === g.id ? '' : g.id"
                >
                  {{ expandedGroup === g.id ? '收起' : `展开其余 ${g.items.length - ISSUE_PREVIEW} 页` }}
                </button>
              </div>
            </div>
          </div>
          <p v-else class="tip">{{ detailLoading ? '加载中' : '暂无需关注页面' }}</p>
        </SectionCard>
      </div>

      <SectionCard v-if="course.reviewResolved?.length" title="已复核" :hint="`${course.reviewResolved.length} 条`">
        <div v-for="(f, i) in course.reviewResolved" :key="f.id ?? i" class="flag flag--done">
          <button class="flag-main" @click="openPage(f.page)">
            <span class="chip chip--ok">{{ f.kind }}</span>
            <span class="p num">第 {{ f.page }} 页</span>
            <span class="t" :title="f.detail">{{ f.detail }}</span>
          </button>
          <span class="num muted">{{ f.resolvedAt }}</span>
          <el-button v-if="f.id" size="small" text @click="markReview(f.id, false)">撤销</el-button>
        </div>
      </SectionCard>

      <!-- 语速口径：精简为一行概要，仅在实测或存在偏差时展开明细 -->
      <SectionCard title="语速">
        <template #actions>
          <span v-if="course.speechRateOutdated" class="chip chip--warn">旧标准</span>
          <span v-else class="chip chip--ok">现行标准</span>
          <el-button size="small" :loading="live.speechRateLoading" :disabled="!course.hasAudio" @click="measureSpeechRate">
            实测语速
          </el-button>
        </template>
        <div class="rate-inline">
          <span>设定 <b class="num">{{ course.speechRateDeclared ?? '未设定' }}</b> 字/分</span>
          <span class="sep">·</span>
          <span>标准 <b class="num">{{ course.speechRateStandard }}</b> 字/分</span>
          <template v-if="rateGap && rateGap !== '一致'">
            <span class="sep">·</span>
            <span>偏差 <b class="num">{{ rateGap }}</b></span>
          </template>
          <template v-if="live.speechRate">
            <span class="sep">·</span>
            <span>
              实测 <b class="num">{{ live.speechRate.pages ? `${live.speechRate.effectiveRate} 字/分` : '无法实测' }}</b>
              <em v-if="live.speechRate.pages" class="unit">（{{ live.speechRate.pages }} 页 · 原始 {{ live.speechRate.rawRate }}）</em>
            </span>
          </template>
          <span v-else-if="!course.hasAudio" class="muted">（合成音频后可实测校准）</span>
        </div>
        <div v-if="live.speechRate?.notes?.length" class="rate-notes">
          <p v-for="(note, i) in live.speechRate.notes" :key="i">{{ note }}</p>
        </div>
      </SectionCard>
  </div>
</template>

<style scoped>
/* 内容区留白：加大区块间距，让数据呼吸而不堆挤 */
.body {
  padding: var(--sp-4) var(--sp-5) var(--sp-6);
  gap: var(--sp-5);
}

/* Hero Chapter Card：去掉与下方 KPI 重复的数字胶囊，仅留标题、状态与主编辑按钮 */
.course-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  flex-wrap: wrap;
  padding: 16px 22px;
  border: 1px solid color-mix(in srgb, var(--accent) 22%, var(--border));
  border-left: 3px solid var(--accent-fill);
  border-radius: var(--r-card);
  background: linear-gradient(135deg, var(--bg-surface) 0%, color-mix(in srgb, var(--accent) 8%, var(--bg-surface)) 100%);
  box-shadow: var(--shadow-1);
}

.hero-main {
  display: flex;
  flex-direction: column;
  gap: 4px;
  min-width: 0;
  flex: 1 1 280px;
}

.hero-title-row {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  min-width: 0;
}

.hero-sub {
  margin: 0;
  font-size: var(--fs-xs);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.course-head h2 {
  margin: 0;
  font-size: var(--fs-xl);
  font-weight: 700;
  line-height: 1.3;
  letter-spacing: -0.015em;
  color: var(--text-1);
  overflow-wrap: anywhere;
}

.hero-chips {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
}

.hero-chip {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 2px 9px;
  border: 1px solid var(--border);
  border-radius: var(--r-pill);
  background: var(--bg-surface);
  color: var(--text-1);
  font-size: var(--fs-xs);
  font-weight: 600;
  line-height: 18px;
  white-space: nowrap;
}

.hero-chip :deep(svg) {
  color: var(--accent);
}

.hero-cta {
  flex: 0 0 auto;
  display: flex;
  align-items: center;
}

/* 四张统计卡：固定 4 列（以前 auto-fit 会掉成 3+1，第 4 张孤零零一行） */
.stats {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: var(--sp-4);
  align-items: stretch;
}

@media (max-width: 1200px) {
  .stats {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}

@media (max-width: 680px) {
  .stats {
    grid-template-columns: minmax(0, 1fr);
  }
}

.two-col {
  display: grid;
  grid-template-columns: minmax(0, 1.7fr) minmax(300px, 1fr);
  gap: var(--sp-4);
  align-items: start;
}

.two-col > * {
  min-width: 0;
}

/* 窄窗口：逐页表 + 需要留意的页并排会把表格挤到 300px（列全被切），改成上下排 */
@media (max-width: 1280px) {
  .two-col {
    grid-template-columns: minmax(0, 1fr);
  }
}

.arts {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(280px, 1fr));
  gap: 12px;
}

.art {
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: 13px 15px;
  border: 1px solid var(--border);
  border-radius: var(--r-panel);
  background: var(--bg-elevated);
  font-size: var(--fs-md);
  transition: border-color var(--dur-fast), box-shadow var(--dur-fast);
}

.art.ok {
  background: var(--bg-surface);
  border-color: color-mix(in srgb, var(--ok) 24%, var(--border));
}

.art:hover {
  border-color: var(--border-strong);
  box-shadow: var(--shadow-1);
}

.art-top {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 4px 8px;
  min-width: 0;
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
  white-space: nowrap;
}

.art .ad {
  margin-left: auto;
  min-width: 0;
  color: var(--text-3);
  font-size: var(--fs-xs);
  line-height: 1.45;
  text-align: right;
  overflow-wrap: anywhere;
}

.art-ops {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
}

.cell-chips {
  display: inline-flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 4px;
}

[data-check='pages'] :deep(.el-table__body tr) {
  cursor: pointer;
}

.issue-groups {
  display: flex;
  flex-direction: column;
  gap: var(--sp-3);
}

.issue-group {
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: 10px 12px;
  border: 1px solid var(--border);
  border-radius: var(--r-panel);
  background: var(--bg-app);
}

.ig-head {
  display: flex;
  align-items: center;
  gap: 8px;
  padding-bottom: 6px;
  border-bottom: 1px solid var(--border);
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
  white-space: nowrap;
}

.issues {
  display: flex;
  flex-direction: column;
}

.issue {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 7px 6px;
  border: 0;
  border-radius: var(--r-chip);
  background: transparent;
  text-align: left;
  cursor: pointer;
  color: var(--text-2);
  font-size: var(--fs-md);
  transition: background-color var(--dur-fast), color var(--dur-fast);
}

.issue:hover {
  background: var(--bg-surface);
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
  display: -webkit-box;
  -webkit-line-clamp: 2;
  line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
}

.issue.more {
  justify-content: center;
  margin-top: 2px;
  color: var(--text-2);
  font-size: var(--fs-sm);
}

.tip {
  margin: 8px 0 0;
  color: var(--text-3);
  font-size: var(--fs-sm);
}

.setup-nudge {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 10px 14px;
  border: 1px solid color-mix(in srgb, var(--warn) 30%, transparent);
  border-radius: var(--r-panel);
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

/* ---------------------------------------------------------- 导出链接 */

.exp {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  max-width: 100%;
  padding: 3px 10px;
  border: 1px solid color-mix(in srgb, var(--accent) 28%, transparent);
  border-radius: var(--r-pill);
  background: var(--bg-elevated);
  color: var(--accent);
  font-size: var(--fs-xs);
  font-weight: 600;
  text-decoration: none;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  transition: background-color var(--dur-fast), border-color var(--dur-fast);
}

.exp:hover {
  background: var(--accent-weak);
  border-color: var(--accent);
  text-decoration: none;
}

.exp--primary {
  background: var(--accent-fill);
  border-color: var(--accent-fill);
  color: var(--text-inverse);
}

.exp--primary:hover {
  background: color-mix(in srgb, var(--accent-fill) 88%, #000);
  border-color: color-mix(in srgb, var(--accent-fill) 88%, #000);
  color: var(--text-inverse);
}

/* ---------------------------------------------------------- 生成任务 */

/* 滚到生成卡时别贴着页头 */
.gen-anchor {
  scroll-margin-top: var(--sp-4);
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
  margin-left: 6px;
  padding: 0 5px;
  border-radius: var(--r-xs);
  background: rgb(0 0 0 / 22%);
  font-size: 10px;
  font-style: normal;
  line-height: 16px;
}

.gen-row :deep(.el-button--primary.is-plain) .paid {
  background: var(--accent-soft);
  color: var(--accent);
}

.gen-row :deep(.el-button--primary.is-plain:hover) .paid {
  background: rgb(0 0 0 / 22%);
  color: var(--text-inverse);
}

.params-toggle {
  margin-left: auto;
  flex: 0 0 auto;
  min-height: var(--h-ctl-sm);
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 0 10px;
  border: 1px solid var(--border);
  border-radius: var(--r-btn);
  background: var(--bg-elevated);
  color: var(--text-1);
  font-size: var(--fs-xs);
  font-weight: 600;
  line-height: 1;
  white-space: nowrap;
  cursor: pointer;
  transition: background-color var(--dur-fast), border-color var(--dur-fast), color var(--dur-fast);
}

.params-toggle:hover {
  border-color: var(--border-strong);
  background: var(--bg-subtle);
}

.params-toggle.on {
  border-color: var(--accent);
  background: color-mix(in srgb, var(--accent) 12%, var(--bg-surface));
  color: var(--accent);
}

.gen-tray {
  margin-top: 12px;
  padding: 14px 16px;
  border: 1px solid var(--border);
  border-radius: var(--r-panel);
  background: var(--bg-elevated);
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.gen-micro-text {
  margin: 0;
  padding-top: 8px;
  border-top: 1px dashed var(--border);
  color: var(--text-3);
  font-size: var(--fs-xs);
  line-height: 1.5;
}

.jobs-more {
  display: block;
  width: 100%;
  padding: 7px 6px 2px;
  border: 0;
  background: transparent;
  color: var(--text-3);
  font-size: var(--fs-xs);
  text-align: center;
  cursor: pointer;
  transition: color var(--dur-fast);
}

.jobs-more:hover {
  color: var(--accent);
}

.rate-inline {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px 8px;
  color: var(--text-2);
  font-size: var(--fs-sm);
}

.rate-inline b {
  color: var(--text-1);
  font-weight: 600;
}

.rate-inline .sep {
  color: var(--text-3);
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

.gf-val {
  color: var(--text-1);
  font-size: var(--fs-sm);
  font-weight: 600;
}

.gf-selected {
  display: block;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.voice-default-btn {
  padding: 0 6px;
  margin-left: 0;
}

.gf-checks {
  display: inline-flex;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
}

.gen-micro-hint {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 6px 14px;
  padding-top: 8px;
  border-top: 1px dashed var(--border);
  color: var(--text-3);
  font-size: var(--fs-xs);
  line-height: 1.5;
}

.gen-micro-text {
  min-width: 0;
}

.merge-chap-chk {
  margin-right: 0;
  height: 22px;
}

.merge-chap-chk :deep(.el-checkbox__label) {
  color: var(--text-2);
  font-size: var(--fs-xs);
}

.muted {
  color: var(--text-3);
  font-size: var(--fs-sm);
}

.gen-form .src {
  max-width: 360px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.gen-form .src--bundle {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  max-width: 420px;
}

.gen-form .src-ppt {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--text-2);
}

.gen-form .src-pack {
  flex: 0 0 auto;
  padding: 1px 7px;
  border: 1px solid var(--border);
  border-radius: var(--r-pill);
  background: var(--bg-surface);
  color: var(--text-2);
  font-size: 11px;
  line-height: 18px;
}

.job-live {
  margin-top: 12px;
  padding: 12px 14px;
  border: 1px solid color-mix(in srgb, var(--accent) 36%, transparent);
  border-radius: var(--r-panel);
  background: var(--accent-weak);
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
  margin: 8px 0 0;
  color: var(--text-2);
  font-size: var(--fs-sm);
  line-height: 1.7;
}

.job-list {
  margin-top: 12px;
  border-top: 1px solid var(--border);
}

.job {
  display: flex;
  align-items: center;
  gap: 10px;
  width: 100%;
  padding: 8px 6px;
  border: 0;
  border-bottom: 1px solid var(--border);
  background: transparent;
  text-align: left;
  cursor: pointer;
  color: var(--text-2);
  font-size: var(--fs-sm);
  transition: background-color var(--dur-fast);
}

.job:hover {
  background: var(--bg-app);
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
  background: var(--bg-app);
  color: var(--text-2);
  font-family: var(--font-mono, ui-monospace, monospace);
  font-size: var(--fs-xs);
  line-height: 1.7;
  white-space: pre-wrap;
}

/* ---------------------------------------------------------- 需关注 / 已复核 */

.issue-row {
  display: flex;
  align-items: center;
  gap: 4px;
  border-bottom: 1px solid var(--border);
}

.issue-row:last-child {
  border-bottom: 0;
}

.issue-row .issue {
  flex: 1;
  min-width: 0;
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

/* ---------------------------------------------------------- 语速 */

.kv {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 9px 0;
  border-bottom: 1px solid var(--border);
  font-size: var(--fs-md);
  color: var(--text-2);
}

.kv:last-of-type {
  border-bottom: 0;
}

.kv-val {
  color: var(--text-1);
  font-weight: 600;
}

.unit {
  margin-left: 6px;
  font-style: normal;
  font-weight: 400;
  color: var(--text-3);
  font-size: var(--fs-xs);
}

.rate-notes {
  margin-top: 10px;
  padding: 9px 12px;
  border-left: 3px solid var(--warn-fill);
  border-radius: 0 var(--r-btn) var(--r-btn) 0;
  background: var(--warn-weak);
  color: var(--text-1);
  font-size: var(--fs-sm);
  line-height: 1.7;
}

.rate-notes p {
  margin: 0;
}

/* ---------------------------------------------------------- 知识点时长与微课视频 */

.kp-table {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.kp-item {
  display: flex;
  flex-direction: column;
  gap: 7px;
  padding: 9px 12px;
  border: 1px solid var(--border);
  border-radius: var(--r-btn);
  background: var(--bg-app);
  font-size: var(--fs-md);
  transition: border-color var(--dur-fast);
}

.kp-main {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}

.kp-merged {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 5px 6px;
  padding-top: 6px;
  border-top: 1px dashed var(--border);
  font-size: var(--fs-xs);
}

.kp-merged-lbl {
  color: var(--text-2);
  font-weight: 500;
}

.kp-merged .chip {
  max-width: 100%;
  white-space: normal;
  line-height: 1.4;
}

.kp-item:hover {
  border-color: var(--border-strong);
}

.kp-sec {
  flex: 0 0 auto;
  max-width: 190px;
  padding: 2px 8px;
  border: 1px solid var(--border);
  border-radius: var(--r-chip);
  background: var(--bg-surface);
  color: var(--text-2);
  font-size: var(--fs-xs);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.kp-title {
  flex: 1;
  min-width: 140px;
  font-weight: 600;
  color: var(--text-1);
  overflow-wrap: anywhere;
}

.kp-pages,
.kp-dur {
  flex: 0 0 auto;
  white-space: nowrap;
}

.kp-dur {
  font-weight: 600;
  color: var(--text-1);
}

.kp-ops {
  flex: 0 0 auto;
  display: inline-flex;
  align-items: center;
  gap: 8px;
}

.link-btn {
  padding: 3px 9px;
  border: 1px solid var(--border);
  border-radius: var(--r-pill);
  background: var(--bg-surface);
  color: var(--text-1);
  font-size: var(--fs-xs);
  font-weight: 500;
  cursor: pointer;
  white-space: nowrap;
  transition: border-color var(--dur-fast), color var(--dur-fast), background-color var(--dur-fast);
}

.link-btn:hover {
  border-color: var(--accent);
  background: var(--accent-weak);
  color: var(--accent);
}
</style>
