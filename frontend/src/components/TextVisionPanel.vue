<script setup lang="ts">
/**
 * 「文本与视觉模型」独立配置模块（初始引导页与设置页共用）。
 * 负责讲义生成、口播讲稿、知识图谱、习题试卷与 PPT 读图，与「语音合成」完全解耦：
 * 在此切换服务商、保存 Key 或测试连接，绝不会改动或干扰语音合成配置。
 */
import { computed, ref, watch } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'

import type { TaskThinkingMode } from '@/api/client'
import AddProviderDialog from '@/components/AddProviderDialog.vue'
import AppIcon from '@/components/AppIcon.vue'
import SectionCard from '@/components/SectionCard.vue'
import { buildModelGroups, testSummary, visionModelWarning, type ProviderTestParts } from '@/config/providers'
import { isMac } from '@/lib/desktop'
import { useProviderStore, type ScopedTestOutcome } from '@/stores/providers'

const props = withDefaults(
  defineProps<{
    /** 是否展示「习题推理」开关（设置页显示，初始引导页保持精简） */
    showExerciseThinking?: boolean
    /** 外层卡片标题，设为空串时仍显示默认标题 */
    title?: string
  }>(),
  {
    showExerciseThinking: false,
    title: '文本与视觉模型',
  },
)

const store = useProviderStore()

const addOpen = ref(false)
const addTarget = ref<'text' | 'vision'>('text')

/** 是否为视觉读图单独指定另一家服务商（默认关闭 = 视觉与文本使用同一家） */
const splitVision = ref(Boolean(store.roles.vision && store.roles.text && store.roles.vision !== store.roles.text))

watch(
  () => [store.roles.text, store.roles.vision] as const,
  ([t, v]) => {
    if (t && v && v !== t) {
      splitVision.value = true
    }
  },
)

const textId = computed({
  get: () => store.roles.text || store.items[0]?.id || '',
  set: (id: string) => {
    if (!id) return
    store.setRole('text', id)
    if (!splitVision.value) {
      store.setRole('vision', id)
    }
    keyDraft.value = ''
    editingSharedKey.value = false
    llmTested.value = null
  },
})

const visionId = computed({
  get: () => store.roles.vision || textId.value,
  set: (id: string) => {
    if (!id) return
    store.setRole('vision', id)
    visionKeyDraft.value = ''
    editingSharedVisionKey.value = false
    visionTested.value = null
  },
})

const selected = computed(() => store.items.find((p) => p.id === textId.value))
const visionProvider = computed(() => store.items.find((p) => p.id === visionId.value))

const keyDraft = ref('')
const keyVisible = ref(false)
const editingSharedKey = ref(false)
const llmTested = ref<ScopedTestOutcome | null>(null)

const visionKeyDraft = ref('')
const visionKeyVisible = ref(false)
const editingSharedVisionKey = ref(false)
const visionTested = ref<ScopedTestOutcome | null>(null)

const URL_HINT = 'https://…/v1'
const urlDraft = ref('')
const visionUrlDraft = ref('')

watch(
  () => [textId.value, selected.value?.baseUrl],
  () => {
    urlDraft.value = selected.value?.baseUrl ?? ''
  },
  { immediate: true },
)

watch(
  () => [visionId.value, visionProvider.value?.baseUrl],
  () => {
    visionUrlDraft.value = visionProvider.value?.baseUrl ?? ''
  },
  { immediate: true },
)

const selectedPreset = computed(() => store.presets.find((x) => x.id === selected.value?.presetId))
const selectedRemoteModels = computed(() => (textId.value ? store.remoteModels[textId.value] ?? [] : []))
const loadingSelectedModels = computed(() => Boolean(textId.value && store.loadingModels[textId.value]))

const visionPreset = computed(() => store.presets.find((x) => x.id === visionProvider.value?.presetId))
const visionRemoteModels = computed(() => (visionId.value ? store.remoteModels[visionId.value] ?? [] : []))
const loadingVisionModels = computed(() => Boolean(visionId.value && store.loadingModels[visionId.value]))

const textGroups = computed(() =>
  buildModelGroups('text', selectedRemoteModels.value, selectedPreset.value?.textModels, selected.value?.textModel),
)
const inlineVisionGroups = computed(() =>
  buildModelGroups('vision', selectedRemoteModels.value, selectedPreset.value?.visionModels, selected.value?.visionModel),
)
const splitVisionGroups = computed(() =>
  buildModelGroups('vision', visionRemoteModels.value, visionPreset.value?.visionModels, visionProvider.value?.visionModel),
)

const inlineVisionWarn = computed(() => (selected.value ? visionModelWarning(selected.value.visionModel) : ''))
const splitVisionWarn = computed(() => (visionProvider.value ? visionModelWarning(visionProvider.value.visionModel) : ''))

const selectedMasked = computed(() => (textId.value ? store.maskedKey(textId.value) : ''))
const visionMasked = computed(() => (visionId.value ? store.maskedKey(visionId.value) : ''))

const textKeySharedWithTts = computed(() => Boolean(selected.value?.keySet && store.roles.tts === selected.value.id))
const visionKeyShared = computed(() =>
  Boolean(
    visionProvider.value?.keySet &&
      (visionProvider.value.id === store.roles.tts || visionProvider.value.id === store.roles.text),
  ),
)

const testingMain = computed(
  () => store.testing === textId.value && (store.testingScope === 'llm' || store.testingScope === 'text'),
)
const testingVision = computed(() => store.testing === visionId.value && store.testingScope === 'vision')

/** 若本会话刚测过则优先显示本次结果，否则从上次已测的文本/视觉分项还原（绝不混入语音合成结果） */
const effectiveLlmBanner = computed<ScopedTestOutcome | null>(() => {
  if (llmTested.value) return llmTested.value
  const item = selected.value
  const parts = item?.testParts
  if (!item || !parts) return null
  if (splitVision.value) {
    if (!parts.text) return null
    return parts.text.ok
      ? { ok: true, tone: 'ok', text: `文本模型正常 · 延迟 ${parts.text.ms} ms`, latencyMs: parts.text.ms }
      : { ok: false, tone: 'bad', text: `文本模型不可用：${parts.text.reason}`, latencyMs: parts.text.ms }
  }
  const scoped: ProviderTestParts = { text: parts.text, vision: parts.vision }
  if (!scoped.text && !scoped.vision) return null
  const summary = testSummary({ testParts: scoped })
  const allOk = (!scoped.text || scoped.text.ok) && (!scoped.vision || scoped.vision.ok)
  const leadMs = scoped.text?.ms ?? scoped.vision?.ms
  if (summary) {
    return {
      ok: allOk,
      tone: allOk ? 'ok' : 'bad',
      text: allOk && leadMs !== undefined ? `${summary} · 延迟 ${leadMs} ms` : summary,
      latencyMs: leadMs,
    }
  }
  const single = scoped.text ?? scoped.vision!
  const label = scoped.text ? '文本模型' : '视觉模型'
  return single.ok
    ? { ok: true, tone: 'ok', text: `${label}正常 · 延迟 ${single.ms} ms`, latencyMs: single.ms }
    : { ok: false, tone: 'bad', text: `${label}不可用：${single.reason}`, latencyMs: single.ms }
})

const effectiveVisionBanner = computed<ScopedTestOutcome | null>(() => {
  if (visionTested.value) return visionTested.value
  const v = visionProvider.value?.testParts?.vision
  if (!v) return null
  return v.ok
    ? { ok: true, tone: 'ok', text: `视觉模型正常 · 延迟 ${v.ms} ms`, latencyMs: v.ms }
    : { ok: false, tone: 'bad', text: `视觉模型不可用：${v.reason}`, latencyMs: v.ms }
})

const headerHint = computed(() => {
  if (!props.title) return ''
  const p = selected.value
  if (!p) return ''
  if (!p.keySet) return `${p.name} · 未配置 Key`
  if (splitVision.value && visionProvider.value && visionProvider.value.id !== p.id) {
    return `文本 ${p.name} · 视觉 ${visionProvider.value.name}`
  }
  return `当前生效：${p.name} · ${p.textModel || '未选模型'}`
})

const providerRows = computed(() =>
  store.items.map((p) => ({
    id: p.id,
    name: p.name,
    textModel: p.textModel,
    visionModel: p.visionModel,
    keySet: p.keySet,
    tail: store.maskedKey(p.id).slice(-4),
    alsoTts: store.roles.tts === p.id,
    recommended: p.presetId === 'deepseek' || /(?:^|\/\/)api\.deepseek\.com(?:\/|:|$)/i.test(p.baseUrl || ''),
  })),
)

watch(
  () => [textId.value, Boolean(selected.value?.keySet)] as const,
  ([id, ready]) => {
    if (id && ready && !store.remoteModels[id]?.length && !store.loadingModels[id]) {
      void store.fetchModels(id)
    }
  },
  { immediate: true },
)

watch(
  () => [splitVision.value, visionId.value, Boolean(visionProvider.value?.keySet)] as const,
  ([isSplit, id, ready]) => {
    if (isSplit && id && ready && !store.remoteModels[id]?.length && !store.loadingModels[id]) {
      void store.fetchModels(id)
    }
  },
  { immediate: true },
)

function onSplitVisionToggle(val: string | number | boolean) {
  const next = Boolean(val)
  splitVision.value = next
  llmTested.value = null
  visionTested.value = null
  if (!next) {
    if (textId.value) store.setRole('vision', textId.value)
    return
  }
  // 开启独立视觉服务商时，优先挑一家带视觉模型的不同服务商，否则保持当前服务商供用户切换
  const other =
    store.items.find((p) => p.id !== textId.value && p.keySet && (p.visionModel || '').trim()) ??
    store.items.find((p) => p.id !== textId.value && (p.visionModel || '').trim()) ??
    store.items.find((p) => p.id !== textId.value)
  if (other) {
    store.setRole('vision', other.id)
  }
}

async function setBaseUrl(
  id: string,
  draft: string,
  fallback: string,
  resetDraft: (v: string) => void,
  opts: { skipConfirm?: boolean } = {},
): Promise<boolean> {
  const url = draft.trim()
  if (!url) {
    resetDraft(fallback)
    ElMessage.warning('接口地址不能为空')
    return false
  }
  if (url === fallback) return true
  const item = store.items.find((p) => p.id === id)
  if (item?.keySet && !opts.skipConfirm) {
    let originChanged = false
    try {
      originChanged = new URL(url).origin !== new URL(fallback).origin
    } catch {
      originChanged = true
    }
    if (originChanged) {
      try {
        await ElMessageBox.confirm(
          '更换接口地址域名会清空该服务商已保存的 API Key，需要重新填写。确定更换吗？',
          '更换接口地址',
          { confirmButtonText: '确定更换', cancelButtonText: '取消', type: 'warning' },
        )
      } catch {
        resetDraft(fallback)
        return false
      }
    }
  }
  store.updateProvider(id, { baseUrl: url })
  if (id === textId.value) llmTested.value = null
  if (id === visionId.value) visionTested.value = null
  return true
}

function setModel(id: string, field: 'textModel' | 'visionModel', value: unknown) {
  store.updateProvider(id, { [field]: String(value ?? '').trim() })
  if (id === textId.value) llmTested.value = null
  if (id === visionId.value && field === 'visionModel') visionTested.value = null
}

function setThinking(value: string | number | boolean) {
  if (!selected.value) return
  store.updateProvider(selected.value.id, { thinking: value as 'auto' | 'on' | 'off' })
}

async function setExerciseThinking(value: unknown) {
  const ok = await store.setTaskThinking('exercise', value as TaskThinkingMode)
  if (ok) ElMessage.success('习题推理已更新')
  else ElMessage.error('保存失败')
}

async function refreshModels(id: string) {
  const target = store.items.find((p) => p.id === id)
  if (!target?.keySet) {
    ElMessage.warning('请先保存 API Key 再拉取可用模型')
    return
  }
  const res = await store.fetchModels(id, { force: true })
  if (res.ok) {
    if (res.count > 0) ElMessage.success(`已拉取该 Key 下 ${res.count} 个可用模型`)
    else ElMessage.info('接口返回空列表，可直接在下拉框中手动输入模型名')
  } else {
    ElMessage.error(res.error || '拉取模型列表失败')
  }
}

async function saveAndTestMain() {
  const target = selected.value
  if (!target) return
  const scope = splitVision.value ? 'text' : 'llm'
  llmTested.value = null
  // 若接口地址已编辑但尚未失焦提交，先提交新地址再写入新 Key，避免失焦确认后把刚存的 Key 清空
  if (urlDraft.value.trim() && urlDraft.value.trim() !== target.baseUrl) {
    const ok = await setBaseUrl(target.id, urlDraft.value, target.baseUrl, (v) => (urlDraft.value = v), {
      skipConfirm: Boolean(keyDraft.value.trim()),
    })
    if (!ok) return
  }
  if (keyDraft.value.trim()) {
    const problem = await store.setKey(target.id, keyDraft.value, { scope })
    if (problem) {
      llmTested.value = { ok: false, tone: 'bad', text: problem }
      return
    }
    keyDraft.value = ''
    editingSharedKey.value = false
  }
  if (!target.keySet) {
    llmTested.value = { ok: false, tone: 'bad', text: '请先填写 API Key' }
    return
  }
  llmTested.value = await store.testProvider(target.id, scope)
}

async function clearMainKey() {
  const target = selected.value
  if (!target) return
  const note = textKeySharedWithTts.value
    ? `「${target.name}」的 API Key 同时被语音合成复用，清除后两边均需重新填写。确认清除？`
    : `确认清除「${target.name}」已保存的 API Key？`
  try {
    await ElMessageBox.confirm(note, '清除 API Key', {
      confirmButtonText: '清除',
      cancelButtonText: '取消',
      type: 'warning',
    })
  } catch {
    return
  }
  const problem = await store.setKey(target.id, '', { scope: 'none' })
  if (problem) {
    ElMessage.error(problem)
    return
  }
  keyDraft.value = ''
  editingSharedKey.value = false
  llmTested.value = null
  ElMessage.success('已清除 API Key')
}

async function saveAndTestVision() {
  const target = visionProvider.value
  if (!target) return
  visionTested.value = null
  if (visionKeyDraft.value.trim()) {
    const problem = await store.setKey(target.id, visionKeyDraft.value, { scope: 'vision' })
    if (problem) {
      visionTested.value = { ok: false, tone: 'bad', text: problem }
      return
    }
    visionKeyDraft.value = ''
    editingSharedVisionKey.value = false
  }
  if (!target.keySet) {
    visionTested.value = { ok: false, tone: 'bad', text: '请先填写视觉服务商的 API Key' }
    return
  }
  visionTested.value = await store.testProvider(target.id, 'vision')
}

async function removeSelected() {
  const target = selected.value
  if (!target) return
  const extra = store.roles.tts === target.id ? '（它同时被用于语音合成）' : ''
  try {
    await ElMessageBox.confirm(`确认删除「${target.name}」${extra}？已保存的 API Key 将一并清除。`, '删除服务商', {
      confirmButtonText: '删除',
      cancelButtonText: '取消',
      type: 'warning',
    })
  } catch {
    return
  }
  store.removeProvider(target.id)
  keyDraft.value = ''
  editingSharedKey.value = false
  llmTested.value = null
  ElMessage.success('已删除')
}

function openAddDialog(target: 'text' | 'vision') {
  addTarget.value = target
  addOpen.value = true
}

function onProviderCreated(id: string) {
  if (addTarget.value === 'vision') {
    splitVision.value = true
    visionId.value = id
  } else {
    textId.value = id
  }
  ElMessage.success('已添加服务商，请填写 API Key')
}

/** 供向导「下一步」调用：把尚未点击保存的输入框 Key 先加密存好 */
async function saveDraft(): Promise<boolean> {
  if (keyDraft.value.trim() && selected.value) {
    const scope = splitVision.value ? 'text' : 'llm'
    const problem = await store.setKey(selected.value.id, keyDraft.value, { scope })
    if (problem) {
      ElMessage.error(problem)
      return false
    }
    keyDraft.value = ''
    editingSharedKey.value = false
  }
  if (splitVision.value && visionKeyDraft.value.trim() && visionProvider.value) {
    const problem = await store.setKey(visionProvider.value.id, visionKeyDraft.value, { scope: 'vision' })
    if (problem) {
      ElMessage.error(problem)
      return false
    }
    visionKeyDraft.value = ''
    editingSharedVisionKey.value = false
  }
  return true
}

function hasDraftKey(): boolean {
  return keyDraft.value.trim().length >= 8
}

defineExpose({ saveDraft, hasDraftKey })
</script>

<template>
  <SectionCard :title="props.title" :hint="headerHint">
    <p class="panel-desc">
      负责讲义生成、口播讲稿、知识图谱、习题试卷与课件读图。与「语音合成」完全独立，切换或修改密钥不会影响语音配置；API Key 经{{
        isMac ? ' macOS 钥匙串' : ' Windows 系统账户'
      }}加密后仅存于本机。
    </p>

    <!-- ① 文本服务商选择（选中即生效） -->
    <div class="provider-list">
      <label v-for="p in providerRows" :key="p.id" class="provider-card" :class="{ on: textId === p.id }">
        <el-radio v-model="textId" :value="p.id" />
        <span class="provider-main">
          <span class="provider-title">
            <b>{{ p.name }}</b>
            <span v-if="p.recommended" class="chip chip--accent">推荐</span>
            <span v-if="p.alsoTts" class="chip chip--outline">同时用于语音</span>
          </span>
          <em class="provider-sub">
            文本 {{ p.textModel || '未填' }}
            <template v-if="!splitVision"> · 视觉 {{ p.visionModel || '未填' }}</template>
          </em>
        </span>
        <span class="provider-tail">
          <span v-if="textId === p.id && p.keySet" class="chip chip--ok">当前生效</span>
          <span class="chip" :class="p.keySet ? 'chip--ok' : 'chip--outline'">
            {{ p.keySet ? `已配置 · ${p.tail}` : '未配置' }}
          </span>
        </span>
      </label>
    </div>

    <div class="add-row">
      <el-button size="small" @click="openAddDialog('text')">
        <AppIcon name="plus" :size="13" /> 添加其他服务商
      </el-button>
    </div>

    <!-- ② 当前选中服务商的就地配置 -->
    <div v-if="selected" class="config-box">
      <div class="config-box-head">
        <b>{{ selected.name }} · {{ splitVision ? '文本模型配置' : '文本与视觉配置' }}</b>
        <span class="spacer" />
        <el-button v-if="store.items.length > 1" size="small" text class="del-provider-btn" @click="removeSelected">
          <AppIcon name="trash" :size="13" /> 删除服务商
        </el-button>
      </div>

      <div class="form-rows">
        <!-- API Key：支持自动复用提示或直接填写 -->
        <div class="form-row">
          <label>API Key</label>
          <div class="form-ctrl">
            <div v-if="textKeySharedWithTts && !editingSharedKey" class="reuse-bar">
              <AppIcon name="circle-check" :size="15" />
              <span class="reuse-txt">
                已自动复用「{{ selected.name }}」密钥（<code>{{ selectedMasked }}</code>），与语音合成共用
              </span>
              <span class="reuse-ops">
                <el-button size="small" @click="editingSharedKey = true">修改密钥</el-button>
                <el-button size="small" type="primary" :loading="testingMain" @click="saveAndTestMain">
                  {{ splitVision ? '测试文本模型' : '测试文本与视觉' }}
                </el-button>
              </span>
            </div>
            <div v-else class="key-row">
              <el-input
                v-model="keyDraft"
                :type="keyVisible ? 'text' : 'password'"
                :placeholder="selected.keySet ? `已配置 ${selectedMasked}` : 'sk-…'"
                class="key-input"
                @keyup.enter="saveAndTestMain"
              >
                <template #prefix><AppIcon name="key" :size="14" /></template>
              </el-input>
              <span class="key-actions">
                <el-button @click="keyVisible = !keyVisible">{{ keyVisible ? '隐藏' : '显示' }}</el-button>
                <el-button v-if="selected.keySet" class="key-clear-btn" @click="clearMainKey">清除</el-button>
                <el-button type="primary" :loading="testingMain" @mousedown.prevent @click="saveAndTestMain">
                  {{ keyDraft.trim() || !selected.keySet ? '保存并测试' : splitVision ? '测试文本' : '测试连接' }}
                </el-button>
              </span>
            </div>
          </div>
        </div>

        <div class="form-row">
          <label>接口地址</label>
          <div class="form-ctrl">
            <el-input
              v-model="urlDraft"
              class="mono-input"
              :placeholder="URL_HINT"
              @change="setBaseUrl(selected.id, urlDraft, selected.baseUrl, (v) => (urlDraft = v))"
            />
          </div>
        </div>

        <div class="form-row">
          <label>文本模型</label>
          <div class="form-ctrl model-ctrl">
            <el-select
              :model-value="selected.textModel"
              filterable
              allow-create
              default-first-option
              placeholder="搜索、选择或输入文本模型名"
              @change="setModel(selected.id, 'textModel', $event)"
            >
              <el-option-group v-for="g in textGroups" :key="g.label" :label="g.label">
                <el-option v-for="m in g.options" :key="m" :label="m" :value="m" />
              </el-option-group>
            </el-select>
            <el-button
              size="small"
              :loading="loadingSelectedModels"
              :disabled="!selected.keySet"
              @click="refreshModels(selected.id)"
            >
              <AppIcon v-if="!loadingSelectedModels" name="refresh" :size="13" />
              {{ selectedRemoteModels.length ? `刷新模型（${selectedRemoteModels.length}）` : '拉取全部模型' }}
            </el-button>
          </div>
        </div>

        <div v-if="!splitVision" class="form-row">
          <label>视觉模型</label>
          <div class="form-ctrl">
            <el-select
              :model-value="selected.visionModel"
              filterable
              allow-create
              default-first-option
              placeholder="搜索、选择或输入视觉模型名"
              @change="setModel(selected.id, 'visionModel', $event)"
            >
              <el-option-group v-for="g in inlineVisionGroups" :key="g.label" :label="g.label">
                <el-option v-for="m in g.options" :key="m" :label="m" :value="m" />
              </el-option-group>
            </el-select>
            <p v-if="inlineVisionWarn" class="vision-warn">
              <AppIcon name="triangle-alert" :size="13" />
              <span>{{ inlineVisionWarn }}</span>
            </p>
          </div>
        </div>

        <div class="form-row">
          <label>推理模式</label>
          <div class="form-ctrl inline-ctrl">
            <el-radio-group :model-value="selected.thinking ?? 'auto'" size="small" @update:model-value="setThinking">
              <el-radio-button value="off">关闭</el-radio-button>
              <el-radio-button value="auto">服务端默认</el-radio-button>
              <el-radio-button value="on">开启</el-radio-button>
            </el-radio-group>
            <span class="field-hint">关闭思考可显著加快讲义生成并降低消耗</span>
          </div>
        </div>

        <div v-if="props.showExerciseThinking" class="form-row">
          <label>习题推理</label>
          <div class="form-ctrl inline-ctrl">
            <el-radio-group
              :model-value="store.taskThinking.exercise"
              size="small"
              @update:model-value="setExerciseThinking"
            >
              <el-radio-button value="inherit">跟随服务商</el-radio-button>
              <el-radio-button value="off">关闭</el-radio-button>
              <el-radio-button value="auto">服务端默认</el-radio-button>
              <el-radio-button value="on">开启</el-radio-button>
            </el-radio-group>
            <span class="field-hint">控制生成习题与试卷时是否启用深度推理</span>
          </div>
        </div>
      </div>

      <!-- 仅展示本模块（文本 / 文本+视觉）的测试结论 -->
      <div v-if="effectiveLlmBanner" class="test-result" :class="effectiveLlmBanner.tone">
        <AppIcon
          :name="
            effectiveLlmBanner.tone === 'bad'
              ? 'circle-alert'
              : effectiveLlmBanner.tone === 'warn'
                ? 'info'
                : 'circle-check'
          "
          :size="15"
        />
        <span>{{ effectiveLlmBanner.text }}</span>
      </div>

      <div v-if="!selected.keySet" class="warn-line">
        <AppIcon name="triangle-alert" :size="14" />
        <span>尚未配置「{{ selected.name }}」的 API Key，无法生成讲义、讲稿与习题</span>
      </div>
      <div v-else-if="!splitVision && !store.hasVision" class="warn-line">
        <AppIcon name="triangle-alert" :size="14" />
        <span>当前服务商未配置视觉模型，含图或公式的 PPT 页面将无法读图解析</span>
      </div>
    </div>

    <!-- ③ 高级选项：为视觉读图单独指定服务商 -->
    <div class="split-toggle-row">
      <div class="split-toggle-txt">
        <b>视觉模型单独使用其他服务商</b>
        <span>当文本服务商不支持读图（或想指定千问 VL 等专业视觉模型）时可开启</span>
      </div>
      <el-switch :model-value="splitVision" @update:model-value="onSplitVisionToggle" />
    </div>

    <div v-if="splitVision && visionProvider" class="config-box config-box--vision">
      <div class="config-box-head">
        <b>独立视觉读图配置</b>
        <span class="spacer" />
        <el-button size="small" text @click="openAddDialog('vision')">
          <AppIcon name="plus" :size="13" /> 添加视觉服务商
        </el-button>
      </div>

      <div class="form-rows">
        <div class="form-row">
          <label>视觉服务商</label>
          <div class="form-ctrl">
            <el-select v-model="visionId" placeholder="选择视觉读图服务商">
              <el-option
                v-for="p in store.items"
                :key="p.id"
                :label="`${p.name}${p.keySet ? '（已配 Key）' : '（未配 Key）'}`"
                :value="p.id"
              />
            </el-select>
          </div>
        </div>

        <div class="form-row">
          <label>视觉模型</label>
          <div class="form-ctrl">
            <div class="model-ctrl">
              <el-select
                :model-value="visionProvider.visionModel"
                filterable
                allow-create
                default-first-option
                placeholder="搜索、选择或输入视觉模型名"
                @change="setModel(visionProvider.id, 'visionModel', $event)"
              >
                <el-option-group v-for="g in splitVisionGroups" :key="g.label" :label="g.label">
                  <el-option v-for="m in g.options" :key="m" :label="m" :value="m" />
                </el-option-group>
              </el-select>
              <el-button
                size="small"
                :loading="loadingVisionModels"
                :disabled="!visionProvider.keySet"
                @click="refreshModels(visionProvider.id)"
              >
                <AppIcon v-if="!loadingVisionModels" name="refresh" :size="13" />
                {{ visionRemoteModels.length ? `刷新（${visionRemoteModels.length}）` : '拉取模型' }}
              </el-button>
            </div>
            <p v-if="splitVisionWarn" class="vision-warn">
              <AppIcon name="triangle-alert" :size="13" />
              <span>{{ splitVisionWarn }}</span>
            </p>
          </div>
        </div>

        <div v-if="visionProvider.id !== textId" class="form-row">
          <label>接口地址</label>
          <div class="form-ctrl">
            <el-input
              v-model="visionUrlDraft"
              class="mono-input"
              :placeholder="URL_HINT"
              @change="setBaseUrl(visionProvider.id, visionUrlDraft, visionProvider.baseUrl, (v) => (visionUrlDraft = v))"
            />
          </div>
        </div>

        <div class="form-row">
          <label>API Key</label>
          <div class="form-ctrl">
            <div v-if="visionKeyShared && !editingSharedVisionKey" class="reuse-bar">
              <AppIcon name="circle-check" :size="15" />
              <span class="reuse-txt">
                已自动复用「{{ visionProvider.name }}」密钥（<code>{{ visionMasked }}</code>）
              </span>
              <span class="reuse-ops">
                <el-button size="small" @click="editingSharedVisionKey = true">修改密钥</el-button>
                <el-button size="small" type="primary" :loading="testingVision" @click="saveAndTestVision">
                  测试视觉模型
                </el-button>
              </span>
            </div>
            <div v-else class="key-row">
              <el-input
                v-model="visionKeyDraft"
                :type="visionKeyVisible ? 'text' : 'password'"
                :placeholder="visionProvider.keySet ? `已配置 ${visionMasked}` : 'sk-…'"
                class="key-input"
                @keyup.enter="saveAndTestVision"
              >
                <template #prefix><AppIcon name="key" :size="14" /></template>
              </el-input>
              <span class="key-actions">
                <el-button @click="visionKeyVisible = !visionKeyVisible">{{ visionKeyVisible ? '隐藏' : '显示' }}</el-button>
                <el-button type="primary" :loading="testingVision" @click="saveAndTestVision">
                  {{ visionKeyDraft.trim() || !visionProvider.keySet ? '保存并测试视觉' : '测试视觉模型' }}
                </el-button>
              </span>
            </div>
          </div>
        </div>
      </div>

      <div v-if="effectiveVisionBanner" class="test-result" :class="effectiveVisionBanner.tone">
        <AppIcon
          :name="
            effectiveVisionBanner.tone === 'bad'
              ? 'circle-alert'
              : effectiveVisionBanner.tone === 'warn'
                ? 'info'
                : 'circle-check'
          "
          :size="15"
        />
        <span>{{ effectiveVisionBanner.text }}</span>
      </div>

      <div v-if="!store.hasVision" class="warn-line">
        <AppIcon name="triangle-alert" :size="14" />
        <span>请为视觉服务商「{{ visionProvider.name }}」配置有效的视觉模型与 API Key</span>
      </div>
    </div>

    <AddProviderDialog v-model:open="addOpen" mode="llm" @created="onProviderCreated" />
  </SectionCard>
</template>

<style scoped>
.panel-desc {
  margin: 0 0 12px;
  max-width: 680px;
  color: var(--text-2);
  font-size: var(--fs-sm);
  line-height: 1.6;
}

.del-provider-btn {
  color: var(--text-3);
}

.del-provider-btn:hover {
  color: var(--danger);
}

.provider-list {
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
}

.provider-card {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 11px 14px;
  border: 1px solid var(--border);
  border-radius: var(--r-card);
  background: var(--bg-elevated);
  cursor: pointer;
  transition:
    border-color var(--dur-fast),
    background-color var(--dur-fast),
    box-shadow var(--dur-fast);
}

.provider-card:hover {
  border-color: var(--border-strong);
  background: var(--bg-surface);
}

.provider-card.on {
  border-color: var(--accent-fill);
  background: var(--accent-weak);
  box-shadow: 0 0 0 2px var(--focus-ring);
}

.provider-card :deep(.el-radio) {
  --el-color-primary: var(--accent-fill);
  margin-right: 0;
  height: auto;
}

.provider-card :deep(.el-radio__inner) {
  border-color: var(--text-3);
}

.provider-card :deep(.el-radio__label) {
  display: none;
}

.provider-main {
  flex: 1;
  display: flex;
  flex-direction: column;
  gap: 3px;
  min-width: 0;
}

.provider-tail {
  flex: 0 0 auto;
  display: flex;
  align-items: center;
  gap: 6px;
}

.provider-title {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
}

.provider-title b {
  font-size: var(--fs-md);
  color: var(--text-1);
}

.provider-sub {
  color: var(--text-2);
  font-size: var(--fs-xs);
  font-style: normal;
}

.add-row {
  margin-top: 10px;
}

.config-box {
  margin-top: 14px;
  padding: 14px 16px;
  border: 1px solid var(--border);
  border-radius: var(--r-card);
  background: var(--bg-surface);
}

.config-box--vision {
  margin-top: 10px;
}

.config-box-head {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 12px;
  padding-bottom: 10px;
  border-bottom: 1px solid var(--border);
}

.config-box-head b {
  font-size: var(--fs-md);
  color: var(--text-1);
}

.form-rows {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.form-row {
  display: grid;
  grid-template-columns: 84px minmax(0, 1fr);
  align-items: start;
  gap: 10px;
}

.form-row > label {
  padding-top: 6px;
  color: var(--text-2);
  font-size: var(--fs-sm);
}

.form-ctrl {
  display: flex;
  flex-direction: column;
  gap: 6px;
  min-width: 0;
}

.model-ctrl {
  flex-direction: row;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.model-ctrl :deep(.el-select) {
  flex: 1 1 220px;
  min-width: 0;
}

.inline-ctrl {
  flex-direction: row;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
}

.field-hint {
  color: var(--text-3);
  font-size: var(--fs-xs);
}

.mono-input :deep(.el-input__inner) {
  font-family: var(--font-mono, ui-monospace, monospace);
  font-size: var(--fs-sm);
}

.key-row {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  width: 100%;
}

.key-input {
  flex: 1 1 160px;
  min-width: 0;
}

.key-actions {
  display: flex;
  align-items: center;
  gap: 6px;
  flex: 0 0 auto;
}

.key-clear-btn:hover {
  color: var(--danger);
  border-color: color-mix(in srgb, var(--danger) 45%, var(--border));
}

.reuse-bar {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px 10px;
  padding: 9px 12px;
  border: 1px solid color-mix(in srgb, var(--ok) 28%, transparent);
  border-radius: var(--r-panel);
  background: var(--ok-bg);
  color: var(--ok);
  font-size: var(--fs-sm);
}

.reuse-txt {
  flex: 1 1 200px;
  min-width: 0;
  line-height: 1.45;
}

.reuse-txt code {
  font-family: var(--font-mono, ui-monospace, monospace);
  font-size: var(--fs-xs);
}

.reuse-ops {
  display: flex;
  align-items: center;
  gap: 6px;
  flex: 0 0 auto;
}

.vision-warn {
  margin: 0;
  display: flex;
  align-items: flex-start;
  gap: 6px;
  color: var(--warn);
  font-size: var(--fs-xs);
  line-height: 1.5;
}

.vision-warn :deep(svg) {
  flex: 0 0 auto;
  margin-top: 2px;
}

.test-result {
  margin-top: 12px;
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 9px 12px;
  border-radius: var(--r-panel);
  font-size: var(--fs-sm);
  line-height: 1.5;
}

.test-result.ok {
  background: var(--ok-bg);
  color: var(--ok);
  border: 1px solid color-mix(in srgb, var(--ok) 26%, transparent);
}

.test-result.warn {
  background: var(--warn-bg);
  color: var(--warn);
  border: 1px solid color-mix(in srgb, var(--warn) 26%, transparent);
}

.test-result.bad {
  background: var(--bad-bg);
  color: var(--bad);
  border: 1px solid color-mix(in srgb, var(--bad) 26%, transparent);
}

.warn-line {
  margin-top: 10px;
  display: flex;
  align-items: center;
  gap: 7px;
  padding: 8px 10px;
  border: 1px solid color-mix(in srgb, var(--warn) 26%, var(--border));
  border-radius: var(--r-btn);
  background: var(--warn-weak);
  color: var(--warn);
  font-size: var(--fs-sm);
}

.split-toggle-row {
  margin-top: 14px;
  padding: 11px 14px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  border: 1px dashed var(--border);
  border-radius: var(--r-card);
  background: var(--bg-elevated);
}

.split-toggle-txt {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}

.split-toggle-txt b {
  font-size: var(--fs-sm);
  color: var(--text-1);
}

.split-toggle-txt span {
  font-size: var(--fs-xs);
  color: var(--text-3);
}
</style>
