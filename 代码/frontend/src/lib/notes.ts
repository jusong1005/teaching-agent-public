/**
 * 讲义的结构化处理。
 *
 * 约定（与 `mock/data.ts` 的示例讲义、以及未来后端产出一致）：
 *   `# `  小节标题
 *   `- `  要点
 *   `> `  AI 补充（导出时用不同样式区分来源）
 *   `> 拓展（…）：`  只进讲义、**不进视频**的内容——时长不够时，要点就被降级到这里
 *   其余  课件原文段落
 */

export type NoteBlockKind = 'heading' | 'bullet' | 'ai' | 'paragraph' | 'extra'

export interface NoteBlock {
  kind: NoteBlockKind
  text: string
}

/** 拓展区的行首标记：这些内容不计入「要讲多久」 */
export const EXTRA_MARK = '> 拓展'

export function parseNoteBlocks(text: string): NoteBlock[] {
  return text
    .split('\n')
    .map((line) => line.trim())
    .filter((line) => line.length > 0)
    .map((line) => {
      if (line.startsWith('# ')) return { kind: 'heading' as const, text: line.slice(2) }
      if (line.startsWith('- ')) return { kind: 'bullet' as const, text: line.slice(2) }
      if (line.startsWith(EXTRA_MARK)) return { kind: 'extra' as const, text: line.replace(/^>\s*/, '') }
      if (line.startsWith('> ')) return { kind: 'ai' as const, text: line.slice(2) }
      return { kind: 'paragraph' as const, text: line }
    })
}

/** 这一页「要念出来」的字数：讲义里除拓展区以外的内容（不含 markdown 标记） */
export function spokenChars(text: string): number {
  return parseNoteBlocks(text)
    .filter((b) => b.kind !== 'extra')
    .reduce((sum, b) => sum + b.text.replace(/\s/g, '').length, 0)
}

export interface TrimResult {
  text: string
  /** 被降级为「拓展」的块数 */
  moved: number
  /** 降级前后的可讲字数 */
  before: number
  after: number
}

/**
 * 把讲义裁到字数预算：**从后往前**把要点 / AI 补充 / 段落降级成拓展区内容。
 *
 * 为什么不是直接删：这些内容对复习仍有价值，只是这一版视频讲不完。
 * 老师要能看见"哪些话被挪走了"，而不是发现讲义莫名少了一截。标题永远保留。
 */
export function trimNotesToBudget(text: string, budgetChars: number): TrimResult {
  const lines = text.split('\n')
  const before = spokenChars(text)
  if (before <= budgetChars) {
    return { text, moved: 0, before, after: before }
  }

  // 可让位的行：从后往前，优先降级要点，其次 AI 补充，最后段落；标题永不动
  const priority: Record<string, number> = { bullet: 0, ai: 1, paragraph: 2 }
  const candidates = lines
    .map((line, index) => {
      const t = line.trim()
      if (t.startsWith('- ')) return { index, rank: priority.bullet, chars: t.slice(2).replace(/\s/g, '').length }
      if (t.startsWith('> ') && !t.startsWith(EXTRA_MARK)) {
        return { index, rank: priority.ai, chars: t.replace(/^>\s*/, '').replace(/\s/g, '').length }
      }
      if (t && !t.startsWith('#') && !t.startsWith('>')) {
        return { index, rank: priority.paragraph, chars: t.replace(/\s/g, '').length }
      }
      return null
    })
    .filter((x): x is { index: number; rank: number; chars: number } => x !== null)
    .sort((a, b) => (a.rank === b.rank ? b.index - a.index : a.rank - b.rank))

  const movedLines = new Set<number>()
  let spoken = before
  for (const c of candidates) {
    if (spoken <= budgetChars) break
    movedLines.add(c.index)
    spoken -= c.chars
  }

  const kept: string[] = []
  const extra: string[] = []
  lines.forEach((line, index) => {
    if (!movedLines.has(index)) {
      kept.push(line)
      return
    }
    const t = line.trim()
    if (t.startsWith('- ')) extra.push(`${EXTRA_MARK}：· ${t.slice(2)}`)
    else if (t.startsWith('> ')) extra.push(`${EXTRA_MARK}：${t.replace(/^>\s*/, '')}`)
    else extra.push(`${EXTRA_MARK}：${t}`)
  })

  const tail = kept.join('\n').replace(/\s+$/, '')
  const body = extra.length
    ? `${tail}\n\n${EXTRA_MARK}（时长不够，本节视频不讲这些；留作复习）：\n${extra.join('\n')}`
    : tail
  return { text: body, moved: extra.length, before, after: spoken }
}
