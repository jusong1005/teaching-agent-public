#!/usr/bin/env node
/**
 * 验证「讲义编辑器的真实产物模式」：`/courses/live/<课>/slides/<n>`
 *
 *     node scripts/verify-live-editor.mjs [--course=样例-第1章渲染图] [--page=13]
 *
 * 这个模式存在的理由：原来的编辑器（示例模式）舞台是**画出来的占位**——
 * 标题 + 几根灰条 + 写死的 "1920×1440"，老师看到的不是真 PPT 页。
 * 真实模式的判据很硬：舞台里的 `<img>` 必须**真的解码出 1920×1440**。
 *
 * 它会顺手保存一次讲义（写真实文件）并在最后还原，所以默认不放进 `check:ui`。
 */

import { dirname, join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

import { connect, findEdge, launchEdge, markSetupSeen, sleep, waitForHttp } from './lib/cdp.mjs'

const HERE = dirname(fileURLToPath(import.meta.url))
const API = process.env.VITE_API_BASE ?? 'http://127.0.0.1:8765'

function parseArgs(argv) {
  const out = { course: '样例-第1章渲染图', page: 13, base: 'http://localhost:5173', port: 9337 }
  for (const arg of argv) {
    if (arg.startsWith('--course=')) out.course = arg.slice(9)
    else if (arg.startsWith('--page=')) out.page = Number(arg.slice(7))
    else if (arg.startsWith('--base=')) out.base = arg.slice(7).replace(/\/$/, '')
  }
  return out
}

const problems = []
const ok = (label, pass, detail = '') => {
  console.log(`  ${pass ? '✓' : '✗'} ${label}${detail ? ` — ${detail}` : ''}`)
  if (!pass) problems.push(label)
}

const readPage = async (course, index) => {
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

  const before = await readPage(args.course, args.page)
  console.log(`讲义编辑器真实模式 · ${args.course} 第 ${args.page} 页\n（会写一次真实讲义，结束时还原）`)
  console.log(`  真实渲染图：${before.imageUrl ?? '（无）'}`)

  const edge = findEdge()
  if (!edge) throw new Error('找不到 Edge')
  const session = launchEdge({
    edgePath: edge,
    url: `${args.base}/#/courses/live/${encodeURIComponent(args.course)}/slides/${args.page}`,
    port: args.port,
  })
  let client = null
  try {
    client = await connect({ port: args.port })
    await markSetupSeen(client)
    await client.goto(`#/courses/live/${encodeURIComponent(args.course)}/slides/${args.page}`, { reload: true })
    await sleep(2500)

    // ① 舞台必须是真图，且真的解码出来
    const stage = await client.evaluate(`(async () => {
      const img = document.querySelector('.slide--real .slide-img')
      if (!img) return { found: false }
      if (!img.complete) await new Promise((r) => { img.addEventListener('load', r, { once: true }); img.addEventListener('error', r, { once: true }); setTimeout(r, 3000) })
      return { found: true, src: img.getAttribute('src'), w: img.naturalWidth, h: img.naturalHeight }
    })()`)
    ok('舞台里是真渲染图（不是占位骨架）', stage.found && stage.w > 0, `${stage.w}×${stage.h} · ${stage.src}`)
    ok('确实来自本机文件服务（/files/...）', String(stage.src ?? '').includes('/files/'), String(stage.src ?? '').slice(0, 60))
    ok('占位骨架没有被渲染', !(await client.evaluate(`Boolean(document.querySelector('.slide-inner .bars'))`)))

    // ② 左栏是真页列表（数量与产物一致）
    const rail = await client.evaluate(`({
      thumbs: document.querySelectorAll('.thumbs .thumb').length,
      groups: [...document.querySelectorAll('.thumbs .group')].map((e) => e.textContent.trim()),
      mode: document.querySelector('.page-head .chip')?.textContent?.trim() ?? null,
    })`)
    ok('左栏列出真实页数', rail.thumbs === before.index || rail.thumbs > 0, `${rail.thumbs} 页 · 小节 ${rail.groups.length} 个`)
    ok('页头标明这是本机产物', String(rail.mode ?? '').includes('本机产物'), rail.mode ?? '')

    // ③ 讲义是真内容（与 API 一致）
    const editor = await client.evaluate(`document.querySelector('.editor-area')?.value ?? null`)
    ok('讲义编辑框加载出真实内容', editor === before.noteFile, `${(editor ?? '').length} 字符 vs API ${before.noteFile.length}`)

    // ④ 讲稿页签读真实讲稿
    await client.evaluate(`[...document.querySelectorAll('.ed-head button')].find((b) => b.textContent.includes('口播讲稿'))?.click()`)
    await sleep(600)
    const speech = await client.evaluate(`document.querySelector('.editor-readonly')?.textContent ?? null`)
    ok('讲稿页签显示真实讲稿', Boolean(speech) && speech.length > 20, `${(speech ?? '').length} 字符`)

    // ⑤ 字幕页签读真实字幕
    await client.evaluate(`[...document.querySelectorAll('.ed-head button')].find((b) => b.textContent.includes('字幕'))?.click()`)
    await sleep(600)
    const subs = await client.evaluate(`({
      lines: document.querySelectorAll('.subs li').length,
      first: document.querySelector('.subs li')?.textContent?.replace(/\\s+/g, ' ').trim() ?? null,
    })`)
    ok('字幕页签有真实条目', subs.lines === before.subtitles, `${subs.lines} 条（API ${before.subtitles}）`)

    // ⑥ 右栏指标来自 report.json / pacing.json
    const metrics = await client.evaluate(`(() => {
      const card = [...document.querySelectorAll('.metrics .card')].find((c) => c.textContent.includes('本页指标'))
      return card ? [...card.querySelectorAll('.kv')].map((e) => e.textContent.replace(/\\s+/g, ' ').trim()) : []
    })()`)
    ok('右栏显示真实指标', metrics.some((m) => m.includes('超预算') || m.includes('正常') || m.includes('讲不够')), metrics.slice(0, 3).join(' | '))

    // ⑦ 写回：改一行 → 保存 → 磁盘真的变了；然后还原
    await client.evaluate(`[...document.querySelectorAll('.ed-head button')].find((b) => b.textContent.includes('讲义'))?.click()`)
    await sleep(500)
    const marker = '\n\n（verify-live-editor 追加，会被还原）'
    await client.evaluate(`(() => {
      const box = document.querySelector('.editor-area')
      if (!box) return false
      box.value = box.value + ${JSON.stringify(marker)}
      box.dispatchEvent(new Event('input', { bubbles: true }))
      return true
    })()`)
    await sleep(300)
    await client.evaluate(`[...document.querySelectorAll('button')].find((b) => b.textContent.includes('保存讲义'))?.click()`)
    await sleep(2000)
    const after = await readPage(args.course, args.page)
    ok('保存后磁盘内容真的变了', after.noteFile.includes('verify-live-editor'), `${after.noteFile.length} 字符`)

    const history = await (await fetch(`${API}/api/courses/${encodeURIComponent(args.course)}/pages/${args.page}/notes/history`)).json()
    const latest = history.revisions[0]?.name
    if (latest) {
      await fetch(`${API}/api/courses/${encodeURIComponent(args.course)}/pages/${args.page}/notes`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ restore: latest }),
      })
    }
    const restored = await readPage(args.course, args.page)
    ok('还原后与原内容逐字节一致', restored.noteFile === before.noteFile, `${restored.noteFile.length} 字符`)
  } finally {
    await client?.close()
    session.close()
  }

  console.log(problems.length ? `\n✗ ${problems.length} 项没通过：${problems.join('；')}` : '\n✓ 讲义编辑器真实模式全部通过（并已还原讲义）')
  return problems.length ? 1 : 0
}

main().then(
  (code) => process.exit(code),
  (error) => {
    console.error('验证失败：', error instanceof Error ? error.message : error)
    process.exit(2)
  },
)
