<script setup lang="ts">
/** 页面骨架：可选左侧列表栏 + 一体化顶栏（标题 / 中央切换 / 右侧操作）+ 内容 + 可选底栏。 */
import MetaLine from '@/components/MetaLine.vue'

withDefaults(
  defineProps<{
    title: string
    sub?: string
    meta?: (string | number)[]
    sample?: boolean
    sideCollapsed?: boolean
    flush?: boolean
  }>(),
  { meta: () => [], sample: false, sub: '', sideCollapsed: false, flush: false },
)
</script>

<template>
  <div class="page page--shell">
    <header class="page-head" :class="{ 'has-center': Boolean($slots['head-center']) }">
      <div class="head-left">
        <slot name="head-lead" />
        <slot name="head-title">
          <h1 :title="title">{{ title }}</h1>
          <span v-if="sub" class="head-sep" aria-hidden="true">/</span>
          <span v-if="sub" class="page-sub" :title="sub">{{ sub }}</span>
        </slot>
        <span v-if="sample" class="chip chip--outline">示例数据</span>
        <MetaLine v-if="meta.length" :parts="meta" />
      </div>
      <div v-if="$slots['head-center']" class="head-center">
        <slot name="head-center" />
      </div>
      <div class="head-actions">
        <slot name="actions" />
      </div>
    </header>

    <div class="page-content">
      <aside v-if="$slots.side" class="page-side" :class="{ collapsed: sideCollapsed }" :aria-hidden="sideCollapsed || undefined">
        <slot name="side" />
      </aside>

      <div class="page-body-wrap">
        <div class="page-body" data-scroll-key="shell-body" :class="{ flush: flush || Boolean($slots.side) }">
          <slot />
        </div>

        <footer v-if="$slots.footer" class="page-foot">
          <slot name="footer" />
        </footer>
      </div>
    </div>
  </div>
</template>

<style scoped>
.page--shell {
  flex-direction: column;
  container-type: inline-size;
}

.page-content {
  flex: 1;
  min-height: 0;
  display: flex;
}

.page-head.has-center {
  display: grid;
  grid-template-columns: minmax(0, 1fr) auto minmax(0, 1fr);
  align-items: stretch;
  column-gap: var(--sp-3);
}

.page-side {
  transition: width var(--dur) var(--ease), border-color var(--dur) var(--ease), opacity var(--dur) var(--ease);
}

.page-side.collapsed {
  width: 0;
  border-right-color: transparent;
  overflow: hidden;
  opacity: 0;
  pointer-events: none;
}

.head-left {
  display: flex;
  align-items: center;
  gap: 10px;
  min-width: 0;
  flex: 1 1 auto;
}

.head-left h1 {
  flex: 0 1 auto;
  min-width: 0;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.head-center {
  flex: 0 0 auto;
  justify-self: center;
  align-self: stretch;
  display: flex;
  align-items: stretch;
  justify-content: center;
}

.head-actions {
  flex: 1 1 auto;
  justify-self: end;
  display: flex;
  align-items: center;
  justify-content: flex-end;
  gap: 8px;
  min-width: 0;
}

.head-actions :deep(.el-button + .el-button) {
  margin-left: 0;
}

.head-sep {
  flex: 0 0 auto;
  color: var(--border-strong);
  font-size: var(--fs-sm);
  user-select: none;
}

.page-sub {
  color: var(--text-3);
  font-size: var(--fs-sm);
  min-width: 0;
  max-width: 240px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

@container (max-width: 1040px) {
  .page-head.has-center {
    display: flex;
    flex-wrap: wrap;
    row-gap: 8px;
  }
  .head-center {
    order: 3;
    flex: 1 0 100%;
    justify-content: center;
  }
}
</style>
