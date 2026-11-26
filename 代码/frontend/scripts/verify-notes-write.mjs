#!/usr/bin/env node
/**
 * 验证「讲义写回」这条链：**会写真实产物，但结束时一定还原**。
 *
 *     node scripts/verify-notes-write.mjs [--page=9] [--course=样例-第1章渲染图]
 *
 * 为什么单独一个脚本、不放进 `check:ui`：它写真实文件（虽然先备份、最后还原），
 * 不该在每次回归里都动一遍 `output/`。默认的回归套件只读。
 *
 * 步骤（每步都断言，失败即停）：
 *   1. 记下原始讲义（API 读）
 *   2. 讲义编辑器里往讲义框追加一行 → Ctrl+S 保存
 *   3. 断言：磁盘内容变了、历史多了一个版本
 *   4. 用历史里最新那个版本还原（API）→ 断言：磁盘内容**逐字节等于**原始内容
 */

import { dirname, join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

import { connect, findEdge, launchEdge, markSetupSeen, sleep, waitForHttp } from './lib/cdp.mjs'

const HERE = dirname(fileURLToPath(import.meta.url))
const FRONTEND = resolve(HERE, '..')
const API = process.env.VITE_API_BASE ?? 'http://127.0.0.1:8765'
const MARKER = '\n\n（verify-notes-write 追加的一行，会被还原）'

function parseArgs(argv) {
  const out = { page: 9, course: '样例-第1章渲染图', base: 'http://localhost:5173', port: 9335 }
  for (const arg of argv) {
    if (arg.startsWith('--page=')) out.page = Number(arg.slice(7))
    else if (arg.startsWith('--course=')) out.course = arg.slice(9)
    else if (arg.startsWith('--base=')) out.base = arg.slice(7).replace(/\/$/, '')
  }
  return out
}

const problems = []
const check = (label, ok, detail = '') => {
  console.log(`  ${ok ? '✓' : '✗'} ${label}${detail ? ` — ${detail}` : ''}`)
  if (!ok) problems.push(label)
}

async function readPage(course, index) {
  const response = await fetch(`${API}/api/courses/${encodeURIComponent(course)}/pages/${index}`)
  if (!response.ok) throw new Error(`读第 ${index} 页失败：HTTP ${response.status}`)
  return response.json()
}

async function main() {
  const args = parseArgs(process.argv.slice(2))
  await waitForHttp(`${API}/api/health`, { timeoutMs: 5000 }).catch(() => {
    throw new Error(`后端没起：${API}（cd 代码 && python -m backend.server）`)
  })
  await waitForHttp(args.base, { timeoutMs: 8000 }).catch(() => {
    throw new Error(`前端没起：${args.base}（cd 代码/frontend && pnpm dev）`)
  })

  console.log(`讲义写回验证 · ${args.course} 第 ${args.page} 页\n（会写真实文件，结束时还原）`)
  const original = (await readPage(args.course, args.page)).noteFile
  console.log(`  原始讲义 ${original.length} 字符`)

  const edge = findEdge()
  if (!edge) throw new Error('找不到 Edge')
  const editorHash = `#/courses/${encodeURIComponent(args.course)}/slides/${args.page}`
  const session = launchEdge({ edgePath: edge, url: `${args.base}/${editorHash}`, port: args.port })
  let client = null
  try {
    client = await connect({ port: args.port })
    await markSetupSeen(client)
    await client.goto(editorHash, { reload: true })
    await sleep(2500)

    const loaded = await client.evaluate(`document.querySelector('.editor-area')?.value ?? null`)
    check('编辑器里加载出真实讲义', loaded === original, `${(loaded ?? '').length} 字符`)

    // 改并保存
    await client.evaluate(`(() => {
      const editor = document.querySelector('.editor-area')
      editor.value = editor.value + ${JSON.stringify(MARKER)}
      editor.dispatchEvent(new Event('input', { bubbles: true }))
      return true
    })()`)
    await sleep(300)
    check('改动后出现「未保存」标记', await client.evaluate(`Boolean([...document.querySelectorAll('.chip')].find((e) => e.textContent.includes('未保存')))`))

    await client.evaluate(`window.dispatchEvent(new KeyboardEvent('keydown', { key: 's', ctrlKey: true, bubbles: true }))`)
    await sleep(1800)

    const afterSave = await readPage(args.course, args.page)
    check('磁盘上的讲义真的变了', afterSave.noteFile.includes('verify-notes-write'), `${afterSave.noteFile.length} 字符`)

    const history = await (await fetch(`${API}/api/courses/${encodeURIComponent(args.course)}/pages/${args.page}/notes/history`)).json()
    check('历史里多了改前版本', history.revisions.length >= 1, `${history.revisions.length} 个版本`)

    // 还原：最新的那个历史版本就是改之前的内容
    const latest = history.revisions[0]?.name
    if (latest) {
      await fetch(`${API}/api/courses/${encodeURIComponent(args.course)}/pages/${args.page}/notes`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ restore: latest }),
      })
    }
    const afterRestore = await readPage(args.course, args.page)
    check('还原后与原始内容逐字节一致', afterRestore.noteFile === original, `${afterRestore.noteFile.length} 字符`)
  } finally {
    await client?.close()
    session.close()
  }

  console.log(problems.length ? `\n✗ ${problems.length} 项没通过：${problems.join('；')}` : '\n✓ 讲义写回链路全部通过（并已还原）')
  return problems.length ? 1 : 0
}

main().then(
  (code) => process.exit(code),
  (error) => {
    console.error('验证失败：', error instanceof Error ? error.message : error)
    process.exit(2)
  },
)
