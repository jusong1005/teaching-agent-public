<script setup lang="ts">
/**
 * 桌面冷启动柔和过渡屏：窗口先秒开、Python 后端并行拉起期间展示，
 * 后端就绪后立刻淡出进入完整工作台，避免双击图标后几秒无响应。
 */
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'

const elapsed = ref(0)
let timer: number | undefined

onMounted(() => {
  timer = window.setInterval(() => {
    elapsed.value += 1
  }, 1000)
})

onBeforeUnmount(() => {
  if (timer) window.clearInterval(timer)
})

const hint = computed(() => {
  if (elapsed.value >= 12) return '首次启动可能受系统安全扫描影响，请稍候…'
  if (elapsed.value >= 4) return '正在加载内置运行环境，马上就好…'
  return '正在启动本机教学服务…'
})
</script>

<template>
  <div class="boot-stage" role="status" aria-live="polite">
    <div class="boot-card">
      <div class="boot-logo-wrap">
        <img src="/logo.png" alt="Lectio" class="boot-logo" />
      </div>
      <h2 class="boot-name">Lectio</h2>
      <p class="boot-hint">{{ hint }}</p>
      <div class="boot-bar" aria-hidden="true">
        <div class="boot-bar-fill" />
      </div>
    </div>
  </div>
</template>

<style scoped>
.boot-stage {
  width: 100%;
  height: 100%;
  display: grid;
  place-items: center;
  background: var(--bg-canvas);
  user-select: none;
}

.boot-card {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 10px;
  padding: 28px 36px;
}

.boot-logo-wrap {
  width: 60px;
  height: 60px;
  display: grid;
  place-items: center;
  border-radius: 16px;
  background: var(--bg-surface);
  border: 1px solid var(--border);
  box-shadow: var(--shadow-1);
}

.boot-logo {
  width: 44px;
  height: 44px;
  border-radius: 10px;
  object-fit: contain;
}

.boot-name {
  margin: 4px 0 0;
  font-size: 18px;
  font-weight: 700;
  letter-spacing: -0.01em;
  color: var(--text-1);
}

.boot-hint {
  margin: 0;
  font-size: var(--fs-sm);
  color: var(--text-3);
}

.boot-bar {
  margin-top: 8px;
  width: 180px;
  height: 4px;
  border-radius: 999px;
  background: color-mix(in srgb, var(--text-1) 10%, transparent);
  overflow: hidden;
  position: relative;
}

.boot-bar-fill {
  position: absolute;
  inset: 0 auto 0 0;
  width: 42%;
  border-radius: 999px;
  background: var(--accent);
  animation: boot-slide 1.25s cubic-bezier(0.4, 0, 0.2, 1) infinite;
}

@keyframes boot-slide {
  0% {
    transform: translateX(-110%);
  }
  100% {
    transform: translateX(350%);
  }
}
</style>
