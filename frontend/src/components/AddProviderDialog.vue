<script setup lang="ts">
/** 添加服务商：支持通用模式、文本/视觉模式与语音合成模式；地址可当场改，创建后再填 Key。 */
import { computed, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'

import AppIcon from '@/components/AppIcon.vue'
import { TTS_ENGINE_MODELS, ttsEngineOf } from '@/lib/voices'
import { useProviderStore } from '@/stores/providers'

const props = withDefaults(defineProps<{ mode?: 'all' | 'llm' | 'tts' }>(), {
  mode: 'all',
})

const store = useProviderStore()
const open = defineModel<boolean>('open', { default: false })
const emit = defineEmits<{ created: [id: string] }>()

const visiblePresets = computed(() => {
  if (props.mode === 'tts') {
    return store.presets
      .filter((p) => p.custom || Boolean(ttsEngineOf(p.baseUrl, p.ttsModels?.[0])))
      .sort((a, b) => (a.id === 'dashscope' ? -1 : b.id === 'dashscope' ? 1 : 0))
  }
  return store.presets
})

const picked = ref('deepseek')
/** 接口地址：选了哪个预设就带出它的地址，可以改（代理、别的地域、自建网关）；自定义的要自己填 */
const baseUrl = ref('')
/** 语音模式下自建网关的默认语音模型 */
const ttsModel = ref('')

const pickedPreset = computed(() => visiblePresets.value.find((p) => p.id === picked.value))
const showTtsModelInput = computed(() => props.mode === 'tts' && Boolean(pickedPreset.value?.custom))

watch(open, (isOpen) => {
  if (!isOpen) return
  const existing = new Set(store.items.map((i) => i.presetId))
  const firstUnused = visiblePresets.value.find((p) => !p.custom && !existing.has(p.id))
  picked.value = firstUnused?.id ?? visiblePresets.value[0]?.id ?? 'custom'
  ttsModel.value = ''
})

watch(
  [picked, open],
  () => {
    const preset = visiblePresets.value.find((p) => p.id === picked.value)
    baseUrl.value = preset?.baseUrl ?? ''
    ttsModel.value = preset?.ttsModels?.[0] ?? ''
  },
  { immediate: true },
)

function presetTtsLabel(p: (typeof store.presets)[number]): string {
  const eng = ttsEngineOf(p.baseUrl, p.ttsModels?.[0])
  if (eng === 'qwen') return `语音 · ${TTS_ENGINE_MODELS.qwen}`
  if (eng === 'deepseek') return `语音 · ${TTS_ENGINE_MODELS.deepseek}`
  if (eng === 'openai' && p.ttsModels?.[0]) return `语音 · ${p.ttsModels[0]}`
  return '自定义 /audio/speech 语音模型'
}

function confirm() {
  const url = baseUrl.value.trim()
  if (!url) {
    ElMessage.warning('请填写 Base URL')
    return
  }
  const model = showTtsModelInput.value ? ttsModel.value.trim() : undefined
  if (showTtsModelInput.value && !model) {
    ElMessage.warning('请填写兼容 /audio/speech 的语音模型名（如 tts-1、glm-tts）')
    return
  }
  const id = store.addProvider(picked.value, url, model)
  open.value = false
  emit('created', id)
}
</script>

<template>
  <el-dialog v-model="open" width="540px" align-center>
    <template #header>
      <div class="head">
        <span class="ico"><AppIcon :name="mode === 'tts' ? 'volume' : 'plug'" :size="16" /></span>
        <div class="head-txt">
          <h3>{{ mode === 'tts' ? '添加语音合成服务商' : '添加服务商' }}</h3>
          <p class="head-sub">
            {{
              mode === 'tts'
                ? '选择支持语音合成的服务商预设，或接入兼容 /audio/speech 的自定义网关'
                : '选择预设模板或自定义 OpenAI 兼容接口，添加后再配置密钥'
            }}
          </p>
        </div>
      </div>
    </template>

    <div class="presets">
      <label v-for="p in visiblePresets" :key="p.id" class="preset" :class="{ on: picked === p.id }">
        <el-radio v-model="picked" :value="p.id" />
        <span class="p-main">
          <span class="p-head">
            <b>{{ p.name }}</b>
            <span v-if="mode !== 'tts' && p.id === 'deepseek'" class="chip chip--accent">推荐</span>
            <span v-if="mode !== 'tts' && ttsEngineOf(p.baseUrl, p.ttsModels?.[0])" class="chip chip--ok">支持语音</span>
            <span v-if="mode === 'tts' && p.id === 'dashscope'" class="chip chip--ok">推荐 · 支持声音复刻</span>
          </span>
          <em class="mono p-url" :title="p.baseUrl || '自定义地址'">{{ p.baseUrl || '自定义地址' }}</em>
          <em v-if="p.note" class="p-note">{{ p.note }}</em>
          <span v-if="mode === 'tts'" class="models">
            <span class="chip chip--accent">{{ presetTtsLabel(p) }}</span>
          </span>
          <span v-else class="models">
            <span v-for="m in p.textModels.slice(0, 2)" :key="m" class="chip">文本 · {{ m }}</span>
            <span v-for="m in p.visionModels.slice(0, 1)" :key="m" class="chip chip--accent">视觉 · {{ m }}</span>
            <span v-if="!p.textModels.length" class="chip chip--outline">自定义模型名称</span>
          </span>
        </span>
      </label>
    </div>

    <div class="url-row">
      <label for="add-provider-url">Base URL</label>
      <el-input id="add-provider-url" v-model="baseUrl" class="mono-input" placeholder="https://…/v1" @keyup.enter="confirm" />
    </div>
    <div v-if="showTtsModelInput" class="url-row">
      <label for="add-provider-tts">语音模型</label>
      <el-input
        id="add-provider-tts"
        v-model="ttsModel"
        class="mono-input"
        placeholder="如 tts-1、glm-tts、FunAudioLLM/CosyVoice2-0.5B"
        @keyup.enter="confirm"
      />
    </div>

    <template #footer>
      <el-button @click="open = false">取消</el-button>
      <el-button type="primary" @click="confirm">添加</el-button>
    </template>
  </el-dialog>
</template>

<style scoped>
.head {
  display: flex;
  align-items: center;
  gap: 12px;
}

.ico {
  width: 36px;
  height: 36px;
  flex: 0 0 auto;
  display: grid;
  place-items: center;
  border-radius: var(--r-btn);
  border: 1px solid color-mix(in srgb, var(--accent) 22%, transparent);
  background: var(--accent-weak);
  color: var(--accent);
}

.head-txt {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}

h3 {
  font-size: var(--fs-lg);
  color: var(--text-1);
}

.head-sub {
  margin: 0;
  color: var(--text-3);
  font-size: var(--fs-xs);
  font-weight: 400;
}

.url-row {
  display: flex;
  align-items: center;
  gap: 12px;
  margin-top: var(--sp-3);
  padding: 0 3px;
}

.url-row label {
  flex: 0 0 auto;
  color: var(--text-2);
  font-size: var(--fs-sm);
}

.url-row .mono-input :deep(.el-input__inner) {
  font-family: var(--font-mono, ui-monospace, monospace);
  font-size: var(--fs-sm);
}

.presets {
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
  max-height: 44vh;
  overflow: auto;
  padding: 3px;
}

.preset {
  display: flex;
  align-items: flex-start;
  gap: 11px;
  padding: 13px 15px;
  border: 1px solid var(--border);
  border-radius: var(--r-card);
  background: var(--bg-elevated);
  cursor: pointer;
  transition:
    border-color var(--dur-fast),
    background-color var(--dur-fast),
    box-shadow var(--dur-fast);
}

.preset:hover {
  border-color: var(--border-strong);
  background: var(--bg-surface);
  box-shadow: var(--shadow-1);
}

.preset.on {
  border-color: var(--accent-fill);
  background: var(--accent-weak);
  box-shadow: 0 0 0 2px var(--focus-ring);
}

.preset :deep(.el-radio) {
  --el-color-primary: var(--accent-fill);
  height: 22px;
  margin-right: 0;
}

.preset :deep(.el-radio__label) {
  display: none;
}

.p-main {
  display: flex;
  flex-direction: column;
  gap: 4px;
  flex: 1;
  min-width: 0;
}

.p-head {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
}

.p-head b {
  font-size: var(--fs-md);
  color: var(--text-1);
}

.p-url {
  color: var(--text-2);
  font-size: var(--fs-xs);
  font-style: normal;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.p-note {
  color: var(--text-3);
  font-size: var(--fs-xs);
  font-style: normal;
  line-height: 1.45;
  white-space: normal;
}

.models {
  display: flex;
  flex-wrap: wrap;
  gap: 5px;
  margin-top: 4px;
}
</style>
