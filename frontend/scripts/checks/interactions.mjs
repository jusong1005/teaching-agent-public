/**
 * 检查项：交互不会"点了没反应"，讲义编辑器能翻页、能回到课件栏。
 *
 * 真踩过的问题：
 *   1. 按钮点了毫无反馈（无提示/无弹窗/无变化）——老师会判定"软件坏了"；
 *   2. 讲义编辑器每翻一页就多一个「讲义」标签（顶部标签栏 2026-11-17 删了，这条只剩历史）；
 *      现在改查：编辑器里没有标签栏，页头「返回课件」回到课程页的课件栏。
 *
 * 判断"有反应"用**元素级**证据（提示条 / 弹窗 / 路由变化），
 * 不要用 innerText 长度差——之前用长度阈值把「全选」和倍速按钮都误判成了死按钮。
 *
 * 页面清单跟着界面走：示例数据删掉后，习题/任务中心都换了按钮，
 * 所以这里点的是**现在真的存在**的那些（导航、刷新、扫描、生成）。
 */

const BUTTON_CASES = [
  { page: '课程', hash: '#/courses', buttons: ['刷新'] },
  { page: '任务中心', hash: '#/tasks', buttons: ['刷新'] },
  { page: '习题', hash: '#/courses?tab=exercises', buttons: ['刷新'] },
]

const PROBE = `(() => ({
  toast: document.querySelector('.el-message')?.textContent?.trim() ?? null,
  dialogs: document.querySelectorAll('.el-dialog').length,
  hash: location.hash,
  selected: document.querySelector('.ops .muted')?.textContent?.trim() ?? null,
  checked: document.querySelectorAll('.el-table__body .el-checkbox.is-checked').length,
}))()`

export default {
  name: 'interactions',
  title: '按钮反馈与讲义编辑器',
  async run(client) {
    const problems = []

    // ① 按钮必须有反应
    for (const page of BUTTON_CASES) {
      await client.goto(page.hash)
      await client.evaluate(`document.querySelectorAll('.el-message').forEach((el) => el.remove())`)
      for (const label of page.buttons) {
        const clicked = await client.clickText('button', label)
        if (!clicked) {
          problems.push(`${page.page}：找不到按钮「${label}」`)
          continue
        }
        await new Promise((r) => setTimeout(r, 700))
        const after = await client.evaluate(PROBE)
        const reacted = Boolean(after.toast) || after.dialogs > 0 || after.hash !== page.hash
        if (!reacted) problems.push(`${page.page}：「${label}」点了没有任何反馈`)
        // 关掉可能弹出的对话框，避免影响下一个按钮
        await client.evaluate(`(() => {
          const cancel = [...document.querySelectorAll('.el-dialog button')].find((b) => /取消|关闭/.test(b.textContent))
          cancel?.click()
          return true
        })()`)
        await new Promise((r) => setTimeout(r, 300))
        if ((await client.evaluate('location.hash')) !== page.hash) await client.goto(page.hash)
      }
    }

    // ② 合同：课程页的分页明细点一行要进讲义编辑器的那一页
    await client.goto('#/courses')
    await new Promise((r) => setTimeout(r, 1200))
    const rowClick = await client.evaluate(`(() => {
      const row = document.querySelector('.el-table__body tr')
      if (!row) return null
      row.click()
      return row.textContent.trim().slice(0, 20)
    })()`)
    if (rowClick === null) {
      console.log('    （课程页没有分页明细，跳过点行检查）')
    }
    await new Promise((r) => setTimeout(r, 800))
    const landed = await client.evaluate('location.hash')
    if (rowClick !== null && !String(landed).includes('/slides/')) problems.push(`课程页：点分页明细的行没有进讲义编辑器（${landed}）`)

    // ③ 讲义编辑器翻页
    const api = process.env.VITE_API_BASE ?? 'http://127.0.0.1:8765'
    let liveCourse = null
    try {
      liveCourse = (await (await fetch(`${api}/api/courses`)).json()).courses?.[0] ?? null
    } catch {
      liveCourse = null
    }
    const editorHash = liveCourse ? `#/courses/${encodeURIComponent(liveCourse.id)}/slides/1` : null
    if (!editorHash) {
      console.log('    （后端没有产物，跳过讲义编辑器检查）')
    } else {
      await client.goto(editorHash, { reload: true })
      await new Promise((r) => setTimeout(r, 1800))
      for (let i = 0; i < 5; i += 1) {
        // 用页头那对上一页/下一页按钮翻（位置稳定，不依赖左侧列表滚动）
        await client.evaluate(`(() => {
          const buttons = [...document.querySelectorAll('.page-head button')]
          buttons[1]?.click()
          return buttons.length
        })()`)
        await new Promise((r) => setTimeout(r, 450))
      }
    }
    // 编辑器里没有顶部标签栏；翻了 5 页之后页头写的是第 6 页
    const editor = editorHash
      ? await client.evaluate(`(() => ({
          tabsBar: Boolean(document.querySelector('.tabs .tab')),
          meta: document.querySelector('.page-head')?.innerText?.replace(/\\s+/g, ' ') ?? '',
        }))()`)
      : null
    if (editor?.tabsBar) problems.push('讲义编辑器上面还有标签栏（2026-11-17 已删）')
    if (editor && !/第 6 \//.test(editor.meta)) problems.push(`讲义编辑器翻 5 页后页头不是第 6 页：${editor.meta}`)

    // ⑤ 页头「返回课件」回到课程页的课件栏
    let back = null
    if (editorHash) {
      await client.evaluate(`[...document.querySelectorAll('.page-head button')].find((b) => b.textContent.includes('返回课件'))?.click()`)
      await new Promise((r) => setTimeout(r, 1500))
      back = await client.evaluate('location.hash')
      if (!String(back).includes('tab=slides')) problems.push(`点「返回课件」没回到课件栏：${back}`)
    }

    // ④ 讲义栏宽度可以拖（老师要求的：PPT 与讲义之间那条线能拖动）
    let splitter = null
    if (editorHash) {
      // 上一段「返回课件」回到了课程页，这里先回编辑器（分隔线只在三列布局里）
      await client.goto(editorHash, { reload: true })
      await new Promise((r) => setTimeout(r, 1800))
      // 拖动与读取要分成两次：Vue 的重绘是异步的，同一个 tick 里量到的是旧宽度
      splitter = await client.evaluate(`(() => {
        const bar = document.querySelector('.splitter')
        const notes = document.querySelector('.notes-col')
        if (!bar || !notes) return { found: false }
        const before = Math.round(notes.getBoundingClientRect().width)
        const box = bar.getBoundingClientRect()
        const y = box.top + box.height / 2
        // 往左拖 120px → 讲义栏应该变宽
        bar.dispatchEvent(new MouseEvent('mousedown', { bubbles: true, clientX: box.left + 3, clientY: y }))
        document.dispatchEvent(new MouseEvent('mousemove', { bubbles: true, clientX: box.left - 120, clientY: y }))
        document.dispatchEvent(new MouseEvent('mouseup', { bubbles: true }))
        return { found: true, before }
      })()`)
      if (!splitter.found) {
        problems.push('讲义编辑器没有可拖动的分隔线（.splitter）')
      } else {
        await new Promise((r) => setTimeout(r, 500)) // 等重绘
        const measured = await client.evaluate(`(() => {
          const notes = document.querySelector('.notes-col')
          return {
            after: Math.round(notes.getBoundingClientRect().width),
            saved: Number(localStorage.getItem('ta.editor.notesWidth') || 0),
          }
        })()`)
        splitter = { ...splitter, ...measured }
        if (Math.abs(splitter.after - splitter.before) < 60) {
          problems.push(`拖了分隔线但讲义栏宽度几乎没变：${splitter.before}px → ${splitter.after}px`)
        }
        if (Math.abs(splitter.saved - splitter.after) > 2) {
          problems.push(`拖动后的宽度没记住：界面 ${splitter.after}px，localStorage ${splitter.saved}px`)
        }
      }
    }
    return problems.length
      ? { passed: false, details: problems }
      : {
          passed: true,
          details: [
            `${BUTTON_CASES.reduce((n, c) => n + c.buttons.length, 0)} 个按钮都有反馈`,
            rowClick === null ? '分页明细未测（没有产物）' : `分页明细点行进编辑器：${rowClick}`,
            editorHash ? `讲义编辑器翻 5 页：${editor?.meta}；「返回课件」→ ${back}` : '讲义编辑器未测（后端没有产物）',
            splitter?.found
              ? `讲义栏可拖：${splitter.before}px → ${splitter.after}px，已记住（localStorage ${splitter.saved}px）`
              : '分隔线未测',
          ],
        }
  },
}
