<script setup lang="ts">
/**
 * 「语音合成模型」独立配置模块（初始引导页与设置页共用）。
 * 负责微课音频、字幕时间轴与专属声音复刻，与「文本与视觉模型」完全解耦：
 * - 在此切换语音服务商、填写或测试语音 Key，绝不会改动或抢占文本/视觉分工；
 * - 若选用与文本模型相同的服务商，已配置密钥自动复用，无需重复填写；
 * - 支持一键选用免 Key 的微软免费语音（edge-tts）。
 */
import { computed, ref, watch } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'

import AddProviderDialog from '@/components/AddProviderDialog.vue'
import AppIcon from '@/components/AppIcon.vue'
import SectionCard from '@/components/SectionCard.vue'
import VoicePreviewButton from '@/components/VoicePreviewButton.vue'
import { buildModelGroups } from '@/config/providers'
import {
  ALIYUN_HOSTS,
  EDGE_PROVIDER_ID,
  TTS_ENGINE_MODELS,
  TTS_ENGINE_NAMES,
  normalizeVoiceInput,
  ttsEngineOf,
  voiceDisplayName,
} from '@/lib/voices'
import { useProviderStore, type ScopedTestOutcome } from '@/stores/providers'

const props = withDefaults(
  defineProps<{
    /** 是否展示「复刻我的声音」快捷入口（设置页显示） */
    showCloneShortcut?: boolean
    title?: string
  }>(),
  {
    showCloneShortcut: false,
    title: '语音合成模型',
  },
)

const emit = defineEmits<{ 'open-clone': [] }>()

const store = useProviderStore()

const addOpen = ref(false)
const keyDraft = ref('')
const keyVisible = ref(false)
const editingSharedKey = ref(false)
const ttsTested = ref<ScopedTestOutcome | null>(null)

const ttsId = computed({
  get: () => store.roles.tts,
  set: (id: string) => {
    store.setRole('tts', id)
    keyDraft.value = ''
    editingSharedKey.value = false
    ttsTested.value = null
  },
})

const activeProvider = computed(() =>
  store.roles.tts && store.roles.tts !== EDGE_PROVIDER_ID
    ? store.items.find((p) => p.id === store.roles.tts)
    : undefined,
)

const activeEngine = computed(() => store.ttsEngine)
const activePreset = computed(() => store.presets.find((x) => x.id === activeProvider.value?.presetId))
const activeRemoteModels = computed(() => (activeProvider.value ? store.remoteModels[activeProvider.value.id] ?? [] : []))
const loadingModels = computed(() => Boolean(activeProvider.value && store.loadingModels[activeProvider.value.id]))

const ttsModelGroups = computed(() =>
  buildModelGroups('tts', activeRemoteModels.value, activePreset.value?.ttsModels, activeProvider.value?.ttsModel),
)

const activeMasked = computed(() => (activeProvider.value ? store.maskedKey(activeProvider.value.id) : ''))
const isSharedWithLlm = computed(() =>
  Boolean(
    activeProvider.value &&
      (activeProvider.value.id === store.roles.text || activeProvider.value.id === store.roles.vision),
  ),
)
const keySharedReady = computed(() => Boolean(activeProvider.value?.keySet && isSharedWithLlm.value))

const testingTts = computed(
  () => Boolean(activeProvider.value && store.testing === activeProvider.value.id && store.testingScope === 'tts'),
)

const URL_HINT = 'https://…/v1'
const TTS_MODEL_HINT = '填写兼容标准语音合成接口的模型名（如 glm-tts、tts-1）'
const urlDraft = ref('')

watch(
  () => [activeProvider.value?.id, activeProvider.value?.baseUrl],
  () => {
    urlDraft.value = activeProvider.value?.baseUrl ?? ''
  },
  { immediate: true },
)

const ttsRows = computed(() => {
  const seen = new Set<string>()
  const apiProviders = [...store.ttsCandidates]
  // 若当前选中的自定义语音服务商正在编辑语音模型名（暂空），保留它在列表里不突然消失
  if (activeProvider.value && !apiProviders.some((p) => p.id === activeProvider.value!.id)) {
    apiProviders.push(activeProvider.value)
  }
  const rows = apiProviders
    .filter((p) => {
      if (seen.has(p.id)) return false
      seen.add(p.id)
      return true
    })
    // 语音合成优先把推荐的阿里云百炼（千问 3.1）排在最前面
    .sort((a, b) => {
      const rank = (p: (typeof apiProviders)[number]) => (ttsEngineOf(p.baseUrl, p.ttsModel) === 'qwen' ? 0 : 1)
      return rank(a) - rank(b)
    })
    .map((p) => {
      const engine = ttsEngineOf(p.baseUrl, p.ttsModel)
      const modelName = engine === 'openai' ? (p.ttsModel || '').trim() || '待填语音模型' : engine ? TTS_ENGINE_MODELS[engine] : '待填语音模型'
      const shared = p.keySet && (p.id === store.roles.text || p.id === store.roles.vision)
      return {
        id: p.id,
        name: p.name,
        engineText: engine ? `${TTS_ENGINE_NAMES[engine]} · ${modelName}` : '需填写兼容 /audio/speech 的语音模型',
        keySet: p.keySet,
        ready: Boolean(p.keySet && engine && (engine !== 'openai' || (p.ttsModel || '').trim())),
        tail: store.maskedKey(p.id).slice(-4),
        shared,
        recommended: engine === 'qwen',
        builtin: false,
      }
    })

  rows.push({
    id: EDGE_PROVIDER_ID,
    name: TTS_ENGINE_NAMES.edge,
    engineText: '无需 API Key，联网即可合成中文配音（不想单独配置语音 Key 时可直接使用）',
    keySet: true,
    ready: true,
    tail: '',
    shared: false,
    recommended: false,
    builtin: true,
  })
  return rows
})

const headerHint = computed(() => {
  if (store.ttsReady && store.ttsActiveSummary) return `当前生效：${store.ttsActiveSummary}`
  if (activeProvider.value && !activeProvider.value.keySet) return `${activeProvider.value.name} · 待配置 Key`
  return ''
})

const voiceOptions = computed(() => store.currentTtsVoices)

/** 仅展示本模块（语音合成）的测试结果，绝不混入文本/视觉模型结果 */
const effectiveTtsBanner = computed<ScopedTestOutcome | null>(() => {
  if (ttsTested.value) return ttsTested.value
  const speech = activeProvider.value?.testParts?.tts
  if (!speech) return null
  return speech.ok
    ? { ok: true, tone: 'ok', text: `语音合成正常 · 延迟 ${speech.ms} ms`, latencyMs: speech.ms }
    : { ok: false, tone: 'bad', text: `语音合成不可用：${speech.reason}`, latencyMs: speech.ms }
})

const isOpenAiLikeTts = computed(() => {
  if (!activeProvider.value) return false
  const native = ttsEngineOf(activeProvider.value.baseUrl)
  return !native
})

async function setDefaultVoice(value: unknown) {
  const voiceId = normalizeVoiceInput(store.ttsEngine, String(value || ''))
  if (!voiceId) return
  const ok = await store.setDefaultVoice(voiceId)
  if (ok) ElMessage.success(`默认音色已设为「${voiceDisplayName(voiceId)}」`)
  else ElMessage.error('默认音色保存失败')
}

function normalizeOfficialCloudUrl(raw: string): string {
  const trimmed = raw.trim().replace(/\/+$/, '')
  if (!trimmed) return ''
  try {
    const parsed = new URL(trimmed)
    const host = parsed.hostname.toLowerCase()
    const isOfficial =
      host === 'api.deepseek.com' || ALIYUN_HOSTS.some((h) => host === h || host.endsWith(`.${h}`))
    if (parsed.protocol === 'http:' && (!parsed.port || parsed.port === '80') && isOfficial) {
      return `https://${trimmed.slice('http://'.length)}`
    }
  } catch {
    /* 交给后续校验处理 */
  }
  return trimmed
}

function isPureHttpsUpgrade(prevUrl: string, nextUrl: string): boolean {
  try {
    const prev = new URL(prevUrl)
    const next = new URL(nextUrl)
    return (
      prev.protocol === 'http:' &&
      (!prev.port || prev.port === '80') &&
      next.protocol === 'https:' &&
      (!next.port || next.port === '443') &&
      prev.hostname.toLowerCase() === next.hostname.toLowerCase()
    )
  } catch {
    return false
  }
}

async function setBaseUrl(): Promise<boolean> {
  const target = activeProvider.value
  if (!target) return false
  const url = normalizeOfficialCloudUrl(urlDraft.value)
  if (!url) {
    urlDraft.value = target.baseUrl
    ElMessage.warning('Base URL 不能为空')
    return false
  }
  urlDraft.value = url
  if (url === target.baseUrl) return true
  if (target.keySet) {
    let originChanged = false
    try {
      originChanged =
        new URL(url).origin !== new URL(target.baseUrl).origin && !isPureHttpsUpgrade(target.baseUrl, url)
    } catch {
      originChanged = true
    }
    if (originChanged) {
      try {
        await ElMessageBox.confirm(
          '更换 Base URL 域名会清空该服务商已保存的 API Key，需要重新填写。确定更换吗？',
          '更换接口地址',
          { confirmButtonText: '确定更换', cancelButtonText: '取消', type: 'warning' },
        )
      } catch {
        urlDraft.value = target.baseUrl
        return false
      }
    }
  }
  store.updateProvider(target.id, { baseUrl: url })
  ttsTested.value = null
  return true
}

function setTtsModel(value: unknown) {
  const target = activeProvider.value
  if (!target) return
  store.updateProvider(target.id, { ttsModel: String(value ?? '').trim() })
  ttsTested.value = null
}

async function refreshModels() {
  const target = activeProvider.value
  if (!target?.keySet) {
    ElMessage.warning('请先保存 API Key 再拉取可用模型')
    return
  }
  const res = await store.fetchModels(target.id, { force: true })
  if (res.ok) {
    if (res.count > 0) ElMessage.success(`已拉取该 Key 下 ${res.count} 个可用模型`)
    else ElMessage.info('接口返回空列表，可直接在下拉框中手动输入模型名')
  } else {
    ElMessage.error(res.error || '拉取模型列表失败')
  }
}

async function saveAndTestTts() {
  const target = activeProvider.value
  if (!target) return
  ttsTested.value = null
  if (urlDraft.value.trim() && normalizeOfficialCloudUrl(urlDraft.value) !== target.baseUrl) {
    if (!(await setBaseUrl())) return
  }
  if (keyDraft.value.trim()) {
    const problem = await store.setKey(target.id, keyDraft.value, { scope: 'tts' })
    if (problem) {
      ttsTested.value = { ok: false, tone: 'bad', text: problem }
      return
    }
    keyDraft.value = ''
    editingSharedKey.value = false
  }
  if (!target.keySet) {
    ttsTested.value = { ok: false, tone: 'bad', text: '请先填写语音合成 API Key' }
    return
  }
  ttsTested.value = await store.testProvider(target.id, 'tts')
}

async function clearTtsKey() {
  const target = activeProvider.value
  if (!target) return
  const note = isSharedWithLlm.value
    ? `「${target.name}」的 API Key 同时被文本/视觉模型复用，清除后两边均需重新填写。确认清除？`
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
  ttsTested.value = null
  ElMessage.success('已清除 API Key')
}

function onTtsProviderCreated(id: string) {
  ttsId.value = id
  ElMessage.success('已添加语音服务商，请填写 API Key')
}

/** 供向导「下一步」调用：仅保存语音模块的草稿 Key，不改动文本/视觉分工 */
async function saveDraft(): Promise<boolean> {
  const target = activeProvider.value
  if (keyDraft.value.trim() && target) {
    const problem = await store.setKey(target.id, keyDraft.value, { scope: 'tts' })
    if (problem) {
      ElMessage.error(problem)
      return false
    }
    keyDraft.value = ''
    editingSharedKey.value = false
  }
  return true
}

defineExpose({ saveDraft })
</script>

<template>
  <SectionCard :title="props.title" :hint="headerHint">
    <p class="panel-desc">
      负责微课配音、字幕时间轴与专属声音复刻。与「文本与视觉模型」完全独立，可单独填写语音 Key、自动复用同服务商密钥，或直接选用免 Key 的免费语音。
    </p>

    <!-- ① 语音合成服务选择（选中即生效） -->
    <div class="provider-list">
      <label v-for="p in ttsRows" :key="p.id" class="provider-card" :class="{ on: ttsId === p.id }">
        <el-radio v-model="ttsId" :value="p.id" />
        <span class="provider-main">
          <span class="provider-title">
            <b>{{ p.name }}</b>
            <span v-if="p.recommended" class="chip chip--accent">推荐 · 支持声音复刻</span>
            <span v-if="p.builtin" class="chip chip--accent">免费 · 免 Key</span>
          </span>
          <em class="provider-sub">{{ p.engineText }}</em>
        </span>
        <span class="provider-tail">
          <span v-if="ttsId === p.id && p.ready" class="chip chip--ok">当前生效</span>
          <span v-if="!p.builtin" class="chip" :class="p.keySet ? 'chip--ok' : 'chip--outline'">
            {{ p.keySet ? (p.shared ? `复用密钥 · ${p.tail}` : `已配置 · ${p.tail}`) : '未配置 Key' }}
          </span>
        </span>
      </label>
    </div>

    <div class="add-row">
      <el-button size="small" @click="addOpen = true">
        <AppIcon name="plus" :size="13" /> 添加其他语音服务商
      </el-button>
    </div>

    <!-- ② 当前语音服务的独立配置区 -->
    <div v-if="activeEngine === 'edge'" class="config-box">
      <div class="reuse-bar">
        <AppIcon name="circle-check" :size="15" />
        <span class="reuse-txt">已启用微软免费语音：无需 API Key 或接口地址，联网即可直接试听与合成配音</span>
      </div>

      <div v-if="voiceOptions.length" class="form-rows row-mt">
        <div class="form-row">
          <label>默认音色</label>
          <div class="form-ctrl voice-ctrl">
            <el-select
              class="voice-select"
              :model-value="store.defaultVoice"
              size="small"
              @change="setDefaultVoice"
            >
              <el-option v-for="v in voiceOptions" :key="v.id" :value="v.id" :label="v.name" />
            </el-select>
            <VoicePreviewButton :voice="store.defaultVoice" />
          </div>
        </div>
      </div>
    </div>

    <div v-else-if="activeProvider" class="config-box">
      <div class="config-box-head">
        <b>{{ activeProvider.name }} · 语音合成配置</b>
        <code v-if="store.ttsActiveModel" class="model-tag">{{ store.ttsActiveModel }}</code>
        <span class="spacer" />
      </div>

      <div class="form-rows">
        <!-- API Key：复用提示 或 独立输入（绝不影响文本模型） -->
        <div class="form-row">
          <label>API Key</label>
          <div class="form-ctrl">
            <div v-if="keySharedReady && !editingSharedKey" class="reuse-bar">
              <AppIcon name="circle-check" :size="15" />
              <span class="reuse-txt">
                已自动复用「{{ activeProvider.name }}」密钥（<code>{{ activeMasked }}</code>），无需重复填写
              </span>
              <span class="reuse-ops">
                <el-button size="small" @click="editingSharedKey = true">修改密钥</el-button>
                <el-button size="small" type="primary" :loading="testingTts" @click="saveAndTestTts">
                  测试语音合成
                </el-button>
              </span>
            </div>
            <div v-else class="key-row">
              <el-input
                v-model="keyDraft"
                :type="keyVisible ? 'text' : 'password'"
                :placeholder="activeProvider.keySet ? `已配置 ${activeMasked}` : 'sk-…（语音专用密钥）'"
                class="key-input"
                @keyup.enter="saveAndTestTts"
              >
                <template #prefix><AppIcon name="key" :size="14" /></template>
              </el-input>
              <span class="key-actions">
                <el-button @click="keyVisible = !keyVisible">{{ keyVisible ? '隐藏' : '显示' }}</el-button>
                <el-button v-if="activeProvider.keySet" plain type="danger" @click="clearTtsKey">清除</el-button>
                <el-button type="primary" :loading="testingTts" @click="saveAndTestTts">
                  {{ keyDraft.trim() || !activeProvider.keySet ? '保存并测试' : '测试语音' }}
                </el-button>
              </span>
            </div>
          </div>
        </div>

        <!-- 接口地址：独立语音服务商或 OpenAI 兼容网关可在此直接修改（如百炼工作空间专属域名） -->
        <div v-if="isOpenAiLikeTts || !isSharedWithLlm" class="form-row">
          <label>接口地址</label>
          <div class="form-ctrl">
            <el-input v-model="urlDraft" class="mono-input" :placeholder="URL_HINT" @change="setBaseUrl" />
          </div>
        </div>

        <!-- 兼容 /audio/speech 的语音模型选择 -->
        <div v-if="isOpenAiLikeTts" class="form-row">
          <label>语音模型</label>
          <div class="form-ctrl model-ctrl">
            <el-select
              :model-value="activeProvider.ttsModel"
              filterable
              allow-create
              clearable
              default-first-option
              :placeholder="TTS_MODEL_HINT"
              @change="setTtsModel"
            >
              <el-option-group v-for="g in ttsModelGroups" :key="g.label" :label="g.label">
                <el-option v-for="m in g.options" :key="m" :label="m" :value="m" />
              </el-option-group>
            </el-select>
            <el-button size="small" :loading="loadingModels" :disabled="!activeProvider.keySet" @click="refreshModels">
              <AppIcon v-if="!loadingModels" name="refresh" :size="13" />
              {{ activeRemoteModels.length ? `刷新（${activeRemoteModels.length}）` : '拉取模型' }}
            </el-button>
          </div>
        </div>

        <!-- 默认音色 + 试听 + 复刻快捷入口 -->
        <div v-if="voiceOptions.length" class="form-row">
          <label>默认音色</label>
          <div class="form-ctrl voice-ctrl">
            <el-select
              class="voice-select"
              :model-value="store.defaultVoice"
              size="small"
              :filterable="activeEngine === 'openai'"
              :allow-create="activeEngine === 'openai'"
              default-first-option
              @change="setDefaultVoice"
            >
              <el-option v-for="v in voiceOptions" :key="v.id" :value="v.id" :label="v.name">
                <span class="voice-opt">
                  <span>{{ v.name }}</span>
                  <span v-if="v.cloned" class="voice-opt-clone">我的声音</span>
                </span>
              </el-option>
            </el-select>
            <VoicePreviewButton :voice="store.defaultVoice" />
            <el-button
              v-if="props.showCloneShortcut && activeEngine === 'qwen' && store.ttsReady"
              size="small"
              plain
              @click="emit('open-clone')"
            >
              <AppIcon name="mic" :size="13" /> 复刻我的声音
            </el-button>
          </div>
        </div>
      </div>

      <!-- 仅展示语音合成单路测试结果 -->
      <div v-if="effectiveTtsBanner" class="test-result" :class="effectiveTtsBanner.tone">
        <AppIcon
          :name="
            effectiveTtsBanner.tone === 'bad'
              ? 'circle-alert'
              : effectiveTtsBanner.tone === 'warn'
                ? 'info'
                : 'circle-check'
          "
          :size="15"
        />
        <span>{{ effectiveTtsBanner.text }}</span>
      </div>

      <div v-if="!store.ttsReady" class="warn-line">
        <AppIcon name="triangle-alert" :size="14" />
        <span>
          {{ store.ttsProblem }}；也可直接点选上方「微软免费语音」免密钥使用
        </span>
      </div>
    </div>

    <AddProviderDialog v-model:open="addOpen" mode="tts" @created="onTtsProviderCreated" />
  </SectionCard>
</template>

<style scoped>
.panel-desc {
  margin: 0 0 12px;
  color: var(--text-2);
  font-size: var(--fs-sm);
  line-height: 1.6;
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
  color: var(--text-3);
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

.config-box-head {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  margin-bottom: 12px;
  padding-bottom: 10px;
  border-bottom: 1px solid var(--border);
}

.config-box-head b {
  font-size: var(--fs-md);
  color: var(--text-1);
}

.model-tag {
  padding: 2px 8px;
  border-radius: 999px;
  border: 1px solid var(--border);
  background: var(--bg-elevated);
  color: var(--text-2);
  font-family: var(--font-mono, ui-monospace, monospace);
  font-size: var(--fs-xs);
}

.form-rows {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.row-mt {
  margin-top: 12px;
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

.voice-ctrl {
  flex-direction: row;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.voice-select {
  width: 240px;
  max-width: 100%;
}

.voice-opt {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  width: 100%;
}

.voice-opt-clone {
  padding: 0 6px;
  border-radius: 999px;
  background: var(--accent-weak);
  color: var(--accent);
  font-size: 11px;
  line-height: 18px;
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
  padding: 8px 12px;
  border-radius: var(--r-panel);
  background: var(--warn-bg);
  color: var(--warn);
  font-size: var(--fs-sm);
}
</style>
