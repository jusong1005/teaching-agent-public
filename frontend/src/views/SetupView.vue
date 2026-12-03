<script setup lang="ts">
/** 初始设置：模型服务（文本与视觉、语音合成、讲稿风格）→ 开始使用。
 *  「文本与视觉」与「语音合成」完全独立配置，选哪家即生效，支持同服务商密钥自动复用。 */
import { computed, onMounted, ref, watch } from 'vue'
import { onBeforeRouteLeave, useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'

import AppIcon from '@/components/AppIcon.vue'
import MetaLine from '@/components/MetaLine.vue'
import SectionCard from '@/components/SectionCard.vue'
import TextVisionPanel from '@/components/TextVisionPanel.vue'
import TtsConfigPanel from '@/components/TtsConfigPanel.vue'
import { markSetupSeen } from '@/lib/setup'
import { isMac } from '@/lib/desktop'
import { SCRIPT_STYLE_OPTIONS, scriptStyleLabel } from '@/lib/scriptStyle'
import { api, type ScriptStylePreset } from '@/api/client'
import { useLiveStore } from '@/stores/live'
import { useProviderStore } from '@/stores/providers'

const router = useRouter()
const live = useLiveStore()
const providerStore = useProviderStore()

const step = ref(1)
const textPanelRef = ref<InstanceType<typeof TextVisionPanel> | null>(null)
const ttsPanelRef = ref<InstanceType<typeof TtsConfigPanel> | null>(null)

const steps = [
  {
    no: 1,
    title: '模型服务',
    desc: '独立配置文本视觉、语音与风格',
    kicker: '模型与密钥 · 分模块配置',
    intro: isMac
      ? '「文本与视觉」与「语音合成」分开配置、互不干扰；选定同一家服务商时自动复用密钥。API Key 经 macOS 钥匙串加密后仅保存在本机。'
      : '「文本与视觉」与「语音合成」分开配置、互不干扰；选定同一家服务商时自动复用密钥。API Key 经 Windows 系统账户加密后仅保存在本机。',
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

const keyReady = computed(
  () => Boolean(providerStore.textProvider?.keySet) || Boolean(textPanelRef.value?.hasDraftKey()),
)
const ttsMissing = computed(() => !providerStore.ttsReady)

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

/** 点「下一步」时把两个模块里尚未点击保存的输入框 Key 以及讲稿风格先存上 */
async function saveDrafts(): Promise<boolean> {
  if (textPanelRef.value && !(await textPanelRef.value.saveDraft())) return false
  if (ttsPanelRef.value && !(await ttsPanelRef.value.saveDraft())) return false
  if (styleDirty.value) {
    const ok = await providerStore.setScriptStyle(stylePreset.value, styleCustomDraft.value)
    if (!ok) {
      ElMessage.error('讲稿风格保存失败')
      return false
    }
  }
  return true
}

const keyMissing = computed(() => !keyReady.value)
const visionMissing = computed(() => !providerStore.hasVision)
const missingParts = computed(() =>
  [keyMissing.value && '文本与视觉的 API Key', ttsMissing.value && '语音合成'].filter((x): x is string => Boolean(x)),
)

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
    if (visionMissing.value) ElMessage.warning('未配置视觉模型，含图或公式的 PPT 页面将无法读图解析')
  }
  step.value = Math.min(2, step.value + 1)
}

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

      <p class="steps-foot">所有配置随时可在「设置 → 模型服务」中修改</p>
    </aside>

    <!-- 中：表单 -->
    <div class="page-body-wrap">
      <header class="page-head">
        <h1>{{ currentStep.title }}</h1>
        <MetaLine :parts="[`第 ${step} / 2 步`]" />
        <span class="spacer" />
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

          <!-- ① 模型与密钥（文本视觉、语音合成彻底分离） -->
          <template v-if="step === 1">
            <TextVisionPanel ref="textPanelRef" title="1. 文本与视觉模型" />

            <TtsConfigPanel ref="ttsPanelRef" title="2. 语音合成模型" />

            <SectionCard title="3. 讲稿风格">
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

          <!-- ② 开始使用 -->
          <template v-else>
            <SectionCard title="开始使用">
              <div class="done-hero">
                <span class="done-badge" :class="keyMissing || ttsMissing ? 'warn' : 'ok'">
                  <AppIcon :name="keyMissing || ttsMissing ? 'info' : 'circle-check'" :size="22" />
                </span>
                <div class="done-txt">
                  <h4>{{ keyMissing || ttsMissing ? '基础配置已就绪，部分模型待补全' : '全部配置完成，随时开始制作微课' }}</h4>
                  <p v-if="keyMissing" class="skip-note">
                    文本与视觉模型还没配置（跳过了 API Key）：可以先导入课件、看页面，生成讲义前到「设置 → 模型服务 → 文本与视觉」补上。
                  </p>
                  <p v-else-if="ttsMissing" class="skip-note">
                    语音合成还没配置：可以先生成讲义和讲稿，生成音频前到「设置 → 模型服务 → 语音合成」补上或切为免 Key 的 edge-tts。
                  </p>
                  <p v-else class="skip-note">设置完成。导入 PPT、PDF 或幻灯片图片后即可生成讲义、讲稿、音频和视频。</p>

                  <div class="ready-pills">
                    <span class="chip" :class="keyMissing ? 'chip--warn' : 'chip--ok'">
                      文本与视觉 ·
                      {{
                        keyMissing
                          ? '未配置 Key'
                          : `${providerStore.textProvider?.name ?? '已就绪'}（${providerStore.textProvider?.textModel || '已配置'}）`
                      }}
                    </span>
                    <span class="chip" :class="ttsMissing ? 'chip--warn' : 'chip--ok'">
                      语音合成 ·
                      {{
                        ttsMissing
                          ? '待配置'
                          : providerStore.ttsEngine === 'edge'
                            ? '微软免费语音（edge-tts）'
                            : providerStore.ttsActiveName || '已就绪'
                      }}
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
  max-width: 780px;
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

.style-preset-ctrl {
  flex-direction: column;
  align-items: flex-start;
  gap: 8px;
}

.style-desc {
  color: var(--text-3);
  font-size: var(--fs-xs);
  line-height: 1.5;
}

.style-prompt-ctrl {
  flex-direction: column;
  align-items: stretch;
  gap: 8px;
}

.style-actions {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.style-hint {
  color: var(--text-3);
  font-size: var(--fs-xs);
}

.done-hero {
  display: flex;
  align-items: flex-start;
  gap: 14px;
}

.done-badge {
  width: 42px;
  height: 42px;
  flex: 0 0 auto;
  display: grid;
  place-items: center;
  border-radius: 12px;
}

.done-badge.ok {
  background: var(--ok-bg);
  color: var(--ok);
}

.done-badge.warn {
  background: var(--warn-bg);
  color: var(--warn);
}

.done-txt {
  flex: 1;
  min-width: 0;
}

.done-txt h4 {
  margin: 0 0 6px;
  font-size: var(--fs-lg);
  color: var(--text-1);
}

.skip-note {
  margin: 0 0 12px;
  color: var(--text-2);
  font-size: var(--fs-sm);
  line-height: 1.6;
}

.ready-pills {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.trial-actions {
  margin-top: 18px;
  padding-top: 14px;
  border-top: 1px solid var(--border);
  display: flex;
  align-items: center;
  gap: 10px;
}
</style>
