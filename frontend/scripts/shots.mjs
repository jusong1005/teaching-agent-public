#!/usr/bin/env node
/**
 * 重新生成 README 用的页面截图：`pnpm run shots`
 *
 * 为什么要有它：README 里二十多张图以前是手工跑的（还出过"抓到的是向导页"这种翻车）。
 * 现在和回归检查共用同一套 CDP 客户端，一条命令全刷新。
 *
 * 选项：
 *   --only=courses,slides   只刷指定页面
 */

import { dirname, join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

import { connect, findEdge, launchEdge, markSetupSeen, sleep, waitForHttp } from './lib/cdp.mjs'

const HERE = dirname(fileURLToPath(import.meta.url))
const FRONTEND = resolve(HERE, '..')
const SHOTS = join(FRONTEND, 'screenshots')

/** 讲义编辑器的地址要现取：示例数据删掉后没有 `#/courses/ch1/...` 这种路由了 */
async function editorHashes() {
  const api = process.env.VITE_API_BASE ?? 'http://127.0.0.1:8765'
  try {
    const courses = (await (await fetch(`${api}/api/courses`)).json()).courses ?? []
    const withAudio = [...courses].sort((a, b) => Number(b.artifacts.audio > 0) - Number(a.artifacts.audio > 0))[0]
    const first = courses[0]
    if (!first) return {}
    return {
      one: `#/courses/${encodeURIComponent(first.id)}/slides/3`,
      other: withAudio && withAudio.id !== first.id ? `#/courses/${encodeURIComponent(withAudio.id)}/slides/9` : null,
    }
  } catch {
    return {}
  }
}

function buildPages(hashes) {
  return [
    ['courses', '#/courses', false, ['courses', 'courses-dark']],
    // 编辑器只有一种模式：地址跟着本机真实的课走（以前写死 #/courses/ch1/slides/3 是示例路由）
    ['slides', hashes.one ?? '#/courses', false, ['slides', 'slides-dark']],
    ['tasks', '#/tasks', false, ['tasks', 'tasks-dark']],
    ['slides-pane', '#/courses?tab=slides', false, ['slides-pane']],
    ['exercises', '#/courses?tab=exercises', false, ['exercises']],
    ['overview', '#/courses?tab=overview', false, ['overview']],
    ['settings', '#/settings', false, ['settings', 'settings-dark']],
    ['setup', '#/setup', true, ['setup']],
  ]
}

function parseArgs(argv) {
  const out = { only: null, base: 'http://localhost:5173', port: 9334 }
  for (const arg of argv) {
    if (arg.startsWith('--only=')) out.only = arg.slice(7).split(',').map((s) => s.trim())
    else if (arg.startsWith('--base=')) out.base = arg.slice(7).replace(/\/$/, '')
  }
  return out
}

async function main() {
  const args = parseArgs(process.argv.slice(2))
  const edge = findEdge()
  if (!edge) {
    console.error('✗ 找不到 Edge')
    return 2
  }
  await waitForHttp(args.base, { timeoutMs: 8000 }).catch(() => {
    throw new Error(`前端没起：${args.base}（先在另一个终端 pnpm dev）`)
  })

  const session = launchEdge({ edgePath: edge, url: `${args.base}/#/courses`, port: args.port })
  let client = null
  const written = []
  try {
    client = await connect({ port: args.port })
    await markSetupSeen(client)

    for (const [name, hash, reload, shots] of buildPages(await editorHashes())) {
      if (args.only && !args.only.includes(name)) continue
      for (const shot of shots) {
        const dark = shot.endsWith('-dark')
        await client.evaluate(`localStorage.setItem('ta.theme', ${JSON.stringify(dark ? 'dark' : 'light')})`)
        await client.goto(hash, { reload: true })
        const path = join(SHOTS, `${shot}.png`)
        await client.shot(path)
        written.push(shot)
        console.log(`  ${shot}.png`)
      }
    }

    // 课程行的右键菜单：菜单展开态没法用"直接跳路由"拍，得真右键一下
    if (!args.only || args.only.includes('courses')) {
      await client.evaluate(`localStorage.setItem('ta.theme', 'light')`)
      await client.goto('#/courses', { reload: true })
      await sleep(1600)
      const opened = await client.evaluate(`(() => {
        const row = document.querySelector('.course-row')
        if (!row) return false
        const r = row.getBoundingClientRect()
        row.dispatchEvent(new MouseEvent('contextmenu', { bubbles: true, cancelable: true, button: 2, clientX: r.left + 120, clientY: r.top + 26 }))
        return true
      })()`)
      if (opened) {
        await sleep(400)
        await client.shot(join(SHOTS, 'courses-menu.png'))
        written.push('courses-menu')
        console.log('  courses-menu.png')
      }
    }

    // 设置里要点一下才出来的三张：快捷键、语音合成、添加服务商对话框。
    // 对话框只打开不点确定，不会往状态库里写服务商
    if (!args.only || args.only.includes('settings')) {
      await client.evaluate(`localStorage.setItem('ta.theme', 'light')`)
      const clicks = [
        ['settings-keys', '.rail-item', '快捷键'],
        ['provider-roles', '.list-item', '语音合成'],
        ['provider-add', 'button', '添加其他服务商'],
      ]
      for (const [shot, selector, text] of clicks) {
        await client.goto('#/settings', { reload: true })
        const clicked = await client.evaluate(`(() => {
          const el = [...document.querySelectorAll(${JSON.stringify(selector)})].find((e) => e.textContent.includes(${JSON.stringify(text)}))
          if (!el) return false
          el.click()
          return true
        })()`)
        if (!clicked) {
          console.log(`  （跳过 ${shot}.png：没找到「${text}」）`)
          continue
        }
        await sleep(600)
        await client.shot(join(SHOTS, `${shot}.png`))
        written.push(shot)
        console.log(`  ${shot}.png`)
      }
    }

    await client.evaluate(`localStorage.setItem('ta.theme', 'light')`)
  } finally {
    await client?.close()
    session.close()
  }

  console.log(`\n✓ 刷新了 ${written.length} 张：${written.join(', ')}`)
  return 0
}

main().then(
  (code) => process.exit(code),
  (error) => {
    console.error('截图失败：', error instanceof Error ? error.message : error)
    process.exit(2)
  },
)
