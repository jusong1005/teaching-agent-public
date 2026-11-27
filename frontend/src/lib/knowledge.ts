/** 知识点与页码的对应（左栏高亮、课件栏的缩略图分段与当前页说明、知识图谱共用）。 */
import { ElMessage, ElMessageBox } from 'element-plus'

import { ApiError, type Knowledge, type KnowledgePoint, type KnowledgeSection, type KnowledgeVideo } from '@/api/client'
import { stripSectionPrefix } from '@/lib/format'
import { useLiveStore } from '@/stores/live'

/** 为知识点（或页码）匹配对应的微课短视频：优先 points 命中，其次标题精确命中，再次页码交集命中 */
export function matchKnowledgeVideo(
  videos: KnowledgeVideo[] | null | undefined,
  target: { title?: string; label?: string; pages?: number[] },
): KnowledgeVideo | null {
  if (!videos?.length) return null
  const title = target.title?.trim()
  const label = target.label?.trim()
  const pages = target.pages ?? []
  if (title || label) {
    const byPoints = videos.find(
      (kv) => (title && kv.points?.includes(title)) || (label && kv.points?.includes(label)),
    )
    if (byPoints) return byPoints
    const byTitle = videos.find(
      (kv) => (title && kv.title === title) || (label && kv.title === label),
    )
    if (byTitle) return byTitle
  }
  if (pages.length) {
    const first = pages[0]
    const byFirst = videos.find((kv) => kv.pages.includes(first))
    if (byFirst) return byFirst
    const byOverlap = videos.find((kv) => kv.pages.some((pg) => pages.includes(pg)))
    if (byOverlap) return byOverlap
  }
  return null
}

/** 展示层隐去节号编号，只显示干净主题名；仅当无标题时回退到编号 */
export function knowledgeLabel(node: KnowledgePoint): string {
  const title = stripSectionPrefix(node.title)
  return title || (node.number ?? '').trim() || '未命名'
}

/** 这一页讲到的知识点（可能好几个） */
export function pointsOfPage(knowledge: Knowledge | null | undefined, page: number): KnowledgePoint[] {
  if (!knowledge || !page) return []
  return knowledge.sections.flatMap((s) => s.points.filter((p) => p.pages.includes(page)))
}

/** 这一页在哪一节 */
export function sectionOfPage(knowledge: Knowledge | null | undefined, page: number): KnowledgeSection | null {
  if (!knowledge || !page) return null
  return knowledge.sections.find((s) => s.pages.includes(page) || s.points.some((p) => p.pages.includes(page))) ?? null
}

/** 每一节的第一页 → 节（缩略图条在这一页前面标节号） */
export function sectionStarts(knowledge: Knowledge | null | undefined): Map<number, KnowledgeSection> {
  const out = new Map<number, KnowledgeSection>()
  for (const s of knowledge?.sections ?? []) {
    const pages = [...s.pages, ...s.points.flatMap((p) => p.pages)]
    if (!pages.length) continue
    const first = Math.min(...pages)
    if (!out.has(first)) out.set(first, s)
  }
  return out
}

/** 知识点总数 */
export function pointCount(knowledge: Knowledge | null | undefined): number {
  return (knowledge?.sections ?? []).reduce((n, s) => n + s.points.length, 0)
}

/**
 * 让模型抽一章的知识点（左栏、知识图谱、编辑框共用）。
 * 已经有知识点时先问一句：重新生成会盖掉老师改过的。返回是否生成成功。
 */
export async function runGenerateKnowledge(chapterId: string, existing: Knowledge | null | undefined): Promise<boolean> {
  const live = useLiveStore()
  if (existing && existing.source !== 'auto') {
    try {
      await ElMessageBox.confirm(
        existing.source === 'edited' ? '改过的知识点和页码会被新生成的盖掉。' : '原来的知识点会被新生成的盖掉。',
        '重新生成知识点',
        { confirmButtonText: '重新生成', cancelButtonText: '取消', type: 'warning' },
      )
    } catch {
      return false
    }
  }
  try {
    const result = await live.generateKnowledge(chapterId)
    if (!result) return false
    ElMessage.success(`已生成 ${result.points} 个知识点`)
    for (const note of result.notes) ElMessage.warning(note)
    return true
  } catch (error) {
    ElMessage.error(`生成失败：${error instanceof ApiError ? error.message : String(error)}`)
    return false
  }
}
