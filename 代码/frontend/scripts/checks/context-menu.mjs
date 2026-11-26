/**
 * 检查项：课程页左栏里章的右键菜单（课程 → 章 → 节，章的行是 `.chapter-row`）。
 *
 * 这类菜单最容易坏在"不是真菜单"上——位置没钳进视口、键盘用不了、点外部不关、
 * 关掉后焦点丢在 body 上。所以这里不看截图，直接断言行为：
 *   ① 行上右键 → 菜单出现、表头是这门课、焦点在菜单上；
 *   ② 右下角右键 → 整体翻进视口（不能被裁掉）；
 *   ③ Esc / 点外部 → 关掉；
 *   ④ 选区里按 Shift+F10 → 同样能弹出（键盘可达）；
 *   ⑤ 点「编辑讲义」→ 真的跳到这一章的讲义编辑器；
 *   ⑥ 行尾「⋯」→ 用同一个菜单（右键不可见，得有看得见的入口）；
 *   ⑦ 左侧导航里课程那一行右键 → 给的是课程级动作（导入课件、重命名、删除课程）。
 */

const wait = (ms) => new Promise((r) => setTimeout(r, ms))

const ROWS = `(() => {
  const rows = [...document.querySelectorAll('.chapter-row')].filter((row) => !row.querySelector('.chapter.pending'))
  return rows.map((row) => ({ id: row.dataset.courseId || '', title: row.textContent.trim().replace(/\\s+/g, ' ').slice(0, 40) }))
})()`

const MENU = `(() => {
  const el = document.querySelector('.ctx')
  if (!el) return null
  const r = el.getBoundingClientRect()
  return {
    rect: { left: r.left, top: r.top, right: r.right, bottom: r.bottom },
    vw: window.innerWidth,
    vh: window.innerHeight,
    title: el.querySelector('.ctx-head b')?.textContent?.trim() ?? '',
    labels: [...el.querySelectorAll('.ctx-item .ctx-label')].map((n) => n.textContent.trim()),
    disabled: [...el.querySelectorAll('.ctx-item')].filter((b) => b.disabled).map((b) => b.querySelector('.ctx-label')?.textContent?.trim() ?? ''),
    focused: document.activeElement === el,
  }
})()`

/** 合成一次右键：坐标给视口里的点，事件落在指定元素上 */
const fireContextMenu = (selector, x, y, last = false) => `(() => {
  const list = [...document.querySelectorAll(${JSON.stringify(selector)})]
  const el = ${last ? 'list[list.length - 1]' : 'list[0]'}
  if (!el) return false
  const r = el.getBoundingClientRect()
  const cx = ${x === 'right' ? 'window.innerWidth - 2' : x === 'row' ? 'r.left + 24' : String(x)}
  const cy = ${y === 'bottom' ? 'window.innerHeight - 2' : y === 'row' ? 'r.top + 16' : String(y)}
  el.dispatchEvent(new MouseEvent('contextmenu', { bubbles: true, cancelable: true, button: 2, clientX: cx, clientY: cy }))
  return true
})()`

function inside(menu, pad = 0) {
  if (!menu) return false
  const { rect, vw, vh } = menu
  return rect.left >= pad && rect.top >= pad && rect.right <= vw - pad && rect.bottom <= vh - pad
}

export default {
  name: 'context-menu',
  title: '章的右键菜单',
  async run(client) {
    const problems = []

    await client.goto('#/courses', { reload: true })

    // 等列表真的出来：后端是异步连的，固定 sleep 在慢机器上会被误判成"没有产物"
    let rows = []
    for (let i = 0; i < 25; i += 1) {
      rows = await client.evaluate(ROWS)
      if (rows.length) break
      await wait(300)
    }
    if (!rows.length) {
      return { skipped: true, reason: '后端没有产物（课程列表为空），等有 output/ 再查', details: [] }
    }

    // ① 行上右键
    await client.evaluate(fireContextMenu('.chapter-row .chapter:not(.pending)', 'row', 'row'))
    await wait(220)
    const menu = await client.evaluate(MENU)
    if (!menu) problems.push('在课程行上右键没有弹出菜单')
    else {
      if (!menu.title) problems.push('菜单没有表头（不知道该操作哪一门课）')
      if (!menu.focused) problems.push('菜单打开后焦点不在菜单上——键盘用不了')
      if (!inside(menu, 0)) problems.push(`菜单超出了视口：${JSON.stringify(menu.rect)} / ${menu.vw}×${menu.vh}`)
      for (const label of ['编辑讲义', '移到课程…', '复制课程信息']) {
        if (!menu.labels.includes(label)) problems.push(`菜单里缺「${label}」（现有：${menu.labels.join(' / ')}）`)
      }
    }

    // ③ Esc 关掉
    await client.evaluate(`document.querySelector('.ctx')?.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }))`)
    await wait(260)
    if (await client.evaluate(`Boolean(document.querySelector('.ctx'))`)) problems.push('按 Esc 菜单没关掉')

    // ② 右下角右键：整体翻进视口
    await client.evaluate(fireContextMenu('.chapter-row .chapter:not(.pending)', 'right', 'bottom', true))
    await wait(220)
    const corner = await client.evaluate(MENU)
    if (!corner) problems.push('在窗口右下角右键没有弹出菜单')
    else if (!inside(corner, 0)) problems.push(`右下角弹出时菜单被裁掉了：${JSON.stringify(corner.rect)} / ${corner.vw}×${corner.vh}`)
    await client.evaluate(`document.body.dispatchEvent(new PointerEvent('pointerdown', { bubbles: true }))`)
    await wait(240)
    if (await client.evaluate(`Boolean(document.querySelector('.ctx'))`)) problems.push('点页面空白处菜单没关掉')

    // ②b 矮窗口 + 鼠标在中段：菜单比上下空间都高，只能靠"贴边钳制"兜住
    //     （只做翻转不会溢出到视口外，所以这一条专门验钳制；窗口 420 高、菜单 ~300 高）
    await client.setViewport(900, 420)
    await wait(260)
    await client.evaluate(`(() => {
      const row = document.querySelector('.chapter-row .chapter:not(.pending)')
      if (!row) return false
      row.dispatchEvent(new MouseEvent('contextmenu', { bubbles: true, cancelable: true, button: 2, clientX: 120, clientY: 200 }))
      return true
    })()`)
    await wait(260)
    const shortView = await client.evaluate(MENU)
    if (!shortView) problems.push('窗口变矮后右键没有菜单')
    else if (!inside(shortView, 0)) {
      problems.push(`矮窗口下菜单超出视口（应贴边钳制）：${JSON.stringify(shortView.rect)} / ${shortView.vw}×${shortView.vh}`)
    }
    await client.evaluate(`document.body.dispatchEvent(new PointerEvent('pointerdown', { bubbles: true }))`)
    await client.clearViewport()
    await wait(300)

    // ④ 键盘：焦点在行按钮上按 Shift+F10
    const keyboardTitle = await client.evaluate(`(() => {
      const btn = document.querySelector('.chapter-row .chapter:not(.pending)')
      if (!btn) return ''
      btn.focus()
      btn.dispatchEvent(new KeyboardEvent('keydown', { key: 'F10', shiftKey: true, bubbles: true }))
      return 'ok'
    })()`)
    await wait(220)
    if (keyboardTitle !== 'ok') problems.push('找不到行里的主按钮，键盘这条测不了')
    else {
      const kbMenu = await client.evaluate(MENU)
      if (!kbMenu) problems.push('焦点在行上按 Shift+F10 没弹出菜单')
    }
    await client.evaluate(`document.body.dispatchEvent(new PointerEvent('pointerdown', { bubbles: true }))`)
    await wait(240)

    // ⑤ 点「打开讲义编辑器」要真的跳过去
    const courseId = rows[0].id
    await client.evaluate(fireContextMenu('.chapter-row .chapter:not(.pending)', 'row', 'row'))
    await wait(220)
    const jumped = await client.evaluate(`(() => {
      const item = [...document.querySelectorAll('.ctx-item')].find((b) => b.textContent.includes('编辑讲义'))
      if (!item) return false
      item.click()
      return true
    })()`)
    await wait(900)
    if (!jumped) problems.push('菜单里没有「编辑讲义」这一项')
    else {
      const hash = await client.evaluate('location.hash')
      const expected = `#/courses/${encodeURIComponent(courseId)}/slides/1`
      if (hash !== expected) problems.push(`点「编辑讲义」没跳到这一章：${hash} ≠ ${expected}`)
    }
    await client.goto('#/courses', { reload: true })
    await wait(1200)

    // ⑥ 行尾「⋯」用同一个菜单
    const moreOpened = await client.evaluate(`(() => {
      const row = document.querySelector('.chapter-row')
      const more = row?.querySelector('.more')
      if (!more) return false
      more.click()
      return true
    })()`)
    await wait(240)
    if (!moreOpened) problems.push('行尾没有「⋯」按钮（右键菜单没有看得见的入口）')
    else if (!(await client.evaluate(MENU))) problems.push('点「⋯」没有弹出菜单')
    await client.evaluate(`document.body.dispatchEvent(new PointerEvent('pointerdown', { bubbles: true }))`)
    await wait(240)

    // ⑦ 左侧导航里课程那一行右键：课程级动作
    await client.evaluate(fireContextMenu('.rail .course-row .course', 'row', 'row'))
    await wait(220)
    const blank = await client.evaluate(MENU)
    if (!blank) problems.push('课程那一行右键没有菜单')
    else if (!blank.labels.includes('导入课件…')) problems.push(`课程行的菜单不是课程级动作（${blank.labels.join(' / ')}）`)
    await client.evaluate(`document.body.dispatchEvent(new PointerEvent('pointerdown', { bubbles: true }))`)
    await wait(220)

    if (problems.length) return { passed: false, details: problems }
    return {
      passed: true,
      details: [
        `${rows.length} 章的行右键正常，表头「${menu.title}」`,
        '右下角右键整体翻进视口；Esc / 点外部都能关',
        'Shift+F10 与行尾「⋯」都能打开同一份菜单；点「编辑讲义」跳转正确',
      ],
    }
  },
}
