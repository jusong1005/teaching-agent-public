/**
 * 检查项：布局对齐与间距。
 *
 * 规矩（也是踩过的坑）：网格里的卡片必须**顶边齐平**——早先用 `.card + .card { margin-top }`
 * 做间距，结果网格第 2..n 张卡各被顶下去 16px，看着就是"没对齐"。
 * 现在只允许用 `.stack > * + *` 之类的容器规则做纵向间距。
 *
 * 页面清单跟着界面走：**讲义编辑器只有真实产物一种模式**，所以它的地址要从 API 现取
 * （以前写死 `#/courses/ch1/slides/3` 是示例数据的路由）。
 */

const LIVE_PAGES = [
  { name: '课程概览', hash: '#/courses?tab=overview', selectors: ['.stats', '.two-col'] },
  { name: '任务中心', hash: '#/tasks', selectors: ['.stats'] },
  { name: '设置', hash: '#/settings', selectors: ['.body'] },
]

/** 讲义编辑器的地址只能现取：真实课程 id 里有中文与空格 */
async function editorPage() {
  const api = process.env.VITE_API_BASE ?? 'http://127.0.0.1:8765'
  try {
    const data = await (await fetch(`${api}/api/courses`)).json()
    const course = (data.courses ?? [])[0]
    if (!course) return null
    const page = (course.overPagesList ?? [])[0] ?? Math.min(3, course.pages || 1)
    return { name: '讲义编辑器', hash: `#/courses/${encodeURIComponent(course.id)}/slides/${page}`, selectors: ['.metrics', '.metrics .stack'] }
  } catch {
    return null
  }
}

const TOLERANCE = 1 // px，浏览器亚像素渲染允许

export default {
  name: 'align',
  title: '对齐与间距',
  async run(client) {
    const problems = []
    const editor = await editorPage()
    const pages = editor ? [...LIVE_PAGES, editor] : LIVE_PAGES
    for (const page of pages) {
      await client.goto(page.hash)
      for (const selector of page.selectors) {
        const rows = await client.evaluate(`(() => {
          return [...document.querySelectorAll(${JSON.stringify(selector)})].map((box) => {
            const style = getComputedStyle(box)
            const isGrid = style.display.includes('grid')
            const kids = [...box.children].filter((el) => el.getBoundingClientRect().height > 0)
            if (kids.length < 2) return null
            const tops = kids.map((el) => Math.round(el.getBoundingClientRect().top))
            const gaps = kids.slice(1).map((el, i) => Math.round(el.getBoundingClientRect().top - kids[i].getBoundingClientRect().bottom))
            // 网格可能换行：按列数切行，**逐行**要求顶边齐平。
            // （早先只比全局 max-min，换行后第 2 行天然更低，会被误报。）
            const cols = isGrid ? (style.gridTemplateColumns || '').split(' ').filter(Boolean).length || 1 : 1
            const rowSpread = []
            for (let i = 0; i < tops.length; i += cols) {
              const chunk = tops.slice(i, i + cols)
              rowSpread.push(Math.max(...chunk) - Math.min(...chunk))
            }
            return { display: style.display, isGrid, tops, cols, rowSpread, minGap: gaps.length ? Math.min(...gaps) : null }
          }).filter(Boolean)
        })()`)
        for (const row of rows) {
          if (row.isGrid) {
            const worst = Math.max(...row.rowSpread)
            if (worst > TOLERANCE) {
              problems.push(
                `${page.name} ${selector}：网格子项顶边相差 ${worst}px（${row.cols} 列，逐行 tops=${row.tops.join(',')}）`,
              )
            }
          } else if (row.minGap !== null && row.minGap < 4) {
            // 纵向堆叠：卡片之间要留出可见间距，但不能靠 margin 把网格子项顶下去
            problems.push(`${page.name} ${selector}：纵向间距只有 ${row.minGap}px（${row.display}）`)
            break
          }
        }
      }
    }
    return problems.length
      ? { passed: false, details: problems }
      : {
          passed: true,
          details: [
            `${pages.length} 个页面的网格子项顶边齐平，最小纵向间距 ≥ 4px`,
            `讲义编辑器：${editor ? editor.hash : '后端没有产物，跳过（课程概览 / 任务 / 设置已检查）'}`,
          ],
        }
  },
}
