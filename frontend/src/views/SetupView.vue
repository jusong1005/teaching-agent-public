<script setup lang="ts">
/** 初始设置：模型服务（讲稿生成、语音合成、讲稿风格）→ 开始使用。
 *  支持直接导入 PDF 与幻灯片图片，无需在引导阶段检测 Office / WPS / LibreOffice 驱动。 */
import { computed, onMounted, ref, watch } from 'vue'
import { onBeforeRouteLeave, useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'

import AddProviderDialog from '@/components/AddProviderDialog.vue'
import AppIcon from '@/components/AppIcon.vue'
import MetaLine from '@/components/MetaLine.vue'
import SectionCard from '@/components/SectionCard.vue'
import VoicePreviewButton from '@/components/VoicePreviewButton.vue'
import { markSetupSeen } from '@/lib/setup'
import { isMac } from '@/lib/desktop'
import { buildModelGroups, testSummary, visionModelWarning } from '@/config/providers'
import { SCRIPT_STYLE_OPTIONS, scriptStyleLabel } from '@/lib/scriptStyle'
import {
  EDGE_PROVIDER_ID,
  TTS_ENGINE_MODELS,
  TTS_ENGINE_NAMES,
  normalizeVoiceInput,
  ttsEngineOf,
  voiceDisplayName,
} from '@/lib/voices'
import { api, type ScriptStylePreset } from '@/api/client'
import { useLiveStore } from '@/stores/live'
import { useProviderStore } from '@/stores/providers'

const router = useRouter()
const live = useLiveStore()
const providerStore = useProviderStore()

const step = ref(1)
const addOpen = ref(false)

/* 向导第二步直接操作 provider store：设置页与向导共用同一套配置，
   老师在哪边填的 Key 都一样生效。 */
/** 默认选中文本任务用的服务商（已经配了 Key 的话老师一眼就能看到），没有再选第一家 */
const selectedId = ref(providerStore.textProvider?.id ?? providerStore.items[0]?.id ?? '')
const keyDraft = ref('')
const keyVisible = ref(false)
const tested = ref<null | { tone: 'ok' | 'warn' | 'bad'; text: string }>(null)

const steps = [
  {
    no: 1,
    title: '模型服务',
    desc: '配置模型、语音与讲稿风格',
    kicker: '模型与密钥 · 分工配置',
    intro: isMac
      ? '讲稿生成与语音合成支持分开指定服务商，也可以提前选定授课讲稿风格；API Key 经 macOS 钥匙串加密后仅保存在本机。'
      : '讲稿生成与语音合成支持分开指定服务商，也可以提前选定授课讲稿风格；API Key 经 Windows 系统账户加密后仅保存在本机。',
  },
  {
    no: 2,
    title: '开始使用',
    desc: '确认配置并进入课程工作台',
    kicker: '配置就绪 · 开始制作',
    intro: '模型与讲稿风格配置已汇总于下方，现在即可进入课程工作台导入 PPT、PDF 或幻灯片图片并制作微课。',
  },
]

const currentStep = computed(() => steps[step.value - 1] ?? steps[0])

const selected = computed(() => providerStore.items.find((p) => p.id === selectedId.value))
const testing = computed(() => providerStore.testing === selectedId.value)
/**
 * 能不能生成：看**文本任务实际用的服务商**有没有 Key。以前只看列表里选中的那一家——
 * 选中的恰好是没配 Key 的阿里云时，明明 DeepSeek 已经配好，点「下一步」还提示「尚未配置 API Key」。
 */
const keyReady = computed(
  () =>
    Boolean(providerStore.textProvider?.keySet) ||
    Boolean(selected.value?.keySet) ||
    keyDraft.value.trim().length >= 8,
)
const selectedMasked = computed(() => (selectedId.value ? providerStore.maskedKey(selectedId.value) : ''))

/** 选中这家的模型与推理：和设置页的服务商表单改的是同一份配置 */
const selectedPreset = computed(() => providerStore.presets.find((x) => x.id === selected.value?.presetId))
const selectedRemoteModels = computed(() => (selectedId.value ? providerStore.remoteModels[selectedId.value] ?? [] : []))
const loadingSelectedModels = computed(() => Boolean(selectedId.value && providerStore.loadingModels[selectedId.value]))
const textGroups = computed(() =>
  buildModelGroups('text', selectedRemoteModels.value, selectedPreset.value?.textModels, selected.value?.textModel),
)
const visionGroups = computed(() =>
  buildModelGroups('vision', selectedRemoteModels.value, selectedPreset.value?.visionModels, selected.value?.visionModel),
)
const selectedVisionWarn = computed(() => (selected.value ? visionModelWarning(selected.value.visionModel) : ''))
const ttsGroups = computed(() =>
  buildModelGroups('tts', selectedRemoteModels.value, selectedPreset.value?.ttsModels, selected.value?.ttsModel),
)
const selectedNativeTts = computed(() => (selected.value ? ttsEngineOf(selected.value.baseUrl) : ''))

watch(
  () => [selectedId.value, Boolean(selected.value?.keySet)] as const,
  ([id, ready]) => {
    if (id && ready && !providerStore.remoteModels[id]?.length && !providerStore.loadingModels[id]) {
      void providerStore.fetchModels(id)
    }
  },
  { immediate: true },
)

async function refreshSelectedModels() {
  if (!selectedId.value || !selected.value?.keySet) {
    ElMessage.warning('请先保存 API Key 再拉取可用模型')
    return
  }
  const res = await providerStore.fetchModels(selectedId.value, { force: true })
  if (res.ok) {
    if (res.count > 0) ElMessage.success(`已拉取该 Key 下 ${res.count} 个可用模型`)
    else ElMessage.info('接口返回空列表，可直接在下拉框中手动输入模型名')
  } else {
    ElMessage.error(res.error || '拉取模型列表失败')
  }
}

function setModel(field: 'textModel' | 'visionModel' | 'ttsModel', value: unknown) {
  if (!selected.value) return
  providerStore.updateProvider(selectedId.value, { [field]: String(value ?? '').trim() })
  tested.value = null // 换了模型，上一次的测试结果不算数（store 里同样标回未测试）
}

function setThinking(value: string | number | boolean) {
  if (!selected.value) return
  providerStore.updateProvider(selectedId.value, { thinking: value as 'auto' | 'on' | 'off' })
}

/** 接口地址：预设的服务商也能改（走代理、换地域、自建网关），和设置页改的是同一份配置 */
/** 占位文字放常量里：直接写在模板属性上，vue-tsc 在这个文件里会把后面的模板解析错位 */
const URL_HINT = 'https://…/v1'
const TTS_MODEL_HINT = '可选：兼容 /audio/speech 的模型（如 glm-tts、tts-1）'
const urlDraft = ref('')
watch(
  () => [selectedId.value, selected.value?.baseUrl],
  () => {
    urlDraft.value = selected.value?.baseUrl ?? ''
  },
  { immediate: true },
)
function setBaseUrl() {
  if (!selected.value) return
  const url = urlDraft.value.trim()
  if (!url) {
    urlDraft.value = selected.value.baseUrl
    ElMessage.warning('Base URL 不能为空')
    return
  }
  if (url === selected.value.baseUrl) return
  providerStore.updateProvider(selectedId.value, { baseUrl: url })
  tested.value = null // 换了地址，上一次的测试结果不算数
}

/** 删掉选中的这家：它的 Key 一起清掉（后端按列表覆盖） */
async function removeSelected() {
  const target = selected.value
  if (!target) return
  try {
    await ElMessageBox.confirm(`确认删除「${target.name}」？已保存的 API Key 将一并清除。`, '删除服务商', {
      confirmButtonText: '删除',
      cancelButtonText: '取消',
      type: 'warning',
    })
  } catch {
    return
  }
  providerStore.removeProvider(target.id)
  selectedId.value = providerStore.textProvider?.id ?? providerStore.items[0]?.id ?? ''
  keyDraft.value = ''
  tested.value = null
  ElMessage.success('已删除')
}

/** 选中哪家就是讲稿生成（文本任务）用哪家；读图那家还用不了的话，这家有视觉模型就一并交给它 */
watch(selectedId, (id) => {
  const p = providerStore.items.find((x) => x.id === id)
  if (!p) return
  if (providerStore.roles.text !== id) providerStore.setRole('text', id)
  if ((p.visionModel || '').trim() && !providerStore.hasVision) providerStore.setRole('vision', id)
})

/* 语音合成：阿里云百炼（千问 3.1）、DeepSeek、配置了语音模型的 OpenAI 兼容服务商，或内置免费的微软 edge-tts */
const ttsKeyDraft = ref('')
const ttsTested = ref<null | { tone: 'ok' | 'warn' | 'bad'; text: string }>(null)
const ttsId = computed({
  get: () => providerStore.roles.tts,
  set: (id: string) => {
    providerStore.setRole('tts', id)
    ttsTested.value = null
  },
})
const ttsRows = computed(() => [
  ...providerStore.ttsCandidates.map((p) => {
    const engine = ttsEngineOf(p.baseUrl, p.ttsModel)
    const modelName = engine === 'openai' ? (p.ttsModel || '').trim() : engine ? TTS_ENGINE_MODELS[engine] : ''
    return {
      id: p.id,
      name: p.name,
      engine: engine ? `${TTS_ENGINE_NAMES[engine]} · ${modelName}` : '',
      keySet: p.keySet,
      tail: providerStore.maskedKey(p.id).slice(-4),
      builtin: false,
    }
  }),
  {
    id: EDGE_PROVIDER_ID,
    name: TTS_ENGINE_NAMES.edge,
    engine: '无需 API Key，联网即可合成中文配音（不想单独配置语音 Key 时可直接使用）',
    keySet: true,
    tail: '',
    builtin: true,
  },
])
const hasPaidTtsProvider = computed(() => providerStore.ttsCandidates.length > 0)
const ttsNeedsKey = computed(() => {
  if (providerStore.ttsEngine === 'edge') return false
  const p = providerStore.ttsProvider
  return Boolean(p && providerStore.ttsEngine && !p.keySet && p.id !== selectedId.value)
})
const ttsMissing = computed(() => !providerStore.ttsReady)
const setupVoiceOptions = computed(() => providerStore.currentTtsVoices)

async function setSetupDefaultVoice(value: unknown) {
  const voiceId = normalizeVoiceInput(providerStore.ttsEngine, String(value || ''))
  if (!voiceId) return
  const ok = await providerStore.setDefaultVoice(voiceId)
  if (ok) ElMessage.success(`默认音色已设为「${voiceDisplayName(voiceId)}」`)
  else ElMessage.error('默认音色保存失败')
}

const stylePreset = ref<ScriptStylePreset>(providerStore.scriptStyle.preset)
const styleCustomDraft = ref(providerStore.scriptStyle.customPrompt)
const savingStyle = ref(false)
const currentStyleDesc = computed(
  () => SCRIPT_STYLE_OPTIONS.find((o) => o.value === stylePreset.value)?.desc ?? '',
)
const styleDirty = computed(
  () =>
    stylePreset.value !== providerStore.scriptStyle.preset ||
    styleCustomDraft.value.trim() !== providerStore.scriptStyle.customPrompt.trim(),
)

watch(
  () => providerStore.scriptStyle,
  (val) => {
    stylePreset.value = val.preset
    styleCustomDraft.value = val.customPrompt
  },
  { deep: true },
)

async function onStylePresetChange(val: string | number | boolean | undefined) {
  const preset = (val === 'concise' || val === 'conversational' ? val : 'natural') as ScriptStylePreset
  stylePreset.value = preset
  savingStyle.value = true
  const ok = await providerStore.setScriptStyle(preset, styleCustomDraft.value)
  savingStyle.value = false
  if (ok) ElMessage.success(`讲稿风格已设为「${scriptStyleLabel(preset)}」`)
  else ElMessage.error('讲稿风格保存失败')
}

async function saveScriptStyle() {
  savingStyle.value = true
  const ok = await providerStore.setScriptStyle(stylePreset.value, styleCustomDraft.value)
  savingStyle.value = false
  if (ok) ElMessage.success('讲稿风格已保存')
  else ElMessage.error('讲稿风格保存失败')
}

async function clearCustomStyle() {
  styleCustomDraft.value = ''
  if (providerStore.scriptStyle.customPrompt) {
    await saveScriptStyle()
  }
}

function addAliyun() {
  ttsId.value = providerStore.addProvider('dashscope')
}

async function saveTtsKey() {
  const p = providerStore.ttsProvider
  if (!p || !ttsKeyDraft.value.trim()) return
  ttsTested.value = null
  const problem = await providerStore.setKey(p.id, ttsKeyDraft.value)
  ttsKeyDraft.value = ''
  if (problem) {
    ttsTested.value = { tone: 'bad', text: problem }
    return
  }
  await providerStore.testProvider(p.id)
  const item = providerStore.items.find((x) => x.id === p.id)
  // 这张卡只管语音合成：测到了语音合成那一路就只看它，文本模型通不通不在这里说
  const speech = item?.testParts?.tts
  if (speech) {
    ttsTested.value = speech.ok
      ? { tone: 'ok', text: `语音合成正常 · 延迟 ${speech.ms} ms` }
      : { tone: 'bad', text: `语音合成不可用：${speech.reason}` }
  } else if (item?.status === 'ok') ttsTested.value = { tone: 'ok', text: `连接正常 · 延迟 ${item.latencyMs} ms` }
  else if (item?.status === 'unverified') ttsTested.value = { tone: 'warn', text: item.lastError ?? '连接未验证，请先启动本机服务' }
  else ttsTested.value = { tone: 'bad', text: item?.lastError ?? '测试未通过' }
}

/** 点「下一步」时输入框里还有没保存的 Key：先存上，别让老师以为填过了 */
async function saveDrafts(): Promise<boolean> {
  if (keyDraft.value.trim() && selected.value) {
    const problem = await providerStore.setKey(selectedId.value, keyDraft.value)
    if (problem) {
      ElMessage.error(problem)
      return false
    }
    keyDraft.value = ''
  }
  const tts = providerStore.ttsProvider
  if (ttsKeyDraft.value.trim() && tts) {
    const problem = await providerStore.setKey(tts.id, ttsKeyDraft.value)
    if (problem) {
      ElMessage.error(problem)
      return false
    }
    ttsKeyDraft.value = ''
  }
  if (styleDirty.value) {
    const ok = await providerStore.setScriptStyle(stylePreset.value, styleCustomDraft.value)
    if (!ok) {
      ElMessage.error('讲稿风格保存失败')
      return false
    }
  }
  return true
}

/** 模板里不要在 v-for 里直接摸 store：先在脚本里摊平 */
const providerRows = computed(() =>
  providerStore.items.map((p) => ({
    id: p.id,
    name: p.name,
    textModel: p.textModel,
    visionModel: p.visionModel,
    keySet: p.keySet,
    tail: providerStore.maskedKey(p.id).slice(-4),
  })),
)

/**
 * 保存 Key 并真测一次：Key 交给本机后端加密保存，后端用它发一次最小请求。
 * 只有真通了才说"连接成功"；后端不在时如实说"没有真连通"。
 */
async function testConnection() {
  if (!selected.value) return
  tested.value = null
  if (keyDraft.value.trim()) {
    const problem = await providerStore.setKey(selectedId.value, keyDraft.value)
    if (problem) {
      tested.value = { tone: 'bad', text: problem }
      return
    }
  }
  await providerStore.testProvider(selectedId.value)
  const item = providerStore.items.find((p) => p.id === selectedId.value)
  if (item?.status === 'ok') {
    const summary = testSummary(item)
    tested.value = {
      tone: 'ok',
      text: summary
        ? `${summary} · 延迟 ${item.latencyMs} ms`
        : `连接正常 · 延迟 ${item.latencyMs} ms · 文本模型 ${item.textModel} · 视觉模型 ${item.visionModel || '未配置'}`,
    }
  } else if (item?.status === 'unverified') {
    tested.value = {
      tone: 'warn',
      text: item.lastError ?? '连接未验证，请先启动本机服务',
    }
  } else {
    tested.value = { tone: 'bad', text: testSummary(item) ?? item?.lastError ?? '测试未通过' }
  }
  keyDraft.value = ''
}

function onProviderCreated(id: string) {
  selectedId.value = id
  tested.value = null
  ElMessage.success('已添加服务商')
}

/** 第 2 步的两种"没配好"，以前混成一句"没有读图模型"（其实只是没填 Key） */
const keyMissing = computed(() => !keyReady.value)
const visionMissing = computed(() => !providerStore.hasVision)
const missingParts = computed(() =>
  [keyMissing.value && '讲稿生成的 API Key', ttsMissing.value && '语音合成'].filter((x): x is string => Boolean(x)),
)

/**
 * 步骤的状态：走过并配好了是 ✓；走过但没配好（第 1 步跳过了 Key）是 !——
 * 以前一律打 ✓，老师会以为模型服务已经配好了。
 */
function stepState(no: number): 'done' | 'skipped' | null {
  if (step.value <= no) return null
  return no === 1 && missingParts.value.length ? 'skipped' : 'done'
}

async function next() {
  if (step.value === 1) {
    if (!(await saveDrafts())) return
    if (missingParts.value.length) {
      const cannot = [keyMissing.value && '讲稿', ttsMissing.value && '音频'].filter(Boolean).join('和')
      try {
        await ElMessageBox.confirm(
          `尚未配置${missingParts.value.join('和')}，无法生成${cannot}。是否跳过此步骤？`,
          '模型服务未配置完成',
          { confirmButtonText: '跳过', cancelButtonText: '返回填写', type: 'warning' },
        )
        step.value = 2
      } catch {
        /* 留下继续填 */
      }
      return
    }
    if (visionMissing.value) ElMessage.warning('未配置视觉模型，纯图或文字不足 60 字的页面无法生成')
  }
  step.value = Math.min(2, step.value + 1)
}

/** 跳过：只说「已跳过」。以前接着调 finish()，同时弹出「已跳过初始设置」和「初始设置已完成」 */
function skipToEnd() {
  ElMessage.info('已跳过初始设置，之后可以在设置里配置')
  finish(true)
}

let setupPersisted = false
function persistSetupDone() {
  markSetupSeen()
  if (setupPersisted) return
  setupPersisted = true
  void api.setSetupDone(true).catch(() => {
    setupPersisted = false
  })
}

function finish(skipped = false) {
  persistSetupDone()
  if (!skipped) ElMessage.success('初始设置已完成')
  router.push({ path: '/courses', query: { tab: 'overview' } })
}

// 离开初始设置页进入工作区时才记为完成/已跳过；直接关窗口不会误记，下次打开仍会继续引导
onBeforeRouteLeave(() => {
  persistSetupDone()
})

onMounted(() => {
  // 引擎探测靠后端：进向导先连一次，这样第一步显示的是**真探测结果**
  if (live.status === 'idle') void live.connect()
})
</script>

<template>
  <div class="page">
    <!-- 左：步骤 -->
    <aside class="page-side steps">
      <div class="steps-head">
        <span class="steps-badge"><AppIcon name="rocket" :size="15" /></span>
        <div class="steps-head-txt">
          <b>初始设置</b>
          <span>2 步完成模型与风格配置</span>
        </div>
      </div>

      <div class="steps-list">
        <button
          v-for="s in steps"
          :key="s.no"
          class="step"
          :class="{ on: step === s.no, done: stepState(s.no) === 'done', skipped: stepState(s.no) === 'skipped' }"
          :title="stepState(s.no) === 'skipped' ? `已跳过：尚未配置${missingParts.join('和')}` : undefined"
          @click="step = s.no"
        >
          <span class="no">{{ stepState(s.no) === 'done' ? '✓' : stepState(s.no) === 'skipped' ? '!' : s.no }}</span>
          <span class="txt">
            <b>{{ s.title }}</b>
            <em class="step-desc">{{ s.desc }}</em>
          </span>
        </button>
      </div>

      <p class="steps-foot">所有配置随时可在「设置」中修改</p>
    </aside>

    <!-- 中：表单 -->
    <div class="page-body-wrap">
      <header class="page-head">
        <h1>{{ currentStep.title }}</h1>
        <MetaLine :parts="[`第 ${step} / 2 步`]" />
        <span class="spacer" />
        <!-- 老师随时能跳过：以前只有"下一步"，没填 Key 就走不掉 -->
        <el-button v-if="step < 2" text @click="skipToEnd">跳过初始设置</el-button>
        <el-button v-if="step < 2" type="primary" @click="next">下一步</el-button>
        <el-button v-else type="primary" @click="finish()">完成并进入课程</el-button>
      </header>

      <div class="page-body">
        <div class="setup-content stack">
          <div class="setup-intro">
            <span class="intro-kicker">{{ currentStep.kicker }}</span>
            <p class="intro-text">{{ currentStep.intro }}</p>
          </div>

          <!-- ① 模型与密钥 -->
          <template v-if="step === 1">
            <SectionCard title="讲稿生成">
              <div class="providers">
                <label
                  v-for="p in providerRows"
                  :key="p.id"
                  class="provider"
                  :class="{ on: selectedId === p.id }"
                >
                  <el-radio v-model="selectedId" :value="p.id" />
                  <span class="provider-txt">
                    <b>{{ p.name }}</b>
                    <em>
                      {{ p.textModel || '未选择文本模型' }}
                      <template v-if="p.visionModel"> · 视觉模型 {{ p.visionModel }}</template>
                      <template v-else> · 无视觉模型</template>
                    </em>
                  </span>
                  <span class="spacer" />
                  <span class="chip" :class="p.keySet ? 'chip--ok' : 'chip--outline'">
                    {{ p.keySet ? `已配置 · ${p.tail}` : '未配置' }}
                  </span>
                </label>
              </div>
              <div class="add-row">
                <el-button size="small" @click="addOpen = true">
                  <AppIcon name="plus" :size="13" /> 添加服务商
                </el-button>
              </div>
            </SectionCard>

            <SectionCard :title="selected?.name ?? '未选择服务商'">
              <template #actions>
                <el-button v-if="selected" size="small" text type="danger" @click="removeSelected">
                  <AppIcon name="trash" :size="13" /> 删除服务商
                </el-button>
              </template>
              <div class="form-rows">
                <div class="form-row">
                  <label>Base URL</label>
                  <div class="form-ctrl">
                    <el-input
                      v-model="urlDraft"
                      class="url-input"
                      :placeholder="URL_HINT"
                      :disabled="!selected"
                      @change="setBaseUrl"
                    />
                  </div>
                </div>
                <div class="form-row">
                  <label>文本模型</label>
                  <div class="form-ctrl">
                    <el-select
                      :model-value="selected?.textModel"
                      filterable
                      allow-create
                      default-first-option
                      placeholder="搜索、选择或输入模型名"
                      :disabled="!selected"
                      @change="setModel('textModel', $event)"
                    >
                      <el-option-group v-for="g in textGroups" :key="g.label" :label="g.label">
                        <el-option v-for="m in g.options" :key="m" :label="m" :value="m" />
                      </el-option-group>
                    </el-select>
                    <el-button
                      size="small"
                      :loading="loadingSelectedModels"
                      :disabled="!selected?.keySet"
                      @click="refreshSelectedModels"
                    >
                      <AppIcon v-if="!loadingSelectedModels" name="refresh" :size="13" />
                      {{ selectedRemoteModels.length ? `刷新模型（${selectedRemoteModels.length}）` : '拉取全部模型' }}
                    </el-button>
                  </div>
                </div>
                <div class="form-row">
                  <label>视觉模型</label>
                  <div class="form-ctrl">
                    <el-select
                      :model-value="selected?.visionModel"
                      filterable
                      allow-create
                      default-first-option
                      placeholder="搜索、选择或输入模型名"
                      :disabled="!selected"
                      @change="setModel('visionModel', $event)"
                    >
                      <el-option-group v-for="g in visionGroups" :key="g.label" :label="g.label">
                        <el-option v-for="m in g.options" :key="m" :label="m" :value="m" />
                      </el-option-group>
                    </el-select>
                    <p v-if="selectedVisionWarn" class="vision-warn">
                      <AppIcon name="triangle-alert" :size="13" />
                      <span>{{ selectedVisionWarn }}</span>
                    </p>
                  </div>
                </div>
                <div v-if="selected && !selectedNativeTts" class="form-row">
                  <label>语音模型</label>
                  <div class="form-ctrl">
                    <el-select
                      :model-value="selected?.ttsModel"
                      filterable
                      allow-create
                      clearable
                      default-first-option
                      :placeholder="TTS_MODEL_HINT"
                      @change="setModel('ttsModel', $event)"
                    >
                      <el-option-group v-for="g in ttsGroups" :key="g.label" :label="g.label">
                        <el-option v-for="m in g.options" :key="m" :label="m" :value="m" />
                      </el-option-group>
                    </el-select>
                  </div>
                </div>
                <div class="form-row">
                  <label>推理</label>
                  <div class="form-ctrl">
                    <el-radio-group
                      :model-value="selected?.thinking ?? 'auto'"
                      size="small"
                      :disabled="!selected"
                      @update:model-value="setThinking"
                    >
                      <el-radio-button value="off">关闭</el-radio-button>
                      <el-radio-button value="auto">服务端默认</el-radio-button>
                      <el-radio-button value="on">开启</el-radio-button>
                    </el-radio-group>
                  </div>
                </div>
                <div class="form-row">
                  <label>API Key</label>
                  <div class="key-row">
                    <el-input
                      v-model="keyDraft"
                      :type="keyVisible ? 'text' : 'password'"
                      :placeholder="selected?.keySet ? `已配置 ${selectedMasked}` : 'sk-…'"
                      class="key-input"
                    >
                      <template #prefix><AppIcon name="key" :size="14" /></template>
                    </el-input>
                    <span class="key-actions">
                      <el-button @click="keyVisible = !keyVisible">{{ keyVisible ? '隐藏' : '显示' }}</el-button>
                      <el-button type="primary" :loading="testing" :disabled="!selected" @click="testConnection">
                        保存并测试
                      </el-button>
                    </span>
                  </div>
                </div>
              </div>

              <div v-if="tested" class="test-result" :class="tested.tone">
                <AppIcon
                  :name="tested.tone === 'bad' ? 'circle-alert' : tested.tone === 'warn' ? 'info' : 'circle-check'"
                  :size="15"
                />
                <span>{{ tested.text }}</span>
              </div>

              <div v-if="keyMissing" class="warn-line">
                <AppIcon name="triangle-alert" :size="14" />
                <span>尚未配置 API Key，无法生成</span>
              </div>
              <div v-else-if="!providerStore.hasVision" class="warn-line">
                <AppIcon name="triangle-alert" :size="14" />
                <span>当前服务商未配置视觉模型，文字不足 60 字的页面无法生成</span>
              </div>
            </SectionCard>

            <SectionCard
              title="语音合成"
              :hint="providerStore.ttsReady && providerStore.ttsActiveSummary ? `当前生效：${providerStore.ttsActiveSummary}` : ''"
            >
              <div class="info-line">
                <AppIcon name="info" :size="15" />
                <span>
                  语音合成支持两种方式：使用<b>模型服务商 API</b>（阿里云百炼、DeepSeek、智谱、OpenAI、硅基流动及兼容
                  <code>/audio/speech</code> 的自定义网关），或直接选用下方免 Key 的<b>微软免费语音（edge-tts）</b>。自定义网关在上方填写「语音模型」后即可出现在下方列表中。
                </span>
              </div>

              <div class="providers">
                <label v-for="p in ttsRows" :key="p.id" class="provider" :class="{ on: ttsId === p.id }">
                  <el-radio v-model="ttsId" :value="p.id" />
                  <span class="provider-txt">
                    <b>{{ p.name }}</b>
                    <em>{{ p.engine }}</em>
                  </span>
                  <span class="spacer" />
                  <span v-if="ttsId === p.id && p.keySet" class="chip chip--ok">当前生效</span>
                  <span v-if="p.builtin" class="chip chip--accent">免费 · 免 Key</span>
                  <span v-else class="chip" :class="p.keySet ? 'chip--ok' : 'chip--outline'">
                    {{ p.keySet ? `已配置 · ${p.tail}` : '未配置' }}
                  </span>
                </label>
              </div>
              <div v-if="!hasPaidTtsProvider" class="add-row">
                <el-button size="small" @click="addAliyun">
                  <AppIcon name="plus" :size="13" /> 添加阿里云百炼（千问 3.1 高质量语音）
                </el-button>
              </div>

              <div v-if="setupVoiceOptions.length" class="form-row row-spaced">
                <label>默认音色</label>
                <div class="key-row">
                  <el-select
                    :model-value="providerStore.defaultVoice"
                    size="small"
                    class="voice-select"
                    :filterable="providerStore.ttsEngine === 'openai'"
                    :allow-create="providerStore.ttsEngine === 'openai'"
                    default-first-option
                    @change="setSetupDefaultVoice"
                  >
                    <el-option v-for="v in setupVoiceOptions" :key="v.id" :value="v.id" :label="v.name" />
                  </el-select>
                  <VoicePreviewButton :voice="providerStore.defaultVoice" />
                </div>
              </div>

              <div v-if="ttsNeedsKey" class="form-row">
                <label>API Key</label>
                <div class="key-row">
                  <el-input v-model="ttsKeyDraft" type="password" placeholder="sk-…" class="key-input">
                    <template #prefix><AppIcon name="key" :size="14" /></template>
                  </el-input>
                  <el-button type="primary" :loading="providerStore.testing === ttsId" @click="saveTtsKey">保存并测试</el-button>
                </div>
              </div>

              <div v-if="ttsTested" class="test-result" :class="ttsTested.tone">
                <AppIcon
                  :name="ttsTested.tone === 'bad' ? 'circle-alert' : ttsTested.tone === 'warn' ? 'info' : 'circle-check'"
                  :size="15"
                />
                <span>{{ ttsTested.text }}</span>
              </div>

              <div v-if="ttsMissing" class="warn-line">
                <AppIcon name="triangle-alert" :size="14" />
                <span>{{ providerStore.ttsProblem }}，无法生成音频</span>
              </div>
            </SectionCard>

            <SectionCard title="讲稿风格">
              <div class="form-rows">
                <div class="form-row">
                  <label>授课风格</label>
                  <div class="form-ctrl style-preset-ctrl">
                    <el-radio-group
                      :model-value="stylePreset"
                      size="small"
                      class="style-group"
                      @change="onStylePresetChange"
                    >
                      <el-radio-button v-for="opt in SCRIPT_STYLE_OPTIONS" :key="opt.value" :value="opt.value">
                        {{ opt.label }}
                      </el-radio-button>
                    </el-radio-group>
                    <span class="style-desc">{{ currentStyleDesc }}</span>
                  </div>
                </div>
                <div class="form-row">
                  <label>统一要求</label>
                  <div class="form-ctrl style-prompt-ctrl">
                    <el-input
                      v-model="styleCustomDraft"
                      type="textarea"
                      :rows="3"
                      maxlength="1500"
                      show-word-limit
                      resize="vertical"
                      placeholder="可选：写下个人讲课习惯（如「多用‘咱们’、少用书面连接词、先给直观例子再讲定义」），或粘贴一段满意的讲稿范例。留空则仅使用上方预设。"
                    />
                    <div class="style-actions">
                      <el-button
                        v-if="styleDirty"
                        type="primary"
                        size="small"
                        :loading="savingStyle"
                        @click="saveScriptStyle"
                      >
                        保存要求
                      </el-button>
                      <el-button v-if="styleCustomDraft" size="small" :disabled="savingStyle" @click="clearCustomStyle">
                        清空
                      </el-button>
                      <span class="style-hint">后续可随时在「设置 → 模型服务 → 讲稿风格」中调整</span>
                    </div>
                  </div>
                </div>
              </div>
            </SectionCard>
          </template>

          <!-- ② 开始使用（向导本身不跑流水线） -->
          <template v-else>
            <SectionCard title="开始使用">
              <div class="done-hero">
                <span class="done-badge" :class="keyMissing || ttsMissing ? 'warn' : 'ok'">
                  <AppIcon :name="keyMissing || ttsMissing ? 'info' : 'circle-check'" :size="22" />
                </span>
                <div class="done-txt">
                  <h4>{{ keyMissing || ttsMissing ? '基础配置已就绪，部分模型待补全' : '全部配置完成，随时开始制作微课' }}</h4>
                  <p v-if="keyMissing" class="skip-note">
                    模型服务还没配置（跳过了 API Key）：可以先导入课件、看页面，生成讲义前到「设置 → 模型服务」补上。
                  </p>
                  <p v-else-if="ttsMissing" class="skip-note">
                    语音合成还没配置：可以先生成讲义和讲稿，生成音频前到「设置 → 模型服务 → 模型分配」补上。
                  </p>
                  <p v-else class="skip-note">设置完成。导入 PPT、PDF 或幻灯片图片后即可生成讲义、讲稿、音频和视频。</p>

                  <div class="ready-pills">
                    <span class="chip" :class="keyMissing ? 'chip--warn' : 'chip--ok'">
                      讲稿生成 · {{ keyMissing ? '未配置 Key' : '已就绪' }}
                    </span>
                    <span class="chip" :class="ttsMissing ? 'chip--warn' : 'chip--ok'">
                      语音合成 · {{ ttsMissing ? '待配置' : providerStore.ttsEngine === 'edge' ? '免费 edge-tts' : '已就绪' }}
                    </span>
                    <span class="chip chip--ok">
                      讲稿风格 · {{ scriptStyleLabel(providerStore.scriptStyle.preset) }}
                    </span>
                  </div>
                </div>
              </div>

              <div class="trial-actions">
                <el-button type="primary" @click="router.push('/courses?focus=generate')">
                  前往生成
                </el-button>
                <el-button @click="step = 1">返回修改配置</el-button>
              </div>
            </SectionCard>
          </template>
        </div>
      </div>
    </div>

    <AddProviderDialog v-model:open="addOpen" @created="onProviderCreated" />
  </div>
</template>

<style scoped>
.steps {
  justify-content: flex-start;
}

.steps-head {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 14px 14px 12px;
  border-bottom: 1px solid var(--border);
}

.steps-badge {
  width: 32px;
  height: 32px;
  flex: 0 0 auto;
  display: grid;
  place-items: center;
  border-radius: var(--r-btn);
  border: 1px solid color-mix(in srgb, var(--accent) 22%, transparent);
  background: var(--accent-weak);
  color: var(--accent);
}

.steps-head-txt {
  display: flex;
  flex-direction: column;
  gap: 1px;
  min-width: 0;
}

.steps-head-txt b {
  font-size: var(--fs-md);
  color: var(--text-1);
}

.steps-head-txt span {
  font-size: var(--fs-xs);
  color: var(--text-3);
}

.steps-list {
  flex: 1;
  overflow: auto;
  padding: 10px 0;
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.step {
  display: flex;
  align-items: flex-start;
  gap: 10px;
  width: calc(100% - 16px);
  margin: 0 8px;
  padding: 10px 11px;
  border: 1px solid transparent;
  border-radius: var(--r-panel);
  background: transparent;
  text-align: left;
  cursor: pointer;
  transition: background-color var(--dur-fast), border-color var(--dur-fast), box-shadow var(--dur-fast);
}

.step:hover {
  background: var(--bg-subtle);
}

.step.on {
  background: var(--bg-surface);
  border-color: var(--border-strong);
  box-shadow: var(--shadow-1);
}

.step .no {
  width: 24px;
  height: 24px;
  flex: 0 0 auto;
  display: grid;
  place-items: center;
  border-radius: 50%;
  border: 1px solid var(--border);
  background: var(--bg-subtle);
  color: var(--text-2);
  font-size: var(--fs-xs);
  font-weight: 700;
}

.step.on .no {
  background: var(--accent-btn-bg);
  border-color: var(--accent-btn-border);
  color: var(--accent-btn-text);
}

.step.done .no {
  background: var(--ok-weak);
  border-color: color-mix(in srgb, var(--ok) 30%, transparent);
  color: var(--ok);
}

.step.skipped .no {
  background: var(--warn-weak);
  border-color: color-mix(in srgb, var(--warn) 30%, transparent);
  color: var(--warn);
}

.step .txt {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}

.step .txt b {
  font-size: var(--fs-md);
  color: var(--text-1);
}

.step-desc {
  font-style: normal;
  font-size: var(--fs-xs);
  color: var(--text-3);
  line-height: 1.4;
}

.steps-foot {
  margin: 0;
  padding: 10px 14px 14px;
  border-top: 1px solid var(--border);
  color: var(--text-3);
  font-size: var(--fs-xs);
  line-height: 1.5;
}

.setup-content {
  max-width: 760px;
  margin: 0 auto;
}

.setup-intro {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 14px 18px;
  border-radius: var(--r-card);
  border: 1px solid var(--border);
  border-left: 3px solid var(--accent-fill);
  background: var(--bg-surface);
  box-shadow: var(--shadow-1);
}

.intro-kicker {
  font-size: var(--fs-xs);
  font-weight: 700;
  letter-spacing: 0.04em;
  color: var(--accent);
}

.intro-text {
  margin: 0;
  color: var(--text-2);
  font-size: var(--fs-md);
  line-height: 1.65;
}

.providers {
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
}

.provider {
  display: flex;
  align-items: center;
  gap: 12px;
  padding: 13px 15px;
  border: 1px solid var(--border);
  border-radius: var(--r-panel);
  background: var(--bg-elevated);
  cursor: pointer;
  transition: border-color var(--dur-fast), background-color var(--dur-fast), box-shadow var(--dur-fast);
}

.provider:hover {
  border-color: var(--border-strong);
  background: var(--bg-surface);
  box-shadow: var(--shadow-1);
}

.provider-txt b {
  color: var(--text-1);
  font-size: var(--fs-md);
}

.provider.on {
  border-color: var(--accent-fill);
  background: var(--accent-weak);
  box-shadow: 0 0 0 2px var(--focus-ring);
}

.provider :deep(.el-radio) {
  --el-color-primary: var(--accent-fill);
  margin-right: 0;
  height: 20px;
}

.provider :deep(.el-radio__label) {
  display: none;
}

.provider-txt {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}

.provider-txt em {
  color: var(--text-3);
  font-size: var(--fs-sm);
  font-style: normal;
  line-height: 1.45;
  overflow-wrap: anywhere;
}

.provider.on .provider-txt em {
  color: var(--text-2);
}

.form-rows {
  display: flex;
  flex-direction: column;
}

.form-row {
  display: flex;
  align-items: flex-start;
  gap: 16px;
  padding: 10px 0;
  border-bottom: 1px solid var(--border);
}

.form-row:last-child {
  border-bottom: 0;
}

.row-spaced {
  margin-top: 8px;
}

.form-row > label {
  width: 76px;
  flex: 0 0 auto;
  padding-top: 6px;
  color: var(--text-2);
  font-size: var(--fs-md);
  font-weight: 500;
}

.form-ctrl {
  flex: 1;
  min-width: 0;
  display: flex;
  align-items: center;
}

.form-ctrl :deep(.el-select) {
  width: min(320px, 100%);
}

.form-ctrl .url-input {
  width: min(460px, 100%);
}

.form-ctrl .url-input :deep(.el-input__inner) {
  font-family: var(--font-mono, ui-monospace, monospace);
  font-size: var(--fs-sm);
}

.key-row {
  flex: 1;
  min-width: 0;
  display: flex;
  align-items: center;
  flex-wrap: nowrap;
  gap: 8px;
}

@media (max-width: 820px) {
  .key-row {
    flex-wrap: wrap;
  }
}

.key-input {
  flex: 1 1 180px;
  min-width: 150px;
}

.key-actions {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  flex: 0 0 auto;
  white-space: nowrap;
}

.key-actions :deep(.el-button) {
  margin-left: 0;
}

.voice-select {
  width: 196px;
}

.test-result {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-top: 12px;
  padding: 10px 14px;
  border-radius: var(--r-btn);
  font-size: var(--fs-sm);
  font-weight: 500;
  line-height: 1.55;
}

.test-result :deep(svg) {
  flex: 0 0 auto;
}

.test-result.ok {
  background: var(--ok-weak);
  border: 1px solid color-mix(in srgb, var(--ok) 28%, transparent);
  color: var(--ok);
}

.test-result.bad {
  background: var(--danger-weak);
  border: 1px solid color-mix(in srgb, var(--danger) 28%, transparent);
  color: var(--danger);
}

/* 「格式没问题、但没真连通」——既不是成功也不是失败，用琥珀色，别给绿灯 */
.test-result.warn {
  background: var(--warn-weak);
  border: 1px solid color-mix(in srgb, var(--warn) 28%, transparent);
  color: var(--warn);
}

.done-hero {
  display: flex;
  align-items: flex-start;
  gap: var(--sp-4);
  padding: 6px 4px;
}

.done-badge {
  width: 48px;
  height: 48px;
  flex: 0 0 auto;
  display: grid;
  place-items: center;
  border-radius: var(--r-card);
  border: 1px solid transparent;
}

.done-badge.ok {
  background: var(--ok-weak);
  border-color: color-mix(in srgb, var(--ok) 26%, transparent);
  color: var(--ok);
}

.done-badge.warn {
  background: var(--warn-weak);
  border-color: color-mix(in srgb, var(--warn) 26%, transparent);
  color: var(--warn);
}

.done-txt {
  flex: 1;
  min-width: 0;
}

.done-txt h4 {
  margin: 0 0 6px;
  font-size: var(--fs-lg);
  font-weight: 700;
  color: var(--text-1);
}

.skip-note {
  margin: 0 0 var(--sp-3);
  color: var(--text-2);
  font-size: var(--fs-md);
  line-height: 1.65;
}

.ready-pills {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.trial-actions {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
  margin-top: var(--sp-4);
  padding-top: var(--sp-4);
  border-top: 1px solid var(--border);
}

.add-row {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-top: 12px;
}

.add-row :deep(.el-button > span) {
  display: inline-flex;
  align-items: center;
  gap: 5px;
}

.info-line {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  margin-bottom: 12px;
  padding: 10px 13px;
  border-radius: var(--r-btn);
  background: var(--accent-weak);
  border: 1px solid color-mix(in srgb, var(--accent) 22%, transparent);
  border-left: 3px solid var(--accent-fill);
  color: var(--text-2);
  font-size: var(--fs-sm);
  line-height: 1.65;
}

.info-line :deep(svg) {
  flex: 0 0 auto;
  margin-top: 2px;
  color: var(--accent);
}

.info-line code {
  padding: 1px 5px;
  border-radius: 4px;
  background: var(--bg-surface);
  border: 1px solid var(--border);
  font-family: var(--font-mono);
  font-size: var(--fs-xs);
  color: var(--text-1);
}

.warn-line {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-top: 12px;
  padding: 10px 13px;
  border-radius: var(--r-btn);
  background: var(--warn-weak);
  border: 1px solid color-mix(in srgb, var(--warn) 28%, transparent);
  border-left: 3px solid var(--warn-fill);
  color: var(--warn);
  font-size: var(--fs-sm);
  line-height: 1.6;
}

.warn-line :deep(svg) {
  flex: 0 0 auto;
}

.kv {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 10px 0;
  border-bottom: 1px solid var(--border);
  font-size: var(--fs-md);
  color: var(--text-2);
}

.kv:last-child {
  border-bottom: 0;
}

.style-preset-ctrl,
.style-prompt-ctrl {
  flex-direction: column;
  align-items: flex-start;
  gap: 8px;
}

.style-group {
  display: inline-flex;
  flex-wrap: wrap;
  row-gap: 6px;
}

.style-desc,
.style-hint {
  color: var(--text-3);
  font-size: var(--fs-sm);
  line-height: 1.55;
}

.style-prompt-ctrl :deep(.el-textarea) {
  width: 100%;
}

.style-actions {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.style-actions :deep(.el-button + .el-button) {
  margin-left: 0;
}

.tip {
  margin: 12px 0 0;
  color: var(--text-3);
  font-size: var(--fs-sm);
  line-height: 1.7;
}

.tip code {
  padding: 2px 6px;
  border-radius: var(--r-xs);
  background: var(--bg-subtle);
  color: var(--text-1);
  font-family: var(--font-mono);
}

.vision-warn {
  flex: 1 0 100%;
  margin: 4px 0 0;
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
</style>
