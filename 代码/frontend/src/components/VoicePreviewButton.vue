<script setup lang="ts">
/**
 * 轻量音色试听按钮：传入 `:voice="selectedVoice"`，点击调用 `api.previewVoice(voice)` 播放试听音频。
 * 加载中显示状态、播放中再次点击可随时停止，切换音色或离开组件时自动停止并释放 ObjectURL。
 */
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'

import AppIcon from '@/components/AppIcon.vue'
import { ApiError, api } from '@/api/client'
import { voiceDisplayName } from '@/lib/voices'
import { useProviderStore } from '@/stores/providers'

const props = withDefaults(
  defineProps<{
    voice?: string
    text?: string
    label?: string
    size?: 'small' | 'default'
    plain?: boolean
  }>(),
  {
    voice: '',
    text: undefined,
    label: '试听音色',
    size: 'small',
    plain: false,
  },
)

const providerStore = useProviderStore()
const state = ref<'idle' | 'loading' | 'playing'>('idle')

let audio: HTMLAudioElement | null = null
let objectUrl = ''
let reqToken = 0

const effectiveVoice = computed(() => props.voice || providerStore.defaultVoice)
const voiceTitle = computed(() => {
  const name = voiceDisplayName(effectiveVoice.value)
  if (state.value === 'playing') return `正在试听「${name}」，点击停止`
  if (!name) return '试听音色'
  return providerStore.ttsEngine === 'edge'
    ? `试听「${name}」（免费微软语音合成）`
    : `试听「${name}」（调用语音合成接口，按字数少量计费）`
})

function cleanup() {
  reqToken += 1
  if (audio) {
    audio.onended = null
    audio.onerror = null
    audio.pause()
    audio = null
  }
  if (objectUrl) {
    URL.revokeObjectURL(objectUrl)
    objectUrl = ''
  }
  state.value = 'idle'
}

watch(
  () => props.voice,
  () => {
    if (state.value !== 'idle') cleanup()
  },
)

async function toggle() {
  if (state.value === 'playing' || state.value === 'loading') {
    cleanup()
    return
  }
  if (providerStore.ttsProblem) {
    ElMessage.warning(`${providerStore.ttsProblem}，请先配置语音合成服务商与 API Key`)
    return
  }
  const v = effectiveVoice.value
  if (!v) {
    ElMessage.warning('请先选择音色')
    return
  }
  const myToken = ++reqToken
  state.value = 'loading'
  try {
    const sample = props.text?.trim() || '同学你好，欢迎来到本节微课学习，下面我们开始讲解核心内容。'
    const blob = await api.previewVoice(v, sample)
    if (myToken !== reqToken) return
    objectUrl = URL.createObjectURL(blob)
    const el = new Audio(objectUrl)
    audio = el
    el.onended = () => {
      if (myToken === reqToken) cleanup()
    }
    el.onerror = () => {
      if (myToken === reqToken) {
        cleanup()
        ElMessage.error('试听音频播放失败')
      }
    }
    state.value = 'playing'
    await el.play()
  } catch (error) {
    if (myToken !== reqToken) return
    cleanup()
    const msg = error instanceof ApiError ? error.message : error instanceof Error ? error.message : String(error)
    ElMessage.error(msg || '试听失败')
  }
}

onBeforeUnmount(() => {
  cleanup()
})
</script>

<template>
  <el-button
    :size="size"
    :type="state === 'playing' ? 'primary' : 'default'"
    :plain="plain || state === 'playing'"
    :loading="state === 'loading'"
    :disabled="Boolean(providerStore.ttsProblem)"
    :title="providerStore.ttsProblem || voiceTitle"
    class="voice-preview-btn"
    @click="toggle"
  >
    <AppIcon v-if="state !== 'loading'" :name="state === 'playing' ? 'pause' : 'volume'" :size="13" />
    <span>{{ state === 'loading' ? '合成中' : state === 'playing' ? '停止' : label }}</span>
  </el-button>
</template>

<style scoped>
.voice-preview-btn :deep(span) {
  display: inline-flex;
  align-items: center;
  gap: 4px;
}
</style>
