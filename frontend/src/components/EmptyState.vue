<script setup lang="ts">
/** 空状态：简洁图标徽章 + 标题 + 提示 + 动作按钮。 */
import AppIcon from '@/components/AppIcon.vue'

withDefaults(defineProps<{ icon?: string; title: string; hint?: string }>(), { icon: 'sparkles' })
</script>

<template>
  <div class="empty">
    <span class="icon"><AppIcon :name="icon" :size="22" /></span>
    <h3>{{ title }}</h3>
    <p v-if="hint">{{ hint }}</p>
    <div v-if="$slots.default" class="actions"><slot /></div>
  </div>
</template>

<style scoped>
.empty {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 8px;
  height: 100%;
  min-height: 280px;
  padding: 56px 24px;
  text-align: center;
}

.icon {
  width: 48px;
  height: 48px;
  display: grid;
  place-items: center;
  border-radius: var(--r-card);
  border: 1px solid var(--border);
  background: var(--bg-surface);
  color: var(--text-3);
  box-shadow: var(--shadow-1);
  margin-bottom: 4px;
}

h3 {
  font-size: var(--fs-lg);
  color: var(--text-1);
}

p {
  margin: 0;
  color: var(--text-3);
  font-size: var(--fs-md);
  max-width: 46ch;
  line-height: 1.65;
}

.actions {
  display: flex;
  gap: 8px;
  margin-top: 10px;
}
</style>
