/**
 * 服务商预设与配置类型 —— 这是**真配置**，不是示例数据。
 * （它们原来放在 `mock/data.ts` 里，那个文件要删掉了。）
 *
 * 预设只做预填：地址、常见模型名。实际可用模型以服务商文档为准。
 */

/**
 * 本地时间戳（`YYYY-MM-DD HH:mm`）。
 *
 * 以前用的是 `new Date().toISOString()`——那是 **UTC**，"创建于 2026-11-08 06:35"
 * 比老师手表上的 14:35 慢 8 小时，看着像穿越了。要展示给人看的时间一律走本地时区。
 */
export function localStamp(date = new Date()): string {
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}`
}

export interface ProviderPreset {
  id: string
  name: string
  /** 兼容 OpenAI 协议的 Base URL */
  baseUrl: string
  /** 常见模型名（预设只做预填，实际可用模型以服务商为准） */
  textModels: string[]
  visionModels: string[]
  /** 兼容 `/audio/speech` 的常见语音合成模型预设 */
  ttsModels?: string[]
  /** 需要用户自己填地址（自建网关 / 中转） */
  custom?: boolean
  note?: string
  /** 新建时的推理设置；不写就是 `auto`（交给服务端）。服务端默认开着推理的那几家在这里写 `off` */
  thinking?: 'auto' | 'on' | 'off'
}

export interface ProviderConfig {
  id: string
  presetId: string
  name: string
  baseUrl: string
  /** Key 交给本机后端加密保存；界面这边只有尾号 */
  keyTail?: string
  keySet: boolean
  textModel: string
  visionModel: string
  /** 可选：兼容 `/audio/speech` 的语音合成模型名（如 glm-tts、tts-1、FunAudioLLM/CosyVoice2-0.5B） */
  ttsModel?: string
  /**
   * 思考开关：`off` 明确关掉思考，`on` 明确打开，`auto` 不干预（由服务端决定）。
   * 推理模型的思考 token 照价收费，讲义生成这类任务关掉更省也更快。
   */
  thinking?: 'auto' | 'on' | 'off'
  enabled: boolean
  isDefault: boolean
  /**
   * 连接结论：
   *   - `untested`   还没测过；
   *   - `unverified` 本机后端不在，只检查了必填项，**没有真连通**；
   *   - `ok` / `failed` 后端用已存的 Key 真发了一次请求的结果。
   */
  status: 'untested' | 'unverified' | 'ok' | 'failed'
  testedAt?: string
  latencyMs?: number
  lastError?: string
  /** 上次测试里文本模型、语音合成各自的结果；只测了一路或没真测时没有 */
  testParts?: ProviderTestParts
  createdAt: string
}

export interface ProviderTestPartView {
  ok: boolean
  ms: number
  reason: string
}

export interface ProviderTestParts {
  text?: ProviderTestPartView
  vision?: ProviderTestPartView
  tts?: ProviderTestPartView
}

/**
 * 测了两路及以上（文本 / 视觉 / 语音合成）的服务商，把各路结果写成一句：
 * 「文本模型正常 · 视觉模型不可用：该模型不支持读图，请换视觉模型」。
 * 通的排前面。只测了一路的返回 null，界面照旧显示「连接正常 · N ms」或报错原文。
 */
export function testSummary(p: { testParts?: ProviderTestParts } | undefined): string | null {
  const parts = p?.testParts
  if (!parts) return null
  const rows: [string, ProviderTestPartView][] = []
  if (parts.text) rows.push(['文本模型', parts.text])
  if (parts.vision) rows.push(['视觉模型', parts.vision])
  if (parts.tts) rows.push(['语音合成', parts.tts])
  if (rows.length < 2) return null
  const good = rows.filter(([, part]) => part.ok).map(([name]) => `${name}正常`)
  const bad = rows.filter(([, part]) => !part.ok).map(([name, part]) => `${name}不可用：${part.reason}`)
  return [...good, ...bad].join(' · ')
}

const KNOWN_TEXT_ONLY_RE =
  /^(?:.*\/)?(?:deepseek-(?:chat|reasoner|v3(?:[\-.].*)?|r1(?:[\-.].*)?)|qwen(?:\d+(?:\.\d+)?)?-(?:plus|max|turbo|long|next|coder|math)(?:[\-.].*)?|qwen\d+(?:\.\d+)?-\d+b(?:[\-.].*)?|glm-4-(?:plus|flash|air|long|0520)(?:[\-.].*)?|moonshot-v1-(?:8k|32k|128k)|gpt-3\.5(?:[\-.].*)?)$/i

const VISION_HINT_RE =
  /(?:^|[-_./])(vl|vision|4v|omni|ocr|qvq|glm-4v|gpt-4o|gpt-4\.1|gpt-4\.5|gpt-5|gemini|claude|k2\.5|pixtral|llava|internvl|minicpm-v|deepseek-flash)/i

/** 视觉模型防呆检查：留空或填入已知纯文本模型时给出醒目提醒，避免含图 PPT 静默读图失败。 */
export function visionModelWarning(model?: string | null): string {
  const raw = String(model ?? '').trim()
  if (!raw) {
    return '未填写视觉模型：含公式、流程图或截图的 PPT 页面将无法读图解析'
  }
  if (!VISION_HINT_RE.test(raw) && KNOWN_TEXT_ONLY_RE.test(raw)) {
    return `「${raw}」通常是纯文本模型，可能不支持读图；如图片页无法解析请改选视觉模型（如 qwen-vl-max / glm-4v-plus）`
  }
  return ''
}

export const providerPresets: ProviderPreset[] = [
  {
    id: 'deepseek',
    name: 'DeepSeek',
    baseUrl: 'https://api.deepseek.com/v1',
    textModels: ['deepseek-flash', 'deepseek-v4-pro'],
    visionModels: ['deepseek-flash'],
    // 服务端默认开着推理：实测生成讲义时九成以上的输出 token 是推理，关掉以后快 9~17 倍，
    // 讲义里抄进节号的毛病也没了（backend/README「换服务商」）。后端 `providers.default_thinking` 按同样的规则补默认值
    thinking: 'off',
  },
  {
    id: 'dashscope',
    name: '阿里云百炼（DashScope）',
    baseUrl: 'https://dashscope.aliyuncs.com/compatible-mode/v1',
    textModels: ['qwen-plus', 'qwen-max', 'qwen-turbo'],
    visionModels: ['qwen-vl-max', 'qwen-vl-plus'],
  },
  {
    id: 'moonshot',
    name: '月之暗面 Kimi',
    baseUrl: 'https://api.moonshot.cn/v1',
    textModels: ['moonshot-v1-32k', 'moonshot-v1-128k'],
    visionModels: ['moonshot-v1-8k-vision-preview'],
  },
  {
    id: 'zhipu',
    name: '智谱 GLM',
    baseUrl: 'https://open.bigmodel.cn/api/paas/v4',
    textModels: ['glm-4-plus', 'glm-4-flash'],
    visionModels: ['glm-4v-plus'],
    ttsModels: ['glm-tts'],
  },
  {
    id: 'openai',
    name: 'OpenAI',
    baseUrl: 'https://api.openai.com/v1',
    textModels: ['gpt-4.1-mini', 'gpt-4o-mini'],
    visionModels: ['gpt-4.1-mini', 'gpt-4o'],
    ttsModels: ['gpt-4o-mini-tts', 'tts-1', 'tts-1-hd'],
  },
  {
    id: 'siliconflow',
    name: '硅基流动 SiliconFlow',
    baseUrl: 'https://api.siliconflow.cn/v1',
    textModels: ['Qwen/Qwen3-32B', 'deepseek-ai/DeepSeek-V3'],
    visionModels: ['Qwen/Qwen2.5-VL-72B-Instruct'],
    ttsModels: ['FunAudioLLM/CosyVoice2-0.5B', 'fishaudio/fish-speech-1.5'],
  },
  {
    id: 'custom',
    name: 'OpenAI 兼容（自建 / 中转网关）',
    baseUrl: '',
    textModels: [],
    visionModels: [],
    ttsModels: [],
    custom: true,
    note: '支持 /chat/completions 与可选 /audio/speech 语音合成',
  },
]

/** 从预设生成一条配置。**不带 Key**：老师自己填之前一律是"未配置"。 */
export function providerFromPreset(presetId: string, id = `p-${presetId}`): ProviderConfig {
  const preset = providerPresets.find((p) => p.id === presetId) ?? providerPresets[0]
  return {
    id,
    presetId: preset.id,
    name: preset.name,
    baseUrl: preset.baseUrl,
    keySet: false,
    textModel: preset.textModels[0] ?? '',
    visionModel: preset.visionModels[0] ?? '',
    ttsModel: preset.ttsModels?.[0] ?? '',
    thinking: preset.thinking ?? 'auto',
    enabled: true,
    isDefault: false,
    status: 'untested',
    createdAt: localStamp(),
  }
}

export interface ModelOptionGroup {
  label: string
  options: string[]
}

const TTS_HINT_RE = /(?:^|[-_/])(tts|speech|cosyvoice|fish-speech|indextts|kokoro|bark|voice|audio)/i
const NON_CHAT_HINT_RE = /(?:^|[-_/])(tts|asr|embedding|embed|rerank|whisper|realtime|audio|wanx|wan2|flux|dall-e|image-edit|moderation|s2s|paraformer|cosyvoice)/i

/**
 * 将「预设模型 + 当前已选 + 从该 Key 拉取的全部模型」整理成分组列表：
 * - 视觉下拉框优先把疑似视觉/多模态模型排在第一组；
 * - 语音下拉框优先把疑似语音合成模型排在第一组；
 * - 文本下拉框优先把常用/对话模型排在前面，同时保留该 Key 下全部模型（支持搜索与手动输入）。
 */
export function buildModelGroups(
  role: 'text' | 'vision' | 'tts',
  remoteModels: string[] | undefined,
  presetModels: string[] | undefined,
  currentModel: string | undefined,
): ModelOptionGroup[] {
  const remote = (remoteModels ?? []).map((m) => m.trim()).filter(Boolean)
  const presets = (presetModels ?? []).map((m) => m.trim()).filter(Boolean)
  const current = (currentModel ?? '').trim()

  if (!remote.length) {
    const flat = [...new Set([current, ...presets].filter(Boolean))]
    return flat.length ? [{ label: '预设模型', options: flat }] : []
  }

  const used = new Set<string>()
  const take = (list: string[]) => {
    const out: string[] = []
    for (const m of list) {
      if (m && !used.has(m)) {
        used.add(m)
        out.push(m)
      }
    }
    return out
  }

  if (role === 'tts') {
    const likelyTts = remote.filter((m) => TTS_HINT_RE.test(m) && !/asr|whisper|transcribe/i.test(m))
    const primary = take([current, ...presets, ...likelyTts])
    const others = take(remote)
    const groups: ModelOptionGroup[] = []
    if (primary.length) groups.push({ label: `推荐 / 语音合成模型（${primary.length}）`, options: primary })
    if (others.length) groups.push({ label: `该 Key 其余模型（${others.length}）`, options: others })
    return groups
  }

  if (role === 'vision') {
    const likelyVision = remote.filter((m) => VISION_HINT_RE.test(m) && !/realtime/i.test(m))
    const primary = take([current, ...presets.filter((m) => remote.includes(m)), ...likelyVision])
    const others = take(remote)
    const groups: ModelOptionGroup[] = []
    if (primary.length) groups.push({ label: `推荐 / 视觉与多模态（${primary.length}）`, options: primary })
    if (others.length) groups.push({ label: `该 Key 其余模型（${others.length}）`, options: others })
    return groups
  }

  const chatRemote = remote.filter((m) => !NON_CHAT_HINT_RE.test(m))
  const otherRemote = remote.filter((m) => NON_CHAT_HINT_RE.test(m))
  const recommended = take([current, ...presets.filter((m) => remote.includes(m))])
  const availableChat = take(chatRemote)
  const availableOther = take(otherRemote)

  const groups: ModelOptionGroup[] = []
  if (recommended.length) groups.push({ label: '当前 / 常用模型', options: recommended })
  if (availableChat.length) groups.push({ label: `该 Key 可用对话模型（${availableChat.length}）`, options: availableChat })
  if (availableOther.length) groups.push({ label: `其他模型（${availableOther.length}）`, options: availableOther })
  return groups
}
