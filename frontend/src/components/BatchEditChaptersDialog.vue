<script setup lang="ts">
/** 批量编辑课件：多选 PPT 后一次移动到其他课程 / 新建课程 / 未归类，或批量删除。 */
import { computed, ref, watch } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'

import AppIcon from '@/components/AppIcon.vue'
import { createGroup, deleteChapters, moveChaptersToGroup } from '@/lib/courseGroups'
import { UNASSIGNED, useLiveStore, type ChapterItem, type CourseGroup } from '@/stores/live'
import { useProviderStore } from '@/stores/providers'

const props = defineProps<{
  modelValue: boolean
  initialGroupId?: string
  initialSelectedIds?: string[]
}>()

const emit = defineEmits<{
  'update:modelValue': [open: boolean]
  deleted: [ids: string[]]
  moved: [targetGroupId: string]
}>()

const live = useLiveStore()
const providers = useProviderStore()

const NEW_GROUP = '__new'
const scopeMode = ref<'group' | 'all'>('all')
const query = ref('')
const selectedIds = ref<string[]>([])
const moveTarget = ref('')
const moving = ref(false)
const deleting = ref(false)
const generating = ref(false)
const busy = computed(() => moving.value || deleting.value || generating.value)

const currentGroup = computed<CourseGroup | null>(
  () => (props.initialGroupId ? live.groups.find((g) => g.id === props.initialGroupId) ?? null : null),
)

const runningIds = computed(() => new Set(live.runningJobs.map((j) => j.courseId)))

function isRunning(ch: ChapterItem): boolean {
  return runningIds.value.has(ch.id)
}

function isSelectable(ch: ChapterItem): boolean {
  return Boolean(ch.summary || ch.imported)
}

function chapterName(ch: ChapterItem): string {
  return (ch.summary?.title || ch.id).replace(/\.(pptx?|pdf)$/i, '')
}

function rawTooltip(ch: ChapterItem): string {
  const raw = ch.imported?.name || ch.summary?.title || ch.id
  return isRunning(ch) ? `${raw}（任务运行中，暂不可删除）` : raw
}

const moveOptions = computed(() => [
  ...live.catalog.courses.map((c) => ({ value: c.id, label: c.name })),
  { value: NEW_GROUP, label: '新建课程…' },
  { value: UNASSIGNED, label: '未归类' },
])

function defaultMoveTarget(): string {
  const other = live.catalog.courses.find((c) => c.id !== props.initialGroupId)
  if (other) return other.id
  if (props.initialGroupId && props.initialGroupId !== UNASSIGNED) return NEW_GROUP
  return live.catalog.courses[0]?.id ?? NEW_GROUP
}

const baseGroups = computed<CourseGroup[]>(() => {
  if (scopeMode.value === 'group' && currentGroup.value) return [currentGroup.value]
  return live.groups.filter((g) => g.chapters.length > 0)
})

const filteredGroups = computed<{ group: CourseGroup; chapters: ChapterItem[] }[]>(() => {
  const kw = query.value.trim().toLowerCase()
  const out: { group: CourseGroup; chapters: ChapterItem[] }[] = []
  for (const g of baseGroups.value) {
    const chs = kw
      ? g.chapters.filter(
          (ch) =>
            chapterName(ch).toLowerCase().includes(kw) ||
            ch.id.toLowerCase().includes(kw) ||
            (ch.imported?.name ?? '').toLowerCase().includes(kw),
        )
      : g.chapters
    if (chs.length) out.push({ group: g, chapters: chs })
  }
  return out
})

const visibleChapters = computed(() => filteredGroups.value.flatMap((g) => g.chapters))
const visibleSelectableIds = computed(() =>
  visibleChapters.value.filter(isSelectable).map((ch) => ch.id),
)
const visiblePendingIds = computed(() =>
  visibleChapters.value.filter((ch) => !ch.summary && isSelectable(ch)).map((ch) => ch.id),
)

const selectedSet = computed(() => new Set(selectedIds.value))

// 切换课程范围或搜索词时自动收敛选中项到当前可见列表，彻底杜绝误删屏幕外隐藏的他课课件
watch(
  visibleSelectableIds,
  (ids) => {
    if (!selectedIds.value.length) return
    const visible = new Set(ids)
    const pruned = selectedIds.value.filter((id) => visible.has(id))
    if (pruned.length !== selectedIds.value.length) selectedIds.value = pruned
  },
)

const selectedChapters = computed<ChapterItem[]>(() => {
  const set = selectedSet.value
  return visibleChapters.value.filter((ch) => set.has(ch.id) && isSelectable(ch))
})

const deletableSelected = computed(() => selectedChapters.value.filter((ch) => !isRunning(ch)))

watch(
  () => props.modelValue,
  (open) => {
    if (!open) return
    query.value = ''
    scopeMode.value = currentGroup.value ? 'group' : 'all'
    moveTarget.value = defaultMoveTarget()
    const valid = new Set(
      (scopeMode.value === 'group' && currentGroup.value
        ? currentGroup.value.chapters
        : live.groups.flatMap((g) => g.chapters)
      )
        .filter(isSelectable)
        .map((c) => c.id),
    )
    selectedIds.value = (props.initialSelectedIds ?? []).filter((id) => valid.has(id))
  },
)

function toggleChapter(ch: ChapterItem) {
  if (!isSelectable(ch) || busy.value) return
  if (selectedSet.value.has(ch.id)) {
    selectedIds.value = selectedIds.value.filter((id) => id !== ch.id)
  } else {
    selectedIds.value = [...selectedIds.value, ch.id]
  }
}

function isGroupFullySelected(chs: ChapterItem[]): boolean {
  const selectable = chs.filter(isSelectable)
  return selectable.length > 0 && selectable.every((c) => selectedSet.value.has(c.id))
}

function toggleGroupSelection(chs: ChapterItem[]) {
  if (busy.value) return
  const selectable = chs.filter(isSelectable).map((c) => c.id)
  if (!selectable.length) return
  if (isGroupFullySelected(chs)) {
    const rm = new Set(selectable)
    selectedIds.value = selectedIds.value.filter((id) => !rm.has(id))
  } else {
    selectedIds.value = [...new Set([...selectedIds.value, ...selectable])]
  }
}

function selectAllVisible() {
  if (busy.value) return
  selectedIds.value = [...new Set([...selectedIds.value, ...visibleSelectableIds.value])]
}

function selectPendingVisible() {
  if (busy.value) return
  selectedIds.value = [...new Set([...selectedIds.value, ...visiblePendingIds.value])]
}

function clearSelection() {
  if (busy.value) return
  selectedIds.value = []
}

async function runBatchMove() {
  const chosen = selectedChapters.value
  if (!chosen.length || !moveTarget.value || busy.value) return
  const ids = chosen.map((c) => c.id)
  moving.value = true
  try {
    if (moveTarget.value === NEW_GROUP) {
      const newId = await createGroup(ids)
      if (newId) {
        emit('moved', newId)
        emit('update:modelValue', false)
      }
      return
    }
    const ok = await moveChaptersToGroup(ids, moveTarget.value)
    if (ok) {
      emit('moved', moveTarget.value)
      emit('update:modelValue', false)
    }
  } finally {
    moving.value = false
  }
}

async function confirmBatchDelete() {
  const chosen = deletableSelected.value
  if (!chosen.length || busy.value) return

  const names = chosen.map(chapterName)
  const preview =
    names.length <= 5
      ? names.map((n) => `「${n}」`).join('、')
      : `${names.slice(0, 3).map((n) => `「${n}」`).join('、')} 等 ${names.length} 份`
  const hasGenerated = chosen.some((c) => Boolean(c.summary))
  const desc = hasGenerated
    ? `将删除 ${chosen.length} 份课件（${preview}）的讲义、讲稿、音频和视频，是否继续？`
    : `将移除所选的 ${chosen.length} 份待生成课件（${preview}），是否继续？`

  try {
    await ElMessageBox.confirm(desc, `确认删除 ${chosen.length} 份课件`, {
      confirmButtonText: `删除这 ${chosen.length} 份`,
      cancelButtonText: '取消',
      type: 'warning',
      confirmButtonClass: 'el-button--danger',
    })
  } catch {
    return
  }

  deleting.value = true
  try {
    const res = await deleteChapters(chosen)
    if (res.deleted.length > 0) {
      emit('deleted', res.deleted)
    }
    const deletedSet = new Set(res.deleted)
    selectedIds.value = selectedIds.value.filter((id) => !deletedSet.has(id))
    if (res.failed.length === 0) {
      emit('update:modelValue', false)
    }
  } finally {
    deleting.value = false
  }
}
async function runBatchGenerate(kind: 'notes' | 'full') {
  const chosen = deletableSelected.value
  if (!chosen.length || busy.value) return
  if (!providers.hasOwnKey) {
    ElMessage.warning('请先到「设置 → 模型服务」填写文本模型 API Key')
    return
  }
  if (kind === 'full' && !providers.ttsReady) {
    ElMessage.warning(providers.ttsProblem || '语音合成服务尚未就绪，请先到「设置 → 模型服务」配置')
    return
  }
  const label = kind === 'full' ? '一键生成到视频' : '生成讲稿'
  try {
    await ElMessageBox.confirm(
      `将为已选的 ${chosen.length} 个章节依次排队执行「${label}」（按模型用量计费，已完成部分会自动复用）。`,
      `批量${label}`,
      { confirmButtonText: `开始生成（${chosen.length} 章）`, cancelButtonText: '取消', type: 'info' },
    )
  } catch {
    return
  }
  generating.value = true
  try {
    const res = await live.startBatchJob('', {
      kind,
      chapterIds: chosen.map((c) => c.id),
      voice: kind === 'full' ? providers.defaultVoice || undefined : undefined,
      noChapterVideo: kind === 'full' ? true : undefined,
    })
    if (!res) {
      ElMessage.error(`启动失败：${live.error || '未知错误'}`)
      return
    }
    ElMessage.success(`已排队 ${res.total} 个章节任务，可在「任务」页查看进度`)
    emit('update:modelValue', false)
  } finally {
    generating.value = false
  }
}

</script>

<template>
  <el-dialog
    :model-value="modelValue"
    title="批量管理章节"
    width="min(600px, 92vw)"
    align-center
    append-to-body
    :close-on-click-modal="!busy"
    @update:model-value="(open: boolean) => { if (!busy) emit('update:modelValue', open) }"
  >
    <div class="bd">
      <div class="bd-bar">
        <div v-if="currentGroup" class="seg" role="tablist" aria-label="课程范围">
          <button
            type="button"
            role="tab"
            :aria-selected="scopeMode === 'group'"
            :class="{ on: scopeMode === 'group' }"
            @click="scopeMode = 'group'"
          >
            {{ currentGroup.name }}
          </button>
          <button
            type="button"
            role="tab"
            :aria-selected="scopeMode === 'all'"
            :class="{ on: scopeMode === 'all' }"
            @click="scopeMode = 'all'"
          >
            全部课程
          </button>
        </div>
        <el-input
          v-model="query"
          size="small"
          placeholder="搜索课件名…"
          clearable
          class="bd-search"
        >
          <template #prefix><AppIcon name="search" :size="13" /></template>
        </el-input>
      </div>

      <div class="bd-ops">
        <div class="bd-ops-left">
          <el-button size="small" text :disabled="!visibleSelectableIds.length || busy" @click="selectAllVisible">
            全选当前列表
          </el-button>
          <el-button
            v-if="visiblePendingIds.length"
            size="small"
            text
            :disabled="busy"
            @click="selectPendingVisible"
          >
            仅选未生成
          </el-button>
          <el-button size="small" text :disabled="!selectedIds.length || busy" @click="clearSelection">
            清空选择
          </el-button>
        </div>
        <span class="bd-stat num">已选 <b>{{ selectedChapters.length }}</b> / {{ visibleChapters.length }} 份</span>
      </div>

      <div v-if="!filteredGroups.length" class="bd-empty muted">
        {{ query.trim() ? '无匹配的课件' : '暂无课件' }}
      </div>
      <div v-else class="bd-list">
        <div v-for="entry in filteredGroups" :key="entry.group.id" class="bd-group">
          <div v-if="filteredGroups.length > 1 || scopeMode === 'all'" class="bd-group-head">
            <span class="bd-group-name">{{ entry.group.name }}</span>
            <button
              type="button"
              class="bd-group-toggle"
              @click="toggleGroupSelection(entry.chapters)"
            >
              {{ isGroupFullySelected(entry.chapters) ? '取消本课' : '全选本课' }}
            </button>
          </div>
          <div
            v-for="ch in entry.chapters"
            :key="`${entry.group.id}/${ch.id}`"
            class="bd-row"
            :class="{ on: selectedSet.has(ch.id), disabled: !isSelectable(ch) }"
            :title="rawTooltip(ch)"
            @click="toggleChapter(ch)"
          >
            <el-checkbox
              :model-value="selectedSet.has(ch.id)"
              :disabled="!isSelectable(ch) || busy"
              @click.stop
              @change="toggleChapter(ch)"
            />
            <AppIcon :name="ch.summary ? 'presentation' : 'file'" :size="14" class="bd-ico" />
            <span class="bd-name">{{ chapterName(ch) }}</span>
            <span v-if="isRunning(ch)" class="chip chip--warn">运行中</span>
            <span v-else-if="!ch.summary" class="chip chip--outline">未生成</span>
            <span v-else class="chip chip--outline num">{{ ch.summary.pages }} 页</span>
            <span v-if="ch.summary && (ch.summary.artifacts.knowledgeVideos ?? 0) > 0" class="chip chip--ok num">
              微课 {{ ch.summary.artifacts.knowledgeVideos }}段
            </span>
          </div>
        </div>
      </div>
    </div>

    <template #footer>
      <div class="bd-footer">
        <div class="bd-move">
          <el-select
            v-model="moveTarget"
            size="small"
            placeholder="移动到课程…"
            :disabled="busy"
            class="bd-move-select"
          >
            <el-option v-for="opt in moveOptions" :key="opt.value" :label="opt.label" :value="opt.value" />
          </el-select>
          <el-button
            size="small"
            type="primary"
            :loading="moving"
            :disabled="!selectedChapters.length || !moveTarget || busy"
            @click="runBatchMove"
          >
            <AppIcon name="folder" :size="13" /> 移动到课程
          </el-button>
        </div>
        <div class="bd-foot-right">
          <el-dropdown
            trigger="click"
            :disabled="!deletableSelected.length || busy"
            @command="(cmd: string) => runBatchGenerate(cmd as 'notes' | 'full')"
          >
            <el-button
              size="small"
              type="primary"
              plain
              :loading="generating"
              :disabled="!deletableSelected.length || busy"
              :title="selectedChapters.length && !deletableSelected.length ? '所选章节正在运行任务，暂不可批量生成' : '对已选章节批量排队生成讲稿或视频'"
            >
              <AppIcon name="wand" :size="13" />
              {{ deletableSelected.length ? `批量生成（${deletableSelected.length}）` : '批量生成' }}
              <AppIcon name="chevron-down" :size="12" style="margin-left: 3px" />
            </el-button>
            <template #dropdown>
              <el-dropdown-menu>
                <el-dropdown-item command="notes">生成讲稿 · 计费</el-dropdown-item>
                <el-dropdown-item command="full">一键生成到视频 · 计费</el-dropdown-item>
              </el-dropdown-menu>
            </template>
          </el-dropdown>
          <el-button
            size="small"
            type="danger"
            plain
            :loading="deleting"
            :disabled="!deletableSelected.length || busy"
            :title="selectedChapters.length && !deletableSelected.length ? '所选课件正在运行任务，暂不可删除' : undefined"
            @click="confirmBatchDelete"
          >
            <AppIcon name="trash" :size="13" />
            {{ deletableSelected.length ? `删除所选（${deletableSelected.length}）` : '删除所选' }}
          </el-button>
          <el-button size="small" :disabled="busy" @click="emit('update:modelValue', false)">关闭</el-button>
        </div>
      </div>
    </template>
  </el-dialog>
</template>

<style scoped>
.bd {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.bd-bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px 10px;
}

.seg {
  display: inline-flex;
  align-items: center;
  padding: 2px;
  border: 1px solid var(--border);
  border-radius: var(--r-btn);
  background: var(--bg-app);
}

.seg button {
  max-width: 160px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  padding: 3px 10px;
  border: 0;
  border-radius: var(--r-chip);
  background: transparent;
  color: var(--text-2);
  font-size: var(--fs-xs);
  font-weight: 500;
  line-height: 18px;
  cursor: pointer;
}

.seg button.on {
  background: var(--bg-surface);
  color: var(--accent);
  font-weight: 600;
  box-shadow: var(--shadow-1);
}

.bd-search {
  flex: 1;
  min-width: 160px;
}

.bd-ops {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.bd-ops-left {
  display: inline-flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 2px;
}

.bd-ops-left .el-button + .el-button {
  margin-left: 0;
}

.bd-stat {
  color: var(--text-2);
  font-size: var(--fs-xs);
  white-space: nowrap;
}

.bd-list {
  max-height: 340px;
  overflow: auto;
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 8px;
  border: 1px solid var(--border);
  border-radius: var(--r-panel);
  background: var(--bg-app);
}

.bd-empty {
  padding: 32px 12px;
  text-align: center;
  border: 1px dashed var(--border);
  border-radius: var(--r-panel);
}

.bd-group {
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.bd-group-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 2px 4px;
}

.bd-group-name {
  color: var(--text-3);
  font-size: var(--fs-xs);
  font-weight: 700;
}

.bd-group-toggle {
  padding: 1px 6px;
  border: 0;
  border-radius: var(--r-chip);
  background: transparent;
  color: var(--accent);
  font-size: var(--fs-xs);
  cursor: pointer;
}

.bd-group-toggle:hover {
  background: var(--accent-weak);
}

.bd-row {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 7px 10px;
  border: 1px solid var(--border);
  border-radius: var(--r-panel);
  background: var(--bg-surface);
  cursor: pointer;
  transition: border-color var(--dur-fast), background-color var(--dur-fast);
}

.bd-row:hover:not(.disabled) {
  border-color: var(--border-strong);
}

.bd-row.on {
  border-color: color-mix(in srgb, var(--accent) 44%, var(--border));
  background: color-mix(in srgb, var(--accent-weak) 55%, var(--bg-surface));
}

.bd-row.disabled {
  opacity: 0.55;
  cursor: not-allowed;
}

.bd-ico {
  flex: 0 0 auto;
  color: var(--text-3);
}

.bd-name {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--text-1);
  font-size: var(--fs-sm);
  font-weight: 500;
}

.bd-footer {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  width: 100%;
}

.bd-move {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
}

.bd-move-select {
  width: 152px;
}

.bd-foot-right {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  margin-left: auto;
}

.bd-foot-right .el-button + .el-button {
  margin-left: 0;
}

.muted {
  color: var(--text-3);
}
</style>
