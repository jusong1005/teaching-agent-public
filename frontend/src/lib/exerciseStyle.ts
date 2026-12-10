import type { ExerciseStylePreset } from '@/api/client'

export interface ExerciseStyleOption {
  value: ExerciseStylePreset
  label: string
  shortLabel: string
  desc: string
  prompt: string
}

export const EXERCISE_STYLE_OPTIONS: ExerciseStyleOption[] = [
  {
    value: 'standard',
    label: '标准均衡',
    shortLabel: '标准',
    desc: '兼顾核心概念理解、场景应用与误区辨析，难度分布均衡',
    prompt: '兼顾核心概念理解、场景应用与误区辨析，题型与难度分布均衡。',
  },
  {
    value: 'practical',
    label: '接地气 · 偏实用',
    shortLabel: '接地气',
    desc: '多结合日常应用、真实业务与工程微场景，少考纯概念背诵',
    prompt: '命题尽量贴近日常生活、真实业务或工程实用场景，表达自然接地气；少考死记硬背的纯概念定义，多考实际应用与易混对比。',
  },
  {
    value: 'graduate',
    label: '高阶拔高 · 研究生',
    shortLabel: '研究生',
    desc: '面向研究生提升深度：侧重原理推导、边界剖析与方案权衡',
    prompt: '面向研究生提高题目深度与区分度，侧重核心原理推导、边界条件分析、方案权衡与综合应用，减少浅层记忆题。',
  },
  {
    value: 'diagnostic',
    label: '易错排坑 · 案例诊断',
    shortLabel: '排坑',
    desc: '围绕高频踩坑、异常排查与易混概念辨析设计案例诊断题',
    prompt: '结合典型工程案例或代码片段设计排错诊断题，聚焦学习与实践中的高频误区、边界特例和易混概念辨析。',
  },
]

export function exerciseStylePrompt(preset: ExerciseStylePreset): string {
  return EXERCISE_STYLE_OPTIONS.find((o) => o.value === preset)?.prompt ?? ''
}

export function exerciseStyleLabel(preset: ExerciseStylePreset): string {
  return EXERCISE_STYLE_OPTIONS.find((o) => o.value === preset)?.label ?? '标准均衡'
}

export function normalizeExercisePreset(raw: unknown): ExerciseStylePreset {
  return raw === 'practical' || raw === 'graduate' || raw === 'diagnostic' ? raw : 'standard'
}
