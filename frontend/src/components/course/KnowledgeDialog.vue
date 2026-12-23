<script setup lang="ts">
/** 编辑一章的知识点（知识图谱里的知识点）：改名字、改说明、改页码、加空知识点、删掉、加节；
 *  「重新生成」让模型重新抽一遍（会盖掉改过的）。
 *  页码输入框里写「4-7, 9」这种（顿号、空格、波浪号也认），超出页数当场标红，不让保存。 */
import { computed, ref, watch } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'

import AppIcon from '@/components/AppIcon.vue'
import { ApiError, api, type Knowledge, type KnowledgeSection } from '@/api/client'
import { pageRanges, parsePages } from '@/lib/format'
import { runGenerateKnowledge } from '@/lib/knowledge'
import { useLiveStore } from '@/stores/live'

const props = defineProps<{
  modelValue: boolean
  chapterId: string
  knowledge: Knowledge
}>()
const emit = defineEmits<{ 'update:modelValue': [open: boolean] }>()

const live = useLiveStore()

interface PointRow {
  number: string
  title: string
  origTitle: string
  brief: string
  pages: string
}
interface SectionRow {
  number: string
  title: string
  pages: string
  points: PointRow[]
}

const rows = ref<SectionRow[]>([])
const saving = ref(false)
const dirty = ref(false)
const total = computed(() => props.knowledge.pages)
const generating = computed(() => live.knowledgeGenerating.includes(props.chapterId))
const dialogTitle = computed(() => {
  const short = (props.chapterId || '').replace(/\.(pptx?|pdf)$/i, '')
  return short ? `编辑知识点 · ${short}` : '编辑知识点'
})

function pagesInput(pages: number[]) {
  return pageRanges(pages, ', ', '-')
}

function hydrateRows() {
  rows.value = props.knowledge.sections.map((s) => ({
    number: s.number,
    title: s.title,
    pages: pagesInput(s.pages),
    points: s.points.map((p) => ({
      number: p.number,
      title: p.title,
      origTitle: p.title,
      brief: p.brief ?? '',
      pages: pagesInput(p.pages),
    })),
  }))
  dirty.value = false
}

watch(
  () => [props.modelValue, props.chapterId] as const,
  ([isOpen]) => {
    if (!isOpen) {
      dirty.value = false
      return
    }
    hydrateRows()
  },
  { immediate: true },
)

// 后台任务刷新 props.knowledge 时，若老师正在编辑（dirty=true）绝不静默覆盖未保存草稿
watch(
  () => props.knowledge,
  () => {
    if (props.modelValue && !dirty.value) hydrateRows()
  },
)

watch(
  rows,
  () => {
    if (props.modelValue) dirty.value = true
  },
  { deep: true },
)

const open = computed({
  get: () => props.modelValue,
  set: (value: boolean) => emit('update:modelValue', value),
})

function check(row: { pages: string }) {
  return parsePages(row.pages, total.value)
}

/** 第一处写错的页码（保存按钮据此禁用，底下写出来是哪一行） */
const firstError = computed(() => {
  for (const s of rows.value) {
    const e = check(s).error
    if (e) return `${s.number || s.title || '节'}：${e}`
    for (const p of s.points) {
      const pe = check(p).error
      if (pe) return `${p.title || '知识点'}：${pe}`
    }
  }
  return ''
})

const loose = computed(() => {
  const used = new Set<number>()
  for (const s of rows.value) {
    check(s).pages.forEach((n) => used.add(n))
    for (const p of s.points) check(p).pages.forEach((n) => used.add(n))
  }
  const out: number[] = []
  for (let n = 1; n <= total.value; n++) if (!used.has(n)) out.push(n)
  return out
})

function addPoint(section: SectionRow, at: number) {
  dirty.value = true
  section.points.splice(at, 0, {
    number: '',
    title: '',
    origTitle: '',
    brief: '',
    pages: '',
  })
}

function addSection() {
  dirty.value = true
  rows.value.push({ number: '', title: '', pages: '', points: [] })
}

async function removeSection(si: number) {
  const sec = rows.value[si]
  if (!sec) return
  if (sec.points.length > 0) {
    try {
      await ElMessageBox.confirm(
        `将删除「${sec.title || sec.number || '该节'}」及其下属的 ${sec.points.length} 个知识点，是否继续？`,
        '删除整节',
        { confirmButtonText: '删除', cancelButtonText: '取消', type: 'warning', confirmButtonClass: 'el-button--danger' },
      )
    } catch {
      return
    }
  }
  dirty.value = true
  rows.value.splice(si, 1)
}

function payload(): KnowledgeSection[] {
  return rows.value.map((s) => ({
    number: s.number.trim(),
    title: s.title.trim(),
    pages: check(s).pages,
    points: s.points
      .filter((p) => p.title.trim())
      .map((p) => ({
        number: p.number.trim(),
        title: p.title.trim(),
        ...(p.origTitle ? { origTitle: p.origTitle } : {}),
        brief: p.brief.trim(),
        pages: check(p).pages,
      })),
  }))
}

function message(error: unknown) {
  return error instanceof ApiError ? error.message : String(error)
}

async function save() {
  if (firstError.value) return
  saving.value = true
  try {
    live.setKnowledge(props.chapterId, await api.saveKnowledge(props.chapterId, payload()))
    open.value = false
    ElMessage.success('知识点已保存')
  } catch (error) {
    ElMessage.error(`保存失败：${message(error)}`)
  } finally {
    saving.value = false
  }
}

async function regenerate() {
  if (await runGenerateKnowledge(props.chapterId, props.knowledge)) open.value = false
}
</script>

<template>
  <el-dialog
    v-model="open"
    :title="dialogTitle"
    :close-on-click-modal="!dirty && !saving"
    width="min(840px, 94vw)"
    append-to-body
    class="kd-dialog"
  >
    <div class="kd-head">
      <span>节 / 知识点</span>
      <span>说明</span>
      <span>页码<em class="num"> / 共 {{ total }} 页</em></span>
      <span class="kd-head-op">操作</span>
    </div>

    <div class="kd-body">
      <div v-for="(s, si) in rows" :key="si" class="kd-sec">
        <div class="kd-row sec">
          <span class="sec-name">
            <el-input v-model="s.number" size="small" placeholder="节号" maxlength="12" class="sec-no" />
            <el-input v-model="s.title" size="small" placeholder="节名称" maxlength="40" />
          </span>
          <span />
          <el-input v-model="s.pages" size="small" placeholder="可空" :class="{ bad: check(s).error }" />
          <span class="ops">
            <button type="button" title="在下面加知识点" @click="addPoint(s, 0)"><AppIcon name="plus" :size="14" /></button>
            <button type="button" class="danger" title="删除这一节" @click="removeSection(si)"><AppIcon name="trash" :size="14" /></button>
          </span>
        </div>
        <div v-for="(p, pi) in s.points" :key="pi" class="kd-row pt">
          <div class="pt-name">
            <el-input v-model="p.title" size="small" placeholder="知识点名称" maxlength="40" />
          </div>
          <el-input v-model="p.brief" size="small" placeholder="一句话说明（可空）" maxlength="80" />
          <el-input v-model="p.pages" size="small" placeholder="可空" :class="{ bad: check(p).error }" />
          <span class="ops">
            <button type="button" title="在下面加知识点" @click="addPoint(s, pi + 1)"><AppIcon name="plus" :size="14" /></button>
            <button type="button" class="danger" title="删除" @click="s.points.splice(pi, 1)"><AppIcon name="x" :size="14" /></button>
          </span>
        </div>
        <button v-if="!s.points.length" type="button" class="kd-empty-pt" @click="addPoint(s, 0)">
          <AppIcon name="plus" :size="12" />
          <span>添加知识点</span>
        </button>
      </div>
      <el-button size="small" text type="primary" class="kd-add" @click="addSection">
        <AppIcon name="plus" :size="13" /> 添加节
      </el-button>
    </div>

    <div v-if="firstError" class="kd-banner kd-error" role="alert">
      <AppIcon name="circle-alert" :size="15" class="kd-banner-icon" />
      <span>{{ firstError }}</span>
    </div>
    <div v-else-if="loose.length" class="kd-banner kd-loose">
      <AppIcon name="info" :size="15" class="kd-banner-icon" />
      <span>不属于任何节或知识点：第 {{ pageRanges(loose) }} 页</span>
    </div>

    <template #footer>
      <div class="kd-foot">
        <el-button size="small" text type="primary" :loading="generating" @click="regenerate">
          {{ knowledge.source === 'auto' ? '生成知识点' : '重新生成' }}<em class="paid">计费</em>
        </el-button>
        <span class="spacer" />
        <el-button size="small" @click="open = false">取消</el-button>
        <el-button size="small" type="primary" :loading="saving" :disabled="Boolean(firstError) || generating" @click="save">保存</el-button>
      </div>
    </template>
  </el-dialog>
</template>

<style scoped>
.kd-head,
.kd-row {
  display: grid;
  grid-template-columns: minmax(0, 1.05fr) minmax(0, 1.35fr) 142px 64px;
  gap: 8px;
  align-items: center;
}

.kd-head {
  padding: 8px 19px;
  margin-bottom: 10px;
  border: 1px solid var(--border);
  border-radius: var(--r-btn);
  background: var(--bg-app);
  color: var(--text-3);
  font-size: var(--fs-xs);
  font-weight: 600;
}

.kd-head em {
  font-style: normal;
  font-weight: 500;
}

.kd-head-op {
  text-align: center;
}

.kd-body {
  max-height: min(58vh, 540px);
  overflow: auto;
  padding: 0;
}

.kd-sec {
  padding: 10px 12px;
  border: 1px solid var(--border);
  border-radius: var(--r-panel);
  background: var(--bg-elevated);
  box-shadow: var(--shadow-1);
}

.kd-sec + .kd-sec {
  margin-top: 10px;
}

.kd-row.sec {
  padding: 0 6px 9px;
  margin-bottom: 4px;
  border-bottom: 1px dashed var(--border);
}

.kd-row.pt {
  margin-top: 4px;
  padding: 4px 6px;
  border-radius: var(--r-btn);
  transition: background-color var(--dur-fast);
}

.kd-row.pt:hover {
  background: color-mix(in srgb, var(--accent-weak) 55%, var(--bg-subtle));
}

.pt-name {
  position: relative;
  padding-left: 22px;
  min-width: 0;
}

.pt-name::before {
  content: '';
  position: absolute;
  left: 9px;
  top: -10px;
  bottom: -10px;
  width: 1.5px;
  background: var(--border-strong);
  transition: background-color var(--dur-fast);
}

.kd-row.pt:nth-child(2) .pt-name::before {
  top: -8px;
}

.kd-row.pt:last-child .pt-name::before {
  bottom: 50%;
}

.pt-name::after {
  content: '';
  position: absolute;
  left: 9px;
  top: 50%;
  width: 9px;
  height: 1.5px;
  border-radius: 0 1px 1px 0;
  background: var(--border-strong);
  transition: background-color var(--dur-fast);
}

.kd-row.pt:hover .pt-name::before,
.kd-row.pt:hover .pt-name::after,
.kd-row.pt:focus-within .pt-name::before,
.kd-row.pt:focus-within .pt-name::after {
  background: var(--accent);
}

.sec-name {
  display: flex;
  gap: 6px;
  grid-column: span 2;
  min-width: 0;
}

.sec-no {
  flex: 0 0 76px;
}

.kd-row.sec :deep(.el-input__inner) {
  font-weight: 600;
}

/* 节那一行名字占了两列，页码和按钮跟着往后挪 */
.kd-row.sec > :nth-child(2) {
  display: none;
}

.kd-empty-pt {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  margin: 8px 0 2px 28px;
  padding: 4px 10px;
  border: 1px dashed var(--border-strong);
  border-radius: var(--r-chip);
  background: var(--bg-surface);
  color: var(--text-3);
  font-size: var(--fs-xs);
  cursor: pointer;
  transition: border-color var(--dur-fast), color var(--dur-fast), background-color var(--dur-fast);
}

.kd-empty-pt:hover {
  border-color: var(--accent);
  background: var(--accent-weak);
  color: var(--accent);
}

.bad :deep(.el-input__wrapper) {
  box-shadow: 0 0 0 1px var(--danger) inset;
}

.ops {
  display: flex;
  justify-content: center;
  gap: 4px;
}

.ops button {
  width: 26px;
  height: 26px;
  display: grid;
  place-items: center;
  padding: 0;
  border: 1px solid transparent;
  border-radius: var(--r-chip);
  background: transparent;
  color: var(--text-3);
  cursor: pointer;
  transition: background-color var(--dur-fast), border-color var(--dur-fast), color var(--dur-fast);
}

.ops button:hover {
  border-color: var(--border);
  background: var(--bg-surface);
  color: var(--accent);
}

.ops button.danger:hover {
  border-color: color-mix(in srgb, var(--danger) 30%, transparent);
  background: var(--danger-weak);
  color: var(--danger);
}

.kd-add {
  margin-top: 10px;
}

.kd-banner {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  margin: 12px 0 0;
  padding: 9px 12px;
  border-radius: var(--r-btn);
  font-size: var(--fs-sm);
  line-height: 1.5;
}

.kd-banner-icon {
  flex: 0 0 auto;
  margin-top: 2px;
}

.kd-error {
  border: 1px solid color-mix(in srgb, var(--danger) 32%, transparent);
  background: var(--danger-weak);
  color: var(--danger);
}

.kd-loose {
  border: 1px solid color-mix(in srgb, var(--warn) 32%, transparent);
  background: var(--warn-weak);
  color: var(--warn);
}

.kd-foot {
  display: flex;
  align-items: center;
  gap: 8px;
}

.spacer {
  flex: 1;
}

.paid {
  margin-left: 6px;
  padding: 0 5px;
  border-radius: var(--r-xs);
  background: var(--accent-weak);
  color: var(--accent);
  font-size: 10px;
  font-style: normal;
  line-height: 15px;
}
</style>
