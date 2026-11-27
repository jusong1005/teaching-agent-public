/**
 * 时长预算 —— 这是 `代码/backend/src/lectio/pacing.py` 的 TS 移植版。
 *
 * **现在没有任何地方 import 它**（界面上的时长数字都来自后端的 pacing.json）。
 * 2026-11-17 后端改成「时长是上限、每页按讲义字数 × 1.5 封顶、整章按内容水填充」，这里没跟着改；
 * 哪天要在前端实时预估时长，先照后端 `audit()` / `content_cap()` / `fill_minutes()` 重写。
 *
 * **为什么要在前端再实现一遍**：时长是老师最直观的旋钮（"这次要 25 分钟"），
 * 界面上必须实时算出「这个时长意味着每节几分钟、每页讲多少字、哪些内容得让位」。
 * 如果前后端各写一套算法，界面上的数字就会和真实跑出来的结果对不上——
 * 所以这里的常量与公式与后端**逐条对应**，改后端时这里要一起改。
 *
 * 与后端的对应关系：
 *   CHARS_PER_MIN / TRANSITION_SECONDS / BUFFER_RATIO … → pacing.py 顶部常量
 *   charBudgetForSection()   → pacing.py:188
 *   allocatePageBudgets()    → pacing.py:213
 *   auditPacing()            → pacing.py:507 `audit()`（含 effective = min(节上限, 整章÷节数)）
 */

/** 实测校准值：edge-tts 晓晓 +0%，合成后对账 244（后端默认 243） */
export const CHARS_PER_MIN = 244
/** 每页转场留 3 秒（翻页、停顿） */
export const TRANSITION_SECONDS = 3
/** 额外余量比例；后端默认 0（调研文档里提过 12%，没有启用） */
export const BUFFER_RATIO = 0
/** 每页预算下限：封面页也得说两句 */
export const MIN_PAGE_BUDGET = 30
/** 每页预算上限 */
export const MAX_PAGE_BUDGET = 600
/** 分配权重时，页面内容量的夹取范围 */
export const MIN_WEIGHT = 60
export const MAX_WEIGHT = 400
/** 超预算 10% 以上才值得压缩一次 */
export const OVERRUN_TOLERANCE = 1.1
/** 低于预算 85% 算「讲不够」，要补一次 */
export const MIN_FILL_RATIO = 0.85
/** 封面 / 目录这类「还没进正文」的组只给 2 分钟 */
export const UNLABELED_MINUTES = 2
export const UNLABELED_SECTION = '未分节'
/** 单节时长下限：再短不如并到相邻小节讲（默认 4 分钟） */
export const MIN_SECTION_MINUTES = 4
/** 单节时长上限：一节讲太久学生会断线（默认 25 分钟） */
export const MAX_SECTION_MINUTES = 25

export function estimateSeconds(chars: number, charsPerMin = CHARS_PER_MIN): number {
  return (Math.max(0, chars) / Math.max(1, charsPerMin)) * 60
}

export function formatTime(seconds: number): string {
  const total = Math.max(0, Math.round(seconds))
  return `${Math.floor(total / 60)}:${String(total % 60).padStart(2, '0')}`
}

/**
 * 一节的口播字数预算（对应 pacing.py:188）。
 *
 *     gross    = 目标分钟 × 60
 *     reserved = 每页转场 3 秒 × 页数 + gross × buffer
 *     usable   = gross − reserved
 *     字数预算  = usable / 60 × 语速
 */
export function charBudgetForSection(
  nPages: number,
  targetMinutes: number,
  charsPerMin = CHARS_PER_MIN,
  bufferRatio = BUFFER_RATIO,
): number {
  const n = Math.max(0, Math.floor(nPages))
  if (n === 0) return 0
  const gross = Math.max(0, targetMinutes) * 60
  const reserved = TRANSITION_SECONDS * n + bufferRatio * gross
  const usable = Math.max(0, gross - reserved)
  return Math.floor((usable / 60) * Math.max(0, charsPerMin))
}

/**
 * 把整章时长分到各小节（对应后端 `audit()` 里 `effective = min(节上限, 整章÷节数)` 的位置，
 * 但**有意做了改进**）。
 *
 * 后端对每个小节给同样的时长：第1章 5 个小节、目标 90 分钟 → 每节 18 分钟。
 * 问题是各节页数并不相同——1.5 节只有 2 页也拿 18 分钟，于是永远显示「讲不够 30%」，
 * 老师看到的是"我没做完"，而其实是分配不公平。
 *
 * 所以这里按**内容量加权**分配（权重 = 小节内各页内容量，夹在 60~400 之间，
 * 与后端 `allocate_page_budgets` 用的权重同一口径），并夹在 [min, max] 之间；
 * 夹到边界的节退出，剩下的时间按权重重新分给其余节（水填充），
 * 这样「目标 90 分钟」在各节上是真能落地的。
 */
export function allocateSectionMinutes(
  weights: number[],
  totalMinutes: number,
  options: { min?: number; max?: number; mode?: 'weighted' | 'equal' } = {},
): number[] {
  const n = weights.length
  if (!n) return []
  const min = options.min ?? MIN_SECTION_MINUTES
  const max = options.max ?? MAX_SECTION_MINUTES
  if (options.mode === 'equal') {
    return new Array(n).fill(totalMinutes / n)
  }

  const out = new Array(n).fill(0)
  const active = new Set(weights.map((_, i) => i))
  let remaining = Math.max(0, totalMinutes)
  let guard = 0

  while (active.size && guard < 50) {
    guard += 1
    const wSum = [...active].reduce((s, i) => s + weights[i], 0) || 1
    let clamped = false
    for (const i of [...active]) {
      const share = remaining * (weights[i] / wSum)
      if (share < min) {
        out[i] = min
        remaining -= min
        active.delete(i)
        clamped = true
      } else if (share > max) {
        out[i] = max
        remaining -= max
        active.delete(i)
        clamped = true
      }
    }
    if (!clamped) {
      const wSum2 = [...active].reduce((s, i) => s + weights[i], 0) || 1
      for (const i of active) out[i] = (remaining * weights[i]) / wSum2
      active.clear()
    }
  }
  return out
}

/**
 * 把**一节**的总预算按内容权重分到各页（对应 pacing.py:213，保持与后端一致）。
 * 内容多的页多分，封面/目录少分；保证总和不超过 totalBudget，
 * 顶超时从最长的页往下削；削不动就如实超着，交给审计标出来。
 */
export function allocatePageBudgets(
  weights: number[],
  totalBudget: number,
  minPage = MIN_PAGE_BUDGET,
  maxPage = MAX_PAGE_BUDGET,
): number[] {
  if (!weights.length) return []
  const n = weights.length
  if (totalBudget <= 0) return new Array(n).fill(minPage)

  const w = weights.map((x) => Math.min(MAX_WEIGHT, Math.max(MIN_WEIGHT, x)))
  const scale = totalBudget / w.reduce((a, b) => a + b, 0)
  const out = w.map((x) => Math.max(minPage, Math.min(maxPage, Math.round(x * scale))))

  let over = out.reduce((a, b) => a + b, 0) - totalBudget
  if (over > 0) {
    const order = out.map((v, i) => [v, i]).sort((a, b) => b[0] - a[0]).map(([, i]) => i)
    let guard = 0
    while (over > 0 && guard < 10000) {
      let changed = false
      for (const i of order) {
        if (over <= 0) break
        if (out[i] > minPage) {
          out[i] -= 1
          over -= 1
          changed = true
        }
      }
      if (!changed) break
      guard += 1
    }
  }
  return out
}

/* ------------------------------------------------------------------ 审计 */

export interface PacingInputPage {
  no: number
  section: string
  sectionName: string
  /** 这一页现在要讲多少字（讲义/讲稿的实际字数） */
  chars: number
}

export interface PacingPageRow {
  no: number
  section: string
  chars: number
  budget: number
  seconds: number
  over: boolean
  /** 超出 10% 以上，值得压一次 */
  severe: boolean
  /** 低于 85%，讲不够，要补一次 */
  under: boolean
}

export interface PacingSectionRow {
  section: string
  name: string
  pages: number[]
  chars: number
  budget: number
  seconds: number
  targetMinutes: number
  over: boolean
  short: boolean
}

export interface PacingAudit {
  chapterMinutes: number
  /** 老师设的「单节不超时」安全阀（仅 autoSectionMinutes=false 时生效） */
  sectionMinutes: number
  /** 「每节上限跟随整章目标」——推荐开（见 auditPacing 的说明） */
  autoSectionMinutes: boolean
  /** 时长分配方式：按内容量加权（默认）还是等分 */
  allocation: 'weighted' | 'equal'
  /** 加权后各节时长的**平均**分钟数（只用于一句话概括，逐节真实值看 sections[].targetMinutes） */
  averageSectionMinutes: number
  /** 加权后各节时长的最小 / 最大值 */
  sectionMinutesMin: number
  sectionMinutesMax: number
  charsPerMin: number
  totalChars: number
  totalSeconds: number
  /** 把每页预算讲满能讲多久（口播）——这才是"这个目标时长能装多少内容" */
  capacitySeconds: number
  /** 每页转场 3 秒的合计：这部分不算口播，但占用课堂时间 */
  transitionSeconds: number
  sections: PacingSectionRow[]
  rows: PacingPageRow[]
  chapterOver: boolean
  chapterShort: boolean
  shortfallSeconds: number
  overPages: PacingPageRow[]
  underPages: PacingPageRow[]
  overSections: PacingSectionRow[]
}

/**
 * 算好每页预算并给出时长账（对应 pacing.py:507，但时长分配做了改进）。
 *
 * **整章时长怎么分到各节**：
 *   后端：`effective = min(单节上限, 整章目标 ÷ 小节数)`，每节**一样多**。
 *         第1章 5 个小节、目标 90 分钟 → 每节 18 分钟；但 1.5 节只有 2 页也拿 18 分钟，
 *         所以它永远显示「讲不够 30%」——老师看到的是"我没做完"，其实是分配不公平。
 *   这里：`allocation = 'weighted'`（默认）按内容量加权，并夹在
 *         [MIN_SECTION_MINUTES, MAX_SECTION_MINUTES] 之间，用**水填充**保证总时长仍然落地。
 *         `allocation = 'equal'` 可以退回后端那种等分，用于对照。
 *   「未编号」的封面/目录组不参与加权，固定 2 分钟，并且这 2 分钟从整章目标里先扣掉。
 *
 * 节内部到页的分配、每页预算公式、超支与讲不够的判定，**都与后端逐条一致**
 * （这样界面上算出来的每页预算拿去跟后端跑出来的结果对得上）。
 */
export function auditPacing(
  pages: PacingInputPage[],
  options: {
    chapterMinutes: number
    sectionMinutes?: number
    charsPerMin?: number
    autoSectionMinutes?: boolean
    allocation?: 'weighted' | 'equal'
    minSectionMinutes?: number
    maxSectionMinutes?: number
  },
): PacingAudit {
  const { chapterMinutes } = options
  const sectionMinutes = options.sectionMinutes ?? 10
  const charsPerMin = options.charsPerMin ?? CHARS_PER_MIN
  const autoSectionMinutes = options.autoSectionMinutes ?? true
  const allocation = options.allocation ?? 'weighted'

  // 按小节分组，保持原始顺序
  const groups: { key: string; name: string; members: PacingInputPage[] }[] = []
  for (const p of pages) {
    const key = p.section || UNLABELED_SECTION
    let g = groups.find((x) => x.key === key)
    if (!g) {
      g = { key, name: p.sectionName, members: [] }
      groups.push(g)
    }
    g.members.push(p)
  }

  const realGroups = groups.filter((g) => g.key !== UNLABELED_SECTION)
  const hasUnlabeled = realGroups.length !== groups.length
  const nReal = realGroups.length

  // 权重：小节内各页内容量（与后端每页权重同一夹取口径）
  const weights = realGroups.map((g) =>
    g.members.reduce((s, m) => s + Math.min(MAX_WEIGHT, Math.max(MIN_WEIGHT, m.chars)), 0),
  )

  let targets: number[] = []
  if (autoSectionMinutes) {
    const usable = chapterMinutes - (hasUnlabeled ? UNLABELED_MINUTES : 0)
    targets = allocateSectionMinutes(weights, usable, {
      mode: allocation,
      min: options.minSectionMinutes ?? MIN_SECTION_MINUTES,
      max: options.maxSectionMinutes ?? MAX_SECTION_MINUTES,
    })
  } else {
    // 后端默认行为：单节上限压制 + 等分
    const effective = nReal > 0 && chapterMinutes > 0 ? Math.min(sectionMinutes, chapterMinutes / nReal) : sectionMinutes
    targets = realGroups.map(() => effective)
  }

  const averageSectionMinutes = targets.length ? targets.reduce((a, b) => a + b, 0) / targets.length : sectionMinutes
  const sectionMinutesMin = targets.length ? Math.min(...targets) : sectionMinutes
  const sectionMinutesMax = targets.length ? Math.max(...targets) : sectionMinutes
  const targetByKey = new Map<string, number>()
  realGroups.forEach((g, i) => targetByKey.set(g.key, targets[i]))

  const sections: PacingSectionRow[] = []
  const rows: PacingPageRow[] = []

  for (const g of groups) {
    const target = g.key === UNLABELED_SECTION ? UNLABELED_MINUTES : (targetByKey.get(g.key) ?? sectionMinutes)
    const totalBudget = charBudgetForSection(g.members.length, target, charsPerMin)
    const budgets = allocatePageBudgets(
      g.members.map((m) => m.chars),
      totalBudget,
      MIN_PAGE_BUDGET,
      Math.max(MAX_PAGE_BUDGET, totalBudget),
    )

    const sec: PacingSectionRow = {
      section: g.key,
      name: g.name,
      pages: [],
      chars: 0,
      budget: 0,
      seconds: 0,
      targetMinutes: target,
      over: false,
      short: false,
    }

    g.members.forEach((m, i) => {
      const budget = budgets[i] ?? MIN_PAGE_BUDGET
      const seconds = estimateSeconds(m.chars, charsPerMin)
      const row: PacingPageRow = {
        no: m.no,
        section: g.key,
        chars: m.chars,
        budget,
        seconds,
        over: m.chars > budget,
        severe: m.chars > budget * OVERRUN_TOLERANCE,
        under: m.chars < budget * MIN_FILL_RATIO,
      }
      rows.push(row)
      sec.pages.push(m.no)
      sec.chars += m.chars
      sec.budget += budget
      sec.seconds += seconds
    })

    sec.over = sec.seconds > sec.targetMinutes * 60
    sec.short = sec.seconds < sec.targetMinutes * 60 * MIN_FILL_RATIO
    sections.push(sec)
  }

  const totalChars = rows.reduce((s, r) => s + r.chars, 0)
  const totalSeconds = rows.reduce((s, r) => s + r.seconds, 0)
  const totalBudgetChars = rows.reduce((s, r) => s + r.budget, 0)

  return {
    chapterMinutes,
    sectionMinutes,
    autoSectionMinutes,
    allocation,
    averageSectionMinutes,
    sectionMinutesMin,
    sectionMinutesMax,
    charsPerMin,
    totalChars,
    totalSeconds,
    capacitySeconds: estimateSeconds(totalBudgetChars, charsPerMin),
    transitionSeconds: rows.length * TRANSITION_SECONDS,
    sections,
    rows,
    chapterOver: totalSeconds > chapterMinutes * 60,
    chapterShort: totalSeconds < chapterMinutes * 60 * MIN_FILL_RATIO,
    shortfallSeconds: Math.max(0, chapterMinutes * 60 - totalSeconds),
    overPages: rows.filter((r) => r.over),
    underPages: rows.filter((r) => r.under),
    overSections: sections.filter((s) => s.over),
  }
}
