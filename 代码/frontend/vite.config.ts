import { readFileSync } from 'node:fs'
import { fileURLToPath, URL } from 'node:url'

import vue from '@vitejs/plugin-vue'
import { defineConfig } from 'vite'

/** 界面的版本号就是 package.json 里那个（「走过初始设置」按版本记，见 src/lib/setup.ts） */
const pkg = JSON.parse(readFileSync(new URL('./package.json', import.meta.url), 'utf-8')) as { version: string }

export default defineConfig({
  plugins: [vue()],
  define: {
    __APP_VERSION__: JSON.stringify(pkg.version),
  },
  resolve: {
    alias: {
      '@': fileURLToPath(new URL('./src', import.meta.url)),
    },
  },
  // 桌面端：Tauri 壳会加载这个地址；固定端口，避免壳里白屏
  server: {
    port: 5173,
    strictPort: true,
  },
  build: {
    // 本地桌面应用，不必考虑首屏体积，稳定优先
    target: 'chrome120',
    sourcemap: false,
    chunkSizeWarningLimit: 1200,
  },
})
