import { defineStore } from 'pinia'

export type ThemeMode = 'light' | 'dark' | 'system'
export type Density = 'comfortable' | 'compact'

const THEME_KEY = 'ta.theme'
const DENSITY_KEY = 'ta.density'
const LAYOUT_KEY = 'ta.layout'

const media = typeof window !== 'undefined' ? window.matchMedia('(prefers-color-scheme: dark)') : null

/**
 * 界面壳的状态：主题（三态）、密度、布局开关。
 * 设置本身只有一处：/settings 设置页（原来的「界面设置抽屉」已合并进设置页）。
 * 主题作用于 <html data-theme> + .dark（Element Plus 的暗色靠 .dark）。
 */
export const useUiStore = defineStore('ui', {
  state: () => ({
    theme: 'light' as ThemeMode,
    density: 'comfortable' as Density,
    /** 全局快速跳转面板（Ctrl+K / 标题栏搜索入口） */
    searchOpen: false,
    /** 布局开关：左侧导航 */
    showRail: true,
    /** 最近一次「需要接后端」的提示，页面上用来提示占位 */
    lastHint: '',
  }),

  getters: {
    /** 实际生效的主题（把 system 解析掉） */
    resolvedTheme(state): 'light' | 'dark' {
      if (state.theme === 'system') return media?.matches ? 'dark' : 'light'
      return state.theme
    },
  },

  actions: {
    init() {
      const savedTheme = localStorage.getItem(THEME_KEY) as ThemeMode | null
      const savedDensity = localStorage.getItem(DENSITY_KEY) as Density | null
      if (savedTheme) this.theme = savedTheme
      if (savedDensity) this.density = savedDensity
      // 便于联调与截图：?theme=dark&density=compact 可以强制一次性覆盖
      const params = new URLSearchParams(window.location.search)
      const forced = params.get('theme') as ThemeMode | null
      if (forced === 'light' || forced === 'dark' || forced === 'system') this.theme = forced
      const forcedDensity = params.get('density') as Density | null
      if (forcedDensity === 'comfortable' || forcedDensity === 'compact') this.density = forcedDensity
      const savedLayout = localStorage.getItem(LAYOUT_KEY)
      if (savedLayout) {
        try {
          const parsed = JSON.parse(savedLayout) as { showRail?: boolean }
          this.showRail = parsed.showRail ?? true
        } catch {
          /* 忽略坏掉的本地配置 */
        }
      }
      this.apply()
      media?.addEventListener('change', () => {
        if (this.theme === 'system') this.apply()
      })
    },

    setTheme(mode: ThemeMode) {
      this.theme = mode
      localStorage.setItem(THEME_KEY, mode)
      this.apply()
    },

    setDensity(density: Density) {
      this.density = density
      localStorage.setItem(DENSITY_KEY, density)
      document.documentElement.dataset.density = density
    },

    apply() {
      const root = document.documentElement
      const resolved = this.resolvedTheme
      const changed = root.dataset.theme && root.dataset.theme !== resolved
      if (changed) root.classList.add('theme-switching')
      root.dataset.theme = resolved
      root.classList.toggle('dark', resolved === 'dark')
      root.dataset.density = this.density
      if (changed) {
        void root.offsetHeight
        root.classList.remove('theme-switching')
      }
    },

    setShowRail(value: boolean) {
      this.showRail = value
      this.saveLayout()
    },

    setSearchOpen(value: boolean) {
      this.searchOpen = value
    },

    toggleSearch() {
      this.searchOpen = !this.searchOpen
    },

    saveLayout() {
      localStorage.setItem(LAYOUT_KEY, JSON.stringify({ showRail: this.showRail }))
    },

    hint(message: string) {
      this.lastHint = message
      window.setTimeout(() => {
        if (this.lastHint === message) this.lastHint = ''
      }, 2600)
    },
  },
})
