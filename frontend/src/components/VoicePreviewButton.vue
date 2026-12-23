<script setup lang="ts">
/**
 * 轻量音色试听按钮：传入 `:voice="selectedVoice"`，点击调用 `api.previewVoice(voice)` 播放试听音频。
 * 优先走 Web Audio API（点击当下同步解锁 AudioContext，规避 macOS WKWebView 的 blob: 播放与自动播放限制），
 * 解码或环境不支持时自动回退到挂载的 `<audio>` 元素，并保留「二次点击播放」兜底。
 */
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'

import AppIcon from '@/components/AppIcon.vue'
import { ApiError, api } from '@/api/client'
import { createAudioPreviewPlayer } from '@/lib/audioPreview'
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
const audioElement = ref<HTMLAudioElement | null>(null)
const player = createAudioPreviewPlayer()
let reqToken = 0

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
  player.stop()
  state.value = 'idle'
}

function playbackCallbacks(myToken: number) {
  return {
    onPlaying: () => {
      if (myToken === reqToken) state.value = 'playing'
    },
    onEnded: () => {
      if (myToken === reqToken) state.value = 'idle'
    },
    onNeedsGesture: () => {
      if (myToken === reqToken) {
        state.value = 'ready'
        ElMessage.info('试听音频已准备好，请再次点击播放')
      }
    },
    onError: (msg: string) => {
      if (myToken === reqToken) {
        cleanup()
        ElMessage.error(msg || '试听音频播放失败')
      }
    },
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
  // 必须在点击事件的同步栈内提前解锁 AudioContext，否则 macOS WebKit 在 await 后可能拒绝出声
  player.prime()

  if (state.value === 'ready') {
    const myToken = reqToken
    await player.playPrepared(playbackCallbacks(myToken))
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
    await player.playBlob(blob, playbackCallbacks(myToken), audioElement.value)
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
