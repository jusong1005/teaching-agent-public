<script setup lang="ts">
/** 统计卡：顶部松石青/状态微装饰线 + 图标徽章 + 大号等宽数字。 */
import { computed } from 'vue'

import AppIcon from '@/components/AppIcon.vue'

const props = withDefaults(
  defineProps<{
    label: string
    value: string | number
    unit?: string
    delta?: string
    deltaTone?: 'ok' | 'warn' | 'danger' | 'muted'
    sub?: string
    icon?: string
    spark?: number[]
  }>(),
  { deltaTone: 'muted', spark: () => [] },
)

const points = computed(() => {
  const data = props.spark
  if (data.length < 2) return ''
  const max = Math.max(...data)
  const min = Math.min(...data)
  const span = max - min || 1
  const w = 92
  const h = 26
  return data
    .map((v, i) => {
      const x = (i / (data.length - 1)) * w
      const y = h - ((v - min) / span) * (h - 4) - 2
      return `${x.toFixed(1)},${y.toFixed(1)}`
    })
    .join(' ')
})
</script>

<template>
  <div class="stat card" :class="`tone-${deltaTone}`">
    <div class="top">
      <span class="label">{{ label }}</span>
      <span v-if="icon" class="icon-chip"><AppIcon :name="icon" :size="14" /></span>
    </div>
    <div class="value num">
      {{ value }}<small v-if="unit">{{ unit }}</small>
    </div>
    <div v-if="delta || sub || points" class="bottom">
      <span v-if="delta" class="delta" :class="`delta--${deltaTone}`">{{ delta }}</span>
      <span v-if="sub" class="sub" :title="sub">{{ sub }}</span>
      <span class="spacer" />
      <svg v-if="points" class="spark" viewBox="0 0 92 26" preserveAspectRatio="none">
        <polyline :points="points" fill="none" stroke="var(--accent)" stroke-width="1.6" />
      </svg>
    </div>
  </div>
</template>

<style scoped>
.stat {
  position: relative;
  padding: 15px 17px;
  display: flex;
  flex-direction: column;
  justify-content: flex-start;
  overflow: hidden;
  transition: border-color var(--dur-fast), transform var(--dur-fast);
}

.stat::before {
  content: '';
  position: absolute;
  left: 0;
  right: 0;
  top: 0;
  height: 2px;
  background: color-mix(in srgb, var(--accent) 32%, transparent);
}

.stat.tone-ok::before {
  background: var(--ok-fill);
}
.stat.tone-warn::before {
  background: var(--warn-fill);
}
.stat.tone-danger::before {
  background: var(--danger-fill);
}

.stat:hover {
  border-color: var(--border-strong);
}

.top {
  display: flex;
  align-items: center;
  gap: 8px;
}

.label {
  color: var(--text-3);
  font-size: var(--fs-sm);
  font-weight: 600;
}

.icon-chip {
  margin-left: auto;
  width: 28px;
  height: 28px;
  display: grid;
  place-items: center;
  border-radius: var(--r-btn);
  background: var(--accent-weak);
  color: var(--accent);
}

.value {
  margin-top: 8px;
  font-size: var(--fs-2xl);
  font-weight: 700;
  letter-spacing: -0.025em;
  line-height: 1.15;
  color: var(--text-1);
}

.value small {
  margin-left: 3px;
  font-size: var(--fs-base);
  font-weight: 600;
  color: var(--text-3);
}

.bottom {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-top: 8px;
  min-height: 22px;
  flex-wrap: nowrap;
  overflow: hidden;
}

.delta {
  font-size: var(--fs-xs);
  font-weight: 600;
  white-space: nowrap;
  flex: 0 0 auto;
}

.delta--ok {
  color: var(--ok);
}
.delta--warn {
  color: var(--warn);
}
.delta--danger {
  color: var(--danger);
}
.delta--muted {
  color: var(--text-3);
}

.sub {
  font-size: var(--fs-xs);
  color: var(--text-3);
  min-width: 0;
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
  white-space: normal;
  line-height: 1.45;
}

.spark {
  width: 72px;
  height: 24px;
  flex: 0 0 auto;
  opacity: 0.9;
}
</style>
