/**
 * 检查项：首次启动向导与 404 必须真的渲染出来。
 *
 * 为什么值得单独立一项：以前 `App.vue` 用「标签栏有没有标签」来决定渲不渲染页面，
 * 而向导与 404 **本来就不进标签栏**。于是新老师第一次打开时，界面显示的是
 * 「没有打开的页面」——向导永远看不见，`ta.setupDone` 永远写不上，每次启动都重演。
 * 这个 bug 不会报任何错、控制台也是干净的，只能靠断言"页面内容在不在这儿"抓住。
 * 顶部标签栏 2026-11-17 删了，页面总是渲染；这一项留着，防止以后又加回类似的渲染条件。
 */

const PROBE = `(() => ({
  hash: location.hash,
  h1: document.querySelector('h1')?.innerText?.trim() ?? '',
  // 注意：404 页自己也有 EmptyState，所以不能拿 .empty 判断，
  // 只认空工作区那张卡特有的那句话。
  emptyWorkspace: document.body.innerText.includes('没有打开的页面'),
  text: document.body.innerText.replace(/\\s+/g, ' ').slice(0, 160),
  steps: document.querySelectorAll('.step').length,
}))()`

export default {
  name: 'first-run',
  title: '首次启动向导与 404 可达',
  async run(client) {
    const problems = []

    // ① 全新用户（没走过向导）打开课程页 → 必须看到向导本身。
    //    本机已经有课程或配了 Key 时，App.vue 的 maybeShowSetup 按设计不进向导（当作这台电脑设置过了），
    //    这时①量不了，记一笔跳过，不算失败
    const API = process.env.VITE_API_BASE ?? 'http://127.0.0.1:8765'
    let configured = ''
    try {
      const [courses, saved] = await Promise.all([
        fetch(`${API}/api/courses`).then((r) => r.json()),
        fetch(`${API}/api/settings/providers`).then((r) => r.json()),
      ])
      if ((courses.courses ?? []).length) configured = `本机已有 ${courses.courses.length} 章产物`
      else if ((saved.providers ?? []).some((p) => p.hasKey)) configured = '本机已配置服务商'
    } catch {
      configured = ''
    }
    let freshNote = ''
    if (configured) {
      freshNote = `${configured}，按设计不进向导，①跳过`
    } else {
      await client.evaluate(`localStorage.removeItem('ta.setupDone')`)
      await client.goto('#/courses', { reload: true, waitMs: 1800 })
      const fresh = await client.evaluate(PROBE)
      if (fresh.hash !== '#/setup') {
        problems.push(`清掉 setupDone 后没被带到向导：hash=${fresh.hash}`)
      }
      if (fresh.steps === 0) {
        problems.push(`向导没渲染出来（页面显示的是「${fresh.text.slice(0, 40)}」）——第一次打开就卡住`)
      }
      if (fresh.h1 !== '渲染引擎') {
        problems.push(`向导第一步标题不对：${JSON.stringify(fresh.h1)}`)
      }
      freshNote = `清掉 setupDone 打开课程页 → ${fresh.hash}，向导第一步「${fresh.h1}」`
    }

    // ② 404：地址写错时要给页面，不是空工作区
    await client.goto('#/no-such-page', { reload: true, waitMs: 1400 })
    const notFound = await client.evaluate(PROBE)
    if (notFound.emptyWorkspace) {
      problems.push(`404 被空工作区盖住了：${notFound.text.slice(0, 60)}`)
    } else if (!/不存在|没有页面/.test(notFound.text)) {
      problems.push(`404 页面没有给出"页面不存在"的说明：${notFound.text.slice(0, 60)}`)
    }

    // 收尾：别把向导状态留给后面的检查项
    await client.evaluate(`localStorage.setItem('ta.setupDone', '1')`)

    return problems.length
      ? { passed: false, details: problems }
      : {
          passed: true,
          details: [
            freshNote,
            `404 有内容：${notFound.text.slice(0, 30)}`,
          ],
        }
  },
}
