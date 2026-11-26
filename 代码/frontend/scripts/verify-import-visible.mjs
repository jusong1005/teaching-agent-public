/**
 * 验证「导入后不用手动刷新就能看到」。
 *
 *     node scripts/verify-import-visible.mjs
 *
 * 复现的是老师报的问题：导入完刷新才有。所以这里断言两件事：
 *   ① 传完文件，界面上**立刻**出现「刚导入 · 还没生成」这一条（不等任务、不刷新页面）；
 *   ② 用它起一个 dry-run，**任务跑完后界面自己出现这门课**（靠 store 里盯任务收尾的轮询），
 *      中间不重新加载页面。
 */

import { readFileSync, existsSync, rmSync } from 'node:fs'
import { basename, dirname, join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

import { connect, findEdge, launchEdge, markSetupSeen, sleep, waitForHttp } from './lib/cdp.mjs'

const HERE = dirname(fileURLToPath(import.meta.url))
const API = process.env.VITE_API_BASE ?? 'http://127.0.0.1:8765'
const BASE = 'http://localhost:5173'

const problems = []
const ok = (label, pass, detail = '') => {
  console.log(`  ${pass ? '✓' : '✗'} ${label}${detail ? ` — ${detail}` : ''}`)
  if (!pass) problems.push(label)
}

async function main() {
  const deck = resolve(join(HERE, '..', '..', '.work', '刷新验证课件.pptx'))
  if (!existsSync(deck)) throw new Error(`测试课件不存在：${deck}（先用 python-pptx 造一个）`)

  const health = await (await fetch(`${API}/api/health`)).json()
  const root = health.repoRoot ?? join(HERE, '..', '..', '..')
  console.log(`导入可见性验证 · 后端 v${health.version}\n`)

  // 先清干净：删掉可能残留的同名导入文件与产物
  const importedDir = join(root, 'data', 'imported')
  const name = basename(deck)
  for (const p of [join(importedDir, name), join(root, 'output', '刷新验证课件')]) {
    rmSync(p, { recursive: true, force: true })
  }

  // 直接用接口上传（界面里点文件选择框在 check:ui 的 import-dialog 项里验过）
  const form = new FormData()
  form.append('file', new Blob([readFileSync(deck)]), name)
  const uploaded = await (await fetch(`${API}/api/import`, { method: 'POST', body: form })).json()
  ok('上传成功', Boolean(uploaded.path), uploaded.path)

  const listed = await (await fetch(`${API}/api/imported`)).json()
  const hit = (listed.files ?? []).find((f) => f.path === uploaded.path)
  ok('立刻出现在 /api/imported 里', Boolean(hit), hit ? `${hit.name} · ${hit.sizeMb} MB` : '（没找到）')
  ok('标成"还没生成过"', hit?.generated === false, `generated=${hit?.generated}`)

  const edge = findEdge()
  const session = launchEdge({ edgePath: edge, url: `${BASE}/#/courses`, port: 9347 })
  let client = null
  try {
    client = await connect({ port: 9347 })
    await markSetupSeen(client)
    await client.goto('#/courses', { reload: true })
    await sleep(2000)

    // ① 界面上要能看到"刚导入"那一条（不刷新、不等任务）
    const shown = await client.evaluate(`(() => {
      const box = document.querySelector('.pending')
      return {
        has: Boolean(box),
        text: box?.textContent?.replace(/\\s+/g, ' ').trim().slice(0, 80) ?? null,
        buttons: [...(box?.querySelectorAll('button') ?? [])].map((b) => b.textContent.trim()),
      }
    })()`)
    ok('左栏出现「刚导入 · 还没生成」', Boolean(shown.has), shown.text ?? '（没有这一块）')
    ok('这一条带「生成」「预检」按钮', shown.buttons.includes('生成') && shown.buttons.includes('预检'), shown.buttons.join(' / '))

    // ② 点「预检」（dry-run，不花钱），任务跑完后界面应自己出现这门课
    await client.evaluate(`(() => {
      const box = document.querySelector('.pending')
      const pre = [...(box?.querySelectorAll('button') ?? [])].find((b) => b.textContent.trim() === '预检')
      pre?.click()
      return Boolean(pre)
    })()`)
    await sleep(1500)

    let appeared = null
    const deadline = Date.now() + 150000
    while (Date.now() < deadline) {
      appeared = await client.evaluate(`(() => {
        const names = [...document.querySelectorAll('.course .nm')].map((el) => el.textContent.trim())
        return { names, pending: document.querySelectorAll('.pending-row').length }
      })()`)
      if (appeared.names.some((n) => n.includes('刷新验证课件'))) break
      await sleep(2000)
    }
    ok(
      '任务跑完后课程自己出现（没有手动刷新页面）',
      appeared.names.some((n) => n.includes('刷新验证课件')),
      `列表：${appeared.names.join(' / ')} · 待生成 ${appeared.pending} 条`,
    )
    ok('「刚导入」那一条随之消失（已生成）', appeared.pending === 0, `还剩 ${appeared.pending} 条`)
  } finally {
    await client?.close()
    session.close()
  }

  // 收尾：把这次验证留下的东西删掉（导入文件 + 产物目录）
  rmSync(uploaded.path, { force: true })
  rmSync(join(root, 'output', '刷新验证课件'), { recursive: true, force: true })
  const left = existsSync(join(root, 'output', '刷新验证课件'))
  ok('验证残留已清理', !left, left ? '产物目录还在' : '导入文件与产物都删了')

  console.log(problems.length ? `\n✗ ${problems.length} 项没通过：${problems.join('；')}` : '\n✓ 导入后立刻可见、任务完自动刷新，都通过')
  return problems.length ? 1 : 0
}

main().then(
  (code) => process.exit(code),
  (error) => {
    console.error('验证失败：', error instanceof Error ? error.message : error)
    process.exit(2)
  },
)
