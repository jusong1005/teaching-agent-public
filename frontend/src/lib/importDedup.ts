/**
 * 同一批次导入多份课件时，若同时包含同名 `.pptx`/`.ppt` 与 `.pdf`（例如老师把整套 PPT 与导出 PDF 一起拖入），
 * 自动优先保留 PPT、跳过同名 PDF 副本，避免重复拷贝、重复渲染以及提示数与章节数不一致。
 */
export function dedupBatchPdfs<T>(
  items: readonly T[],
  getName: (item: T) => string,
): { kept: T[]; skippedPdfs: number } {
  const pptStems = new Set<string>()
  for (const item of items) {
    const base = (getName(item).split(/[\\/]/).pop() || '').trim()
    if (/\.pptx?$/i.test(base)) {
      pptStems.add(base.replace(/\.pptx?$/i, '').trim().toLowerCase())
    }
  }
  if (!pptStems.size) return { kept: [...items], skippedPdfs: 0 }

  const kept: T[] = []
  let skippedPdfs = 0
  for (const item of items) {
    const base = (getName(item).split(/[\\/]/).pop() || '').trim()
    if (/\.pdf$/i.test(base)) {
      const stem = base.replace(/\.pdf$/i, '').trim().toLowerCase()
      if (pptStems.has(stem)) {
        skippedPdfs += 1
        continue
      }
    }
    kept.push(item)
  }
  return { kept, skippedPdfs }
}
