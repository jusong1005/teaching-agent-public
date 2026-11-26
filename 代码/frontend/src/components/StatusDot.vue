<script setup lang="ts">
/** 6px 状态点：绿=完成 / 琥珀=超预算·草稿 / 红=失败 / 灰=待处理 / 蓝=进行中。 */
import { computed } from 'vue'

const props = defineProps<{ status: 'done' | 'draft' | 'failed' | 'pending' | 'running' | 'ready' | 'indexing' }>()

const color = computed(
  () =>
    ({
      done: 'var(--ok)',
      ready: 'var(--ok)',
      draft: 'var(--warn)',
      indexing: 'var(--accent)',
      running: 'var(--accent)',
      failed: 'var(--danger)',
      pending: 'var(--border-strong)',
    })[props.status],
)

const label = computed(
  () =>
    ({
      done: '已完成',
      ready: '已索引',
      draft: '草稿',
      indexing: '索引中',
      running: '进行中',
      failed: '失败',
      pending: '待处理',
    })[props.status],
)
</script>

<template>
  <span class="dot-wrap" :title="label">
    <i class="dot" :class="{ pulse: status === 'running' || status === 'indexing' }" />
    <slot />
  </span>
</template>

<style scoped>
.dot-wrap {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}

.dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: v-bind(color);
  flex: 0 0 auto;
}

.pulse {
  animation: pulse 1.4s ease-out infinite;
}

@keyframes pulse {
  0% {
    box-shadow: 0 0 0 0 color-mix(in srgb, var(--accent) 45%, transparent);
  }
  100% {
    box-shadow: 0 0 0 6px transparent;
  }
}
</style>
