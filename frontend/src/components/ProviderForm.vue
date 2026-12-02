<script setup lang="ts">
/** 单个服务商的配置表单：地址、Key、模型、测试连接、默认与启用。
 *  设置页与首次启动向导共用这一块，保证「填 Key」这件事只有一个实现。 */
import { computed, ref, watch } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'

import AppIcon from '@/components/AppIcon.vue'
import StatusDot from '@/components/StatusDot.vue'
import VoicePreviewButton from '@/components/VoicePreviewButton.vue'
import { buildModelGroups, testSummary, visionModelWarning, type ProviderConfig } from '@/config/providers'
import { TTS_ENGINE_MODELS, TTS_ENGINE_NAMES, normalizeVoiceInput, ttsEngineOf, voiceDisplayName } from '@/lib/voices'
import { isMac } from '@/lib/desktop'
import { useProviderStore } from '@/stores/providers'

const props = defineProps<{ id: string }>()
const store = useProviderStore()

const item = computed(() => store.items.find((p) => p.id === props.id))

/** 模板里用这个：它保证不是 undefined，省掉一堆 `?.` 与窄化问题 */
const p = computed<ProviderConfig>(
  () =>
    item.value ?? {
      id: props.id,
      presetId: '',
      name: '',
      baseUrl: '',
      keySet: false,
      textModel: '',
      visionModel: '',
      enabled: false,
      isDefault: false,
      status: 'untested',
      createdAt: '—',
    },
)
const preset = computed(() => store.presets.find((x) => x.id === item.value?.presetId))

const name = ref('')
const baseUrl = ref('')
const textModel = ref('')
const visionModel = ref('')
const ttsModel = ref('')
const enabled = ref(true)
const thinking = ref<'auto' | 'on' | 'off'>('auto')
const keyDraft = ref('')
const showKey = ref(false)
const savingKey = ref(false)

watch(
  item,
  (value) => {
    name.value = value?.name ?? ''
    baseUrl.value = value?.baseUrl ?? ''
    textModel.value = value?.textModel ?? ''
    visionModel.value = value?.visionModel ?? ''
    ttsModel.value = value?.ttsModel ?? ''
    enabled.value = value?.enabled ?? true
    thinking.value = value?.thinking ?? 'auto'
    keyDraft.value = ''
    showKey.value = false
  },
  { immediate: true },
)

const remoteModels = computed(() => store.remoteModels[props.id] ?? [])
const loadingModels = computed(() => Boolean(store.loadingModels[props.id]))

const textGroups = computed(() =>
  buildModelGroups('text', remoteModels.value, preset.value?.textModels, textModel.value),
)

const visionGroups = computed(() =>
  buildModelGroups('vision', remoteModels.value, preset.value?.visionModels, visionModel.value),
)
const visionWarn = computed(() => visionModelWarning(visionModel.value))

const ttsGroups = computed(() =>
  buildModelGroups('tts', remoteModels.value, preset.value?.ttsModels, ttsModel.value),
)

const hasKey = computed(() => Boolean(item.value?.keySet))
const masked = computed(() => store.maskedKey(props.id))
const testing = computed(() => store.testing === props.id)

watch(
  () => [props.id, hasKey.value] as const,
  ([id, ready]) => {
    if (ready && !store.remoteModels[id]?.length && !store.loadingModels[id]) {
      void store.fetchModels(id)
    }
  },
  { immediate: true },
)

async function refreshModels() {
  if (!hasKey.value) {
    ElMessage.warning('请先保存 API Key 再拉取可用模型')
    return
  }
  const res = await store.fetchModels(props.id, { force: true })
  if (res.ok) {
    if (res.count > 0) ElMessage.success(`已拉取该 Key 下 ${res.count} 个可用模型`)
    else ElMessage.info('接口返回空列表，可直接在下拉框中手动输入模型名')
  } else {
    ElMessage.error(res.error || '拉取模型列表失败')
  }
}

const nativeTtsEngine = computed(() => ttsEngineOf(baseUrl.value || p.value.baseUrl))
const itemTtsEngine = computed(() => ttsEngineOf(baseUrl.value || p.value.baseUrl, ttsModel.value))
const itemTtsModel = computed(() => {
  if (!itemTtsEngine.value) return ''
  if (itemTtsEngine.value === 'openai') return ttsModel.value.trim() || TTS_ENGINE_MODELS.openai
  return TTS_ENGINE_MODELS[itemTtsEngine.value]
})
const itemTtsVoices = computed(() =>
  itemTtsEngine.value
    ? store.voicesForProvider({ ...p.value, baseUrl: baseUrl.value || p.value.baseUrl, ttsModel: ttsModel.value }, itemTtsEngine.value)
    : [],
)
const itemDefaultVoice = computed(() =>
  store.defaultVoiceFor(itemTtsEngine.value, {
    baseUrl: baseUrl.value || p.value.baseUrl,
    ttsModel: ttsModel.value,
  }),
)
const isCurrentTts = computed(() => store.roles.tts === props.id)

async function setDefaultVoice(value: unknown) {
  const voiceId = normalizeVoiceInput(itemTtsEngine.value, String(value || ''))
  if (!voiceId) return
  const ok = await store.setDefaultVoice(voiceId, itemTtsEngine.value)
  if (ok) ElMessage.success(`默认音色已设为「${voiceDisplayName(voiceId)}」`)
  else ElMessage.error('默认音色保存失败')
}
const activeTtsSummary = computed(() => store.ttsActiveSummary)

function useAsTts() {
  store.setRole('tts', props.id)
  ElMessage.success(`已将「${p.value.name}」设为当前语音合成服务商`)
}

const statusText = computed(() => {
  const s = item.value?.status
  if (s === 'ok') return okText()
  if (s === 'unverified') return item.value?.lastError ?? '仅检查必填项，未实际连接'
  if (s === 'failed') return testSummary(item.value) ?? item.value?.lastError ?? '连接失败'
  return '未测试'
})

const statusKind = computed<'done' | 'failed' | 'pending'>(() => {
  const s = item.value?.status
  return s === 'ok' ? 'done' : s === 'failed' ? 'failed' : 'pending'
})

function commit() {
  store.updateProvider(props.id, {
    name: name.value,
    baseUrl: baseUrl.value,
    textModel: textModel.value,
    visionModel: visionModel.value,
    ttsModel: ttsModel.value.trim(),
  })
}

function toggleEnabled(value: string | number | boolean) {
  enabled.value = Boolean(value)
  store.updateProvider(props.id, { enabled: enabled.value })
}

function setThinking(value: string | number | boolean) {
  thinking.value = value as 'auto' | 'on' | 'off'
  store.updateProvider(props.id, { thinking: thinking.value })
}

async function saveKey() {
  if (!keyDraft.value.trim()) {
    ElMessage.warning('请输入 API Key')
    return
  }
  savingKey.value = true
  const problem = await store.setKey(props.id, keyDraft.value)
  savingKey.value = false
  if (problem) {
    ElMessage.error(problem)
    return
  }
  keyDraft.value = ''
  showKey.value = false
  ElMessage.success('密钥已保存')
}

/** 清除密钥要先确认：清掉就得重新去服务商后台复制一遍 Key，以前点一下就没了 */
async function clearKey() {
  try {
    await ElMessageBox.confirm(`确认清除「${item.value?.name}」的 API Key？清除后需要重新填写才能生成。`, '清除密钥', {
      confirmButtonText: '清除',
      cancelButtonText: '取消',
      type: 'warning',
      confirmButtonClass: 'el-button--danger',
    })
  } catch {
    return
  }
  const problem = await store.clearKey(props.id)
  problem ? ElMessage.error(problem) : ElMessage.info('已清除密钥')
}

async function test() {
  await store.testProvider(props.id)
  const status = item.value?.status
  if (status === 'ok') ElMessage.success(okText())
  else if (status === 'unverified') ElMessage.warning(item.value?.lastError ?? '未实际连接')
  else ElMessage.error(testSummary(item.value) ?? item.value?.lastError ?? '连接失败')
}

/** 两路都测了就分开写（「语音合成正常 · 文本模型不可用：…」），只测了文本模型的照旧 */
function okText(): string {
  const summary = testSummary(item.value)
  return summary ? `${summary} · ${item.value?.latencyMs} ms` : `连接正常 · ${item.value?.latencyMs} ms`
}

async function remove() {
  // 点「取消」或关闭时 confirm 会 reject：以前没接住，每次取消都留下一条未处理的错误
  try {
    await ElMessageBox.confirm(`确认删除「${item.value?.name}」？已保存的 API Key 将一并清除。`, '删除服务商', {
      confirmButtonText: '删除',
      cancelButtonText: '取消',
      type: 'warning',
    })
  } catch {
    return
  }
  store.removeProvider(props.id)
  ElMessage.success('已删除')
}
</script>

<template>
  <div v-if="item" class="pf">
    <div class="pf-card card">
      <div class="form-row">
        <label>服务商</label>
        <div class="ctrl">
          <el-input v-model="name" class="text-input" @change="commit" />
        </div>
      </div>

      <div class="form-row">
        <label>Base URL</label>
        <div class="ctrl">
          <el-input v-model="baseUrl" class="text-input mono-input" placeholder="https://…/v1" @change="commit" />
        </div>
      </div>

      <div class="form-row">
        <label>API Key</label>
        <div class="ctrl key-ctrl">
          <el-input
            v-model="keyDraft"
            class="key-input"
            :type="showKey ? 'text' : 'password'"
            :placeholder="hasKey ? masked : 'sk-…'"
          >
            <template #prefix><AppIcon name="key" :size="14" /></template>
          </el-input>
          <span class="key-actions">
            <el-button @click="showKey = !showKey">{{ showKey ? '隐藏' : '显示' }}</el-button>
            <el-button type="primary" :loading="savingKey" @click="saveKey">保存</el-button>
            <el-button v-if="hasKey" @click="clearKey">清除</el-button>
          </span>
        </div>
      </div>

      <div class="form-row">
        <label>文本模型</label>
        <div class="ctrl">
          <el-select v-model="textModel" filterable allow-create default-first-option placeholder="搜索、选择或输入模型名" @change="commit">
            <el-option-group v-for="g in textGroups" :key="g.label" :label="g.label">
              <el-option v-for="m in g.options" :key="m" :label="m" :value="m" />
            </el-option-group>
          </el-select>
          <el-button size="small" :loading="loadingModels" :disabled="!hasKey" @click="refreshModels">
            <AppIcon v-if="!loadingModels" name="refresh" :size="13" />
            {{ remoteModels.length ? `刷新模型（${remoteModels.length}）` : '拉取全部模型' }}
          </el-button>
        </div>
      </div>

      <div class="form-row">
        <label>视觉模型</label>
        <div class="ctrl">
          <el-select v-model="visionModel" filterable allow-create default-first-option placeholder="搜索、选择或输入模型名" @change="commit">
            <el-option-group v-for="g in visionGroups" :key="g.label" :label="g.label">
              <el-option v-for="m in g.options" :key="m" :label="m" :value="m" />
            </el-option-group>
          </el-select>
          <span v-if="remoteModels.length" class="muted">支持输入关键词搜索该 Key 全部模型</span>
          <p v-if="visionWarn" class="vision-warn">
            <AppIcon name="triangle-alert" :size="13" />
            <span>{{ visionWarn }}</span>
          </p>
        </div>
      </div>

      <div v-if="!nativeTtsEngine" class="form-row">
        <label>语音模型</label>
        <div class="ctrl">
          <el-select
            v-model="ttsModel"
            filterable
            allow-create
            clearable
            default-first-option
            placeholder="可选：填写兼容 /audio/speech 的模型（如 glm-tts、tts-1）"
            @change="commit"
          >
            <el-option-group v-for="g in ttsGroups" :key="g.label" :label="g.label">
              <el-option v-for="m in g.options" :key="m" :label="m" :value="m" />
            </el-option-group>
          </el-select>
          <span class="muted">留空表示此服务商仅用于文本/视觉；填写后可用于语音合成</span>
        </div>
      </div>

      <div class="form-row">
        <label>推理</label>
        <div class="ctrl">
          <el-radio-group :model-value="thinking" size="small" @update:model-value="setThinking">
            <el-radio-button value="off">关闭</el-radio-button>
            <el-radio-button value="auto">服务端默认</el-radio-button>
            <el-radio-button value="on">开启</el-radio-button>
          </el-radio-group>
        </div>
      </div>

      <div class="form-row">
        <label>连接</label>
        <div class="ctrl conn-ctrl">
          <span class="conn-pill" :class="`conn-${statusKind}`">
            <StatusDot :status="statusKind" />
            <span>{{ statusText }}</span>
          </span>
          <span v-if="p.testedAt" class="muted num">上次测试 {{ p.testedAt }}</span>
          <el-button size="small" :loading="testing" @click="test">测试连接</el-button>
        </div>
      </div>

      <div v-if="itemTtsEngine" class="form-row">
        <label>语音合成</label>
        <div class="ctrl tts-ctrl">
          <template v-if="isCurrentTts && hasKey">
            <span class="chip chip--ok">
              当前生效 · {{ TTS_ENGINE_NAMES[itemTtsEngine] }}
            </span>
            <code class="tts-model-id" title="当前服务商对应的语音合成模型">{{ itemTtsModel }}</code>
          </template>
          <template v-else-if="isCurrentTts && !hasKey">
            <span class="chip chip--warn">
              已选为语音合成（待填 API Key）
            </span>
            <code class="tts-model-id" title="当前服务商对应的语音合成模型">{{ itemTtsModel }}</code>
          </template>
          <template v-else>
            <span class="muted">支持 {{ TTS_ENGINE_NAMES[itemTtsEngine] }}</span>
            <code class="tts-model-id" title="该服务商对应的语音合成模型">{{ itemTtsModel }}</code>
            <span v-if="activeTtsSummary" class="muted">（当前生效：{{ activeTtsSummary }}）</span>
            <el-button size="small" :disabled="!enabled" @click="useAsTts">设为语音合成</el-button>
          </template>
        </div>
      </div>

      <div v-if="isCurrentTts && hasKey && itemTtsVoices.length" class="form-row">
        <label>默认音色</label>
        <div class="ctrl tts-ctrl">
          <el-select
            :model-value="itemDefaultVoice"
            size="small"
            class="voice-select"
            :filterable="itemTtsEngine === 'openai'"
            :allow-create="itemTtsEngine === 'openai'"
            default-first-option
            @change="setDefaultVoice"
          >
            <el-option v-for="v in itemTtsVoices" :key="v.id" :value="v.id" :label="v.name" />
          </el-select>
          <VoicePreviewButton :voice="itemDefaultVoice" />
          <span class="muted">
            {{ itemTtsEngine === 'openai' ? '可从预设挑选，或直接输入该服务商支持的音色名' : '新建或未单独指定音色的章节默认使用此音色' }}
          </span>
        </div>
      </div>

      <div class="form-row">
        <label>启用</label>
        <div class="ctrl">
          <el-switch :model-value="enabled" size="small" @update:model-value="toggleEnabled" />
          <span class="muted">{{ enabled ? '可用于模型分配与生成任务' : '已停用，不参与角色分配' }}</span>
        </div>
      </div>
    </div>

    <div class="pf-foot">
      <el-button class="danger" @click="remove">
        <AppIcon name="trash" :size="13" /> 删除服务商
      </el-button>
      <span class="spacer" />
      <span class="secure">
        <AppIcon name="shield" :size="13" />
        <span>{{ isMac ? 'API Key 经 macOS 钥匙串加密后保存在本机，界面仅显示尾号' : 'API Key 经 Windows 账户加密后保存在本机，界面仅显示尾号' }}</span>
      </span>
    </div>
  </div>
</template>

<style scoped>
.pf {
  display: flex;
  flex-direction: column;
  gap: var(--sp-3);
}

.pf-card {
  padding: 6px var(--sp-5);
  border-radius: var(--r-card);
  background: var(--bg-surface);
  border: 1px solid var(--border);
  box-shadow: var(--shadow-1);
}

.form-row {
  display: flex;
  align-items: flex-start;
  gap: var(--sp-4);
  padding: 13px 0;
  border-bottom: 1px solid var(--border);
}

.form-row:last-child {
  border-bottom: 0;
}

.form-row > label {
  width: 80px;
  flex: 0 0 auto;
  padding-top: 6px;
  color: var(--text-2);
  font-size: var(--fs-md);
  font-weight: 500;
}

.ctrl {
  flex: 1;
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
  flex-wrap: wrap;
}

.ctrl.key-ctrl {
  flex-wrap: wrap;
}

@media (max-width: 1120px) {
  .form-row {
    flex-direction: column;
    gap: 6px;
  }

  .form-row > label {
    width: auto;
    padding-top: 0;
  }

  .ctrl {
    width: 100%;
  }
}

.ctrl :deep(.el-input.text-input) {
  width: 100%;
  max-width: 440px;
}

.ctrl :deep(.el-input.mono-input .el-input__inner) {
  font-family: var(--font-mono);
  font-size: var(--fs-sm);
}

.ctrl :deep(.el-input.key-input) {
  flex: 1 1 160px;
  min-width: 140px;
  max-width: 340px;
  width: auto;
}

.key-actions {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  flex: 0 0 auto;
  white-space: nowrap;
}

.key-actions :deep(.el-button) {
  margin-left: 0;
  padding-left: 11px;
  padding-right: 11px;
}

.ctrl :deep(.el-select) {
  width: min(280px, 100%);
}

.conn-pill {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  padding: 4px 10px;
  border-radius: var(--r-chip);
  border: 1px solid var(--border);
  font-size: var(--fs-sm);
  font-weight: 600;
  background: var(--bg-elevated);
  color: var(--text-2);
}

.conn-pill.conn-done {
  background: var(--ok-weak);
  border-color: color-mix(in srgb, var(--ok) 28%, transparent);
  color: var(--ok);
}

.conn-pill.conn-failed {
  background: var(--danger-weak);
  border-color: color-mix(in srgb, var(--danger) 28%, transparent);
  color: var(--danger);
}

.tts-preview {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.tts-model-id {
  display: inline-flex;
  align-items: center;
  padding: 3px 9px;
  border-radius: var(--r-chip);
  border: 1px solid var(--border);
  background: var(--bg-elevated);
  color: var(--text-2);
  font-family: var(--font-mono);
  font-size: var(--fs-xs);
  line-height: 1.4;
}

.ctrl :deep(.el-select.voice-select) {
  width: 196px;
}

.muted {
  color: var(--text-3);
  font-size: var(--fs-sm);
}

.vision-warn {
  flex: 1 0 100%;
  margin: 2px 0 0;
  display: inline-flex;
  align-items: flex-start;
  gap: 6px;
  padding: 6px 10px;
  border-radius: var(--r-btn);
  border: 1px solid color-mix(in srgb, var(--warn) 35%, transparent);
  background: var(--warn-weak);
  color: var(--warn);
  font-size: var(--fs-xs);
  line-height: 1.5;
}

.vision-warn :deep(svg) {
  flex: 0 0 auto;
  margin-top: 2px;
}

.pf-foot {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
  padding-top: 4px;
}

.pf-foot .danger {
  --el-button-text-color: var(--danger);
  --el-button-border-color: color-mix(in srgb, var(--danger) 35%, transparent);
  --el-button-hover-bg-color: var(--danger-weak);
  --el-button-hover-border-color: var(--danger);
  --el-button-hover-text-color: var(--danger);
}

.pf-foot :deep(.el-button > span) {
  display: inline-flex;
  align-items: center;
  gap: 5px;
}

.secure {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  padding: 6px 11px;
  border-radius: var(--r-chip);
  border: 1px solid var(--border);
  background: var(--bg-elevated);
  color: var(--text-2);
  font-size: var(--fs-xs);
  box-shadow: var(--shadow-1);
}

.secure :deep(svg) {
  color: var(--ok);
  flex: 0 0 auto;
}
</style>
