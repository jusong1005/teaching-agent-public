/**
 * 检查项：时长账的一致性（用**真实产物**验）。
 *
 * 「老师设一个时长 → 讲义写到刚好讲满」这条链最容易被改坏：
 *   - 预算容量算错 → 目标时长装不下内容；
 *   - 各节时长之和对不上整章 → 界面上的账是假的；
 *   - 成片比预算长出一页的量（真出现过，多 124 秒）。
 *
 * 示例数据删掉之后，这个检查不再去点一个面板（那个面板是示例模式的东西），
 * 而是断言**界面显示的数字 == API 里的真实数字**，以及**各节之和 == 整章**：
 * 这两条错了，说明要么后端账算错了，要么界面把账显示错了。
 */

const toSec = (text) => {
  const m = String(text ?? '').match(/(\d+):(\d\d)/)
  return m ? Number(m[1]) * 60 + Number(m[2]) : null
}

export default {
  name: 'pacing',
  title: '时长账一致性（真实产物）',
  async run(client) {
    const problems = []
    const api = process.env.VITE_API_BASE ?? 'http://127.0.0.1:8765'

    let course = null
    try {
      const list = (await (await fetch(`${api}/api/courses`)).json()).courses ?? []
      course = list.find((c) => c.artifacts.pacing) ?? list[0] ?? null
    } catch {
      return { passed: true, skipped: true, details: [`后端没起（${api}），跳过时长账检查`] }
    }
    if (!course) return { passed: true, skipped: true, details: ['本机还没有产物，跳过时长账检查'] }
    if (!course.artifacts.pacing) {
      return { passed: true, skipped: true, details: [`「${course.title}」还没有 pacing.json（时长账是生成讲稿时算出来的），跳过`] }
    }

    const detail = await (await fetch(`${api}/api/courses/${encodeURIComponent(course.id)}`)).json()

    // ① 后端自己的账要对得上：各节之和 == 整章
    const sectionSum = (detail.sections ?? []).reduce((sum, s) => sum + (s.seconds ?? 0), 0)
    const total = detail.pacing?.total_seconds ?? detail.totalSeconds ?? null
    if (total && Math.abs(sectionSum - total) > 2) {
      problems.push(`后端账不对：各节之和 ${sectionSum}s ≠ 整章 ${total}s`)
    }

    // ② 界面显示的必须是同一套数字
    await client.goto('#/courses?tab=overview', { reload: true })
    await new Promise((r) => setTimeout(r, 1500))
    await client.evaluate(`(() => {
      const pick = [...document.querySelectorAll('.chapter')].find((el) =>
        el.textContent.includes(${JSON.stringify(course.title)}))
      pick?.click()
      return Boolean(pick)
    })()`)
    await new Promise((r) => setTimeout(r, 1800))

    const shown = await client.evaluate(`(() => {
      // 卡片与每行的值都挂了显式测试钩子（data-check），比猜 class 稳。
      // 不能读整张卡的 textContent：小节号「5.1」会和时长「2:28」粘成「5.12:28」，
      // 解析出来就成了 12:28（748 秒）——那是解析的错，不是界面的错。
      const head = document.querySelector('.course-head')?.textContent?.replace(/\\s+/g, ' ').trim() ?? ''
      const pacingCard = document.querySelector('[data-check="pacing"]')
      const pagesCard = document.querySelector('[data-check="pages"]')
      return {
        head,
        values: pacingCard
          ? [...pacingCard.querySelectorAll('[data-check="value"]')].map((el) => el.textContent.replace(/\\s+/g, ' ').trim())
          : null,
        rows: pagesCard ? pagesCard.querySelectorAll('.el-table__body tr').length : -1,
      }
    })()`)

    if (shown.rows < 0) problems.push('课程页找不到逐页表（缺 data-check="pages" 钩子？检查没生效）')
    if (!shown.values) problems.push('课程页找不到计时卡片（缺 data-check="pacing" 钩子？检查没生效）')

    if (!shown.head.includes(course.title)) problems.push(`课程页没显示选中的课：${shown.head.slice(0, 60)}`)
    if (!shown.head.includes(`${course.pages} 页`)) problems.push(`课程页页数不对：应 ${course.pages} 页，页头是「${shown.head.slice(0, 90)}」`)
    if (!shown.head.includes(course.time)) problems.push(`课程页预计时长不对：应 ${course.time}，页头是「${shown.head.slice(0, 90)}」`)
    if (shown.rows !== course.pages) problems.push(`课程页逐页表 ${shown.rows} 行 ≠ 整章 ${course.pages} 页`)

    // 每行一条：`实际 / 目标 分 · N 页`
    const perSection = (shown.values ?? []).map((text) => {
      const m = String(text).match(/^(\d+:\d\d)\s*\/\s*([\d.]+)\s*分\s*·\s*(\d+)\s*页/)
      return m ? { actual: toSec(m[1]), target: Number(m[2]), pages: Number(m[3]) } : null
    }).filter(Boolean)

    if (!perSection.length) {
      problems.push(`课程页的「计时：实际 vs 目标」里一节课都没解析出来：${JSON.stringify((shown.values ?? []).slice(0, 4))}`)
    } else {
      const uiSum = perSection.reduce((sum, b) => sum + b.actual, 0)
      const uiPages = perSection.reduce((sum, b) => sum + b.pages, 0)
      if (Math.abs(uiSum - sectionSum) > 3) {
        problems.push(
          `界面各节之和 ${uiSum}s ≠ API 各节之和 ${sectionSum}s；` +
            `解析到 ${perSection.length} 条（前 6 条：${perSection.slice(0, 6).map((b) => `${b.actual}s/${b.pages}页`).join(' ')}）`,
        )
      }
      if (uiPages !== course.pages) problems.push(`界面各节页数之和 ${uiPages} ≠ 整章 ${course.pages} 页`)
      if (perSection.length !== (detail.sections ?? []).length) {
        problems.push(`界面渲染了 ${perSection.length} 节，API 有 ${(detail.sections ?? []).length} 节`)
      }
    }

    return problems.length
      ? { passed: false, details: problems }
      : {
          passed: true,
          details: [
            `「${course.title}」${course.pages} 页 · ${course.time} · ${perSection.length} 个小节`,
            `账对得上：各节之和 ${sectionSum}s = 整章 ${total ?? sectionSum}s；界面各节之和 ${perSection.reduce((s, b) => s + b.actual, 0)}s、页数和 ${perSection.reduce((s, b) => s + b.pages, 0)}、逐页表 ${shown.rows} 行`,
          ],
        }
  },
}
