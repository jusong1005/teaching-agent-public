/**
 * 检查项：后端接入连通性（**后端没起就跳过**，不算失败）。
 *
 * 这一项存在的意义：课程页是读真实数据的主页面，很容易被改动破坏，
 * 而它又依赖 `backend/server.py` 起没起——所以"跳过"和"失败"必须区分清楚。
 */

const API = process.env.VITE_API_BASE ?? 'http://127.0.0.1:8765'

async function apiUp() {
  try {
    const response = await fetch(`${API}/api/health`, { signal: AbortSignal.timeout(2500) })
    if (!response.ok) return null
    return await response.json()
  } catch {
    return null
  }
}

export default {
  name: 'backend',
  title: '本机后端接入（后端不在则跳过）',
  async run(client) {
    const health = await apiUp()
    if (!health) {
      return {
        skipped: true,
        reason: `连不上 ${API}（起一下：cd 代码 && python -m backend.server）`,
        details: ['跳过：界面此时应当显示「示例数据 · 后端未连接」'],
      }
    }

    const problems = []
    // 逐页表、生成卡在课程页的「概览」栏（课程页 2026-11-17 改成课件 / 习题 / 知识图谱 / 概览四栏）
    await client.goto('#/courses?tab=overview', { reload: true })

    // 从 Node 侧拿课程列表：后面要用 course.id 直接进"讲义编辑器真实模式"
    let best = null
    try {
      const data = await (await fetch(`${API}/api/courses`)).json()
      best =
        [...(data.courses ?? [])].sort(
          (a, b) => (b.hasAudio ? 1 : 0) - (a.hasAudio ? 1 : 0) || b.artifacts.clips - a.artifacts.clips,
        )[0] ?? null
    } catch {
      /* 拿不到就退回界面默认顺序 */
    }

    // 标题栏那个 chip 要写 **课件的名字**（PPT 文件名或课程名），不是"本机产物"这种话术
    const chip = await client.evaluate(`document.querySelector('.titlebar .chip')?.textContent?.trim() ?? null`)
    const chipOk =
      Boolean(chip) && (chip.includes('.ppt') || (best?.title ? chip.includes(best.title.split(' ')[0]) : false))
    if (!chipOk) {
      problems.push(`标题栏 chip 是「${chip}」，应写课件名（如「${best?.title ?? '第5章 数字视频技术与应用'}.ppt」）`)
    }

    // 挑一门"有音频"的课来验（否则可能选到没跑 --tts 的那门，音频路径压根没被摸到）
    const preferred = await client.evaluate(`(() => {
      const picks = [...document.querySelectorAll('.chapter-row .chapter:not(.pending)')]
      const wanted = ${JSON.stringify(best?.title ?? '')}
      const target = picks.find((el) => wanted && el.textContent.includes(wanted)) ?? picks[0]
      target?.click()
      return target ? target.textContent.replace(/\\s+/g, ' ').trim().slice(0, 40) : null
    })()`)
    await new Promise((r) => setTimeout(r, 1200))

    const list = await client.evaluate(`(() => {
      const picks = [...document.querySelectorAll('.chapter-row .chapter:not(.pending)')].map((el) => el.textContent.replace(/\\s+/g, ' ').trim())
      const rows = document.querySelectorAll('.el-table__body tr').length
      return { picks, rows }
    })()`)
    if (!list.picks.length) problems.push('课程列表是空的（后端在跑但一门产物都没有？）')
    if (!list.rows) problems.push('逐页表没有行')

    // 生成卡与导出入口都在课程页上（「生成结果」页已并进来）
    const merged = await client.evaluate(`(() => ({
      generate: Boolean(document.querySelector('.gen-anchor .gen-row button')),
      exports: document.querySelectorAll('.arts .exp').length,
    }))()`)
    if (!merged.generate) problems.push('课程页没有「生成」卡的任务按钮')

    // 讲义编辑器的**真实产物模式**：舞台必须是真渲染图，不能是画出来的占位骨架。
    // （这一条是被问出来的："为啥 ppt 不是真实的"——原来是编辑器没接真实数据。）
    const liveCourse = best?.id ?? ''
    const livePageNo = (best?.overPagesList ?? [])[0] ?? 9
    if (!liveCourse) {
      problems.push('拿不到课程 id，没法验证讲义编辑器的真实模式')
    } else {
      await client.goto(`#/courses/${encodeURIComponent(liveCourse)}/slides/${livePageNo}`, { reload: true })
      await new Promise((r) => setTimeout(r, 2500))
      const stage = await client.evaluate(`(async () => {
        // 舞台里的真渲染图：2026-11-08 按老师反馈重排过（图直接放在 .stage 里等比缩放）
        const img = document.querySelector('.stage .slide-img, .slide .slide-img')
        if (!img) return { found: false }
        if (!img.complete) await new Promise((r) => { img.addEventListener('load', r, { once: true }); setTimeout(r, 3000) })
        const rail = document.querySelectorAll('.thumbs .thumb').length
        const notes = (document.querySelector('.editor-area')?.value ?? '').length
        return { found: true, w: img.naturalWidth, src: img.getAttribute('src'), rail, notes }
      })()`)
      if (!stage.found) problems.push('讲义编辑器的舞台里没有渲染图')
      else if (!stage.w) problems.push('讲义编辑器的图没解码出来（naturalWidth = 0）')
      else if (!String(stage.src).includes('/files/')) problems.push(`渲染图不是来自本机文件服务：${stage.src}`)
      if (stage.found && !stage.rail) problems.push('讲义编辑器左栏没有真实页列表')
      if (stage.found && !stage.notes) problems.push('讲义编辑器没有加载出真实讲义内容')
      var stageInfo = stage
    }

    return problems.length
      ? { passed: false, details: problems }
      : {
          passed: true,
          details: [
            `后端 v${health.version}（pid ${health.pid}）· ${health.courseCount} 门产物`,
            `选中的课：${preferred ?? '默认第一门'}`,
            `chip「${chip}」· 逐页 ${list.rows} 行 · 导出入口 ${merged.exports} 个`,
            `讲义编辑器：舞台 ${stageInfo?.w ?? 0}px 真渲染图 · 左栏 ${stageInfo?.rail ?? 0} 页 · 讲义 ${stageInfo?.notes ?? 0} 字符`,
          ],
        }
  },
}
