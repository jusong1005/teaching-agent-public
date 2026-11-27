import type { ScriptStylePreset } from '@/api/client'

export interface ScriptStyleOption {
  value: ScriptStylePreset
  label: string
  desc: string
}

export const SCRIPT_STYLE_OPTIONS: ScriptStyleOption[] = [
  {
    value: 'natural',
    label: '自然授课',
    desc: '默认推荐：真实大学课堂口语，长短句错落、平实流畅，去公文腔和 AI 套话。',
  },
  {
    value: 'concise',
    label: '精炼干货',
    desc: '节奏更紧凑，直击概念定义、参数对比与核心结论，适合时长紧或复习型微课。',
  },
  {
    value: 'conversational',
    label: '启发互动',
    desc: '语气更亲切轻松，适度穿插课堂设问与易错提醒，像面对面聊天讲课。',
  },
]

export function scriptStyleLabel(preset: ScriptStylePreset): string {
  return SCRIPT_STYLE_OPTIONS.find((o) => o.value === preset)?.label ?? '自然授课'
}
