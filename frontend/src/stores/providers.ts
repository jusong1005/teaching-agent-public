import { defineStore } from 'pinia'

import {
  api,
  ApiError,
  type ClonedVoice,
  type ExerciseStyle,
  type ExerciseStylePreset,
  type ProviderSettings,
  type ProviderTestPart,
  type ProviderTestScope,
  type ScriptStyle,
  type ScriptStylePreset,
  type TaskThinking,
  type TaskThinkingMode,
} from '@/api/client'
import { normalizeExercisePreset } from '@/lib/exerciseStyle'
import {
  localStamp,
  providerFromPreset,
  providerPresets,
  testSummary,
  type ProviderConfig,
  type ProviderPreset,
  type ProviderTestParts,
} from '@/config/providers'
import {
  EDGE_PROVIDER_ID,
  ENGINE_DEFAULT_VOICE,
  ENGINE_VOICES,
  TTS_ENGINE_MODELS,
  TTS_ENGINE_NAMES,
  normalizeVoiceInput,
  openaiDefaultVoiceFor,
  openaiVoicesFor,
  pickVoice,
  setClonedVoiceNames,
  ttsEngineOf,
  voiceEngine,
  type TtsEngine,
  type Voice,
} from '@/lib/voices'

const STORE_KEY = 'ta.providers'
let pushQueue: Promise<unknown> = Promise.resolve()

/** 本地只留界面自己的状态（预设、启用、测试结果）与尾号；Key 在后端 */
type Roles = { text: string; vision: string; tts: string }

type PersistedShape = {
  items: Omit<ProviderConfig, 'keySet'>[]
  /** 老版本存的没有 tts */
  roles: Partial<Roles>
  /** 各语音合成引擎的默认音色 */
  defaultVoices?: Partial<Record<TtsEngine, string>>
  /** 专属复刻音色缓存 */
  clonedVoices?: ClonedVoice[]
  /** 统一讲稿风格与自定义提示词 */
  scriptStyle?: Partial<ScriptStyle>
  /** 默认出题风格与自定义命题要求 */
  exerciseStyle?: Partial<ExerciseStyle>
  /** 批量生成并发章数（1～4） */
  batchConcurrency?: number
}

function clampConcurrency(raw: unknown): number {
  const n = Number(raw)
  if (!Number.isFinite(n)) return 2
  return Math.max(1, Math.min(4, Math.round(n)))
}

let seq = 1
const newId = () => `p-${Date.now().toString(36)}-${seq++}`

export interface ScopedTestOutcome {
  ok: boolean
  tone: 'ok' | 'warn' | 'bad'
  text: string
  latencyMs?: number
}

/** 第一次打开时的默认状态：预置 DeepSeek（文本与视觉推荐）与阿里云百炼（语音合成推荐），均未填 Key */
function firstRunItems(): ProviderConfig[] {
  const deepseek = { ...providerFromPreset('deepseek', 'p-deepseek'), isDefault: true }
  const dashscope = providerFromPreset('dashscope', 'p-dashscope')
  return [deepseek, dashscope]
}

function messageOf(error: unknown): string {
  if (error instanceof ApiError) return error.status ? error.message : '本机服务未连接'
  return error instanceof Error ? error.message : String(error)
}

/**
 * 服务商与密钥：用户可以接自己的服务商、填自己的 Key，并决定文本任务、读图任务、语音合成各用哪家。
 *
 * Key 的去向：界面提交给**本机后端**一次，后端用 Windows 账户加密后存进本机状态库，
 * 生成任务从那里取。界面这边不保留明文——提交完就丢，之后只知道尾号。
 * 以前 Key 只活在这个页面的内存里，后端根本拿不到，于是"配好了却生成不了"。
 */
export const useProviderStore = defineStore('providers', {
  state: () => ({
    items: firstRunItems(),
    /** 模型分工：文本与视觉默认推荐 DeepSeek，语音合成默认推荐阿里云百炼（千问 3.1） */
    roles: { text: 'p-deepseek', vision: 'p-deepseek', tts: 'p-dashscope' } as Roles,
    /** 出题的思考设置（以后端为准） */
    taskThinking: { exercise: 'inherit' } as TaskThinking,
    /** 各语音合成引擎的默认音色（老师设置过的优先，切换服务商时各自保留） */
    defaultVoices: { ...ENGINE_DEFAULT_VOICE } as Record<TtsEngine, string>,
    /** 专属复刻音色列表（以后端为准） */
    clonedVoices: [] as ClonedVoice[],
    /** 本会话是否已向百炼同步过云端复刻音色 */
    clonedVoicesSynced: false,
    /** 正在同步云端复刻音色 */
    syncingClones: false,
    /** 统一讲稿风格与自定义提示词（以后端为准） */
    scriptStyle: { preset: 'natural', customPrompt: '' } as ScriptStyle,
    /** 默认出题风格与自定义命题要求（以后端为准） */
    exerciseStyle: { preset: 'standard', customPrompt: '' } as ExerciseStyle,
    /** 批量生成并发章数（1～4，默认 2，以后端为准） */
    batchConcurrency: 2 as number,
    presets: providerPresets as ProviderPreset[],
    testing: '' as string,
    testingScope: '' as ProviderTestScope | '',
    /** 每个服务商通过 GET /models 拉取到的该 Key 全部可用模型（仅会话内存缓存） */
    remoteModels: {} as Record<string, string[]>,
    /** 正在拉取模型列表的服务商状态 */
    loadingModels: {} as Record<string, boolean>,
    /** 后端那边能不能存 Key、连没连上 */
    backend: 'unknown' as 'unknown' | 'ok' | 'offline',
    secretStore: 'dpapi' as ProviderSettings['secretStore'],
    /** 最近一次同步失败的原因（空 = 没问题） */
    syncError: '',
  }),

  getters: {
    /** 默认服务商（未显式设置时取第一家用得上的） */
    defaultProvider(state): ProviderConfig | undefined {
      return state.items.find((p) => p.isDefault) ?? state.items.find((p) => p.enabled)
    },
    configured(state): ProviderConfig[] {
      return state.items.filter((p) => p.keySet)
    },
    /** 文本模型是否已配置 Key。若已明确选定文本服务商（如 DeepSeek），必须以该服务商为准，避免仅配了语音 Key 时误判文本就绪。 */
    hasOwnKey(state): boolean {
      const assigned = state.items.find((p) => p.id === state.roles.text)
      if (assigned) return Boolean(assigned.keySet)
      return this.configured.length > 0
    },
    textProvider(state): ProviderConfig | undefined {
      return state.items.find((p) => p.id === state.roles.text)
    },
    visionProvider(state): ProviderConfig | undefined {
      return state.items.find((p) => p.id === state.roles.vision)
    },
    /** 有没有一家能读图的服务商——没有的话那 19% 的页会做不了 */
    hasVision(state): boolean {
      const p = state.items.find((i) => i.id === state.roles.vision)
      return Boolean(p && p.enabled && (p.visionModel || '').trim() && p.keySet)
    },
    /**
     * 文本任务实际用哪家。规则照抄后端 `providers.resolve()`：分配指着的那家没填 Key，
     * 就退到第一家填了 Key 的；一家都没有就是没有（那时什么也发不出去）。
     */
    textInUse(state): ProviderConfig | undefined {
      const assigned = state.items.find((i) => i.id === state.roles.text)
      return assigned?.keySet ? assigned : state.items.find((i) => i.keySet)
    },
    /** 视觉任务实际用哪家：另一家填了 Key 和视觉模型才分流过去，否则和文本任务同一家 */
    visionInUse(): ProviderConfig | undefined {
      const text = this.textInUse
      if (!text) return undefined
      const assigned = this.items.find((i) => i.id === this.roles.vision)
      if (assigned && assigned.id !== text.id && assigned.keySet && (assigned.visionModel || '').trim()) return assigned
      return text
    },
    /** 能做语音合成的服务商（阿里云百炼、DeepSeek，以及填写了语音模型的 OpenAI 兼容服务商） */
    ttsCandidates(state): ProviderConfig[] {
      return state.items.filter((p) => p.enabled && ttsEngineOf(p.baseUrl, p.ttsModel))
    },
    ttsProvider(state): ProviderConfig | undefined {
      return state.items.find((p) => p.id === state.roles.tts)
    },
    /** 分配的那家是哪种语音合成；内置 `builtin:edge` 返回 `edge`，没分配或不支持的是空串 */
    ttsEngine(): TtsEngine | '' {
      if (this.roles.tts === EDGE_PROVIDER_ID) return 'edge'
      return ttsEngineOf(this.ttsProvider?.baseUrl, this.ttsProvider?.ttsModel)
    },
    /** 当前生效语音合成实际调用的底层模型 ID（展示在设置与向导页） */
    ttsActiveModel(): string {
      if (!this.ttsEngine) return ''
      if (this.ttsEngine === 'openai') return (this.ttsProvider?.ttsModel || '').trim() || TTS_ENGINE_MODELS.openai
      return TTS_ENGINE_MODELS[this.ttsEngine]
    },
    ttsReady(): boolean {
      if (this.ttsEngine === 'edge') return true
      if (this.ttsEngine === 'openai') return Boolean(this.ttsProvider?.keySet && (this.ttsProvider?.ttsModel || '').trim())
      return Boolean(this.ttsEngine && this.ttsProvider?.keySet)
    },
    /** 语音合成为什么用不了（空串 = 能用），话照后端 `providers.tts_problem` */
    ttsProblem(): string {
      if (this.ttsEngine === 'edge') return ''
      const p = this.ttsProvider
      if (!p) return '未选择语音合成服务商（可选阿里云百炼、DeepSeek、已配语音模型的兼容服务商，或免费 edge-tts）'
      if (!this.ttsEngine) return `「${p.name}」尚未配置语音合成模型（可在服务商设置中填写兼容 /audio/speech 的模型）`
      if (!p.keySet) return `语音合成服务商「${p.name}」未配置 API Key`
      return ''
    },
    /** 当前生效语音合成服务的简短名称（兼容内置 edge-tts） */
    ttsActiveName(): string {
      if (this.ttsEngine === 'edge') return TTS_ENGINE_NAMES.edge
      return this.ttsProvider?.name || ''
    },
    /** 当前生效语音合成服务的完整描述（兼容内置 edge-tts） */
    ttsActiveSummary(): string {
      if (this.ttsEngine === 'edge') return `${TTS_ENGINE_NAMES.edge} · 免 Key 免费`
      if (this.ttsReady && this.ttsProvider) return this.ttsLabel(this.ttsProvider)
      return ''
    },
    ttsLabel() {
      return (p: ProviderConfig): string => {
        const engine = ttsEngineOf(p.baseUrl, p.ttsModel)
        if (!engine) return p.name
        if (engine === 'openai') return `${p.name} · ${(p.ttsModel || '').trim() || TTS_ENGINE_NAMES.openai}`
        return `${p.name} · ${TTS_ENGINE_NAMES[engine]}`
      }
    },
    /** 指定服务商/引擎可用的音色列表（通用 `/audio/speech` 按服务商推荐排序并保留当前自定义音色） */
    voicesForProvider(state) {
      return (provider?: ProviderConfig | null, engineOverride?: TtsEngine | ''): Voice[] => {
        const engine = engineOverride ?? (provider ? ttsEngineOf(provider.baseUrl, provider.ttsModel) : '')
        if (!engine) return []
        if (engine === 'openai') {
          const recommended = openaiDefaultVoiceFor(provider?.baseUrl, provider?.ttsModel)
          const cur =
            state.defaultVoices.openai &&
            !(state.defaultVoices.openai === ENGINE_DEFAULT_VOICE.openai && recommended !== ENGINE_DEFAULT_VOICE.openai)
              ? state.defaultVoices.openai
              : recommended
          return openaiVoicesFor(provider?.baseUrl, provider?.ttsModel, cur)
        }
        if (engine === 'qwen') {
          const cloned: Voice[] = state.clonedVoices
            .filter((v) => v.status !== 'UNDEPLOYED')
            .map((v) => ({ id: v.id, name: v.name, cloned: true }))
          return [...cloned, ...ENGINE_VOICES.qwen]
        }
        return ENGINE_VOICES[engine]
      }
    },
    /** 当前生效语音合成引擎的音色列表 */
    currentTtsVoices(): Voice[] {
      if (this.ttsEngine === 'edge') return ENGINE_VOICES.edge
      return this.voicesForProvider(this.ttsProvider, this.ttsEngine)
    },
    /** 指定语音合成引擎的默认音色（通用 `/audio/speech` 按服务商自动推导开箱可用音色） */
    defaultVoiceFor(state) {
      return (engine: TtsEngine | '', provider?: Pick<ProviderConfig, 'baseUrl' | 'ttsModel'> | null): string => {
        if (!engine) return pickVoice('', state.defaultVoices.qwen)
        if (engine === 'openai') {
          const target = provider ?? state.items.find((p) => p.id === state.roles.tts)
          const recommended = openaiDefaultVoiceFor(target?.baseUrl, target?.ttsModel)
          const saved = state.defaultVoices.openai
          if (!saved || (saved === ENGINE_DEFAULT_VOICE.openai && recommended !== ENGINE_DEFAULT_VOICE.openai)) {
            return recommended
          }
          return pickVoice('openai', saved)
        }
        return pickVoice(engine, state.defaultVoices[engine])
      }
    },
    /** 当前语音合成引擎的默认音色 */
    defaultVoice(): string {
      return this.defaultVoiceFor(this.ttsEngine, this.ttsProvider)
    },
    maskedKey(state) {
      return (id: string): string => {
        const item = state.items.find((p) => p.id === id)
        if (!item?.keySet) return '未配置'
        return `••••••••${item.keyTail ?? ''}`
      }
    },
  },

  actions: {
    /** 先用本地配置把界面撑起来，再和后端对一遍（后端是 Key 与模型配置的真相） */
    load() {
      const raw = localStorage.getItem(STORE_KEY)
      if (raw) {
        try {
          const parsed = JSON.parse(raw) as PersistedShape
          if (parsed.items?.length) {
            // 有没有 Key 以后端为准：本地这份先一律当作"没有"，同步完再点亮
            this.items = parsed.items.map((p) => ({ ...p, keySet: false }))
            this.roles = { ...this.roles, ...parsed.roles }
          }
          if (Array.isArray(parsed.clonedVoices)) {
            this.clonedVoices = parsed.clonedVoices
            setClonedVoiceNames(this.clonedVoices)
          }
          if (parsed.defaultVoices) {
            this.defaultVoices = {
              qwen: pickVoice('qwen', parsed.defaultVoices.qwen),
              deepseek: pickVoice('deepseek', parsed.defaultVoices.deepseek),
              openai: pickVoice('openai', parsed.defaultVoices.openai),
              edge: pickVoice('edge', parsed.defaultVoices.edge),
            }
          }
          if (parsed.scriptStyle) {
            const p = parsed.scriptStyle.preset
            this.scriptStyle = {
              preset: p === 'concise' || p === 'conversational' ? p : 'natural',
              customPrompt: String(parsed.scriptStyle.customPrompt ?? ''),
            }
          }
          if (parsed.exerciseStyle) {
            this.exerciseStyle = {
              preset: normalizeExercisePreset(parsed.exerciseStyle.preset),
              customPrompt: String(parsed.exerciseStyle.customPrompt ?? ''),
            }
          }
          if (parsed.batchConcurrency !== undefined) {
            this.batchConcurrency = clampConcurrency(parsed.batchConcurrency)
          }
        } catch {
          /* 坏掉的本地配置直接忽略 */
        }
      }
      void this.syncFromBackend()
    },

    /** 把后端保存的服务商同步进来。后端（agent.db）是唯一真相，不把旧 localStorage 残留反推回全新数据目录。 */
    async syncFromBackend() {
      try {
        const saved = await api.providers()
        this.backend = 'ok'
        this.secretStore = saved.secretStore
        if (!saved.providers.length) {
          // 全新空数据目录（卸载重装或清数据后）：清掉旧 WebView2 localStorage 残留，以干净默认预设初始化
          if (saved.setupDone === false) {
            this.items = firstRunItems()
            this.roles = { text: 'p-deepseek', vision: 'p-deepseek', tts: 'p-dashscope' }
            this.taskThinking = { exercise: 'inherit' }
            this.defaultVoices = { ...ENGINE_DEFAULT_VOICE }
            this.clonedVoices = []
            setClonedVoiceNames([])
            this.scriptStyle = { preset: 'natural', customPrompt: '' }
            this.exerciseStyle = { preset: 'standard', customPrompt: '' }
            this.batchConcurrency = 2
            try {
              localStorage.removeItem(STORE_KEY)
            } catch {
              /* 忽略存储受限 */
            }
          }
          await this.push()
          return
        }
        this.apply(saved)
      } catch (error) {
        this.backend = 'offline'
        this.syncError = messageOf(error)
      }
    },

    /** 用后端的回答更新界面：以后端列表为准，剪掉旧 localStorage 里已不存在的残留项 */
    apply(saved: ProviderSettings) {
      this.secretStore = saved.secretStore
      const known = new Map(this.items.map((p) => [p.id, p]))
      const nextItems: ProviderConfig[] = []
      for (const s of saved.providers) {
        const local = known.get(s.id)
        if (local) {
          Object.assign(local, {
            name: s.name || local.name,
            baseUrl: s.baseUrl,
            textModel: s.textModel,
            visionModel: s.visionModel,
            ttsModel: s.ttsModel ?? local.ttsModel ?? '',
            thinking: s.thinking,
            keySet: s.hasKey,
            keyTail: s.keyTail || undefined,
          })
          nextItems.push(local)
        } else {
          nextItems.push({
            id: s.id,
            presetId: 'custom',
            name: s.name,
            baseUrl: s.baseUrl,
            textModel: s.textModel,
            visionModel: s.visionModel,
            ttsModel: s.ttsModel ?? '',
            thinking: s.thinking,
            keySet: s.hasKey,
            keyTail: s.keyTail || undefined,
            enabled: true,
            isDefault: false,
            status: 'untested',
            createdAt: localStamp(),
          })
        }
      }
      this.items = nextItems
      if (saved.roles.text) this.roles.text = saved.roles.text
      if (saved.roles.vision) this.roles.vision = saved.roles.vision
      if (saved.taskThinking) this.taskThinking = { ...this.taskThinking, ...saved.taskThinking }
      if (Array.isArray(saved.clonedVoices)) {
        this.clonedVoices = saved.clonedVoices
        setClonedVoiceNames(this.clonedVoices)
      }
      if (saved.defaultVoices) {
        this.defaultVoices = {
          qwen: pickVoice('qwen', saved.defaultVoices.qwen),
          deepseek: pickVoice('deepseek', saved.defaultVoices.deepseek),
          openai: pickVoice('openai', saved.defaultVoices.openai),
          edge: pickVoice('edge', saved.defaultVoices.edge),
        }
      }
      if (saved.scriptStyle) {
        const p = saved.scriptStyle.preset
        this.scriptStyle = {
          preset: p === 'concise' || p === 'conversational' ? p : 'natural',
          customPrompt: String(saved.scriptStyle.customPrompt ?? ''),
        }
      }
      if (saved.exerciseStyle) {
        this.exerciseStyle = {
          preset: normalizeExercisePreset(saved.exerciseStyle.preset),
          customPrompt: String(saved.exerciseStyle.customPrompt ?? ''),
        }
      }
      if (saved.batchConcurrency !== undefined) {
        this.batchConcurrency = clampConcurrency(saved.batchConcurrency)
      }
      const ttsAssignedValid = (pid?: string) =>
        pid === EDGE_PROVIDER_ID ||
        Boolean(pid && this.items.some((p) => p.id === pid && p.enabled && Boolean(ttsEngineOf(p.baseUrl, p.ttsModel))))
      if (saved.roles.tts && ttsAssignedValid(saved.roles.tts)) {
        // 只要当前选中的语音服务商依然存在且具备语音能力，无论是否已填 Key 都保留用户的明确选择，不偷偷切走
        this.roles.tts = saved.roles.tts
      } else {
        // 仅当后端未指定或所指服务商已删除/不支持语音时，按优先级回落：已有 Key 的百炼 → DeepSeek → 兼容服务商 → 任意候选
        const withKey = (engine: Exclude<TtsEngine, 'edge'>) =>
          this.items.find((p) => p.enabled && p.keySet && ttsEngineOf(p.baseUrl, p.ttsModel) === engine)
        const byEngine = (engine: Exclude<TtsEngine, 'edge'>) =>
          this.items.find((p) => p.enabled && ttsEngineOf(p.baseUrl, p.ttsModel) === engine)
        const picked =
          withKey('qwen') ??
          withKey('deepseek') ??
          withKey('openai') ??
          byEngine('qwen') ??
          byEngine('deepseek') ??
          byEngine('openai')
        this.roles.tts = picked?.id ?? (saved.roles.tts || '')
        if (picked && picked.id !== saved.roles.tts) void this.push()
      }
      this.persistLocal()
    },

    /** 把服务商的非机密信息交给后端（串行排队，避免快速连续修改乱序覆写） */
    push(): Promise<boolean> {
      const run = async (): Promise<boolean> => {
        try {
          const saved = await api.saveProviders({
            providers: this.items.map((p) => ({
              id: p.id,
              name: p.name,
              baseUrl: p.baseUrl,
              textModel: p.textModel,
              visionModel: p.visionModel,
              ttsModel: p.ttsModel ?? '',
              thinking: p.thinking ?? 'auto',
            })),
            roles: this.roles,
          })
          this.backend = 'ok'
          this.syncError = ''
          this.secretStore = saved.secretStore
          for (const s of saved.providers) {
            const local = this.items.find((p) => p.id === s.id)
            if (local) {
              local.keySet = s.hasKey
              local.keyTail = s.keyTail || undefined
            }
          }
          if (Array.isArray(saved.clonedVoices)) {
            this.clonedVoices = saved.clonedVoices
            setClonedVoiceNames(this.clonedVoices)
          }
          if (saved.defaultVoices) {
            this.defaultVoices = {
              qwen: pickVoice('qwen', saved.defaultVoices.qwen),
              deepseek: pickVoice('deepseek', saved.defaultVoices.deepseek),
              openai: pickVoice('openai', saved.defaultVoices.openai),
              edge: pickVoice('edge', saved.defaultVoices.edge),
            }
          }
          this.persistLocal()
          return true
        } catch (error) {
          this.backend = error instanceof ApiError && error.status ? 'ok' : 'offline'
          this.syncError = messageOf(error)
          return false
        }
      }
      const next = pushQueue.then(run, run)
      pushQueue = next.catch(() => false)
      return next
    },

    persistLocal() {
      const payload: PersistedShape = {
        items: this.items.map((p) => ({
          id: p.id,
          presetId: p.presetId,
          name: p.name,
          baseUrl: p.baseUrl,
          textModel: p.textModel,
          visionModel: p.visionModel,
          ttsModel: p.ttsModel,
          thinking: p.thinking,
          enabled: p.enabled,
          isDefault: p.isDefault,
          status: p.status,
          testedAt: p.testedAt,
          latencyMs: p.latencyMs,
          lastError: p.lastError,
          testParts: p.testParts,
          createdAt: p.createdAt,
        })),
        roles: this.roles,
        defaultVoices: this.defaultVoices,
        clonedVoices: this.clonedVoices,
        scriptStyle: this.scriptStyle,
        exerciseStyle: this.exerciseStyle,
        batchConcurrency: this.batchConcurrency,
      }
      localStorage.setItem(STORE_KEY, JSON.stringify(payload))
    },

    /** 本地记一份，同时推给后端 */
    save() {
      this.persistLocal()
      void this.push()
    },

    /** `baseUrl` 不给就用预设的地址；给了就用它（走代理、换地域、自建网关） */
    addProvider(presetId: string, baseUrl?: string, ttsModel?: string): string {
      const preset = this.presets.find((p) => p.id === presetId) ?? this.presets[0]
      const id = newId()
      const isFirst = this.items.length === 0
      this.items.push({
        id,
        presetId: preset.id,
        name: preset.name,
        baseUrl: (baseUrl ?? '').trim() || preset.baseUrl,
        keySet: false,
        textModel: preset.textModels[0] ?? '',
        visionModel: preset.visionModels[0] ?? '',
        ttsModel: (ttsModel ?? '').trim() || (preset.ttsModels?.[0] ?? ''),
        thinking: preset.thinking ?? 'auto',
        enabled: true,
        isDefault: isFirst,
        status: 'untested',
        createdAt: localStamp(),
      })
      this.save()
      return id
    },

    updateProvider(id: string, patch: Partial<ProviderConfig>) {
      const item = this.items.find((p) => p.id === id)
      if (!item) return
      Object.assign(item, patch)
      if (patch.baseUrl !== undefined) {
        item.status = 'untested'
        item.testedAt = undefined
        item.latencyMs = undefined
        item.testParts = undefined
        delete this.remoteModels[id]
      } else if (patch.textModel !== undefined || patch.visionModel !== undefined || patch.ttsModel !== undefined) {
        item.status = 'untested'
        item.testedAt = undefined
        if (item.testParts) {
          const nextParts: ProviderTestParts = { ...item.testParts }
          if (patch.textModel !== undefined) delete nextParts.text
          if (patch.visionModel !== undefined) delete nextParts.vision
          if (patch.ttsModel !== undefined) delete nextParts.tts
          item.testParts = nextParts.text || nextParts.vision || nextParts.tts ? nextParts : undefined
        }
      }
      this.save()
    },

    /**
     * 存 Key：交给后端加密入库。返回空串表示成功，否则是给老师看的失败原因。
     * 明文不留在界面这边。
     * `opts.scope` 控制自动兜底分工的范围：例如在「语音合成」模块存 Key 时绝不改写文本/视觉分工，
     * 在「文本与视觉」模块存 Key 时也绝不抢占语音合成分工。
     */
    async setKey(id: string, key: string, opts: { scope?: ProviderTestScope | 'none' } = {}): Promise<string> {
      const item = this.items.find((p) => p.id === id)
      if (!item) return '服务商不存在'
      const scope = opts.scope ?? 'all'
      // 后端得先认识这家服务商，才能给它存 Key
      this.persistLocal()
      if (!(await this.push())) return `保存失败：${this.syncError}`
      try {
        const saved = await api.setProviderKey(id, key.trim())
        const mine = saved.providers.find((s) => s.id === id)
        item.keySet = Boolean(mine?.hasKey)
        item.keyTail = mine?.keyTail || undefined
        item.status = 'untested'
        item.lastError = undefined
        item.testParts = undefined
        if (item.keySet && scope !== 'none') {
          const usable = (pid: string) => this.items.some((p) => p.id === pid && p.enabled && p.keySet)
          const ttsUsable = (pid: string) =>
            pid === EDGE_PROVIDER_ID ||
            this.items.some((p) => p.id === pid && p.enabled && p.keySet && Boolean(ttsEngineOf(p.baseUrl, p.ttsModel)))
          if (scope === 'all') {
            if (!usable(this.roles.text)) this.roles.text = id
            if (!usable(this.roles.vision) && item.visionModel) this.roles.vision = id
            const engine = ttsEngineOf(item.baseUrl, item.ttsModel)
            if (engine && (!this.roles.tts || !ttsUsable(this.roles.tts))) {
              this.roles.tts = id
            }
          } else if (scope === 'llm') {
            if (!this.roles.text) this.roles.text = id
            if (!this.roles.vision && item.visionModel) this.roles.vision = id
          } else if (scope === 'text') {
            if (!this.roles.text) this.roles.text = id
          } else if (scope === 'vision') {
            if (!this.roles.vision) this.roles.vision = id
          } else if (scope === 'tts') {
            const engine = ttsEngineOf(item.baseUrl, item.ttsModel)
            if (engine && !this.roles.tts) this.roles.tts = id
          }
        }
        this.save()
        delete this.remoteModels[id]
        if (item.keySet) {
          void this.fetchModels(id, { force: true })
        }
        return ''
      } catch (error) {
        return `保存失败：${messageOf(error)}`
      }
    },

    clearKey(id: string) {
      return this.setKey(id, '')
    },

    removeProvider(id: string) {
      this.items = this.items.filter((p) => p.id !== id)
      if (this.roles.text === id) this.roles.text = this.items[0]?.id ?? ''
      if (this.roles.vision === id) this.roles.vision = this.items[0]?.id ?? ''
      if (this.roles.tts === id) {
        const next = this.items.filter((p) => ttsEngineOf(p.baseUrl, p.ttsModel))
        this.roles.tts = (next.find((p) => p.keySet) ?? next[0])?.id ?? ''
      }
      if (!this.items.some((p) => p.isDefault)) {
        const first = this.items[0]
        if (first) first.isDefault = true
      }
      // 后端按这份列表覆盖：列表里没有的服务商连同它的 Key 一起删
      this.save()
    },

    setDefault(id: string) {
      this.items.forEach((p) => {
        p.isDefault = p.id === id
      })
      this.save()
    },

    /** 改出题的思考设置，直接存到后端 */
    async setTaskThinking(task: keyof TaskThinking, mode: TaskThinkingMode): Promise<boolean> {
      try {
        const saved = await api.setTaskThinking({ [task]: mode })
        if (saved.taskThinking) this.taskThinking = saved.taskThinking
        return true
      } catch {
        return false
      }
    },

    /** 设置默认音色（按语音合成引擎分别保存，同步到本地与后端） */
    async setDefaultVoice(voiceId: string, engineHint?: TtsEngine | ''): Promise<boolean> {
      const raw = (voiceId || '').trim()
      const normalized = voiceEngine(raw) ? raw : normalizeVoiceInput(engineHint ?? this.ttsEngine, raw)
      const eng = voiceEngine(normalized)
      if (!eng) return false
      const prev = this.defaultVoices[eng]
      this.defaultVoices = { ...this.defaultVoices, [eng]: normalized }
      this.persistLocal()
      try {
        const saved = await api.setDefaultVoice(normalized)
        if (Array.isArray(saved.clonedVoices)) {
        this.clonedVoices = saved.clonedVoices
        setClonedVoiceNames(this.clonedVoices)
      }
      if (saved.defaultVoices) {
          this.defaultVoices = {
            qwen: pickVoice('qwen', saved.defaultVoices.qwen),
            deepseek: pickVoice('deepseek', saved.defaultVoices.deepseek),
            openai: pickVoice('openai', saved.defaultVoices.openai),
            edge: pickVoice('edge', saved.defaultVoices.edge),
          }
          this.persistLocal()
        }
        return true
      } catch {
        this.defaultVoices = { ...this.defaultVoices, [eng]: prev }
        this.persistLocal()
        return false
      }
    },

    /** 保存统一讲稿风格与自定义口播提示词 */
    async setScriptStyle(preset: ScriptStylePreset, customPrompt: string): Promise<boolean> {
      const next: ScriptStyle = { preset, customPrompt: customPrompt.trim() }
      const prev = { ...this.scriptStyle }
      this.scriptStyle = next
      this.persistLocal()
      try {
        const saved = await api.setScriptStyle(next)
        if (saved.scriptStyle) {
          this.scriptStyle = saved.scriptStyle
          this.persistLocal()
        }
        return true
      } catch {
        this.scriptStyle = prev
        this.persistLocal()
        return false
      }
    },

    /** 保存默认出题风格与自定义命题要求 */
    async setExerciseStyle(preset: ExerciseStylePreset, customPrompt: string): Promise<boolean> {
      const next: ExerciseStyle = { preset, customPrompt: customPrompt.trim() }
      const prev = { ...this.exerciseStyle }
      this.exerciseStyle = next
      this.persistLocal()
      try {
        const saved = await api.setExerciseStyle(next)
        if (saved.exerciseStyle) {
          this.exerciseStyle = saved.exerciseStyle
          this.persistLocal()
        }
        return true
      } catch {
        this.exerciseStyle = prev
        this.persistLocal()
        return false
      }
    },

    /** 设置批量生成并发章数（1～4，后端即时生效并补位拉起排队任务） */
    async setBatchConcurrency(concurrency: number): Promise<boolean> {
      const next = clampConcurrency(concurrency)
      const prev = this.batchConcurrency
      this.batchConcurrency = next
      this.persistLocal()
      try {
        const saved = await api.setBatchConcurrency(next)
        if (saved.batchConcurrency !== undefined) {
          this.batchConcurrency = clampConcurrency(saved.batchConcurrency)
          this.persistLocal()
        }
        return true
      } catch {
        this.batchConcurrency = prev
        this.persistLocal()
        return false
      }
    },

    setRole(role: keyof Roles, id: string) {
      this.roles[role] = id
      this.save()
    },

    /** 同步阿里云百炼空间中已存在的复刻音色到本地 */
    async syncClonedVoices(): Promise<{ ok: boolean; added: number; total: number; error: string }> {
      if (this.syncingClones) {
        return { ok: true, added: 0, total: this.clonedVoices.length, error: '' }
      }
      this.syncingClones = true
      try {
        const res = await api.clonedVoices(true)
        this.clonedVoices = res.voices ?? []
        setClonedVoiceNames(this.clonedVoices)
        this.clonedVoicesSynced = true
        if (res.providers) this.apply(res.providers)
        else this.persistLocal()
        return { ok: true, added: res.added ?? 0, total: this.clonedVoices.length, error: '' }
      } catch (error) {
        return { ok: false, added: 0, total: this.clonedVoices.length, error: messageOf(error) }
      } finally {
        this.syncingClones = false
      }
    },

    /** 上传录音或音频文件复刻专属音色 */
    async createClonedVoice(
      file: Blob | File,
      filename: string,
      name: string,
      setDefault = true,
    ): Promise<{ ok: boolean; voice?: ClonedVoice; error: string }> {
      try {
        const res = await api.createClonedVoice(file, filename, name, setDefault)
        this.clonedVoices = res.voices ?? []
        setClonedVoiceNames(this.clonedVoices)
        if (res.providers) this.apply(res.providers)
        else this.persistLocal()
        return { ok: true, voice: res.voice, error: '' }
      } catch (error) {
        return { ok: false, error: messageOf(error) }
      }
    },

    /** 重命名本地复刻音色展示名 */
    async renameClonedVoice(id: string, name: string): Promise<{ ok: boolean; error: string }> {
      try {
        const res = await api.renameClonedVoice(id, name)
        this.clonedVoices = res.voices ?? []
        setClonedVoiceNames(this.clonedVoices)
        if (res.providers) this.apply(res.providers)
        else this.persistLocal()
        return { ok: true, error: '' }
      } catch (error) {
        return { ok: false, error: messageOf(error) }
      }
    },

    /** 删除专属复刻音色（云端 + 本地） */
    async deleteClonedVoice(id: string): Promise<{ ok: boolean; error: string }> {
      try {
        const res = await api.deleteClonedVoice(id)
        this.clonedVoices = res.voices ?? []
        setClonedVoiceNames(this.clonedVoices)
        if (res.providers) this.apply(res.providers)
        else this.persistLocal()
        return { ok: true, error: '' }
      } catch (error) {
        return { ok: false, error: messageOf(error) }
      }
    },

    /**
     * 「测试连接」：后端用已存的 Key **真发一次**最小请求（花几十个 token）。
     * `scope` 隔离测试范围（`llm` 仅测文本+视觉、`text` 仅测文本、`vision` 仅测视觉、`tts` 仅测语音合成）。
     */
    async testProvider(id: string, scope: ProviderTestScope = 'all'): Promise<ScopedTestOutcome> {
      const item = this.items.find((p) => p.id === id)
      if (!item) return { ok: false, tone: 'bad', text: '服务商不存在' }
      this.testing = id
      this.testingScope = scope
      if (scope === 'all') {
        item.latencyMs = undefined
        item.lastError = undefined
        item.testParts = undefined
      }
      try {
        if (!item.keySet) {
          item.status = 'failed'
          item.lastError = '尚未配置 API Key'
          return { ok: false, tone: 'bad', text: '尚未配置 API Key' }
        }
        if (!item.baseUrl) {
          item.status = 'failed'
          item.lastError = 'Base URL 为空'
          return { ok: false, tone: 'bad', text: 'Base URL 为空' }
        }
        if (!(await this.push())) {
          item.status = 'unverified'
          const msg = `无法测试连接：${this.syncError}`
          item.lastError = msg
          return { ok: false, tone: 'warn', text: msg }
        }
        const result = await api.testProvider(id, scope)
        const latencyMs = Math.round(result.seconds * 1000)
        item.status = result.ok ? 'ok' : 'failed'
        item.latencyMs = latencyMs
        item.lastError = result.ok ? undefined : result.error

        const view = (part: ProviderTestPart | null | undefined) =>
          part ? { ok: part.ok, ms: Math.round(part.seconds * 1000), reason: part.reason || part.error } : undefined
        const nextParts: ProviderTestParts = scope === 'all' ? {} : { ...(item.testParts ?? {}) }
        if (scope === 'all' || scope === 'llm' || scope === 'text') nextParts.text = view(result.text)
        if (scope === 'all' || scope === 'llm' || scope === 'vision') nextParts.vision = view(result.vision)
        if (scope === 'all' || scope === 'tts') nextParts.tts = view(result.tts)
        item.testParts = nextParts.text || nextParts.vision || nextParts.tts ? nextParts : undefined

        if (scope === 'tts') {
          const speech = view(result.tts)
          if (speech) {
            return speech.ok
              ? { ok: true, tone: 'ok', text: `语音合成正常 · 延迟 ${speech.ms} ms`, latencyMs: speech.ms }
              : { ok: false, tone: 'bad', text: `语音合成不可用：${speech.reason}`, latencyMs: speech.ms }
          }
          return result.ok
            ? { ok: true, tone: 'ok', text: `语音合成正常 · 延迟 ${latencyMs} ms`, latencyMs }
            : { ok: false, tone: 'bad', text: result.error || '语音合成测试未通过', latencyMs }
        }

        if (scope === 'text') {
          const t = view(result.text)
          if (t) {
            return t.ok
              ? { ok: true, tone: 'ok', text: `文本模型正常 · 延迟 ${t.ms} ms`, latencyMs: t.ms }
              : { ok: false, tone: 'bad', text: `文本模型不可用：${t.reason}`, latencyMs: t.ms }
          }
          return result.ok
            ? { ok: true, tone: 'ok', text: `文本模型正常 · 延迟 ${latencyMs} ms`, latencyMs }
            : { ok: false, tone: 'bad', text: result.error || '文本模型测试未通过', latencyMs }
        }

        if (scope === 'vision') {
          const v = view(result.vision)
          if (v) {
            return v.ok
              ? { ok: true, tone: 'ok', text: `视觉模型正常 · 延迟 ${v.ms} ms`, latencyMs: v.ms }
              : { ok: false, tone: 'bad', text: `视觉模型不可用：${v.reason}`, latencyMs: v.ms }
          }
          return result.ok
            ? { ok: true, tone: 'ok', text: `视觉模型正常 · 延迟 ${latencyMs} ms`, latencyMs }
            : { ok: false, tone: 'bad', text: result.error || '视觉模型测试未通过', latencyMs }
        }

        if (scope === 'llm') {
          const llmParts: ProviderTestParts = { text: view(result.text), vision: view(result.vision) }
          const summary = testSummary({ testParts: llmParts })
          if (result.ok) {
            return {
              ok: true,
              tone: 'ok',
              text: summary
                ? `${summary} · 延迟 ${latencyMs} ms`
                : `文本模型正常 · 延迟 ${latencyMs} ms`,
              latencyMs,
            }
          }
          return { ok: false, tone: 'bad', text: summary ?? (result.error || '测试未通过'), latencyMs }
        }

        const summary = testSummary(item)
        if (result.ok) {
          return {
            ok: true,
            tone: 'ok',
            text: summary ? `${summary} · 延迟 ${latencyMs} ms` : `连接正常 · 延迟 ${latencyMs} ms`,
            latencyMs,
          }
        }
        return { ok: false, tone: 'bad', text: summary ?? (result.error || '测试未通过'), latencyMs }
      } catch (error) {
        const msg = messageOf(error)
        item.status = 'failed'
        item.lastError = msg
        return { ok: false, tone: 'bad', text: msg }
      } finally {
        item.testedAt = localStamp()
        this.testing = ''
        this.testingScope = ''
        this.persistLocal()
      }
    },

    /** 拉取该服务商 Key 下全部可用模型（GET /api/settings/providers/<id>/models） */
    async fetchModels(
      id: string,
      opts: { force?: boolean } = {},
    ): Promise<{ ok: boolean; models: string[]; count: number; error: string }> {
      const item = this.items.find((p) => p.id === id)
      if (!item) return { ok: false, models: [], count: 0, error: '服务商不存在' }
      if (!item.keySet) return { ok: false, models: [], count: 0, error: '请先保存 API Key' }
      if (!item.baseUrl) return { ok: false, models: [], count: 0, error: 'Base URL 为空' }
      if (!opts.force && this.remoteModels[id]?.length) {
        const cached = this.remoteModels[id]
        return { ok: true, models: cached, count: cached.length, error: '' }
      }
      if (this.loadingModels[id]) {
        const cached = this.remoteModels[id] ?? []
        return { ok: cached.length > 0, models: cached, count: cached.length, error: '' }
      }
      this.loadingModels[id] = true
      try {
        if (!(await this.push())) {
          return { ok: false, models: [], count: 0, error: `无法拉取模型列表：${this.syncError}` }
        }
        const res = await api.providerModels(id)
        if (res.ok && res.models.length) {
          this.remoteModels[id] = res.models
        }
        return res
      } catch (error) {
        return { ok: false, models: [], count: 0, error: messageOf(error) }
      } finally {
        this.loadingModels[id] = false
      }
    },
  },
})
