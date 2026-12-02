<script setup lang="ts">
/** 设置页：三栏（分组导航 → 列表 → 详情），学 Cherry Studio。
 *  要点：Provider / Key / 能力 这种枯燥内容，也要做成可搜索、可就地校验的流程。 */
import { computed, onMounted, ref, watch } from 'vue'
import { ElLoading, ElMessage, ElMessageBox } from 'element-plus'

import type { ClonedVoice, ScriptStylePreset, TaskThinkingMode } from '@/api/client'

import AddProviderDialog from '@/components/AddProviderDialog.vue'
import AppIcon from '@/components/AppIcon.vue'
import MetaLine from '@/components/MetaLine.vue'
import ProviderForm from '@/components/ProviderForm.vue'
import StatusDot from '@/components/StatusDot.vue'
import VoiceCloneDialog from '@/components/VoiceCloneDialog.vue'
import VoicePreviewButton from '@/components/VoicePreviewButton.vue'
import { API_BASE } from '@/api/client'
import { EDGE_PROVIDER_ID, normalizeVoiceInput, voiceDisplayName } from '@/lib/voices'
import { SCRIPT_STYLE_OPTIONS, scriptStyleLabel } from '@/lib/scriptStyle'
import {
  changeDataDir,
  chooseExportDir,
  getDataDir,
  getExportDir,
  inspectDataDir,
  isDesktop,
  isMac,
  pickDataDir,
  revealInFolder,
  type DataDirInfo,
  type DataDirPlan,
} from '@/lib/desktop'
import { formatSize } from '@/lib/format'
import { useLiveStore } from '@/stores/live'
import { useProviderStore } from '@/stores/providers'
import { useUiStore, type Density, type ThemeMode } from '@/stores/ui'
import { useUpdaterStore } from '@/stores/updater'

const ui = useUiStore()
const updater = useUpdaterStore()
const appVersion = __APP_VERSION__
const live = useLiveStore()

/** 导出位置（桌面版）：导出 Word / Markdown、下载音视频与字幕都存到这里 */
const exportDir = ref<string | null>(null)
/** 数据目录（桌面版）：壳说能不能改。路径以本机服务报的为准（它实际在用的那个） */
const dataDir = ref<DataDirInfo | null>(null)
onMounted(async () => {
  exportDir.value = await getExportDir()
  try {
    dataDir.value = await getDataDir()
  } catch {
    dataDir.value = null
  }
})

const dataRoot = computed(() => live.health?.repoRoot || dataDir.value?.path || '')
const movingData = ref(false)

/**
 * 更改数据目录（安装版）：选新位置 → 壳看一眼（空文件夹就把数据搬过去，已有数据就直接切过去）
 * → 老师确认 → 壳停本机服务、搬、在同一个端口重起 → 整页重新加载。
 * 有任务在跑时不让改：停本机服务会把任务一起停掉。
 */
async function changeDataRoot() {
  if (live.runningJobs.length) {
    ElMessage.warning('还有任务在运行，等任务结束后再更改数据目录')
    return
  }
  const picked = await pickDataDir(dataRoot.value)
  if (!picked) return
  let plan: DataDirPlan
  try {
    plan = await inspectDataDir(picked)
  } catch (error) {
    ElMessage.error(String(error))
    return
  }
  const moving = plan.mode === 'move'
  try {
    await ElMessageBox.confirm(
      moving
        ? `把课程、课件、中间文件和设置（${formatSize(plan.bytes / 1024 / 1024)}）移到 ${plan.path}。移动期间本机服务会暂停，请不要关闭程序。`
        : `${plan.path} 里已经有 Lectio 的数据。切换后使用那里的课程和设置，当前数据留在原处。`,
      moving ? '移动数据目录' : '切换数据目录',
      { confirmButtonText: moving ? '移动' : '切换', cancelButtonText: '取消', type: 'warning' },
    )
  } catch {
    return
  }
  movingData.value = true
  const loading = ElLoading.service({ fullscreen: true, text: moving ? '正在移动数据…' : '正在切换数据目录…' })
  try {
    await changeDataDir(plan.path)
    // 本机服务已经在同一个端口上用新目录重新起好：整页重载，课程、任务、服务商都按新目录重新读
    window.location.reload()
  } catch (error) {
    loading.close()
    movingData.value = false
    // 不自动消失：退回老目录要让老师看清原因，最坏时还带着「请关闭 Lectio 后重新打开」（默认 3 秒，实测来不及读完）
    ElMessage({ type: 'error', message: `更改失败：${String(error)}`, duration: 0, showClose: true })
    void live.connect()
  }
}
async function changeExportDir() {
  try {
    const dir = await chooseExportDir(exportDir.value)
    if (dir) {
      exportDir.value = dir
      ElMessage.success('已更改导出位置')
    }
  } catch (error) {
    ElMessage.error(`更改失败：${String(error)}`)
  }
}
const providers = useProviderStore()

interface SettingItem {
  id: string
  name: string
  hint?: string
  status?: 'done' | 'pending' | 'failed' | 'draft'
  tag?: string
}

interface Category {
  id: string
  label: string
  icon: string
  group: string
  items: SettingItem[]
}

/* 服务商列表来自 store：用户自己加的服务商会立刻出现在这里 */
const providerItems = computed<SettingItem[]>(() => [
  ...providers.items.map((p) => ({
    id: p.id,
    name: p.name,
    hint: `${providers.maskedKey(p.id)} · ${p.textModel || '未选择模型'}`,
    status: (p.status === 'ok' ? 'done' : p.status === 'failed' ? 'failed' : 'pending') as SettingItem['status'],
    tag: !p.enabled ? '已停用' : Object.values(providers.roles).includes(p.id) ? '使用中' : undefined,
  })),
  {
    id: 'roles',
    name: '模型分配',
    hint: `文本 ${providers.textProvider?.textModel || '未选择'} · 视觉 ${providers.visionProvider?.visionModel || '未选择'} · 语音 ${providers.ttsReady && providers.ttsActiveModel ? providers.ttsActiveModel : '未配置'}`,
    status: providers.hasVision && providers.ttsReady ? 'done' : 'failed',
  },
  {
    id: 'script-style',
    name: '讲稿风格',
    hint: `${scriptStyleLabel(providers.scriptStyle.preset)}${providers.scriptStyle.customPrompt ? ' · 已配统一提示词' : ''}`,
    status: 'done',
  },
  {
    id: 'voice-clone',
    name: '我的声音',
    hint: providers.clonedVoices.length
      ? `已复刻 ${providers.clonedVoices.length} 个专属音色`
      : '录制或上传 10~20 秒人声，用自己的声音合成微课',
    status: providers.clonedVoices.length ? 'done' : 'pending',
  },
])

const categories = computed<Category[]>(() => [
  {
    id: 'appearance',
    label: '外观',
    icon: 'palette',
    group: '应用',
    items: [
      { id: 'appearance-theme', name: '主题' },
      { id: 'appearance-density', name: '信息密度' },
      { id: 'appearance-layout', name: '布局' },
    ],
  },
  { id: 'keys', label: '快捷键', icon: 'command', group: '应用', items: [{ id: 'keys-list', name: '快捷键' }] },
  { id: 'provider', label: '模型服务', icon: 'plug', group: '模型', items: providerItems.value },
  {
    id: 'storage',
    label: '数据目录',
    icon: 'drive',
    group: '本机',
    items: [{ id: 'storage-roots', name: '数据目录' }],
    // 导出位置只在桌面版里能改；浏览器里导出走浏览器自己的下载设置
  },
  { id: 'about', label: '关于', icon: 'info', group: '其他', items: [{ id: 'about-version', name: '版本', hint: `v${__APP_VERSION__}` }] },
])

const activeCategory = ref('provider')
const activeItem = ref(providers.items[0]?.id ?? 'roles')
const addOpen = ref(false)
const cloneOpen = ref(false)
const deletingVoiceId = ref('')

const currentCategory = computed(() => categories.value.find((c) => c.id === activeCategory.value))
const currentItem = computed(() => currentCategory.value?.items.find((i) => i.id === activeItem.value))
const grouped = computed(() => {
  const map = new Map<string, Category[]>()
  categories.value.forEach((c) => {
    const list = map.get(c.group) ?? []
    list.push(c)
    map.set(c.group, list)
  })
  return [...map.entries()]
})

const enabledProviders = computed(() => providers.items.filter((p) => p.enabled))

function onProviderCreated(id: string) {
  activeCategory.value = 'provider'
  activeItem.value = id
  ElMessage.success('已添加，请配置 API Key')
}

function selectCategory(id: string) {
  activeCategory.value = id
  activeItem.value = categories.value.find((c) => c.id === id)?.items[0]?.id ?? ''
}

/* 模板里不要在 v-for / 箭头函数中直接摸 store：把逻辑收到这里，
   一是 vue-tsc 对嵌套作用域里 setup 绑定的推断更啰嗦，二是逻辑集中好维护。 */

const themes: { key: ThemeMode; label: string; icon: string }[] = [
  { key: 'light', label: '浅色', icon: 'sun' },
  { key: 'dark', label: '深色', icon: 'moon' },
  { key: 'system', label: '跟随系统', icon: 'monitor' },
]
const densities: { key: Density; label: string; desc: string }[] = [
  { key: 'comfortable', label: '舒适', desc: '14px · 宽松留白' },
  { key: 'compact', label: '紧凑', desc: '13px · 更多内容' },
]

const themeOptions = computed(() => themes.map((t) => ({ ...t, on: ui.theme === t.key })))
const densityOptions = computed(() => densities.map((d) => ({ ...d, on: ui.density === d.key })))
const railOn = computed(() => ui.showRail)

function chooseTheme(key: ThemeMode) {
  ui.setTheme(key)
}

function chooseDensity(key: Density) {
  ui.setDensity(key)
}

function toggleRail(value: string | number | boolean) {
  ui.setShowRail(Boolean(value))
}

async function setTaskThinking(task: 'exercise', value: unknown) {
  const ok = await providers.setTaskThinking(task, value as TaskThinkingMode)
  if (ok) ElMessage.success('习题推理已更新')
  else ElMessage.error('保存失败')
}

const ROLE_SAVED = { text: '文本任务服务商已更新', vision: '视觉任务服务商已更新', tts: '语音合成服务商已更新' }

function setRole(role: keyof typeof ROLE_SAVED, value: unknown) {
  providers.setRole(role, String(value))
  ElMessage.success(ROLE_SAVED[role])
}

const ttsVoiceOptions = computed(() => providers.currentTtsVoices)

async function setDefaultVoice(value: unknown) {
  const voiceId = normalizeVoiceInput(providers.ttsEngine, String(value || ''))
  if (!voiceId) return
  const ok = await providers.setDefaultVoice(voiceId)
  if (ok) ElMessage.success(`默认音色已设为「${voiceDisplayName(voiceId)}」`)
  else ElMessage.error('默认音色保存失败')
}

async function syncClonedVoices(silent = false) {
  const res = await providers.syncClonedVoices()
  if (!res.ok) {
    if (!silent) ElMessage.error(res.error || '同步云端音色失败')
    return
  }
  if (!silent) {
    ElMessage.success(
      res.added > 0
        ? `已同步 ${res.added} 个云端复刻音色（共 ${res.total} 个）`
        : res.total > 0
          ? `云端音色已是最新（共 ${res.total} 个）`
          : '百炼空间暂无已复刻的千问 3.1 音色',
    )
  }
}

function onVoiceCloned(_voice: ClonedVoice) {
  /* 弹窗内已给出成功提示并更新 store */
}

async function renameClonedVoice(v: ClonedVoice) {
  try {
    const { value } = await ElMessageBox.prompt('请输入新的音色展示名称（最多 24 字）', '重命名专属音色', {
      confirmButtonText: '保存',
      cancelButtonText: '取消',
      inputValue: v.name,
      inputPattern: /\S+/,
      inputErrorMessage: '名称不能为空',
    })
    const next = (value || '').trim().slice(0, 24)
    if (!next || next === v.name) return
    const res = await providers.renameClonedVoice(v.id, next)
    if (res.ok) ElMessage.success(`已重命名为「${next}」`)
    else ElMessage.error(res.error || '重命名失败')
  } catch {
    /* 取消 */
  }
}

async function deleteClonedVoice(v: ClonedVoice) {
  try {
    await ElMessageBox.confirm(
      `确定删除专属音色「${v.name}」吗？将同时从阿里云百炼空间移除；已生成的历史音频不受影响。`,
      '删除专属音色',
      {
        confirmButtonText: '删除',
        cancelButtonText: '取消',
        type: 'warning',
        confirmButtonClass: 'el-button--danger',
      },
    )
  } catch {
    return
  }
  deletingVoiceId.value = v.id
  const res = await providers.deleteClonedVoice(v.id)
  deletingVoiceId.value = ''
  if (res.ok) ElMessage.success(`已删除「${v.name}」`)
  else ElMessage.error(res.error || '删除失败')
}

watch(
  [activeCategory, activeItem, () => providers.ttsEngine, () => providers.ttsReady],
  ([cat, item, eng, ready]) => {
    if (cat === 'provider' && (item === 'voice-clone' || item === 'roles') && eng === 'qwen' && ready && !providers.clonedVoicesSynced) {
      void syncClonedVoices(true)
    }
  },
  { immediate: true },
)

const stylePreset = ref<ScriptStylePreset>(providers.scriptStyle.preset)
const styleCustomDraft = ref(providers.scriptStyle.customPrompt)
const savingStyle = ref(false)
const currentStyleDesc = computed(
  () => SCRIPT_STYLE_OPTIONS.find((o) => o.value === stylePreset.value)?.desc ?? '',
)
const styleDirty = computed(
  () =>
    stylePreset.value !== providers.scriptStyle.preset ||
    styleCustomDraft.value.trim() !== providers.scriptStyle.customPrompt.trim(),
)

watch(
  () => providers.scriptStyle,
  (val) => {
    stylePreset.value = val.preset
    styleCustomDraft.value = val.customPrompt
  },
  { deep: true },
)

async function saveScriptStyle() {
  savingStyle.value = true
  const ok = await providers.setScriptStyle(stylePreset.value, styleCustomDraft.value)
  savingStyle.value = false
  if (ok) ElMessage.success('讲稿风格已保存，下次生成讲稿时自动生效')
  else ElMessage.error('保存失败')
}

async function clearCustomStyle() {
  styleCustomDraft.value = ''
  if (providers.scriptStyle.customPrompt) {
    await saveScriptStyle()
  }
}

const modKey = isMac ? '⌘' : 'Ctrl'
const globalShortcuts = [
  { k: [modKey, 'K'], what: '搜索页面、课程、讲义页' },
  { k: [modKey, '1~3'], what: '切换一级页面' },
  { k: [modKey, ','], what: '打开设置' },
]
const editorShortcuts = [
  { k: ['← →'], what: '切换上一页、下一页' },
  { k: [modKey, 'S'], what: '保存讲义或讲稿' },
  { k: [modKey, isMac ? '↩' : 'Enter'], what: '重新合成本页' },
  { k: [modKey, isMac ? '⇧' : 'Shift', 'V'], what: '重新生成视频' },
]
</script>

<template>
  <div class="page">
    <!-- ① 分组导航 -->
    <aside class="rail">
      <div class="rail-head">
        <AppIcon name="settings" :size="15" />
        <b>设置</b>
      </div>
      <div class="rail-body">
        <template v-for="[group, list] in grouped" :key="group">
          <p class="panel-label">{{ group }}</p>
          <button
            v-for="c in list"
            :key="c.id"
            class="rail-item"
            :class="{ on: c.id === activeCategory }"
            @click="selectCategory(c.id)"
          >
            <AppIcon :name="c.icon" :size="15" class="rail-ico" />
            <span>{{ c.label }}</span>
          </button>
        </template>
      </div>
    </aside>

    <!-- ② 列表 -->
    <aside v-if="activeCategory === 'provider' || (currentCategory?.items.length ?? 0) > 1" class="list">
      <div v-if="activeCategory === 'provider'" class="list-add">
        <el-button size="small" type="primary" plain style="width: 100%" @click="addOpen = true">
          <AppIcon name="plus" :size="13" /> 添加服务商
        </el-button>
      </div>
      <div class="list-scroll">
        <button
          v-for="it in currentCategory?.items ?? []"
          :key="it.id"
          class="list-item"
          :class="{ on: it.id === activeItem }"
          @click="activeItem = it.id"
        >
          <span class="li-main">
            <b>{{ it.name }}</b>
            <em v-if="it.hint" :title="it.hint">{{ it.hint }}</em>
          </span>
          <span v-if="it.tag || it.status" class="li-tail">
            <span v-if="it.tag" class="chip chip--outline">{{ it.tag }}</span>
            <StatusDot v-if="it.status" :status="it.status" />
          </span>
        </button>
      </div>
    </aside>

    <!-- ③ 详情 -->
    <div class="page-body-wrap">
      <header class="page-head">
        <h1>{{ currentItem?.name ?? currentCategory?.label }}</h1>
        <MetaLine v-if="currentItem?.hint" :parts="[currentItem.hint]" />
        <span class="spacer" />
      </header>

      <div class="page-body detail">
        <div class="detail-inner body">
          <!-- 服务商与密钥：用户自己接服务商、填自己的 Key -->
          <template v-if="activeCategory === 'provider'">
            <ProviderForm
              v-if="activeItem !== 'roles' && activeItem !== 'script-style' && activeItem !== 'voice-clone'"
              :id="activeItem"
            />

            <!-- 我的声音：专属声音复刻管理 -->
            <template v-else-if="activeItem === 'voice-clone'">
              <div class="setting-card card">
                <div class="section-intro row-intro vc-head">
                  <div class="vc-head-txt">
                    <b>我的声音（专属声音复刻）</b>
                    <span>录制或上传 10～20 秒清晰讲课人声，复刻为个人专属音色用于合成微课音频与视频</span>
                  </div>
                  <div class="vc-head-actions">
                    <el-button
                      size="small"
                      :loading="providers.syncingClones"
                      :disabled="providers.ttsEngine !== 'qwen' || !providers.ttsReady"
                      @click="syncClonedVoices(false)"
                    >
                      <AppIcon v-if="!providers.syncingClones" name="refresh" :size="13" /> 同步云端音色
                    </el-button>
                    <el-button
                      size="small"
                      type="primary"
                      :disabled="providers.ttsEngine !== 'qwen' || !providers.ttsReady"
                      @click="cloneOpen = true"
                    >
                      <AppIcon name="mic" :size="13" /> 复刻我的声音
                    </el-button>
                  </div>
                </div>

                <div v-if="providers.ttsEngine !== 'qwen' || !providers.ttsReady" class="vc-notice">
                  <AppIcon name="info" :size="15" />
                  <span>
                    声音复刻当前依托阿里云百炼（<code>qwen-audio-3.1-tts-flash</code>）。请先在左侧「模型分配」中将语音合成设为阿里云百炼并配置有效 API Key。
                  </span>
                  <el-button size="small" plain @click="activeItem = 'roles'">前往模型分配</el-button>
                </div>

                <div v-else-if="!providers.clonedVoices.length" class="vc-empty">
                  <span class="vc-empty-ico"><AppIcon name="mic" :size="22" /></span>
                  <h4>还没有复刻专属音色</h4>
                  <p class="muted">
                    点击右上角「复刻我的声音」，直接用麦克风读 15 秒参考稿，或上传一段手机录音即可生成；如果你之前已在百炼控制台复刻过千问 3.1 音色，可点击「同步云端音色」一键导入。
                  </p>
                  <div class="vc-empty-actions">
                    <el-button size="small" type="primary" @click="cloneOpen = true">
                      <AppIcon name="mic" :size="13" /> 立即复刻我的声音
                    </el-button>
                    <el-button size="small" :loading="providers.syncingClones" @click="syncClonedVoices(false)">
                      同步云端已有音色
                    </el-button>
                  </div>
                </div>

                <div v-else class="vc-list">
                  <div v-for="v in providers.clonedVoices" :key="v.id" class="vc-row">
                    <div class="vc-row-main">
                      <div class="vc-row-title">
                        <b>{{ v.name }}</b>
                        <span class="chip chip--accent">专属复刻</span>
                        <span v-if="providers.defaultVoice === v.id" class="chip chip--ok">默认音色</span>
                        <span v-else-if="v.status && v.status !== 'OK'" class="chip chip--warn">{{ v.status }}</span>
                      </div>
                      <div class="vc-row-sub muted num">
                        <span>{{ v.targetModel }}</span>
                        <span v-if="v.durationSec">· 样本 {{ v.durationSec }}s</span>
                        <span v-if="v.createdAt">· {{ v.createdAt }}</span>
                      </div>
                    </div>
                    <div class="vc-row-ops">
                      <VoicePreviewButton :voice="v.id" label="试听" />
                      <el-button
                        v-if="providers.defaultVoice !== v.id"
                        size="small"
                        plain
                        type="primary"
                        @click="setDefaultVoice(v.id)"
                      >
                        设为默认
                      </el-button>
                      <el-button size="small" text @click="renameClonedVoice(v)">
                        <AppIcon name="pencil" :size="13" /> 重命名
                      </el-button>
                      <el-button
                        size="small"
                        text
                        type="danger"
                        :loading="deletingVoiceId === v.id"
                        @click="deleteClonedVoice(v)"
                      >
                        <AppIcon v-if="deletingVoiceId !== v.id" name="trash" :size="13" /> 删除
                      </el-button>
                    </div>
                  </div>
                </div>
              </div>
            </template>

            <!-- 讲稿风格与统一提示词 -->
            <template v-else-if="activeItem === 'script-style'">
              <div class="setting-card card">
                <div class="section-intro row-intro">
                  <b>讲稿风格与统一提示词</b>
                  <span>全局控制口播讲稿的表达语气与习惯，生成或重新生成讲稿时自动生效</span>
                </div>
                <div class="form-row">
                  <label>授课风格</label>
                  <div class="ctrl style-preset-ctrl">
                    <el-radio-group v-model="stylePreset" size="small" class="thinking-group">
                      <el-radio-button v-for="opt in SCRIPT_STYLE_OPTIONS" :key="opt.value" :value="opt.value">
                        {{ opt.label }}
                      </el-radio-button>
                    </el-radio-group>
                    <span class="muted">{{ currentStyleDesc }}</span>
                  </div>
                </div>
                <div class="form-row">
                  <label>统一要求</label>
                  <div class="ctrl style-prompt-ctrl">
                    <el-input
                      v-model="styleCustomDraft"
                      type="textarea"
                      :rows="6"
                      maxlength="1500"
                      show-word-limit
                      resize="vertical"
                      placeholder="可选：写下你的个人讲课习惯（如「多用‘咱们’、少用书面连接词、概念对比先讲直观区别」），或直接粘贴一段你最满意的讲稿作为语气参考。留空则仅使用上方预设。"
                    />
                    <div class="style-actions">
                      <el-button type="primary" size="small" :loading="savingStyle" :disabled="!styleDirty" @click="saveScriptStyle">
                        保存设置
                      </el-button>
                      <el-button v-if="styleCustomDraft" size="small" :disabled="savingStyle" @click="clearCustomStyle">
                        清空自定义
                      </el-button>
                      <span class="muted">改动保存后，下次「重新生成讲义与讲稿」会自动按新风格重写讲稿（无需勾选忽略缓存重算）</span>
                    </div>
                  </div>
                </div>
              </div>
            </template>

            <!-- 模型分工：文本任务与读图任务可以落在不同服务商上 -->
            <template v-else>
              <div class="setting-card card">
                <div class="section-intro row-intro">
                  <b>任务模型分配</b>
                  <span>为讲稿生成、图片识别与语音合成指定各自使用的服务商</span>
                </div>
                <div class="form-row">
                  <label>文本任务</label>
                  <div class="ctrl">
                    <el-select
                      class="role-select"
                      :model-value="providers.roles.text"
                      placeholder="选择服务商"
                      @change="setRole('text', $event)"
                    >
                      <el-option
                        v-for="p in enabledProviders"
                        :key="p.id"
                        :label="`${p.name} · ${p.textModel || '未选择模型'}`"
                        :value="p.id"
                      />
                    </el-select>
                  </div>
                </div>
                <div class="form-row">
                  <label>视觉任务</label>
                  <div class="ctrl">
                    <el-select
                      class="role-select"
                      :model-value="providers.roles.vision"
                      placeholder="选择服务商"
                      @change="setRole('vision', $event)"
                    >
                      <el-option
                        v-for="p in enabledProviders"
                        :key="p.id"
                        :label="`${p.name} · ${p.visionModel || '无视觉模型'}`"
                        :value="p.id"
                      />
                    </el-select>
                  </div>
                </div>
                <div class="form-row">
                  <label>语音合成</label>
                  <div class="ctrl wrap tts-role-ctrl">
                    <div class="tts-role-top">
                      <el-select
                        class="tts-select"
                        :model-value="providers.roles.tts || undefined"
                        placeholder="选择语音合成服务商或免费 edge-tts"
                        @change="setRole('tts', $event)"
                      >
                        <el-option v-for="p in providers.ttsCandidates" :key="p.id" :label="providers.ttsLabel(p)" :value="p.id" />
                        <el-option :value="EDGE_PROVIDER_ID" label="微软免费语音（edge-tts · 免 Key 免费）" />
                      </el-select>
                      <span
                        v-if="providers.ttsReady && providers.ttsActiveName"
                        class="chip chip--ok tts-active-chip"
                        :title="`当前生效语音服务：${providers.ttsActiveSummary}`"
                      >
                        当前生效：{{ providers.ttsActiveName }}
                      </span>
                      <code v-if="providers.ttsActiveModel" class="tts-model-id" title="当前生效的语音合成模型">
                        {{ providers.ttsActiveModel }}
                      </code>
                    </div>
                    <p class="muted tts-role-note">
                      支持使用<b>模型服务商 API</b>（阿里云百炼、DeepSeek、智谱、OpenAI、硅基流动及兼容 <code>/audio/speech</code> 的自定义网关），或直接选用免 Key 的免费 <b>edge-tts</b>。自定义网关在对应服务商填写「语音模型」后即可在此处选用。
                    </p>
                  </div>
                </div>

                <div v-if="ttsVoiceOptions.length" class="form-row">
                  <label>默认音色</label>
                  <div class="ctrl wrap">
                    <el-select
                      class="voice-select"
                      :model-value="providers.defaultVoice"
                      size="small"
                      :filterable="providers.ttsEngine === 'openai'"
                      :allow-create="providers.ttsEngine === 'openai'"
                      default-first-option
                      @change="setDefaultVoice"
                    >
                      <el-option v-for="v in ttsVoiceOptions" :key="v.id" :value="v.id" :label="v.name">
                        <span class="voice-opt">
                          <span>{{ v.name }}</span>
                          <span v-if="v.cloned" class="voice-opt-clone">我的声音</span>
                        </span>
                      </el-option>
                    </el-select>
                    <VoicePreviewButton :voice="providers.defaultVoice" />
                    <el-button
                      v-if="providers.ttsEngine === 'qwen' && providers.ttsReady"
                      size="small"
                      plain
                      @click="cloneOpen = true"
                    >
                      <AppIcon name="mic" :size="13" /> 复刻我的声音
                    </el-button>
                    <span class="muted">
                      {{ providers.ttsEngine === 'openai' ? '可选择预设音色，或直接输入该服务商支持的自定义音色名' : '新建或未单独指定音色的章节默认使用此音色' }}
                    </span>
                  </div>
                </div>

                <div class="form-row">
                  <label>习题推理</label>
                  <div class="ctrl wrap">
                    <el-radio-group
                      class="thinking-group"
                      :model-value="providers.taskThinking.exercise"
                      size="small"
                      @update:model-value="setTaskThinking('exercise', $event)"
                    >
                      <el-radio-button value="inherit">跟随服务商</el-radio-button>
                      <el-radio-button value="off">关闭</el-radio-button>
                      <el-radio-button value="auto">服务端默认</el-radio-button>
                      <el-radio-button value="on">开启</el-radio-button>
                    </el-radio-group>
                  </div>
                </div>
              </div>

              <div v-if="!providers.hasVision" class="warn-line">
                <AppIcon name="triangle-alert" :size="14" />
                <span>视觉任务服务商未配置视觉模型或 API Key，图像识别页无法生成</span>
              </div>
              <div v-if="providers.ttsProblem" class="warn-line">
                <AppIcon name="triangle-alert" :size="14" />
                <span>{{ providers.ttsProblem }}，无法生成音频</span>
              </div>
            </template>
          </template>

          <!-- 数据目录 -->
          <template v-else-if="activeCategory === 'storage'">
            <!-- 三列对齐：名称 | 路径（左对齐，长了往下折）| 这一行的操作。
                 以前名称和路径两端对齐，路径长短不一、折行后靠右，每行左右的空都不一样 -->
            <div class="setting-card card dir-card">
              <div class="dir-row">
                <span class="dir-label">数据目录</span>
                <span class="dir-path" :class="dataRoot ? 'mono' : 'muted'">{{ dataRoot || '本机服务未连接' }}</span>
                <span v-if="isDesktop && dataRoot" class="dir-actions">
                  <el-button v-if="dataDir?.changeable" size="small" :loading="movingData" @click="changeDataRoot">更改…</el-button>
                  <el-button size="small" @click="revealInFolder(dataRoot)">打开文件夹</el-button>
                </span>
              </div>
              <div class="dir-row">
                <span class="dir-label">输出目录</span>
                <span class="dir-path" :class="live.health?.roots?.output ? 'mono' : 'muted'">{{ live.health?.roots?.output ?? '本机服务未连接' }}</span>
              </div>
              <div class="dir-row">
                <span class="dir-label">中间文件目录</span>
                <span class="dir-path" :class="live.health?.roots?.work ? 'mono' : 'muted'">{{ live.health?.roots?.work ?? '本机服务未连接' }}</span>
              </div>
              <div class="dir-row">
                <span class="dir-label">导出位置</span>
                <span v-if="isDesktop" class="dir-path" :class="exportDir ? 'mono' : 'muted'">{{ exportDir === null ? '读取中…' : exportDir || '未设置（第一次导出时选择）' }}</span>
                <span v-else class="dir-path muted">由浏览器的下载设置决定</span>
                <span v-if="isDesktop" class="dir-actions">
                  <el-button size="small" @click="changeExportDir">{{ exportDir ? '更改…' : '选择…' }}</el-button>
                  <el-button size="small" :disabled="!exportDir" @click="exportDir && revealInFolder(exportDir)">打开文件夹</el-button>
                </span>
              </div>
            </div>
          </template>

          <!-- 外观：主题 -->
          <template v-else-if="activeItem === 'appearance-theme'">
            <div class="setting-card card pad-card">
              <div class="section-intro">
                <b>界面主题</b>
                <span>选择温润宣纸浅色、深邃黑曜暗色，或自动跟随系统外观切换</span>
              </div>
              <div class="cards">
                <button
                  v-for="t in themeOptions"
                  :key="t.key"
                  class="pick"
                  :class="{ on: t.on }"
                  @click="chooseTheme(t.key)"
                >
                  <span class="theme-preview" :class="`tp-${t.key}`" aria-hidden="true">
                    <span v-if="t.key === 'system'" class="tp-split">
                      <span class="tp-half tp-half-light">
                        <span class="tp-bar"><i /><i /><i /></span>
                        <span class="tp-body">
                          <span class="tp-rail"><span class="tp-rail-dot" /></span>
                          <span class="tp-main">
                            <span class="tp-accent" />
                            <span class="tp-card"><span class="tp-line" /><span class="tp-line short" /></span>
                          </span>
                        </span>
                      </span>
                      <span class="tp-half tp-half-dark">
                        <span class="tp-bar"><i /><i /><i /></span>
                        <span class="tp-body">
                          <span class="tp-rail"><span class="tp-rail-dot" /></span>
                          <span class="tp-main">
                            <span class="tp-accent" />
                            <span class="tp-card"><span class="tp-line" /><span class="tp-line short" /></span>
                          </span>
                        </span>
                      </span>
                    </span>
                    <template v-else>
                      <span class="tp-bar"><i /><i /><i /></span>
                      <span class="tp-body">
                        <span class="tp-rail"><span class="tp-rail-dot" /></span>
                        <span class="tp-main">
                          <span class="tp-accent" />
                          <span class="tp-card"><span class="tp-line" /><span class="tp-line short" /></span>
                        </span>
                      </span>
                    </template>
                  </span>
                  <span class="pick-foot">
                    <AppIcon :name="t.icon" :size="15" />
                    <span>{{ t.label }}</span>
                    <AppIcon v-if="t.on" name="check" :size="14" class="pick-check" />
                  </span>
                </button>
              </div>
            </div>
          </template>

          <!-- 外观：密度 -->
          <template v-else-if="activeItem === 'appearance-density'">
            <div class="setting-card card pad-card">
              <div class="section-intro">
                <b>信息密度</b>
                <span>调整控件高度、列表行距与界面留白节奏</span>
              </div>
              <div class="cards two">
                <button
                  v-for="d in densityOptions"
                  :key="d.key"
                  class="pick"
                  :class="{ on: d.on }"
                  @click="chooseDensity(d.key)"
                >
                  <span class="density-preview" :class="`dp-${d.key}`" aria-hidden="true">
                    <span class="dp-row"><span class="dp-dot" /><span class="dp-bar long" /></span>
                    <span class="dp-row"><span class="dp-dot" /><span class="dp-bar mid" /></span>
                    <span class="dp-row"><span class="dp-dot" /><span class="dp-bar long" /></span>
                    <span v-if="d.key === 'compact'" class="dp-row"><span class="dp-dot" /><span class="dp-bar short" /></span>
                  </span>
                  <span class="pick-foot">
                    <span>{{ d.label }}</span>
                    <AppIcon v-if="d.on" name="check" :size="14" class="pick-check" />
                  </span>
                  <em class="pick-sub">{{ d.desc }}</em>
                </button>
              </div>
            </div>
          </template>

          <!-- 外观：布局 -->
          <template v-else-if="activeItem === 'appearance-layout'">
            <div class="setting-card card">
              <div class="section-intro row-intro">
                <b>工作区布局</b>
                <span>控制全局左侧导航栏的显隐</span>
              </div>
              <div class="kv">
                <span>左侧导航</span>
                <el-switch :model-value="railOn" size="small" @update:model-value="toggleRail" />
              </div>
            </div>
          </template>

          <!-- 快捷键 -->
          <template v-else-if="activeItem === 'keys-list'">
            <div class="setting-card card">
              <div class="section-intro row-intro">
                <b>全局快捷键</b>
                <span>在工作台任意页面快速搜索或切换视图</span>
              </div>
              <div v-for="row in globalShortcuts" :key="row.what" class="kv keys">
                <span>{{ row.what }}</span>
                <span class="kbd-group">
                  <template v-for="(k, i) in row.k" :key="k">
                    <span v-if="i" class="plus">+</span>
                    <span class="kbd">{{ k }}</span>
                  </template>
                </span>
              </div>
            </div>
            <div class="setting-card card">
              <div class="section-intro row-intro">
                <b>课件与讲义快捷键</b>
                <span>在课件预览与讲义编辑器中翻页、保存与触发合成</span>
              </div>
              <div v-for="row in editorShortcuts" :key="row.what" class="kv keys">
                <span>{{ row.what }}</span>
                <span class="kbd-group">
                  <template v-for="(k, i) in row.k" :key="k">
                    <span v-if="i" class="plus">+</span>
                    <span class="kbd">{{ k }}</span>
                  </template>
                </span>
              </div>
            </div>
          </template>

          <!-- 关于 -->
          <template v-else-if="activeItem === 'about-version'">
            <div class="setting-card card">
              <div class="section-intro row-intro">
                <b>关于 Lectio</b>
                <span>本地优先的微课教学智能体工作台</span>
              </div>
              <div class="kv"><span>应用</span><span class="strong">Lectio</span></div>
              <div class="kv">
                <span>版本</span>
                <span class="kv-status">
                  <span class="mono">v{{ appVersion }}</span>
                  <template v-if="isDesktop">
                    <el-button
                      v-if="updater.hasUpdate"
                      size="small"
                      type="primary"
                      @click="updater.dialogOpen = true"
                    >
                      {{ updater.status === 'ready' ? `重启安装 v${updater.version}` : `发现新版本 v${updater.version}` }}
                    </el-button>
                    <el-button
                      v-else
                      size="small"
                      :loading="updater.status === 'checking'"
                      @click="updater.checkUpdate({ silent: false })"
                    >
                      检查更新
                    </el-button>
                  </template>
                  <el-button size="small" text @click="updater.openReleasesPage">发布页面</el-button>
                </span>
              </div>
              <div class="kv">
                <span>本机服务</span>
                <span class="kv-status">
                  <StatusDot :status="live.online ? 'done' : 'failed'" />
                  <span class="mono">{{ API_BASE }} · {{ live.online ? '已连接' : '未连接' }}</span>
                </span>
              </div>
            </div>
          </template>
        </div>
      </div>
    </div>

    <AddProviderDialog v-model:open="addOpen" @created="onProviderCreated" />
    <VoiceCloneDialog v-model="cloneOpen" @created="onVoiceCloned" />
  </div>
</template>

<style scoped>
.rail {
  width: 210px;
  flex: 0 0 auto;
  background: var(--bg-elevated);
  border-right: 1px solid var(--border);
  display: flex;
  flex-direction: column;
  min-height: 0;
}

.rail-head {
  display: flex;
  align-items: center;
  gap: 8px;
  height: var(--h-topbar);
  padding: 0 16px;
  border-bottom: 1px solid var(--border);
  color: var(--text-1);
  font-size: var(--fs-emph);
}

.rail-head :deep(svg) {
  color: var(--accent);
}

.rail-body {
  flex: 1;
  overflow: auto;
  padding: 6px 0 16px;
}

.rail-item {
  display: flex;
  align-items: center;
  gap: 9px;
  width: calc(100% - 16px);
  margin: 2px 8px;
  padding: 8px 11px;
  border: 1px solid transparent;
  border-radius: var(--r-btn);
  background: transparent;
  color: var(--text-2);
  font-size: var(--fs-md);
  text-align: left;
  cursor: pointer;
  transition: background-color var(--dur-fast), border-color var(--dur-fast), color var(--dur-fast), box-shadow var(--dur-fast);
}

.rail-ico {
  flex: 0 0 auto;
  color: var(--text-3);
  transition: color var(--dur-fast);
}

.rail-item:hover {
  background: var(--bg-subtle);
  color: var(--text-1);
}

.rail-item.on {
  background: var(--bg-surface);
  border-color: var(--border);
  color: var(--text-1);
  font-weight: 600;
  box-shadow: var(--shadow-1);
}

.rail-item.on .rail-ico {
  color: var(--accent);
}

.list {
  width: 268px;
  flex: 0 0 auto;
  border-right: 1px solid var(--border);
  background: var(--bg-surface);
  display: flex;
  flex-direction: column;
  min-height: 0;
}

.list-add {
  flex: 0 0 auto;
  padding: 10px 10px 9px;
  border-bottom: 1px solid var(--border);
}

.list-add :deep(.el-button > span) {
  display: inline-flex;
  align-items: center;
  gap: 5px;
}

.list-scroll {
  flex: 1;
  min-height: 0;
  overflow: auto;
  padding: 6px 0 12px;
}

.list-item {
  display: flex;
  align-items: center;
  gap: 8px;
  width: calc(100% - 16px);
  margin: 2px 8px;
  padding: 9px 11px;
  border: 1px solid transparent;
  border-radius: var(--r-btn);
  background: transparent;
  cursor: pointer;
  text-align: left;
  transition: background-color var(--dur-fast), border-color var(--dur-fast), box-shadow var(--dur-fast);
}

.list-item:hover {
  background: var(--bg-elevated);
  border-color: var(--border);
}

.list-item.on {
  background: var(--accent-weak);
  border-color: color-mix(in srgb, var(--accent) 40%, transparent);
}

.li-main {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
  flex: 1;
}

/* 服务商名字要看全（「阿里云百炼（DashScope）」旁边还有标签和状态点，一行放不下就折行） */
.li-main b {
  font-size: var(--fs-md);
  font-weight: 600;
  color: var(--text-1);
  line-height: 1.4;
  overflow-wrap: anywhere;
}

.li-main em {
  color: var(--text-3);
  font-size: var(--fs-xs);
  font-style: normal;
  line-height: 1.45;
  overflow-wrap: anywhere;
}

.list-item.on .li-main em {
  color: var(--text-2);
}

.li-tail {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  flex: 0 0 auto;
}

.page-body.detail {
  background: var(--bg-app);
}

/* 卡片铺满详情区，窗口多宽左右都留一样的边。以前限宽 820 又靠左，窗口一宽右边空一大块 */
.detail-inner {
  display: flex;
  flex-direction: column;
  gap: var(--sp-4);
}

.setting-card {
  padding: 6px var(--sp-5);
  border-radius: var(--r-card);
  background: var(--bg-surface);
  border: 1px solid var(--border);
  box-shadow: var(--shadow-1);
}

.setting-card.pad-card {
  padding: var(--sp-4) var(--sp-5);
}

.section-intro {
  display: flex;
  flex-direction: column;
  gap: 3px;
  margin-bottom: var(--sp-3);
}

.section-intro.row-intro {
  padding: 10px 0 11px;
  margin-bottom: 2px;
  border-bottom: 1px solid var(--border);
}

.section-intro b {
  font-size: var(--fs-emph);
  color: var(--text-1);
}

.section-intro span {
  font-size: var(--fs-sm);
  color: var(--text-3);
}

.form-row {
  display: flex;
  align-items: flex-start;
  gap: var(--sp-3);
  padding: 13px 0;
  border-bottom: 1px solid var(--border);
}

.form-row:last-child {
  border-bottom: 0;
}

.form-row > label {
  width: 88px;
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
}

.ctrl.wrap {
  flex-wrap: wrap;
}

.role-select {
  width: min(320px, 100%);
}

.tts-select {
  width: min(300px, 100%);
}

.tts-role-ctrl {
  flex-direction: column;
  align-items: flex-start;
  gap: 6px;
}

.tts-role-top {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  width: 100%;
}

.tts-role-note {
  margin: 0;
  line-height: 1.55;
}

.tts-role-note code {
  padding: 0 4px;
  border-radius: 4px;
  background: var(--bg-elevated);
  border: 1px solid var(--border);
  font-family: var(--font-mono);
  font-size: var(--fs-xs);
}

.tts-active-chip {
  max-width: 100%;
  overflow: hidden;
  text-overflow: ellipsis;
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

.thinking-group {
  display: inline-flex;
  flex-wrap: wrap;
  row-gap: 6px;
}

@media (max-width: 1120px) {
  .rail {
    width: 168px;
  }

  .list {
    width: 212px;
  }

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

.voice-preview-row {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.voice-select {
  width: 196px;
}

.style-preset-ctrl,
.style-prompt-ctrl {
  flex-direction: column;
  align-items: flex-start;
  gap: 8px;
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

.chip em {
  font-style: normal;
  opacity: 0.75;
  font-weight: 500;
}

/* 外观预览卡片：纯色块与线条微缩框架 */
.cards {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 184px));
  gap: var(--sp-3);
}

.cards.two {
  grid-template-columns: repeat(2, minmax(0, 210px));
}

@media (max-width: 1180px) {
  .cards {
    grid-template-columns: repeat(auto-fit, minmax(144px, 1fr));
  }
}

.pick {
  display: flex;
  flex-direction: column;
  align-items: stretch;
  gap: 8px;
  padding: 10px;
  border: 1px solid var(--border);
  border-radius: var(--r-panel);
  background: var(--bg-elevated);
  color: var(--text-2);
  font-size: var(--fs-sm);
  text-align: left;
  cursor: pointer;
  transition: border-color var(--dur-fast), background-color var(--dur-fast), box-shadow var(--dur-fast), color var(--dur-fast);
}

.pick:hover {
  border-color: var(--border-strong);
  background: var(--bg-surface);
  color: var(--text-1);
}

.pick.on {
  border-color: var(--accent-fill);
  background: var(--accent-weak);
  color: var(--accent);
  box-shadow: 0 0 0 2px var(--focus-ring);
}

.pick-foot {
  display: flex;
  align-items: center;
  gap: 6px;
  font-weight: 600;
  color: var(--text-1);
}

.pick.on .pick-foot {
  color: var(--accent);
}

.pick-check {
  margin-left: auto;
  color: var(--accent);
}

.pick-sub {
  margin-top: -4px;
  font-style: normal;
  font-size: var(--fs-xs);
  color: var(--text-3);
}

.pick.on .pick-sub {
  color: var(--text-2);
}

/* 主题微缩窗口示意图：Warm Ivory + Studio Teal / Obsidian + Seafoam Teal */
.theme-preview,
.theme-preview.tp-light {
  --pv-bg: #f6f4ee;
  --pv-rail: #efece3;
  --pv-surface: #ffffff;
  --pv-border: #e2ded3;
  --pv-accent: #0c6b78;
  --pv-ink: #c8c2b2;
  display: flex;
  flex-direction: column;
  height: 80px;
  border-radius: var(--r-btn);
  border: 1px solid var(--border);
  overflow: hidden;
  background: var(--pv-bg);
}

.theme-preview.tp-dark {
  --pv-bg: #0f1113;
  --pv-rail: #171a1d;
  --pv-surface: #171a1d;
  --pv-border: #2a2f37;
  --pv-accent: #38d2c6;
  --pv-ink: #4b5262;
}

.tp-split {
  display: grid;
  grid-template-columns: 1fr 1fr;
  height: 100%;
}

.tp-half {
  display: flex;
  flex-direction: column;
  overflow: hidden;
  background: var(--pv-bg);
}

.tp-half-light {
  --pv-bg: #f6f4ee;
  --pv-rail: #efece3;
  --pv-surface: #ffffff;
  --pv-border: #e2ded3;
  --pv-accent: #0c6b78;
  --pv-ink: #c8c2b2;
  border-right: 1px solid var(--border);
}

.tp-half-dark {
  --pv-bg: #0f1113;
  --pv-rail: #171a1d;
  --pv-surface: #171a1d;
  --pv-border: #2a2f37;
  --pv-accent: #38d2c6;
  --pv-ink: #4b5262;
}

.tp-bar {
  height: 12px;
  flex: 0 0 auto;
  display: flex;
  align-items: center;
  gap: 3px;
  padding: 0 6px;
  background: var(--pv-surface);
  border-bottom: 1px solid var(--pv-border);
}

.tp-bar i {
  width: 4px;
  height: 4px;
  border-radius: 50%;
  background: var(--pv-ink);
  display: block;
}

.tp-body {
  flex: 1;
  min-height: 0;
  display: flex;
}

.tp-rail {
  width: 24%;
  padding: 6px 4px;
  background: var(--pv-rail);
  border-right: 1px solid var(--pv-border);
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.tp-rail-dot {
  width: 100%;
  height: 4px;
  border-radius: 2px;
  background: var(--pv-accent);
  opacity: 0.9;
}

.tp-main {
  flex: 1;
  padding: 7px;
  display: flex;
  flex-direction: column;
  gap: 5px;
  background: var(--pv-bg);
}

.tp-accent {
  width: 44%;
  height: 5px;
  border-radius: 3px;
  background: var(--pv-accent);
}

.tp-card {
  flex: 1;
  padding: 5px 6px;
  border-radius: 5px;
  background: var(--pv-surface);
  border: 1px solid var(--pv-border);
  display: flex;
  flex-direction: column;
  justify-content: center;
  gap: 4px;
}

.tp-line {
  height: 4px;
  width: 82%;
  border-radius: 2px;
  background: var(--pv-ink);
}

.tp-line.short {
  width: 54%;
}

/* 信息密度微缩线条示意图 */
.density-preview {
  display: flex;
  flex-direction: column;
  justify-content: center;
  height: 80px;
  border-radius: var(--r-btn);
  border: 1px solid var(--border);
  background: var(--bg-app);
}

.density-preview.dp-comfortable {
  gap: 8px;
  padding: 10px 12px;
}

.density-preview.dp-compact {
  gap: 4px;
  padding: 7px 12px;
}

.dp-row {
  display: flex;
  align-items: center;
  gap: 7px;
  padding: 0 7px;
  border-radius: 4px;
  background: var(--bg-surface);
  border: 1px solid var(--border);
}

.dp-comfortable .dp-row {
  height: 14px;
}

.dp-compact .dp-row {
  height: 11px;
}

.dp-dot {
  width: 5px;
  height: 5px;
  border-radius: 50%;
  background: var(--accent);
  flex: 0 0 auto;
}

.dp-bar {
  height: 4px;
  border-radius: 2px;
  background: var(--border-strong);
}

.dp-bar.long {
  width: 72%;
}

.dp-bar.mid {
  width: 52%;
}

.dp-bar.short {
  width: 40%;
}

.kv {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  padding: 12px 0;
  border-bottom: 1px solid var(--border);
  font-size: var(--fs-md);
  color: var(--text-2);
}

.kv:last-child {
  border-bottom: 0;
}

/* 数据目录：名称 | 路径 | 操作 三列，每行的列都对齐 */
.dir-card {
  padding: 4px var(--sp-5);
}

.dir-row {
  display: grid;
  grid-template-columns: 104px minmax(0, 1fr) auto;
  align-items: center;
  column-gap: 20px;
  row-gap: 8px;
  padding: 14px 0;
  border-bottom: 1px solid var(--border);
  font-size: var(--fs-md);
}

.dir-row:last-child {
  border-bottom: 0;
}

.dir-label {
  color: var(--text-2);
  white-space: nowrap;
}

.dir-path {
  min-width: 0;
  color: var(--text-1);
  line-height: 1.6;
  text-align: left;
  overflow-wrap: anywhere;
}

.dir-path.mono {
  font-size: var(--fs-sm);
}

.dir-path.muted {
  color: var(--text-3);
}

.dir-actions {
  display: inline-flex;
  align-items: center;
  justify-content: flex-end;
  gap: 8px;
}

.dir-actions :deep(.el-button + .el-button) {
  margin-left: 0;
}

/* 窄了：操作挪到路径下面，仍然和路径左对齐 */
@media (max-width: 860px) {
  .dir-row {
    grid-template-columns: 104px minmax(0, 1fr);
  }

  .dir-actions {
    grid-column: 2;
    justify-content: flex-start;
  }
}

.kv-actions {
  display: inline-flex;
  align-items: center;
  flex-wrap: wrap;
  justify-content: flex-end;
  gap: 8px;
}

.kv-status {
  display: inline-flex;
  align-items: center;
  flex-wrap: wrap;
  justify-content: flex-end;
  gap: 8px;
  min-width: 0;
}

.kv-status .mono {
  min-width: 0;
  overflow-wrap: anywhere;
}

.kv.keys {
  font-size: var(--fs-md);
}

.kbd-group {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  flex: 0 0 auto;
}

.plus {
  color: var(--text-3);
  font-size: var(--fs-xs);
}

.warn-line {
  display: flex;
  align-items: center;
  gap: 8px;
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

.section-intro.vc-head {
  display: flex;
  flex-direction: row;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 12px;
}

.vc-head-txt {
  display: flex;
  flex-direction: column;
  gap: 4px;
  min-width: 0;
  flex: 1 1 240px;
}

.vc-head-actions {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  flex: 0 0 auto;
}

.vc-head-actions :deep(.el-button > span),
.vc-empty-actions :deep(.el-button > span),
.vc-row-ops :deep(.el-button > span) {
  display: inline-flex;
  align-items: center;
  gap: 4px;
}

.vc-notice {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
  padding: 12px 14px;
  margin-top: 12px;
  border-radius: var(--r-btn);
  background: var(--bg-app);
  border: 1px solid var(--border);
  color: var(--text-2);
  font-size: var(--fs-sm);
  line-height: 1.6;
}

.vc-empty {
  display: flex;
  flex-direction: column;
  align-items: center;
  text-align: center;
  padding: 28px 20px;
  gap: 8px;
}

.vc-empty-ico {
  width: 44px;
  height: 44px;
  display: grid;
  place-items: center;
  border-radius: 50%;
  background: var(--accent-weak);
  color: var(--accent);
}

.vc-empty h4 {
  margin: 2px 0 0;
  font-size: var(--fs-emph);
  color: var(--text-1);
}

.vc-empty p {
  margin: 0;
  max-width: 480px;
  font-size: var(--fs-sm);
  line-height: 1.65;
}

.vc-empty-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-top: 6px;
}

.vc-list {
  display: flex;
  flex-direction: column;
  margin-top: 4px;
}

.vc-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 10px 14px;
  padding: 13px 0;
  border-bottom: 1px solid var(--border);
}

.vc-row:last-child {
  border-bottom: 0;
  padding-bottom: 4px;
}

.vc-row-main {
  display: flex;
  flex-direction: column;
  gap: 4px;
  min-width: 0;
  flex: 1 1 240px;
}

.vc-row-title {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
}

.vc-row-title b {
  font-size: var(--fs-md);
  color: var(--text-1);
}

.vc-row-sub {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 5px;
  font-size: var(--fs-xs);
  white-space: nowrap;
}

.vc-row-ops {
  display: inline-flex;
  align-items: center;
  flex-wrap: nowrap;
  flex: 0 0 auto;
  gap: 4px;
}

.vc-row-ops :deep(.el-button + .el-button) {
  margin-left: 0;
}

.voice-opt {
  display: inline-flex;
  align-items: center;
  justify-content: space-between;
  width: 100%;
  gap: 8px;
}

.voice-opt-clone {
  font-size: 11px;
  padding: 0 6px;
  line-height: 18px;
  border-radius: var(--r-chip);
  background: var(--accent-weak);
  color: var(--accent);
  font-weight: 600;
}
</style>
