/**
 * 无头浏览器 + CDP 的共享工具。
 *
 * 为什么要抽出来：之前每验证一件事就手写一个脚本，`evaluate`/`shot`/起 Edge 这段
 * 复制了二十多遍，改一次端口要改二十个文件。这里只留一份。
 *
 * 约束（踩过的坑）：
 *   - spawn 子进程必须 `stdio: 'ignore'`：受限环境下管道（named pipe）会 EPERM；
 *   - Edge 必须用**临时 profile**，否则并发跑会和已有窗口抢用户数据目录；
 *   - DevTools 端口只在启动后一小段时间内可用，所以要轮询 `/json/version`。
 */

import { spawn } from 'node:child_process'
import { existsSync, mkdtempSync, rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'

export const sleep = (ms) => new Promise((r) => setTimeout(r, ms))

export const EDGE_CANDIDATES = [
  'C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe',
  'C:\\Program Files\\Microsoft\\Edge\\Application\\msedge.exe',
  '/usr/bin/microsoft-edge',
  '/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge',
]

export function findEdge() {
  for (const path of EDGE_CANDIDATES) {
    if (existsSync(path)) return path
  }
  return null
}

/** 轮询一个 HTTP 地址直到有响应（用于等 Vite 与等 DevTools 端口） */
export async function waitForHttp(url, { timeoutMs = 20000, intervalMs = 400 } = {}) {
  const deadline = Date.now() + timeoutMs
  let lastError = ''
  while (Date.now() < deadline) {
    try {
      const response = await fetch(url)
      if (response.ok || response.status < 500) return true
      lastError = `HTTP ${response.status}`
    } catch (error) {
      lastError = error instanceof Error ? error.message : String(error)
    }
    await sleep(intervalMs)
  }
  throw new Error(`等不到 ${url}（最后错误：${lastError}）`)
}

/** 起一个无头 Edge，返回 { proc, profileDir, close() } */
export function launchEdge({ edgePath, url, port, keepProfile = false }) {
  const profileDir = mkdtempSync(join(tmpdir(), 'lectio-ui-check-'))
  const proc = spawn(
    edgePath,
    [
      '--headless=new',
      '--disable-gpu',
      '--hide-scrollbars',
      '--no-first-run',
      '--no-default-browser-check',
      '--disable-extensions',
      `--remote-debugging-port=${port}`,
      `--user-data-dir=${profileDir}`,
      '--window-size=1600,1000',
      url,
    ],
    // 受限环境下 pipe 会 EPERM；我们不需要 Edge 的输出
    { stdio: 'ignore' },
  )
  return {
    proc,
    profileDir,
    close() {
      try {
        proc.kill()
      } catch {
        /* 已经退出了 */
      }
      if (!keepProfile) {
        try {
          rmSync(profileDir, { recursive: true, force: true })
        } catch {
          /* Windows 上偶尔文件还被占着，忽略即可 */
        }
      }
    },
  }
}

/** 连上 CDP，返回一个小客户端 */
export async function connect({ port, timeoutMs = 20000 }) {
  await waitForHttp(`http://127.0.0.1:${port}/json/version`, { timeoutMs })
  const list = await (await fetch(`http://127.0.0.1:${port}/json/list`)).json()
  const page = list.find((t) => t.type === 'page' && t.url.startsWith('http'))
  if (!page) throw new Error('DevTools 里没有可用的页面')

  const ws = new WebSocket(page.webSocketDebuggerUrl)
  let nextId = 1
  const pending = new Map()
  ws.addEventListener('message', (event) => {
    const message = JSON.parse(event.data)
    if (message.id && pending.has(message.id)) {
      const { resolve, reject } = pending.get(message.id)
      pending.delete(message.id)
      message.error ? reject(new Error(JSON.stringify(message.error))) : resolve(message.result)
    }
  })
  await new Promise((resolve, reject) => {
    ws.addEventListener('open', resolve, { once: true })
    ws.addEventListener('error', () => reject(new Error('连不上 DevTools WebSocket')), { once: true })
  })

  const send = (method, params = {}) => {
    const id = nextId++
    return new Promise((resolve, reject) => {
      pending.set(id, { resolve, reject })
      ws.send(JSON.stringify({ id, method, params }))
    })
  }

  await send('Runtime.enable')
  await send('Page.enable')

  const client = {
    async evaluate(expression, { awaitPromise = true } = {}) {
      const result = await send('Runtime.evaluate', {
        expression,
        awaitPromise,
        returnByValue: true,
      })
      if (result.exceptionDetails) {
        const text = result.exceptionDetails.exception?.description ?? JSON.stringify(result.exceptionDetails)
        throw new Error(`页面里执行出错：${String(text).slice(0, 300)}`)
      }
      return result.result.value
    },

    /** 跳路由并按需要刷新（hash 路由，刷新才能让 onMounted 重新跑） */
    async goto(hash, { reload = false, waitMs = 1200 } = {}) {
      await client.evaluate(`location.hash = ${JSON.stringify(hash)}`)
      if (reload) {
        await client.evaluate('location.reload()')
        await sleep(3200)
      } else {
        await sleep(waitMs)
      }
    },

    /** 按可见文字点按钮（含 title 兜底，图标按钮靠 title 找） */
    async clickText(selector, text) {
      return client.evaluate(`(() => {
        const nodes = [...document.querySelectorAll(${JSON.stringify(selector)})]
        const hit = nodes.find((el) => (el.textContent || '').includes(${JSON.stringify(text)}) || (el.title || '').includes(${JSON.stringify(text)}))
        if (!hit) return false
        hit.click()
        return true
      })()`)
    },

    /** 真改视口（Emulation），不要用 CSS 假装变窄——那测不出真实布局 */
    async setViewport(width, height) {
      await send('Emulation.setDeviceMetricsOverride', {
        width,
        height,
        deviceScaleFactor: 1,
        mobile: false,
      })
    },

    async clearViewport() {
      await send('Emulation.clearDeviceMetricsOverride')
    },

    async shot(path) {
      const { writeFile } = await import('node:fs/promises')
      const result = await send('Page.captureScreenshot', { format: 'png' })
      await writeFile(path, Buffer.from(result.data, 'base64'))
    },

    async close() {
      try {
        ws.close()
      } catch {
        /* 忽略 */
      }
    },
  }
  return client
}

/** 让应用跳过首次启动向导（否则一打开就被带到 /setup） */
export async function markSetupSeen(client) {
  await client.evaluate(`localStorage.setItem('ta.setupDone', '1')`)
}
