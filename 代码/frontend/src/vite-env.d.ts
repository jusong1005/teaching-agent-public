/// <reference types="vite/client" />

declare module '*.vue' {
  import type { DefineComponent } from 'vue'
  const component: DefineComponent<Record<string, unknown>, Record<string, unknown>, unknown>
  export default component
}

/** 界面版本号（vite.config.ts 从 package.json 读出来注入） */
declare const __APP_VERSION__: string
