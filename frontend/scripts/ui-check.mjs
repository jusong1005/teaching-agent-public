#!/usr/bin/env node
/**
 * 一键 UI 回归：`pnpm run check:ui`
 *
 * 做三件事：
 *   1. 前置检查（Vite 起没起、Edge 在哪）——**前置失败退出码 2**，和"检查没过"区分开；
 *   2. 起一个无头 Edge（临时 profile）连 CDP，按序跑 `scripts/checks/*.mjs`；
 *   3. 汇总打印，写 `.work/ui-report.json`，**有失败退出码 1**。
 *
 * 选项：
 *   --only=align,backend    只跑指定检查（逗号分隔）
 *   --headed                显示窗口（调试用；尺寸矩阵检查只有带它才是真窗口）
 *   --base=http://...       前端地址（默认 http://localhost:5173）
 *   --port=9333             DevTools 端口
 *   --keep-profile          保留临时 profile（排查用）
 *
 * 设计取舍：这个 runner **不负责启动 Vite**。前端没起就直接告诉你怎么起，
 * 不去偷偷拉一个 dev server——那会让"我到底在测哪份代码"变得含糊。
 */

import { existsSync, mkdirSync, readdirSync, writeFileSync } from 'node:fs'
import { dirname, join, resolve } from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'

import { connect, findEdge, launchEdge, markSetupSeen, sleep, waitForHttp } from './lib/cdp.mjs'

const HERE = dirname(fileURLToPath(import.meta.url))
const FRONTEND = resolve(HERE, '..')
const WORK_DIR = join(FRONTEND, '.work')

function parseArgs(argv) {
  const out = { only: null, headed: false, base: 'http://localhost:5173', port: 9333, keepProfile: false }
  for (const arg of argv) {
    if (arg.startsWith('--only=')) out.only = arg.slice(7).split(',').map((s) => s.trim()).filter(Boolean)
    else if (arg === '--headed') out.headed = true
    else if (arg.startsWith('--base=')) out.base = arg.slice(7).replace(/\/$/, '')
    else if (arg.startsWith('--port=')) out.port = Number(arg.slice(7))
    else if (arg === '--keep-profile') out.keepProfile = true
  }
  return out
}

async function loadChecks(only) {
  const dir = join(HERE, 'checks')
  const files = readdirSync(dir).filter((f) => f.endsWith('.mjs')).sort()
  const checks = []
  for (const file of files) {
    const mod = await import(pathToFileURL(join(dir, file)).href)
    if (!mod.default?.name || typeof mod.default.run !== 'function') continue
    if (only && !only.includes(mod.default.name)) continue
    checks.push(mod.default)
  }
  return checks
}

async function main() {
  const args = parseArgs(process.argv.slice(2))
  const started = Date.now()

  console.log('Lectio · 前端 UI 回归\n' + '─'.repeat(58))

  // ---------- 前置检查 ----------
  const edge = findEdge()
  if (!edge) {
    console.error('✗ 找不到 Edge（Chromium）。检查脚本要真实浏览器才能跑。')
    return 2
  }
  if (!args.headed && process.platform === 'win32') {
    // 无头模式照样能用 Emulation 改视口，所以不需要真的开窗口
  }
  try {
    await waitForHttp(args.base, { timeoutMs: 8000 })
  } catch {
    console.error(`✗ 前端没起：${args.base} 没响应。`)
    console.error('  先在另一个终端跑：cd 代码/frontend && pnpm dev')
    return 2
  }
  console.log(`✓ 前端 ${args.base}`)
  console.log(`✓ 浏览器 ${edge}`)
  if (args.headed) console.log('· headed 模式（窗口可见，尺寸矩阵更真实）')

  const checks = await loadChecks(args.only)
  if (!checks.length) {
    console.error(`✗ 没有匹配的检查项（--only=${args.only?.join(',') ?? ''}）`)
    return 2
  }
  console.log(`· 检查项 ${checks.map((c) => c.name).join(', ')}\n`)

  // ---------- 起浏览器 ----------
  const session = launchEdge({ edgePath: edge, url: `${args.base}/#/courses`, port: args.port, keepProfile: args.keepProfile })
  const results = []
  let client = null
  try {
    client = await connect({ port: args.port })
    await markSetupSeen(client)

    for (const check of checks) {
      const label = `${check.title}（${check.name}）`
      process.stdout.write(`▶ ${label} … `)
      const begin = Date.now()
      try {
        const outcome = await check.run(client, { base: args.base })
        const ms = Date.now() - begin
        results.push({ name: check.name, title: check.title, ms, ...outcome })
        if (outcome.skipped) console.log(`跳过（${outcome.reason}）`)
        else if (outcome.passed) console.log(`通过（${(ms / 1000).toFixed(1)}s）`)
        else console.log(`失败（${outcome.details?.length ?? 0} 条）`)
      } catch (error) {
        const ms = Date.now() - begin
        const message = error instanceof Error ? error.message : String(error)
        results.push({ name: check.name, title: check.title, ms, passed: false, details: [`检查本身抛错：${message}`] })
        console.log(`出错（${message.slice(0, 80)}）`)
      }
    }
  } finally {
    await client?.close()
    session.close()
  }

  // ---------- 汇总 ----------
  console.log('\n' + '─'.repeat(58))
  for (const result of results) {
    const mark = result.skipped ? '○' : result.passed ? '✓' : '✗'
    console.log(`${mark} ${result.title}`)
    for (const detail of result.details ?? []) console.log(`    ${detail}`)
    if (result.note) console.log(`    （${result.note}）`)
  }

  const failed = results.filter((r) => !r.passed && !r.skipped)
  const skipped = results.filter((r) => r.skipped)
  const passed = results.filter((r) => r.passed)
  const seconds = ((Date.now() - started) / 1000).toFixed(1)
  console.log('─'.repeat(58))
  console.log(`通过 ${passed.length} · 失败 ${failed.length} · 跳过 ${skipped.length} · 用时 ${seconds}s`)

  if (!existsSync(WORK_DIR)) mkdirSync(WORK_DIR, { recursive: true })
  const report = join(WORK_DIR, 'ui-report.json')
  writeFileSync(report, JSON.stringify({ at: new Date().toISOString(), base: args.base, results }, null, 2), 'utf8')
  console.log(`报告：${report}`)

  if (skipped.length && !failed.length) {
    console.log('（跳过项通常是因为依赖没起来，例如 backend 需要 python -m backend.server）')
  }
  await sleep(100)
  return failed.length ? 1 : 0
}

main().then(
  (code) => process.exit(code),
  (error) => {
    console.error('runner 崩了：', error)
    process.exit(2)
  },
)
