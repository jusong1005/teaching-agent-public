import { defineStore } from 'pinia'
import { ElMessage } from 'element-plus'

import {
  ApiError,
  api,
  type AssistantDraftQuestion,
  type AssistantMessage,
  type AssistantMode,
  type AssistantScriptDraft,
  type AssistantSession,
  type AssistantSource,
  type ExerciseStylePreset,
  type MentionCatalog,
  type MentionItem,
  type PromptTemplate,
  type RewriteTarget,
} from '@/api/client'
import { useLiveStore } from '@/stores/live'

export type { AssistantMode }
export type AssistantDockMode = 'auto' | 'overlay' | 'docked'

const WIDTH_KEY = 'ta.assistantWidth'
const MODEL_KEY = 'ta.assistantModel'
const DOCK_KEY = 'ta.assistantDockMode'
const THINKING_KEY = 'ta.assistantDeepThinking'

function loadDeepThinking(): boolean {
  try {
    return localStorage.getItem(THINKING_KEY) === '1'
  } catch {
    return false
  }
}
const MIN_WIDTH = 300
const DEFAULT_WIDTH = 380
/** 全局抽屉取消固定宽度上限，仅留主区域基本安全余量 */
const OVERLAY_BREAKPOINT = 1024

function loadDockMode(): AssistantDockMode {
  try {
    const v = localStorage.getItem(DOCK_KEY)
    if (v === 'auto' || v === 'overlay' || v === 'docked') return v
  } catch {
    /* ignore */
  }
  return 'auto'
}

export function effectiveAssistantWidth(
  width: number,
  viewportWidth = typeof window !== 'undefined' ? window.innerWidth : 1440,
): number {
  const cap = Math.max(MIN_WIDTH, viewportWidth - 260)
  return Math.max(MIN_WIDTH, Math.min(Math.round(width), cap))
}

function loadModelOverride(): { providerId: string; model: string } {
  try {
    const raw = localStorage.getItem(MODEL_KEY)
    if (raw) {
      const parsed = JSON.parse(raw) as { providerId?: string; model?: string }
      return {
        providerId: String(parsed?.providerId ?? '').trim(),
        model: String(parsed?.model ?? '').trim(),
      }
    }
  } catch {
    /* ignore */
  }
  return { providerId: '', model: '' }
}

function loadWidth(): number {
  try {
    const v = Number(localStorage.getItem(WIDTH_KEY))
    if (Number.isFinite(v) && v >= MIN_WIDTH) return Math.round(v)
  } catch {
    /* ignore */
  }
  return DEFAULT_WIDTH
}

export function makeChapterSessionScope(chapterId: string, sessionId?: string): string {
  const cid = (chapterId || '').trim() || '__global'
  const sid = (sessionId || '').trim() || `s${Date.now().toString(36)}${Math.random().toString(36).slice(2, 6)}`
  return `ch:${cid}::${sid}`
}

function errMsg(error: unknown): string {
  if (error instanceof ApiError) return error.status ? error.message : '本机服务未连接'
  return error instanceof Error ? error.message : String(error)
}

let abortCtrl: AbortController | null = null

export const useAssistantStore = defineStore('assistant', {
  state: () => ({
    open: false,
    mode: 'ask' as AssistantMode,
    width: loadWidth(),
    /** 停靠策略：auto（< 1600px 浮层覆盖不挤压 PPT，≥ 1600px 并排停靠）/ overlay / docked */
    dockMode: loadDockMode(),
    viewportWidth: typeof window !== 'undefined' ? window.innerWidth : 1440,
    /** 当前是否有页面把 AI 助手内嵌进自己的左侧单抽屉（课件页 / 编辑讲义页） */
    embeddedHosts: 0,
    /** 输入框顶部已选的 `@` 胶囊 */
    draftMentions: [] as MentionItem[],
    /** 输入框文本 */
    draftText: '',
    /** 按「模式 + 章节」隔离输入草稿与 `@` 胶囊，避免改写讲稿与自由提问串台 */
    activeDraftKey: '',
    draftBuckets: {} as Record<string, { text: string; mentions: MentionItem[] }>,
    /** 出题草稿模式下可选的风格覆盖（空串表示跟随全局默认） */
    exercisePresetOverride: '' as ExerciseStylePreset | '',
    /** 改写模式的目标对象：口播讲稿 / 课件讲义 */
    rewriteTarget: 'script' as RewriteTarget,
    /** 助手内临时切换的服务商与模型（空串表示使用默认文本模型） */
    selectedProviderId: loadModelOverride().providerId,
    selectedModel: loadModelOverride().model,
    /** AI 助手独立深度思考开关（不影响讲稿生成等主流水线） */
    deepThinking: loadDeepThinking(),
    /** 个人提示词模板库（自定义 + 系统内置） */
    templates: [] as PromptTemplate[],
    templatesLoaded: false,
    templatesLoading: false,
    /** 当前课程可 `@` 索引 */
    catalog: null as MentionCatalog | null,
    catalogKey: '',
    catalogLoading: false,
    /** 当前章节/会话作用域历史消息 */
    historyScope: '',
    messages: [] as AssistantMessage[],
    historyLoading: false,
    /** AI 历史会话目录（按当前 PPT 与模式隔离） */
    sessions: [] as AssistantSession[],
    sessionsLoading: false,
    sessionsKey: '',
    /** 上一次加载 catalog 对应的章节，用于切章清理残留跨章引用 */
    lastCatalogChapterId: '',
    /** 流式问答状态 */
    streaming: false,
    streamingReasoning: '',
    streamingText: '',
    streamingSources: [] as AssistantSource[],
    /** 生成结构化草稿题状态 */
    generatingExercises: false,
    /** 生成讲稿/讲义改写草稿状态 */
    rewriting: false,
    /** 正在入库的草稿题 key */
    importingKey: '',
    /** 正在应用落盘的改写项 key */
    applyingKey: '',
    /** 触发输入框聚焦的递增令牌 */
    focusToken: 0,
  }),

  getters: {
    busy(state): boolean {
      return state.streaming || state.generatingExercises || state.rewriting
    },
    /** 当前是否以浮层覆盖模式显示（不挤压中间 PPT 与左侧目录） */
    isOverlay(state): boolean {
      if (state.dockMode === 'overlay') return true
      if (state.dockMode === 'docked') return false
      return state.viewportWidth < OVERLAY_BREAKPOINT
    },
    /** 是否由当前页面内置的左侧引导抽屉托管 AI 助手（托管时全局右侧抽屉不重复渲染） */
    hasEmbeddedHost(state): boolean {
      return state.embeddedHosts > 0
    },
    /** 当前实际占用主工作区的水平宽度（浮层模式或内嵌托管时占 0px，停靠模式占有效宽度） */
    occupiedWidth(state): number {
      if (!state.open || state.embeddedHosts > 0) return 0
      const overlay =
        state.dockMode === 'overlay' || (state.dockMode === 'auto' && state.viewportWidth < OVERLAY_BREAKPOINT)
      if (overlay) return 0
      return effectiveAssistantWidth(state.width, state.viewportWidth)
    },
    modelOverrideParams(state): { providerId?: string; model?: string; thinking?: 'on' | 'off' } {
      const out: { providerId?: string; model?: string; thinking?: 'on' | 'off' } = {}
      if (state.selectedProviderId) out.providerId = state.selectedProviderId
      if (state.selectedModel) out.model = state.selectedModel
      if (state.deepThinking) out.thinking = 'on'
      return out
    },
    allMentions(state): MentionItem[] {
      const c = state.catalog
      if (!c) return []
      return [...c.points, ...c.pages, ...c.chapters, ...c.questions]
    },
  },

  actions: {
    setOpen(next: boolean) {
      this.open = next
      if (next) this.focusToken += 1
    },

    toggle() {
      this.setOpen(!this.open)
    },

    setDockMode(mode: AssistantDockMode) {
      this.dockMode = mode
      try {
        localStorage.setItem(DOCK_KEY, mode)
      } catch {
        /* ignore */
      }
    },

    toggleDeepThinking() {
      this.deepThinking = !this.deepThinking
      try {
        localStorage.setItem(THINKING_KEY, this.deepThinking ? '1' : '0')
      } catch {
        /* ignore */
      }
    },

    toggleDockMode() {
      this.setDockMode(this.isOverlay ? 'docked' : 'overlay')
    },

    syncViewport(width?: number) {
      if (typeof window === 'undefined') return
      this.viewportWidth = width ?? window.innerWidth
    },

    /** 注册页面级内嵌宿主（课件页 / 编辑讲义页），返回卸载释放函数 */
    registerEmbeddedHost(): () => void {
      this.embeddedHosts += 1
      let released = false
      return () => {
        if (released) return
        released = true
        this.embeddedHosts = Math.max(0, this.embeddedHosts - 1)
      }
    },

    setMode(next: AssistantMode) {
      this.mode = next
    },

    setRewriteTarget(next: RewriteTarget) {
      this.rewriteTarget = next
    },

    setModelOverride(providerId: string, model: string) {
      this.selectedProviderId = (providerId || '').trim()
      this.selectedModel = (model || '').trim()
      try {
        localStorage.setItem(
          MODEL_KEY,
          JSON.stringify({ providerId: this.selectedProviderId, model: this.selectedModel }),
        )
      } catch {
        /* ignore */
      }
    },

    async loadTemplates(force = false) {
      if (!force && this.templatesLoaded) return
      this.templatesLoading = true
      try {
        const res = await api.assistantTemplates()
        this.templates = res.templates ?? []
        this.templatesLoaded = true
      } catch {
        /* ignore offline */
      } finally {
        this.templatesLoading = false
      }
    },

    async saveTemplate(payload: Partial<PromptTemplate> & { name: string; prompt: string }): Promise<boolean> {
      try {
        const res = await api.saveAssistantTemplate(payload)
        this.templates = res.templates ?? []
        this.templatesLoaded = true
        ElMessage.success(`已保存模板「${res.template.name}」`)
        return true
      } catch (error) {
        ElMessage.error(`保存模板失败：${errMsg(error)}`)
        return false
      }
    },

    async deleteTemplate(id: string): Promise<boolean> {
      try {
        const res = await api.deleteAssistantTemplate(id)
        this.templates = res.templates ?? []
        ElMessage.success('已删除自定义模板')
        return true
      } catch (error) {
        ElMessage.error(`删除模板失败：${errMsg(error)}`)
        return false
      }
    },

    async importTemplates(items: unknown[]): Promise<number> {
      try {
        const res = await api.importAssistantTemplates(items)
        this.templates = res.templates ?? []
        this.templatesLoaded = true
        if (res.imported > 0) {
          ElMessage.success(
            res.skipped
              ? `已导入 ${res.imported} 条提示词模板（跳过 ${res.skipped} 条重复或无效项）`
              : `已导入 ${res.imported} 条提示词模板`,
          )
        } else {
          ElMessage.info('没有发现新的模板需要导入（可能已存在相同模板）')
        }
        return res.imported
      } catch (error) {
        ElMessage.error(`导入模板失败：${errMsg(error)}`)
        return 0
      }
    },

    applyTemplate(tpl: PromptTemplate) {
      this.mode = tpl.mode
      if (tpl.mode === 'rewrite' && tpl.target) {
        this.rewriteTarget = tpl.target
      }
      if (tpl.mode === 'exercise') {
        this.exercisePresetOverride = tpl.stylePreset || ''
      }
      this.draftText = tpl.prompt
      this.focusToken += 1
    },

    setWidth(px: number) {
      const clamped = Math.max(MIN_WIDTH, Math.round(px))
      this.width = clamped
      try {
        localStorage.setItem(WIDTH_KEY, String(clamped))
      } catch {
        /* ignore */
      }
    },

    addMention(item: MentionItem) {
      if (this.draftMentions.some((m) => m.id === item.id)) return
      this.draftMentions = [...this.draftMentions, item]
    },

    removeMention(id: string) {
      this.draftMentions = this.draftMentions.filter((m) => m.id !== id)
    },

    clearMentions() {
      this.draftMentions = []
    },

    /** 按「模式 + 章节」切换独立的输入草稿与 `@` 胶囊桶 */
    switchDraftBucket(mode: AssistantMode, chapterId: string) {
      const nextKey = `${mode}::${(chapterId || '').trim() || '__global'}`
      if (this.activeDraftKey === nextKey) return
      if (this.activeDraftKey) {
        this.draftBuckets[this.activeDraftKey] = {
          text: this.draftText,
          mentions: [...this.draftMentions],
        }
      }
      this.activeDraftKey = nextKey
      const saved = this.draftBuckets[nextKey]
      this.draftText = saved?.text ?? ''
      this.draftMentions = saved ? [...saved.mentions] : []
    },

    /** 从知识图谱、习题或讲义编辑器一键带入 `@` 引用并打开抽屉 */
    openWithMention(
      mention: MentionItem,
      opts?: {
        mode?: AssistantMode
        target?: RewriteTarget
        prompt?: string
        preset?: ExerciseStylePreset | ''
        replaceMentions?: boolean
      },
    ) {
      const targetMode = opts?.mode ?? this.mode
      const targetCid = (mention.chapterId || '').trim() || this.lastCatalogChapterId || ''
      this.switchDraftBucket(targetMode, targetCid)
      if (opts?.replaceMentions) this.draftMentions = [mention]
      else this.addMention(mention)
      if (opts?.mode) this.mode = opts.mode
      if (opts?.target) this.rewriteTarget = opts.target
      if (opts?.preset !== undefined) this.exercisePresetOverride = opts.preset
      if (opts?.prompt !== undefined) this.draftText = opts.prompt
      this.open = true
      this.focusToken += 1
    },

    async loadCatalog(groupId: string, chapterId: string, force = false) {
      const cid = (chapterId || '').trim()
      if (cid && this.lastCatalogChapterId && this.lastCatalogChapterId !== cid) {
        // 切换章节时清理不属于新章节的残留 @ 引用，避免跨章串台
        this.draftMentions = this.draftMentions.filter((m) => !m.chapterId || m.chapterId === cid)
      }
      if (cid) this.lastCatalogChapterId = cid
      const key = `${groupId}|${cid}`
      if (!force && this.catalog && this.catalogKey === key) return
      this.catalogLoading = true
      try {
        const res = await api.assistantMentions(groupId, cid)
        this.catalog = res
        this.catalogKey = key
      } catch {
        /* 离线或暂无章节时静默保持空索引 */
      } finally {
        this.catalogLoading = false
      }
    },

    async loadSessions(chapterId = '', mode: AssistantMode | '' = '') {
      const cid = (chapterId || '').trim()
      const key = `${cid}|${mode}`
      if (this.sessionsKey !== key) {
        this.sessionsKey = key
        this.sessions = []
      }
      this.sessionsLoading = true
      try {
        const res = await api.assistantSessions(cid, mode)
        if (this.sessionsKey === key) {
          this.sessions = res.sessions ?? []
        }
      } catch {
        if (this.sessionsKey === key) this.sessions = []
      } finally {
        this.sessionsLoading = false
      }
    },

    async updateSessionMeta(
      payload: { scope: string; title?: string; pinned?: boolean },
      chapterId = '',
      mode: AssistantMode | '' = '',
    ): Promise<boolean> {
      try {
        await api.assistantUpdateSessionMeta(payload)
        await this.loadSessions(chapterId, mode)
        return true
      } catch (error) {
        ElMessage.error(`操作失败：${errMsg(error)}`)
        return false
      }
    },

    async deleteSessions(scopes: string[], chapterId = '', mode: AssistantMode | '' = ''): Promise<number> {
      const cleaned = scopes.map((s) => s.trim()).filter(Boolean)
      if (!cleaned.length) return 0
      try {
        const res = await api.assistantDeleteSessions(cleaned)
        if (cleaned.includes(this.historyScope)) {
          this.messages = []
        }
        await this.loadSessions(chapterId, mode)
        ElMessage.success(`已删除 ${cleaned.length} 条历史对话`)
        return res.deleted
      } catch (error) {
        ElMessage.error(`删除失败：${errMsg(error)}`)
        return 0
      }
    },

    startNewSession(chapterId: string): string {
      const next = makeChapterSessionScope(chapterId)
      this.historyScope = next
      this.messages = []
      this.draftText = ''
      this.draftMentions = []
      this.focusToken += 1
      return next
    },

    async loadHistory(scope: string, force = false) {
      const target = scope || '__global'
      if (!force && this.historyScope === target && this.messages.length) return
      if (this.historyScope !== target) {
        this.messages = []
      }
      this.historyScope = target
      this.historyLoading = true
      try {
        const res = await api.assistantHistory(target)
        if (this.historyScope === target) {
          this.messages = res.messages ?? []
        }
      } catch {
        if (this.historyScope === target) this.messages = []
      } finally {
        this.historyLoading = false
      }
    },

    async deleteMessages(ids: string[]): Promise<number> {
      const idSet = new Set(ids.map((s) => s.trim()).filter(Boolean))
      if (!idSet.size) return 0
      // 删除用户提问时，兜底连同紧跟其后的 AI 回答一起删掉，避免留下无头回答
      for (let i = 0; i < this.messages.length; i += 1) {
        const m = this.messages[i]
        if (m.role === 'user' && idSet.has(m.id)) {
          for (let j = i + 1; j < this.messages.length && this.messages[j].role !== 'user'; j += 1) {
            idSet.add(this.messages[j].id)
          }
        }
      }
      const cleaned = [...idSet]
      try {
        const res = await api.assistantDeleteMessages(cleaned)
        this.messages = this.messages.filter((m) => !idSet.has(m.id))
        ElMessage.success(`已删除 ${cleaned.length} 条对话`)
        return res.deleted
      } catch (error) {
        ElMessage.error(`删除失败：${errMsg(error)}`)
        return 0
      }
    },

    async clearHistory(scope: string) {
      const target = scope || this.historyScope || '__global'
      try {
        await api.assistantClearHistory(target)
        if (this.historyScope === target) this.messages = []
        ElMessage.success('已清空本课程对话记录')
      } catch (error) {
        ElMessage.error(`清空失败：${errMsg(error)}`)
      }
    },

    stopStreaming() {
      if (abortCtrl) {
        abortCtrl.abort()
        abortCtrl = null
      }
      this.streaming = false
    },

    async send(ctx: { scope: string; groupId: string; chapterId: string; activePage?: number }) {
      const prompt = this.draftText.trim()
      if (!prompt || this.busy) return
      const mentions = [...this.draftMentions]
      const scope = ctx.scope || ctx.groupId || ctx.chapterId || '__global'

      if (this.mode === 'exercise') {
        await this.sendExerciseRequest({ ...ctx, scope, prompt, mentions })
        return
      }
      if (this.mode === 'rewrite') {
        await this.sendRewriteRequest({ ...ctx, scope, prompt, mentions, activePage: ctx.activePage ?? 0 })
        return
      }
      await this.sendChatRequest({ ...ctx, scope, prompt, mentions })
    },

    async sendChatRequest(ctx: {
      scope: string
      groupId: string
      chapterId: string
      prompt: string
      mentions: MentionItem[]
    }) {
      this.streaming = true
      this.streamingReasoning = ''
      this.streamingText = ''
      this.streamingSources = []
      const tempUserId = `tmp-${Date.now()}`
      const tempUser: AssistantMessage = {
        id: tempUserId,
        scope: ctx.scope,
        role: 'user',
        mode: 'ask',
        content: ctx.prompt,
        mentions: ctx.mentions,
        sources: [],
        drafts: [],
        costCny: 0,
        createdAt: Date.now() / 1000,
      }
      this.messages = [...this.messages, tempUser]
      this.draftText = ''

      abortCtrl = new AbortController()
      let streamErr = ''
      let receivedDone = false
      try {
        await api.assistantChatStream(
          {
            scope: ctx.scope,
            groupId: ctx.groupId,
            chapterId: ctx.chapterId,
            prompt: ctx.prompt,
            mentions: ctx.mentions,
            ...this.modelOverrideParams,
          },
          {
            signal: abortCtrl.signal,
            onMeta: (meta) => {
              this.streamingSources = meta.sources ?? []
              this.messages = this.messages.map((m) => (m.id === tempUserId ? meta.userMessage : m))
            },
            onReasoning: (piece) => {
              this.streamingReasoning += piece
            },
            onDelta: (piece) => {
              this.streamingText += piece
            },
            onDone: (done) => {
              receivedDone = true
              this.messages = [...this.messages, done.message]
              this.streamingReasoning = ''
              this.streamingText = ''
              this.streamingSources = []
            },
            onError: (msg) => {
              streamErr = msg
            },
          },
        )
        if (streamErr) {
          if (!receivedDone && !this.draftText.trim()) {
            this.draftText = ctx.prompt
          }
          ElMessage.error(`生成失败：${streamErr}`)
        }
      } catch (error) {
        if ((error as Error)?.name === 'AbortError') {
          if (this.streamingText.trim()) {
            this.messages = [
              ...this.messages,
              {
                id: `aborted-${Date.now()}`,
                scope: ctx.scope,
                role: 'assistant',
                mode: 'ask',
                content: `${this.streamingText}\n\n（已手动停止）`,
                mentions: [],
                sources: this.streamingSources,
                drafts: [],
                costCny: 0,
                createdAt: Date.now() / 1000,
              },
            ]
          }
        } else {
          // 失败时撤回临时消息并恢复输入，避免丢失老师刚打好的指令
          this.messages = this.messages.filter((m) => m.id !== tempUserId)
          this.draftText = ctx.prompt
          ElMessage.error(`对话失败：${errMsg(error)}`)
        }
      } finally {
        abortCtrl = null
        this.streaming = false
        this.streamingReasoning = ''
        this.streamingText = ''
        this.streamingSources = []
      }
    },

    async regenerateForMessage(
      assistantMsgId: string,
      ctx: { scope: string; groupId: string; chapterId: string; activePage?: number },
    ) {
      if (this.busy) return
      const idx = this.messages.findIndex((m) => m.id === assistantMsgId)
      if (idx <= 0) return
      let userMsg: AssistantMessage | null = null
      for (let i = idx - 1; i >= 0; i -= 1) {
        if (this.messages[i].role === 'user') {
          userMsg = this.messages[i]
          break
        }
      }
      if (!userMsg || !userMsg.content.trim()) return
      const mentions = [...(userMsg.mentions ?? [])]
      const scope = ctx.scope || ctx.groupId || ctx.chapterId || '__global'
      if (userMsg.mode === 'exercise') {
        await this.sendExerciseRequest({ ...ctx, scope, prompt: userMsg.content, mentions })
        return
      }
      if (userMsg.mode === 'rewrite') {
        await this.sendRewriteRequest({ ...ctx, scope, prompt: userMsg.content, mentions, activePage: ctx.activePage ?? 0 })
        return
      }
      await this.sendChatRequest({ ...ctx, scope, prompt: userMsg.content, mentions })
    },

    async sendExerciseRequest(ctx: {
      scope: string
      groupId: string
      chapterId: string
      prompt: string
      mentions: MentionItem[]
    }) {
      this.generatingExercises = true
      const tempUserId = `tmp-ex-${Date.now()}`
      const tempUser: AssistantMessage = {
        id: tempUserId,
        scope: ctx.scope,
        role: 'user',
        mode: 'exercise',
        content: ctx.prompt,
        mentions: ctx.mentions,
        sources: [],
        drafts: [],
        costCny: 0,
        createdAt: Date.now() / 1000,
      }
      this.messages = [...this.messages, tempUser]
      this.draftText = ''
      try {
        const res = await api.assistantGenerateExercises({
          scope: ctx.scope,
          groupId: ctx.groupId,
          chapterId: ctx.chapterId,
          prompt: ctx.prompt,
          mentions: ctx.mentions,
          ...(this.exercisePresetOverride ? { stylePreset: this.exercisePresetOverride } : {}),
          ...this.modelOverrideParams,
        })
        this.messages = [
          ...this.messages.filter((m) => m.id !== tempUserId),
          res.userMessage,
          res.assistantMessage,
        ]
        if (res.questions.length) {
          ElMessage.success(`已生成 ${res.questions.length} 道草稿题，可勾选后一键加入题库`)
        } else {
          ElMessage.warning(res.notes[0] ?? '未生成合格题目，请调整要求后重试')
        }
      } catch (error) {
        this.messages = this.messages.filter((m) => m.id !== tempUserId)
        this.draftText = ctx.prompt
        ElMessage.error(`生成草稿题失败：${errMsg(error)}`)
      } finally {
        this.generatingExercises = false
      }
    },

    async sendRewriteRequest(ctx: {
      scope: string
      groupId: string
      chapterId: string
      activePage: number
      prompt: string
      mentions: MentionItem[]
    }) {
      this.rewriting = true
      const tempUserId = `tmp-rw-${Date.now()}`
      const tempUser: AssistantMessage = {
        id: tempUserId,
        scope: ctx.scope,
        role: 'user',
        mode: 'rewrite',
        content: ctx.prompt,
        mentions: ctx.mentions,
        sources: [],
        drafts: [],
        costCny: 0,
        createdAt: Date.now() / 1000,
      }
      this.messages = [...this.messages, tempUser]
      this.draftText = ''
      try {
        const res = await api.assistantRewrite({
          scope: ctx.scope,
          groupId: ctx.groupId,
          chapterId: ctx.chapterId,
          activePage: ctx.activePage,
          target: this.rewriteTarget,
          prompt: ctx.prompt,
          mentions: ctx.mentions,
          ...this.modelOverrideParams,
        })
        this.messages = [
          ...this.messages.filter((m) => m.id !== tempUserId),
          res.userMessage,
          res.assistantMessage,
        ]
        const label = res.target === 'script' ? '口播讲稿' : '课件讲义'
        ElMessage.success(`已生成 ${res.items.length} 页${label}改写方案，确认后可一键写回`)
      } catch (error) {
        this.messages = this.messages.filter((m) => m.id !== tempUserId)
        this.draftText = ctx.prompt
        ElMessage.error(`改写失败：${errMsg(error)}`)
      } finally {
        this.rewriting = false
      }
    },

    async applyScriptDrafts(
      msgId: string,
      items: Array<AssistantScriptDraft & { editedText?: string }>,
      syncScript = false,
    ): Promise<number> {
      const pending = items.filter((it) => !it.applied)
      if (!pending.length || this.applyingKey) return 0
      const key = `${msgId}:${pending.map((it) => it.draftId).join(',')}`
      this.applyingKey = key
      try {
        const res = await api.assistantApplyRewrite({
          items: pending.map((it) => ({
            draftId: it.draftId,
            chapterId: it.chapterId,
            page: it.page,
            target: it.target,
            text: (it.editedText ?? it.after).trim(),
          })),
          messageId: msgId,
          syncScript,
        })
        const appliedSet = new Set(res.appliedDraftIds ?? [])
        this.messages = this.messages.map((m) => {
          if (m.id !== msgId) return m
          return {
            ...m,
            drafts: m.drafts.map((d) =>
              appliedSet.has(d.draftId) ? { ...d, applied: true } : d,
            ),
          }
        })
        const live = useLiveStore()
        const touchedCurrentChapter = res.applied.some((a) => a.chapterId === live.currentId)
        let keptDirtyDraft = false
        if (touchedCurrentChapter) {
          const curPageIdx = live.page?.index
          await live.refreshCurrent()
          if (curPageIdx && res.applied.some((a) => a.chapterId === live.currentId && a.page === curPageIdx)) {
            if (live.notesDirty || live.scriptDirty) keptDirtyDraft = true
            else await live.selectPage(curPageIdx)
          }
        }
        if (res.appliedCount > 0) {
          const errHint = res.errors.length ? `，另有 ${res.errors.length} 页失败` : ''
          const dirtyHint = keptDirtyDraft ? '（当前页有未保存手改，已保留编辑器草稿）' : ''
          ElMessage.success(`已安全写回 ${res.appliedCount} 页（原版本已自动备份）${errHint}${dirtyHint}`)
        } else if (res.skipped.length) {
          ElMessage.info('内容与当前磁盘文件一致，无需写回')
        } else if (res.errors.length) {
          ElMessage.error(`写回失败：${res.errors[0].error}`)
        }
        return res.appliedCount
      } catch (error) {
        ElMessage.error(`应用改写失败：${errMsg(error)}`)
        return 0
      } finally {
        this.applyingKey = ''
      }
    },

    async importDrafts(msgId: string, chapterId: string, drafts: AssistantDraftQuestion[]): Promise<number> {
      const pending = drafts.filter((d) => !d.imported)
      if (!pending.length || !chapterId) return 0
      const key = `${msgId}:${pending.map((d) => d.draftId).join(',')}`
      if (this.importingKey) return 0
      this.importingKey = key
      try {
        const res = await api.importDraftExercises(chapterId, pending, msgId)
        const importedSet = new Set(res.importedDraftIds ?? pending.map((d) => d.draftId))
        this.messages = this.messages.map((m) => {
          if (m.id !== msgId) return m
          return {
            ...m,
            drafts: m.drafts.map((d) => (importedSet.has(d.draftId) ? { ...d, imported: true } : d)),
          }
        })
        const live = useLiveStore()
        live.exerciseVersion += 1
        if (res.added > 0) {
          ElMessage.success(
            res.skippedDuplicates
              ? `已加入题库 ${res.added} 道（跳过 ${res.skippedDuplicates} 道重复题，默认未审核）`
              : `已加入题库 ${res.added} 道（默认未审核，可在「习题」页审核与导出）`,
          )
        } else if (res.skippedDuplicates > 0) {
          ElMessage.info('所选题目均已在题库中，无需重复添加')
        } else {
          ElMessage.warning(res.rejected[0] ?? '题目未通过格式校验，未能入库')
        }
        return res.added
      } catch (error) {
        ElMessage.error(`入库失败：${errMsg(error)}`)
        return 0
      } finally {
        this.importingKey = ''
      }
    },
  },
})
