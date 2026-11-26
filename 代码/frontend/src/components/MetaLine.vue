<script setup lang="ts">
/** 「28 页 · 20,613 字 · 84:24 · $0.31」这种灰色一行元信息（学 opennotebook）。 */
import { computed } from 'vue'

const props = withDefaults(defineProps<{ parts: (string | number)[] }>(), { parts: () => [] })
/** 空串不占位：否则行尾会多出一个孤零零的分隔点 */
const shown = computed(() => props.parts.filter((p) => p !== '' && p !== null && p !== undefined))
</script>

<template>
  <div class="meta-line">
    <template v-for="(part, i) in shown" :key="i">
      <span v-if="i" class="sep">·</span>
      <span class="num">{{ part }}</span>
    </template>
    <slot />
  </div>
</template>
