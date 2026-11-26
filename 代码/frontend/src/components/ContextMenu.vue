<script setup lang="ts">
/**
 * 通用右键菜单（桌面软件的那一套，不是网页下拉框）。
 *
 * 为什么不用 Element Plus 的 el-dropdown：它必须绑在一个触发元素上，而右键菜单的
 * 位置来自**鼠标坐标**，且要保证在只有 1280 宽（甚至更窄）的窗口里不被裁掉一半。
 * 这里补三件 EP 不给的事：
 *   1. **贴边翻转**——右边放不下就翻到鼠标左侧，下面放不下就整体翻上去，最后再钳进视口；
 *   2. **键盘可用**——打开即聚焦，↑↓ / Home / End 移动，Enter 执行，Esc 关闭（右键菜单的
 *      同一条路：Shift+F10 / 菜单键，由列表页传坐标过来）；
 *   3. **该关就关**——点外部、滚动（捕获阶段，面板里滚动也算）、窗口缩放 / 失焦都会关掉，
 *      避免菜单浮在那儿跟着页面跑。
 *
 * 关闭时会告诉调用方**为什么关**：只有 Esc 和"选中了某一项"才把焦点还回列表，
 * 点空白处关掉不该抢焦点。
 */
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'

import AppIcon from '@/components/AppIcon.vue'
import type { MenuCloseReason, MenuEntry } from '@/lib/menu'

const open = defineModel<boolean>('open', { required: true })

const props = withDefaults(
  defineProps<{
    /** 鼠标（或触发按钮）在视口里的坐标 */
    x: number
    y: number
    items: MenuEntry[]
    /** 表头：说明这份菜单是"对谁"操作，浮在别处时也不至于认错对象 */
    title?: string
    hint?: string
  }>(),
  { title: '', hint: '' },
)

const emit = defineEmits<{ select: [key: string]; close: [reason: MenuCloseReason] }>()

const el = ref<HTMLElement | null>(null)
const left = ref(0)
const top = ref(0)
const ready = ref(false)
const active = ref(-1)

/** 能被选中的项（分隔线与禁用项跳过） */
const selectable = computed(() =>
  props.items.map((item, index) => ({ item, index })).filter(({ item }) => !item.divider && !item.disabled).map(({ index }) => index),
)

const EDGE = 8
const OFFSET = 2

function clamp(value: number, min: number, max: number) {
  return Math.min(Math.max(value, min), Math.max(min, max))
}

/**
 * 量一下真实尺寸再定位：菜单高度随条目数变化，靠猜的 top 一定会在某些页面上溢出。
 * 先渲染成不可见（visibility:hidden）→ nextTick 拿到 offsetWidth/Height → 定坐标。
 */
async function place() {
  ready.value = false
  await nextTick()
  const node = el.value
  if (!node || !open.value) return
  const width = node.offsetWidth
  const height = node.offsetHeight

  let x = props.x + OFFSET
  let y = props.y + OFFSET
  // 右边 / 下面放不下时整体翻转（比"截掉一截"好用：老师正对着鼠标位置找菜单）
  if (x + width > window.innerWidth - EDGE) x = props.x - width - OFFSET
  if (y + height > window.innerHeight - EDGE) y = props.y - height - OFFSET

  left.value = clamp(x, EDGE, window.innerWidth - width - EDGE)
  top.value = clamp(y, EDGE, window.innerHeight - height - EDGE)
  ready.value = true
}

let reason: MenuCloseReason = 'outside'

function close(why: MenuCloseReason = 'outside') {
  if (!open.value) return
  reason = why
  open.value = false
}

function choose(item: MenuEntry) {
  if (item.divider || item.disabled || !item.key) return
  emit('select', item.key)
  close('select')
}

/* ------------------------------------------------------------------ 键盘 */

function onKeydown(event: KeyboardEvent) {
  const keys = selectable.value
  if (!keys.length) return
  const at = keys.indexOf(active.value)

  switch (event.key) {
    case 'ArrowDown':
      event.preventDefault()
      active.value = keys[(at + 1) % keys.length]
      break
    case 'ArrowUp':
      event.preventDefault()
      active.value = keys[(at - 1 + keys.length) % keys.length]
      break
    case 'Home':
      event.preventDefault()
      active.value = keys[0]
      break
    case 'End':
      event.preventDefault()
      active.value = keys[keys.length - 1]
      break
    case 'Enter':
    case ' ':
      event.preventDefault()
      choose(props.items[active.value] ?? {})
      break
    case 'Escape':
    case 'Tab':
      event.preventDefault()
      close('escape')
      break
    default:
      return
  }
  event.stopPropagation()
}

/* ------------------------------------------------- 关闭时机：外部 / 滚动 */

function onPointerDown(event: PointerEvent) {
  const target = event.target as Node | null
  if (target && el.value?.contains(target)) return
  close('outside')
}

function onContextMenu(event: MouseEvent) {
  const target = event.target as Node | null
  if (target && el.value?.contains(target)) return
  close('outside')
}

function onWindowChange() {
  close('outside')
}

/**
 * 菜单开着时，键盘操作一律归菜单——不管焦点此刻在哪。
 *
 * 菜单打开后会把焦点挪进来，但实测有时焦点还留在刚点的那一行上（比如选课触发了重绘），
 * 这时 Esc、↑↓、回车都落在列表上：Esc 关不掉菜单，方向键反而去切换课程。
 * 焦点已经在菜单里的按键由菜单自己的 keydown 处理，这里不重复处理。
 */
function onWindowKeydown(event: KeyboardEvent) {
  if (!open.value) return
  const target = event.target as Node | null
  if (target && el.value?.contains(target)) return
  if (!['Escape', 'Tab', 'ArrowDown', 'ArrowUp', 'Home', 'End', 'Enter', ' '].includes(event.key)) return
  onKeydown(event)
  if (open.value) el.value?.focus()
}

/** 滚动要分清是"页面在滚"还是"菜单自己条数太多在滚"——后者一滚就关会没法用 */
function onScroll(event: Event) {
  const target = event.target
  if (target instanceof Node && el.value?.contains(target)) return
  close('outside')
}

let bound = false

function bind() {
  if (bound) return
  bound = true
  // 捕获阶段：面板自己滚动时也要关，不要等冒泡（列表页会 stopPropagation）
  window.addEventListener('pointerdown', onPointerDown, true)
  window.addEventListener('contextmenu', onContextMenu, true)
  window.addEventListener('scroll', onScroll, true)
  window.addEventListener('resize', onWindowChange)
  window.addEventListener('blur', onWindowChange)
  window.addEventListener('keydown', onWindowKeydown, true)
}

function unbind() {
  if (!bound) return
  bound = false
  window.removeEventListener('pointerdown', onPointerDown, true)
  window.removeEventListener('contextmenu', onContextMenu, true)
  window.removeEventListener('scroll', onScroll, true)
  window.removeEventListener('resize', onWindowChange)
  window.removeEventListener('blur', onWindowChange)
  window.removeEventListener('keydown', onWindowKeydown, true)
}

watch(open, async (value) => {
  if (value) {
    active.value = -1
    await place()
    if (!open.value) return
    active.value = selectable.value[0] ?? -1
    bind()
    await nextTick()
    el.value?.focus()
  } else {
    unbind()
    ready.value = false
    active.value = -1
    emit('close', reason)
    reason = 'outside'
  }
})

// 菜单已经打开时在另一行右键：位置变了就重新贴边，别留在旧坐标上
watch([() => props.x, () => props.y], () => {
  if (open.value) void place()
})

watch(
  () => props.items,
  () => {
    active.value = selectable.value[0] ?? -1
  },
)

onBeforeUnmount(unbind)
</script>

<template>
  <Teleport to="body">
    <Transition name="ctx">
      <div
        v-if="open"
        ref="el"
        class="ctx"
        role="menu"
        tabindex="-1"
        :style="{ left: `${left}px`, top: `${top}px`, visibility: ready ? 'visible' : 'hidden' }"
        @contextmenu.prevent
        @keydown="onKeydown"
      >
        <div v-if="title" class="ctx-head">
          <b :title="title">{{ title }}</b>
          <span v-if="hint" class="ctx-meta num">{{ hint }}</span>
        </div>

        <template v-for="(item, index) in items" :key="item.key ?? `sep-${index}`">
          <div v-if="item.divider" class="ctx-sep" role="separator" />
          <button
            v-else
            type="button"
            role="menuitem"
            class="ctx-item"
            :class="{ 'is-active': index === active, 'is-danger': item.danger }"
            :disabled="item.disabled"
            tabindex="-1"
            @mouseenter="active = item.disabled ? -1 : index"
            @click="choose(item)"
          >
            <span class="ctx-ico"><AppIcon v-if="item.icon" :name="item.icon" :size="14" /></span>
            <span class="ctx-label">{{ item.label }}</span>
            <span v-if="item.hint" class="ctx-hint">{{ item.hint }}</span>
          </button>
        </template>
      </div>
    </Transition>
  </Teleport>
</template>

<style scoped>
.ctx {
  position: fixed;
  z-index: 3000;
  min-width: 236px;
  max-width: 300px;
  max-height: min(72vh, 560px);
  overflow: auto;
  padding: 5px;
  border: 1px solid var(--border);
  border-radius: var(--r-panel);
  background: var(--bg-elevated);
  box-shadow: var(--shadow-pop);
  color: var(--text-1);
  font-size: var(--fs-md);
  outline: none;
  user-select: none;
}

.ctx-head {
  display: flex;
  flex-direction: column;
  gap: 2px;
  padding: 6px 9px 8px;
  margin-bottom: 4px;
  border-bottom: 1px solid var(--border);
}

.ctx-head b {
  font-size: var(--fs-md);
  font-weight: 600;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.ctx-meta {
  color: var(--text-3);
  font-size: var(--fs-xs);
}

.ctx-sep {
  height: 1px;
  margin: 4px 7px;
  background: var(--border);
}

.ctx-item {
  display: flex;
  align-items: center;
  gap: 8px;
  width: 100%;
  padding: 6px 9px;
  border: 0;
  border-radius: 6px;
  background: transparent;
  color: var(--text-1);
  font-size: var(--fs-md);
  text-align: left;
  cursor: default;
}

.ctx-item .ctx-ico {
  flex: 0 0 16px;
  width: 16px;
  display: grid;
  place-items: center;
  color: var(--text-3);
}

.ctx-item .ctx-label {
  flex: 1;
  min-width: 0;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.ctx-item .ctx-hint {
  flex: 0 0 auto;
  color: var(--text-3);
  font-size: var(--fs-xs);
}

.ctx-item.is-active {
  background: var(--bg-subtle);
}

.ctx-item.is-active .ctx-ico {
  color: var(--text-2);
}

.ctx-item.is-danger {
  color: var(--danger);
}

.ctx-item.is-danger .ctx-ico {
  color: var(--danger);
}

.ctx-item.is-danger.is-active {
  background: var(--danger-weak);
}

.ctx-item:disabled {
  color: var(--text-3);
  opacity: 0.55;
}

.ctx-item:disabled .ctx-ico {
  color: var(--text-3);
}

/* 只动透明度和 2px 位移，120ms——老师机器性能参差 */
.ctx-enter-active,
.ctx-leave-active {
  transition: opacity 120ms ease-out, transform 120ms ease-out;
}

.ctx-enter-from,
.ctx-leave-to {
  opacity: 0;
  transform: translateY(-2px) scale(0.985);
}
</style>
