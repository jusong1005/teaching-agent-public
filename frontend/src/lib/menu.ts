/**
 * 右键菜单的数据形状。
 *
 * 菜单是**纯数据**：页面只描述"有哪些动作、哪些不可用、为什么不可用"，
 * 位置、翻转、键盘、关闭时机都由 `components/ContextMenu.vue` 统一管，
 * 免得每加一个右键菜单就重写一遍贴边判断。
 */
export interface MenuEntry {
  /** 动作标识，`@select` 里拿到的就是它；分隔线不需要 */
  key?: string
  label?: string
  icon?: string
  /** 右侧灰色小字：快捷键（F2）、页数、或"为什么不可用" */
  hint?: string
  disabled?: boolean
  /** 危险动作（删除）：文字与图标用 danger 色 */
  danger?: boolean
  /** 渲染成一条发丝线，不读其它字段 */
  divider?: boolean
}

/**
 * 菜单关闭的原因。
 * 只有 `escape`（键盘取消）和 `select`（真的选了某一项）才该把焦点还给触发它的列表；
 * 点页面空白/滚动关掉时**不要**抢焦点，否则老师点到哪儿焦点都跳回侧栏。
 */
export type MenuCloseReason = 'select' | 'escape' | 'outside'

/** 分隔线——写成函数是为了让菜单数组读起来还是一列动作 */
export function divider(): MenuEntry {
  return { divider: true }
}
