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
  <div class="stat" :class="`tone-${deltaTone}`">
    <div class="top">
      <span v-if="icon" class="icon-chip"><AppIcon :name="icon" :size="13" /></span>
      <span class="label">{{ label }}</span>
    </div>
    <div class="value num">
      {{ value }}<small v-if="unit">{{ unit }}</small>
    </div>
    <div v-if="delta || sub || points" class="bottom">
      <span v-if="delta" class="delta" :class="`delta--${deltaTone}`">{{ delta }}</span>
      <span v-if="sub" class="sub" :title="sub">{{ sub }}</span>
      <svg v-if="points" class="spark" viewBox="0 0 92 26" preserveAspectRatio="none">
        <polyline :points="points" fill="none" stroke="var(--accent)" stroke-width="1.6" />
      </svg>
    </div>
  </div>
</template>

<style scoped>
.stat {
  position: relative;
  padding: 18px 14px;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  text-align: center;
  overflow: hidden;
  border: 0;
  background: transparent;
}

.top {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 6px;
}

.label {
  color: var(--text-3);
  font-size: var(--fs-xs);
  font-weight: 500;
}

.icon-chip {
  color: var(--text-3);
  display: inline-flex;
  align-items: center;
}

.value {
  margin-top: 8px;
  font-family: var(--font-serif);
  font-size: 26px;
  font-weight: 600;
  letter-spacing: -0.02em;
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
  justify-content: center;
  gap: 8px;
  margin-top: 6px;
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
