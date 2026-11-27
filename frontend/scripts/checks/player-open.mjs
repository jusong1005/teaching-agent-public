/**
 * 检查项：课程页「课件」栏一打开就得有画面（原来的「播放器」页并进了这一栏）。
 *
 * 踩过的坑：播放器挂载时不选任何页，于是老师点进来看到的是空舞台、讲稿 0 字、0:00——
 * 东西明明都在磁盘上，点一次「下一页」才出来。这种"要点一下才有东西"的 bug 不会报错，
 * 只能靠断言"打开就有图、有缩略图、右边有讲义"抓住。
 *
 * 后端没起 / 没有出过图的章 → 跳过（不算失败），与仓库里 backend 检查同一套约定。
 */

const API = process.env.VITE_API_BASE ?? 'http://127.0.0.1:8765'

export default {
  name: 'player-open',
  title: '课件栏打开即有画面',
  async run(client) {
    let courses = []
    try {
      const health = await fetch(`${API}/api/health`)
      if (!health.ok) throw new Error(`health ${health.status}`)
      courses = (await (await fetch(`${API}/api/courses`)).json()).courses ?? []
    } catch (error) {
      return { skipped: true, reason: `后端没起（${API}）：${error instanceof Error ? error.message : error}` }
    }

    const target = courses.find((c) => c.pages > 0)
    if (!target) return { skipped: true, reason: '本机没有出过图的章，量不了' }

    // 让「当前章」就是它，然后刷新进课件栏
    await client.evaluate(`localStorage.setItem('ta.currentCourse', ${JSON.stringify(target.id)})`)
    await client.evaluate(`localStorage.removeItem('ta.currentGroup')`)
    await client.goto('#/courses?tab=slides', { reload: true, waitMs: 2600 })

    const deadline = Date.now() + 8000
    while (Date.now() < deadline) {
      const ready = await client.evaluate(`document.querySelectorAll('.thumb').length > 0`)
      if (ready) break
      await new Promise((r) => setTimeout(r, 250))
    }

    const probe = await client.evaluate(`(() => ({
      image: document.querySelector('.stage img')?.currentSrc ?? null,
      thumbs: document.querySelectorAll('.thumb').length,
      current: document.querySelector('.thumb.on .no')?.textContent ?? null,
      side: document.querySelector('.side-body')?.innerText?.trim()?.slice(0, 40) ?? '',
      play: [...document.querySelectorAll('.controls button')].some((b) => b.textContent.includes('播放')),
    }))()`)

    const problems = []
    if (!probe.thumbs) problems.push('打开课件栏没有缩略图')
    if (!probe.image) problems.push('打开课件栏舞台上没有图（没有加载任何一页）')
    if (!probe.current) problems.push('缩略图里没有标出当前页')
    if (!probe.side) problems.push('右边的讲义 / 讲稿是空的')
    if (!probe.play) problems.push('没有「播放」按钮')

    return problems.length
      ? { passed: false, details: problems }
      : {
          passed: true,
          details: [`「${target.id}」打开即停在第 ${probe.current} 页，${probe.thumbs} 张缩略图，右侧讲义已加载`],
        }
  },
}
