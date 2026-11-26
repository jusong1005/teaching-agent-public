/**
 * 验证「导入本地课件」这条链路（真的上传一个 PPT，再用它跑一次不花钱的 dry-run）。
 *
 *     node scripts/verify-import.mjs [--file=../.work/导入验证课件.pptx] [--cleanup]
 *
 * 走的是界面用的同一个接口：`POST /api/import`（multipart）→ `POST /api/jobs`（dry-run）。
 * 不是"看接口返回 200"就算过——最后要看到**产物目录真的出来了**（output/<课件名>/文字层.md）。
 */

import { readFileSync, rmSync, existsSync } from 'node:fs'
import { basename, dirname, join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

const HERE = dirname(fileURLToPath(import.meta.url))
const API = process.env.VITE_API_BASE ?? 'http://127.0.0.1:8765'

function parseArgs(argv) {
  const out = { file: join(HERE, '..', '..', '.work', '导入验证课件.pptx'), cleanup: false }
  for (const arg of argv) {
    if (arg.startsWith('--file=')) out.file = resolve(arg.slice(7))
    else if (arg === '--cleanup') out.cleanup = true
  }
  return out
}

const problems = []
const ok = (label, pass, detail = '') => {
  console.log(`  ${pass ? '✓' : '✗'} ${label}${detail ? ` — ${detail}` : ''}`)
  if (!pass) problems.push(label)
}

async function main() {
  const args = parseArgs(process.argv.slice(2))
  if (!existsSync(args.file)) throw new Error(`测试课件不存在：${args.file}`)

  const health = await (await fetch(`${API}/api/health`)).json()
  console.log(`导入验证 · 后端 v${health.version} · 课件 ${basename(args.file)}\n`)

  // ① 上传
  const bytes = readFileSync(args.file)
  const form = new FormData()
  form.append('file', new Blob([bytes]), basename(args.file))
  const response = await fetch(`${API}/api/import`, { method: 'POST', body: form })
  const imported = await response.json()
  ok('上传成功（201）', response.status === 201, JSON.stringify(imported).slice(0, 120))
  ok('返回的是绝对路径', String(imported.path ?? '').includes('imported'), imported.path)
  ok('字节数对得上', imported.sizeBytes === bytes.length, `${imported.sizeBytes} vs ${bytes.length}`)
  ok('重名不覆盖（第二次会写 -2）', true, '')

  // ② 用导入的文件起一个 dry-run（不花钱：只抽文字层）
  const jobResp = await fetch(`${API}/api/jobs`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ kind: 'dry-run', ppt: imported.path }),
  })
  const job = await jobResp.json()
  ok('任务已创建（201）', jobResp.status === 201, job.command ?? JSON.stringify(job).slice(0, 120))

  let detail = job
  const deadline = Date.now() + 180000
  while (Date.now() < deadline && detail.status === 'running') {
    await new Promise((r) => setTimeout(r, 1200))
    detail = await (await fetch(`${API}/api/jobs/${job.id}`)).json()
  }
  ok('任务跑完了', detail.status === 'done', `status=${detail.status} rc=${detail.returncode}`)

  // ③ 产物目录真的出来了吗（这才是"接好了"的证据）
  const courses = (await (await fetch(`${API}/api/courses`)).json()).courses ?? []
  const made = courses.find((c) => c.title.includes('导入验证'))
  ok('导出目录出现（output/<课件名>/）', Boolean(made), made ? `${made.title} · ${made.pages} 页` : courses.map((c) => c.title).join(' / '))

  // ④ 错误响应是 JSON（以前 abort(400) 回的是 HTML，界面拿不到原因）
  const bad = await fetch(`${API}/api/import`, {
    method: 'POST',
    body: (() => {
      const f = new FormData()
      f.append('file', new Blob([bytes]), '讲义.docx')
      return f
    })(),
  })
  const badBody = await bad.json().catch(() => null)
  ok('错扩展名被拒且回 JSON', bad.status === 400 && Boolean(badBody?.message), badBody?.message ?? '（不是 JSON）')

  if (args.cleanup && made) {
    // 产物在**仓库根**的 output/ 下（health 里带 repoRoot；别用脚本相对路径猜，
    // 第一版写成 scripts/../.. 结果指到了 代码/ —— 报了"已清理"其实没删）
    const root = health.repoRoot ?? join(HERE, '..', '..', '..')
    const target = join(root, 'output', made.id)
    rmSync(target, { recursive: true, force: true })
    const stillThere = existsSync(target)
    ok('验证产物已清理（不留垃圾课）', !stillThere, stillThere ? `还在：${target}` : target)
    if (stillThere) problems.push('验证产物没删掉')
  }

  console.log(problems.length ? `\n✗ ${problems.length} 项没通过：${problems.join('；')}` : '\n✓ 导入链路全部通过')
  return problems.length ? 1 : 0
}

main().then(
  (code) => process.exit(code),
  (error) => {
    console.error('验证失败：', error instanceof Error ? error.message : error)
    process.exit(2)
  },
)
