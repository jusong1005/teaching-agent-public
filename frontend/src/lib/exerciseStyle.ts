import type { ExerciseStylePreset } from '@/api/client'

export interface ExerciseStyleOption {
  value: ExerciseStylePreset
  label: string
  shortLabel: string
  desc: string
}

export const EXERCISE_STYLE_OPTIONS: ExerciseStyleOption[] = [
  {
    value: 'standard',
    label: '标准均衡',
    shortLabel: '标准',
    desc: '默认推荐：兼顾核心概念理解、场景应用与误区辨析，难度分布均衡。',
  },
  {
    value: 'practical',
    label: '接地气 · 偏实用',
    shortLabel: '接地气',
    desc: '多结合日常应用、真实业务与工程微场景，少考死记硬背的纯概念定义。',
  },
  {
    value: 'graduate',
    label: '高阶拔高 · 研究生',
    shortLabel: '研究生',
    desc: '提升深度与区分度：侧重原理推导、边界剖析、方案权衡，允许适度学术延伸。',
  },
  {
    value: 'diagnostic',
    label: '易错排坑 · 案例诊断',
    shortLabel: '排坑',
    desc: '围绕实操高频踩坑、异常排查与易混概念辨析设计情境诊断题。',
  },
]

export const EXERCISE_PROMPT_CHIPS: string[] = [
  '出得更接地气，结合日常生活或职场实用场景',
  '面向研究生加大难度，侧重原理推导与方案权衡',
  '少考纯概念背诵，多考实际应用与易混对比',
  '结合典型工程案例或代码片段进行排错诊断',
]

export function exerciseStyleLabel(preset: ExerciseStylePreset): string {
  return EXERCISE_STYLE_OPTIONS.find((o) => o.value === preset)?.label ?? '标准均衡'
}

export function normalizeExercisePreset(raw: unknown): ExerciseStylePreset {
  return raw === 'practical' || raw === 'graduate' || raw === 'diagnostic' ? raw : 'standard'
}
