/**
 * 合成音频的音色。和后端 `lectio.tts_qwen.VOICES`、`lectio.tts_openai.VOICES`、`lectio.tts.DEEPSEEK_VOICES`、`lectio.tts.EDGE_VOICES` 对应。
 *
 * 语音合成用哪家由「设置 → 模型服务 → 模型分配 → 语音合成」决定：
 * - 阿里云百炼 → 千问语音合成 3.1（`qwen-audio-3.1-tts-flash`）
 * - DeepSeek → DeepSeek 语音合成（`deepseek-tts`）
 * - 任意配置了语音模型的兼容服务商（智谱 GLM-TTS、OpenAI、硅基流动、自建中转网关等）→ 通用 OpenAI 兼容 `/audio/speech`
 * - 内置免费保底（`builtin:edge`）→ 微软免费语音（`edge-tts`，免 API Key）
 */
import { reactive } from 'vue'

export type TtsEngine = 'qwen' | 'deepseek' | 'openai' | 'edge'

/** 内置免费微软语音合成（edge-tts）在 `roles.tts` 中的固定标识（与后端 `providers.EDGE_PROVIDER_ID` 同步） */
export const EDGE_PROVIDER_ID = 'builtin:edge'

/** 阿里云百炼的域名（公共、国际站、工作空间专属 `ws-….maas.aliyuncs.com`）。和后端 `providers._ALIYUN_HOSTS` 同步 */
export const ALIYUN_HOSTS = ['dashscope.aliyuncs.com', 'dashscope-intl.aliyuncs.com', 'maas.aliyuncs.com']
const DEEPSEEK_HOST = 'api.deepseek.com'

export const TTS_ENGINE_NAMES: Record<TtsEngine, string> = {
  qwen: '千问语音合成 3.1',
  deepseek: 'DeepSeek 语音合成',
  openai: 'OpenAI 兼容语音（/audio/speech）',
  edge: '微软免费语音（edge-tts）',
}

/** 各语音合成引擎默认调用的底层模型 ID；通用 `openai` 引擎实际模型名取自服务商的 `ttsModel` 字段 */
export const TTS_ENGINE_MODELS: Record<TtsEngine, string> = {
  qwen: 'qwen-audio-3.1-tts-flash',
  deepseek: 'deepseek-tts',
  openai: '/audio/speech',
  edge: 'edge-tts（免 Key · 免费）',
}

/** 这家服务商能做哪种语音合成，规则与后端 `providers.tts_engine_of` 一致 */
export function ttsEngineOf(baseUrl: string | undefined, ttsModel?: string | undefined): Exclude<TtsEngine, 'edge'> | '' {
  let url: URL
  try {
    url = new URL((baseUrl || '').trim())
  } catch {
    return ''
  }
  if (url.protocol !== 'http:' && url.protocol !== 'https:') return ''
  const host = url.hostname.toLowerCase()
  if (ALIYUN_HOSTS.some((h) => host === h || host.endsWith(`.${h}`))) return 'qwen'
  if (host === DEEPSEEK_HOST) return 'deepseek'
  if ((ttsModel || '').trim()) return 'openai'
  return ''
}

export type Voice = { id: string; name: string; cloned?: boolean }

/** 阿里云百炼复刻音色格式（与后端 `tts_qwen._CLONED_VOICE_RE` 同步） */
export const QWEN_CLONED_VOICE_RE =
  /^qwen:(?:qwen-audio-3\.1-tts-[a-z0-9_-]+|cosyvoice-[a-z0-9_-]+)-[A-Za-z0-9_-]{4,96}$/

export function isClonedQwenVoice(id: string | undefined | null): boolean {
  return QWEN_CLONED_VOICE_RE.test((id || '').trim())
}

/** 响应式复刻音色名称表（由 `useProviderStore` 同步后端登记列表，全站 `voiceDisplayName` 自动生效） */
const clonedVoiceNames = reactive<Record<string, string>>({})

export function setClonedVoiceNames(list: { id: string; name: string }[]) {
  for (const key of Object.keys(clonedVoiceNames)) {
    delete clonedVoiceNames[key]
  }
  for (const item of list) {
    if (item.id && item.name) clonedVoiceNames[item.id] = item.name
  }
}

const OPENAI_STANDARD_VOICES: Voice[] = [
  { id: 'openai:alloy', name: 'Alloy · 中性均衡' },
  { id: 'openai:nova', name: 'Nova · 清亮女声' },
  { id: 'openai:shimmer', name: 'Shimmer · 柔和女声' },
  { id: 'openai:coral', name: 'Coral · 自然女声' },
  { id: 'openai:sage', name: 'Sage · 沉稳女声' },
  { id: 'openai:echo', name: 'Echo · 浑厚男声' },
  { id: 'openai:onyx', name: 'Onyx · 深沉男声' },
  { id: 'openai:fable', name: 'Fable · 叙事音色' },
  { id: 'openai:ash', name: 'Ash · 清晰男声' },
]

const ZHIPU_TTS_VOICES: Voice[] = [
  { id: 'openai:tongtong', name: '彤彤 · 智谱默认女声' },
  { id: 'openai:chuichui', name: '锤锤 · 智谱女声' },
  { id: 'openai:xiaochen', name: '小陈 · 智谱男声' },
  { id: 'openai:jam', name: 'Jam · 智谱男声' },
  { id: 'openai:kazi', name: 'Kazi · 智谱男声' },
  { id: 'openai:douji', name: 'Douji · 智谱男声' },
  { id: 'openai:luodo', name: 'Luodo · 智谱男声' },
]

const SILICONFLOW_TTS_VOICES: Voice[] = [
  { id: 'openai:FunAudioLLM/CosyVoice2-0.5B:anna', name: 'Anna · CosyVoice2 女声' },
  { id: 'openai:FunAudioLLM/CosyVoice2-0.5B:alex', name: 'Alex · CosyVoice2 男声' },
  { id: 'openai:FunAudioLLM/CosyVoice2-0.5B:claire', name: 'Claire · CosyVoice2 温柔女声' },
  { id: 'openai:FunAudioLLM/CosyVoice2-0.5B:charles', name: 'Charles · CosyVoice2 磁性男声' },
]

export const ENGINE_VOICES: Record<TtsEngine, Voice[]> = {
  qwen: [
    { id: 'qwen:longshu_v3.1', name: '龙书 · 播音男声' },
    { id: 'qwen:longxiaochun_v3.1', name: '龙小淳 · 知性女声' },
    { id: 'qwen:xunanchuan_v3.1', name: '许南川 · 磁性男声' },
    { id: 'qwen:longanhuan_v3.1', name: '龙安欢 · 自然女声' },
    { id: 'qwen:longanlingxin_v3.1', name: '龙安灵心 · 温柔女声' },
    { id: 'qwen:longcheng_v3.1', name: '龙橙 · 温润男声' },
    { id: 'qwen:longwan_v3.1', name: '龙婉 · 标准女声' },
    { id: 'qwen:longanyang_v3.1', name: '龙安洋 · 阳光男声' },
  ],
  deepseek: [
    { id: 'stella', name: 'DeepSeek 女声' },
    { id: 'tide', name: 'DeepSeek 男声' },
  ],
  openai: [...OPENAI_STANDARD_VOICES, ...ZHIPU_TTS_VOICES, ...SILICONFLOW_TTS_VOICES],
  edge: [
    { id: 'zh-CN-XiaoxiaoNeural', name: '晓晓 · 自然女声' },
    { id: 'zh-CN-YunxiNeural', name: '云希 · 阳光男声' },
    { id: 'zh-CN-YunjianNeural', name: '云健 · 播音男声' },
    { id: 'zh-CN-YunyangNeural', name: '云扬 · 专业播音男声' },
    { id: 'zh-CN-XiaoyiNeural', name: '晓伊 · 温和女声' },
  ],
}

/** 根据通用 `/audio/speech` 服务商地址与模型名推导开箱可用默认音色（与后端 `tts_openai.default_voice_for` 一致） */
export function openaiDefaultVoiceFor(baseUrl?: string, ttsModel?: string): string {
  const url = (baseUrl || '').toLowerCase()
  const model = (ttsModel || '').trim()
  const modelLower = model.toLowerCase()
  if (url.includes('bigmodel.cn') || modelLower.startsWith('glm-tts')) {
    return 'openai:tongtong'
  }
  if (url.includes('siliconflow')) {
    return model ? `openai:${model}:anna` : 'openai:FunAudioLLM/CosyVoice2-0.5B:anna'
  }
  return 'openai:alloy'
}

/** 根据通用 `/audio/speech` 服务商的地址和模型名排序推荐音色，并保留当前自定义音色 */
export function openaiVoicesFor(baseUrl?: string, ttsModel?: string, currentVoice?: string): Voice[] {
  const url = (baseUrl || '').toLowerCase()
  const model = (ttsModel || '').trim()
  const modelLower = model.toLowerCase()
  let base: Voice[]
  if (url.includes('bigmodel.cn') || modelLower.startsWith('glm-tts')) {
    base = [...ZHIPU_TTS_VOICES, ...OPENAI_STANDARD_VOICES]
  } else if (url.includes('siliconflow')) {
    const customModelVoices: Voice[] =
      model && !modelLower.includes('cosyvoice2-0.5b')
        ? [
            { id: `openai:${model}:anna`, name: `Anna · ${model}` },
            { id: `openai:${model}:alex`, name: `Alex · ${model}` },
          ]
        : []
    base = [...customModelVoices, ...SILICONFLOW_TTS_VOICES, ...OPENAI_STANDARD_VOICES]
  } else {
    base = [...OPENAI_STANDARD_VOICES, ...ZHIPU_TTS_VOICES, ...SILICONFLOW_TTS_VOICES]
  }
  const cur = (currentVoice || '').trim()
  if (cur && cur.startsWith('openai:') && !base.some((v) => v.id === cur)) {
    return [{ id: cur, name: voiceDisplayName(cur) }, ...base]
  }
  return base
}

/** 将用户在通用语音下拉框输入的音色（可不带 `openai:` 前缀）规范为合法音色 ID */
export function normalizeVoiceInput(engine: TtsEngine | '', raw: string): string {
  const val = (raw || '').trim()
  if (!val) return ''
  if (engine === 'openai') {
    return val.startsWith('openai:') ? val : `openai:${val}`
  }
  return val
}

/** 每家的默认音色。和后端 `tts.ENGINE_DEFAULT_VOICE` 同步 */
export const ENGINE_DEFAULT_VOICE: Record<TtsEngine, string> = {
  qwen: 'qwen:longshu_v3.1',
  deepseek: 'stella',
  openai: 'openai:alloy',
  edge: 'zh-CN-XiaoxiaoNeural',
}

/** 兼容旧版音频产物显示（上一代 qwen3-tts-flash 音色） */
const LEGACY_VOICE_NAMES: Record<string, string> = {
  'qwen:Elias': '墨讲师（3.0）',
  'qwen:Maia': '四月（3.0）',
  'qwen:Cherry': '芊悦（3.0）',
  'qwen:Serena': '苏瑶（3.0）',
  'qwen:Neil': '阿闻（3.0）',
  'qwen:Ethan': '晨煦（3.0）',
  'qwen:Kai': '凯（3.0）',
}

export const VOICE_NAMES: Record<string, string> = {
  ...LEGACY_VOICE_NAMES,
  ...Object.fromEntries(Object.values(ENGINE_VOICES).flat().map((v) => [v.id, v.name])),
}

export function voiceDisplayName(id: string | undefined | null): string {
  const v = (id || '').trim()
  if (!v) return ''
  if (clonedVoiceNames[v]) return clonedVoiceNames[v]
  if (VOICE_NAMES[v]) return VOICE_NAMES[v]
  if (isClonedQwenVoice(v)) {
    const rest = v.replace(/^qwen:qwen-audio-3\.1-tts-flash-/, '').replace(/^qwen:/, '')
    const tag = rest.split('-')[0] || rest.slice(-8)
    return `我的声音 (${tag})`
  }
  if (v.startsWith('openai:')) return v.slice(7)
  return v
}

/** 音色属于哪家；通用 `/audio/speech` 支持任意 `openai:<voice>` 自定义音色，千问支持内置与复刻音色 */
export function voiceEngine(id: string | undefined | null): TtsEngine | '' {
  const v = (id || '').trim()
  if (!v) return ''
  if (isClonedQwenVoice(v)) return 'qwen'
  if (v.startsWith('openai:') && /^openai:[A-Za-z0-9_.:/@-]{1,120}$/.test(v)) return 'openai'
  for (const engine of Object.keys(ENGINE_VOICES) as TtsEngine[]) {
    if (engine === 'openai') continue
    if (ENGINE_VOICES[engine].some((x) => x.id === v)) return engine
  }
  return ''
}

/**
 * 在分配的那家的音色里挑：候选里第一个属于这家的；都不是（老音色、换了服务商）就用这家的默认音色。
 * 语音合成还没分配时原样留着第一个候选，生成时后端会说清楚缺什么。
 */
export function pickVoice(engine: TtsEngine | '', ...candidates: (string | undefined | null)[]): string {
  if (!engine) return candidates.find(Boolean) ?? ENGINE_DEFAULT_VOICE.qwen
  return candidates.find((c) => voiceEngine(c) === engine) ?? ENGINE_DEFAULT_VOICE[engine]
}
