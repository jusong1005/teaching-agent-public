/**
 * 讲义编辑页模块化工作区引擎（Pure TypeScript）
 *
 * 将编辑页拆分为 5 个职责清晰的独立工作区模块：
 *   - stage : 幻灯片舞台（核心主画布，始终存在，可一键专注最大化）
 *   - notes : 文稿编辑（讲义 / 讲稿 / 字幕 / 原文，可停靠右侧、左侧、最右栏或 PPT 下方）
 *   - ai    : AI 备课助手（可停靠左侧、右侧或最右栏，随时左右互换）
 *   - pages : 幻灯片缩略图导航（可停靠左侧或右侧）
 *   - gen   : 整章生成与参数（可停靠左侧或右侧）
 *
 * 拓扑采用经典 4 槽位（left / right / right2 / bottom）环绕主舞台（stage）：
 *   - 专注双栏    : [ PPT ] | [ 讲义 ]
 *   - AI 左三栏   : [ AI ] | [ PPT ] | [ 讲义 ]
 *   - AI 右三栏   : [ PPT ] | [ 讲义 ] | [ AI ]
 *   - 上下提词器  : [ (AI) ] | [ 上大 PPT / 下宽讲义 ]
 *   - 同时支持拖拽面板标题栏吸附换位、自定义保存多套个人排版、一键复位与全缝隙调宽。
 */

export type AuxPanelId = 'notes' | 'ai' | 'pages' | 'gen'
export type WorkspacePanelId = 'stage' | AuxPanelId
export type DockZone = 'left' | 'right' | 'right2' | 'bottom'

export interface WorkspaceWidths {
  left: number
  right: number
  right2: number
  bottomHeight: number
}

export interface WorkspaceLayoutState {
  presetId: string
  left: AuxPanelId | null
  right: AuxPanelId | null
  right2: AuxPanelId | null
  bottom: 'notes' | null
  widths: WorkspaceWidths
  preferredSlot: Record<AuxPanelId, DockZone>
}

export interface BuiltInPreset {
  id: 'focus' | 'studio-left' | 'studio-right' | 'presenter'
  name: string
  desc: string
  left: AuxPanelId | null
  right: AuxPanelId | null
  right2: AuxPanelId | null
  bottom: 'notes' | null
}

export interface SavedWorkspacePreset {
  id: string
  name: string
  left: AuxPanelId | null
  right: AuxPanelId | null
  right2: AuxPanelId | null
  bottom: 'notes' | null
  widths: WorkspaceWidths
}

export const PANEL_META: Record<WorkspacePanelId, { title: string; short: string; icon: string }> = {
  stage: { title: '幻灯片舞台', short: 'PPT', icon: 'presentation' },
  notes: { title: '文稿编辑', short: '文稿', icon: 'file' },
  ai: { title: 'AI 备课助手', short: 'AI', icon: 'sparkles' },
  pages: { title: '页面导航', short: '页面', icon: 'layout-grid' },
  gen: { title: '生成与参数', short: '生成', icon: 'sliders' },
}

export const BUILT_IN_PRESETS: readonly BuiltInPreset[] = [
  {
    id: 'focus',
    name: '专注双栏',
    desc: '大画幅 PPT + 右侧讲义，界面最安静',
    left: null,
    right: 'notes',
    right2: null,
    bottom: null,
  },
  {
    id: 'studio-left',
    name: 'AI 左三栏',
    desc: 'AI 在左、PPT 居中、讲义在右（零遮挡）',
    left: 'ai',
    right: 'notes',
    right2: null,
    bottom: null,
  },
  {
    id: 'studio-right',
    name: 'AI 右三栏',
    desc: '左 PPT → 中讲义 → 右 AI，视线顺滑从左到右',
    left: null,
    right: 'notes',
    right2: 'ai',
    bottom: null,
  },
  {
    id: 'presenter',
    name: '上下提词器',
    desc: '上方超大 PPT + 下方宽屏讲义，小屏开 AI 也宽敞',
    left: 'ai',
    right: null,
    right2: null,
    bottom: 'notes',
  },
] as const

export const DEFAULT_WIDTHS: WorkspaceWidths = {
  left: 314,
  right: 420,
  right2: 320,
  bottomHeight: 272,
}

const VALID_AUX = new Set<string>(['notes', 'ai', 'pages', 'gen'])
const VALID_ZONES = new Set<string>(['left', 'right', 'right2', 'bottom'])

const STORAGE_KEY = 'ta.editor.workspace.v1'
const CUSTOM_PRESETS_KEY = 'ta.editor.workspace.presets.v1'

export function createDefaultWorkspace(): WorkspaceLayoutState {
  return {
    presetId: 'focus',
    left: null,
    right: 'notes',
    right2: null,
    bottom: null,
    widths: { ...DEFAULT_WIDTHS },
    preferredSlot: {
      notes: 'right',
      ai: 'left',
      pages: 'left',
      gen: 'left',
    },
  }
}

function clamp(n: number, min: number, max: number): number {
  if (!Number.isFinite(n)) return min
  return Math.max(min, Math.min(max, Math.round(n)))
}

function asAux(v: unknown): AuxPanelId | null {
  return typeof v === 'string' && VALID_AUX.has(v) ? (v as AuxPanelId) : null
}

function asZone(v: unknown, fallback: DockZone): DockZone {
  return typeof v === 'string' && VALID_ZONES.has(v) ? (v as DockZone) : fallback
}

export function normalizeWorkspace(input: WorkspaceLayoutState): WorkspaceLayoutState {
  const seen = new Set<AuxPanelId>()
  const pick = (p: AuxPanelId | null): AuxPanelId | null => {
    if (!p || !VALID_AUX.has(p) || seen.has(p)) return null
    seen.add(p)
    return p
  }

  let left = pick(input.left)
  let right = pick(input.right)
  let right2 = pick(input.right2)
  const bottom: 'notes' | null = input.bottom === 'notes' && !seen.has('notes') ? (seen.add('notes'), 'notes') : null

  // 若 right 为空而 right2 有面板，自动前移，避免空列悬空
  if (!right && right2) {
    right = right2
    right2 = null
  }

  const widths: WorkspaceWidths = {
    left: clamp(input.widths?.left ?? DEFAULT_WIDTHS.left, 250, 460),
    right: clamp(input.widths?.right ?? DEFAULT_WIDTHS.right, 300, 680),
    right2: clamp(input.widths?.right2 ?? DEFAULT_WIDTHS.right2, 268, 460),
    bottomHeight: clamp(input.widths?.bottomHeight ?? DEFAULT_WIDTHS.bottomHeight, 180, 560),
  }

  const pref = input.preferredSlot ?? ({} as Record<AuxPanelId, DockZone>)
  const preferredSlot: Record<AuxPanelId, DockZone> = {
    notes: asZone(pref.notes, 'right'),
    ai: pref.ai === 'bottom' ? 'left' : asZone(pref.ai, 'left'),
    pages: pref.pages === 'bottom' ? 'left' : asZone(pref.pages, 'left'),
    gen: pref.gen === 'bottom' ? 'left' : asZone(pref.gen, 'left'),
  }

  const next: WorkspaceLayoutState = {
    presetId: input.presetId || 'custom',
    left,
    right,
    right2,
    bottom,
    widths,
    preferredSlot,
  }
  next.presetId = detectPresetId(next)
  return next
}

export function findPanelSlot(state: WorkspaceLayoutState, panel: AuxPanelId): DockZone | null {
  if (state.left === panel) return 'left'
  if (state.right === panel) return 'right'
  if (state.right2 === panel) return 'right2'
  if (state.bottom === panel) return 'bottom'
  return null
}

export function isPanelVisible(state: WorkspaceLayoutState, panel: WorkspacePanelId): boolean {
  if (panel === 'stage') return true
  return findPanelSlot(state, panel) !== null
}

export function allowedDropZonesFor(panel: AuxPanelId): DockZone[] {
  if (panel === 'notes') return ['left', 'right', 'right2', 'bottom']
  return ['left', 'right', 'right2']
}

export function detectPresetId(
  state: WorkspaceLayoutState,
  customPresets: readonly SavedWorkspacePreset[] = [],
): string {
  for (const p of BUILT_IN_PRESETS) {
    if (
      state.left === p.left &&
      state.right === p.right &&
      state.right2 === p.right2 &&
      state.bottom === p.bottom
    ) {
      return p.id
    }
  }
  for (const cp of customPresets) {
    if (
      state.left === cp.left &&
      state.right === cp.right &&
      state.right2 === cp.right2 &&
      state.bottom === cp.bottom
    ) {
      return cp.id
    }
  }
  return 'custom'
}

export function applyBuiltInPreset(
  state: WorkspaceLayoutState,
  presetId: BuiltInPreset['id'],
): WorkspaceLayoutState {
  const preset = BUILT_IN_PRESETS.find((p) => p.id === presetId)
  if (!preset) return state
  const preferredSlot = { ...state.preferredSlot }
  if (preset.left) preferredSlot[preset.left] = 'left'
  if (preset.right) preferredSlot[preset.right] = 'right'
  if (preset.right2) preferredSlot[preset.right2] = 'right2'
  if (preset.bottom) preferredSlot[preset.bottom] = 'bottom'

  return normalizeWorkspace({
    ...state,
    presetId: preset.id,
    left: preset.left,
    right: preset.right,
    right2: preset.right2,
    bottom: preset.bottom,
    preferredSlot,
  })
}

export function applySavedPreset(
  state: WorkspaceLayoutState,
  preset: SavedWorkspacePreset,
): WorkspaceLayoutState {
  const preferredSlot = { ...state.preferredSlot }
  if (preset.left) preferredSlot[preset.left] = 'left'
  if (preset.right) preferredSlot[preset.right] = 'right'
  if (preset.right2) preferredSlot[preset.right2] = 'right2'
  if (preset.bottom) preferredSlot[preset.bottom] = 'bottom'

  return normalizeWorkspace({
    ...state,
    presetId: preset.id,
    left: preset.left,
    right: preset.right,
    right2: preset.right2,
    bottom: preset.bottom,
    widths: { ...preset.widths },
    preferredSlot,
  })
}

/** 独立开关任意辅助工作区面板：关闭前记住原槽位，再次打开自动回到原位或合理空闲位 */
export function togglePanel(state: WorkspaceLayoutState, panel: AuxPanelId, forceOpen?: boolean): WorkspaceLayoutState {
  const current = findPanelSlot(state, panel)
  const wantOpen = forceOpen ?? current === null

  if (!wantOpen) {
    if (!current) return state
    const preferredSlot = { ...state.preferredSlot, [panel]: current }
    return normalizeWorkspace({
      ...state,
      left: state.left === panel ? null : state.left,
      right: state.right === panel ? null : state.right,
      right2: state.right2 === panel ? null : state.right2,
      bottom: state.bottom === panel ? null : state.bottom,
      preferredSlot,
    })
  }

  if (current) return state

  const next: WorkspaceLayoutState = {
    ...state,
    preferredSlot: { ...state.preferredSlot },
  }
  const target = next.preferredSlot[panel] || (panel === 'notes' ? 'right' : 'left')

  if (target === 'bottom' && panel === 'notes') {
    next.bottom = 'notes'
    return normalizeWorkspace(next)
  }

  if (target === 'right2') {
    if (!next.right) {
      next.right = panel
    } else if (!next.right2) {
      next.right2 = panel
    } else {
      // right2 已占则替换 right2，保留核心 right（通常是讲义）
      next.right2 = panel
    }
    return normalizeWorkspace(next)
  }

  if (target === 'right') {
    if (!next.right) {
      next.right = panel
    } else if (!next.right2) {
      // 右侧已有面板（如 AI），把讲义插到 right、原面板顺移至 right2
      if (panel === 'notes') {
        next.right2 = next.right
        next.right = 'notes'
      } else {
        next.right2 = panel
      }
    } else if (panel === 'notes') {
      next.right = 'notes'
    } else {
      next.right2 = panel
    }
    return normalizeWorkspace(next)
  }

  // target === 'left'
  // 左侧若已有其它辅助工具（pages/gen/ai）直接平滑替换；若左侧是 notes 则改停到空闲侧
  if (next.left === 'notes' && panel !== 'notes') {
    if (!next.right) next.right = panel
    else if (!next.right2) next.right2 = panel
    else next.left = panel
  } else {
    next.left = panel
  }
  return normalizeWorkspace(next)
}

/** 拖拽吸附 / 换位：把 panel 停靠到 targetZone，如目标位已有面板则智能互换而非粗暴丢弃 */
export function dockPanelTo(
  state: WorkspaceLayoutState,
  panel: AuxPanelId,
  targetZone: DockZone,
): WorkspaceLayoutState {
  if (targetZone === 'bottom' && panel !== 'notes') return state
  const sourceZone = findPanelSlot(state, panel)
  if (sourceZone === targetZone) return state

  const next: WorkspaceLayoutState = {
    ...state,
    preferredSlot: { ...state.preferredSlot, [panel]: targetZone },
  }

  // 读取目标位现有面板
  const occupant: AuxPanelId | null =
    targetZone === 'left'
      ? next.left
      : targetZone === 'right'
        ? next.right
        : targetZone === 'right2'
          ? next.right2
          : next.bottom

  // 先把拖拽源从原位置摘出
  if (sourceZone === 'left') next.left = null
  else if (sourceZone === 'right') next.right = null
  else if (sourceZone === 'right2') next.right2 = null
  else if (sourceZone === 'bottom') next.bottom = null

  // 放到目标槽位
  if (targetZone === 'left') next.left = panel
  else if (targetZone === 'right') next.right = panel
  else if (targetZone === 'right2') next.right2 = panel
  else if (targetZone === 'bottom') next.bottom = 'notes'

  // 目标槽位原本有人：尽量互换到原位置或空槽位，不意外关掉用户的面板
  if (occupant && occupant !== panel) {
    const canMoveOccupantToSource =
      sourceZone !== null && (sourceZone !== 'bottom' || occupant === 'notes')

    if (canMoveOccupantToSource) {
      if (sourceZone === 'left') next.left = occupant
      else if (sourceZone === 'right') next.right = occupant
      else if (sourceZone === 'right2') next.right2 = occupant
      else if (sourceZone === 'bottom' && occupant === 'notes') next.bottom = 'notes'
      next.preferredSlot[occupant] = sourceZone
    } else if (targetZone === 'right' && !next.right2) {
      next.right2 = occupant
      next.preferredSlot[occupant] = 'right2'
    } else if (targetZone === 'right2' && !next.right) {
      next.right = occupant
      next.preferredSlot[occupant] = 'right'
    } else if (!next.left) {
      next.left = occupant
      next.preferredSlot[occupant] = 'left'
    } else if (!next.right) {
      next.right = occupant
      next.preferredSlot[occupant] = 'right'
    } else if (!next.right2) {
      next.right2 = occupant
      next.preferredSlot[occupant] = 'right2'
    }
  }

  return normalizeWorkspace(next)
}

/** 一键互换 AI 助手在左侧 / 右侧的位置 */
export function swapAiSide(state: WorkspaceLayoutState): WorkspaceLayoutState {
  const aiSlot = findPanelSlot(state, 'ai')
  if (!aiSlot) {
    const nextPref: DockZone = state.preferredSlot.ai === 'left' ? 'right2' : 'left'
    return togglePanel({ ...state, preferredSlot: { ...state.preferredSlot, ai: nextPref } }, 'ai', true)
  }
  if (aiSlot === 'left') {
    const target: DockZone = state.right ? 'right2' : 'right'
    return dockPanelTo(state, 'ai', target)
  }
  return dockPanelTo(state, 'ai', 'left')
}

export function loadWorkspaceState(): WorkspaceLayoutState {
  try {
    const raw = localStorage.getItem(STORAGE_KEY)
    if (!raw) {
      // 兼容旧版 ta.editor.layout 偏好
      const legacyLayout = localStorage.getItem('ta.editor.layout')
      const base = createDefaultWorkspace()
      if (legacyLayout === 'stack') {
        return normalizeWorkspace({ ...base, left: null, right: null, bottom: 'notes' })
      }
      return base
    }
    const parsed = JSON.parse(raw) as Partial<WorkspaceLayoutState>
    const base = createDefaultWorkspace()
    return normalizeWorkspace({
      presetId: typeof parsed.presetId === 'string' ? parsed.presetId : 'custom',
      left: asAux(parsed.left),
      right: asAux(parsed.right),
      right2: asAux(parsed.right2),
      bottom: parsed.bottom === 'notes' ? 'notes' : null,
      widths: {
        left: Number(parsed.widths?.left) || base.widths.left,
        right: Number(parsed.widths?.right) || base.widths.right,
        right2: Number(parsed.widths?.right2) || base.widths.right2,
        bottomHeight: Number(parsed.widths?.bottomHeight) || base.widths.bottomHeight,
      },
      preferredSlot: {
        ...base.preferredSlot,
        ...(parsed.preferredSlot ?? {}),
      },
    })
  } catch {
    return createDefaultWorkspace()
  }
}

export function saveWorkspaceState(state: WorkspaceLayoutState): void {
  try {
    localStorage.setItem(STORAGE_KEY, JSON.stringify(state))
  } catch {
    /* 存不了不影响使用 */
  }
}

export function loadCustomPresets(): SavedWorkspacePreset[] {
  try {
    const raw = localStorage.getItem(CUSTOM_PRESETS_KEY)
    if (!raw) return []
    const parsed = JSON.parse(raw)
    if (!Array.isArray(parsed)) return []
    return parsed
      .filter((it): it is SavedWorkspacePreset => Boolean(it && typeof it.id === 'string' && typeof it.name === 'string'))
      .slice(0, 8)
      .map((it) => ({
        id: it.id,
        name: it.name.trim().slice(0, 18) || '自定义排版',
        left: asAux(it.left),
        right: asAux(it.right),
        right2: asAux(it.right2),
        bottom: it.bottom === 'notes' ? 'notes' : null,
        widths: {
          left: clamp(Number(it.widths?.left) || DEFAULT_WIDTHS.left, 250, 460),
          right: clamp(Number(it.widths?.right) || DEFAULT_WIDTHS.right, 300, 680),
          right2: clamp(Number(it.widths?.right2) || DEFAULT_WIDTHS.right2, 268, 460),
          bottomHeight: clamp(Number(it.widths?.bottomHeight) || DEFAULT_WIDTHS.bottomHeight, 180, 560),
        },
      }))
  } catch {
    return []
  }
}

export function saveCustomPresets(presets: SavedWorkspacePreset[]): void {
  try {
    localStorage.setItem(CUSTOM_PRESETS_KEY, JSON.stringify(presets.slice(0, 8)))
  } catch {
    /* 存不了不影响使用 */
  }
}
