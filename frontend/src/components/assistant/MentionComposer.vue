<script setup lang="ts">
/** `@` 教学资源引用输入器：支持键入 `@` 或点「+ @ 引用」按知识点 / 课件页 / 章节 / 习题模糊检索并挂载胶囊上下文。 */
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'

import AppIcon from '@/components/AppIcon.vue'
import type { MentionCatalog, MentionItem, MentionKind } from '@/api/client'

const props = withDefaults(
  defineProps<{
    modelValue: string
    mentions: MentionItem[]
    catalog: MentionCatalog | null
    catalogLoading?: boolean
    busy?: boolean
    streaming?: boolean
    placeholder?: string
    submitLabel?: string
    focusToken?: number
    inline?: boolean
    maxLength?: number
  }>(),
  {
    catalogLoading: false,
    busy: false,
    streaming: false,
    placeholder: '输入 @ 引用知识点、课件页或习题，再写下你的教学要求…',
    submitLabel: '发送',
    focusToken: 0,
    inline: false,
    maxLength: 0,
  },
)

const emit = defineEmits<{
  'update:modelValue': [value: string]
  'add-mention': [item: MentionItem]
  'remove-mention': [id: string]
  'clear-mentions': []
  submit: []
  stop: []
}>()

const COLLAPSE_THRESHOLD = 2

const mentionsExpanded = ref(false)
const canCollapseMentions = computed(() => props.mentions.length > COLLAPSE_THRESHOLD)
const visibleMentions = computed(() => {
  if (!canCollapseMentions.value || mentionsExpanded.value) return props.mentions
  return props.mentions.slice(0, 1)
})
const hiddenMentionCount = computed(() => Math.max(0, props.mentions.length - visibleMentions.value.length))
const hiddenMentionTitle = computed(() =>
  props.mentions
    .slice(visibleMentions.value.length)
    .map((m) => `@${m.label}`)
    .join('、'),
)

watch(
  () => props.mentions.length,
  (len) => {
    if (len <= COLLAPSE_THRESHOLD) mentionsExpanded.value = false
  },
)

const textareaEl = ref<HTMLTextAreaElement | null>(null)
const listEl = ref<HTMLElement | null>(null)
const composing = ref(false)

/** `@` 弹窗状态：`triggerStart >= 0` 表示来自键入 `@`，`-1` 表示点按钮手动打开 */
const pickerOpen = ref(false)
const triggerStart = ref(-1)
const pickerQuery = ref('')
const pickerTab = ref<'all' | MentionKind>('all')
/** 默认只看当前章节的知识点/课件页/习题，需要跨章再切「全课」 */
const scopeMode = ref<'chapter' | 'course'>('chapter')
const activeIdx = ref(0)

const activeChapterId = computed(() => props.catalog?.activeChapterId ?? '')
const hasMultiChapters = computed(() => (props.catalog?.chapters.length ?? 0) > 1)

watch(activeChapterId, () => {
  scopeMode.value = 'chapter'
  pickerQuery.value = ''
})

const KIND_META: Record<MentionKind, { label: string; icon: string; tone: string }> = {
  point: { label: '知识点', icon: 'network', tone: 'point' },
  page: { label: '课件页', icon: 'presentation', tone: 'page' },
  chapter: { label: '章节', icon: 'book', tone: 'chapter' },
  question: { label: '习题', icon: 'graduation', tone: 'question' },
}

const selectedIds = computed(() => new Set(props.mentions.map((m) => m.id)))

/** 点按钮手动打开（triggerStart < 0）默认进入连续多选模式，不因点选一项而关闭浮层 */
const isMultiMode = computed(() => triggerStart.value < 0)

const allFilteredSelected = computed(
  () => filtered.value.length > 0 && filtered.value.every((it) => selectedIds.value.has(it.id)),
)

function byScope(items: MentionItem[], isChapterList = false): MentionItem[] {
  if (isChapterList || scopeMode.value === 'course' || !activeChapterId.value) return items
  return items.filter((it) => !it.chapterId || it.chapterId === activeChapterId.value)
}

const scopedPoints = computed(() => byScope(props.catalog?.points ?? []))
const scopedPages = computed(() => byScope(props.catalog?.pages ?? []))
const scopedChapters = computed(() => byScope(props.catalog?.chapters ?? [], true))
const scopedQuestions = computed(() => byScope(props.catalog?.questions ?? []))

const tabs = computed(() => [
  {
    id: 'all' as const,
    label: '全部',
    count: scopedPoints.value.length + scopedPages.value.length + scopedChapters.value.length + scopedQuestions.value.length,
  },
  { id: 'point' as const, label: '知识点', count: scopedPoints.value.length },
  { id: 'page' as const, label: '课件页', count: scopedPages.value.length },
  { id: 'chapter' as const, label: '章节', count: scopedChapters.value.length },
  { id: 'question' as const, label: '习题', count: scopedQuestions.value.length },
])

const pool = computed<MentionItem[]>(() => {
  if (pickerTab.value === 'point') return scopedPoints.value
  if (pickerTab.value === 'page') return scopedPages.value
  if (pickerTab.value === 'chapter') return scopedChapters.value
  if (pickerTab.value === 'question') return scopedQuestions.value
  return [...scopedPoints.value, ...scopedPages.value, ...scopedChapters.value, ...scopedQuestions.value]
})

const filtered = computed<MentionItem[]>(() => {
  const q = pickerQuery.value.trim().toLowerCase()
  const words = q.split(/\s+/).filter(Boolean)
  const squash = (s: string) => s.replace(/\s+/g, '')
  if (!words.length) {
    if (pickerTab.value === 'all') {
      return [
        ...scopedPoints.value.slice(0, 20),
        ...scopedPages.value.slice(0, 10),
        ...scopedChapters.value.slice(0, 6),
        ...scopedQuestions.value.slice(0, 6),
      ]
    }
    return pool.value.slice(0, 60)
  }
  return pool.value
    .filter((item) => {
      const hay = squash(`${item.label} ${item.sub ?? ''} ${item.brief ?? ''} ${item.chapterTitle ?? ''}`.toLowerCase())
      return words.every((w) => hay.includes(squash(w)))
    })
    .slice(0, 48)
})

watch(filtered, () => {
  activeIdx.value = 0
})

watch(
  () => props.focusToken,
  async () => {
    await nextTick()
    textareaEl.value?.focus()
  },
)

function autoResize() {
  const el = textareaEl.value
  if (!el) return
  el.style.height = 'auto'
  el.style.height = `${Math.min(168, Math.max(58, el.scrollHeight))}px`
}

watch(
  () => props.modelValue,
  () => void nextTick(autoResize),
  { immediate: true },
)

function syncTriggerFromCursor() {
  const el = textareaEl.value
  if (!el) return
  const pos = el.selectionStart ?? props.modelValue.length
  const before = props.modelValue.slice(0, pos)
  const match = /(?:^|[\s，。；：、！？,.!?()（）])[@＠]([^\s@＠]{0,30})$/.exec(before)
  if (match) {
    const atPos = before.lastIndexOf(match[0].includes('＠') ? '＠' : '@')
    triggerStart.value = atPos
    pickerQuery.value = match[1] ?? ''
    if (!pickerOpen.value) {
      pickerTab.value = 'all'
      pickerOpen.value = true
    }
  } else if (triggerStart.value >= 0) {
    closePicker()
  }
}

function onInput(event: Event) {
  const target = event.target as HTMLTextAreaElement
  emit('update:modelValue', target.value)
  void nextTick(() => {
    autoResize()
    if (!composing.value) syncTriggerFromCursor()
  })
}

function openManualPicker() {
  if (pickerOpen.value && triggerStart.value < 0) {
    closePicker()
    return
  }
  triggerStart.value = -1
  pickerQuery.value = ''
  pickerTab.value = scopedPoints.value.length > 0 ? 'point' : 'all'
  pickerOpen.value = true
  activeIdx.value = 0
}

function closePicker() {
  pickerOpen.value = false
  triggerStart.value = -1
  pickerQuery.value = ''
}

function clearInlineAtToken() {
  if (triggerStart.value >= 0 && textareaEl.value) {
    const pos = textareaEl.value.selectionStart ?? props.modelValue.length
    const nextText = props.modelValue.slice(0, triggerStart.value) + props.modelValue.slice(pos)
    emit('update:modelValue', nextText)
    const caret = triggerStart.value
    triggerStart.value = -1
    pickerQuery.value = ''
    void nextTick(() => {
      if (textareaEl.value) {
        textareaEl.value.setSelectionRange(caret, caret)
      }
    })
  }
}

function toggleItem(item: MentionItem | undefined, keepOpen = true) {
  if (!item) return
  if (triggerStart.value >= 0) {
    clearInlineAtToken()
  }
  if (selectedIds.value.has(item.id)) {
    emit('remove-mention', item.id)
  } else {
    emit('add-mention', item)
  }
  if (!keepOpen) {
    closePicker()
    void nextTick(() => textareaEl.value?.focus())
  }
}

function pickItem(item: MentionItem | undefined) {
  if (!item) return
  // 手动打开「@ 引用上下文」时支持连续多选/取消勾选；键入 `@` 触发的快捷补全则选中并自动收起继续打字
  if (isMultiMode.value) {
    toggleItem(item, true)
    return
  }
  clearInlineAtToken()
  if (!selectedIds.value.has(item.id)) {
    emit('add-mention', item)
  }
  closePicker()
  void nextTick(() => textareaEl.value?.focus())
}

function toggleSelectAllFiltered() {
  if (!filtered.value.length) return
  if (allFilteredSelected.value) {
    for (const item of filtered.value) {
      if (selectedIds.value.has(item.id)) {
        emit('remove-mention', item.id)
      }
    }
    return
  }
  for (const item of filtered.value) {
    if (selectedIds.value.has(item.id)) continue
    emit('add-mention', item)
  }
}

function finishMultiSelect() {
  closePicker()
  void nextTick(() => textareaEl.value?.focus())
}

function moveActive(delta: number) {
  const n = filtered.value.length
  if (!n) return
  activeIdx.value = (activeIdx.value + delta + n) % n
  void nextTick(() => listEl.value?.querySelector('.mp-item.on')?.scrollIntoView({ block: 'nearest' }))
}

function onKeyDown(e: KeyboardEvent) {
  if (composing.value) return
  if (pickerOpen.value) {
    if (e.key === 'ArrowDown') {
      e.preventDefault()
      moveActive(1)
      return
    }
    if (e.key === 'ArrowUp') {
      e.preventDefault()
      moveActive(-1)
      return
    }
    if (e.key === 'Enter' || e.key === 'Tab') {
      if (filtered.value.length) {
        e.preventDefault()
        pickItem(filtered.value[activeIdx.value])
        return
      }
    }
    if (e.key === 'Escape') {
      e.preventDefault()
      closePicker()
      return
    }
  }
  if (!props.inline && e.key === 'Enter' && !e.shiftKey) {
    e.preventDefault()
    if (!props.busy && props.modelValue.trim()) emit('submit')
  }
}

function onDocumentClick(e: MouseEvent) {
  if (!pickerOpen.value) return
  const target = e.target as HTMLElement | null
  if (target?.closest('.mc-wrap')) return
  closePicker()
}

onMounted(() => document.addEventListener('mousedown', onDocumentClick))
onBeforeUnmount(() => document.removeEventListener('mousedown', onDocumentClick))
</script>

<template>
  <div class="mc-wrap" :class="{ 'is-inline': inline }">
    <!-- `@` 浮层候选菜单 -->
    <div v-if="pickerOpen" class="mp-pop" role="listbox" aria-label="选择要引用的教学资源">
      <div class="mp-head">
        <div class="mp-tabs">
          <button
            v-for="t in tabs"
            :key="t.id"
            type="button"
            class="mp-tab"
            :class="{ on: pickerTab === t.id }"
            @mousedown.prevent="pickerTab = t.id"
          >
            {{ t.label }}
            <em class="num">{{ t.count }}</em>
          </button>
        </div>
        <div v-if="hasMultiChapters" class="mp-scope" role="group" aria-label="引用范围">
          <button
            type="button"
            class="mp-scope-btn"
            :class="{ on: scopeMode === 'chapter' }"
            @mousedown.prevent="scopeMode = 'chapter'"
          >
            本章
          </button>
          <button
            type="button"
            class="mp-scope-btn"
            :class="{ on: scopeMode === 'course' }"
            @mousedown.prevent="scopeMode = 'course'"
          >
            全课
          </button>
        </div>
        <button type="button" class="mp-close" aria-label="关闭引用列表" @mousedown.prevent="closePicker">
          <AppIcon name="x" :size="13" />
        </button>
      </div>
      <div class="mp-search">
        <AppIcon name="search" :size="13" />
        <input
          v-model="pickerQuery"
          type="text"
          placeholder="筛选知识点、页码、章节或习题…"
          @keydown.down.prevent="moveActive(1)"
          @keydown.up.prevent="moveActive(-1)"
          @keydown.enter.prevent="pickItem(filtered[activeIdx])"
          @keydown.esc.prevent="closePicker"
        />
      </div>
      <div ref="listEl" class="mp-list">
        <div v-if="catalogLoading && !filtered.length" class="mp-empty muted">正在读取课程知识点索引…</div>
        <button
          v-for="(item, idx) in filtered"
          :key="item.id"
          type="button"
          class="mp-item"
          role="option"
          :aria-selected="selectedIds.has(item.id)"
          :class="{ on: idx === activeIdx, picked: selectedIds.has(item.id) }"
          @mousemove="activeIdx = idx"
          @mousedown.prevent="pickItem(item)"
        >
          <span
            class="mp-box"
            :class="{ checked: selectedIds.has(item.id) }"
            title="勾选 / 取消勾选（支持多选）"
            @mousedown.prevent.stop="toggleItem(item, true)"
          >
            <AppIcon v-if="selectedIds.has(item.id)" name="check" :size="11" :stroke="2.5" />
          </span>
          <span class="mp-kind" :class="`k--${KIND_META[item.kind].tone}`">
            <AppIcon :name="KIND_META[item.kind].icon" :size="12" />
            {{ KIND_META[item.kind].label }}
          </span>
          <span class="mp-main">
            <span class="mp-label">{{ item.label }}</span>
            <span v-if="item.sub" class="mp-sub">{{ item.sub }}</span>
          </span>
        </button>
        <div v-if="!catalogLoading && !filtered.length" class="mp-empty muted">
          未找到匹配项，试试更换关键词或切换分类
        </div>
      </div>
      <div class="mp-foot">
        <span class="mp-count num">
          已选 <b>{{ mentions.length }}</b> 项
        </span>
        <div class="mp-foot-ops">
          <button
            v-if="filtered.length"
            type="button"
            class="mp-link"
            @mousedown.prevent="toggleSelectAllFiltered"
          >
            {{ allFilteredSelected ? '取消全选' : '全选当前' }}
          </button>
          <button
            v-if="mentions.length"
            type="button"
            class="mp-link danger"
            @mousedown.prevent="emit('clear-mentions')"
          >
            清空
          </button>
          <button type="button" class="mp-done" @mousedown.prevent="finishMultiSelect">完成</button>
        </div>
      </div>
    </div>

    <!-- 已挂载的 @ 胶囊栏 + 手动引用入口（超过 2 项自动折叠，点展开查看全部） -->
    <div class="mc-mentions" :class="{ expanded: mentionsExpanded && canCollapseMentions }">
      <button
        type="button"
        class="mc-add-btn"
        :class="{ on: pickerOpen }"
        title="点击或直接输入 @ 引用知识点、课件页、章节或已有习题"
        @click="openManualPicker"
      >
        <span class="at-sym">@</span>
        <span>引用上下文</span>
      </button>
      <span
        v-for="m in visibleMentions"
        :key="m.id"
        class="mc-pill"
        :class="`k--${KIND_META[m.kind].tone}`"
        :title="m.sub ? `${m.label}（${m.sub}）` : m.label"
      >
        <AppIcon :name="KIND_META[m.kind].icon" :size="11" />
        <span class="mc-pill-txt">@{{ m.label }}</span>
        <button
          type="button"
          class="mc-pill-x"
          :aria-label="`移除引用 ${m.label}`"
          @click="emit('remove-mention', m.id)"
        >
          ×
        </button>
      </span>
      <button
        v-if="canCollapseMentions"
        type="button"
        class="mc-fold-btn num"
        :title="mentionsExpanded ? '收起已选引用' : `展开其余 ${hiddenMentionCount} 项：${hiddenMentionTitle}`"
        @click="mentionsExpanded = !mentionsExpanded"
      >
        <span>{{ mentionsExpanded ? `收起 (${mentions.length})` : `+${hiddenMentionCount} 项` }}</span>
        <AppIcon :name="mentionsExpanded ? 'chevron-up' : 'chevron-down'" :size="11" />
      </button>
      <button
        v-if="canCollapseMentions"
        type="button"
        class="mc-clear-btn"
        title="清空全部 @ 引用"
        @click="emit('clear-mentions')"
      >
        清空
      </button>
    </div>

    <!-- 文本输入 + 提交栏 -->
    <div class="mc-box">
      <textarea
        ref="textareaEl"
        class="mc-input"
        :value="modelValue"
        :placeholder="placeholder"
        :maxlength="maxLength || undefined"
        :disabled="busy && !streaming"
        rows="2"
        @input="onInput"
        @click="syncTriggerFromCursor"
        @compositionstart="composing = true"
        @compositionend="composing = false; syncTriggerFromCursor()"
        @keydown="onKeyDown"
      />
      <div class="mc-foot">
        <template v-if="inline">
          <span class="mc-hint muted">键入 <code>@</code> 引用课件页、知识点或已有习题</span>
          <span v-if="maxLength" class="mc-hint muted num">{{ modelValue.length }} / {{ maxLength }}</span>
        </template>
        <template v-else>
          <div class="mc-foot-left">
            <slot name="foot-left">
              <span class="mc-hint muted">键入 <code>@</code> 引用知识点 · <code>Enter</code> 发送 · <code>Shift+Enter</code> 换行</span>
            </slot>
          </div>
          <div class="mc-btns">
            <el-button
              v-if="streaming"
              size="small"
              type="danger"
              plain
              @click="emit('stop')"
            >
              停止
            </el-button>
            <el-button
              v-else
              size="small"
              type="primary"
              :loading="busy"
              :disabled="!modelValue.trim()"
              @click="emit('submit')"
            >
              {{ submitLabel }}
            </el-button>
          </div>
        </template>
      </div>
    </div>
  </div>
</template>

<style scoped>
.mc-wrap {
  position: relative;
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.mp-pop {
  position: absolute;
  left: 0;
  right: 0;
  bottom: calc(100% + 8px);
  z-index: 40;
  border: 1px solid var(--border-strong);
  border-radius: var(--r-card);
  background: var(--bg-surface);
  box-shadow: var(--shadow-2);
  overflow: hidden;
  display: flex;
  flex-direction: column;
  max-height: 345px;
}

.mc-wrap.is-inline .mp-pop {
  position: static;
  order: 3;
  max-height: 290px;
  box-shadow: var(--shadow-1);
}

.mp-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
  padding: 6px 8px;
  border-bottom: 1px solid var(--border);
  background: var(--bg-subtle);
}

.mp-tabs {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
}

.mp-tab {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 2px 8px;
  border: 0;
  border-radius: var(--r-chip);
  background: transparent;
  color: var(--text-2);
  font-size: var(--fs-xs);
  cursor: pointer;
}

.mp-tab em {
  font-style: normal;
  opacity: 0.7;
  font-size: 11px;
}

.mp-tab.on {
  background: var(--bg-surface);
  color: var(--text-1);
  font-weight: 600;
  box-shadow: 0 1px 2px rgba(0, 0, 0, 0.06);
}

.mp-close {
  width: 24px;
  height: 24px;
  display: grid;
  place-items: center;
  border: 0;
  border-radius: var(--r-sm);
  background: transparent;
  color: var(--text-3);
  cursor: pointer;
}

.mp-scope {
  display: inline-flex;
  align-items: center;
  gap: 2px;
  padding: 2px;
  border-radius: 6px;
  background: var(--bg-muted);
  flex: 0 0 auto;
}

.mp-scope-btn {
  border: 0;
  border-radius: 4px;
  padding: 2px 6px;
  background: transparent;
  color: var(--text-3);
  font-size: 11px;
  cursor: pointer;
  user-select: none;
}

.mp-scope-btn.on {
  background: var(--bg-surface);
  color: var(--accent);
  font-weight: 600;
}

.mp-close:hover {
  background: var(--bg-hover);
  color: var(--text-1);
}

.mp-search {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 6px 10px;
  border-bottom: 1px solid var(--border);
  color: var(--text-3);
}

.mp-search input {
  flex: 1;
  min-width: 0;
  border: 0;
  outline: none;
  background: transparent;
  color: var(--text-1);
  font-size: var(--fs-sm);
}

.mp-list {
  flex: 1;
  overflow-y: auto;
  padding: 4px;
}

.mp-item {
  width: 100%;
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 6px 8px;
  border: 0;
  border-radius: var(--r-sm);
  background: transparent;
  color: var(--text-1);
  text-align: left;
  cursor: pointer;
}

.mp-item.on {
  background: var(--bg-hover);
}

.mp-item.picked .mp-label {
  color: var(--accent);
}

.mp-box {
  flex: 0 0 auto;
  width: 15px;
  height: 15px;
  border: 1.5px solid var(--border-strong);
  border-radius: 4px;
  background: var(--bg-surface);
  display: grid;
  place-items: center;
  color: #fff;
  transition: border-color var(--dur-fast), background-color var(--dur-fast);
}

.mp-box.checked {
  border-color: var(--accent);
  background: var(--accent);
}

.mp-foot {
  flex: 0 0 auto;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 6px 10px;
  border-top: 1px solid var(--border);
  background: var(--bg-subtle);
  font-size: 11.5px;
}

.mp-count {
  color: var(--text-2);
}

.mp-count b {
  color: var(--accent);
}

.mp-foot-ops {
  display: inline-flex;
  align-items: center;
  gap: 8px;
}

.mp-link {
  border: 0;
  padding: 2px 4px;
  background: transparent;
  color: var(--text-2);
  font-size: 11.5px;
  cursor: pointer;
}

.mp-link:hover {
  color: var(--accent);
}

.mp-link.danger:hover {
  color: var(--el-color-danger, #c43e3e);
}

.mp-done {
  border: 0;
  border-radius: var(--r-btn);
  padding: 3px 11px;
  background: var(--accent-btn-bg);
  color: var(--accent-btn-text);
  font-size: 11.5px;
  font-weight: 600;
  cursor: pointer;
}

.mp-done:hover {
  filter: brightness(1.06);
}

.mp-kind {
  flex: 0 0 auto;
  display: inline-flex;
  align-items: center;
  gap: 3px;
  padding: 2px 6px;
  border-radius: var(--r-sm);
  font-size: 11px;
  font-weight: 600;
}

.mp-main {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 1px;
}

.mp-label {
  font-size: var(--fs-sm);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.mp-sub {
  font-size: 11px;
  color: var(--text-3);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.mp-check {
  color: var(--accent);
  flex: 0 0 auto;
}

.mp-empty {
  padding: 16px 10px;
  text-align: center;
  font-size: var(--fs-xs);
}

.mc-mentions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 5px;
}

.mc-mentions.expanded {
  max-height: 112px;
  overflow-y: auto;
  padding-right: 2px;
}

.mc-fold-btn {
  display: inline-flex;
  align-items: center;
  gap: 2px;
  padding: 2px 7px;
  border: 1px solid var(--border);
  border-radius: var(--r-chip);
  background: var(--bg-elevated);
  color: var(--text-2);
  font-size: 11px;
  cursor: pointer;
  white-space: nowrap;
}

.mc-fold-btn:hover {
  border-color: var(--accent);
  color: var(--accent);
}

.mc-clear-btn {
  border: 0;
  padding: 2px 4px;
  background: transparent;
  color: var(--text-3);
  font-size: 11px;
  cursor: pointer;
  white-space: nowrap;
}

.mc-clear-btn:hover {
  color: var(--el-color-danger, #c43e3e);
}

.mc-add-btn {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 2px 8px;
  border: 1px dashed var(--border-strong);
  border-radius: var(--r-btn);
  background: var(--bg-surface);
  color: var(--text-2);
  font-size: var(--fs-xs);
  cursor: pointer;
  transition: border-color var(--dur-fast), color var(--dur-fast), background-color var(--dur-fast);
}

.mc-add-btn:hover,
.mc-add-btn.on {
  border-color: var(--accent);
  color: var(--accent);
  background: var(--accent-soft);
}

.at-sym {
  font-weight: 700;
}

.mc-pill {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  max-width: 210px;
  padding: 2px 7px;
  border-radius: var(--r-chip);
  font-size: var(--fs-xs);
  font-weight: 500;
}

.mc-pill-txt {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.mc-pill-x {
  border: 0;
  padding: 0 2px;
  background: transparent;
  color: inherit;
  opacity: 0.7;
  cursor: pointer;
  line-height: 1;
}

.mc-pill-x:hover {
  opacity: 1;
}

.k--point {
  background: color-mix(in srgb, #0c7483 13%, transparent);
  color: #0c7483;
}
:global(.dark) .k--point {
  color: #4cc9d8;
}

.k--page {
  background: color-mix(in srgb, #2871b2 13%, transparent);
  color: #2871b2;
}
:global(.dark) .k--page {
  color: #6ab0f3;
}

.k--chapter {
  background: color-mix(in srgb, #5d57ac 13%, transparent);
  color: #5d57ac;
}
:global(.dark) .k--chapter {
  color: #9f99f0;
}

.k--question {
  background: color-mix(in srgb, #c67227 14%, transparent);
  color: #b46117;
}
:global(.dark) .k--question {
  color: #ebb068;
}

.mc-box {
  border: 1px solid var(--border-strong);
  border-radius: var(--r-card);
  background: var(--bg-surface);
  transition: border-color var(--dur-fast), box-shadow var(--dur-fast);
}

.mc-box:focus-within {
  border-color: var(--accent);
  box-shadow: 0 0 0 2px var(--accent-soft);
}

.mc-input {
  width: 100%;
  box-sizing: border-box;
  border: 0;
  outline: none;
  resize: none;
  padding: 9px 11px 4px;
  background: transparent;
  color: var(--text-1);
  font-family: inherit;
  font-size: var(--fs-sm);
  line-height: 1.55;
}

.mc-input::placeholder {
  color: var(--text-3);
}

.mc-foot {
  display: flex;
  flex-wrap: nowrap;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 4px 8px 7px 8px;
}

.mc-foot-left {
  flex: 1 1 auto;
  min-width: 0;
  display: inline-flex;
  align-items: center;
  gap: 6px;
}

.mc-hint {
  min-width: 0;
  font-size: 11px;
  line-height: 1.45;
}

.mc-hint code {
  padding: 0 4px;
  border-radius: 3px;
  background: var(--bg-subtle);
  font-size: 10.5px;
}

.mc-btns {
  flex: 0 0 auto;
  margin-left: auto;
  display: inline-flex;
  align-items: center;
  gap: 6px;
}
</style>
