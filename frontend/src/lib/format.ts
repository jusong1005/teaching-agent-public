/** 格式化函数（原来散在示例数据文件里，但它们是通用工具，跟"示例"没关系）。 */

/** [4,5,6,7,9] → 「4–7、9」；sep / dash 换成 ', ' / '-' 就是输入框里的写法 */
export function pageRanges(pages: number[], sep = '、', dash = '–'): string {
  const sorted = [...new Set(pages)].sort((a, b) => a - b)
  const out: string[] = []
  for (let i = 0; i < sorted.length; i++) {
    const start = sorted[i]
    while (i + 1 < sorted.length && sorted[i + 1] === sorted[i] + 1) i++
    out.push(sorted[i] === start ? String(start) : `${start}${dash}${sorted[i]}`)
  }
  return out.join(sep)
}

/** 「4-7, 9」「4–7、9」「4~7 9」→ [4,5,6,7,9]；超出 1~total 或写错返回错误说明 */
export function parsePages(text: string, total: number): { pages: number[]; error: string } {
  const pages = new Set<number>()
  const parts = text.split(/[,，、;；\s]+/).filter(Boolean)
  for (const part of parts) {
    const m = part.match(/^(\d+)(?:[-–—~～](\d+))?$/)
    if (!m) return { pages: [], error: `看不懂「${part}」` }
    const a = Number(m[1])
    const b = m[2] ? Number(m[2]) : a
    const [lo, hi] = a <= b ? [a, b] : [b, a]
    if (lo < 1 || (total && hi > total)) return { pages: [], error: total ? `页码要在 1–${total} 之间` : '页码从 1 开始' }
    if (hi - lo > 500) return { pages: [], error: `「${part}」范围太大` }
    for (let n = lo; n <= hi; n++) pages.add(n)
  }
  return { pages: [...pages].sort((x, y) => x - y), error: '' }
}

/** 去掉章/讲/单元等前缀编号：「第5章 数字视频技术与应用」→「数字视频技术与应用」，「第四讲 厚植绿色底色」→「厚植绿色底色」 */
export function cleanChapterTitle(name?: string | null): string {
  const base = String(name ?? '').replace(/\.(pptx?|pdf)$/i, '').trim()
  if (!base) return ''
  const stripped = base
    .replace(/^第\s*[一二三四五六七八九十百千万\d]+\s*[章讲单元课节][\s：:、.\-—–·]*/, '')
    .replace(/^(?:chapter|unit|lesson|lecture)\s*\d+[\s：:、.\-—–·]*/i, '')
    .trim()
  return stripped || base
}

/** 去掉节号前缀：「1.1 数字媒体技术概述」→「数字媒体技术概述」，「一、绿色转型意义重大」→「绿色转型意义重大」；纯编号返回空串 */
export function stripSectionPrefix(text?: string | null): string {
  const raw = String(text ?? '').trim()
  if (!raw) return ''
  if (/^(?:\d{1,2}(?:\.\d{1,2}){1,3}|[一二三四五六七八九十]{1,3}|第[一二三四五六七八九十\d]{1,3}(?:部分|模块|单元|[节篇]))$/.test(raw)) {
    return ''
  }
  const stripped = raw
    .replace(/^\d{1,2}(?:\.\d{1,2}){1,3}[\s、：:．.\-—–]+/, '')
    .replace(/^(?:[一二三四五六七八九十]{1,3}[、．.]|第[一二三四五六七八九十\d]{1,3}(?:部分|模块|单元|[节篇]))[\s、：:．.\-—–]*/, '')
    .trim()
  return stripped || raw
}

/** 放不下完整章名的地方用的短章名：「第5章 数字视频技术与应用」→「第5章」，「第二章Python 语言基础」→「第二章」 */
export function shortCourseName(id: string): string {
  const raw = String(id ?? '').replace(/\.(pptx?|pdf)$/i, '').trim()
  const m = raw.match(/^第\s*[一二三四五六七八九十百千万\d]+\s*[章讲单元课节]/)
  if (m) return m[0].replace(/\s+/g, '')
  return raw.split(/[\s·]+/)[0] || raw || '课件'
}

/** 秒 → `84:24` / `1:05:00`（超过一小时才显示小时） */
export function formatDuration(totalSeconds: number): string {
  const total = Math.max(0, Math.round(totalSeconds))
  const hours = Math.floor(total / 3600)
  const minutes = Math.floor((total % 3600) / 60)
  const seconds = total % 60
  if (hours > 0) return `${hours}:${String(minutes).padStart(2, '0')}:${String(seconds).padStart(2, '0')}`
  return `${minutes}:${String(seconds).padStart(2, '0')}`
}

/** 一页列表的时长合计 */
export function sumSeconds(items: { seconds?: number }[]): number {
  return items.reduce((sum, item) => sum + (item.seconds ?? 0), 0)
}

/** 字节 → `226.8 MB` */
export function formatSize(mb: number): string {
  if (mb >= 1024) return `${(mb / 1024).toFixed(1)} GB`
  return `${mb.toFixed(1)} MB`
}

/** 名字里的章号：「第3章 数字音频」→ 3。认不出来是 1（只拿来当示例编号，不参与分段） */
export function chapterNumberOf(name?: string | null): number {
  const n = Number(/第\s*(\d+)\s*章/.exec(name ?? '')?.[1])
  return n >= 1 && n <= 99 ? n : 1
}

/**
 * 分段方式的选项文字。括号里是示例编号，跟着这一章的章号走：
 * 第 1 章是「按节（1.1）」「按小节（1.1.1）」。以前写死成 4.1，导入第 1 章也显示 4.1。
 */
export function sectionLevelLabel(level: number | undefined, chapter = 1): string {
  if (level === 4) return '按知识点'
  return level === 3 ? `按小节（${chapter}.1.1）` : `按节（${chapter}.1）`
}

/** 大数字加千分位：20613 → 20,613 */
export function formatCount(value: number): string {
  return value.toLocaleString('en-US')
}
