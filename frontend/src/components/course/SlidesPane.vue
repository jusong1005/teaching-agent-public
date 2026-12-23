<script lang="ts">
/** 每章上次看到第几页（切栏、切章再回来停在原处）。放在模块里：组件每次切栏都会重建 */
const lastPage = new Map<string, number>()

/** 下次打开课件栏时停在这一页（习题栏的预览「在课件中查看」用） */
export function rememberPage(chapterId: string, page: number) {
  lastPage.set(chapterId, page)
}

/** 取回本章上次停在第几页（顶栏点「编辑讲义」时无缝续接） */
export function rememberedPage(chapterId: string): number {
  return lastPage.get(chapterId) ?? 1
}
</script>

<script setup lang="ts">
/** 课件：当前这一章的 PPT 预览与播放（原来的「播放器」页并进来了）。
 *
 *  - 大图 + 底部缩略图条（按节分段），右边是这一页的讲义 / 讲稿 / 原文；← → 或在大图上滚滚轮翻页；
 *  - 播放：有整章视频就放视频（画面跟着翻页）；没有就逐页放音频，放完自动翻到下一页，字幕显示在图下面；
 *  - 只读。要改讲义去「编辑讲义」（讲义编辑器是单独的页面，页头「返回课件」回来）。
 *
 *  页面详情自己取（`GET /api/courses/<章>/pages/<n>`），不动 `live.page`：
 *  讲义编辑器用的是 `live.page` 和它的草稿，这里翻页不能把编辑器里没保存的改动冲掉。
 */
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'

import AppIcon from '@/components/AppIcon.vue'
import EmptyState from '@/components/EmptyState.vue'
import AiAssistantDrawer from '@/components/assistant/AiAssistantDrawer.vue'
import { api, fileUrl, type KnowledgeVideo, type PageDetail, type TimelineEntry } from '@/api/client'
import { chapterNumberOf, formatDuration, pageRanges, stripSectionPrefix } from '@/lib/format'
import { knowledgeLabel, matchKnowledgeVideo, pointsOfPage, sectionOfPage, sectionStarts as knowledgeSectionStarts } from '@/lib/knowledge'
import { ensureRenderer } from '@/lib/renderer'
import { createWheelPager, stopScrollableCardWheel as onCardWheel } from '@/lib/wheel'
import { useAssistantStore } from '@/stores/assistant'
import { useLiveStore } from '@/stores/live'
import { useProviderStore } from '@/stores/providers'

const props = defineProps<{
  /** 左栏点了某一节/知识点：跳到这一页或切换对应微课。每次点都是新对象，同一项连点两次也会响应 */
  jump: { page: number; pointTitle?: string; playVideo?: boolean } | null
  /** 打开就开始播放（右键菜单「播放」） */
  autoplay: boolean
}>()

const emit = defineEmits<{ page: [page: number]; autoplayed: [] }>()

const live = useLiveStore()
const assistant = useAssistantStore()
const providers = useProviderStore()
const router = useRouter()

const chapterId = computed(() => live.currentId)
const rows = computed(() => (live.detail?.id === chapterId.value ? (live.detail?.pageRows ?? []) : []))
const total = computed(() => rows.value.length)
const course = computed(() => live.currentCourse)


const index = ref(1)
const page = ref<PageDetail | null>(null)
const loading = ref(false)
const row = computed(() => rows.value.find((r) => r.index === index.value) ?? null)
const imageUrl = computed(() => row.value?.imageUrl ?? page.value?.imageUrl ?? null)

const cache = new Map<string, Promise<PageDetail>>()
function load(n: number): Promise<PageDetail> {
  const key = `${chapterId.value}#${n}`
  let hit = cache.get(key)
  if (!hit) {
    hit = api.page(chapterId.value, n)
    cache.set(key, hit)
    hit.catch(() => cache.delete(key))
  }
  return hit
}

async function show(n: number) {
  if (!total.value) return
  const target = Math.min(Math.max(1, n), rows.value[rows.value.length - 1].index)
  index.value = target
  lastPage.set(chapterId.value, target)
  emit('page', target)
  const id = chapterId.value
  loading.value = true
  try {
    const detail = await load(target)
    if (chapterId.value === id && index.value === target) {
      page.value = detail
      const hasPageNotes = Boolean((detail.noteFile || detail.note || '').trim())
      if (!hasPageNotes) {
        if (panel.value !== 'text') {
          panel.value = 'text'
          autoTextPanel.value = true
        }
      } else if (autoTextPanel.value) {
        panel.value = 'notes'
        autoTextPanel.value = false
      }
    }
  } catch {
    if (chapterId.value === id && index.value === target) page.value = null
  } finally {
    if (index.value === target) loading.value = false
  }
  // 预取下一页：逐页播放时翻页不卡
  const next = rows.value.find((r) => r.index > target)
  if (next) void load(next.index).catch(() => undefined)
}

function retryPage() {
  if (!chapterId.value || !total.value) return
  cache.delete(`${chapterId.value}#${index.value}`)
  void show(index.value)
}

watch(
  () => live.online,
  (on) => {
    if (on && !ready.value && !loading.value && total.value) retryPage()
  },
)

/* ------------------------------------------------------------ 播放与按知识点微课视频 */

const knowledgeVideos = computed<KnowledgeVideo[]>(() =>
  live.detail?.id === chapterId.value ? (live.detail?.knowledgeVideos ?? []) : [],
)
const activeKpIndex = ref<number | ''>('')
const activeKpVideo = computed<KnowledgeVideo | null>(
  () => knowledgeVideos.value.find((v) => v.index === activeKpIndex.value) ?? null,
)
const activeKpPos = computed(() =>
  activeKpVideo.value ? knowledgeVideos.value.findIndex((v) => v.index === activeKpVideo.value?.index) : -1,
)
const prevKpVideo = computed<KnowledgeVideo | null>(() =>
  activeKpPos.value > 0 ? knowledgeVideos.value[activeKpPos.value - 1] : null,
)
const nextKpVideo = computed<KnowledgeVideo | null>(() =>
  activeKpPos.value >= 0 && activeKpPos.value < knowledgeVideos.value.length - 1
    ? knowledgeVideos.value[activeKpPos.value + 1]
    : null,
)

const AUTO_PLAY_NEXT_KEY = 'ta.slidesAutoPlayNext'
function loadAutoPlayNext(): boolean {
  try {
    return localStorage.getItem(AUTO_PLAY_NEXT_KEY) !== '0'
  } catch {
    return true
  }
}
const autoPlayNext = ref(loadAutoPlayNext())
watch(autoPlayNext, (val) => {
  try {
    localStorage.setItem(AUTO_PLAY_NEXT_KEY, val ? '1' : '0')
  } catch {
    /* ignore */
  }
})
const userChoseSlides = ref(false)

const hasFullVideo = computed(() => Boolean(course.value?.artifacts.video) && (live.detail?.timeline?.length ?? 0) > 0)
const hasVideo = computed(() => Boolean(activeKpVideo.value) || hasFullVideo.value || knowledgeVideos.value.length > 0)
const hasAudio = computed(() => rows.value.some((r) => r.audioUrl))
const canPlay = computed(() => hasVideo.value || hasAudio.value)
const playing = ref(false)
/** 视频模式：舞台换成整章视频或当前选中的知识点微课视频，直到点「返回课件」 */
const videoOn = ref(false)
const currentTime = ref(0)
const mediaDuration = ref(0)

const videoEl = ref<HTMLVideoElement | null>(null)
const audioEl = ref<HTMLAudioElement | null>(null)
/** 每次课程明细刷新（如任务刚跑完）递增版本号，确保同名音视频重新拉取最新文件而非播旧缓冲 */
const mediaRev = ref(0)
function withMediaRev(url: string): string {
  if (!url || !mediaRev.value) return url
  return `${url}${url.includes('?') ? '&' : '?'}v=${mediaRev.value}`
}
const videoUrl = computed(() => {
  if (activeKpVideo.value) return withMediaRev(fileUrl(activeKpVideo.value.videoUrl))
  if (hasFullVideo.value && chapterId.value) return withMediaRev(fileUrl(`/files/out/${encodeURIComponent(chapterId.value)}/video.mp4`))
  if (knowledgeVideos.value[0]) return withMediaRev(fileUrl(knowledgeVideos.value[0].videoUrl))
  return ''
})
/** macOS WebKit 在点击播放前不会主动解码绘制视频第 0 帧，绑定对应首帧课件图作封面避免未播放时黑屏 */
const videoPosterUrl = computed(() => {
  const kv = activeKpVideo.value ?? knowledgeVideos.value[0] ?? null
  const targetPage = kv?.pages?.includes(index.value)
    ? index.value
    : (kv?.pages?.[0] ?? index.value)
  const matched = rows.value.find((r) => r.index === targetPage)?.imageUrl
  const raw = matched || imageUrl.value || rows.value.find((r) => r.imageUrl)?.imageUrl || ''
  return raw ? withMediaRev(fileUrl(raw)) : ''
})
const audioUrl = computed(() => (page.value?.index === index.value && page.value.audioUrl ? withMediaRev(fileUrl(page.value.audioUrl)) : ''))
const fullTimeline = computed(() => live.detail?.timeline ?? [])
const timeline = computed<TimelineEntry[]>(() => {
  const kv = activeKpVideo.value
  if (!kv) return fullTimeline.value
  const matched = fullTimeline.value.filter((t) => kv.pages.includes(t.page))
  if (matched.length) {
    const base = matched[0].start
    return matched.map((t) => ({ page: t.page, start: Math.max(0, t.start - base), seconds: t.seconds }))
  }
  if (!kv.pages.length) return []
  const per = kv.seconds / kv.pages.length
  return kv.pages.map((p, i) => ({ page: p, start: i * per, seconds: per }))
})

/** 当前页在整章视频里的起点；逐页音频从 0 秒起 */
const offset = computed(() => (videoOn.value ? (timeline.value.find((t) => t.page === index.value)?.start ?? 0) : 0))
const pageTime = computed(() => currentTime.value - offset.value)
const cue = computed(() => {
  const cues = page.value?.index === index.value ? (page.value?.cues ?? []) : []
  return cues.find((c) => pageTime.value >= c.start && pageTime.value < c.end) ?? null
})
const burned = computed(() => videoOn.value && Boolean(live.detail?.burnedSubtitles))
const pageSeconds = computed(() => {
  if (videoOn.value) return timeline.value.find((t) => t.page === index.value)?.seconds ?? 0
  return mediaDuration.value || page.value?.mediaSeconds || row.value?.seconds || 0
})

/** 跳到某页起点时浏览器会落在关键帧上，比目标早一点；留点余量免得算成上一页 */
const PAGE_EDGE = 0.25
let holdFollowUntil = 0
let pendingSeek: number | null = null
let silentTimer: number | undefined

/**
 * 放不了时把「播放」状态退回去。换页时上一次的 play() 会被新的音频地址打断（AbortError），
 * 那不算放不了：以前这里一律退回，逐页放到第 2 页就停了。
 */
function playFailed(error: unknown) {
  if ((error as { name?: string } | null)?.name !== 'AbortError') playing.value = false
}

function seekVideo(seconds: number) {
  const el = videoEl.value
  if (el && el.readyState >= 1) el.currentTime = seconds
  else pendingSeek = seconds
}

/** 将当前页与微课视频分段对齐：避免视频封面/第 0 帧停在知识点首屏，而右侧讲义与底部页码还停在封面页 */
async function syncPageToKnowledgeVideo(kv: KnowledgeVideo | null) {
  if (!kv || !kv.pages.length || kv.pages.includes(index.value)) return
  holdFollowUntil = Date.now() + 1500
  await show(kv.pages[0])
}

async function play() {
  if (!canPlay.value) return
  playing.value = true
  // 老师主动切到「课件页图」且本章有逐页音频时，留在页图模式逐页播音频，不强行跳回视频
  if (hasVideo.value && (videoOn.value || !userChoseSlides.value || !hasAudio.value)) {
    userChoseSlides.value = false
    if (!activeKpVideo.value && knowledgeVideos.value.length) {
      const hit = knowledgeVideos.value.find((v) => v.pages.includes(index.value)) ?? knowledgeVideos.value[0]
      activeKpIndex.value = hit.index
    }
    await syncPageToKnowledgeVideo(activeKpVideo.value)
    if (!videoOn.value) {
      videoOn.value = true
      pendingSeek = timeline.value.find((t) => t.page === index.value)?.start ?? 0
      await nextTick()
    }
    void videoEl.value?.play().catch(playFailed)
    return
  }
  await nextTick()
  playAudio()
}

async function switchMode(mode: 'video' | 'slides') {
  if (mode === 'slides') {
    stopVideo(true)
    return
  }
  audioEl.value?.pause()
  window.clearTimeout(silentTimer)
  playing.value = false
  userChoseSlides.value = false
  if (!hasVideo.value) return
  if (!activeKpVideo.value && knowledgeVideos.value.length) {
    const hit = knowledgeVideos.value.find((v) => v.pages.includes(index.value)) ?? knowledgeVideos.value[0]
    activeKpIndex.value = hit.index
  }
  await syncPageToKnowledgeVideo(activeKpVideo.value)
  videoOn.value = true
  const start = timeline.value.find((t) => t.page === index.value)?.start ?? 0
  pendingSeek = start > 0.05 ? start : null
  await nextTick()
  if (pendingSeek !== null && videoEl.value && videoEl.value.readyState >= 1) {
    videoEl.value.currentTime = pendingSeek
    currentTime.value = pendingSeek
    pendingSeek = null
  }
}

async function playKnowledgeVideo(kv: KnowledgeVideo | null, targetPage?: number) {
  audioEl.value?.pause()
  window.clearTimeout(silentTimer)
  userChoseSlides.value = false
  if (!kv) {
    activeKpIndex.value = ''
    if (hasFullVideo.value) {
      videoOn.value = true
      playing.value = true
      pendingSeek = fullTimeline.value.find((t) => t.page === (targetPage ?? index.value))?.start ?? 0
      await nextTick()
      if (videoEl.value && videoEl.value.readyState >= 1 && pendingSeek !== null) {
        videoEl.value.currentTime = pendingSeek
        pendingSeek = null
      }
      void videoEl.value?.play().catch(playFailed)
    } else {
      stopVideo(true)
    }
    return
  }
  activeKpIndex.value = kv.index
  const destPage = targetPage && kv.pages.includes(targetPage) ? targetPage : kv.pages[0]
  if (destPage && destPage !== index.value) {
    holdFollowUntil = Date.now() + 1500
    await show(destPage)
  }
  videoOn.value = true
  playing.value = true
  await nextTick()
  const start = targetPage ? (timeline.value.find((t) => t.page === targetPage)?.start ?? 0) : 0
  pendingSeek = start
  if (videoEl.value && videoEl.value.readyState >= 1) {
    videoEl.value.currentTime = start
    currentTime.value = start
    pendingSeek = null
  }
  void videoEl.value?.play().catch(playFailed)
}

function playPrevSegment() {
  if (prevKpVideo.value) void playKnowledgeVideo(prevKpVideo.value)
}

function playNextSegment() {
  if (nextKpVideo.value) void playKnowledgeVideo(nextKpVideo.value)
}

function onVideoEnded() {
  playing.value = false
  if (autoPlayNext.value && activeKpVideo.value && nextKpVideo.value) {
    void playKnowledgeVideo(nextKpVideo.value)
  }
}

function onSelectKpVideo(val: number | '') {
  if (val === '' || val === undefined || val === null) {
    void playKnowledgeVideo(null)
    return
  }
  const kv = knowledgeVideos.value.find((v) => v.index === Number(val))
  if (kv) void playKnowledgeVideo(kv)
}

function playAudio() {
  window.clearTimeout(silentTimer)
  if (!playing.value) return
  const el = audioEl.value
  if (audioUrl.value && el) {
    if (el.paused) void el.play().catch(playFailed)
    return
  }
  // 这一页没有音频：停一会儿翻到下一页
  if (page.value?.index === index.value) silentTimer = window.setTimeout(next, 2500)
}

function pause() {
  playing.value = false
  window.clearTimeout(silentTimer)
  videoEl.value?.pause()
  audioEl.value?.pause()
}

function toggle() {
  if (playing.value) pause()
  else void play()
}

function stopVideo(byUser = true) {
  pause()
  if (byUser) userChoseSlides.value = true
  videoOn.value = false
  activeKpIndex.value = ''
  currentTime.value = 0
}

function next() {
  const after = rows.value.find((r) => r.index > index.value)
  if (!after) {
    pause()
    return
  }
  void go(after.index)
}

function prev() {
  const before = [...rows.value].reverse().find((r) => r.index < index.value)
  if (before) void go(before.index)
}

/** 老师手动翻页：视频模式下跳到这一页的起点；若跳出当前知识点微课范围，切到目标页微课或整章视频 */
async function go(n: number) {
  holdFollowUntil = Date.now() + 1500
  await show(n)
  if (videoOn.value) {
    if (activeKpVideo.value && !activeKpVideo.value.pages.includes(index.value)) {
      const nextKv = knowledgeVideos.value.find((v) => v.pages.includes(index.value))
      if (nextKv) {
        activeKpIndex.value = nextKv.index
        await nextTick()
      } else if (hasFullVideo.value) {
        activeKpIndex.value = ''
        await nextTick()
      } else {
        stopVideo(true)
        return
      }
    }
    const start = timeline.value.find((t) => t.page === index.value)?.start
    if (start !== undefined) seekVideo(start)
  }
}

async function handleJump(j: { page: number; pointTitle?: string; playVideo?: boolean }) {
  const matched = matchKnowledgeVideo(knowledgeVideos.value, {
    title: j.pointTitle,
    pages: j.page ? [j.page] : [],
  })
  const targetPage = j.page || matched?.pages[0] || index.value
  if (j.playVideo && matched) {
    await playKnowledgeVideo(matched, targetPage)
    return
  }
  if (videoOn.value && matched) {
    holdFollowUntil = Date.now() + 1500
    if (targetPage) await show(targetPage)
    activeKpIndex.value = matched.index
    await nextTick()
    const start = timeline.value.find((t) => t.page === index.value)?.start ?? 0
    seekVideo(start)
    if (playing.value) void videoEl.value?.play().catch(playFailed)
    return
  }
  if (targetPage) await go(targetPage)
}

function onVideoTime(event: Event) {
  const el = event.target as HTMLVideoElement
  currentTime.value = el.currentTime
  if (Date.now() < holdFollowUntil) return
  const t = el.currentTime + PAGE_EDGE
  const here = timeline.value.find((x) => t >= x.start && t < x.start + x.seconds)
  if (here && here.page !== index.value) void show(here.page)
}

function onVideoLoaded(event: Event) {
  const el = event.target as HTMLVideoElement
  if (pendingSeek !== null) {
    // 暂停态下且目标在片头（0 秒）时不要改写 currentTime，避免 WebKit 撤掉 poster 封面退回黑屏
    if (pendingSeek > 0.05 || playing.value) {
      el.currentTime = pendingSeek
      currentTime.value = pendingSeek
    }
    pendingSeek = null
  }
  if (playing.value) void el.play().catch(playFailed)
}

/** 新一页的音频能放了：在放就接着放（换地址以后只靠 watch 里那次 play() 会被打断） */
function onAudioReady(event: Event) {
  onAudioTime(event)
  const el = event.target as HTMLAudioElement
  if (playing.value && !videoOn.value && el.paused) void el.play().catch(playFailed)
}

function onAudioTime(event: Event) {
  const el = event.target as HTMLAudioElement
  currentTime.value = el.currentTime
  mediaDuration.value = el.duration || 0
}

// 换页后音频地址变了：在放就接着放
watch(audioUrl, async () => {
  currentTime.value = 0
  mediaDuration.value = 0
  if (!playing.value || videoOn.value) return
  await nextTick()
  playAudio()
})
// 页面详情到了（这一页没有音频时也要知道，才能接着翻）
watch(page, () => {
  if (playing.value && !videoOn.value && !audioUrl.value) playAudio()
})

/* ------------------------------------------------------------ 左侧悬浮引导条与唯一单抽屉（默认全收起） */

type DrawerTab = 'tree' | 'pages' | 'notes' | 'ai'
type DrawerGroup = 'nav' | 'content'

const DRAWER_W_KEY = 'ta.slidesDrawerWidths.v3'
const DRAWER_GROUP_SPEC: Record<DrawerGroup, { def: number; min: number }> = {
  nav: { def: 264, min: 220 },
  content: { def: 360, min: 280 },
}

function drawerGroupOf(tab: DrawerTab): DrawerGroup {
  return tab === 'tree' || tab === 'pages' ? 'nav' : 'content'
}

function loadDrawerWidths(): Record<DrawerGroup, number> {
  const base: Record<DrawerGroup, number> = {
    nav: DRAWER_GROUP_SPEC.nav.def,
    content: DRAWER_GROUP_SPEC.content.def,
  }
  try {
    const raw = JSON.parse(localStorage.getItem(DRAWER_W_KEY) || '{}') as Partial<Record<DrawerGroup, number>>
    for (const k of Object.keys(base) as DrawerGroup[]) {
      const v = Number(raw?.[k])
      if (Number.isFinite(v) && v >= DRAWER_GROUP_SPEC[k].min) base[k] = Math.round(v)
    }
  } catch {
    /* ignore */
  }
  return base
}

/** 当前展开的左侧抽屉：默认 null（全部收起，把 85%+ 空间留给 PPT / 微课主舞台） */
const activeDrawer = ref<DrawerTab | null>(assistant.open ? 'ai' : null)
const drawerWidths = ref<Record<DrawerGroup, number>>(loadDrawerWidths())
const drawerWidth = computed(() =>
  activeDrawer.value ? drawerWidths.value[drawerGroupOf(activeDrawer.value)] : DRAWER_GROUP_SPEC.nav.def,
)
const drawerDragging = ref(false)
const pagesBodyEl = ref<HTMLElement | null>(null)

function openDrawer(tab: DrawerTab) {
  if (activeDrawer.value === tab) {
    closeDrawer()
    return
  }
  activeDrawer.value = tab
  if (tab === 'ai') {
    if (!assistant.open) assistant.setOpen(true)
  } else if (assistant.open) {
    assistant.setOpen(false)
  }
}

function closeDrawer() {
  const wasAi = activeDrawer.value === 'ai'
  activeDrawer.value = null
  if (wasAi && assistant.open) assistant.setOpen(false)
}

watch(
  () => assistant.open,
  (open) => {
    if (open) {
      activeDrawer.value = 'ai'
    } else if (activeDrawer.value === 'ai') {
      activeDrawer.value = null
    }
  },
)

function startDrawerResize(event: MouseEvent) {
  const tab = activeDrawer.value
  if (!tab) return
  const group = drawerGroupOf(tab)
  event.preventDefault()
  drawerDragging.value = true
  const startX = event.clientX
  const startW = drawerWidths.value[group]
  const minW = DRAWER_GROUP_SPEC[group].min
  const move = (e: MouseEvent) => {
    const maxW = Math.max(minW, window.innerWidth - 220)
    drawerWidths.value[group] = Math.max(minW, Math.min(maxW, Math.round(startW + (e.clientX - startX))))
  }
  const up = () => {
    drawerDragging.value = false
    document.removeEventListener('mousemove', move)
    document.removeEventListener('mouseup', up)
    try {
      localStorage.setItem(DRAWER_W_KEY, JSON.stringify(drawerWidths.value))
    } catch {
      /* ignore */
    }
  }
  document.addEventListener('mousemove', move)
  document.addEventListener('mouseup', up)
}

function askCurrentPageRewrite() {
  const cid = chapterId.value
  const pg = index.value
  const chTitle = (course.value?.title ?? cid).replace(/\.(pptx?|pdf)$/i, '')
  const topic = (ready.value?.topic || row.value?.topic || '').trim()
  const target = panel.value === 'script' ? 'script' : 'notes'
  if (cid && pg) {
    assistant.openWithMention(
      {
        id: `page:${cid}:${pg}`,
        kind: 'page',
        label: topic ? `第 ${pg} 页 · ${topic.slice(0, 22)}` : `第 ${pg} 页`,
        sub: chTitle,
        chapterId: cid,
        chapterTitle: chTitle,
        page: pg,
        topic,
      },
      { mode: 'rewrite', target },
    )
  }
  activeDrawer.value = 'ai'
}

const panel = ref<'notes' | 'script' | 'text'>('notes')
const autoTextPanel = ref(false)
const ready = computed(() => (page.value?.index === index.value ? page.value : null))

/** 这一章有任务在跑（同一章同时只能跑一个） */
const chapterJob = computed(
  () => live.jobs.find((j) => (j.status === 'running' || j.status === 'queued') && j.courseId === chapterId.value) ?? null,
)
const rendering = computed(() => chapterJob.value?.kind === 'render')
/** 正在自动渲染或排队渲染画面中（导入完自动触发，无需手动点按钮） */
const autoRendering = computed(() => rendering.value || live.isRenderPending(chapterId.value))
const startingRender = ref(false)
const startingGen = ref<'' | 'notes' | 'full'>('')

/** 尚未生成讲稿与视频的课件：在课件页顶栏直接提供生成入口，不必绕去概览页 */
const needsGeneration = computed(() => {
  const a = course.value?.artifacts
  if (!a) return false
  return !a.speech && !a.notes && !a.speechDir && !hasVideo.value
})

const courseGroupForBatch = computed(() => live.currentGroup)
const courseBatchCount = computed(() => courseGroupForBatch.value?.chapters.length ?? 0)

async function startCourseBatchGen(kind: 'notes' | 'full') {
  const group = courseGroupForBatch.value
  if (!group || group.chapters.length <= 1 || startingGen.value) return
  if (!providers.hasOwnKey) {
    ElMessage.warning('请先到「设置 → 模型服务」填写文本模型 API Key')
    return
  }
  if (kind === 'full' && providers.ttsProblem) {
    ElMessage.warning(`${providers.ttsProblem}，请先在「设置 → 模型服务」中配置语音合成`)
    return
  }
  const label = kind === 'full' ? '一键生成到视频' : '生成讲稿'
  startingGen.value = kind
  try {
    const res = await live.startBatchJob(group.id, {
      kind,
      sectionLevel: 4,
      sectionMinutes: 3,
      minKpMinutes: kind === 'full' ? 1 : undefined,
      qualityCheck: false,
      voice: kind === 'full' ? providers.defaultVoice : undefined,
      noChapterVideo: kind === 'full' ? true : undefined,
    })
    if (res) {
      ElMessage.success(`已为「${group.name}」的 ${res.total} 个章节排队执行「${label}」`)
    } else {
      ElMessage.error(`启动失败：${live.error || '未知错误'}`)
    }
  } finally {
    startingGen.value = ''
  }
}

async function startChapterGen(kind: 'notes' | 'full') {
  const id = chapterId.value
  if (!id || startingGen.value || (chapterJob.value && chapterJob.value.kind !== 'render')) return
  if (kind === 'full' && providers.ttsProblem) {
    ElMessage.warning(`${providers.ttsProblem}，请先在「设置 → 模型服务」中配置语音合成`)
    return
  }
  startingGen.value = kind
  try {
    await live.loadJobKinds()
    const ppt =
      live.jobSources[id] ||
      live.source?.zip ||
      live.imported.find((f) => f.name.replace(/\.(pptx?|pdf)$/i, '') === id)?.path ||
      ''
    if (!ppt) {
      ElMessage.error('未找到本章的课件文件，请重新导入')
      return
    }
    const rendered = rows.value.some((r) => r.hasImage)
    if (!rendered && !(await ensureRenderer(kind, ppt))) return
    const job = await live.startJob({
      kind,
      courseId: id,
      ppt,
      chapter: ppt.toLowerCase().endsWith('.zip') ? chapterNumberOf(id) : undefined,
      sectionLevel: 4,
      sectionMinutes: 3,
      minKpMinutes: kind === 'full' ? 1 : undefined,
      qualityCheck: false,
      voice: kind === 'full' ? providers.defaultVoice : undefined,
      noChapterVideo: kind === 'full' ? true : undefined,
    })
    if (job) ElMessage.success(`已开始：${job.title}`)
    else ElMessage.error(`启动失败：${live.error || '未知错误'}`)
  } finally {
    startingGen.value = ''
  }
}

/** 还没有幻灯片画面的章：解析文字并把每页渲染成图片（不调模型、不花钱） */
async function renderImages() {
  const id = chapterId.value
  if (!id || startingRender.value || chapterJob.value || autoRendering.value) return
  startingRender.value = true
  try {
    await live.loadJobKinds()
    const ppt = live.jobSources[id] || live.source?.zip || ''
    if (!ppt) {
      ElMessage.error('未找到本章的课件，请重新导入')
      return
    }
    if (!(await ensureRenderer('render', ppt))) return
    const job = await live.startJob({
      kind: 'render',
      courseId: id,
      ppt,
      chapter: ppt.toLowerCase().endsWith('.zip') ? chapterNumberOf(id) : undefined,
    })
    if (!job) ElMessage.error(`启动失败：${live.error || '未知错误'}`)
  } finally {
    startingRender.value = false
  }
}

/** 本页的待复核项：直接列在讲义栏顶上，可以就地标记已复核 */
const reviewItems = computed(() => ready.value?.review ?? [])
const markingReview = ref('')
async function resolveReview(flagId: string) {
  markingReview.value = flagId
  const ok = await live.markReview(flagId, true)
  markingReview.value = ''
  if (!ok) {
    ElMessage.error(`操作失败：${live.error || '未知错误'}`)
    return
  }
  if (page.value?.review) {
    const rest = page.value.review.filter((r) => r.id !== flagId)
    page.value.review = rest.length ? rest : null
  }
}
const scriptText = computed(() => ready.value?.speechFile || ready.value?.script || ready.value?.noteFile || ready.value?.note || '')
const rawText = computed(() => ready.value?.rawText || '')
const pageError = computed(() => (ready.value?.error || row.value?.error || '').trim())
const retryingPage = ref(false)

/** 单页解析/读图失败时，直接从课件页发起单页重试（仅重做当前页讲义与讲稿） */
async function regenCurrentPage() {
  const id = chapterId.value
  const pg = index.value
  if (!id || !pg || retryingPage.value) return
  retryingPage.value = true
  try {
    await live.loadJobKinds()
    const ppt = live.jobSources[id] || live.source?.zip || ''
    if (!ppt) {
      ElMessage.error('未找到本章的课件，请重新导入')
      return
    }
    const job = await live.startJob({
      kind: 'notes',
      courseId: id,
      ppt,
      chapter: ppt.toLowerCase().endsWith('.zip') ? chapterNumberOf(id) : undefined,
      pages: String(pg),
      regenPages: String(pg),
    })
    if (job) ElMessage.success(`已发起第 ${pg} 页重新解析，完成后会自动刷新`)
    else ElMessage.error(`启动失败：${live.error || '未知错误'}`)
  } finally {
    retryingPage.value = false
  }
}

/* ------------------------------------------------------------ 缩略图分组与知识点分段 */

const knowledge = computed(() => (live.detail?.id === chapterId.value ? live.detail?.knowledge : undefined))

/** 章节已有知识点列表（即使还未合成知识点独立 MP4，也可一键跳页浏览/播放） */
const kpNavItems = computed(() => {
  const secs = knowledge.value?.sections ?? []
  const out: { key: string; label: string; pages: number[]; startPage: number }[] = []
  secs.forEach((s, si) => {
    s.points.forEach((p, pi) => {
      if (p.pages.length) {
        out.push({
          key: `${si}-${pi}`,
          label: knowledgeLabel(p),
          pages: p.pages,
          startPage: Math.min(...p.pages),
        })
      }
    })
  })
  return out
})

/** 底部缩略图分段标记：有知识点时按知识点名称分段；无知识点时显示「节号 + 节标题」 */
const sectionStarts = computed(() => {
  const out = new Map<number, string>()
  const k = knowledge.value
  const hasPoints = Boolean(k?.sections.some((s) => s.points.some((p) => p.pages.length)))
  if (k && hasPoints) {
    for (const s of k.sections) {
      for (const p of s.points) {
        if (!p.pages.length) continue
        const first = Math.min(...p.pages)
        if (!out.has(first)) out.set(first, knowledgeLabel(p))
      }
      if (s.pages.length) {
        const firstSec = Math.min(...s.pages)
        if (!out.has(firstSec)) out.set(firstSec, knowledgeLabel(s))
      }
    }
    return out
  }
  if (k?.sections.length) {
    for (const [pg, node] of knowledgeSectionStarts(k)) out.set(pg, knowledgeLabel(node))
    return out
  }
  let last = ''
  for (const r of rows.value) {
    const clean = r.section === '未编号' ? (r.pageKindLabel || '') : stripSectionPrefix(r.section)
    if (clean && clean !== last) out.set(r.index, clean)
    last = clean || last
  }
  return out
})

/** 按知识点 / 节分组的页面列表，供左侧「页面」双列缩略图面板使用 */
const pageGroups = computed(() => {
  const groups: { key: string; title: string; rangeLabel: string; active: boolean; items: typeof rows.value }[] = []
  for (const r of rows.value) {
    const startLabel = sectionStarts.value.get(r.index)
    if (startLabel || !groups.length) {
      groups.push({
        key: `${r.index}-${startLabel || 'start'}`,
        title: startLabel || (r.pageKind && r.pageKind !== 'content' ? r.pageKindLabel || '导言' : '课件页面'),
        rangeLabel: '',
        active: false,
        items: [],
      })
    }
    groups[groups.length - 1].items.push(r)
  }
  for (const g of groups) {
    const nums = g.items.map((x) => x.index)
    g.rangeLabel = nums.length === 1 ? `第 ${nums[0]} 页` : `第 ${nums[0]}–${nums[nums.length - 1]} 页`
    g.active = nums.includes(index.value)
  }
  return groups
})

/** 当前页在哪一节、讲到哪些知识点（控制条上写出来，展示层隐去节号） */
const where = computed(() => {
  if (knowledge.value) {
    const section = sectionOfPage(knowledge.value, index.value)
    const points = pointsOfPage(knowledge.value, index.value).map(knowledgeLabel)
    const secTitle = section ? stripSectionPrefix(section.title) : ''
    return [secTitle, points.join('、')].filter(Boolean).join(' · ')
  }
  const sec = row.value?.section ?? ''
  return sec === '未编号' ? '' : stripSectionPrefix(sec)
})

const notesHasAlert = computed(() => Boolean(pageError.value) || reviewItems.value.length > 0)

watch([index, activeDrawer], async ([pg, drawer]) => {
  emit('page', pg)
  if (drawer === 'pages') {
    await nextTick()
    pagesBodyEl.value?.querySelector('.t-card.on')?.scrollIntoView({ block: 'nearest' })
  }
})

function openEditor() {
  void router.push(`/courses/${encodeURIComponent(chapterId.value)}/slides/${index.value}`)
}

/* ------------------------------------------------------------ 键盘：←/→ 翻页，空格播放 */

function onKey(event: KeyboardEvent) {
  const target = event.target as HTMLElement | null
  if (target && (target.closest('input, textarea, select, [contenteditable="true"], .el-select, video, audio') || event.ctrlKey || event.metaKey || event.altKey)) return
  if (event.key === 'ArrowRight' || event.key === 'PageDown') {
    event.preventDefault()
    next()
  } else if (event.key === 'ArrowLeft' || event.key === 'PageUp') {
    event.preventDefault()
    prev()
  } else if (event.key === ' ' && canPlay.value) {
    event.preventDefault()
    toggle()
  } else if (event.key === 'Escape' && activeDrawer.value) {
    event.preventDefault()
    closeDrawer()
  }
}

/* ------------------------------------------------------------ 滚轮：在课件上滚一下翻一页 */

const onWheel = createWheelPager({
  onPrev: () => prev(),
  onNext: () => {
    if (rows.value.some((r) => r.index > index.value)) next()
  },
})

/* ------------------------------------------------------------ 生命周期 */

/** 「播放」请求：这一章的页面明细可能还在路上，到了再放 */
let wantPlay = false
function requestPlay() {
  wantPlay = true
  emit('autoplayed')
  tryAutoplay()
}
function tryAutoplay() {
  if (!wantPlay || !rows.value.length) return
  wantPlay = false
  void play()
}

async function enterChapter() {
  userChoseSlides.value = false
  stopVideo(false)
  page.value = null
  panel.value = 'notes'
  autoTextPanel.value = false
  if (!rows.value.length) return
  const hadRemembered = lastPage.has(chapterId.value)
  const remembered = lastPage.get(chapterId.value) ?? rows.value[0].index
  let initialPage = rows.value.some((r) => r.index === remembered) ? remembered : rows.value[0].index
  let initialKv: KnowledgeVideo | null = null
  if (knowledgeVideos.value.length > 0 && !userChoseSlides.value) {
    const matchingKv = knowledgeVideos.value.find((v) => v.pages.includes(initialPage)) ?? null
    if (matchingKv) {
      initialKv = matchingKv
    } else if (!hadRemembered) {
      // 首次进章时切到第 1 段微课首屏；从编辑页改完封面/尾页返回时保留原页图，不强跳走
      initialKv = knowledgeVideos.value[0]
      if (initialKv.pages.length) initialPage = initialKv.pages[0]
    } else {
      userChoseSlides.value = true
    }
  }
  await show(initialPage)
  if (initialKv) {
    activeKpIndex.value = initialKv.index
    videoOn.value = true
    pendingSeek = timeline.value.find((t) => t.page === index.value)?.start ?? 0
  }
  tryAutoplay()
}

// 换章（或明细刚到）：回到那一章上次看的页
watch(() => `${chapterId.value}|${live.detail?.id === chapterId.value ? rows.value.length : 0}`, () => void enterChapter())
// 若知识点微课稍后到达且用户未主动切到课件页图，默认切入微课模式并同步到该微课首屏页
watch(
  () => knowledgeVideos.value.length,
  async (len) => {
    if (len > 0 && !videoOn.value && !userChoseSlides.value && rows.value.length > 0) {
      const hit = knowledgeVideos.value.find((v) => v.pages.includes(index.value)) ?? knowledgeVideos.value[0]
      activeKpIndex.value = hit.index
      await syncPageToKnowledgeVideo(hit)
      videoOn.value = true
      pendingSeek = timeline.value.find((t) => t.page === index.value)?.start ?? 0
    }
  },
)
// 明细重新取过（讲义改过、任务跑完、复核变化）：清页缓存、静默刷新当前页内容，并递增音视频版本号防止同名旧文件缓存
watch(
  () => live.detail,
  (detail) => {
    cache.clear()
    mediaRev.value += 1
    if (detail?.id === chapterId.value && rows.value.length && index.value) {
      const target = Math.min(Math.max(1, index.value), rows.value[rows.value.length - 1].index)
      const id = chapterId.value
      void load(target)
        .then((fresh) => {
          if (chapterId.value === id && index.value === target) page.value = fresh
        })
        .catch(() => undefined)
    }
  },
)

watch(
  () => props.jump,
  (value) => {
    if (value) void handleJump(value)
  },
)
watch(
  () => props.autoplay,
  (value) => {
    if (value) requestPlay()
  },
)

let releaseEmbeddedHost: (() => void) | null = null

onMounted(async () => {
  releaseEmbeddedHost = assistant.registerEmbeddedHost()
  window.addEventListener('keydown', onKey)
  await enterChapter()
  if (props.jump) await handleJump(props.jump)
  if (props.autoplay) requestPlay()
})

onBeforeUnmount(() => {
  releaseEmbeddedHost?.()
  releaseEmbeddedHost = null
  window.removeEventListener('keydown', onKey)
  window.clearTimeout(silentTimer)
})
</script>

<template>
  <EmptyState
    v-if="!rows.length"
    icon="presentation"
    :title="autoRendering ? '正在自动渲染课件画面…' : live.detail ? '暂无页面' : '加载中'"
  >
    <el-button v-if="autoRendering" size="small" loading disabled>完成后自动显示 PPT 画面</el-button>
    <template v-else-if="live.detail">
      <el-button size="small" :loading="startingRender" :disabled="!!chapterJob" @click="renderImages">解析并渲染画面</el-button>
      <el-button size="small" type="primary" @click="router.push('/courses?tab=overview&focus=generate')">前往生成</el-button>
    </template>
  </EmptyState>

  <div v-else class="slides-host">
    <div class="slides-studio" :class="{ 'drawer-open': Boolean(activeDrawer), 'drawer-dragging': drawerDragging }">
      <!-- 唯一左侧功能抽屉（互斥展开，由顶栏右侧按钮组切换） -->
      <aside
        v-if="activeDrawer"
        class="left-drawer"
        :style="{ width: `${drawerWidth}px` }"
        :aria-label="activeDrawer === 'tree' ? '章节目录' : activeDrawer === 'pages' ? '页面总览' : activeDrawer === 'notes' ? '本页文稿' : 'AI 备课助手'"
      >
        <div class="drawer-resizer" title="左右拖动调整抽屉宽度" @mousedown="startDrawerResize" />

        <!-- 目录抽屉（复用 CourseTree） -->
        <div v-if="activeDrawer === 'tree'" class="drawer-slot-wrap">
          <slot name="tree" :close="closeDrawer" />
        </div>

        <!-- 页面缩略图抽屉（双列网格，替代原底部缩略图条） -->
        <template v-else-if="activeDrawer === 'pages'">
          <header class="drawer-head">
            <div class="drawer-title">
              <span>页面总览</span>
              <span class="drawer-sub num">共 {{ total }} 页</span>
            </div>
            <button type="button" class="drawer-close" title="收起（Esc）" aria-label="收起页面总览" @click="closeDrawer">
              <AppIcon name="x" :size="15" />
            </button>
          </header>
          <div ref="pagesBodyEl" class="pages-body" data-scroll-key="slides-pages" role="listbox" aria-label="页面缩略图">
            <section v-for="g in pageGroups" :key="g.key" class="pg-group">
              <div class="pg-group-head" :class="{ active: g.active }">
                <span class="pg-group-title" :title="g.title">{{ g.title }}</span>
                <em class="pg-group-range num">{{ g.rangeLabel }}</em>
              </div>
              <div class="thumb-grid">
                <button
                  v-for="r in g.items"
                  :key="r.index"
                  type="button"
                  class="t-card"
                  :class="{ on: r.index === index, err: Boolean(r.error), warn: !r.error && (r.severe || r.under || r.review) }"
                  role="option"
                  :aria-selected="r.index === index"
                  :title="r.error ? `第 ${r.index} 页解析失败：${r.error}` : (r.topic || `第 ${r.index} 页`)"
                  @click="go(r.index)"
                >
                  <div class="t-media">
                    <img v-if="r.imageUrl" :src="fileUrl(r.imageUrl)" alt="" loading="lazy" draggable="false" />
                    <span v-else class="ph ph-text">{{ r.topic || `第 ${r.index} 页` }}</span>
                    <span class="t-no num">{{ r.index }}</span>
                  </div>
                  <div class="t-cap">{{ r.topic || `第 ${r.index} 页` }}</div>
                </button>
              </div>
            </section>
          </div>
        </template>

        <!-- 讲稿抽屉（统一仅展示口播讲稿，无讲义/原文冗余页签） -->
        <template v-else-if="activeDrawer === 'notes'">
          <header class="drawer-head">
            <div class="drawer-title">
              <span>本页讲稿</span>
              <span v-if="ready" class="drawer-sub muted num">{{ ready.chars }} 字</span>
            </div>
            <button type="button" class="drawer-close" title="收起（Esc）" aria-label="收起讲稿" @click="closeDrawer">
              <AppIcon name="x" :size="15" />
            </button>
          </header>

          <div class="notes-meta-bar">
            <span class="notes-meta-pg num">第 {{ index }} 页<template v-if="where"> · {{ where }}</template></span>
            <span class="notes-meta-kind">口播讲稿</span>
          </div>

          <div v-if="pageError" class="side-gen-error" role="alert">
            <div class="sge-head">
              <span class="chip chip--danger">解析失败</span>
              <span class="sge-title">本页读图或生成失败，图片内容未解析</span>
              <el-button size="small" type="danger" plain :loading="retryingPage" @click="regenCurrentPage">
                重试本页
              </el-button>
            </div>
            <p class="sge-detail">{{ pageError }}</p>
            <p class="sge-hint">请检查「设置 → 模型服务」中的视觉模型是否支持读图且已开通权限，修好后点「重试本页」。</p>
          </div>
          <ul v-if="reviewItems.length" class="side-review">
            <li v-for="(r, i) in reviewItems" :key="r.id ?? i">
              <span class="chip chip--warn">{{ r.kind }}</span>
              <span class="sr-text">{{ r.detail }}</span>
              <el-button v-if="r.id" size="small" text :loading="markingReview === r.id" @click="resolveReview(r.id)">标记已复核</el-button>
            </li>
          </ul>
          <div class="side-body" data-scroll-key="slides-notes" :class="{ dim: loading && !ready }">
            <template v-if="ready">
              <p v-if="scriptText" class="pre">{{ scriptText }}</p>
              <div v-else class="side-empty-gen">
                <p class="none">暂无讲稿</p>
                <div v-if="needsGeneration && (!chapterJob || chapterJob.kind === 'render')" class="side-empty-acts">
                  <el-button size="small" :loading="startingGen === 'notes'" :disabled="Boolean(startingGen)" @click="startChapterGen('notes')">
                    <AppIcon name="wand" :size="13" /> 生成讲稿
                  </el-button>
                  <el-button size="small" type="primary" :loading="startingGen === 'full'" :disabled="Boolean(startingGen)" @click="startChapterGen('full')">
                    <AppIcon name="film" :size="13" /> 一键生成到视频
                  </el-button>
                </div>
              </div>
            </template>
            <div v-else-if="!loading" class="side-error">
              <span class="none">读取失败</span>
              <el-button size="small" @click="retryPage">
                <AppIcon name="refresh" :size="13" /> 重试
              </el-button>
            </div>
          </div>
          <footer class="drawer-foot">
            <el-button size="small" @click="askCurrentPageRewrite">
              <AppIcon name="sparkles" :size="13" /> AI 改写本页
            </el-button>
            <el-button size="small" type="primary" @click="openEditor">
              <AppIcon name="pencil" :size="13" /> 编辑讲稿
            </el-button>
          </footer>
        </template>

        <!-- AI 改写讲稿抽屉（独立拆分，不与出题混杂） -->
        <AiAssistantDrawer v-else-if="activeDrawer === 'ai'" embedded locked-mode="rewrite" @close="closeDrawer" />
      </aside>

      <!-- 主舞台区：沉浸居中大屏 PPT / 微课视频 -->
      <div class="main">
        <div class="stage-inner">
          <!-- 顶栏：左侧播放/分段切换，右侧统一面板入口（目录 / 页面 / 讲稿 / AI）与下载 -->
          <div class="kp-video-bar">
            <template v-if="knowledgeVideos.length">
              <div class="mode-seg" role="tablist" aria-label="播放模式">
                <button
                  type="button"
                  role="tab"
                  :aria-selected="videoOn"
                  :class="{ on: videoOn }"
                  title="播放知识点微课视频"
                  @click="switchMode('video')"
                >
                  <AppIcon name="film" :size="12" /> 微课视频
                </button>
                <button
                  type="button"
                  role="tab"
                  :aria-selected="!videoOn"
                  :class="{ on: !videoOn }"
                  title="查看高清静态 PPT 课件页图"
                  @click="switchMode('slides')"
                >
                  <AppIcon name="presentation" :size="12" /> 课件页图
                </button>
              </div>

              <el-select
                :model-value="activeKpIndex"
                size="small"
                class="kvb-select"
                placeholder="选择微课分段"
                @change="onSelectKpVideo"
              >
                <template #label="{ label }">
                  <span class="kvb-selected" :title="String(label ?? '')">{{ label }}</span>
                </template>
                <el-option v-if="hasFullVideo" value="" :label="`整章完整视频（${course?.time ?? ''}）`" />
                <el-option
                  v-for="kv in knowledgeVideos"
                  :key="kv.index"
                  :value="kv.index"
                  :label="`${stripSectionPrefix(kv.section) ? stripSectionPrefix(kv.section) + ' · ' : ''}${kv.title}（${formatDuration(kv.seconds)}）`"
                />
              </el-select>

              <div class="kvb-nav">
                <el-button
                  size="small"
                  :disabled="!prevKpVideo"
                  :title="prevKpVideo ? `上一段：${prevKpVideo.title}` : '已是第一段'"
                  aria-label="上一段"
                  @click="playPrevSegment"
                >
                  <AppIcon name="skip-back" :size="13" />
                </el-button>
                <el-button
                  size="small"
                  :disabled="!nextKpVideo"
                  :title="nextKpVideo ? `下一段：${nextKpVideo.title}` : '已是最后一段'"
                  aria-label="下一段"
                  @click="playNextSegment"
                >
                  <AppIcon name="skip-forward" :size="13" />
                </el-button>
              </div>
            </template>

            <template v-else-if="kpNavItems.length">
              <div v-if="hasFullVideo" class="mode-seg" role="tablist" aria-label="播放模式">
                <button
                  type="button"
                  role="tab"
                  :aria-selected="videoOn"
                  :class="{ on: videoOn }"
                  @click="switchMode('video')"
                >
                  <AppIcon name="film" :size="12" /> 整章视频
                </button>
                <button
                  type="button"
                  role="tab"
                  :aria-selected="!videoOn"
                  :class="{ on: !videoOn }"
                  @click="switchMode('slides')"
                >
                  <AppIcon name="presentation" :size="12" /> 课件页图
                </button>
              </div>
              <span class="kvb-label"><AppIcon name="book-marked" :size="14" /> 知识点分段</span>
              <div class="kvb-chips">
                <button
                  v-for="kp in kpNavItems"
                  :key="kp.key"
                  type="button"
                  class="kvb-chip"
                  :class="{ on: kp.pages.includes(index) }"
                  :title="`${kp.label} · 第 ${pageRanges(kp.pages)} 页`"
                  @click="go(kp.startPage)"
                >
                  <span class="kvb-t" :title="kp.label">{{ kp.label }}</span>
                  <em class="num">第{{ pageRanges(kp.pages) }}页</em>
                </button>
              </div>
            </template>

            <div v-else-if="hasFullVideo" class="mode-seg" role="tablist" aria-label="播放模式">
              <button
                type="button"
                role="tab"
                :aria-selected="videoOn"
                :class="{ on: videoOn }"
                @click="switchMode('video')"
              >
                <AppIcon name="film" :size="12" /> 整章视频
              </button>
              <button
                type="button"
                role="tab"
                :aria-selected="!videoOn"
                :class="{ on: !videoOn }"
                @click="switchMode('slides')"
              >
                <AppIcon name="presentation" :size="12" /> 课件页图
              </button>
            </div>

            <div v-else-if="needsGeneration && (!chapterJob || chapterJob.kind === 'render')" class="kvb-gen-strip">
              <span class="kvb-unready">尚未生成讲稿</span>
              <el-button
                size="small"
                :loading="startingGen === 'notes'"
                :disabled="Boolean(startingGen)"
                @click="startChapterGen('notes')"
              >
                <AppIcon name="wand" :size="13" /> 生成本章讲稿<em class="paid">计费</em>
              </el-button>
              <el-button
                size="small"
                type="primary"
                :loading="startingGen === 'full'"
                :disabled="Boolean(startingGen)"
                @click="startChapterGen('full')"
              >
                <AppIcon name="film" :size="13" /> 一键生成本章视频<em class="paid">计费</em>
              </el-button>
              <el-dropdown
                v-if="courseBatchCount > 1"
                trigger="click"
                @command="(cmd: string) => startCourseBatchGen(cmd as 'notes' | 'full')"
              >
                <el-button size="small" :disabled="Boolean(startingGen)">
                  全课程（{{ courseBatchCount }} 章）<AppIcon name="chevron-down" :size="12" style="margin-left: 3px" />
                </el-button>
                <template #dropdown>
                  <el-dropdown-menu>
                    <el-dropdown-item command="notes">生成全课程讲稿 · 计费</el-dropdown-item>
                    <el-dropdown-item command="full">一键生成全课程视频 · 计费</el-dropdown-item>
                  </el-dropdown-menu>
                </template>
              </el-dropdown>
            </div>

            <div v-if="chapterJob && chapterJob.kind !== 'render'" class="kvb-gen-strip">
              <span class="chip chip--accent">{{ chapterJob.title }}</span>
              <span class="kvb-gen-stage num">{{ chapterJob.progress.stage || '进行中' }} · {{ Math.round(chapterJob.progress.percent ?? 0) }}%</span>
            </div>

            <span v-if="knowledgeVideos.length || !kpNavItems.length" class="kvb-spacer" />

            <div class="panel-seg" role="group" aria-label="课件面板切换">
              <button
                type="button"
                class="panel-seg-btn"
                :class="{ on: activeDrawer === 'tree' }"
                :aria-pressed="activeDrawer === 'tree'"
                title="章节与知识点目录"
                @click="openDrawer('tree')"
              >
                <AppIcon name="list-tree" :size="13" />
                <span>目录</span>
              </button>
              <button
                type="button"
                class="panel-seg-btn"
                :class="{ on: activeDrawer === 'pages' }"
                :aria-pressed="activeDrawer === 'pages'"
                :title="`页面缩略图总览（共 ${total} 页）`"
                @click="openDrawer('pages')"
              >
                <AppIcon name="layout-grid" :size="13" />
                <span>页面</span>
              </button>
              <button
                type="button"
                class="panel-seg-btn"
                :class="{ on: activeDrawer === 'notes' }"
                :aria-pressed="activeDrawer === 'notes'"
                title="当前页口播讲稿"
                @click="openDrawer('notes')"
              >
                <AppIcon name="file" :size="13" />
                <span>讲稿</span>
                <span v-if="notesHasAlert" class="panel-dot" :class="{ danger: Boolean(pageError) }" />
              </button>
              <button
                type="button"
                class="panel-seg-btn panel-seg-btn--ai"
                :class="{ on: activeDrawer === 'ai' }"
                :aria-pressed="activeDrawer === 'ai'"
                title="AI 改写讲稿（快捷键 Ctrl+J）"
                @click="openDrawer('ai')"
              >
                <AppIcon name="sparkles" :size="13" />
                <span>AI</span>
              </button>
            </div>

            <el-dropdown v-if="knowledgeVideos.length" trigger="click" class="kvb-dl-menu">
              <button type="button" class="kvb-dl" title="下载当前微课或打包下载全部微课">
                <AppIcon name="download" :size="13" /> 下载 <AppIcon name="chevron-down" :size="12" />
              </button>
              <template #dropdown>
                <el-dropdown-menu>
                  <el-dropdown-item v-if="activeKpVideo" class="kvb-dl-item">
                    <a
                      class="kvb-menu-link"
                      :href="api.knowledgeVideoDownloadUrl(chapterId, activeKpVideo.videoUrl, `${chapterId}-${activeKpVideo.title}.mp4`)"
                      :download="`${chapterId}-${activeKpVideo.title}.mp4`"
                    >
                      <AppIcon name="download" :size="13" /> 下载本段（{{ activeKpVideo.sizeMb.toFixed(1) }} MB）
                    </a>
                  </el-dropdown-item>
                  <el-dropdown-item v-else-if="hasFullVideo" class="kvb-dl-item">
                    <a class="kvb-menu-link" :href="api.downloadUrl(chapterId, 'video')">
                      <AppIcon name="download" :size="13" /> 下载整章完整视频
                    </a>
                  </el-dropdown-item>
                  <el-dropdown-item class="kvb-dl-item">
                    <a class="kvb-menu-link" :href="api.knowledgeVideosZipUrl(chapterId)">
                      <AppIcon name="download" :size="13" /> 打包下载全部 {{ knowledgeVideos.length }} 段 (.zip)
                    </a>
                  </el-dropdown-item>
                </el-dropdown-menu>
              </template>
            </el-dropdown>
          </div>

          <div class="stage" @wheel="onWheel">
            <video
              v-if="videoOn"
              :key="videoUrl"
              ref="videoEl"
              class="screen"
              :src="videoUrl"
              :poster="videoPosterUrl || undefined"
              controls
              playsinline
              preload="auto"
              @timeupdate="onVideoTime"
              @loadedmetadata="onVideoLoaded"
              @play="playing = true"
              @pause="playing = false"
              @ended="onVideoEnded"
            />
            <div v-else-if="imageUrl" class="screen-stage">
              <img class="screen" :src="fileUrl(imageUrl)" :alt="`第 ${index} 页`" draggable="false" />
            </div>
            <div v-else class="screen slide-text-card">
              <div class="stc-inner">
                <div class="stc-head">
                  <span class="chip chip--accent num">第 {{ index }} / {{ total }} 页</span>
                  <span v-if="row?.pageKind && row.pageKind !== 'content'" class="chip chip--outline">{{ row.pageKindLabel }}</span>
                  <span v-if="where" class="muted" :title="where">{{ where }}</span>
                  <span class="spacer" />
                  <span v-if="autoRendering" class="chip chip--accent">
                    正在自动渲染 PPT 画面{{ chapterJob?.progress?.percent ? `（${Math.round(chapterJob.progress.percent)}%）` : '…' }}
                  </span>
                  <span v-else class="chip chip--outline">课件文字预览</span>
                </div>
                <h3 class="stc-title" :title="ready?.topic || row?.topic || `第 ${index} 页`">
                  {{ ready?.topic || row?.topic || `第 ${index} 页` }}
                </h3>
                <div class="stc-body" @wheel="onCardWheel">
                  <p v-if="loading && !ready" class="none">加载中</p>
                  <pre v-else-if="rawText.trim()" class="stc-raw">{{ rawText }}</pre>
                  <p v-else class="none">本页未提取到文字内容（可能为封面或纯图片页）</p>
                </div>
                <div class="stc-foot">
                  <el-button v-if="autoRendering" size="small" loading disabled>
                    正在自动渲染画面，完成后自动显示…
                  </el-button>
                  <el-button v-else size="small" :loading="startingRender" :disabled="!!chapterJob" @click="renderImages">
                    <AppIcon name="presentation" :size="13" /> 解析并渲染画面
                  </el-button>
                </div>
              </div>
            </div>
          </div>

          <div v-if="cue && !burned" class="cue">{{ cue.text }}</div>

          <!-- 极简底栏：去掉常驻缩略图条，视频模式下不再重复放第二套播放按钮 -->
          <div class="controls">
            <div class="pager-pill">
              <button
                type="button"
                class="pg-btn"
                :disabled="index <= (rows[0]?.index ?? 1)"
                title="上一页（←）"
                aria-label="上一页"
                @click="prev"
              >
                <AppIcon name="chevron-left" :size="14" />
              </button>
              <button
                type="button"
                class="pg-num num"
                :class="{ on: activeDrawer === 'pages' }"
                title="点击打开或收起页面缩略图总览"
                @click="openDrawer('pages')"
              >
                <b>{{ index }}</b><span class="muted"> / {{ total }}</span>
              </button>
              <button
                type="button"
                class="pg-btn"
                :disabled="index >= (rows[rows.length - 1]?.index ?? 1)"
                title="下一页（→）"
                aria-label="下一页"
                @click="next"
              >
                <AppIcon name="chevron-right" :size="14" />
              </button>
            </div>

            <!-- 仅在静态页图模式下显示逐页音频播放按钮；视频模式直接用播放器自身控制条 -->
            <el-button v-if="!videoOn && canPlay" size="small" type="primary" @click="toggle">
              <AppIcon :name="playing ? 'pause' : 'play'" :size="13" /> {{ playing ? '暂停' : '播放' }}
            </el-button>

            <span class="where" :title="[row?.pageKindLabel, where, row?.topic].filter(Boolean).join(' · ') || undefined">
              <span v-if="row?.pageKind && row.pageKind !== 'content'" class="chip chip--outline where-kind">{{ row.pageKindLabel }}</span>
              <span v-if="where || row?.topic" class="where-rest">
                <b v-if="where" class="where-sec" :title="where">{{ where }}</b>
                <span v-if="row?.topic" class="topic" :title="row.topic">{{ where ? ' · ' : '' }}{{ row.topic }}</span>
              </span>
            </span>

            <span class="spacer" />
            <span v-if="!videoOn && (playing || currentTime)" class="ctrl-time mono num">
              {{ formatDuration(Math.max(0, pageTime)) }} / {{ formatDuration(pageSeconds) }}
            </span>
            <el-button v-if="activeDrawer !== 'notes'" size="small" @click="openEditor">
              <AppIcon name="pencil" :size="13" /> 编辑讲稿
            </el-button>
          </div>
        </div>
      </div>

      <audio
        ref="audioEl"
        class="hidden"
        :src="audioUrl || undefined"
        preload="auto"
        @timeupdate="onAudioTime"
        @loadedmetadata="onAudioTime"
        @canplay="onAudioReady"
        @ended="next"
      />
    </div>
  </div>
</template>

<style scoped>
.slides-host {
  container-type: inline-size;
  container-name: slides-pane;
  height: 100%;
  min-height: 0;
  overflow: hidden;
  background: var(--bg-app);
}

.slides-studio {
  position: relative;
  display: flex;
  height: 100%;
  min-height: 0;
  overflow: hidden;
  background: var(--bg-app);
}

.slides-studio.drawer-dragging {
  user-select: none;
}

/* ------------------------------------------------------------ 顶栏右侧统一面板切换组 */

.panel-seg {
  flex: 0 0 auto;
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 2px 3px;
  height: 30px;
  border: 1px solid var(--border);
  border-radius: var(--r-btn);
  background: var(--bg-elevated);
}

.panel-seg-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 5px;
  min-width: 62px;
  height: 24px;
  padding: 0 12px;
  border: 0;
  border-radius: 5px;
  background: transparent;
  color: var(--text-2);
  font-size: var(--fs-xs);
  font-weight: 500;
  white-space: nowrap;
  cursor: pointer;
  transition: background-color var(--dur-fast), color var(--dur-fast), box-shadow var(--dur-fast);
}

.panel-seg-btn:hover {
  background: color-mix(in srgb, var(--bg-surface) 60%, transparent);
  color: var(--text-1);
}

.panel-seg-btn.on {
  background: var(--bg-surface);
  color: var(--accent);
  font-weight: 600;
  box-shadow: inset 0 0 0 1px color-mix(in srgb, var(--accent) 30%, var(--border)), 0 1px 2px rgba(17, 24, 21, 0.06);
}

.panel-seg-btn--ai {
  color: var(--accent);
}

.panel-seg-btn--ai:hover {
  background: var(--accent-weak);
  color: var(--accent);
}

.panel-seg-btn--ai.on {
  background: var(--accent-btn-bg);
  color: var(--accent-btn-text);
  box-shadow: none;
}

.panel-dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--warn-fill);
  flex: 0 0 auto;
}

.panel-dot.danger {
  background: var(--danger);
}

/* ------------------------------------------------------------ 唯一左侧互斥单抽屉 */

.left-drawer {
  position: relative;
  flex: 0 0 auto;
  display: flex;
  flex-direction: column;
  min-height: 0;
  margin: 12px 0 12px 6px;
  border: 1px solid var(--border);
  border-radius: var(--r-card);
  background: var(--bg-surface);
  box-shadow: var(--shadow-2);
  overflow: hidden;
  z-index: 20;
}

.drawer-resizer {
  position: absolute;
  top: 0;
  bottom: 0;
  right: -5px;
  width: 10px;
  cursor: col-resize;
  z-index: 6;
}

.drawer-resizer::after {
  content: '';
  position: absolute;
  top: 0;
  bottom: 0;
  left: 50%;
  width: 3px;
  transform: translateX(-50%);
  border-radius: 2px;
  background: transparent;
  transition: background-color var(--dur-fast);
}

.drawer-resizer:hover::after {
  background: color-mix(in srgb, var(--accent) 42%, transparent);
}

.drawer-slot-wrap {
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
  overflow: hidden;
}

.drawer-head {
  flex: 0 0 auto;
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 10px 12px 10px 14px;
  border-bottom: 1px solid var(--border);
  background: var(--bg-topbar);
}

.drawer-title {
  display: flex;
  align-items: baseline;
  gap: 8px;
  font-size: var(--fs-md);
  font-weight: 700;
  color: var(--text-1);
}

.drawer-sub {
  font-size: var(--fs-xs);
  font-weight: 500;
  color: var(--text-3);
}

.drawer-close {
  margin-left: auto;
  flex: 0 0 auto;
  width: 26px;
  height: 26px;
  display: grid;
  place-items: center;
  padding: 0;
  border: 0;
  border-radius: var(--r-chip);
  background: transparent;
  color: var(--text-3);
  cursor: pointer;
  transition: background-color var(--dur-fast), color var(--dur-fast);
}

.drawer-close:hover {
  background: var(--bg-subtle);
  color: var(--text-1);
}

.drawer-head .drawer-close {
  margin-left: 0;
}

.drawer-head .drawer-title + .drawer-close {
  margin-left: auto;
}

.notes-meta-bar {
  flex: 0 0 auto;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 8px 16px;
  border-bottom: 1px dashed var(--border);
  font-size: var(--fs-xs);
  color: var(--text-3);
}

.notes-meta-pg {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.notes-meta-kind {
  flex: 0 0 auto;
  color: var(--accent);
  font-weight: 600;
}

.drawer-foot {
  flex: 0 0 auto;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 10px 14px;
  border-top: 1px solid var(--border);
  background: var(--bg-topbar);
}

.drawer-foot :deep(.el-button + .el-button) {
  margin-left: 0;
}

/* ------------------------------------------------------------ 页面单列缩略图面板（PPT 左侧栏风格） */

.pages-body {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding: 10px 12px 16px;
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.pg-group {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.pg-group-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  font-size: 11.5px;
  font-weight: 700;
  color: var(--text-2);
}

.pg-group-head.active {
  color: var(--accent);
}

.pg-group-title {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.pg-group-range {
  flex: 0 0 auto;
  font-style: normal;
  font-size: 11px;
  font-weight: 500;
  color: var(--text-3);
}

.thumb-grid {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  gap: 10px;
}

.t-card {
  display: flex;
  flex-direction: column;
  padding: 0;
  border: 1.5px solid var(--border);
  border-radius: 9px;
  background: var(--bg-surface);
  box-shadow: var(--shadow-1);
  overflow: hidden;
  text-align: left;
  cursor: pointer;
  transition: border-color var(--dur-fast), box-shadow var(--dur-fast), transform var(--dur-fast);
}

.t-card:hover {
  border-color: var(--border-strong);
  transform: translateY(-1px);
}

.t-card.on {
  border-color: var(--accent);
  box-shadow: 0 0 0 2px color-mix(in srgb, var(--accent) 20%, transparent);
}

.t-card.err {
  border-color: color-mix(in srgb, var(--danger) 65%, transparent);
}

.t-media {
  position: relative;
  width: 100%;
  aspect-ratio: 16 / 9;
  background: var(--bg-elevated);
  overflow: hidden;
}

.t-media img,
.t-media .ph {
  display: block;
  width: 100%;
  height: 100%;
  object-fit: cover;
}

.t-no {
  position: absolute;
  left: 6px;
  top: 6px;
  min-width: 20px;
  padding: 1px 6px;
  border-radius: var(--r-xs);
  background: rgb(15 18 24 / 78%);
  color: #fff;
  font-size: 10px;
  font-weight: 600;
  line-height: 15px;
  text-align: center;
}

.t-card.on .t-no {
  background: var(--accent);
}

.t-card.warn .t-no {
  background: var(--warn-fill);
  color: #2b1d07;
}

.t-card.err .t-no {
  background: var(--danger);
  color: #fff;
}

.t-cap {
  padding: 5px 7px;
  border-top: 1px solid var(--border);
  color: var(--text-2);
  font-size: 11px;
  line-height: 1.35;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.t-card.on .t-cap {
  color: var(--text-1);
  font-weight: 600;
}

/* ------------------------------------------------------------ 沉浸居中主舞台 */

.main {
  container-type: inline-size;
  container-name: slides-main;
  flex: 1;
  min-width: 0;
  min-height: 0;
  display: flex;
  flex-direction: column;
  align-items: center;
  padding: 12px 24px 14px;
  background: var(--bg-app);
}

.stage-inner {
  width: 100%;
  max-width: 1200px;
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
  gap: 10px;
}

/* ------------------------------------------------------------ 影院演示舞台 */

.stage {
  position: relative;
  flex: 1 1 auto;
  min-height: 220px;
  border: 1px solid var(--border);
  border-radius: var(--r-btn);
  background: var(--bg-stage);
  overflow: hidden;
}

/* 图和视频铺满舞台再按比例收进去：舞台高度跟着窗口变，图片不能把它撑大 */
.screen {
  position: absolute;
  inset: 0;
  width: 100%;
  height: 100%;
  object-fit: contain;
  display: block;
}

.screen-stage {
  position: absolute;
  inset: 16px;
  display: flex;
  align-items: center;
  justify-content: center;
  min-width: 0;
  min-height: 0;
}

.screen-stage img.screen {
  position: static;
  flex: 0 1 auto;
  width: auto;
  height: auto;
  min-width: 0;
  min-height: 0;
  max-width: 100%;
  max-height: 100%;
  object-fit: contain;
  border-radius: 6px;
  border: 1px solid var(--border-strong);
  box-shadow: 0 12px 32px -8px rgba(24, 26, 24, 0.16), 0 2px 6px rgba(24, 26, 24, 0.06);
  background: #ffffff;
}

:global([data-theme='dark']) .screen-stage img.screen {
  border-color: rgba(255, 255, 255, 0.10);
  box-shadow: 0 20px 48px rgba(0, 0, 0, 0.55);
}

video.screen {
  background: #141615;
}

.screen.blank {
  display: grid;
  place-items: center;
  color: var(--text-3);
  font-size: var(--fs-md);
}

/* 免渲染预检的课件文字预览卡：卡片本体保持实心白/炭纸面 */
.slide-text-card {
  display: flex;
  align-items: stretch;
  justify-content: center;
  padding: var(--sp-4);
  background: var(--bg-stage);
}

.stc-inner {
  width: min(760px, 100%);
  height: 100%;
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: 18px 22px 14px;
  border: 1px solid var(--border);
  border-radius: var(--r-panel);
  background: var(--bg-surface);
  box-shadow: 0 20px 44px rgb(0 0 0 / 42%);
  min-height: 0;
}

.stc-head {
  display: flex;
  align-items: center;
  gap: 8px;
  flex: 0 0 auto;
  min-width: 0;
}

.stc-head .muted {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.stc-title {
  margin: 0;
  flex: 0 0 auto;
  color: var(--text-1);
  font-size: var(--fs-lg);
  line-height: 1.4;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.stc-body {
  flex: 1;
  min-height: 0;
  overflow: auto;
  padding: 12px 14px;
  border-radius: var(--r-btn);
  background: var(--bg-app);
  border: 1px solid var(--border);
}

.stc-raw {
  margin: 0;
  color: var(--text-1);
  font-family: inherit;
  font-size: var(--fs-md);
  line-height: 1.85;
  white-space: pre-wrap;
  word-break: break-word;
}

.stc-foot {
  flex: 0 0 auto;
  display: flex;
  align-items: center;
  gap: 6px;
  color: var(--text-3);
  font-size: var(--fs-xs);
}

/* 按知识点视频 / 知识点分段顶栏（无框细线，与概览画布统一） */
.kp-video-bar {
  flex: 0 0 auto;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px 10px;
  min-width: 0;
  padding: 2px 0 10px;
  border-bottom: 1px solid var(--border);
  background: transparent;
}

.kvb-label {
  flex: 0 0 auto;
  display: inline-flex;
  align-items: center;
  gap: 5px;
  color: var(--text-2);
  font-size: var(--fs-xs);
  font-weight: 600;
  white-space: nowrap;
}

.kvb-select {
  flex: 1 1 160px;
  min-width: 130px;
  max-width: 260px;
}

.kvb-selected {
  display: block;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.kvb-chips {
  flex: 999 1 240px;
  min-width: 0;
  display: flex;
  align-items: center;
  gap: 6px;
  overflow-x: auto;
  padding: 2px 0;
}

.kvb-chip {
  flex: 0 0 auto;
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 3px 10px;
  border: 1px solid var(--border);
  border-radius: var(--r-pill);
  background: var(--bg-elevated);
  color: var(--text-2);
  font-size: var(--fs-xs);
  cursor: pointer;
  white-space: nowrap;
  transition: border-color var(--dur-fast), color var(--dur-fast), background-color var(--dur-fast);
}

.kvb-t {
  max-width: 170px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.kvb-chip:hover {
  border-color: var(--accent);
  color: var(--accent);
  background: var(--bg-surface);
}

.kvb-chip.here {
  border-color: color-mix(in srgb, var(--accent) 42%, transparent);
  background: var(--accent-weak);
  color: var(--accent);
  font-weight: 500;
}

.kvb-chip.on {
  border-color: var(--accent-btn-border);
  background: var(--accent-btn-bg);
  color: var(--accent-btn-text);
  font-weight: 600;
}

.kvb-chip em {
  font-style: normal;
  opacity: 0.9;
}

.kvb-dl {
  flex: 0 0 auto;
  display: inline-flex;
  align-items: center;
  gap: 5px;
  height: var(--h-ctl-sm);
  padding: 0 11px;
  border: 1px solid var(--btn-border);
  border-radius: var(--r-btn);
  background: var(--btn-bg);
  color: var(--text-1);
  font-size: var(--fs-xs);
  font-weight: 500;
  white-space: nowrap;
  transition: background-color var(--dur-fast), border-color var(--dur-fast), color var(--dur-fast);
}

.kvb-dl:hover {
  background: var(--btn-hover-bg);
  border-color: var(--btn-hover-border);
  box-shadow: var(--shadow-btn-hover);
  color: var(--text-1);
  text-decoration: none;
}

.kvb-dl--primary {
  background: var(--accent-btn-bg);
  border-color: var(--accent-btn-border);
  color: var(--accent-btn-text);
  font-weight: 600;
}

.kvb-dl--primary:hover {
  background: var(--accent-btn-hover);
  border-color: var(--accent-btn-hover);
  color: var(--accent-btn-text);
}

.mode-seg {
  flex: 0 0 auto;
  display: inline-flex;
  align-items: center;
  gap: 2px;
  padding: 2px 3px;
  height: 30px;
  border: 1px solid var(--border);
  border-radius: var(--r-btn);
  background: var(--bg-elevated);
}

.mode-seg button {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  height: 24px;
  padding: 0 10px;
  border: 0;
  border-radius: 5px;
  background: transparent;
  color: var(--text-2);
  font-size: var(--fs-xs);
  font-weight: 500;
  white-space: nowrap;
  cursor: pointer;
  transition: background-color var(--dur-fast), color var(--dur-fast), box-shadow var(--dur-fast);
}

.mode-seg button:hover {
  color: var(--text-1);
}

.mode-seg button.on {
  background: var(--bg-surface);
  color: var(--text-1);
  font-weight: 600;
  box-shadow: 0 1px 3px rgba(17, 24, 21, 0.08), 0 0 0 1px color-mix(in srgb, var(--border) 65%, transparent);
}

.kvb-nav {
  flex: 0 0 auto;
  display: inline-flex;
  align-items: center;
  gap: 4px;
}

.kvb-nav :deep(.el-button + .el-button) {
  margin-left: 0;
}

.kvb-nav :deep(.el-button > span) {
  display: inline-flex;
  align-items: center;
  gap: 3px;
}

.kvb-auto {
  flex: 0 0 auto;
  margin-right: 0;
  height: 24px;
}

.kvb-auto :deep(.el-checkbox__label) {
  font-size: var(--fs-xs);
  color: var(--text-2);
}

.kvb-spacer {
  flex: 1 1 8px;
}

.kvb-gen-strip {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}

.kvb-gen-strip :deep(.el-button + .el-button) {
  margin-left: 0;
}

.kvb-gen-strip :deep(.el-button > span) {
  display: inline-flex;
  align-items: center;
  gap: 5px;
}

.kvb-unready,
.kvb-gen-stage {
  font-size: var(--fs-xs);
  color: var(--text-3);
  white-space: nowrap;
}

.side-empty-gen {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.side-empty-acts {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.side-empty-acts :deep(.el-button + .el-button) {
  margin-left: 0;
}

.side-empty-acts :deep(.el-button > span) {
  display: inline-flex;
  align-items: center;
  gap: 5px;
}

.kvb-dl-menu {
  display: inline-flex;
  flex: 0 0 auto;
}

.kvb-dl-menu .kvb-dl {
  cursor: pointer;
}

:global(.el-dropdown-menu__item.kvb-dl-item) {
  padding: 0;
}

:global(.kvb-menu-link) {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  width: 100%;
  padding: 6px 14px;
  color: inherit;
  font-size: var(--fs-xs);
  text-decoration: none;
  white-space: nowrap;
}

:global(.kvb-menu-link:hover) {
  color: inherit;
  text-decoration: none;
}

.ph.ph-text {
  display: flex;
  align-items: flex-start;
  padding: 6px 6px 20px;
  font-size: 11px;
  line-height: 1.35;
  color: var(--text-2);
  text-align: left;
  overflow: hidden;
  word-break: break-all;
}

.back {
  position: absolute;
  top: 12px;
  right: 12px;
  display: inline-flex;
  align-items: center;
  gap: 5px;
  height: 28px;
  padding: 0 11px;
  border: 1px solid rgb(255 255 255 / 20%);
  border-radius: var(--r-btn);
  background: rgb(16 17 20 / 78%);
  backdrop-filter: blur(8px);
  color: #fff;
  font-size: var(--fs-xs);
  font-weight: 500;
  cursor: pointer;
}

.back:hover {
  background: rgb(16 17 20 / 92%);
}

.cue {
  flex: 0 0 auto;
  padding: 6px 14px;
  border-radius: var(--r-btn);
  background: var(--bg-elevated);
  color: var(--text-1);
  font-size: var(--fs-emph);
  font-weight: 500;
  line-height: 1.5;
  text-align: center;
}

/* ------------------------------------------------------------ 极简底栏 */

.controls {
  flex: 0 0 auto;
  display: flex;
  align-items: center;
  gap: 10px;
  min-width: 0;
  padding: 4px 2px 0;
  background: transparent;
}

.pager-pill {
  flex: 0 0 auto;
  display: inline-flex;
  align-items: center;
  gap: 1px;
  padding: 2px;
  border: 1px solid var(--btn-border);
  border-radius: var(--r-btn);
  background: var(--btn-bg);
}

.pg-btn {
  width: 28px;
  height: 26px;
  display: grid;
  place-items: center;
  padding: 0;
  border: 0;
  border-radius: 4px;
  background: transparent;
  color: var(--text-2);
  cursor: pointer;
  transition: background-color var(--dur-fast), color var(--dur-fast);
}

.pg-btn:hover:not(:disabled) {
  background: var(--bg-subtle);
  color: var(--text-1);
}

.pg-btn:disabled {
  opacity: 0.36;
  cursor: not-allowed;
}

.pg-num {
  display: inline-flex;
  align-items: baseline;
  gap: 2px;
  height: 22px;
  padding: 0 9px;
  border: 0;
  border-radius: 4px;
  background: transparent;
  color: var(--text-1);
  font-size: 12.5px;
  white-space: nowrap;
  cursor: pointer;
  transition: background-color var(--dur-fast), color var(--dur-fast);
}

.pg-num:hover,
.pg-num.on {
  background: var(--bg-subtle);
  color: var(--accent);
}

.controls :deep(.el-button) {
  flex-shrink: 0;
}

.controls .el-button + .el-button {
  margin-left: 0;
}

.ctrl-time {
  flex-shrink: 0;
  padding: 2px 8px;
  border-radius: var(--r-chip);
  background: var(--bg-elevated);
  border: 1px solid var(--border);
  color: var(--text-2);
  font-size: var(--fs-xs);
  white-space: nowrap;
}

.where {
  display: flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
  font-size: 13px;
}

.where-kind {
  flex: 0 0 auto;
}

.where-rest {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--text-2);
}

.where-sec {
  color: var(--text-1);
  font-weight: 600;
}

.where .topic {
  color: var(--text-2);
}

.muted {
  color: var(--text-3);
  font-size: var(--fs-sm);
}

/* ------------------------------------------------------------ 左侧文稿抽屉正文样式 */

.side-seg {
  display: inline-flex;
  align-items: center;
  gap: 2px;
  padding: 2px;
  border: 1px solid var(--border);
  border-radius: var(--r-btn);
  background: var(--bg-elevated);
}

.side-seg button {
  padding: 3px 10px;
  border: 0;
  border-radius: 4px;
  background: transparent;
  color: var(--text-2);
  font-size: var(--fs-sm);
  font-weight: 500;
  white-space: nowrap;
  cursor: pointer;
  transition: background-color var(--dur-fast), color var(--dur-fast), box-shadow var(--dur-fast);
}

.side-seg button:hover {
  color: var(--text-1);
}

.side-seg button.on {
  background: var(--bg-surface);
  color: var(--text-1);
  font-weight: 600;
  box-shadow: 0 1px 2px rgba(17, 24, 21, 0.08);
}

.side-count {
  white-space: nowrap;
}

.side-body {
  flex: 1;
  min-height: 0;
  overflow: auto;
  padding: 14px 16px 20px;
  color: var(--text-1);
  font-size: var(--fs-md);
  line-height: 1.88;
}

.side-body.dim {
  opacity: 0.5;
}

/* 本页解析/读图失败提示：绝不把读图失败藏在「3 字原文」里 */
.side-gen-error {
  flex: 0 0 auto;
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 10px 14px;
  border-bottom: 1px solid color-mix(in srgb, var(--danger) 30%, var(--border));
  background: var(--danger-weak);
  font-size: var(--fs-xs);
  line-height: 1.55;
}

.sge-head {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.sge-title {
  flex: 1;
  min-width: 0;
  color: var(--danger);
  font-weight: 600;
}

.sge-detail {
  margin: 0;
  color: var(--text-1);
  overflow-wrap: anywhere;
  font-family: var(--font-mono);
}

.sge-hint {
  margin: 0;
  color: var(--text-2);
}

/* 本页待复核：讲义栏顶上的一小段，条目多了自己滚 */
.side-review {
  flex: 0 0 auto;
  max-height: 34%;
  overflow: auto;
  margin: 0;
  padding: 10px 14px;
  list-style: none;
  display: flex;
  flex-direction: column;
  gap: 8px;
  border-bottom: 1px solid var(--border);
  background: var(--warn-weak);
  font-size: var(--fs-sm);
  line-height: 1.6;
}

.side-review li {
  display: flex;
  align-items: flex-start;
  gap: 8px;
}

.side-review .chip {
  flex: 0 0 auto;
}

.side-review .sr-text {
  flex: 1;
  min-width: 0;
  color: var(--text-1);
  overflow-wrap: anywhere;
}

.side-review .el-button {
  flex: 0 0 auto;
}

.side-body h4 {
  margin: 16px 0 8px;
  padding-bottom: 4px;
  border-bottom: 1px solid var(--border);
  font-size: var(--fs-emph);
  font-weight: 700;
  color: var(--text-1);
}

.side-body h4:first-child {
  margin-top: 0;
}

.side-body p {
  margin: 0 0 9px;
}

.side-body .bullet {
  position: relative;
  padding-left: 16px;
}

.side-body .bullet::before {
  content: '';
  position: absolute;
  left: 4px;
  top: 0.8em;
  width: 5px;
  height: 5px;
  border-radius: 50%;
  background: var(--accent-fill);
}

.side-body .aside {
  margin: 10px 0;
  padding: 9px 13px;
  border: 1px solid var(--border);
  border-radius: var(--r-btn);
  background: var(--bg-elevated);
  color: var(--text-2);
  font-size: var(--fs-sm);
  line-height: 1.78;
}

.side-body .pre {
  white-space: pre-wrap;
  word-break: break-word;
}

.none {
  color: var(--text-3);
}

.side-error {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 10px;
}

.side-error :deep(.el-button > span) {
  display: inline-flex;
  align-items: center;
  gap: 5px;
}

.hidden {
  display: none;
}

/* 按主舞台实际可用宽度收敛微课工具栏，保证单行不压扁 PPT */
@container slides-main (max-width: 720px) {
  .kp-video-bar {
    gap: 6px 8px;
    padding: 0 0 8px;
  }

  .kvb-select {
    flex: 1 1 130px;
    min-width: 110px;
    max-width: none;
  }
}

@container slides-main (max-width: 620px) {
  .kvb-nav-txt {
    display: none;
  }

  .kvb-nav :deep(.el-button) {
    padding: 5px 8px;
  }
}

/* 极窄视口下，左侧单抽屉自动切为悬浮卡片，始终不挤压主舞台 */
@container slides-pane (max-width: 900px) {
  .left-drawer {
    position: absolute;
    top: 12px;
    bottom: 12px;
    left: 12px;
    margin: 0;
    max-width: calc(100cqw - 24px);
    border-color: var(--border-strong);
    box-shadow: 0 18px 46px rgba(17, 24, 21, 0.16), 0 2px 8px rgba(17, 24, 21, 0.06);
  }

  .main {
    padding: 10px 14px 12px;
  }
}
</style>
