import { createPinia } from 'pinia'
import { createApp } from 'vue'

import ElementPlus from 'element-plus'
import zhCn from 'element-plus/es/locale/lang/zh-cn'

import 'element-plus/dist/index.css'
import 'element-plus/theme-chalk/dark/css-vars.css'

import App from './App.vue'
import { installNavHistory } from './lib/navHistory'
import { router } from './router'
import { useLiveStore } from './stores/live'
import './styles/tokens.css'
import './styles/element.css'
import './styles/base.css'

const app = createApp(App)
const pinia = createPinia()

app.use(pinia)
app.use(router)
app.use(ElementPlus, { locale: zhCn })

const live = useLiveStore(pinia)
installNavHistory(router, {
  getContext: () => ({
    groupId: live.currentGroup?.id || undefined,
    courseId: live.currentId || undefined,
  }),
  restoreContext: async (ctx, fullPath) => {
    if (!fullPath.startsWith('/courses') || fullPath.includes('/slides/')) return
    if (ctx.groupId && live.currentGroup?.id !== ctx.groupId) {
      await live.selectGroup(ctx.groupId)
    }
    if (ctx.courseId && live.currentId !== ctx.courseId) {
      await live.selectCourse(ctx.courseId)
    }
  },
})

app.mount('#app')
