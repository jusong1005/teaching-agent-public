/**
 * 舞台区滚轮翻页器：
 * 触控板一次滑动会连发几十个小事件，攒够一格（默认 50px）才翻，翻完歇 300ms；
 * 停手超过 300ms 攒的量清零；Ctrl/捏合缩放交给浏览器。
 */
export interface WheelPagerOptions {
  onPrev: () => void | Promise<void>
  onNext: () => void | Promise<void>
  canTurn?: () => boolean
  thresholdPx?: number
  cooldownMs?: number
}

export function createWheelPager(options: WheelPagerOptions) {
  const threshold = options.thresholdPx ?? 50
  const cooldown = options.cooldownMs ?? 300
  let sum = 0
  let last = 0
  let restUntil = 0
  let busy = false

  return async (event: WheelEvent) => {
    if (event.ctrlKey) return
    if (options.canTurn && !options.canTurn()) return
    const delta = Math.abs(event.deltaY) >= Math.abs(event.deltaX) ? event.deltaY : event.deltaX
    if (!delta) return
    event.preventDefault()

    const now = Date.now()
    if (now - last > cooldown) sum = 0
    last = now
    if (busy || now < restUntil) return

    sum += event.deltaMode === 1 ? delta * 40 : delta
    if (Math.abs(sum) < threshold) return

    const forward = sum > 0
    sum = 0
    restUntil = now + cooldown
    busy = true
    try {
      if (forward) await options.onNext()
      else await options.onPrev()
    } finally {
      busy = false
      restUntil = Math.max(restUntil, Date.now() + cooldown)
    }
  }
}

/** 内部文本卡片可滚时优先滚内容，不触发外层舞台滚轮翻页 */
export function stopScrollableCardWheel(event: WheelEvent) {
  const el = event.currentTarget as HTMLElement | null
  if (el && el.scrollHeight > el.clientHeight + 2) {
    event.stopPropagation()
  }
}
