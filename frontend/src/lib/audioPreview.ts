/**
 * 轻量试听播放器：兼容 macOS WKWebView（Tauri）、Safari、WebView2 与现代浏览器。
 *
 * 为什么不直接 `await fetch()` 后 `new Audio(blobUrl).play()`：
 * 1. macOS Safari / WKWebView 在 `await` 之后会丢失用户点击手势，导致 `audio.play()` 被拒（NotAllowedError）；
 * 2. Tauri macOS 自定义协议下，AVFoundation 播放 `blob:` URL 偶尔会出现静音或解码失败。
 *
 * 这里优先使用 Web Audio API：点击当下同步创建并 `resume()` AudioContext 锁定手势权限，
 * 合成完成后直接 `decodeAudioData(arrayBuffer)` 播放，绕开 `blob:` 媒体管线并在首次点击即可出声；
 * 若解码或环境不支持 Web Audio，再自动回退到挂载在 DOM 中的 `<audio>` 元素，并保留「二次点击播放」兜底。
 */

export interface AudioPreviewCallbacks {
  onPlaying?: () => void
  onEnded?: () => void
  onNeedsGesture?: () => void
  onError?: (message: string) => void
}

export interface AudioPreviewPlayer {
  /** 在点击事件同步阶段调用（早于任何 await），提前解锁 macOS / Safari 音频手势 */
  prime: () => void
  /** 加载并播放音频 Blob；若受自动播放限制会触发 onNeedsGesture 而不是直接失败 */
  playBlob: (blob: Blob, callbacks: AudioPreviewCallbacks, fallbackAudioEl?: HTMLAudioElement | null) => Promise<void>
  /** 当触发 onNeedsGesture 进入待播放态后，在用户下一次点击时同步播放已准备好的音频 */
  playPrepared: (callbacks: AudioPreviewCallbacks) => Promise<void>
  /** 停止当前播放并释放全部缓冲与 ObjectURL */
  stop: () => void
}

type AudioContextCtor = typeof AudioContext

function getAudioContextCtor(): AudioContextCtor | null {
  if (typeof window === 'undefined') return null
  const win = window as unknown as { AudioContext?: AudioContextCtor; webkitAudioContext?: AudioContextCtor }
  return win.AudioContext ?? win.webkitAudioContext ?? null
}

let sharedContext: AudioContext | null = null

function ensureSharedContext(): AudioContext | null {
  const Ctor = getAudioContextCtor()
  if (!Ctor) return null
  if (!sharedContext || sharedContext.state === 'closed') {
    sharedContext = new Ctor()
  }
  return sharedContext
}

export function isAutoplayBlocked(error: unknown): boolean {
  if (error instanceof DOMException) {
    return error.name === 'NotAllowedError' || error.name === 'AbortError'
  }
  return error instanceof Error && /not allowed|user gesture|autoplay|gesture/i.test(error.message)
}

function mediaErrorDetail(el: HTMLAudioElement): string {
  const code = el.error?.code
  if (code === MediaError.MEDIA_ERR_DECODE) return '音频解码失败，请检查语音服务返回格式'
  if (code === MediaError.MEDIA_ERR_SRC_NOT_SUPPORTED) return '当前系统不支持该音频格式'
  if (code === MediaError.MEDIA_ERR_NETWORK) return '音频加载中断，请重试'
  return '试听音频播放失败'
}

export function createAudioPreviewPlayer(): AudioPreviewPlayer {
  let token = 0
  let activeSource: AudioBufferSourceNode | null = null
  let preparedBuffer: AudioBuffer | null = null
  let htmlAudio: HTMLAudioElement | null = null
  let objectUrl = ''

  function stopSourceOnly() {
    if (activeSource) {
      activeSource.onended = null
      try {
        activeSource.stop()
      } catch {
        /* 已经停止或尚未启动 */
      }
      try {
        activeSource.disconnect()
      } catch {
        /* ignore */
      }
      activeSource = null
    }
  }

  function stopHtmlAudioOnly() {
    if (htmlAudio) {
      htmlAudio.onended = null
      htmlAudio.onerror = null
      htmlAudio.pause()
      htmlAudio.removeAttribute('src')
      htmlAudio.load()
      htmlAudio = null
    }
    if (objectUrl) {
      URL.revokeObjectURL(objectUrl)
      objectUrl = ''
    }
  }

  function stop() {
    token += 1
    stopSourceOnly()
    preparedBuffer = null
    stopHtmlAudioOnly()
  }

  function prime() {
    const ctx = ensureSharedContext()
    if (!ctx) return
    if (ctx.state === 'suspended') {
      void ctx.resume().catch(() => {
        /* 部分浏览器在无手势时会拒绝，实际播放阶段再兜底 */
      })
    }
  }

  async function startBuffer(buffer: AudioBuffer, myToken: number, callbacks: AudioPreviewCallbacks): Promise<boolean> {
    const ctx = ensureSharedContext()
    if (!ctx || myToken !== token) return false
    if (ctx.state === 'suspended') {
      try {
        await ctx.resume()
      } catch {
        /* 下面按 state 判断是否需要用户再次点击 */
      }
    }
    if (myToken !== token) return false
    if (ctx.state !== 'running') {
      preparedBuffer = buffer
      callbacks.onNeedsGesture?.()
      return false
    }
    stopSourceOnly()
    const source = ctx.createBufferSource()
    source.buffer = buffer
    source.connect(ctx.destination)
    activeSource = source
    source.onended = () => {
      if (myToken !== token) return
      activeSource = null
      preparedBuffer = null
      callbacks.onEnded?.()
    }
    source.start(0)
    callbacks.onPlaying?.()
    return true
  }

  async function playViaHtmlAudio(
    blob: Blob,
    myToken: number,
    callbacks: AudioPreviewCallbacks,
    fallbackAudioEl?: HTMLAudioElement | null,
  ) {
    stopHtmlAudioOnly()
    objectUrl = URL.createObjectURL(blob)
    const el = fallbackAudioEl ?? new Audio()
    el.preload = 'auto'
    el.src = objectUrl
    el.load()
    htmlAudio = el
    el.onended = () => {
      if (myToken !== token) return
      stopHtmlAudioOnly()
      callbacks.onEnded?.()
    }
    el.onerror = () => {
      if (myToken !== token) return
      const detail = mediaErrorDetail(el)
      stopHtmlAudioOnly()
      callbacks.onError?.(detail)
    }
    try {
      await el.play()
      if (myToken === token) callbacks.onPlaying?.()
    } catch (error) {
      if (myToken !== token) return
      if (isAutoplayBlocked(error)) {
        callbacks.onNeedsGesture?.()
      } else {
        stopHtmlAudioOnly()
        const msg = error instanceof Error ? error.message : String(error)
        callbacks.onError?.(msg || '试听音频播放失败')
      }
    }
  }

  async function playBlob(
    blob: Blob,
    callbacks: AudioPreviewCallbacks,
    fallbackAudioEl?: HTMLAudioElement | null,
  ) {
    stop()
    const myToken = token
    if (!blob.size) {
      callbacks.onError?.('试听服务返回了空音频')
      return
    }

    const ctx = ensureSharedContext()
    if (ctx) {
      try {
        const raw = await blob.arrayBuffer()
        if (myToken !== token) return
        const decoded = await ctx.decodeAudioData(raw.slice(0))
        if (myToken !== token) return
        await startBuffer(decoded, myToken, callbacks)
        return
      } catch {
        // Web Audio 解码失败（或极少数环境不支持该编码）：无缝回退到 <audio> 元素播放
        if (myToken !== token) return
      }
    }

    await playViaHtmlAudio(blob, myToken, callbacks, fallbackAudioEl)
  }

  async function playPrepared(callbacks: AudioPreviewCallbacks) {
    const myToken = token
    if (preparedBuffer) {
      const started = await startBuffer(preparedBuffer, myToken, callbacks)
      if (!started && myToken === token) {
        callbacks.onNeedsGesture?.()
      }
      return
    }
    if (htmlAudio) {
      try {
        await htmlAudio.play()
        if (myToken === token) callbacks.onPlaying?.()
      } catch (error) {
        if (myToken !== token) return
        if (isAutoplayBlocked(error)) {
          callbacks.onNeedsGesture?.()
        } else {
          stopHtmlAudioOnly()
          const msg = error instanceof Error ? error.message : String(error)
          callbacks.onError?.(msg || '试听音频播放失败')
        }
      }
    }
  }

  return { prime, playBlob, playPrepared, stop }
}
