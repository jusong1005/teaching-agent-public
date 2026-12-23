/**
 * 课程（大课程）的新建、改名、删除。左侧导航的课程列表和课程页都用这一份。
 * 「解散课程」只删分组，「删除课程及内容」会把章节和产物移进回收目录。
 */
import { ElMessage, ElMessageBox } from 'element-plus'

import { ApiError, api } from '@/api/client'
import { UNASSIGNED, useLiveStore, type ChapterItem, type CourseGroup } from '@/stores/live'

function message(error: unknown) {
  return error instanceof ApiError ? error.message : String(error)
}

async function askName(title: string, confirm: string, value = ''): Promise<string | null> {
  try {
    const answer = await ElMessageBox.prompt('', title, {
      confirmButtonText: confirm,
      cancelButtonText: '取消',
      inputValue: value,
      inputPlaceholder: '课程名',
      inputValidator: (v: string) => (v.trim() ? true : '请输入课程名'),
    })
    return (answer as { value: string }).value.trim()
  } catch {
    return null
  }
}

/** 新建一门课程并切过去；返回新课程的 id（取消或失败是空串） */
export async function createGroup(initialChapters: string[] = []): Promise<string> {
  const live = useLiveStore()
  const name = await askName('新建课程', '新建')
  if (!name) return ''
  try {
    const result = await api.createCatalogCourse(name, initialChapters)
    live.catalog = { courses: result.courses, unassigned: result.unassigned }
    if (initialChapters.length) {
      live.knowledgeVersion += 1
      live.exerciseVersion += 1
    }
    await live.selectGroup(result.course.id)
    ElMessage.success(initialChapters.length ? `已新建课程「${name}」并移入课件` : `已新建课程：${name}`)
    return result.course.id
  } catch (error) {
    ElMessage.error(`新建失败：${message(error)}`)
    return ''
  }
}

/** 将单个课件（章）移入另一门课程（或「未归类」），同步刷新目录与当前视图 */
export async function moveChapterToGroup(
  chapterId: string,
  chapterName: string,
  targetGroup: CourseGroup,
): Promise<boolean> {
  const live = useLiveStore()
  const prevGroupId = live.currentGroup?.id ?? ''
  const targetApiId = targetGroup.virtual ? '' : targetGroup.id
  try {
    const catalog = await api.assignChapters([chapterId], targetApiId)
    live.catalog = catalog
    live.knowledgeVersion += 1
    live.exerciseVersion += 1

    const updatedTarget = live.groups.find((g) => g.id === targetGroup.id)
    const movedItem = updatedTarget?.chapters.find((c) => c.id === chapterId)

    if (prevGroupId === targetGroup.id) {
      // 拖进了当前正在看的课程（例如空文件夹）：若该章已生成，直接选中预览
      if (movedItem?.summary) await live.selectCourse(chapterId)
    } else if (live.currentId === chapterId) {
      // 拖走了当前正在查看的章节：若原课程还有别的已生成章节则切过去，否则跟随到目标课程
      const prevGroup = live.groups.find((g) => g.id === prevGroupId)
      const fallback = prevGroup?.chapters.find((c) => c.summary)
      if (fallback) {
        await live.selectCourse(fallback.id)
      } else if (updatedTarget) {
        await live.selectGroup(updatedTarget.id)
      }
    }

    ElMessage.success(`已将「${chapterName}」移至「${targetGroup.name}」`)
    return true
  } catch (error) {
    ElMessage.error(`移动失败：${message(error)}`)
    return false
  }
}

export async function renameGroup(group: CourseGroup) {
  const live = useLiveStore()
  const name = await askName('重命名课程', '保存', group.name)
  if (!name || name === group.name) return
  try {
    live.catalog = await api.renameCatalogCourse(group.id, name)
  } catch (error) {
    ElMessage.error(`重命名失败：${message(error)}`)
  }
}

export async function ungroupGroup(group: CourseGroup) {
  const live = useLiveStore()
  try {
    await ElMessageBox.confirm(
      group.chapters.length
        ? `将解散课程「${group.name}」，里面的 ${group.chapters.length} 章移到未归类，讲义、音频和视频保留。`
        : `将解散课程「${group.name}」。`,
      '解散课程',
      { confirmButtonText: '解散', cancelButtonText: '取消', type: 'warning' },
    )
  } catch {
    return
  }
  try {
    live.catalog = await api.deleteCatalogCourse(group.id)
    ElMessage.success('已解散课程，课件内容已保留')
  } catch (error) {
    ElMessage.error(`解散失败：${message(error)}`)
  }
}

export async function deleteGroup(group: CourseGroup) {
  const live = useLiveStore()
  try {
    const chapterCount = group.chapters.length
    const artifactText = chapterCount ? `、${chapterCount} 章及其讲义、讲稿、音频、视频和知识点` : ''
    await ElMessageBox.confirm(
      `将删除课程「${group.name}」${artifactText}。相关文件会移入回收目录，正在运行的任务会阻止删除。`,
      '删除课程及全部内容',
      {
        confirmButtonText: '删除全部内容',
        cancelButtonText: '取消',
        type: 'warning',
        confirmButtonClass: 'el-button--danger',
      },
    )
  } catch {
    return
  }
  try {
    const result = await api.deleteCatalogCourseCascade(group.id)
    const failed = result.failed ?? []
    if (!result.ok || failed.length) {
      const first = failed[0]
      throw new ApiError(first ? `已删除 ${result.deleted.length} 章，${first.id} 删除失败：${first.reason}` : '删除课程失败', 409)
    }
    await live.connect()
    ElMessage.success(
      result.deleted.length
        ? `已删除课程及 ${result.deleted.length} 章，文件已移入回收目录`
        : `已删除课程「${group.name}」`,
    )
  } catch (error) {
    ElMessage.error(`删除失败：${message(error)}`)
  }
}

/** 删除单个课件（已生成/已渲染走 deleteCourse，仅导入待生成走 deleteImported） */
export async function deleteChapter(chapter: ChapterItem): Promise<boolean> {
  const live = useLiveStore()
  if (chapter.summary) {
    const title = chapter.summary.title || chapter.id
    const body = chapter.summary.preflightOnly
      ? `将删除课件「${title}」（导入的原文件也会一起移入回收目录）。`
      : `将删除「${title}」的讲义、讲稿、音频和视频；如果是导入的课件，导入的原文件也一起移走。`
    try {
      await ElMessageBox.confirm(body, '删除课件', {
        confirmButtonText: '删除',
        cancelButtonText: '取消',
        type: 'warning',
        confirmButtonClass: 'el-button--danger',
      })
    } catch {
      return false
    }
    try {
      const result = await api.deleteCourse(chapter.id)
      await live.connect()
      ElMessage.success(result.removedSource ? `已删除（导入的「${result.removedSource}」也一起移走了）` : '已删除课件')
      return true
    } catch (error) {
      ElMessage.error(`删除失败：${message(error)}`)
      return false
    }
  }

  if (chapter.imported) {
    const file = chapter.imported
    try {
      await ElMessageBox.confirm(`将移除导入的课件「${file.name}」。`, '删除课件', {
        confirmButtonText: '删除',
        cancelButtonText: '取消',
        type: 'warning',
        confirmButtonClass: 'el-button--danger',
      })
    } catch {
      return false
    }
    try {
      await api.deleteImported(file.name)
      await live.connect()
      ElMessage.success('已删除课件')
      return true
    } catch (error) {
      ElMessage.error(`删除失败：${message(error)}`)
      return false
    }
  }
  return false
}

export interface BatchDeleteResult {
  deleted: string[]
  failed: { id: string; label: string; reason: string }[]
}

/** 批量删除多份课件（由弹窗确认后调用；顺序执行避免并发写入 catalog.json） */
export async function deleteChapters(chapters: ChapterItem[]): Promise<BatchDeleteResult> {
  const live = useLiveStore()
  const deleted: string[] = []
  const failed: { id: string; label: string; reason: string }[] = []

  for (const ch of chapters) {
    const label = (ch.summary?.title || ch.id).replace(/\.(pptx?|pdf)$/i, '')
    try {
      if (ch.summary) {
        await api.deleteCourse(ch.id)
        deleted.push(ch.id)
      } else if (ch.imported) {
        await api.deleteImported(ch.imported.name)
        deleted.push(ch.id)
      }
    } catch (error) {
      failed.push({ id: ch.id, label, reason: message(error) })
    }
  }

  if (deleted.length > 0) {
    await live.connect()
    live.knowledgeVersion += 1
    live.exerciseVersion += 1
  }

  if (deleted.length > 0 && failed.length === 0) {
    ElMessage.success(`已删除 ${deleted.length} 份课件`)
  } else if (deleted.length > 0 && failed.length > 0) {
    ElMessage.warning(
      `已删除 ${deleted.length} 份课件，${failed.length} 份失败：${failed[0].label}（${failed[0].reason}）`,
    )
  } else if (failed.length > 0) {
    ElMessage.error(`删除失败：${failed[0].label}（${failed[0].reason}）`)
  }

  return { deleted, failed }
}

/** 批量将多份课件移动到指定课程（或「未归类」） */
export async function moveChaptersToGroup(chapterIds: string[], targetGroupId: string): Promise<boolean> {
  const live = useLiveStore()
  if (!chapterIds.length) return false
  const targetApiId = targetGroupId === UNASSIGNED ? '' : targetGroupId
  try {
    const catalog = await api.assignChapters(chapterIds, targetApiId)
    live.catalog = catalog
    live.knowledgeVersion += 1
    live.exerciseVersion += 1

    const targetGroup = live.groups.find((g) => g.id === targetGroupId)
    const targetName = targetGroup?.name ?? (targetGroupId === UNASSIGNED ? '未归类' : '目标课程')
    if (targetGroup) {
      await live.selectGroup(targetGroup.id)
      const inTarget = new Set(targetGroup.chapters.map((c) => c.id))
      if (!inTarget.has(live.currentId)) {
        const movedSet = new Set(chapterIds)
        const firstMoved = targetGroup.chapters.find((c) => movedSet.has(c.id) && c.summary)
        if (firstMoved) await live.selectCourse(firstMoved.id)
      }
    }
    ElMessage.success(`已将 ${chapterIds.length} 份课件移至「${targetName}」`)
    return true
  } catch (error) {
    ElMessage.error(`移动失败：${message(error)}`)
    return false
  }
}
