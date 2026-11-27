/**
 * 「走过初始设置了」记在这个页面的 localStorage 里，**带着版本号**。
 *
 * 以前只记一个 '1'。桌面壳的 WebView 数据卸载时不会清，所以装过旧版本的电脑上，
 * 新版本第一次打开时这个标记还在，初始设置页再也不会出现，哪怕服务商根本没配好。
 * 现在记的是版本号：换了版本就重新判断一次（`App.vue` 的 `maybeShowSetup`）。
 */
const KEY = 'ta.setupDone'

export function setupSeen(): boolean {
  try {
    return localStorage.getItem(KEY) === __APP_VERSION__
  } catch {
    return false
  }
}

export function markSetupSeen(): void {
  try {
    localStorage.setItem(KEY, __APP_VERSION__)
  } catch {
    /* 存不了：下次打开再判断一次，不影响使用 */
  }
}

export function clearSetupSeen(): void {
  try {
    localStorage.removeItem(KEY)
  } catch {
    /* 忽略存储受限 */
  }
}
