<script setup lang="ts">
/** 设置页：三栏（分组导航 → 列表 → 详情），学 Cherry Studio。
 *  要点：Provider / Key / 能力 这种枯燥内容，也要做成可搜索、可就地校验的流程。 */
import { computed, onMounted, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { ElLoading, ElMessage, ElMessageBox } from 'element-plus'

import type { ClonedVoice, ExerciseStylePreset, ScriptStylePreset } from '@/api/client'

import AppIcon from '@/components/AppIcon.vue'
import MetaLine from '@/components/MetaLine.vue'
import StatusDot from '@/components/StatusDot.vue'
import TextVisionPanel from '@/components/TextVisionPanel.vue'
import TtsConfigPanel from '@/components/TtsConfigPanel.vue'
import VoiceCloneDialog from '@/components/VoiceCloneDialog.vue'
import VoicePreviewButton from '@/components/VoicePreviewButton.vue'
import { API_BASE } from '@/api/client'
import { normalizeVoiceInput, voiceDisplayName } from '@/lib/voices'
import { SCRIPT_STYLE_OPTIONS, scriptStyleLabel } from '@/lib/scriptStyle'
import { EXERCISE_STYLE_OPTIONS, exerciseStyleLabel, exerciseStylePrompt } from '@/lib/exerciseStyle'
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

const route = useRoute()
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

/* 模型服务按功能解耦为 4 个独立模块：文本与视觉、语音合成、我的声音、讲稿风格 */
const providerItems = computed<SettingItem[]>(() => {
  const tp = providers.textProvider
  const vp = providers.visionProvider
  const splitVision = Boolean(tp && vp && vp.id !== tp.id)
  const textHint = tp
    ? tp.keySet
      ? splitVision
        ? `文本 ${tp.name} · 视觉 ${vp?.name ?? '未选'}`
        : `${tp.name} · ${tp.textModel || '未选模型'}`
      : `${tp.name} · 未配置 Key`
    : '未配置文本模型'
  const textStatus: SettingItem['status'] = tp?.keySet ? (providers.hasVision ? 'done' : 'pending') : 'failed'

  const shortProviderName = (name: string) => name.replace(/\s*[（(][^）)]*[）)]\s*/g, '').trim() || name
  const ttsHint = providers.ttsReady
    ? providers.ttsActiveSummary || providers.ttsActiveName
    : providers.ttsProvider
      ? `${shortProviderName(providers.ttsProvider.name)} · 未配置 Key`
      : '未配置语音合成'

  return [
    {
      id: 'text-vision',
      name: '文本与视觉',
      hint: textHint,
      status: textStatus,
    },
    {
      id: 'tts',
      name: '语音合成',
      hint: ttsHint,
      status: providers.ttsReady ? 'done' : 'failed',
    },
    {
      id: 'voice-clone',
      name: '我的声音',
      hint: providers.clonedVoices.length
        ? `已复刻 ${providers.clonedVoices.length} 个音色`
        : '未录制',
      status: providers.clonedVoices.length ? 'done' : 'pending',
    },
    {
      id: 'script-style',
      name: '讲稿风格',
      hint: `${scriptStyleLabel(providers.scriptStyle.preset)}${providers.scriptStyle.customPrompt ? ' · 已配统一提示词' : ''}`,
    },
    {
      id: 'exercise-style',
      name: '出题风格',
      hint: `${exerciseStyleLabel(providers.exerciseStyle.preset)}${providers.exerciseStyle.customPrompt ? ' · 已配自定义要求' : ''}`,
    },
    {
      id: 'batch-concurrency',
      name: '批量生成',
      hint: `同时运行 ${providers.batchConcurrency} 章`,
    },
  ]
})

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
const activeItem = ref('text-vision')
watch(activeItem, (id) => {
  if (id === 'about-version') updater.ensureCheckedSoon()
})
const cloneOpen = ref(false)
const deletingVoiceId = ref('')

/** 支持通过 `/settings?item=tts` 等直达指定配置项（兼容旧的 `item=roles` → `tts`） */
watch(
  () => route.query.item,
  (raw) => {
    const q = typeof raw === 'string' ? raw : ''
    if (!q) return
    const mapped = q === 'roles' ? 'tts' : q
    for (const cat of categories.value) {
      if (cat.items.some((it) => it.id === mapped)) {
        activeCategory.value = cat.id
        activeItem.value = mapped
        return
      }
    }
  },
  { immediate: true },
)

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
    if (cat === 'provider' && (item === 'voice-clone' || item === 'tts') && eng === 'qwen' && ready && !providers.clonedVoicesSynced) {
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

const exerciseStylePreset = ref<ExerciseStylePreset>(providers.exerciseStyle.preset)
const exerciseCustomDraft = ref(providers.exerciseStyle.customPrompt)
const savingExerciseStyle = ref(false)
const currentExerciseStyleDesc = computed(
  () => EXERCISE_STYLE_OPTIONS.find((o) => o.value === exerciseStylePreset.value)?.desc ?? '',
)
const exerciseStyleDirty = computed(
  () =>
    exerciseStylePreset.value !== providers.exerciseStyle.preset ||
    exerciseCustomDraft.value.trim() !== providers.exerciseStyle.customPrompt.trim(),
)

watch(
  () => providers.exerciseStyle,
  (val) => {
    exerciseStylePreset.value = val.preset
    exerciseCustomDraft.value = val.customPrompt
  },
  { deep: true },
)

function onExercisePresetChange(val: ExerciseStylePreset) {
  const prevDefault = exerciseStylePrompt(exerciseStylePreset.value).trim()
  const cur = exerciseCustomDraft.value.trim()
  exerciseStylePreset.value = val
  // 仅当自定义栏里还是旧预设默认文案时清空，保留教师手写的额外命题要求
  if (cur && cur === prevDefault) {
    exerciseCustomDraft.value = ''
  }
}

async function saveExerciseStyle() {
  savingExerciseStyle.value = true
  const ok = await providers.setExerciseStyle(exerciseStylePreset.value, exerciseCustomDraft.value)
  savingExerciseStyle.value = false
  if (ok) ElMessage.success('默认出题风格已保存，后续出题将自动应用（也可在出题面板临时修改）')
  else ElMessage.error('保存失败')
}

async function clearExerciseCustomStyle() {
  exerciseCustomDraft.value = ''
  if (providers.exerciseStyle.customPrompt) {
    await saveExerciseStyle()
  }
}

const BATCH_CONCURRENCY_OPTIONS = [
  { value: 1, label: '1 章', desc: '顺序逐章执行，CPU 与内存占用最低，适合低配电脑或易触发接口限流时' },
  { value: 2, label: '2 章', desc: '默认推荐 · 兼顾速度与稳定性，适合绝大多数笔记本与台式机' },
  { value: 3, label: '3 章', desc: '加速整课批量生成，建议 16 GB 及以上内存且接口额度充足' },
  { value: 4, label: '4 章', desc: '最高并发，同时渲染画面与合成视频占用较高，请留意 API 速率限制' },
] as const

const savingConcurrency = ref(false)
const currentConcurrencyDesc = computed(
  () => BATCH_CONCURRENCY_OPTIONS.find((o) => o.value === providers.batchConcurrency)?.desc ?? '',
)

async function onBatchConcurrencyChange(val: number) {
  if (val === providers.batchConcurrency || savingConcurrency.value) return
  const prev = providers.batchConcurrency
  savingConcurrency.value = true
  const ok = await providers.setBatchConcurrency(val)
  savingConcurrency.value = false
  if (ok) {
    const hasQueued = live.jobs.some((j) => j.status === 'queued')
    ElMessage.success(
      val > prev && hasQueued
        ? `批量并发上限已调至 ${val} 章，排队任务将自动补位启动`
        : `批量并发上限已设为 ${val} 章`,
    )
  } else {
    ElMessage.error('保存失败，请确认本机服务已连接')
  }
}

const modKey = isMac ? '⌘' : 'Ctrl'
const globalShortcuts = [
  { k: [modKey, 'K'], what: '搜索页面、课程、课件页' },
  { k: [modKey, 'J'], what: '打开本页 AI 助手 / 自由提问' },
  { k: [modKey, '1~4'], what: '切换一级页面（课程 / 自由提问 / 任务 / 设置）' },
  { k: [modKey, ','], what: '打开设置' },
]
const editorShortcuts = [
  { k: ['← →'], what: '切换上一页、下一页' },
  { k: [modKey, 'S'], what: '保存讲稿' },
  { k: [modKey, isMac ? '↩' : 'Enter'], what: '重新合成本页音视频' },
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
      <div class="rail-body" data-scroll-key="settings-rail">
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
            <span v-if="c.id === 'about' && updater.showBadge" class="rail-upd-pill">新</span>
          </button>
        </template>
      </div>
    </aside>

    <!-- ② 列表 -->
    <aside v-if="(currentCategory?.items.length ?? 0) > 1" class="list">
      <div class="list-head">{{ currentCategory?.label }}</div>
      <div class="list-scroll" data-scroll-key="settings-list">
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
          <!-- 模型服务：文本与视觉、语音合成彻底分离 -->
          <template v-if="activeCategory === 'provider'">
            <TextVisionPanel v-if="activeItem === 'text-vision'" title="" :show-exercise-thinking="true" />

            <TtsConfigPanel
              v-else-if="activeItem === 'tts'"
              :show-clone-shortcut="true"
              @open-clone="cloneOpen = true"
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
                    声音复刻当前使用阿里云百炼千问语音服务。请先在左侧「语音合成」中选用阿里云百炼并配置有效 API Key。
                  </span>
                  <el-button size="small" plain @click="activeItem = 'tts'">前往语音合成</el-button>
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

            <!-- 默认出题风格与自定义命题要求 -->
            <template v-else-if="activeItem === 'exercise-style'">
              <div class="setting-card card">
                <div class="section-intro row-intro">
                  <b>默认出题风格与自定义命题要求</b>
                  <span>控制全课默认出题偏向与难度，仍可在「习题」出题面板中按需临时修改</span>
                </div>
                <div class="form-row">
                  <label>命题风格</label>
                  <div class="ctrl style-preset-ctrl">
                    <el-radio-group
                      :model-value="exerciseStylePreset"
                      size="small"
                      class="thinking-group"
                      @update:model-value="(v: unknown) => onExercisePresetChange(v as ExerciseStylePreset)"
                    >
                      <el-radio-button v-for="opt in EXERCISE_STYLE_OPTIONS" :key="opt.value" :value="opt.value">
                        {{ opt.label }}
                      </el-radio-button>
                    </el-radio-group>
                    <span class="muted">{{ currentExerciseStyleDesc }}</span>
                  </div>
                </div>
                <div class="form-row">
                  <label>命题要求</label>
                  <div class="ctrl style-prompt-ctrl">
                    <el-input
                      v-model="exerciseCustomDraft"
                      type="textarea"
                      :rows="5"
                      maxlength="1500"
                      show-word-limit
                      resize="vertical"
                      placeholder="可选：写下你的命题偏好作为出题提示词（如「尽量结合工程实用案例、少考纯概念背诵」「面向研究生提高难度，偏原理推导和边界分析」）。留空则仅使用上方预设。"
                    />
                    <div class="style-actions">
                      <el-button type="primary" size="small" :loading="savingExerciseStyle" :disabled="!exerciseStyleDirty" @click="saveExerciseStyle">
                        保存默认
                      </el-button>
                      <el-button v-if="exerciseCustomDraft" size="small" :disabled="savingExerciseStyle" @click="clearExerciseCustomStyle">
                        清空自定义
                      </el-button>
                      <span class="muted">系统仍会严格保留标准题库格式、题干自包含与学习通导出规范</span>
                    </div>
                  </div>
                </div>
              </div>
            </template>

            <!-- 批量生成并发章数 -->
            <template v-else-if="activeItem === 'batch-concurrency'">
              <div class="setting-card card">
                <div class="section-intro row-intro">
                  <b>批量生成并发章数</b>
                  <span>控制批量生成讲义、音频、视频时同时执行的章节数量，超出后自动排队依次补位</span>
                </div>
                <div class="form-row concurrency-row">
                  <label>并发上限</label>
                  <div class="ctrl concurrency-ctrl">
                    <div class="concurrency-seg" role="radiogroup" aria-label="批量生成并发章数">
                      <button
                        v-for="opt in BATCH_CONCURRENCY_OPTIONS"
                        :key="opt.value"
                        type="button"
                        role="radio"
                        class="cseg-btn num"
                        :class="{ on: providers.batchConcurrency === opt.value }"
                        :aria-checked="providers.batchConcurrency === opt.value"
                        :disabled="savingConcurrency"
                        @click="onBatchConcurrencyChange(opt.value)"
                      >
                        {{ opt.label }}
                      </button>
                    </div>
                    <span class="concurrency-desc">{{ currentConcurrencyDesc }}</span>
                  </div>
                </div>
                <p class="concurrency-foot">
                  切换即时生效：调大上限立即启动排队章节，调小上限待当前任务完成后按新上限调度
                </p>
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
                <span class="dir-label">课件输入目录</span>
                <span class="dir-path" :class="live.health?.roots?.data ? 'mono' : 'muted'">{{ live.health?.roots?.data ?? '本机服务未连接' }}</span>
              </div>
              <div class="dir-row">
                <span class="dir-label">中间文件目录</span>
                <span class="dir-path" :class="live.health?.roots?.work ? 'mono' : 'muted'">{{ live.health?.roots?.work ?? '本机服务未连接' }}</span>
              </div>
              <div class="dir-row">
                <span class="dir-label">工作区统计</span>
                <span v-if="live.health?.workspace" class="dir-path mono">
                  导入 {{ live.health.workspace.importedFiles }} 份课件 · 产物 {{ live.health.workspace.generatedChapters }} 章 ·
                  课程 {{ live.health.workspace.catalogCourses }} 门 / {{ live.health.workspace.catalogChapters }} 章
                </span>
                <span v-else class="dir-path muted">本机服务未连接</span>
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
                <span>控制全局左侧导航栏显隐与初始设置向导</span>
              </div>
              <div class="kv">
                <span>左侧导航</span>
                <el-switch :model-value="railOn" size="small" @update:model-value="toggleRail" />
              </div>
              <div class="kv">
                <span>初始设置向导</span>
                <el-button size="small" @click="$router.push('/setup')">重新打开引导</el-button>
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
                <b>课件与讲稿快捷键</b>
                <span>在课件预览与讲稿编辑器中翻页、保存与触发合成</span>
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
                      :loading="updater.status === 'installing'"
                      @click="updater.status === 'ready' ? updater.requestInstall() : (updater.dialogOpen = true)"
                    >
                      {{
                        updater.status === 'installing'
                          ? '正在重启安装…'
                          : updater.status === 'ready'
                            ? `重启安装 v${updater.version}`
                            : `发现新版本 v${updater.version}`
                      }}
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

.rail-upd-pill {
  margin-left: auto;
  padding: 0 6px;
  border-radius: 999px;
  background: #e11d48;
  color: #fff;
  font-size: 11px;
  font-weight: 600;
  line-height: 17px;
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

.list-head {
  flex: 0 0 auto;
  min-height: var(--h-topbar);
  display: flex;
  align-items: center;
  padding: 0 16px;
  border-bottom: 1px solid var(--border);
  font-size: var(--fs-sm);
  font-weight: 600;
  color: var(--text-2);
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
  background: var(--bg-elevated);
  border-color: var(--border-strong);
}

.list-item.on .li-main b {
  color: var(--text-1);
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
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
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

.concurrency-row {
  border-bottom: 0;
  padding-bottom: 14px;
}

.concurrency-ctrl {
  flex-direction: column;
  align-items: flex-start;
  gap: 8px;
}

.concurrency-seg {
  display: inline-grid;
  grid-template-columns: repeat(4, minmax(66px, 1fr));
  gap: 3px;
  padding: 3px;
  border: 1px solid var(--border);
  border-radius: var(--r-btn);
  background: var(--bg-subtle);
}

.cseg-btn {
  height: 28px;
  padding: 0 12px;
  border: 1px solid transparent;
  border-radius: var(--r-chip);
  background: transparent;
  color: var(--text-2);
  font-size: var(--fs-sm);
  font-weight: 500;
  cursor: pointer;
  user-select: none;
  white-space: nowrap;
  transition: background-color var(--dur-fast), color var(--dur-fast), border-color var(--dur-fast), box-shadow var(--dur-fast);
}

.cseg-btn:hover:not(:disabled):not(.on) {
  color: var(--text-1);
}

.cseg-btn.on {
  background: var(--bg-surface);
  border-color: color-mix(in srgb, var(--accent) 42%, var(--border-strong));
  color: var(--accent);
  font-weight: 600;
  box-shadow: 0 1px 2px rgba(24, 26, 24, 0.08);
}

.cseg-btn:disabled {
  opacity: 0.65;
  cursor: wait;
}

.concurrency-desc {
  color: var(--text-2);
  font-size: var(--fs-sm);
  line-height: 1.5;
}

.concurrency-foot {
  margin: 0;
  padding: 12px 0 8px;
  border-top: 1px solid var(--border);
  color: var(--text-3);
  font-size: var(--fs-xs);
  line-height: 1.55;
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

.ex-chip-bar {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-bottom: 6px;
}

.ex-prompt-chip {
  padding: 2px 9px;
  border: 1px solid var(--border);
  border-radius: var(--r-pill);
  background: var(--bg-subtle);
  color: var(--text-2);
  font-size: var(--fs-xs);
  cursor: pointer;
  transition: border-color var(--dur-fast), color var(--dur-fast), background-color var(--dur-fast);
}

.ex-prompt-chip:hover {
  border-color: var(--accent);
  color: var(--accent);
  background: var(--accent-soft);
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
