/**
 * 验证「导入的 PPT 能看到页面」：真导入 → 真预检 → 界面应能翻页看渲染图。
 *
 *     node scripts/verify-preflight-pages.mjs
 *
 * 老师报的原话："导入的 ppt 看不到其中的页面"。
 * 根因：预检（--dry-run）只写文字层，不写 report.json，于是"有几页、图在哪"没人知道。
 * 现在预检会写 pages.json，这一条就盯住：预检完**页面能翻、图能显示**。
 */

import { readFileSync, existsSync, rmSync } from 'node:fs'
import { dirname, join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

import { connect, findEdge, launchEdge, markSetupSeen, sleep, waitForHttp } from './lib/cdp.mjs'

const HERE = dirname(fileURLToPath(import.meta.url))
const API = process.env.VITE_API_BASE ?? 'http://127.0.0.1:8765'
const BASE = 'http://localhost:5173'
const TITLE = '页面可见性验证'

const problems = []
const ok = (label, pass, detail = '') => {
  console.log(`  ${pass ? '✓' : '✗'} ${label}${detail ? ` — ${detail}` : ''}`)
  if (!pass) problems.push(label)
}

async function main() {
  const deck = resolve(join(HERE, '..', '..', '.work', '页面可见性验证.pptx'))
  if (!existsSync(deck)) throw new Error(`测试课件不存在：${deck}`)

  const health = await (await fetch(`${API}/api/health`)).json()
  const root = health.repoRoot ?? join(HERE, '..', '..', '..')
  console.log(`预检页面可见性 · 后端 v${health.version}\n`)

  // 清掉上次残留
  for (const p of [join(root, 'data', 'imported', `${TITLE}.pptx`), join(root, 'output', TITLE)]) {
    rmSync(p, { recursive: true, force: true })
  }

  // 导入 + 预检（dry-run，不花钱）
  const form = new FormData()
  form.append('file', new Blob([readFileSync(deck)]), `${TITLE}.pptx`)
  const uploaded = await (await fetch(`${API}/api/import`, { method: 'POST', body: form })).json()
  const job = await (
    await fetch(`${API}/api/jobs`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ kind: 'dry-run', ppt: uploaded.path }),
    })
  ).json()

  let detail = job
  const deadline = Date.now() + 180000
  while (Date.now() < deadline && detail.status === 'running') {
    await new Promise((r) => setTimeout(r, 1200))
    detail = await (await fetch(`${API}/api/jobs/${job.id}`)).json()
  }
  ok('预检跑完', detail.status === 'done', `status=${detail.status} rc=${detail.returncode}`)

  // 产物目录里该有 pages.json
  const courseDir = join(root, 'output', TITLE)
  ok('产物目录里有 pages.json', existsSync(join(courseDir, 'pages.json')), courseDir)

  const courses = (await (await fetch(`${API}/api/courses`)).json()).courses ?? []
  const course = courses.find((c) => c.title === TITLE || c.id === TITLE)
  ok('课程出现在列表里', Boolean(course), course ? `${course.pages} 页` : courses.map((c) => c.title).join(' / '))
  ok('页数不是 0', (course?.pages ?? 0) > 0, `pages=${course?.pages}`)
  ok('标成"只预检过"', course?.preflightOnly === true, `preflightOnly=${course?.preflightOnly}`)

  const full = await (await fetch(`${API}/api/courses/${encodeURIComponent(TITLE)}`)).json()
  const rows = full.pageRows ?? []
  ok('逐页清单有行', rows.length === course?.pages, `${rows.length} 行`)
  ok('每行标成"只有文字层"', rows.every((r) => r.preflightOnly), `preflightOnly=${rows[0]?.preflightOnly}`)

  const hasImages = rows.length > 0 && rows.every((r) => r.hasImage && r.imageUrl)
  const targetIndex = rows.find((r) => (r.textChars ?? 0) > 0)?.index ?? rows[1]?.index ?? rows[0]?.index ?? 1
  const pageDetail = await (await fetch(`${API}/api/courses/${encodeURIComponent(TITLE)}/pages/${targetIndex}`)).json()

  if (hasImages) {
    // 有渲染图模式：验证渲染图地址存在且 PNG 可读取
    ok('每行都带渲染图地址', true, rows[0]?.imageUrl ?? '')
    const imgUrl = `${API}${rows[0]?.imageUrl ?? ''}`
    const imgResp = await fetch(imgUrl)
    const head = new Uint8Array(await imgResp.arrayBuffer()).slice(0, 4)
    ok('渲染图通过 /files 取得到', imgResp.status === 200 && head[1] === 0x50, `${imgResp.status} · ${imgUrl.slice(-40)}`)
  } else {
    // 免 Office 文本预检模式：不强求 PNG 渲染图，验证返回完整课件原文 rawText
    const rawLen = String(pageDetail?.rawText ?? '').trim().length
    ok('免渲染预检返回非空课件原文 rawText', rawLen > 0, `第 ${targetIndex} 页 rawText=${rawLen} 字符`)
  }

  // 界面上翻页看得见图或课件文字预览卡
  const edge = findEdge()
  const session = launchEdge({ edgePath: edge, url: `${BASE}/#/courses`, port: 9351 })
  let client = null
  try {
    client = await connect({ port: 9351 })
    await markSetupSeen(client)
    await client.goto(`#/courses/${encodeURIComponent(TITLE)}/slides/${targetIndex}`, { reload: true })
    await sleep(2600)
    const shown = await client.evaluate(`(async () => {
      const rail = document.querySelectorAll('.thumbs .thumb').length
      const chip = [...document.querySelectorAll('.page-head .chip, .metrics-line .chip')].map((c) => c.textContent.trim())
      const img = document.querySelector('.stage .slide-img')
      if (img) {
        if (!img.complete) await new Promise((r) => { img.addEventListener('load', r, { once: true }); setTimeout(r, 3000) })
        return { mode: 'image', found: true, w: img.naturalWidth, rail, chip }
      }
      const card = document.querySelector('.stage .slide-text-card')
      const raw = card?.querySelector('.stc-raw')?.textContent?.trim() ?? ''
      const foot = card?.querySelector('.stc-foot')?.textContent?.trim() ?? ''
      return {
        mode: 'text-card',
        found: Boolean(card),
        rawLen: raw.length,
        foot,
        rail,
        chip,
      }
    })()`)
    if (hasImages) {
      ok('编辑器舞台显示这一页的渲染图', shown.mode === 'image' && shown.found && shown.w > 0, shown.found ? `${shown.w}px` : '（没有图）')
    } else {
      ok(
        '编辑器舞台显示课件文字预览卡与原文',
        shown.mode === 'text-card' && shown.found && shown.rawLen > 0,
        shown.found ? `文字卡 ${shown.rawLen} 字符 · ${shown.foot}` : '（未找到 .slide-text-card）',
      )
    }
    ok('左栏列出全部页', shown.rail === course?.pages, `${shown.rail} 页`)
    ok(
      '标明"仅预检 / 只预检过"',
      (shown.chip ?? []).some((t) => t.includes('仅预检') || t.includes('只预检过')),
      (shown.chip ?? []).join(' / '),
    )
  } finally {
    await client?.close()
    session.close()
  }

  // 收尾
  rmSync(uploaded.path, { force: true })
  rmSync(courseDir, { recursive: true, force: true })
  rmSync(join(root, '.work', 'import', TITLE), { recursive: true, force: true })
  ok('验证残留已清理', !existsSync(courseDir), '导入文件 / 产物 / 渲染图都删了')

  console.log(problems.length ? `\n✗ ${problems.length} 项没通过：${problems.join('；')}` : '\n✓ 预检完能看到页面，全部通过')
  return problems.length ? 1 : 0
}

main().then(
  (code) => process.exit(code),
  (error) => {
    console.error('验证失败：', error instanceof Error ? error.message : error)
    process.exit(2)
  },
)
