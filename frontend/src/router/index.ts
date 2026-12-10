import type { RouteRecordRaw } from 'vue-router'
import { createRouter, createWebHashHistory } from 'vue-router'

export interface NavMeta {
  /** 页面名（标题栏、搜索里显示） */
  title: string
  /** 侧边图标栏的图标名（见 components/AppIcon.vue） */
  icon: string
  /** 是否出现在侧边图标栏 */
  rail?: boolean
}

const routes: RouteRecordRaw[] = [
  { path: '/', redirect: { path: '/courses', query: { tab: 'overview' } } },
  {
    path: '/setup',
    name: 'setup',
    component: () => import('@/views/SetupView.vue'),
    meta: { title: '初始设置', icon: 'rocket' } satisfies NavMeta,
  },
  {
    path: '/courses',
    name: 'courses',
    component: () => import('@/views/CoursesView.vue'),
    meta: { title: '课程', icon: 'library', rail: true } satisfies NavMeta,
  },
  {
    path: '/ask',
    name: 'ask',
    component: () => import('@/views/AskView.vue'),
    meta: { title: '自由提问', icon: 'messages', rail: true } satisfies NavMeta,
  },
  // 习题、播放器并进了课程页（课程 → 习题 / 课件 两栏），答疑删掉了：老书签、老代码里的地址还能用
  { path: '/exercises', redirect: { path: '/courses', query: { tab: 'exercises' } } },
  { path: '/exams', redirect: { path: '/courses', query: { tab: 'exams' } } },
  { path: '/player', redirect: { path: '/courses', query: { tab: 'slides' } } },
  { path: '/qa', redirect: '/courses' },
  {
    // 讲义编辑器：**只有一种模式**，数据就是 output/<课>/ 里的真实产物。
    // 以前这里还有一条 /courses/live/... 的"真实模式"与一条示例模式，两条路由并存是过渡期的事：
    // 示例数据删掉之后，界面不需要再猜"你现在看的是真的还是假的"。
    path: '/courses/:courseId/slides/:pageNo?',
    name: 'slides',
    component: () => import('@/views/SlideEditorView.vue'),
    meta: { title: '编辑讲稿', icon: 'book' } satisfies NavMeta,
  },
  // 老书签 / 老代码里的 /courses/live/... 还能用
  { path: '/courses/live/:courseId/slides/:pageNo?', redirect: (to) => `/courses/${to.params.courseId}/slides/${to.params.pageNo ?? 1}` },
  // 「生成结果」页已合并进课程页：老书签、老代码里的 /library 还能用（?focus=generate 照样滚到生成卡）
  { path: '/library', redirect: (to) => ({ path: '/courses', query: to.query }) },
  {
    path: '/tasks',
    name: 'tasks',
    component: () => import('@/views/TaskCenterView.vue'),
    meta: { title: '任务', icon: 'list-checks', rail: true } satisfies NavMeta,
  },
  {
    path: '/settings',
    name: 'settings',
    component: () => import('@/views/SettingsView.vue'),
    meta: { title: '设置', icon: 'settings' } satisfies NavMeta,
  },
  {
    path: '/:pathMatch(.*)*',
    name: 'not-found',
    component: () => import('@/views/NotFoundView.vue'),
    meta: { title: '页面不存在', icon: 'info' } satisfies NavMeta,
  },
]

export const router = createRouter({
  // 桌面壳里用 hash 模式：Tauri 打包后不需要服务端重写规则
  history: createWebHashHistory(),
  routes,
})

export default router
