<script setup lang="ts">
/** 并排的课件预览：某一章某一页的渲染图、主题、讲义。习题栏右边用它（点题目、页码、知识点只换这里，不跳走）。
 *  `highlight` 里的词在讲义里标出来（点的是哪个知识点就标哪个）。 */
import { computed, ref, watch } from 'vue'
import { useRouter } from 'vue-router'

import AppIcon from '@/components/AppIcon.vue'
import { rememberPage } from '@/components/course/SlidesPane.vue'
import { api, fileUrl, type PageDetail } from '@/api/client'
import { shortCourseName } from '@/lib/format'
import { parseNoteBlocks } from '@/lib/notes'
import { useLiveStore } from '@/stores/live'

const props = defineProps<{
  chapterId: string
  page: number
  /** 这一章有哪些页（翻页用）；不给就只显示这一页 */
  pages?: number[]
  highlight?: string
  closable?: boolean
}>()

const emit = defineEmits<{
  'update:page': [page: number]
  close: []
}>()

const router = useRouter()
const live = useLiveStore()
const detail = ref<PageDetail | null>(null)
const loading = ref(false)
const failed = ref(false)
const panel = ref<'notes' | 'text'>('notes')

const cache = new Map<string, Promise<PageDetail>>()
function load(id: string, n: number) {
  const key = `${id}#${n}`
  let hit = cache.get(key)
  if (!hit) {
    hit = api.page(id, n)
    cache.set(key, hit)
    hit.catch(() => cache.delete(key))
  }
  return hit
}

watch(
  () => live.detail,
  () => {
    cache.clear()
    const id = props.chapterId
    const n = props.page
    if (!id || !n) return
    void load(id, n)
      .then((next) => {
        if (props.chapterId === id && props.page === n) detail.value = next
      })
      .catch(() => undefined)
  },
)

watch(
  () => [props.chapterId, props.page] as const,
  async ([id, n]) => {
    if (!id || !n) {
      detail.value = null
      return
    }
    loading.value = true
    failed.value = false
    try {
      const next = await load(id, n)
      if (props.chapterId === id && props.page === n) {
        detail.value = next
        if (!(next.noteFile || next.note || '').trim() && (next.rawText || '').trim()) {
          panel.value = 'text'
        }
      }
    } catch {
      if (props.chapterId === id && props.page === n) {
        detail.value = null
        failed.value = true
      }
    } finally {
      loading.value = false
    }
  },
  { immediate: true },
)

const at = computed(() => props.pages?.indexOf(props.page) ?? -1)
const prevPage = computed(() => (props.pages && at.value > 0 ? props.pages[at.value - 1] : null))
const nextPage = computed(() => (props.pages && at.value >= 0 && at.value < props.pages.length - 1 ? props.pages[at.value + 1] : null))

const blocks = computed(() => parseNoteBlocks(detail.value?.noteFile || detail.value?.note || ''))

/**
 * 要标出来的词：
 * 1) 先把完整短语和按「与 / 和 / 的 / 标点」切出的子短语放进去；
 * 2) 若某个短语（如「课程结构」）在当前页讲义/原文里未直接命中（如原文写的是「课程整体结构」），
 *    回退拆分为 2 字及以上的中文词块或英文缩写（如「课程」「结构」），解决点击知识点芯片零高亮的问题。
 */
const STOP_WORDS = new Set(['什么', '如何', '怎样', '哪些', '基本', '主要', '常见', '一般', '以及', '通过', '进行'])

function subChunks(phrase: string, corpusLower: string): string[] {
  const out: string[] = []
  for (const m of phrase.matchAll(/[A-Za-z0-9.+-]{2,}/g)) {
    out.push(m[0])
  }
  for (const m of phrase.matchAll(/[\u4e00-\u9fff]{2,}/g)) {
    const cjk = m[0]
    if (cjk.length === 2) {
      if (!STOP_WORDS.has(cjk)) out.push(cjk)
      continue
    }
    // 先试首尾词块与双字步进切分（如「课程结构」→「课程」「结构」，「数字视频基础」→「数字」「视频」「基础」）
    const structured = new Set<string>([cjk.slice(0, 2), cjk.slice(-2)])
    for (let i = 0; i + 2 <= cjk.length; i += 2) structured.add(cjk.slice(i, i + 2))
    const hits = [...structured].filter((w) => !STOP_WORDS.has(w) && (!corpusLower || corpusLower.includes(w)))
    if (hits.length) {
      out.push(...hits)
    } else {
      // 步进切分都未命中时，回退试探滑动双字块（如「计算机视觉」→「视觉」「算机」里只保留命中的）
      for (let i = 0; i + 2 <= cjk.length; i += 1) {
        const bi = cjk.slice(i, i + 2)
        if (!STOP_WORDS.has(bi) && (!corpusLower || corpusLower.includes(bi))) out.push(bi)
      }
    }
  }
  return out
}

const pattern = computed(() => {
  const raw = props.highlight?.trim()
  if (!raw) return null
  const stripped = raw.replace(/^\d+(?:\.\d+)*\s*/, '').trim()
  const corpus = [detail.value?.noteFile, detail.value?.note, detail.value?.rawText].filter(Boolean).join('\n').toLowerCase()
  const basePhrases = [
    raw,
    stripped,
    ...stripped.split(/[与和及或的之在对中于跟同、，,。；;：:·\-—/\\\s（）()《》“”"']+/),
  ].filter((w) => w.length >= 2 && !STOP_WORDS.has(w))

  const candidates = new Set<string>(basePhrases)
  for (const w of basePhrases) {
    if (!corpus || !corpus.includes(w.toLowerCase())) {
      for (const sub of subChunks(w, corpus)) candidates.add(sub)
    }
  }
  const unique = [...candidates].filter((w) => w.length >= 2).sort((x, y) => y.length - x.length)
  if (!unique.length) return null
  return new RegExp(unique.map((w) => w.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')).join('|'), 'gi')
})

/** 把一段文字按要标的词切开 */
function parts(text: string): { text: string; hit: boolean }[] {
  const re = pattern.value
  if (!re) return [{ text, hit: false }]
  const out: { text: string; hit: boolean }[] = []
  let from = 0
  for (const m of text.matchAll(re)) {
    const at = m.index ?? 0
    if (at > from) out.push({ text: text.slice(from, at), hit: false })
    out.push({ text: m[0], hit: true })
    from = at + m[0].length
  }
  if (from < text.length) out.push({ text: text.slice(from), hit: false })
  return out
}

/**
 * 留在课程页里，切到「课件」栏停在这一页。
 * 以前是直接进讲义编辑器：整页换掉，课程树和题目都看不到了（老师说像全屏）。
 */
async function openInSlides() {
  rememberPage(props.chapterId, props.page)
  if (live.currentId !== props.chapterId) await live.selectCourse(props.chapterId)
  await router.replace({ path: '/courses', query: { tab: 'slides' } })
}
</script>

<template>
  <div class="preview">
    <div class="pv-head">
      <span class="pv-title" :title="[shortCourseName(chapterId), `第 ${page} 页`, detail?.topic].filter(Boolean).join(' · ')">
        <b>{{ shortCourseName(chapterId) }}</b> · 第 {{ page }} 页<template v-if="detail?.topic"> · {{ detail.topic }}</template>
      </span>
      <span class="spacer" />
      <div class="pv-nav">
        <el-button size="small" text :disabled="prevPage === null" title="上一页" @click="prevPage !== null && emit('update:page', prevPage)">
          <AppIcon name="chevron-left" :size="14" />
        </el-button>
        <el-button size="small" text :disabled="nextPage === null" title="下一页" @click="nextPage !== null && emit('update:page', nextPage)">
          <AppIcon name="chevron-right" :size="14" />
        </el-button>
        <el-button v-if="closable" size="small" text title="隐藏课件预览" aria-label="隐藏课件预览" @click="emit('close')">
          <AppIcon name="x" :size="14" />
        </el-button>
      </div>
    </div>

    <div class="pv-image" :class="{ dim: loading }">
      <div v-if="detail?.imageUrl" class="pv-frame">
        <img :src="fileUrl(detail.imageUrl)" :alt="`第 ${page} 页`" draggable="false" />
      </div>
      <div v-else-if="detail && !loading && !failed" class="pv-text-card">
        <b :title="detail.topic || `第 ${page} 页`">{{ detail.topic || `第 ${page} 页` }}</b>
        <p>{{ (detail.rawText || '').trim().slice(0, 140) || '本页暂未渲染画面，仅显示文字层' }}</p>
        <span class="pv-hint">生成视频时自动渲染高清画面</span>
      </div>
      <span v-else class="none">{{ loading ? '加载中' : failed ? '读取失败' : '暂无渲染图' }}</span>
    </div>

    <div class="pv-tabs" role="tablist">
      <div class="pv-seg">
        <button type="button" role="tab" :aria-selected="panel === 'notes'" :class="{ on: panel === 'notes' }" @click="panel = 'notes'">讲义</button>
        <button type="button" role="tab" :aria-selected="panel === 'text'" :class="{ on: panel === 'text' }" @click="panel = 'text'">课件原文</button>
      </div>
      <span class="spacer" />
      <el-button size="small" text type="primary" @click="openInSlides">
        <AppIcon name="arrow-up-right" :size="13" /> 在课件中查看
      </el-button>
    </div>

    <div class="pv-body">
      <template v-if="detail && panel === 'notes'">
        <template v-if="blocks.length">
          <component
            :is="b.kind === 'heading' ? 'h4' : 'p'"
            v-for="(b, i) in blocks"
            :key="i"
            :class="{ bullet: b.kind === 'bullet', aside: b.kind === 'ai' || b.kind === 'extra' }"
          >
            <template v-for="(seg, j) in parts(b.text)" :key="j">
              <mark v-if="seg.hit">{{ seg.text }}</mark>
              <template v-else>{{ seg.text }}</template>
            </template>
          </component>
        </template>
        <p v-else class="none">暂无讲义</p>
      </template>
      <p v-else-if="detail" class="pre">
        <template v-for="(seg, j) in parts(detail.rawText || '暂无文字')" :key="j">
          <mark v-if="seg.hit">{{ seg.text }}</mark>
          <template v-else>{{ seg.text }}</template>
        </template>
      </p>
    </div>
  </div>
</template>

<style scoped>
.preview {
  display: flex;
  flex-direction: column;
  min-height: 0;
  height: 100%;
  border: 1px solid var(--border);
  border-radius: var(--r-card);
  background: var(--bg-surface);
  box-shadow: var(--shadow-1);
  overflow: hidden;
}

.pv-head,
.pv-tabs {
  flex: 0 0 auto;
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 8px 10px 8px 14px;
  border-bottom: 1px solid var(--border);
  background: var(--bg-elevated);
}

.pv-tabs {
  border-top: 1px solid var(--border);
  padding: 7px 10px;
}

.pv-nav {
  flex: 0 0 auto;
  display: inline-flex;
  align-items: center;
  gap: 2px;
}

.pv-nav :deep(.el-button + .el-button) {
  margin-left: 0;
}

.pv-title {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--text-2);
  font-size: var(--fs-sm);
}

.pv-title b {
  color: var(--text-1);
}

/* 图钉在框里等比缩放：框矮的时候（知识图谱右栏）图的百分比高度算不出来，会压到下面的标签上 */
.pv-image {
  position: relative;
  flex: 0 0 auto;
  display: grid;
  place-items: center;
  aspect-ratio: 4 / 3;
  max-height: 46%;
  overflow: hidden;
  padding: 12px;
  background: var(--bg-stage);
}

.pv-frame {
  position: absolute;
  inset: 12px;
  display: flex;
  align-items: center;
  justify-content: center;
  min-width: 0;
  min-height: 0;
}

.pv-image img {
  flex: 0 1 auto;
  max-width: 100%;
  max-height: 100%;
  min-width: 0;
  min-height: 0;
  width: auto;
  height: auto;
  object-fit: contain;
  display: block;
  border-radius: var(--r-btn);
  border: 1px solid rgb(255 255 255 / 14%);
  box-shadow: 0 12px 30px rgb(0 0 0 / 45%), 0 2px 6px rgb(0 0 0 / 26%);
  background: #ffffff;
}

.pv-image .none {
  color: rgb(255 255 255 / 78%);
}

.pv-image.dim {
  opacity: 0.72;
}

.pv-text-card {
  width: 100%;
  max-height: 100%;
  padding: 12px 14px;
  border: 1px solid var(--border);
  border-radius: var(--r-btn);
  background: var(--bg-surface);
  box-shadow: 0 14px 32px rgb(0 0 0 / 38%);
  display: flex;
  flex-direction: column;
  gap: 6px;
  overflow: hidden;
}

.pv-text-card b {
  font-size: var(--fs-sm);
  color: var(--text-1);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.pv-text-card p {
  margin: 0;
  font-size: var(--fs-xs);
  color: var(--text-2);
  line-height: 1.55;
  display: -webkit-box;
  -webkit-line-clamp: 3;
  line-clamp: 3;
  -webkit-box-orient: vertical;
  overflow: hidden;
}

.pv-hint {
  margin-top: auto;
  color: var(--text-3);
  font-size: 11px;
}

.pv-seg {
  display: inline-flex;
  align-items: center;
  gap: 2px;
  padding: 2px;
  border: 1px solid var(--border);
  border-radius: var(--r-pill);
  background: var(--bg-app);
}

.pv-seg button {
  padding: 3px 10px;
  border: 0;
  border-radius: var(--r-pill);
  background: transparent;
  color: var(--text-2);
  font-size: var(--fs-sm);
  font-weight: 500;
  cursor: pointer;
  transition: background-color var(--dur-fast), color var(--dur-fast), box-shadow var(--dur-fast);
}

.pv-seg button:hover {
  color: var(--text-1);
}

.pv-seg button.on {
  background: var(--bg-surface);
  color: var(--accent);
  font-weight: 600;
  box-shadow: var(--shadow-1);
}

.pv-body {
  flex: 1;
  min-height: 0;
  overflow: auto;
  padding: 14px 16px 18px;
  color: var(--text-1);
  font-size: var(--fs-md);
  line-height: 1.85;
}

.pv-body h4 {
  margin: 12px 0 6px;
  font-size: var(--fs-emph);
  font-weight: 700;
  color: var(--text-1);
}

.pv-body h4:first-child {
  margin-top: 0;
}

.pv-body p {
  margin: 0 0 8px;
}

.pv-body .bullet {
  position: relative;
  padding-left: 16px;
}

.pv-body .bullet::before {
  content: '';
  position: absolute;
  left: 4px;
  top: 0.78em;
  width: 5px;
  height: 5px;
  border-radius: 50%;
  background: var(--accent);
}

.pv-body .aside {
  margin: 8px 0;
  padding: 9px 12px;
  border-left: 2.5px solid var(--accent-fill);
  border-radius: 0 var(--r-btn) var(--r-btn) 0;
  background: var(--bg-elevated);
  color: var(--text-2);
  font-size: var(--fs-sm);
  line-height: 1.75;
}

.pv-body .pre {
  white-space: pre-wrap;
  word-break: break-word;
}

mark {
  padding: 1px 5px;
  margin: 0 1px;
  border-radius: var(--r-xs);
  background: var(--warn-weak);
  box-shadow: inset 0 0 0 1px color-mix(in srgb, var(--warn) 34%, transparent);
  color: var(--text-1);
  font-weight: 600;
}

.none {
  color: var(--text-3);
  font-size: var(--fs-sm);
}
</style>
