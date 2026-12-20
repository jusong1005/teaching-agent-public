<script setup lang="ts">
/**
 * 轻量音色试听按钮：传入 `:voice="selectedVoice"`，点击调用 `api.previewVoice(voice)` 播放试听音频。
 * 加载中显示状态、播放中再次点击可随时停止，切换音色或离开组件时自动停止并释放 ObjectURL。
 * macOS WebKit 可能在异步合成完成后拒绝自动播放，此时保留已准备好的音频，下一次点击会在用户手势中播放。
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
const state = ref<'idle' | 'loading' | 'ready' | 'playing'>('idle')

let audio: HTMLAudioElement | null = null
let objectUrl = ''
let reqToken = 0
const audioElement = ref<HTMLAudioElement | null>(null)

const effectiveVoice = computed(() => props.voice || providerStore.defaultVoice)
const voiceTitle = computed(() => {
  const name = voiceDisplayName(effectiveVoice.value)
  if (state.value === 'playing') return `正在试听「${name}」，点击停止`
  if (state.value === 'ready') return `试听音频已准备好，点击播放「${name}」`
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
    audio.removeAttribute('src')
    audio.load()
    audio = null
  }
  if (objectUrl) {
    URL.revokeObjectURL(objectUrl)
    objectUrl = ''
  }
  state.value = 'idle'
}

function autoplayBlocked(error: unknown): boolean {
  return error instanceof DOMException
    ? error.name === 'NotAllowedError' || error.name === 'AbortError'
    : error instanceof Error && /not allowed|user gesture|autoplay/i.test(error.message)
}

async function playPrepared(myToken: number) {
  if (!audio || myToken !== reqToken) return false
  try {
    await audio.play()
    if (myToken === reqToken) state.value = 'playing'
    return true
  } catch (error) {
    if (myToken !== reqToken) return false
    state.value = 'ready'
    throw error
  }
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
  if (state.value === 'ready') {
    const myToken = reqToken
    try {
      await playPrepared(myToken)
    } catch (error) {
      if (autoplayBlocked(error)) {
        ElMessage.info('试听音频已准备好，请再次点击播放')
      } else {
        cleanup()
        const msg = error instanceof Error ? error.message : String(error)
        ElMessage.error(msg || '试听音频播放失败')
      }
    }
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
    if (!blob.size) throw new Error('试听服务返回了空音频')
    objectUrl = URL.createObjectURL(blob)
    const el = audioElement.value ?? new Audio()
    el.preload = 'auto'
    el.src = objectUrl
    el.load()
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
    state.value = 'ready'
    try {
      await playPrepared(myToken)
    } catch (error) {
      if (myToken !== reqToken) return
      if (autoplayBlocked(error)) {
        ElMessage.info('试听音频已准备好，请再次点击播放')
      } else {
        cleanup()
        const msg = error instanceof Error ? error.message : String(error)
        ElMessage.error(msg || '试听音频播放失败')
      }
    }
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
    <span>{{ state === 'loading' ? '合成中' : state === 'playing' ? '停止' : state === 'ready' ? '点击播放' : label }}</span>
  </el-button>
  <audio ref="audioElement" class="voice-preview-audio" preload="auto" />
</template>

<style scoped>
.voice-preview-btn :deep(span) {
  display: inline-flex;
  align-items: center;
  gap: 4px;
}

.voice-preview-audio {
  position: absolute;
  width: 1px;
  height: 1px;
  opacity: 0;
  pointer-events: none;
}
</style>
