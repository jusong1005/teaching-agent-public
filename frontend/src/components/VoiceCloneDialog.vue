<script setup lang="ts">
/**
 * 专属声音复刻弹窗：支持「现场麦克风录音」或「上传本地音频」，
 * 调用阿里云百炼 voice-enrollment 绑定至 qwen-audio-3.1-tts-flash。
 */
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'

import AppIcon from '@/components/AppIcon.vue'
import VoicePreviewButton from '@/components/VoicePreviewButton.vue'
import { ApiError, api, type ClonedVoice } from '@/api/client'
import { isDesktop, onFilesDropped } from '@/lib/desktop'
import { useProviderStore } from '@/stores/providers'

const props = withDefaults(
  defineProps<{
    modelValue: boolean
    /** 复刻完成后是否默认勾选「设为默认音色」 */
    defaultAsPrimary?: boolean
  }>(),
  {
    defaultAsPrimary: true,
  },
)

const emit = defineEmits<{
  'update:modelValue': [value: boolean]
  created: [voice: ClonedVoice]
}>()

const router = useRouter()
const providers = useProviderStore()

const ACCEPT_EXT = '.wav,.mp3,.m4a,.aac,.ogg,.opus,.flac,.webm,.mp4,.mov'
const AUDIO_EXT_RE = /\.(wav|mp3|m4a|aac|ogg|opus|flac|webm|mp4|mov)$/i
const MAX_RECORD_SEC = 55
const SAMPLE_SCRIPTS = [
  '各位同学大家好，欢迎来到今天的课程。接下来我们结合课件内容，循序渐进地梳理这一节的核心概念与典型案例，帮助大家真正做到融会贯通。',
  '同学们好，这节课我们来学习一个非常关键的知识点。请大家先看屏幕上的示意图，注意观察输入与输出之间的对应关系，我们一步一步来推导。',
  '在日常教学与工程实践当中，理解原理往往比死记硬背更重要。下面我们通过两个贴近实际的例子，把刚才讲过的方法串联起来做一次完整演练。',
]

type SourceMode = 'record' | 'upload'

const mode = ref<SourceMode>('record')
const scriptIdx = ref(0)
const voiceName = ref('我的声音')
const setAsDefault = ref(props.defaultAsPrimary)

// 录音状态
const recording = ref(false)
const recordSeconds = ref(0)
const micLevel = ref(0)
const micError = ref('')
const recordedBlob = ref<Blob | null>(null)
const recordedMime = ref('')

// 上传状态
const fileInput = ref<HTMLInputElement | null>(null)
const dragOver = ref(false)
const loadingLocalFile = ref(false)
const pickedFile = ref<File | null>(null)
const pickedDuration = ref<number | null>(null)
const uploadError = ref('')

let stopDesktopDrop: (() => void) | null = null
let desktopDropGen = 0

function releaseDesktopDrop() {
  desktopDropGen += 1
  if (stopDesktopDrop) {
    stopDesktopDrop()
    stopDesktopDrop = null
  }
  dragOver.value = false
}

async function attachDesktopDrop() {
  if (!isDesktop) return
  releaseDesktopDrop()
  const gen = desktopDropGen
  const stop = await onFilesDropped({
    hover: (over) => {
      if (canClone.value && !created.value && !submitting.value) {
        dragOver.value = over
      }
    },
    drop: (paths) => {
      void handleDesktopDrop(paths)
    },
  })
  if (gen !== desktopDropGen) {
    stop()
    return
  }
  stopDesktopDrop = stop
}

async function handleDesktopDrop(paths: string[]) {
  dragOver.value = false
  if (!canClone.value || created.value || submitting.value || !paths.length) return
  if (mode.value !== 'upload') {
    mode.value = 'upload'
  }
  const targetPath = paths.find((p) => AUDIO_EXT_RE.test(p))
  if (!targetPath) {
    uploadError.value = '仅支持 WAV / MP3 / M4A / AAC / OGG / FLAC / WebM / MP4 音频文件'
    return
  }
  uploadError.value = ''
  submitError.value = ''
  loadingLocalFile.value = true
  try {
    const file = await api.readLocalVoiceSample(targetPath)
    applyPickedFile(file)
  } catch (error) {
    uploadError.value = error instanceof ApiError ? error.message : `读取音频失败：${String(error)}`
  } finally {
    loadingLocalFile.value = false
  }
}

// 共用试听与提交状态
const previewUrl = ref('')
const submitting = ref(false)
const submitError = ref('')
const created = ref<ClonedVoice | null>(null)

let mediaStream: MediaStream | null = null
let mediaRecorder: MediaRecorder | null = null
let recordedChunks: BlobPart[] = []
let recordTimer: number | undefined
let audioCtx: AudioContext | null = null
let rafId = 0

const canClone = computed(() => providers.ttsEngine === 'qwen' && providers.ttsReady)
const activeSampleScript = computed(() => SAMPLE_SCRIPTS[scriptIdx.value % SAMPLE_SCRIPTS.length])

const activeBlob = computed<Blob | null>(() => (mode.value === 'record' ? recordedBlob.value : pickedFile.value))
const activeFilename = computed(() => {
  if (mode.value === 'upload' && pickedFile.value) return pickedFile.value.name
  const mime = recordedMime.value.toLowerCase()
  if (mime.includes('mp4')) return 'recording.m4a'
  if (mime.includes('ogg')) return 'recording.ogg'
  if (mime.includes('wav')) return 'recording.wav'
  return 'recording.webm'
})

const activeDurationText = computed(() => {
  if (mode.value === 'record') {
    return recordSeconds.value > 0 ? `${recordSeconds.value.toFixed(1)} 秒` : ''
  }
  return pickedDuration.value !== null ? `${pickedDuration.value.toFixed(1)} 秒` : ''
})

const canSubmit = computed(() => {
  if (!canClone.value || submitting.value || recording.value) return false
  if (!activeBlob.value) return false
  if (!voiceName.value.trim()) return false
  if (mode.value === 'record' && recordSeconds.value < 3) return false
  return true
})

const recordHint = computed(() => {
  if (recording.value) {
    if (recordSeconds.value < 5) return '继续自然朗读，至少录制 5 秒以上…'
    if (recordSeconds.value <= 25) return '时长非常合适，读完当前句子即可点击停止'
    return `即将到达最长录制时长（${MAX_RECORD_SEC} 秒）`
  }
  if (recordedBlob.value) {
    if (recordSeconds.value < 3) return '录音不足 3 秒，请重新录制 10～20 秒清晰人声'
    return '可先回放确认人声清晰、无明显环境杂音，再点击开始复刻'
  }
  return '建议在安静环境、距麦克风 15～20 厘米处，以自然讲课语速朗读 10～20 秒'
})

function formatClock(sec: number): string {
  const s = Math.max(0, Math.floor(sec))
  const mm = String(Math.floor(s / 60)).padStart(2, '0')
  const ss = String(s % 60).padStart(2, '0')
  return `${mm}:${ss}`
}

function formatBytes(bytes: number): string {
  const mb = bytes / 1024 / 1024
  return mb >= 1 ? `${mb.toFixed(1)} MB` : `${Math.max(1, Math.round(bytes / 1024))} KB`
}

function revokePreview() {
  if (previewUrl.value) {
    URL.revokeObjectURL(previewUrl.value)
    previewUrl.value = ''
  }
}

function stopMeter() {
  if (rafId) {
    window.cancelAnimationFrame(rafId)
    rafId = 0
  }
  micLevel.value = 0
  if (audioCtx) {
    void audioCtx.close().catch(() => {})
    audioCtx = null
  }
}

function releaseMic() {
  if (recordTimer) {
    window.clearInterval(recordTimer)
    recordTimer = undefined
  }
  stopMeter()
  if (mediaStream) {
    for (const track of mediaStream.getTracks()) track.stop()
    mediaStream = null
  }
  mediaRecorder = null
  recording.value = false
}

function resetState() {
  releaseMic()
  revokePreview()
  mode.value = 'record'
  micError.value = ''
  uploadError.value = ''
  submitError.value = ''
  recordedBlob.value = null
  recordedMime.value = ''
  recordSeconds.value = 0
  pickedFile.value = null
  pickedDuration.value = null
  created.value = null
  setAsDefault.value = props.defaultAsPrimary
  const nextIndex = providers.clonedVoices.length + 1
  voiceName.value = nextIndex === 1 ? '我的声音' : `我的声音 ${nextIndex}`
}

watch(
  () => props.modelValue,
  (open) => {
    if (open) {
      resetState()
      void attachDesktopDrop()
    } else {
      releaseDesktopDrop()
      releaseMic()
      revokePreview()
    }
  },
  { immediate: true },
)

watch(mode, () => {
  if (recording.value) stopRecording()
  submitError.value = ''
  revokePreview()
  const blob = mode.value === 'record' ? recordedBlob.value : pickedFile.value
  if (blob) previewUrl.value = URL.createObjectURL(blob)
})

function nextScript() {
  scriptIdx.value = (scriptIdx.value + 1) % SAMPLE_SCRIPTS.length
}

function pickBestMimeType(): string {
  if (typeof MediaRecorder === 'undefined') return ''
  const candidates = ['audio/webm;codecs=opus', 'audio/webm', 'audio/mp4', 'audio/ogg;codecs=opus']
  return candidates.find((t) => MediaRecorder.isTypeSupported(t)) ?? ''
}

async function startRecording() {
  micError.value = ''
  submitError.value = ''
  if (!navigator.mediaDevices?.getUserMedia || typeof MediaRecorder === 'undefined') {
    micError.value = '当前环境不支持网页麦克风录音，请切换到「上传音频文件」上传手机或电脑录音'
    return
  }
  try {
    const stream = await navigator.mediaDevices.getUserMedia({
      audio: {
        echoCancellation: true,
        noiseSuppression: true,
        autoGainControl: true,
      },
    })
    mediaStream = stream
    recordedChunks = []
    recordedBlob.value = null
    recordSeconds.value = 0
    revokePreview()

    // 实时音量电平条
    try {
      const Ctx = window.AudioContext || (window as unknown as { webkitAudioContext: typeof AudioContext }).webkitAudioContext
      if (Ctx) {
        audioCtx = new Ctx()
        const source = audioCtx.createMediaStreamSource(stream)
        const analyser = audioCtx.createAnalyser()
        analyser.fftSize = 256
        source.connect(analyser)
        const buf = new Uint8Array(analyser.frequencyBinCount)
        const tick = () => {
          if (!recording.value) return
          analyser.getByteTimeDomainData(buf)
          let sum = 0
          for (let i = 0; i < buf.length; i++) {
            const d = (buf[i] - 128) / 128
            sum += d * d
          }
          const rms = Math.sqrt(sum / buf.length)
          micLevel.value = Math.min(100, Math.round(rms * 320))
          rafId = window.requestAnimationFrame(tick)
        }
        rafId = window.requestAnimationFrame(tick)
      }
    } catch {
      /* 电平条不可用不影响正常录音 */
    }

    const mime = pickBestMimeType()
    const recorder = mime ? new MediaRecorder(stream, { mimeType: mime }) : new MediaRecorder(stream)
    mediaRecorder = recorder
    recordedMime.value = recorder.mimeType || mime || 'audio/webm'

    const startedAt = Date.now()
    recorder.ondataavailable = (ev) => {
      if (ev.data && ev.data.size > 0) recordedChunks.push(ev.data)
    }
    recorder.onstop = () => {
      const elapsed = Math.max(0.1, (Date.now() - startedAt) / 1000)
      recordSeconds.value = Number(elapsed.toFixed(1))
      const blob = new Blob(recordedChunks, { type: recordedMime.value || 'audio/webm' })
      recordedBlob.value = blob
      // 若录音停止前用户已切到「上传音频文件」页，不覆盖当前上传页的预览播放器
      if (mode.value === 'record') {
        revokePreview()
        previewUrl.value = URL.createObjectURL(blob)
      }
      releaseMic()
    }
    recorder.onerror = () => {
      micError.value = '录音过程中出现异常，请重试或改用上传音频文件'
      releaseMic()
    }

    recording.value = true
    recorder.start(250)
    recordTimer = window.setInterval(() => {
      const sec = (Date.now() - startedAt) / 1000
      recordSeconds.value = Number(sec.toFixed(1))
      if (sec >= MAX_RECORD_SEC) {
        stopRecording()
      }
    }, 100)
  } catch (error) {
    releaseMic()
    const name = error instanceof DOMException ? error.name : ''
    if (name === 'NotAllowedError' || name === 'PermissionDeniedError') {
      micError.value = '麦克风权限被拒绝：请在系统隐私设置中允许麦克风访问，或直接切换到「上传音频文件」'
    } else if (name === 'NotFoundError' || name === 'DevicesNotFoundError') {
      micError.value = '未检测到可用麦克风设备，请插入麦克风或切换到「上传音频文件」'
    } else {
      micError.value = `无法开启麦克风：${error instanceof Error ? error.message : String(error)}`
    }
  }
}

function stopRecording() {
  if (mediaRecorder && mediaRecorder.state !== 'inactive') {
    mediaRecorder.stop()
  } else {
    releaseMic()
  }
}

function clearRecording() {
  recordedBlob.value = null
  recordSeconds.value = 0
  micError.value = ''
  submitError.value = ''
  revokePreview()
}

function chooseFile() {
  fileInput.value?.click()
}

function applyPickedFile(file: File | null | undefined) {
  uploadError.value = ''
  submitError.value = ''
  pickedFile.value = null
  pickedDuration.value = null
  revokePreview()
  if (!file) return
  if (!AUDIO_EXT_RE.test(file.name)) {
    uploadError.value = '仅支持 WAV / MP3 / M4A / AAC / OGG / FLAC / WebM / MP4 音频文件'
    return
  }
  if (file.size > 20 * 1024 * 1024) {
    uploadError.value = '音频文件超过 20 MB，请截取 10～20 秒左右的清晰人声片段'
    return
  }
  pickedFile.value = file
  const url = URL.createObjectURL(file)
  previewUrl.value = url
  // 顺手读取本地音频时长做提前提示
  const probe = new Audio()
  probe.preload = 'metadata'
  probe.src = url
  probe.onloadedmetadata = () => {
    if (Number.isFinite(probe.duration) && probe.duration > 0) {
      pickedDuration.value = Number(probe.duration.toFixed(1))
      if (probe.duration < 3) {
        uploadError.value = `音频仅 ${probe.duration.toFixed(1)} 秒，太短了，建议 10～20 秒清晰人声（至少 3 秒）`
      } else if (probe.duration > 60) {
        uploadError.value = `音频长达 ${probe.duration.toFixed(1)} 秒（上限 60 秒），请截取 10～20 秒清晰人声`
      }
    }
  }
}

function onFileChange(ev: Event) {
  const input = ev.target as HTMLInputElement
  applyPickedFile(input.files?.[0])
  input.value = ''
}

function onDrop(ev: DragEvent) {
  dragOver.value = false
  applyPickedFile(ev.dataTransfer?.files?.[0])
}

async function submitClone() {
  if (!canSubmit.value || !activeBlob.value) return
  if (mode.value === 'upload' && uploadError.value) return
  submitting.value = true
  submitError.value = ''
  const res = await providers.createClonedVoice(
    activeBlob.value,
    activeFilename.value,
    voiceName.value.trim(),
    setAsDefault.value,
  )
  submitting.value = false
  if (!res.ok || !res.voice) {
    submitError.value = res.error || '声音复刻失败，请稍后重试'
    return
  }
  created.value = res.voice
  ElMessage.success(`专属音色「${res.voice.name}」复刻成功`)
  emit('created', res.voice)
}

function close() {
  emit('update:modelValue', false)
}

function goSettings() {
  close()
  void router.push('/settings?item=tts')
}

onBeforeUnmount(() => {
  releaseDesktopDrop()
  releaseMic()
  revokePreview()
})
</script>

<template>
  <el-dialog
    :model-value="modelValue"
    title="复刻我的声音"
    width="min(580px, 92vw)"
    class="vc-dialog"
    :close-on-click-modal="!submitting && !recording"
    :close-on-press-escape="!submitting && !recording"
    :show-close="!submitting && !recording"
    @update:model-value="emit('update:modelValue', $event)"
  >
    <div class="vc-body stack">
      <!-- 服务商前置检查 -->
      <div v-if="!canClone" class="vc-guard">
        <AppIcon name="triangle-alert" :size="15" />
        <div class="vc-guard-txt">
          <b>需要先启用阿里云百炼语音合成</b>
          <p>
            专属声音复刻使用阿里云百炼千问语音服务。请先在「设置 → 模型服务 → 语音合成」中选择阿里云百炼并填写 API Key。
          </p>
        </div>
        <el-button size="small" type="primary" plain @click="goSettings">前往设置</el-button>
      </div>

      <!-- 复刻成功态：立即可试听 -->
      <div v-else-if="created" class="vc-done">
        <div class="vc-done-head">
          <span class="vc-done-ico"><AppIcon name="circle-check" :size="20" /></span>
          <div class="vc-done-txt">
            <h4>专属音色「{{ created.name }}」已就绪</h4>
            <p class="muted">
              已绑定千问 3.1 语音合成{{ setAsDefault ? '并设为默认音色' : '' }}，现在就可以直接试听或在任意章节中选择使用。
            </p>
          </div>
        </div>
        <div class="vc-done-preview">
          <VoicePreviewButton :voice="created.id" label="试听我的复刻声音" size="default" />
          <span class="muted">点一下用你刚刚复刻的声音朗读一段课堂开场白</span>
        </div>
      </div>

      <!-- 录入表单 -->
      <template v-else>
        <div class="vc-mode-row">
          <div class="vc-seg" role="tablist" aria-label="声音样本来源">
            <button
              type="button"
              role="tab"
              :aria-selected="mode === 'record'"
              :class="{ on: mode === 'record' }"
              :disabled="submitting"
              @click="mode = 'record'"
            >
              <AppIcon name="mic" :size="13" /> 现场录音
            </button>
            <button
              type="button"
              role="tab"
              :aria-selected="mode === 'upload'"
              :class="{ on: mode === 'upload' }"
              :disabled="submitting"
              @click="mode = 'upload'"
            >
              <AppIcon name="upload" :size="13" /> 上传音频文件
            </button>
          </div>
          <span class="muted vc-tip-pill">建议 10～20 秒清晰纯人声 · 无背景音乐</span>
        </div>

        <!-- 模式 A：麦克风录音 -->
        <div v-if="mode === 'record'" class="vc-panel">
          <div class="script-box">
            <div class="script-head">
              <span class="script-lbl">参考朗读稿（按平时讲课节奏读即可，约 15 秒）</span>
              <el-button size="small" text :disabled="recording || submitting" @click="nextScript">
                <AppIcon name="refresh" :size="12" /> 换一段
              </el-button>
            </div>
            <p class="script-text">{{ activeSampleScript }}</p>
          </div>

          <div class="rec-stage" :class="{ live: recording }">
            <div class="rec-controls">
              <el-button
                v-if="!recording"
                type="primary"
                :disabled="submitting"
                @click="startRecording"
              >
                <AppIcon name="mic" :size="14" />
                {{ recordedBlob ? '重新录制' : '开始录音' }}
              </el-button>
              <el-button
                v-else
                type="danger"
                @click="stopRecording"
              >
                <AppIcon name="pause" :size="14" /> 停止录音
              </el-button>
              <span class="rec-clock num" :class="{ ok: recordSeconds >= 8 && recordSeconds <= 30 }">
                <span v-if="recording" class="rec-dot" />
                {{ formatClock(recordSeconds) }}
              </span>
              <div v-if="recording" class="meter" aria-label="麦克风音量">
                <div class="meter-fill" :style="{ width: `${Math.max(6, micLevel)}%` }" />
              </div>
              <el-button
                v-if="!recording && recordedBlob"
                size="small"
                text
                :disabled="submitting"
                @click="clearRecording"
              >
                清除
              </el-button>
            </div>
            <p class="rec-hint">{{ recordHint }}</p>
          </div>

          <p v-if="micError" class="vc-err">
            <AppIcon name="circle-alert" :size="14" />
            <span>{{ micError }}</span>
          </p>
        </div>

        <!-- 模式 B：上传本地音频 -->
        <div v-else class="vc-panel">
          <div
            class="dropzone"
            :class="{ over: dragOver, picked: !!pickedFile && !uploadError, err: !!uploadError }"
            @dragover.prevent="dragOver = true"
            @dragleave.prevent="dragOver = false"
            @drop.prevent="onDrop"
          >
            <input
              ref="fileInput"
              type="file"
              class="hidden"
              :accept="ACCEPT_EXT"
              @change="onFileChange"
            />
            <button type="button" class="drop-btn" :disabled="submitting || loadingLocalFile" @click="chooseFile">
              <span class="drop-ico">
                <AppIcon :name="loadingLocalFile ? 'loader' : pickedFile ? 'music' : 'upload'" :size="20" :class="{ spin: loadingLocalFile }" />
              </span>
              <span class="drop-main">
                <span class="drop-title">
                  {{ loadingLocalFile ? '正在读取本地音频…' : pickedFile ? pickedFile.name : '点击选择或拖拽音频文件到此处' }}
                </span>
                <span class="drop-sub">
                  {{
                    pickedFile
                      ? `${formatBytes(pickedFile.size)}${activeDurationText ? ` · 时长 ${activeDurationText}` : ''}（点击可更换）`
                      : '支持 WAV / MP3 / M4A / WebM / OGG / FLAC / MP4（手机语音备忘录可直接上传，10～20 秒效果最佳）'
                  }}
                </span>
              </span>
            </button>
          </div>
          <p v-if="uploadError" class="vc-err">
            <AppIcon name="circle-alert" :size="14" />
            <span>{{ uploadError }}</span>
          </p>
        </div>

        <!-- 录音/上传音频回放试听 -->
        <div v-if="previewUrl && !recording" class="preview-bar">
          <span class="preview-lbl">
            样本回放<template v-if="activeDurationText">（{{ activeDurationText }}）</template>
          </span>
          <audio :src="previewUrl" controls class="preview-audio" />
        </div>

        <!-- 命名与默认选项 -->
        <div class="vc-meta">
          <div class="vc-field">
            <label for="vc-name-input">音色名称</label>
            <el-input
              id="vc-name-input"
              v-model="voiceName"
              size="small"
              maxlength="24"
              show-word-limit
              placeholder="例如：我的讲课声音、张老师"
              :disabled="submitting"
            />
          </div>
          <el-checkbox v-model="setAsDefault" size="small" :disabled="submitting">
            复刻完成后设为默认音色（新章节自动使用我的声音）
          </el-checkbox>
        </div>

        <p v-if="submitting" class="vc-busy">
          <AppIcon name="loader" :size="14" class="spin" />
          <span>正在转码音频并向阿里云百炼复刻专属音色，通常需要 5～15 秒，请稍候…</span>
        </p>

        <p v-if="submitError" class="vc-err">
          <AppIcon name="circle-alert" :size="14" />
          <span>{{ submitError }}</span>
        </p>

        <p class="vc-legal muted">
          提示：请仅录制或上传您本人或已获明确授权的音频样本；复刻后的音色保存在您自己的阿里云百炼空间中。
        </p>
      </template>
    </div>

    <template #footer>
      <div class="vc-footer">
        <template v-if="created">
          <el-button size="small" @click="resetState">再复刻一个</el-button>
          <el-button size="small" type="primary" @click="close">完成并使用</el-button>
        </template>
        <template v-else>
          <el-button size="small" :disabled="submitting" @click="close">取消</el-button>
          <el-button
            size="small"
            type="primary"
            :loading="submitting"
            :disabled="!canSubmit || Boolean(mode === 'upload' && uploadError)"
            @click="submitClone"
          >
            <AppIcon v-if="!submitting" name="sparkles" :size="13" />
            {{ submitting ? '正在复刻音色…' : '开始复刻' }}
          </el-button>
        </template>
      </div>
    </template>
  </el-dialog>
</template>

<style scoped>
.hidden {
  display: none;
}

.vc-body {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.vc-guard {
  display: flex;
  align-items: flex-start;
  gap: 10px;
  padding: 12px 14px;
  border-radius: var(--r-panel);
  border: 1px solid color-mix(in srgb, var(--warn) 34%, transparent);
  background: var(--warn-weak);
  color: var(--warn);
}

.vc-guard-txt {
  flex: 1;
  min-width: 0;
}

.vc-guard-txt b {
  display: block;
  font-size: var(--fs-sm);
  margin-bottom: 4px;
}

.vc-guard-txt p {
  margin: 0;
  font-size: var(--fs-xs);
  line-height: 1.6;
  color: var(--text-2);
}

.vc-mode-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px;
}

.vc-seg {
  display: inline-flex;
  padding: 2px;
  border: 1px solid var(--border);
  border-radius: var(--r-btn);
  background: var(--bg-app);
}

.vc-seg button {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 4px 12px;
  border: 0;
  border-radius: var(--r-chip);
  background: transparent;
  color: var(--text-2);
  font-size: var(--fs-sm);
  font-weight: 500;
  cursor: pointer;
  transition: background-color var(--dur-fast), color var(--dur-fast);
}

.vc-seg button.on {
  background: var(--bg-surface);
  color: var(--accent);
  font-weight: 600;
  box-shadow: var(--shadow-1);
}

.vc-tip-pill {
  font-size: var(--fs-xs);
}

.vc-panel {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.script-box {
  padding: 11px 14px;
  border: 1px solid var(--border);
  border-radius: var(--r-panel);
  background: var(--bg-app);
}

.script-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 6px;
}

.script-lbl {
  font-size: var(--fs-xs);
  font-weight: 600;
  color: var(--text-3);
}

.script-text {
  margin: 0;
  font-size: var(--fs-base);
  line-height: 1.75;
  color: var(--text-1);
}

.rec-stage {
  padding: 12px 14px;
  border: 1px solid var(--border);
  border-radius: var(--r-panel);
  background: var(--bg-elevated);
  transition: border-color var(--dur-fast), background-color var(--dur-fast);
}

.rec-stage.live {
  border-color: color-mix(in srgb, var(--danger) 42%, transparent);
  background: color-mix(in srgb, var(--danger-weak) 45%, var(--bg-surface));
}

.rec-controls {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}

.rec-controls :deep(.el-button > span) {
  display: inline-flex;
  align-items: center;
  gap: 5px;
}

.rec-clock {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: var(--fs-emph);
  font-weight: 700;
  color: var(--text-1);
  min-width: 56px;
}

.rec-clock.ok {
  color: var(--ok);
}

.rec-dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  background: var(--danger);
  animation: pulse 1s ease-in-out infinite;
}

@keyframes pulse {
  0%, 100% { opacity: 1; transform: scale(1); }
  50% { opacity: 0.35; transform: scale(0.85); }
}

.meter {
  flex: 1;
  min-width: 90px;
  height: 8px;
  border-radius: 99px;
  background: var(--bg-subtle);
  overflow: hidden;
}

.meter-fill {
  height: 100%;
  border-radius: 99px;
  background: linear-gradient(90deg, var(--accent), var(--ok-fill));
  transition: width 70ms linear;
}

.rec-hint {
  margin: 8px 0 0;
  font-size: var(--fs-xs);
  color: var(--text-3);
  line-height: 1.5;
}

.dropzone {
  border: 1.5px dashed var(--border-strong);
  border-radius: var(--r-panel);
  background: var(--bg-app);
  transition: border-color var(--dur-fast), background-color var(--dur-fast);
}

.dropzone.over,
.dropzone.picked {
  border-color: var(--accent);
  background: var(--accent-weak);
}

.dropzone.err {
  border-color: var(--danger);
  background: var(--danger-weak);
}

.drop-btn {
  display: flex;
  align-items: center;
  gap: 12px;
  width: 100%;
  padding: 16px 14px;
  border: 0;
  background: transparent;
  text-align: left;
  cursor: pointer;
}

.drop-ico {
  width: 40px;
  height: 40px;
  flex: 0 0 auto;
  display: grid;
  place-items: center;
  border-radius: var(--r-btn);
  background: var(--bg-surface);
  color: var(--accent);
  border: 1px solid var(--border);
}

.drop-main {
  display: flex;
  flex-direction: column;
  gap: 3px;
  min-width: 0;
}

.drop-title {
  font-size: var(--fs-sm);
  font-weight: 600;
  color: var(--text-1);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.drop-sub {
  font-size: var(--fs-xs);
  color: var(--text-3);
  line-height: 1.5;
}

.preview-bar {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 8px 12px;
  border: 1px solid var(--border);
  border-radius: var(--r-btn);
  background: var(--bg-elevated);
}

.preview-lbl {
  flex: 0 0 auto;
  font-size: var(--fs-xs);
  font-weight: 600;
  color: var(--text-2);
}

.preview-audio {
  flex: 1;
  min-width: 0;
  height: 32px;
}

.vc-meta {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding-top: 2px;
}

.vc-field {
  display: flex;
  align-items: center;
  gap: 10px;
}

.vc-field label {
  flex: 0 0 68px;
  font-size: var(--fs-sm);
  font-weight: 600;
  color: var(--text-2);
}

.vc-busy {
  margin: 0;
  padding: 9px 12px;
  display: flex;
  align-items: center;
  gap: 8px;
  border-radius: var(--r-btn);
  background: var(--accent-weak);
  color: var(--accent);
  font-size: var(--fs-xs);
  font-weight: 500;
}

.vc-err {
  margin: 0;
  padding: 8px 11px;
  display: flex;
  align-items: flex-start;
  gap: 7px;
  border-radius: var(--r-btn);
  background: var(--danger-weak);
  color: var(--danger);
  font-size: var(--fs-xs);
  line-height: 1.55;
}

.vc-err :deep(svg) {
  flex: 0 0 auto;
  margin-top: 2px;
}

.vc-legal {
  margin: 0;
  font-size: var(--fs-xs);
  line-height: 1.5;
}

.vc-done {
  display: flex;
  flex-direction: column;
  gap: 14px;
  padding: 14px 16px;
  border-radius: var(--r-panel);
  border: 1px solid color-mix(in srgb, var(--ok-fill) 36%, var(--border));
  background: color-mix(in srgb, var(--ok-weak, var(--accent-weak)) 45%, var(--bg-surface));
}

.vc-done-head {
  display: flex;
  align-items: flex-start;
  gap: 12px;
}

.vc-done-ico {
  width: 36px;
  height: 36px;
  flex: 0 0 auto;
  display: grid;
  place-items: center;
  border-radius: 50%;
  background: var(--ok-fill);
  color: #fff;
}

.vc-done-txt h4 {
  margin: 0 0 4px;
  font-size: var(--fs-emph);
  color: var(--text-1);
}

.vc-done-txt p {
  margin: 0;
  font-size: var(--fs-xs);
  line-height: 1.6;
}

.vc-done-preview {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}

.vc-footer {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
}

.vc-footer :deep(.el-button > span) {
  display: inline-flex;
  align-items: center;
  gap: 4px;
}

.num {
  font-variant-numeric: tabular-nums;
}

.spin {
  animation: spin 1s linear infinite;
}

@keyframes spin {
  to {
    transform: rotate(360deg);
  }
}
</style>
