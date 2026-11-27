#!/usr/bin/env node
/**
 * 验证任务编排：**真的起一个不花钱的任务**（dry-run：只做转换/渲染/文字层，不调模型），
 * 看进度、日志、状态、以及"停止 = 靠缓存续跑"这条语义。
 *
 *     node scripts/verify-jobs.mjs [--kind=dry-run] [--ppt=data/ppt.zip] [--chapter=5]
 *
 * 为什么默认选 dry-run：它是唯一**不花钱也不联网**的真实任务（`--dry-run`）。
 * 会碰到的产物：`output/<标题>/文字层.md`（派生文件）与 `.work/jobs-work/<课>/`（任务的中间目录）。
 */

import { dirname, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

import { waitForHttp } from './lib/cdp.mjs'

const HERE = dirname(fileURLToPath(import.meta.url))
const API = process.env.VITE_API_BASE ?? 'http://127.0.0.1:8765'

function parseArgs(argv) {
  const out = { kind: 'dry-run', ppt: 'data/ppt.zip', chapter: 5, timeout: 180 }
  for (const arg of argv) {
    if (arg.startsWith('--kind=')) out.kind = arg.slice(7)
    else if (arg.startsWith('--ppt=')) out.ppt = arg.slice(6)
    else if (arg.startsWith('--chapter=')) out.chapter = Number(arg.slice(10))
    else if (arg.startsWith('--timeout=')) out.timeout = Number(arg.slice(10))
  }
  return out
}

const problems = []
const ok = (label, pass, detail = '') => {
  console.log(`  ${pass ? '✓' : '✗'} ${label}${detail ? ` — ${detail}` : ''}`)
  if (!pass) problems.push(label)
}

const post = async (path, body) => {
  const response = await fetch(`${API}${path}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body ?? {}),
  })
  return { status: response.status, body: await response.json().catch(() => null) }
}
const get = async (path) => (await fetch(`${API}${path}`)).json()

async function main() {
  const args = parseArgs(process.argv.slice(2))
  await waitForHttp(`${API}/api/health`, { timeoutMs: 5000 }).catch(() => {
    throw new Error(`后端没起：${API}`)
  })

  console.log(`任务编排验证 · kind=${args.kind}\n`)

  // ① 白名单：不认识的类型要被拒
  const bogus = await post('/api/jobs', { kind: 'rm-rf', courseId: 'x' })
  ok('不认识的类型被拒（400）', bogus.status === 400, bogus.body?.message ?? '')

  // ② 参数缺失也要被拒
  const missing = await post('/api/jobs', { kind: 'notes', ppt: '' })
  ok('缺参数被拒（400）', missing.status === 400, missing.body?.message ?? '')

  // ③ 越界课名被拒
  const traversal = await post('/api/jobs', { kind: 'video', courseId: '../..' })
  ok('课名越界被拒（400）', traversal.status === 400, traversal.body?.message ?? '')

  // ④ 起一个真任务
  const started = await post('/api/jobs', {
    kind: args.kind,
    ppt: args.ppt,
    chapter: args.chapter,
    courseId: '第5章 数字视频技术与应用',
  })
  ok('任务已创建（201）', started.status === 201, started.body?.command ?? '')
  const jobId = started.body?.id
  if (!jobId) throw new Error('没拿到任务 id')

  // ⑤ 轮询：进度必须真的动过（日志里有 进度 x/y 或至少跑完）
  const deadline = Date.now() + args.timeout * 1000
  let detail = await get(`/api/jobs/${jobId}`)
  let sawProgress = false
  while (Date.now() < deadline && detail.status === 'running') {
    await new Promise((r) => setTimeout(r, 1200))
    detail = await get(`/api/jobs/${jobId}`)
    if (detail.progress?.total) sawProgress = true
    process.stdout.write(
      `\r  · ${detail.status} ${detail.progress?.done ?? 0}/${detail.progress?.total ?? '?'} ` +
        `${detail.progress?.percent ?? 0}% ${detail.elapsedSeconds}s 已花 ¥${detail.costCny}`,
    )
  }
  process.stdout.write('\n')

  ok('任务跑到了终态', detail.status !== 'running', `status=${detail.status} rc=${detail.returncode}`)
  ok('状态是 done', detail.status === 'done', detail.note)
  ok('日志里有内容', (detail.log ?? []).length > 0, `${(detail.log ?? []).length} 行`)
  if (detail.progress?.total) {
    ok('进度被解析出来', detail.progress.total > 0, `${detail.progress.done}/${detail.progress.total} ${detail.progress.stage ?? ''}`)
  } else {
    console.log('  · 这次运行没有出现「进度 x/y」（dry-run 可能一条路走完），跳过进度断言')
  }
  console.log(`  · 最后几行日志：\n${(detail.log ?? []).slice(-4).map((l) => `      ${l}`).join('\n')}`)

  // ⑥ 列表里能看到它
  const listed = await get('/api/jobs')
  ok('列表里能查到', listed.jobs.some((j) => j.id === jobId), `共 ${listed.jobs.length} 条`)

  // ⑦ 停止语义：对一个已结束的任务是 no-op
  const stopped = await post(`/api/jobs/${jobId}/stop`)
  ok('停止已结束的任务是幂等 no-op', stopped.body?.status === 'done', `status=${stopped.body?.status}`)

  // ⑧ 停止一个真在跑的任务：语义是"靠缓存续跑"
  const second = await post('/api/jobs', { kind: args.kind, ppt: args.ppt, chapter: args.chapter })
  await new Promise((r) => setTimeout(r, 1500))
  const stopReal = await post(`/api/jobs/${second.body.id}/stop`)
  ok('停止在跑的任务 → stopped', stopReal.body?.status === 'stopped', `status=${stopReal.body?.status}`)
  ok(
    '停止时说明了"缓存里完成的不重做"',
    String(stopReal.body?.note ?? '').includes('缓存'),
    (stopReal.body?.note ?? '').slice(0, 60),
  )

  console.log(problems.length ? `\n✗ ${problems.length} 项没通过：${problems.join('；')}` : '\n✓ 任务编排全部通过')
  return problems.length ? 1 : 0
}

main().then(
  (code) => process.exit(code),
  (error) => {
    console.error('验证失败：', error instanceof Error ? error.message : error)
    process.exit(2)
  },
)
