<script setup lang="ts">
/** 全局搜索（Ctrl+K）：页面、课程、当前课程的各页。回车跳转，Esc 关闭。 */
import { computed, nextTick, ref, watch } from 'vue'
import { NavigationFailureType, isNavigationFailure, useRouter } from 'vue-router'

import AppIcon from '@/components/AppIcon.vue'
import { stripSectionPrefix } from '@/lib/format'
import { useLiveStore } from '@/stores/live'

const open = defineModel<boolean>('open', { default: false })

const live = useLiveStore()
const router = useRouter()
const query = ref('')
const at = ref(0)
const inputEl = ref<HTMLInputElement | null>(null)
const listEl = ref<HTMLElement | null>(null)

interface Hit {
  key: string
  icon: string
  label: string
  hint: string
  run: () => void
}

const PAGES = [
  { to: '/courses', icon: 'library', label: '课程' },
  { to: '/courses?tab=slides', icon: 'presentation', label: '课件' },
  { to: '/courses?tab=exercises', icon: 'list-tree', label: '习题' },
  { to: '/courses?tab=exams', icon: 'file', label: '试卷' },
  { to: '/courses?tab=graph', icon: 'network', label: '知识图谱' },
  { to: '/ask', icon: 'messages', label: '自由提问' },
  { to: '/tasks', icon: 'list-checks', label: '任务' },
  { to: '/settings', icon: 'settings', label: '设置' },
  { to: '/setup', icon: 'rocket', label: '初始设置' },
]

const all = computed<Hit[]>(() => {
  const hits: Hit[] = PAGES.map((p) => ({
    key: `page:${p.to}`,
    icon: p.icon,
    label: p.label,
    hint: '页面',
    run: () => void router.push(p.to),
  }))
  for (const g of live.groups) {
    if (!g.virtual) {
      hits.push({
        key: `group:${g.id}`,
        icon: 'library',
        label: g.name,
        hint: `课程 · ${g.chapters.length} 章`,
        run: async () => {
          const nav = await router.push('/courses')
          if (isNavigationFailure(nav, NavigationFailureType.aborted)) return
          void live.selectGroup(g.id)
        },
      })
    }
    for (const c of g.chapters) {
      if (c.summary) {
        hits.push({
          key: `course:${c.id}`,
          icon: 'book',
          label: c.summary.title.replace(/\.(pptx?|pdf)$/i, ''),
          hint: `${g.name} · ${c.summary.pages} 页`,
          run: async () => {
            const nav = await router.push('/courses?tab=slides')
            if (isNavigationFailure(nav, NavigationFailureType.aborted)) return
            void live.selectCourse(c.id)
          },
        })
      } else {
        hits.push({
          key: `pending:${c.id}`,
          icon: 'file',
          label: c.id.replace(/\.(pptx?|pdf)$/i, ''),
          hint: `${g.name} · 未生成`,
          run: async () => {
            const nav = await router.push({ path: '/courses', query: { tab: 'overview', chapter: c.id } })
            if (isNavigationFailure(nav, NavigationFailureType.aborted)) return
            void live.selectGroup(g.id)
          },
        })
      }
    }
  }
  const course = live.currentCourse
  const courseLabel = (course?.title ?? '').replace(/\.(pptx?|pdf)$/i, '')
  for (const row of live.detail?.pageRows ?? []) {
    const sec = row.section === '未编号' ? (row.pageKindLabel || '') : stripSectionPrefix(row.section)
    hits.push({
      key: `slide:${row.index}`,
      icon: 'presentation',
      label: row.topic || `第 ${row.index} 页`,
      hint: `${courseLabel} · 第 ${row.index} 页${sec ? ` · ${sec}` : ''}`,
      run: () => void router.push(`/courses/${encodeURIComponent(live.currentId)}/slides/${row.index}`),
    })
  }
  return hits
})

const shown = computed(() => {
  const words = query.value.trim().toLowerCase().split(/\s+/).filter(Boolean)
  if (!words.length) return all.value.filter((h) => !h.key.startsWith('slide:')).slice(0, 12)
  // 比较时去掉空格：页名写的是「第 12 页」，老师搜「第12页」「第12」也要能找到
  const squash = (s: string) => s.replace(/\s+/g, '')
  return all.value
    .filter((h) => {
      const text = squash(`${h.label} ${h.hint}`.toLowerCase())
      return words.every((w) => text.includes(squash(w)))
    })
    .slice(0, 30)
})

watch(open, async (value) => {
  if (!value) return
  query.value = ''
  at.value = 0
  await nextTick()
  inputEl.value?.focus()
})

watch(query, () => {
  at.value = 0
})

function pick(hit: Hit | undefined) {
  if (!hit) return
  open.value = false
  hit.run()
}

function move(step: number) {
  const n = shown.value.length
  if (!n) return
  at.value = (at.value + step + n) % n
  void nextTick(() => listEl.value?.querySelector('.hit.on')?.scrollIntoView({ block: 'nearest' }))
}
</script>

<template>
  <Teleport to="body">
    <div v-if="open" class="mask" @mousedown.self="open = false">
      <div class="box" role="dialog" aria-label="搜索">
        <div class="head">
          <AppIcon name="search" :size="16" />
          <input
            ref="inputEl"
            v-model="query"
            placeholder="搜索页面、课程、讲义页"
            @keydown.down.prevent="move(1)"
            @keydown.up.prevent="move(-1)"
            @keydown.enter.prevent="pick(shown[at])"
            @keydown.esc.prevent="open = false"
          />
          <span class="kbd">Esc</span>
        </div>
        <div ref="listEl" class="hits">
          <button
            v-for="(hit, i) in shown"
            :key="hit.key"
            class="hit"
            :class="{ on: i === at }"
            @mousemove="at = i"
            @click="pick(hit)"
          >
            <AppIcon :name="hit.icon" :size="15" />
            <span class="label">{{ hit.label }}</span>
            <span class="hint">{{ hit.hint }}</span>
          </button>
          <p v-if="!shown.length" class="none">无匹配结果</p>
        </div>
      </div>
    </div>
  </Teleport>
</template>

<style scoped>
.mask {
  position: fixed;
  inset: 0;
  z-index: 3000;
  display: flex;
  justify-content: center;
  align-items: flex-start;
  padding-top: 14vh;
  background: rgba(15, 18, 28, 0.34);
  backdrop-filter: blur(4px);
}

.box {
  width: min(600px, calc(100vw - 32px));
  border: 1px solid var(--border);
  border-radius: var(--r-card);
  background: var(--bg-surface);
  box-shadow: var(--shadow-pop);
  overflow: hidden;
}

.head {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 12px 16px;
  border-bottom: 1px solid var(--border);
  color: var(--text-3);
}

.head input {
  flex: 1;
  min-width: 0;
  border: 0;
  outline: 0;
  background: transparent;
  font-size: var(--fs-emph);
  color: var(--text-1);
}

.hits {
  max-height: 46vh;
  overflow: auto;
  padding: 6px;
}

.hit {
  width: 100%;
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 8px 10px;
  border: 0;
  border-radius: var(--r-btn);
  background: transparent;
  color: var(--text-2);
  text-align: left;
  cursor: pointer;
}

.hit.on {
  background: var(--accent-weak);
  color: var(--accent);
}

.label {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--text-1);
}

.hit.on .label {
  color: var(--accent);
  font-weight: 600;
}

.hint {
  flex: 0 0 auto;
  max-width: 50%;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--text-3);
  font-size: var(--fs-sm);
}

.none {
  margin: 0;
  padding: 20px;
  text-align: center;
  color: var(--text-3);
}
</style>
