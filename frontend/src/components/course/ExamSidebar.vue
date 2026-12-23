<script setup lang="ts">
/** 试卷左栏：当前课程的试卷清单（替代「章节目录」）。 */
import { ElMessageBox } from 'element-plus'

import AppIcon from '@/components/AppIcon.vue'
import type { ExamItem } from '@/api/client'

const props = defineProps<{
  exams: ExamItem[]
  selectedId: string
  creating: boolean
  loading?: boolean
}>()

const emit = defineEmits<{
  select: [examId: string]
  create: []
  delete: [exam: ExamItem]
  collapse: []
}>()

function variantStats(exam: ExamItem, v: 'A' | 'B'): { count: number; score: number } {
  const qs = exam.variants?.[v]?.questions
  if (!qs) return { count: 0, score: v === 'A' ? exam.totalScore : 0 }
  const sum = qs.reduce((acc, q) => acc + (Number(q.score) || 0), 0)
  return { count: qs.length, score: Number.isInteger(sum) ? sum : Number(sum.toFixed(1)) }
}

function statLine(exam: ExamItem): string {
  const a = variantStats(exam, 'A')
  if (exam.abMode && exam.variants?.B) {
    const b = variantStats(exam, 'B')
    return a.score === b.score && a.count === b.count
      ? `各 ${a.count} 题 · ${a.score} 分`
      : `A ${a.count}题/${a.score}分 · B ${b.count}题/${b.score}分`
  }
  return `${a.count} 题 · ${a.score} 分`
}

function abScoreMismatch(exam: ExamItem): boolean {
  if (!exam.abMode || !exam.variants?.B) return false
  return Math.abs(variantStats(exam, 'A').score - variantStats(exam, 'B').score) > 0.01
}

async function confirmDelete(exam: ExamItem) {
  try {
    await ElMessageBox.confirm(`将删除试卷「${exam.title}」，已导出文件不受影响。`, '删除试卷', {
      confirmButtonText: '删除',
      cancelButtonText: '取消',
      type: 'warning',
      confirmButtonClass: 'el-button--danger',
    })
  } catch {
    return
  }
  emit('delete', exam)
}
</script>

<template>
  <div class="es-top">
    <div class="es-top-title">
      <span class="es-heading">试卷清单</span>
      <span v-if="exams.length" class="es-count num">{{ exams.length }}</span>
    </div>
    <button
      type="button"
      class="es-collapse"
      title="收起试卷清单"
      aria-label="收起试卷清单"
      @click="emit('collapse')"
    >
      <AppIcon name="panel" :size="14" />
    </button>
  </div>

  <div class="es-new">
    <el-button
      type="primary"
      size="small"
      class="es-new-btn"
      :plain="!creating && exams.length > 0"
      @click="emit('create')"
    >
      <AppIcon name="plus" :size="13" /> 新建试卷
    </el-button>
  </div>

  <div class="es-list" role="listbox" aria-label="试卷清单">
    <div v-if="loading && !exams.length" class="es-empty muted">加载中</div>
    <div v-else-if="!exams.length" class="es-empty muted">
      暂无试卷，点击上方新建
    </div>
    <div
      v-for="exam in exams"
      :key="exam.id"
      class="es-row"
      role="option"
      :aria-selected="!creating && selectedId === exam.id"
    >
      <button
        type="button"
        class="es-item"
        :class="{ on: !creating && selectedId === exam.id }"
        @click="emit('select', exam.id)"
      >
        <span class="es-title" :title="exam.title">{{ exam.title }}</span>
        <div class="es-meta">
          <span class="chip" :class="exam.abMode ? 'chip--accent' : 'chip--outline'">
            {{ exam.abMode ? 'AB 卷' : '单卷' }}
          </span>
          <span class="es-stat num">{{ statLine(exam) }}</span>
          <span v-if="abScoreMismatch(exam)" class="chip chip--warn" title="A 卷与 B 卷总分不一致，建议调整单题分值或增删题目">分值不等</span>
        </div>
        <span class="es-time num">{{ exam.updatedAt }}</span>
      </button>
      <button
        type="button"
        class="es-del"
        title="删除试卷"
        aria-label="删除试卷"
        @click.stop="confirmDelete(exam)"
      >
        <AppIcon name="trash" :size="13" />
      </button>
    </div>
  </div>
</template>

<style scoped>
.es-top {
  flex: 0 0 auto;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  min-height: 44px;
  padding: 8px var(--sp-3) 6px 14px;
  border-bottom: 1px solid var(--border);
  background: var(--bg-elevated);
}

.es-top-title {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
}

.es-heading {
  color: var(--text-1);
  font-size: var(--fs-xs);
  font-weight: 700;
  letter-spacing: 0.04em;
  white-space: nowrap;
}

.es-count {
  padding: 0 6px;
  border-radius: var(--r-pill);
  background: var(--bg-subtle);
  color: var(--text-2);
  font-size: 11px;
  font-weight: 600;
  line-height: 17px;
}

.es-collapse {
  width: 26px;
  height: 26px;
  display: grid;
  place-items: center;
  padding: 0;
  border: 1px solid transparent;
  border-radius: var(--r-btn);
  background: transparent;
  color: var(--text-2);
  cursor: pointer;
  transition: background-color var(--dur-fast), border-color var(--dur-fast), color var(--dur-fast);
}

.es-collapse:hover {
  background: var(--bg-surface);
  border-color: var(--border);
  color: var(--text-1);
}

.es-new {
  flex: 0 0 auto;
  padding: var(--sp-2) var(--sp-3);
  border-bottom: 1px solid var(--border);
  background: var(--bg-elevated);
}

.es-new-btn {
  width: 100%;
}

.es-list {
  flex: 1;
  min-height: 0;
  overflow: auto;
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: var(--sp-2) var(--sp-2) var(--sp-3);
}

.es-empty {
  padding: 28px 12px;
  text-align: center;
  color: var(--text-3);
  font-size: var(--fs-sm);
}

.es-row {
  position: relative;
}

.es-item {
  width: 100%;
  display: flex;
  flex-direction: column;
  gap: 5px;
  padding: 9px 32px 9px 12px;
  border: 1px solid transparent;
  border-radius: var(--r-panel);
  background: transparent;
  text-align: left;
  cursor: pointer;
  transition: background-color var(--dur-fast), border-color var(--dur-fast), box-shadow var(--dur-fast);
}

.es-item:hover {
  background: var(--bg-surface);
  border-color: var(--border);
}

.es-item.on {
  background: var(--bg-surface);
  border-color: var(--border-strong);
  box-shadow: var(--shadow-1);
}

.es-title {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--text-1);
  font-size: var(--fs-md);
  font-weight: 600;
  line-height: 1.4;
}

.es-item.on .es-title {
  color: var(--text-1);
  font-weight: 700;
}

.es-meta {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
}

.es-stat {
  color: var(--text-2);
  font-size: var(--fs-xs);
}

.es-time {
  color: var(--text-3);
  font-size: 11px;
}

.es-del {
  position: absolute;
  top: 8px;
  right: 6px;
  width: 24px;
  height: 24px;
  display: grid;
  place-items: center;
  padding: 0;
  border: 1px solid transparent;
  border-radius: var(--r-chip);
  background: transparent;
  color: var(--text-3);
  cursor: pointer;
  opacity: 0;
  pointer-events: none;
  transition: opacity var(--dur-fast), background-color var(--dur-fast), color var(--dur-fast), border-color var(--dur-fast);
}

.es-row:hover .es-del,
.es-row:focus-within .es-del {
  opacity: 1;
  pointer-events: auto;
}

.es-del:hover {
  border-color: color-mix(in srgb, var(--danger) 30%, transparent);
  background: var(--danger-weak);
  color: var(--danger);
}
</style>
