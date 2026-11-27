/**
 * 检查项：三种窗口宽度下的文字裁切 + 暗色对比度。
 *
 * 这两件事都是"改了别处悄悄弄坏"的典型：
 *   - 写死宽度的 label（`.label { width: 92px }`）让「1.1 数字媒体基础」连 1920 宽都被截；
 *   - 暗色下把 accent 当底色又配白字，对比度只有 2.14:1（WCAG AA 要 4.5）。
 *
 * 对比度算法**必须按 alpha 合成真实底色**：半透明 chip 直接拿 backgroundColor 算亮度
 * 会得到一堆假 1:1 误报（上一版就踩了）。
 */

const PAGES = [
  ['课程', '#/courses'],
  ['任务中心', '#/tasks'],
  ['课件', '#/courses?tab=slides'],
  ['习题', '#/courses?tab=exercises'],
  ['知识图谱', '#/courses?tab=graph'],
  ['课程概览', '#/courses?tab=overview'],
  ['设置', '#/settings'],
]

/** 讲义编辑器的地址要现取（真实课程 id 带中文与空格；示例路由已经删掉） */
async function editorHash() {
  const api = process.env.VITE_API_BASE ?? 'http://127.0.0.1:8765'
  try {
    const course = (await (await fetch(`${api}/api/courses`)).json()).courses?.[0]
    if (!course) return null
    const page = (course.overPagesList ?? [])[0] ?? Math.min(3, course.pages || 1)
    return ['讲义编辑器', `#/courses/${encodeURIComponent(course.id)}/slides/${page}`]
  } catch {
    return null
  }
}

const SIZES = [
  [1280, 800],
  [1600, 1000],
  [1920, 1080],
]

const OVERFLOW_PROBE = `(() => {
  const de = document.scrollingElement
  const clipped = []
  const ignored = []
  document.querySelectorAll('*').forEach((el) => {
    const cs = getComputedStyle(el)
    const text = (el.childElementCount === 0 ? el.textContent : '').trim()
    if (!text || text.length < 4) return
    const box = el.getBoundingClientRect()
    if (box.width < 24 || box.height < 8) return
    const hidden = cs.overflow === 'hidden' || cs.overflowX === 'hidden' || cs.textOverflow === 'ellipsis'
    if (!hidden || el.scrollWidth - el.clientWidth <= 2) return
    const item = { sel: String(el.className || el.tagName).slice(0, 28), text: text.slice(0, 26), over: el.scrollWidth - el.clientWidth }
    // 省略号不是问题、**看不见全文**才是问题。两种"故意省略但能看全"的写法放行：
    //   · Element Plus 表格列开了 show-overflow-tooltip（单元格悬停看全）；
    //   · 自己写了 title 属性的（悬停看全）——窄栏里的标题、长路径都用这个。
    // 表格里没开 tooltip 又被截的，仍然算问题。
    const inTable = Boolean(el.closest('.el-table'))
    const hasTooltip = el.classList.contains('el-tooltip') || el.hasAttribute('title')
    if (hasTooltip || (inTable && hasTooltip)) ignored.push(item)
    else clipped.push(item)
  })
  return { horiz: de.scrollWidth - window.innerWidth, clipped: clipped.slice(0, 6), ignoredCount: ignored.length }
})()`

const CONTRAST_PROBE = `(() => {
  const parse = (c) => {
    const m = String(c).match(/rgba?\\(([^)]+)\\)/)
    if (!m) return null
    const p = m[1].split(',').map(Number)
    return { r: p[0], g: p[1], b: p[2], a: p.length > 3 ? p[3] : 1 }
  }
  const lum = (c) => {
    const f = (v) => { v /= 255; return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4) }
    return 0.2126 * f(c.r) + 0.7152 * f(c.g) + 0.0722 * f(c.b)
  }
  const bgOf = (el) => {
    const chain = []
    let cur = el
    while (cur) { chain.push(cur); cur = cur.parentElement }
    chain.reverse()
    let base = { r: 255, g: 255, b: 255 }
    for (const node of chain) {
      const c = parse(getComputedStyle(node).backgroundColor)
      if (!c || c.a === 0) continue
      base = { r: c.r * c.a + base.r * (1 - c.a), g: c.g * c.a + base.g * (1 - c.a), b: c.b * c.a + base.b * (1 - c.a) }
    }
    return base
  }
  const bad = []
  document.querySelectorAll('span, p, b, em, h1, h2, h3, td, th, button, .muted').forEach((el) => {
    const text = (el.childElementCount === 0 ? el.textContent : '').trim()
    if (!text || text.length < 2) return
    const box = el.getBoundingClientRect()
    if (box.width < 6 || box.height < 6) return
    const cs = getComputedStyle(el)
    if (parseFloat(cs.opacity) < 0.5) return
    const fg = parse(cs.color)
    if (!fg || fg.a === 0) return
    const bg = bgOf(el)
    const front = { r: fg.r * fg.a + bg.r * (1 - fg.a), g: fg.g * fg.a + bg.g * (1 - fg.a), b: fg.b * fg.a + bg.b * (1 - fg.a) }
    const l1 = lum(front); const l2 = lum(bg)
    const ratio = (Math.max(l1, l2) + 0.05) / (Math.min(l1, l2) + 0.05)
    if (ratio < 3) {
      bad.push({
        text: text.slice(0, 18),
        ratio: Number(ratio.toFixed(2)),
        cls: String(el.className || el.tagName).slice(0, 26),
        bg: 'rgb(' + [bg.r, bg.g, bg.b].map((v) => Math.round(v)).join(',') + ')',
      })
    }
  })
  const seen = new Set()
  return bad.filter((b) => { const k = b.cls + b.ratio; if (seen.has(k)) return false; seen.add(k); return true }).slice(0, 8)
})()`

export default {
  name: 'text-contrast',
  title: '文字裁切与暗色对比度',
  async run(client) {
    const problems = []
    let ignored = 0
    const editor = await editorHash()
    const pages = editor ? [...PAGES, editor] : PAGES

    // ① 三种宽度下的裁切与横向溢出（用 CDP 真改视口，不是 CSS 假装变窄）
    for (const [width, height] of SIZES) {
      await client.setViewport(width, height)
      for (const [name, hash] of pages) {
        await client.goto(hash)
        const result = await client.evaluate(OVERFLOW_PROBE)
        ignored += result.ignoredCount
        if (result.horiz > 0) problems.push(`${width}px ${name}：横向溢出 ${result.horiz}px`)
        for (const item of result.clipped) {
          problems.push(`${width}px ${name}：文字被裁「${item.text}」← .${item.sel}（超 ${item.over}px）`)
        }
      }
    }
    await client.clearViewport()

    // ② 暗色对比度
    await client.evaluate(`localStorage.setItem('ta.theme', 'dark')`)
    for (const [name, hash] of pages) {
      await client.goto(hash, { reload: true })
      const bad = await client.evaluate(CONTRAST_PROBE)
      for (const item of bad) {
        problems.push(`暗色 ${name}：「${item.text}」对比度 ${item.ratio}:1（字色 ${item.cls} 底色 ${item.bg}）`)
      }
    }
    await client.evaluate(`localStorage.setItem('ta.theme', 'light')`)

    const limited = problems.slice(0, 12)
    const tail = ignored ? `（另有 ${ignored} 处表格内省略属 EP 的 show-overflow-tooltip 行为，已忽略）` : ''
    return problems.length
      ? { passed: false, details: limited, note: (problems.length > limited.length ? `共 ${problems.length} 条，只显示前 12 条 ` : '') + tail }
      : {
          passed: true,
          details: [
            `${pages.length} 个页面 × ${SIZES.length} 种宽度（真改视口）无裁切、无横向溢出；暗色下无对比度 < 3:1 的文字${tail}`,
            editor ? `含讲义编辑器（真实产物）：${editor[1]}` : '讲义编辑器未测（后端没有产物）',
          ],
        }
  },
}
