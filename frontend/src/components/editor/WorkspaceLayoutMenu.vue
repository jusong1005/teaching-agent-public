<script setup lang="ts">
/**
 * 讲义编辑页顶栏「工作区排版」可视化弹出面板：
 *  - 4 套带真实比例线框缩略图的内置场景预设（专注双栏 / AI 左三栏 / AI 右三栏 / 上下提词器）；
 *  - 4 个独立工作区模块快捷开关（页面 / 生成 / 文稿 / AI）与当前停靠槽位指示；
 *  - 一键互换 AI 左右位置、自定义保存个人排版、一键恢复默认。
 */
import { computed, nextTick, onBeforeUnmount, onMounted, ref } from 'vue'
import AppIcon from '@/components/AppIcon.vue'
import {
  BUILT_IN_PRESETS,
  PANEL_META,
  detectPresetId,
  findPanelSlot,
  type AuxPanelId,
  type BuiltInPreset,
  type DockZone,
  type SavedWorkspacePreset,
  type WorkspaceLayoutState,
} from '@/lib/editorWorkspace'

const props = defineProps<{
  state: WorkspaceLayoutState
  customPresets: readonly SavedWorkspacePreset[]
}>()

const emit = defineEmits<{
  'apply-preset': [presetId: BuiltInPreset['id']]
  'apply-custom': [preset: SavedWorkspacePreset]
  'save-custom': [name: string]
  'delete-custom': [id: string]
  'toggle-panel': [panel: AuxPanelId]
  'swap-ai': []
  reset: []
}>()

const open = ref(false)
const hostEl = ref<HTMLElement | null>(null)
const savingMode = ref(false)
const presetName = ref('')
const nameInputEl = ref<HTMLInputElement | null>(null)

const MODULE_LIST: readonly AuxPanelId[] = ['pages', 'gen', 'notes', 'ai']

const ZONE_SHORT: Record<DockZone, string> = {
  left: '左',
  right: '右',
  right2: '最右',
  bottom: '下',
}

const activePresetId = computed(() => detectPresetId(props.state, props.customPresets))

const activePresetLabel = computed(() => {
  const bi = BUILT_IN_PRESETS.find((p) => p.id === activePresetId.value)
  if (bi) return bi.name
  const cp = props.customPresets.find((p) => p.id === activePresetId.value)
  if (cp) return cp.name
  return '自定义排版'
})

function slotOf(panel: AuxPanelId): DockZone | null {
  return findPanelSlot(props.state, panel)
}

function toggleOpen() {
  open.value = !open.value
  if (!open.value) {
    savingMode.value = false
    presetName.value = ''
  }
}

function close() {
  open.value = false
  savingMode.value = false
  presetName.value = ''
}

function chooseBuiltIn(id: BuiltInPreset['id']) {
  emit('apply-preset', id)
  close()
}

function chooseCustom(preset: SavedWorkspacePreset) {
  emit('apply-custom', preset)
  close()
}

function onResetClick() {
  emit('reset')
  close()
}

function openSaveForm() {
  savingMode.value = true
  presetName.value = ''
  void nextTick(() => nameInputEl.value?.focus())
}

function submitSave() {
  const clean = presetName.value.trim()
  if (!clean) return
  emit('save-custom', clean)
  savingMode.value = false
  presetName.value = ''
}

function onDocMouseDown(e: MouseEvent) {
  if (!open.value || !hostEl.value) return
  if (!hostEl.value.contains(e.target as Node)) close()
}

function onDocKeyDown(e: KeyboardEvent) {
  if (e.key === 'Escape' && open.value) {
    e.stopPropagation()
    close()
  }
}

onMounted(() => {
  document.addEventListener('mousedown', onDocMouseDown)
  document.addEventListener('keydown', onDocKeyDown)
})

onBeforeUnmount(() => {
  document.removeEventListener('mousedown', onDocMouseDown)
  document.removeEventListener('keydown', onDocKeyDown)
})
</script>

<template>
  <div ref="hostEl" class="wl-menu-host">
    <button
      type="button"
      class="wl-trigger"
      :class="{ on: open }"
      :aria-expanded="open"
      aria-haspopup="dialog"
      title="切换工作区排版预设、自定义模块位置或保存个人排版"
      @click="toggleOpen"
    >
      <AppIcon name="layout-template" :size="13" />
      <span class="wl-trigger-label">{{ activePresetLabel }}</span>
      <AppIcon name="chevron-down" :size="12" class="wl-chev" :class="{ open }" />
    </button>

    <Transition name="wl-pop">
      <div v-if="open" class="wl-popover" role="dialog" aria-label="工作区排版设置">
        <div class="wl-head">
          <span class="wl-title">工作区排版</span>
          <button type="button" class="wl-reset-btn" title="恢复为默认专注双栏与标准比例" @click="onResetClick">
            <AppIcon name="rotate-ccw" :size="12" />
            <span>恢复默认</span>
          </button>
        </div>

        <!-- 2x2 可视化线框预设卡片 -->
        <div class="wl-preset-grid">
          <button
            v-for="p in BUILT_IN_PRESETS"
            :key="p.id"
            type="button"
            class="wl-preset-card"
            :class="{ on: activePresetId === p.id }"
            :title="p.desc"
            @click="chooseBuiltIn(p.id)"
          >
            <!-- 迷你线框示意图：深炭=PPT，白=讲义，薄荷绿=AI -->
            <div class="wf" :class="`wf--${p.id}`" aria-hidden="true">
              <template v-if="p.id === 'focus'">
                <span class="wf-stage" />
                <span class="wf-notes" />
              </template>
              <template v-else-if="p.id === 'studio-left'">
                <span class="wf-ai" />
                <span class="wf-stage" />
                <span class="wf-notes" />
              </template>
              <template v-else-if="p.id === 'studio-right'">
                <span class="wf-stage" />
                <span class="wf-notes" />
                <span class="wf-ai" />
              </template>
              <template v-else>
                <span class="wf-ai wf-ai--tall" />
                <span class="wf-stack">
                  <span class="wf-stage" />
                  <span class="wf-notes" />
                </span>
              </template>
            </div>
            <div class="wl-preset-meta">
              <span class="wl-preset-name">{{ p.name }}</span>
              <AppIcon v-if="activePresetId === p.id" name="check" :size="12" class="wl-preset-chk" />
            </div>
          </button>
        </div>

        <!-- 独立工作区开关 + AI 左右互换 -->
        <div class="wl-section">
          <div class="wl-sec-head">
            <span>工作区模块</span>
            <button type="button" class="wl-inline-act" title="在左侧与右侧之间快速切换 AI 助手位置" @click="emit('swap-ai')">
              <AppIcon name="arrow-left-right" :size="11" />
              <span>AI 换边</span>
            </button>
          </div>
          <div class="wl-mod-row">
            <button
              v-for="m in MODULE_LIST"
              :key="m"
              type="button"
              class="wl-mod-chip"
              :class="{ on: Boolean(slotOf(m)) }"
              @click="emit('toggle-panel', m)"
            >
              <AppIcon :name="PANEL_META[m].icon" :size="12" />
              <span>{{ PANEL_META[m].short }}</span>
              <em v-if="slotOf(m)" class="wl-mod-slot">{{ ZONE_SHORT[slotOf(m)!] }}</em>
            </button>
          </div>
        </div>

        <!-- 个人保存的自定义排版 -->
        <div class="wl-section">
          <div class="wl-sec-head">
            <span>我的排版</span>
            <button
              v-if="!savingMode"
              type="button"
              class="wl-inline-act"
              :disabled="customPresets.length >= 8"
              title="将当前面板组合与宽度保存为一键预设"
              @click="openSaveForm"
            >
              <AppIcon name="bookmark-plus" :size="11" />
              <span>存为预设</span>
            </button>
          </div>

          <form v-if="savingMode" class="wl-save-form" @submit.prevent="submitSave">
            <input
              ref="nameInputEl"
              v-model="presetName"
              type="text"
              maxlength="16"
              class="wl-save-input"
              placeholder="输入预设名，如「大屏三栏」"
            />
            <button type="submit" class="wl-save-ok" :disabled="!presetName.trim()">保存</button>
            <button type="button" class="wl-save-cancel" @click="savingMode = false">取消</button>
          </form>

          <div v-if="customPresets.length" class="wl-custom-list">
            <div
              v-for="cp in customPresets"
              :key="cp.id"
              class="wl-custom-chip"
              :class="{ on: activePresetId === cp.id }"
            >
              <button type="button" class="wl-custom-apply" @click="chooseCustom(cp)">
                {{ cp.name }}
              </button>
              <button
                type="button"
                class="wl-custom-del"
                title="删除此预设"
                aria-label="删除预设"
                @click="emit('delete-custom', cp.id)"
              >
                <AppIcon name="x" :size="11" />
              </button>
            </div>
          </div>
          <p v-else-if="!savingMode" class="wl-empty-tip">拖好顺手的排版后，可点右上角「存为预设」随时切换</p>
        </div>

        <p class="wl-foot-tip">
          <AppIcon name="grip" :size="11" />
          <span>按住面板顶栏可拖拽换位</span>
        </p>
      </div>
    </Transition>
  </div>
</template>

<style scoped>
.wl-menu-host {
  position: relative;
  display: inline-flex;
  align-items: center;
}

.wl-trigger {
  height: 28px;
  padding: 0 10px;
  border: 1px solid var(--btn-border);
  border-radius: var(--r-btn);
  background: var(--btn-bg);
  color: var(--text-1);
  font-size: 12px;
  font-weight: 500;
  display: inline-flex;
  align-items: center;
  gap: 5px;
  white-space: nowrap;
  cursor: pointer;
  transition: background-color var(--dur-fast), border-color var(--dur-fast), color var(--dur-fast);
}

.wl-trigger:hover,
.wl-trigger.on {
  background: var(--btn-hover-bg);
  border-color: var(--btn-hover-border);
}

.wl-trigger.on {
  box-shadow: inset 0 0 0 1px color-mix(in srgb, var(--accent) 32%, transparent);
  color: var(--accent);
}

.wl-trigger-label {
  max-width: 96px;
  overflow: hidden;
  text-overflow: ellipsis;
}

.wl-chev {
  color: var(--text-3);
  transition: transform var(--dur-fast) var(--ease);
}

.wl-chev.open {
  transform: rotate(180deg);
}

.wl-popover {
  position: absolute;
  top: calc(100% + 8px);
  right: 0;
  z-index: 90;
  width: 316px;
  padding: 12px;
  border: 1px solid var(--border-strong);
  border-radius: var(--r-card);
  background: var(--bg-surface);
  box-shadow: var(--shadow-pop);
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.wl-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.wl-title {
  font-size: 13px;
  font-weight: 700;
  color: var(--text-1);
}

.wl-reset-btn {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 3px 8px;
  border: 0;
  border-radius: var(--r-pill);
  background: transparent;
  color: var(--text-3);
  font-size: 11.5px;
  cursor: pointer;
  transition: background-color var(--dur-fast), color var(--dur-fast);
}

.wl-reset-btn:hover {
  background: var(--bg-subtle);
  color: var(--text-1);
}

/* 2x2 预设网格 */
.wl-preset-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 8px;
}

.wl-preset-card {
  width: 100%;
  display: flex;
  flex-direction: column;
  align-items: stretch;
  gap: 6px;
  padding: 8px;
  border: 1px solid var(--border);
  border-radius: var(--r-panel);
  background: var(--bg-elevated);
  text-align: left;
  appearance: none;
  -webkit-appearance: none;
  cursor: pointer;
  transition: border-color var(--dur-fast), background-color var(--dur-fast), box-shadow var(--dur-fast);
}

.wl-preset-card:hover {
  border-color: var(--border-strong);
  background: var(--bg-surface);
}

.wl-preset-card.on {
  border-color: var(--accent);
  background: color-mix(in srgb, var(--accent-weak) 52%, var(--bg-surface));
  box-shadow: 0 0 0 1px color-mix(in srgb, var(--accent) 22%, transparent);
}

/* 迷你可视化线框 */
.wf {
  width: 100%;
  height: 40px;
  padding: 4px;
  border-radius: 7px;
  background: var(--bg-app);
  border: 1px solid var(--border);
  display: flex;
  align-items: stretch;
  gap: 3px;
  box-sizing: border-box;
}

.wf-stage {
  display: block;
  flex: 1.5 1 0;
  min-width: 0;
  min-height: 0;
  border-radius: 4px;
  background: #232a2d;
}

:global([data-theme='dark']) .wf-stage {
  background: #0a0d10;
  box-shadow: inset 0 0 0 1px rgba(255, 255, 255, 0.14);
}

.wf-notes {
  display: block;
  flex: 0.9 1 0;
  min-width: 0;
  min-height: 0;
  border-radius: 4px;
  background: var(--bg-surface);
  border: 1px solid var(--border-strong);
}

.wf-ai {
  display: block;
  flex: 0.72 1 0;
  min-width: 0;
  min-height: 0;
  border-radius: 4px;
  background: color-mix(in srgb, var(--accent) 24%, var(--bg-surface));
  border: 1px solid color-mix(in srgb, var(--accent) 45%, transparent);
}

.wf--presenter .wf-ai--tall {
  flex: 0.68 1 0;
}

.wf-stack {
  flex: 1.8 1 0;
  min-width: 0;
  height: 100%;
  display: flex;
  flex-direction: column;
  align-items: stretch;
  gap: 3px;
}

.wf-stack .wf-stage {
  width: 100%;
  flex: 1.35 1 0;
}

.wf-stack .wf-notes {
  width: 100%;
  flex: 0.85 1 0;
}

.wl-preset-meta {
  width: 100%;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 4px;
}

.wl-preset-name {
  font-size: 12px;
  font-weight: 600;
  color: var(--text-1);
}

.wl-preset-chk {
  color: var(--accent);
}

/* 模块开关与自定义预设区 */
.wl-section {
  display: flex;
  flex-direction: column;
  gap: 7px;
  padding-top: 10px;
  border-top: 1px solid var(--border);
}

.wl-sec-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  font-size: 11.5px;
  font-weight: 600;
  color: var(--text-3);
}

.wl-inline-act {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 2px 7px;
  border: 0;
  border-radius: var(--r-pill);
  background: var(--btn-bg);
  color: var(--text-2);
  font-size: 11px;
  font-weight: 500;
  cursor: pointer;
  transition: background-color var(--dur-fast), color var(--dur-fast);
}

.wl-inline-act:hover:not(:disabled) {
  background: var(--btn-hover-bg);
  color: var(--accent);
}

.wl-inline-act:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}

.wl-mod-row {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 5px;
}

.wl-mod-chip {
  position: relative;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 2px;
  padding: 6px 4px;
  border: 1px solid var(--border);
  border-radius: 9px;
  background: var(--bg-elevated);
  color: var(--text-2);
  font-size: 11px;
  font-weight: 500;
  cursor: pointer;
  transition: border-color var(--dur-fast), background-color var(--dur-fast), color var(--dur-fast);
}

.wl-mod-chip:hover {
  border-color: var(--border-strong);
  color: var(--text-1);
}

.wl-mod-chip.on {
  border-color: color-mix(in srgb, var(--accent) 40%, transparent);
  background: var(--accent-weak);
  color: var(--accent);
  font-weight: 600;
}

.wl-mod-slot {
  font-style: normal;
  font-size: 9.5px;
  line-height: 12px;
  padding: 0 4px;
  border-radius: 4px;
  background: color-mix(in srgb, var(--accent) 16%, transparent);
  color: var(--accent);
}

.wl-save-form {
  display: flex;
  align-items: center;
  gap: 5px;
}

.wl-save-input {
  flex: 1;
  min-width: 0;
  height: 28px;
  padding: 0 8px;
  border: 1px solid var(--border-strong);
  border-radius: var(--r-input);
  background: var(--bg-surface);
  color: var(--text-1);
  font: inherit;
  font-size: 12px;
  outline: none;
}

.wl-save-input:focus {
  border-color: var(--accent);
}

.wl-save-ok,
.wl-save-cancel {
  height: 28px;
  padding: 0 9px;
  border: 0;
  border-radius: var(--r-btn);
  font-size: 11.5px;
  font-weight: 600;
  cursor: pointer;
}

.wl-save-ok {
  background: var(--accent-btn-bg);
  color: var(--accent-btn-text);
}

.wl-save-ok:disabled {
  opacity: 0.4;
  cursor: not-allowed;
}

.wl-save-cancel {
  background: var(--btn-bg);
  color: var(--text-2);
}

.wl-custom-list {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.wl-custom-chip {
  display: inline-flex;
  align-items: center;
  border: 1px solid var(--border);
  border-radius: var(--r-pill);
  background: var(--bg-elevated);
  overflow: hidden;
}

.wl-custom-chip.on {
  border-color: var(--accent);
  background: var(--accent-weak);
}

.wl-custom-apply {
  padding: 3px 8px;
  border: 0;
  background: transparent;
  color: var(--text-1);
  font-size: 11.5px;
  font-weight: 500;
  cursor: pointer;
}

.wl-custom-chip.on .wl-custom-apply {
  color: var(--accent);
  font-weight: 600;
}

.wl-custom-del {
  width: 22px;
  height: 22px;
  display: grid;
  place-items: center;
  border: 0;
  background: transparent;
  color: var(--text-3);
  cursor: pointer;
}

.wl-custom-del:hover {
  color: var(--danger);
}

.wl-empty-tip {
  margin: 0;
  font-size: 11px;
  color: var(--text-3);
  line-height: 1.5;
}

.wl-foot-tip {
  margin: 0;
  padding-top: 8px;
  border-top: 1px dashed var(--border);
  display: flex;
  align-items: center;
  gap: 5px;
  font-size: 11px;
  color: var(--text-3);
}

.wl-pop-enter-active,
.wl-pop-leave-active {
  transition: opacity 130ms var(--ease), transform 130ms var(--ease);
}

.wl-pop-enter-from,
.wl-pop-leave-to {
  opacity: 0;
  transform: translateY(-4px) scale(0.985);
}
</style>
