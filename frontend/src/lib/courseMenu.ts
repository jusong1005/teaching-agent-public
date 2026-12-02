/**
 * 章（一个 PPT）的右键菜单 —— 一章能做什么，写在一处。
 *
 * 课程页左栏里每门课程下面是它的几章，菜单项与动作只写一遍，页面只负责把行和坐标接进来。
 * （代码里的 course / courseId 仍然指一章：接口沿用了一章一门课时的名字。）
 *
 * 菜单里的动作都是**这条链路上真能做到的**：
 *   - 编辑讲义 / 播放 / 生成 / 移到别的课程 —— 都是现有路由或接口；
 *   - 用真实音频量语速 —— `GET /api/courses/:id/speech-rate`（只读、不联网）；
 *   - 复制课程信息 / 产物目录 —— 剪贴板，直接可用；
 *   - 在文件夹中打开 —— 浏览器没有这个能力，**留成禁用项并写明原因**，不假装能点。
 */
import { computed, reactive, type Ref } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'

import { copyText, isDesktop, isMac, revealInFolder } from '@/lib/desktop'
import { API_BASE, ApiError, api, type CourseSummary } from '@/api/client'
import { divider, type MenuCloseReason, type MenuEntry } from '@/lib/menu'
import { useLiveStore } from '@/stores/live'

export function useCourseMenu(options: { list?: Ref<HTMLElement | null>; onMove?: (id: string) => void } = {}) {
  const live = useLiveStore()
  const router = useRouter()

  const menu = reactive({ open: false, x: 0, y: 0, courseId: '' })
  const course = computed(() => live.courses.find((c) => c.id === menu.courseId) ?? null)

  const title = computed(() => course.value?.title ?? '课程')
  const hint = computed(() => {
    const c = course.value
    if (!c) return live.courses.length ? `${live.courses.length} 章` : ''
    return `${c.pages} 页 · ${c.time} · ${c.chars.toLocaleString('en-US')} 字`
  })

  const items = computed<MenuEntry[]>(() => (course.value ? courseItems(course.value) : blankItems()))

  function courseItems(c: CourseSummary): MenuEntry[] {
    const a = c.artifacts
    const kpVideos = a.knowledgeVideos ?? 0
    const playable = kpVideos > 0 || a.video || a.audio > 0
    return [
      { key: 'editor', label: '编辑讲义', icon: 'book', disabled: !c.pages },
      {
        key: 'play',
        label: '播放',
        icon: 'play',
        disabled: !playable,
        hint: kpVideos > 0 ? `微课 ${kpVideos}段` : playable ? '' : '未生成',
      },
      { key: 'generate', label: '生成…', icon: 'wand' },
      { key: 'move', label: '移到课程…', icon: 'folder' },
      divider(),
      {
        key: 'measure',
        label: '实测语速',
        icon: 'gauge',
        disabled: !a.audio,
        hint: a.audio ? `${a.audio} 段音频` : '暂无音频',
      },
      { key: 'rescan', label: '刷新', icon: 'refresh' },
      divider(),
      { key: 'copy-info', label: '复制课程信息', icon: 'copy' },
      { key: 'copy-dir', label: '复制输出目录', icon: 'folder' },
      {
        key: 'reveal',
        label: isMac ? '在访达中显示' : '在文件夹中打开',
        icon: 'external-link',
        disabled: !isDesktop,
        hint: isDesktop ? '' : '桌面版可用',
      },
      divider(),
      { key: 'delete', label: '删除本章', icon: 'trash', danger: true },
    ]
  }

  function blankItems(): MenuEntry[] {
    return [
      { key: 'rescan', label: '刷新', icon: 'refresh' },
      { key: 'generate', label: '生成…', icon: 'wand' },
      divider(),
      { key: 'copy-api', label: '复制本机 API 地址', icon: 'copy', hint: API_BASE.replace(/^https?:\/\//, '') },
    ]
  }

  /* -------------------------------------------------------------- 打开菜单 */

  /** 在某一门课上右键：和资源管理器一样，先把它选中，菜单操作的就是它 */
  function openForCourse(id: string, event: MouseEvent) {
    if (id !== live.currentId) void live.selectCourse(id)
    menu.courseId = id
    menu.x = event.clientX
    menu.y = event.clientY
    menu.open = true
  }

  /** 行尾的「⋯」：菜单挂在按钮下方，同一门课连点两次是关掉 */
  function openFromButton(id: string, event: MouseEvent) {
    if (menu.open && menu.courseId === id) {
      menu.open = false
      return
    }
    if (id !== live.currentId) void live.selectCourse(id)
    const rect = (event.currentTarget as HTMLElement).getBoundingClientRect()
    menu.courseId = id
    menu.x = rect.right - 4
    menu.y = rect.bottom + 4
    menu.open = true
  }

  function openAt(id: string, x: number, y: number) {
    menu.courseId = id
    menu.x = x
    menu.y = y
    menu.open = true
  }

  /** 列表空白处右键：给的是"整个列表"的动作（重扫 / 去生成 / 复制 API 地址） */
  function openInBlank(event: MouseEvent) {
    menu.courseId = ''
    menu.x = event.clientX
    menu.y = event.clientY
    menu.open = true
  }

  /* -------------------------------------------------------------- 动作 */

  async function copy(text: string, label: string) {
    if (await copyText(text)) ElMessage.success(`已复制${label}`)
    else ElMessage.warning('复制失败，请手动复制')
  }

  /** 产物目录：能拿到后端给的真实路径就用它，否则按 output/<课 id> 拼 */
  function courseDirectory(id: string): string {
    if (live.detail && live.currentId === id) return live.detail.directory
    const root = live.health?.roots?.output ?? 'output'
    return `${root}${root.includes('\\') ? '\\' : '/'}${id}`
  }

  async function rescan() {
    const status = await live.connect()
    if (status === 'online') ElMessage.success(`已刷新：${live.courses.length} 章`)
    else ElMessage.warning(`本机服务未连接（${API_BASE}）`)
  }

  async function remove(c: CourseSummary) {
    try {
      await ElMessageBox.confirm(
        `将删除「${c.title}」的讲义、讲稿、音频和视频；如果是导入的课件，导入的 PPT 也一起移走。`,
        '删除本章',
        { confirmButtonText: '删除', cancelButtonText: '取消', type: 'warning', confirmButtonClass: 'el-button--danger' },
      )
    } catch {
      return
    }
    try {
      const result = await api.deleteCourse(c.id)
      await live.connect()
      ElMessage.success(result.removedSource ? `已删除（导入的「${result.removedSource}」也一起移走了）` : '已删除')
    } catch (error) {
      ElMessage.error(`删除失败：${error instanceof ApiError ? error.message : String(error)}`)
    }
  }

  async function measure(c: CourseSummary) {
    if (c.id !== live.currentId) await live.selectCourse(c.id)
    const report = await live.measureSpeechRate()
    if (!report) {
      ElMessage.error(`实测失败：${live.error || '未知错误'}`)
      return
    }
    if (!report.pages) {
      ElMessage.warning(report.notes[0] ?? '暂无音频，无法实测')
      return
    }
    if (report.verdict === 'consistent') {
      ElMessage.success(`实测语速 ${report.effectiveRate} 字/分钟，与设定语速一致（${report.pages} 页）`)
    } else {
      ElMessage.warning(`实测语速 ${report.effectiveRate} 字/分钟，与设定语速 ${report.declaredRate} 不一致`)
    }
  }

  async function select(key: string) {
    const c = course.value
    try {
      if (!c) {
        if (key === 'rescan') await rescan()
        else if (key === 'generate') await router.push('/courses?tab=overview&focus=generate')
        else if (key === 'copy-api') await copy(API_BASE, 'API 地址')
        return
      }

      switch (key) {
        case 'editor':
          await router.push(`/courses/${encodeURIComponent(c.id)}/slides/1`)
          break
        case 'play':
          if (c.id !== live.currentId) await live.selectCourse(c.id)
          await router.push('/courses?tab=slides&play=1')
          break
        case 'generate':
          if (c.id !== live.currentId) await live.selectCourse(c.id)
          await router.push('/courses?tab=overview&focus=generate')
          break
        case 'move':
          options.onMove?.(c.id)
          break
        case 'measure':
          await measure(c)
          break
        case 'rescan':
          await rescan()
          break
        case 'copy-info':
          await copy(`${c.title} · ${c.pages} 页 · ${c.time} · ${c.chars.toLocaleString('en-US')} 字`, '课程信息')
          break
        case 'copy-dir':
          await copy(courseDirectory(c.id), '输出目录')
          break
        case 'reveal':
          try {
            await revealInFolder(courseDirectory(c.id))
          } catch (error) {
            ElMessage.error(`打开文件夹失败：${String(error)}`)
          }
          break
        case 'delete':
          await remove(c)
          break
      }
    } catch (error) {
      ElMessage.error(error instanceof Error ? error.message : '操作失败')
    }
  }

  /* -------------------------------------------------------------- 键盘 */

  /**
   * 列表上的键盘：↑↓ 换课、Home/End 到头尾、Shift+F10 或菜单键对当前课弹出菜单。
   * 挂在列表容器上（事件从行的按钮冒上来），不额外接管 Tab。
   */
  function onListKeydown(event: KeyboardEvent, list: CourseSummary[], listEl: HTMLElement | null) {
    if (!list.length) return
    const at = Math.max(0, list.findIndex((c) => c.id === live.currentId))

    if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
      event.preventDefault()
      const step = event.key === 'ArrowDown' ? 1 : -1
      const next = Math.min(list.length - 1, Math.max(0, at + step))
      void live.selectCourse(list[next].id)
      return
    }
    if (event.key === 'Home' || event.key === 'End') {
      event.preventDefault()
      void live.selectCourse((event.key === 'Home' ? list[0] : list[list.length - 1]).id)
      return
    }
    if ((event.shiftKey && event.key === 'F10') || event.key === 'ContextMenu') {
      event.preventDefault()
      const id = list[at].id
      const row = listEl?.querySelector<HTMLElement>(`[data-course-id="${CSS.escape(id)}"]`)
      const rect = row?.getBoundingClientRect()
      openAt(id, rect ? rect.left + 20 : 280, rect ? rect.top + rect.height / 2 : 240)
    }
  }

  /** 关掉菜单后把焦点还给当前那一行的按钮，键盘 ↑↓ 可以接着用 */
  function onClose(reason: MenuCloseReason) {
    if (reason === 'outside') return
    const row = options.list?.value?.querySelector<HTMLElement>(`[data-course-id="${CSS.escape(live.currentId)}"]`)
    row?.querySelector<HTMLElement>('button')?.focus()
  }

  return {
    menu,
    items,
    title,
    hint,
    openForCourse,
    openFromButton,
    openAt,
    openInBlank,
    select,
    onListKeydown,
    onClose,
  }
}
