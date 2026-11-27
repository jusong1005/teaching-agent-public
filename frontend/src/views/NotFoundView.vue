<script setup lang="ts">
/** 404：一屏只说一件事（学 AnythingLLM / Linear 的空状态处理）。 */
import { useRouter } from 'vue-router'

import AppIcon from '@/components/AppIcon.vue'
import EmptyState from '@/components/EmptyState.vue'

const router = useRouter()
</script>

<template>
  <div class="not-found">
    <div class="nf-card card">
      <div class="nf-code mono">404</div>
      <EmptyState
        icon="compass"
        title="页面不存在"
        hint="请确认访问地址是否正确，或返回课程列表与初始设置继续使用。"
      >
        <el-button @click="router.push('/courses')">
          <AppIcon name="library" :size="14" />
          <span>返回课程</span>
        </el-button>
        <el-button type="primary" @click="router.push('/setup')">
          <AppIcon name="rocket" :size="14" />
          <span>初始设置</span>
        </el-button>
      </EmptyState>
    </div>
  </div>
</template>

<style scoped>
.not-found {
  flex: 1;
  min-height: 0;
  display: grid;
  place-items: center;
  padding: var(--sp-5);
  background: radial-gradient(circle at 50% 42%, var(--accent-weak), transparent 64%);
}

.nf-card {
  width: min(500px, 100%);
  padding-top: var(--sp-6);
  display: flex;
  flex-direction: column;
  align-items: center;
  border-radius: var(--r-card);
  border-top: 3px solid var(--accent-fill);
  box-shadow: var(--shadow-2);
}

.nf-code {
  padding: 3px 12px;
  border-radius: var(--r-pill);
  background: var(--accent-weak);
  border: 1px solid color-mix(in srgb, var(--accent) 26%, transparent);
  color: var(--accent);
  font-size: var(--fs-xs);
  font-weight: 700;
  letter-spacing: 0.1em;
}

.nf-card :deep(.empty) {
  height: auto;
  min-height: 0;
  padding: var(--sp-4) var(--sp-5) var(--sp-6);
}

.nf-card :deep(.actions) {
  flex-wrap: wrap;
  justify-content: center;
}

.nf-card :deep(.el-button + .el-button) {
  margin-left: 0;
}

.nf-card :deep(.el-button > span) {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}
</style>
