<script setup lang="ts">
/** 「实际 vs 目标」横条：超标自动变色。 */
import { computed } from 'vue'

const props = withDefaults(
  defineProps<{
    label: string
    value: number
    target?: number
    valueText?: string
    marker?: number
    unit?: string
  }>(),
  { unit: '' },
)

const percent = computed(() => {
  if (!props.target) return props.value
  return Math.round((props.value / props.target) * 100)
})

const markerPos = computed(() => {
  if (props.marker !== undefined) return props.marker
  return 100
})

const tone = computed(() => {
  const p = percent.value
  if (p > 120) return 'danger'
  if (p > 110) return 'warn'
  if (p < 70) return 'warn'
  return 'ok'
})
</script>

<template>
  <div class="row">
    <span class="label" :title="label">{{ label }}</span>
    <span class="track">
      <i class="fill" :class="`fill--${tone}`" :style="{ width: `${Math.min(percent, 100)}%` }" />
      <u v-if="target" class="marker" :style="{ left: `${markerPos}%` }" />
    </span>
    <span class="value num" data-check="value">{{ valueText ?? `${value}${unit}` }}</span>
    <span class="pct num" :class="`pct--${tone}`">{{ percent }}%</span>
  </div>
</template>

<style scoped>
.row {
  display: flex;
  align-items: center;
  gap: 14px;
  padding: 10px 0;
  border-bottom: 1px solid var(--border);
}

.row:last-child {
  border-bottom: 0;
}

.label {
  flex: 0 1 auto;
  min-width: 84px;
  max-width: 46%;
  font-size: var(--fs-md);
  font-weight: 600;
  color: var(--text-1);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.track {
  position: relative;
  flex: 1;
  height: 7px;
  border-radius: 999px;
  background: var(--bg-subtle);
  overflow: hidden;
}

.fill {
  position: absolute;
  inset: 0 auto 0 0;
  border-radius: 999px;
  background: var(--ok-fill);
  transition: width 260ms var(--ease);
}

.fill--warn {
  background: var(--warn-fill);
}
.fill--danger {
  background: var(--danger-fill);
}

.marker {
  position: absolute;
  top: -2px;
  bottom: -2px;
  width: 2px;
  background: var(--text-1);
  opacity: 0.28;
  border-radius: 1px;
}

.value {
  min-width: 104px;
  white-space: nowrap;
  text-align: right;
  font-size: var(--fs-sm);
  color: var(--text-2);
  flex: 0 0 auto;
}

.pct {
  width: 46px;
  text-align: right;
  font-size: var(--fs-sm);
  font-weight: 700;
  flex: 0 0 auto;
}

.pct--ok {
  color: var(--ok);
}
.pct--warn {
  color: var(--warn);
}
.pct--danger {
  color: var(--danger);
}
</style>
