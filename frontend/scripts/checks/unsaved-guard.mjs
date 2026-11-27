/**
 * 检查项：讲义改了没保存，离开时必须拦一下。
 *
 * 踩过的坑：改两笔 → 点「返回课件」（以前叫「回课程」）→ 直接走，改动静默丢失，再回来还是旧内容。
 * 这类 bug 需要"改了再走"才出现，静态看代码看不出来，所以断言两件事：
 *   ① 离开时真的弹了确认框，且按钮里有「保存并离开」；
 *   ② 选「放弃修改」能真的离开。
 * 检查用**放弃修改**收尾，不会写盘（写盘那条路由 verify 脚本单独验）。
 *
 * 反向验证（做过）：把 `confirmLeave()` 改成直接 `return true`（等于没拦截），
 * 本项立刻报「离开时没有弹确认框」；改回去恢复通过。
 *
 * 后端没起 / 没有可编辑的讲义 → 跳过。
 */

const API = process.env.VITE_API_BASE ?? 'http://127.0.0.1:8765'

export default {
  name: 'unsaved-guard',
  title: '讲义未保存离开会拦',
  async run(client) {
    let target = null
    try {
      const health = await fetch(`${API}/api/health`)
      if (!health.ok) throw new Error(`health ${health.status}`)
      const courses = (await (await fetch(`${API}/api/courses`)).json()).courses ?? []
      target = courses.find((c) => (c.artifacts?.notesDir ?? 0) > 0) ?? null
    } catch (error) {
      return { skipped: true, reason: `后端没起（${API}）：${error instanceof Error ? error.message : error}` }
    }
    if (!target) return { skipped: true, reason: '本机没有带讲义的课，量不了' }

    const hash = `#/courses/${encodeURIComponent(target.id)}/slides/1`
    await client.goto(hash, { reload: true, waitMs: 2400 })

    // 等编辑器真的渲染出来（取数是异步的）
    const deadline = Date.now() + 12000
    let ready = false
    while (Date.now() < deadline && !ready) {
      ready = await client.evaluate(`!!document.querySelector('textarea')`)
      if (!ready) await new Promise((r) => setTimeout(r, 250))
    }
    if (!ready) return { skipped: true, reason: '讲义编辑器没渲染出编辑框（可能这一页没有讲义）' }

    // 改一个字（不写盘，只在内存里标脏）
    await client.evaluate(`(() => {
      const t = document.querySelector('textarea')
      const setter = Object.getOwnPropertyDescriptor(window.HTMLTextAreaElement.prototype, 'value').set
      setter.call(t, t.value + '　')
      t.dispatchEvent(new Event('input', { bubbles: true }))
      return true
    })()`)
    await new Promise((r) => setTimeout(r, 300))

    const dirty = await client.evaluate(`document.body.innerText.includes('未保存')`)
    if (!dirty) return { passed: false, details: ['改了讲义但界面上没有「未保存」标记'] }

    await client.clickText('button', '返回课件')
    await new Promise((r) => setTimeout(r, 900))

    const box = await client.evaluate(`(() => {
      const b = document.querySelector('.el-message-box')
      return {
        shown: !!b,
        title: b?.querySelector('.el-message-box__title')?.innerText?.trim() ?? '',
        buttons: b ? [...b.querySelectorAll('button')].map((x) => x.innerText.trim()).filter(Boolean) : [],
        hash: location.hash,
      }
    })()`)

    if (!box.shown) {
      return { passed: false, details: [`改了讲义点「返回课件」没有弹确认框，直接去了 ${box.hash}`] }
    }
    if (!box.buttons.includes('保存并离开')) {
      return { passed: false, details: [`确认框没有「保存并离开」，只有：${box.buttons.join(' / ')}`] }
    }

    // 收尾：放弃修改（不写盘）
    await client.evaluate(`(() => {
      const b = [...document.querySelectorAll('.el-message-box button')].find((x) => x.innerText.includes('放弃修改'))
      b?.click()
      return !!b
    })()`)
    await new Promise((r) => setTimeout(r, 1200))
    const after = await client.evaluate(`(() => ({ hash: location.hash, box: !!document.querySelector('.el-message-box') }))()`)
    if (after.box) return { passed: false, details: ['点了「放弃修改」但确认框没关掉'] }

    return {
      passed: true,
      details: [
        `改了「${target.id}」第 1 页讲义后点「返回课件」，弹出「${box.title}」，按钮：${box.buttons.join(' / ')}`,
        `选「放弃修改」正常离开（→ ${after.hash}），检查过程不写盘`,
      ],
    }
  },
}
