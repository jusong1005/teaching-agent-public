<script setup lang="ts">
/** 内容卡片：标题 + 右侧操作 + 内容。 */
withDefaults(defineProps<{ title?: string; hint?: string; flush?: boolean }>(), { flush: false })
</script>

<template>
  <section class="card">
    <header v-if="title || $slots.actions" class="card-head">
      <h3 v-if="title">{{ title }}</h3>
      <span v-if="hint" class="hint" :title="hint">{{ hint }}</span>
      <span class="spacer" />
      <slot name="actions" />
    </header>
    <div class="card-body" :class="{ flush }">
      <slot />
    </div>
  </section>
</template>

<style scoped>
.card {
  min-width: 0;
}

.card-body {
  min-width: 0;
}

.card-body.flush {
  padding: 0;
}
</style>
