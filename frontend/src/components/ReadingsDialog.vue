<script setup lang="ts">
/** 读音：合成音频前，把讲稿里容易读错的写法（英文缩写、数字带单位或符号）列出来，老师填读法、试听。
 *
 *  老师反馈音频乱读：中文音色念 `16:9`、`H.264`、`44.1kHz` 能不能念对只能靠听，程序只负责找出来。
 *  读法存在章目录的 `读音.json`，只改念的文字，字幕仍显示原文；读法变了的页要重新合成音频。
 *  多音字程序找不准，老师可以自己加一行（写法填那个词，读作填同音字）。 */
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'

import AppIcon from '@/components/AppIcon.vue'
import { ApiError, api, type ReadingItem } from '@/api/client'
import { createAudioPreviewPlayer } from '@/lib/audioPreview'
import { pageRanges } from '@/lib/format'

const props = defineProps<{ modelValue: boolean; courseId: string; voice?: string }>()
const emit = defineEmits<{ 'update:modelValue': [open: boolean]; saved: [stale: number[]] }>()

const open = computed({
  get: () => props.modelValue,
  set: (value: boolean) => emit('update:modelValue', value),
})

const rows = ref<ReadingItem[]>([])
const loading = ref(false)
const saving = ref(false)
const playing = ref(-1)
const readyRow = ref(-1)
const player = createAudioPreviewPlayer()
let playToken = 0

function message(error: unknown) {
  return error instanceof ApiError ? error.message : String(error)
}

watch(
  () => [props.modelValue, props.courseId] as const,
  async ([isOpen, id]) => {
    if (!isOpen || !id) return
    loading.value = true
    try {
      rows.value = (await api.readings(id)).items
    } catch (error) {
      rows.value = []
      ElMessage.error(`读取失败：${message(error)}`)
    } finally {
      loading.value = false
    }
  },
  { immediate: true },
)

watch(open, (isOpen) => {
  if (!isOpen) stop()
})

function addRow() {
  rows.value.push({ term: '', kind: '自定义', pages: [], count: 0, reading: '' })
}

function removeRow(index: number) {
  if (playing.value === index || readyRow.value === index) stop()
  rows.value.splice(index, 1)
}

function stop() {
  playToken += 1
  player.stop()
  playing.value = -1
  readyRow.value = -1
}

onBeforeUnmount(() => {
  stop()
})

async function listen(row: ReadingItem, i: number) {
  const text = (row.reading || row.term).trim()
  if (!text) return
  if (playing.value === i) {
    stop()
    return
  }
  player.prime()
  if (readyRow.value === i) {
    const myToken = playToken
    await player.playPrepared({
      onPlaying: () => {
        if (myToken === playToken) {
          readyRow.value = -1
          playing.value = i
        }
      },
      onEnded: () => {
        if (myToken === playToken) {
          playing.value = -1
          readyRow.value = -1
        }
      },
      onNeedsGesture: () => {
        if (myToken === playToken) ElMessage.info('试听音频已准备好，请再次点击播放')
      },
      onError: (msg) => {
        if (myToken === playToken) {
          stop()
          ElMessage.error(msg)
        }
      },
    })
    return
  }
  stop()
  const myToken = ++playToken
  playing.value = i
  try {
    const blob = await api.ttsPreview(text, props.voice)
    if (myToken !== playToken) return
    await player.playBlob(blob, {
      onPlaying: () => {
        if (myToken === playToken) playing.value = i
      },
      onEnded: () => {
        if (myToken === playToken) {
          playing.value = -1
          readyRow.value = -1
        }
      },
      onNeedsGesture: () => {
        if (myToken === playToken) {
          playing.value = -1
          readyRow.value = i
          ElMessage.info('试听音频已准备好，请再次点击播放')
        }
      },
      onError: (msg) => {
        if (myToken === playToken) {
          stop()
          ElMessage.error(msg)
        }
      },
    })
  } catch (error) {
    if (myToken !== playToken) return
    stop()
    ElMessage.error(message(error))
  }
}

async function save() {
  saving.value = true
  try {
    const items = rows.value
      .map((r) => ({ term: r.term.trim(), reading: r.reading.trim() }))
      .filter((r) => r.term && r.reading)
    const result = await api.saveReadings(props.courseId, items)
    rows.value = result.items
    const stale = result.staleAudio ?? []
    emit('saved', stale)
    open.value = false
    ElMessage.success(stale.length ? `已保存，第 ${pageRanges(stale)} 页的音频需重新合成` : '读音已保存')
  } catch (error) {
    ElMessage.error(`保存失败：${message(error)}`)
  } finally {
    saving.value = false
  }
}
</script>

<template>
  <el-dialog v-model="open" title="读音" width="min(680px, 92vw)" align-center append-to-body class="rd-dialog">
    <div class="rd-tip">
      <span class="rd-tip-badge"><AppIcon name="info" :size="14" /></span>
      <span>仅改朗读发音，字幕仍保留原文；修改读法后，对应页需重新合成音频。多音字可点下方「添加」指定同音字。</span>
    </div>

    <div class="rd-table">
      <div class="rd-head">
        <span>写法</span>
        <span>出现在</span>
        <span>读作</span>
        <span class="rd-head-op">试听</span>
      </div>
      <div v-loading="loading" class="rd-body">
        <div v-for="(r, i) in rows" :key="i" class="rd-row" :class="{ playing: playing === i }">
          <el-input v-if="r.kind === '自定义' && !r.count" v-model="r.term" size="small" placeholder="输入写法" maxlength="40" />
          <span v-else class="term mono" :title="r.kind ? `${r.term}（${r.kind}）` : r.term">{{ r.term }}</span>
          <span
            class="where num"
            :title="r.pages.length ? `第 ${pageRanges(r.pages)} 页${r.count > 1 ? ` · ${r.count} 次` : ''}` : undefined"
          >
            <template v-if="r.pages.length">第 {{ pageRanges(r.pages) }} 页<em v-if="r.count > 1"> · {{ r.count }} 次</em></template>
            <template v-else>—</template>
          </span>
          <el-input v-model="r.reading" size="small" placeholder="按原样读" maxlength="80" />
          <span class="ops">
            <button
              type="button"
              :class="{ playing: playing === i }"
              :title="playing === i ? '停止试听' : '试听读音'"
              :disabled="!(r.reading || r.term).trim()"
              @click="playing === i ? stop() : listen(r, i)"
            >
              <AppIcon :name="playing === i ? 'pause' : 'volume'" :size="14" />
            </button>
            <button
              v-if="r.kind === '自定义' || !r.count"
              type="button"
              class="rd-del-btn"
              title="删除该条自定义读音"
              aria-label="删除该条自定义读音"
              @click="removeRow(i)"
            >
              <AppIcon name="x" :size="13" />
            </button>
          </span>
        </div>
        <div v-if="!loading && !rows.length" class="rd-empty">
          <span class="rd-empty-ico"><AppIcon name="languages" :size="18" /></span>
          <b>没有需要确认的写法</b>
          <span>讲稿中的英文缩写、带单位数字与特殊符号会自动识别到此处</span>
        </div>
      </div>
    </div>

    <div class="rd-toolbar">
      <el-button size="small" plain type="primary" class="rd-add" @click="addRow">
        <AppIcon name="plus" :size="13" /> 添加
      </el-button>
      <span v-if="rows.length" class="rd-count num">共 {{ rows.length }} 项</span>
    </div>

    <template #footer>
      <el-button size="small" @click="open = false">取消</el-button>
      <el-button size="small" type="primary" :loading="saving" @click="save">保存</el-button>
    </template>
  </el-dialog>
</template>

<style scoped>
.rd-tip {
  display: flex;
  align-items: flex-start;
  gap: 10px;
  margin-bottom: 12px;
  padding: 10px 12px;
  border: 1px solid var(--border);
  border-radius: var(--r-btn);
  background: var(--bg-elevated);
  color: var(--text-1);
  font-size: var(--fs-xs);
  line-height: 1.6;
}

.rd-tip-badge {
  width: 22px;
  height: 22px;
  flex: 0 0 auto;
  display: grid;
  place-items: center;
  border-radius: var(--r-chip);
  background: var(--accent-weak);
  color: var(--accent);
}

.rd-table {
  border: 1px solid var(--border);
  border-radius: var(--r-panel);
  background: var(--bg-surface);
  box-shadow: var(--shadow-1);
  overflow: hidden;
}

.rd-head,
.rd-row {
  display: grid;
  grid-template-columns: minmax(110px, 1fr) 156px minmax(150px, 1.25fr) 38px;
  gap: 10px;
  align-items: center;
}

.rd-head {
  padding: 9px 14px;
  border-bottom: 1px solid var(--border);
  background: var(--bg-elevated);
  color: var(--text-2);
  font-size: var(--fs-xs);
  font-weight: 600;
  letter-spacing: 0.02em;
}

.rd-head-op {
  text-align: center;
}

.rd-body {
  min-height: 96px;
  max-height: min(46vh, 420px);
  overflow: auto;
}

.rd-row {
  padding: 8px 14px;
  border-bottom: 1px solid var(--border);
  transition: background-color var(--dur-fast);
}

.rd-row:last-child {
  border-bottom: 0;
}

.rd-row:hover {
  background: var(--bg-elevated);
}

.rd-row.playing {
  background: var(--accent-weak);
}

.term {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--text-1);
  font-weight: 600;
}

.rd-row.playing .term {
  color: var(--accent);
}

.where {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--text-2);
  font-size: var(--fs-xs);
}

.where em {
  font-style: normal;
  color: var(--text-2);
}

.ops {
  display: flex;
  justify-content: center;
  gap: 4px;
}

.ops button {
  width: 28px;
  height: 28px;
  display: grid;
  place-items: center;
  padding: 0;
  border: 1px solid var(--border);
  border-radius: var(--r-btn);
  background: var(--bg-elevated);
  color: var(--text-2);
  cursor: pointer;
  transition: border-color var(--dur-fast), background-color var(--dur-fast), color var(--dur-fast);
}

.ops button:hover:not(:disabled) {
  border-color: var(--accent);
  background: var(--accent-weak);
  color: var(--accent);
}

.ops button.playing {
  border-color: var(--accent-btn-border);
  background: var(--accent-btn-bg);
  color: var(--accent-btn-text);
}

.ops button.rd-del-btn:hover:not(:disabled) {
  border-color: var(--danger, #dc2626);
  background: var(--danger-weak);
  color: var(--danger, #dc2626);
}

.ops button:disabled {
  opacity: 0.4;
  cursor: default;
}

.rd-empty {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 6px;
  padding: 32px 16px;
  text-align: center;
}

.rd-empty-ico {
  width: 42px;
  height: 42px;
  display: grid;
  place-items: center;
  margin-bottom: 2px;
  border: 1px solid color-mix(in srgb, var(--accent) 26%, var(--border));
  border-radius: var(--r-panel);
  background: var(--accent-weak);
  color: var(--accent);
}

.rd-empty b {
  color: var(--text-1);
  font-size: var(--fs-md);
  font-weight: 600;
}

.rd-empty span:not(.rd-empty-ico) {
  color: var(--text-2);
  font-size: var(--fs-xs);
}

.rd-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin-top: 12px;
}

.rd-add :deep(span) {
  display: inline-flex;
  align-items: center;
  gap: 4px;
}

.rd-count {
  padding: 2px 9px;
  border: 1px solid var(--border);
  border-radius: var(--r-pill);
  background: var(--bg-elevated);
  color: var(--text-2);
  font-size: var(--fs-xs);
  font-weight: 600;
}
</style>
