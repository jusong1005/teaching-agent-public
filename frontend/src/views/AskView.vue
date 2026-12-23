<script setup lang="ts">
/** 独立「自由提问」一级页面：左侧按 PPT 隔离 AI 历史记录目录（支持新建与多选删除），右侧大空间问答。 */
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'

import { api, type AssistantSession } from '@/api/client'
import AppIcon from '@/components/AppIcon.vue'
import ContextMenu from '@/components/ContextMenu.vue'
import AiAssistantDrawer from '@/components/assistant/AiAssistantDrawer.vue'
import { copyText } from '@/lib/desktop'
import { divider, type MenuEntry } from '@/lib/menu'
import { makeChapterSessionScope, useAssistantStore } from '@/stores/assistant'
import { useLiveStore } from '@/stores/live'

const live = useLiveStore()
const assistant = useAssistantStore()

const chapters = computed(() => live.courses.map((c) => ({
  id: c.id,
  label: (c.title || c.id).replace(/\.(pptx?|pdf)$/i, ''),
})))

function resolveDefaultChapter(): string {
  if (live.currentId && chapters.value.some((c) => c.id === live.currentId)) return live.currentId
  return chapters.value[0]?.id ?? ''
}

const selectedChapterId = ref(resolveDefaultChapter())
const activeScope = ref('')
const manageMode = ref(false)
const pickedScopes = ref<string[]>([])

async function syncSessions(pickLatest = false) {
  if (!live.online) return
  const cid = selectedChapterId.value
  await assistant.loadSessions(cid, 'ask')
  if (pickLatest || !activeScope.value) {
    activeScope.value = assistant.sessions[0]?.scope || makeChapterSessionScope(cid)
  }
}

onMounted(async () => {
  if (live.status === 'idle' || live.status === 'offline') await live.connect()
  selectedChapterId.value = resolveDefaultChapter()
  await syncSessions(true)
})

watch(
  () => live.courses.map((c) => c.id).join(','),
  () => {
    if (!selectedChapterId.value || !chapters.value.some((c) => c.id === selectedChapterId.value)) {
      selectedChapterId.value = resolveDefaultChapter()
    }
  },
)

watch(
  () => live.currentId,
  (cid) => {
    if (cid && cid !== selectedChapterId.value && chapters.value.some((c) => c.id === cid)) {
      selectedChapterId.value = cid
    }
  },
)

watch(selectedChapterId, (cid) => {
  assistant.stopStreaming()
  if (cid && cid !== live.currentId && chapters.value.some((c) => c.id === cid)) {
    void live.selectCourse(cid)
  }
  manageMode.value = false
  pickedScopes.value = []
  activeScope.value = ''
  void syncSessions(true)
})

function startNewChat() {
  assistant.stopStreaming()
  manageMode.value = false
  pickedScopes.value = []
  activeScope.value = makeChapterSessionScope(selectedChapterId.value)
  assistant.messages = []
  assistant.draftText = ''
  assistant.draftMentions = []
  assistant.focusToken += 1
}

function selectSession(scope: string) {
  if (manageMode.value) {
    togglePick(scope)
    return
  }
  if (scope !== activeScope.value) assistant.stopStreaming()
  activeScope.value = scope
}

function togglePick(scope: string) {
  if (pickedScopes.value.includes(scope)) {
    pickedScopes.value = pickedScopes.value.filter((s) => s !== scope)
  } else {
    pickedScopes.value = [...pickedScopes.value, scope]
  }
}

function togglePickAll() {
  if (pickedScopes.value.length === assistant.sessions.length) {
    pickedScopes.value = []
  } else {
    pickedScopes.value = assistant.sessions.map((s) => s.scope)
  }
}

async function deleteSelected() {
  if (!pickedScopes.value.length) return
  try {
    await ElMessageBox.confirm(`将删除已选的 ${pickedScopes.value.length} 条历史对话，删除后不可恢复。`, '批量删除历史对话', {
      confirmButtonText: '删除',
      cancelButtonText: '取消',
      type: 'warning',
      confirmButtonClass: 'el-button--danger',
    })
  } catch {
    return
  }
  const targets = [...pickedScopes.value]
  await assistant.deleteSessions(targets, selectedChapterId.value, 'ask')
  pickedScopes.value = []
  manageMode.value = false
  if (targets.includes(activeScope.value)) {
    activeScope.value = assistant.sessions[0]?.scope || makeChapterSessionScope(selectedChapterId.value)
  }
}

const menu = reactive({
  open: false,
  x: 0,
  y: 0,
  session: null as AssistantSession | null,
})

const menuItems = computed<MenuEntry[]>(() => {
  const s = menu.session
  if (!s) return []
  return [
    { key: 'rename', label: '重命名', icon: 'pencil' },
    { key: 'pin', label: s.pinned ? '取消置顶' : '置顶当前会话', icon: s.pinned ? 'pin-off' : 'pin' },
    divider(),
    { key: 'copy', label: '复制对话全文', icon: 'copy' },
    { key: 'export', label: '导出 Markdown', icon: 'download' },
    divider(),
    { key: 'delete', label: '删除', icon: 'trash', danger: true },
  ]
})

function openSessionMenu(session: AssistantSession, event: MouseEvent) {
  menu.session = session
  menu.x = event.clientX
  menu.y = event.clientY
  menu.open = true
}

async function runSessionAction(key: string) {
  const s = menu.session
  if (!s) return
  if (key === 'rename') {
    try {
      const { value } = await ElMessageBox.prompt('留空可恢复默认标题', '重命名对话', {
        inputValue: s.title,
        inputPlaceholder: '输入新对话标题',
        confirmButtonText: '确定',
        cancelButtonText: '取消',
      })
      const ok = await assistant.updateSessionMeta(
        { scope: s.scope, title: (value ?? '').trim() },
        selectedChapterId.value,
        'ask',
      )
      if (ok) ElMessage.success('已重命名')
    } catch {
      /* 取消 */
    }
    return
  }
  if (key === 'pin') {
    const nextPinned = !s.pinned
    const ok = await assistant.updateSessionMeta(
      { scope: s.scope, pinned: nextPinned },
      selectedChapterId.value,
      'ask',
    )
    if (ok) ElMessage.success(nextPinned ? '已置顶对话' : '已取消置顶')
    return
  }
  if (key === 'copy') {
    try {
      const res = await api.assistantHistory(s.scope)
      const msgs = res.messages ?? []
      if (!msgs.length) {
        ElMessage.info('该对话暂无可复制内容')
        return
      }
      const md = [
        `# ${s.title}`,
        '',
        ...msgs.flatMap((m) => {
          const text = (m.content || '').trim()
          if (!text) return []
          return [m.role === 'user' ? '## 提问' : '## AI 回答', '', text, '']
        }),
      ].join('\n').trim()
      if (await copyText(md)) ElMessage.success('已复制对话全文')
      else ElMessage.error('复制失败')
    } catch {
      ElMessage.error('读取对话失败')
    }
    return
  }
  if (key === 'export') {
    const link = document.createElement('a')
    link.href = api.assistantExportUrl(s.scope)
    link.download = `${s.title.replace(/[\\/:*?"<>|]+/g, '_') || 'chat'}.md`
    document.body.appendChild(link)
    link.click()
    link.remove()
    return
  }
  if (key === 'delete') {
    try {
      await ElMessageBox.confirm(`将删除「${s.title}」，删除后不可恢复。`, '删除历史对话', {
        confirmButtonText: '删除',
        cancelButtonText: '取消',
        type: 'warning',
        confirmButtonClass: 'el-button--danger',
      })
    } catch {
      return
    }
    await assistant.deleteSessions([s.scope], selectedChapterId.value, 'ask')
    if (activeScope.value === s.scope) {
      activeScope.value = assistant.sessions[0]?.scope || makeChapterSessionScope(selectedChapterId.value)
    }
  }
}

function formatTime(ts: number): string {
  if (!ts) return ''
  const d = new Date(ts * 1000)
  const mm = String(d.getMonth() + 1).padStart(2, '0')
  const dd = String(d.getDate()).padStart(2, '0')
  const hh = String(d.getHours()).padStart(2, '0')
  const mi = String(d.getMinutes()).padStart(2, '0')
  return `${mm}-${dd} ${hh}:${mi}`
}
</script>

<template>
  <div class="ask-page">
    <aside class="ask-side" aria-label="AI 历史记录目录">
      <div class="side-top">
        <div class="side-head">
          <h2 class="side-title">自由提问</h2>
          <el-button size="small" type="primary" @click="startNewChat">
            <AppIcon name="plus" :size="13" /> 新建提问
          </el-button>
        </div>

        <label class="ppt-picker">
          <span class="ppt-lbl">当前课件（每份 PPT 独立历史）</span>
          <el-select
            v-model="selectedChapterId"
            size="small"
            filterable
            placeholder="选择一份 PPT 课件"
            style="width: 100%"
          >
            <el-option v-for="ch in chapters" :key="ch.id" :value="ch.id" :label="ch.label" />
          </el-select>
        </label>
      </div>

      <div class="hist-bar">
        <span class="hist-count num">历史目录 · {{ assistant.sessions.length }}</span>
        <div class="hist-ops">
          <button
            v-if="assistant.sessions.length"
            type="button"
            class="hist-btn"
            @click="manageMode = !manageMode; pickedScopes = []"
          >
            {{ manageMode ? '完成' : '多选删除' }}
          </button>
        </div>
      </div>

      <div v-if="manageMode && assistant.sessions.length" class="hist-batch">
        <button type="button" class="hist-btn" @click="togglePickAll">
          {{ pickedScopes.length === assistant.sessions.length ? '取消全选' : '全选' }}
        </button>
        <el-button
          size="small"
          type="danger"
          plain
          :disabled="!pickedScopes.length"
          @click="deleteSelected"
        >
          删除已选（{{ pickedScopes.length }}）
        </el-button>
      </div>

      <div class="hist-list" data-scroll-key="ask-hist">
        <p v-if="!assistant.sessions.length" class="hist-empty">
          当前课件暂无提问记录，在右侧输入问题即可开始
        </p>
        <button
          v-for="s in assistant.sessions"
          :key="s.scope"
          type="button"
          class="hist-item"
          :class="{ on: s.scope === activeScope, pinned: Boolean(s.pinned) }"
          @click="selectSession(s.scope)"
          @contextmenu.prevent="openSessionMenu(s, $event)"
        >
          <input
            v-if="manageMode"
            type="checkbox"
            class="hist-check"
            :checked="pickedScopes.includes(s.scope)"
            @click.stop="togglePick(s.scope)"
          />
          <div class="hist-main">
            <span class="hist-title-row">
              <AppIcon v-if="s.pinned" name="pin" :size="12" class="hist-pin" />
              <span class="hist-title" :title="s.title">{{ s.title }}</span>
            </span>
            <span class="hist-meta num">{{ s.messageCount }} 条 · {{ formatTime(s.updatedAt) }}</span>
          </div>
        </button>
      </div>
      <ContextMenu
        v-model:open="menu.open"
        :x="menu.x"
        :y="menu.y"
        :items="menuItems"
        @select="runSessionAction"
      />
    </aside>

    <main class="ask-main">
      <AiAssistantDrawer
        embedded
        full-page
        hide-history-bar
        locked-mode="ask"
        :chapter-override="selectedChapterId"
        :scope-override="activeScope"
        @history-updated="syncSessions(false)"
      />
    </main>
  </div>
</template>

<style scoped>
.ask-page {
  flex: 1;
  min-width: 0;
  min-height: 0;
  display: flex;
  background: var(--bg-app);
}

.ask-side {
  width: 276px;
  flex: 0 0 auto;
  display: flex;
  flex-direction: column;
  min-height: 0;
  border-right: 1px solid var(--border);
  background: var(--bg-elevated);
}

.side-top {
  padding: 14px 14px 12px;
  border-bottom: 1px solid var(--border);
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.side-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.side-title {
  margin: 0;
  font-size: var(--fs-md);
  font-weight: 600;
  color: var(--text-1);
}

.ppt-picker {
  display: flex;
  flex-direction: column;
  gap: 5px;
}

.ppt-lbl {
  font-size: 11px;
  color: var(--text-3);
}

.hist-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 8px 14px 6px;
}

.hist-count {
  font-size: 11px;
  color: var(--text-3);
  font-weight: 500;
}

.hist-ops {
  display: inline-flex;
  align-items: center;
  gap: 8px;
}

.hist-btn {
  border: 0;
  background: transparent;
  color: var(--text-3);
  font-size: 12px;
  padding: 2px 4px;
  cursor: pointer;
  transition: color var(--dur-fast);
}

.hist-btn:hover {
  color: var(--danger);
}

.hist-batch {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 6px 14px;
  border-bottom: 1px solid var(--border);
  background: var(--bg-elevated);
}

.hist-list {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  scrollbar-gutter: stable;
  padding: 6px 8px 12px;
  display: flex;
  flex-direction: column;
  gap: 3px;
}

.hist-empty {
  margin: 18px 8px;
  font-size: var(--fs-sm);
  color: var(--text-3);
  line-height: 1.5;
}

.hist-item {
  width: 100%;
  display: flex;
  align-items: flex-start;
  gap: 8px;
  padding: 8px 10px;
  border: 0;
  border-radius: var(--r-btn);
  background: transparent;
  text-align: left;
  cursor: pointer;
  transition: background-color var(--dur-fast);
}

.hist-item:hover {
  background: color-mix(in srgb, var(--text-1) 5%, transparent);
}

.hist-item.on {
  background: var(--bg-app);
  box-shadow: inset 0 0 0 1px var(--border);
}

.hist-check {
  margin-top: 3px;
  flex: 0 0 auto;
}

.hist-main {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.hist-title-row {
  display: flex;
  align-items: center;
  gap: 5px;
  min-width: 0;
}

.hist-pin {
  flex: 0 0 auto;
  color: var(--accent);
}

.hist-title {
  min-width: 0;
  font-size: 13px;
  color: var(--text-1);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.hist-item.on .hist-title {
  color: var(--accent);
  font-weight: 600;
}

.hist-meta {
  font-size: 11px;
  color: var(--text-3);
}

.ask-main {
  flex: 1;
  min-width: 0;
  min-height: 0;
  display: flex;
  flex-direction: column;
}
</style>
