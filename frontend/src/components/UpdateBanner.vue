<script setup lang="ts">
/**
 * 顶部全局更新提示横幅：检测到新版本、后台下载中、下载就绪待安装时自动显示在标题栏正下方，
 * 一眼可见但不遮挡正在编辑的讲义或课件；收起后顶栏按钮与设置红点仍保持提醒。
 */
import { computed } from 'vue'

import AppIcon from '@/components/AppIcon.vue'
import { useLiveStore } from '@/stores/live'
import { useUpdaterStore } from '@/stores/updater'

const updater = useUpdaterStore()
const live = useLiveStore()

const hasRunningJobs = computed(() => live.runningJobs.length > 0)

function onReadyAction() {
  updater.requestInstall()
}
</script>

<template>
  <Transition name="upd-slide">
    <div v-if="updater.showBanner" class="upd-banner" :class="`is-${updater.status}`" role="status" aria-live="polite">
      <div class="upd-left">
        <span v-if="updater.status === 'available'" class="upd-pulse" aria-hidden="true" />
        <AppIcon v-else-if="updater.status === 'downloading'" name="loader" :size="14" class="upd-ico spin" />
        <AppIcon v-else name="circle-check" :size="15" class="upd-ico" />

        <template v-if="updater.status === 'available'">
          <strong class="upd-title">发现新版本 v{{ updater.version }}</strong>
          <span class="upd-ver-tag">当前 v{{ updater.currentVersion }}</span>
          <span class="upd-desc">{{ updater.shortNote }}</span>
        </template>

        <template v-else-if="updater.status === 'downloading'">
          <strong class="upd-title">正在后台下载 Lectio v{{ updater.version }}</strong>
          <span class="upd-bar" aria-hidden="true">
            <span class="upd-bar-fill" :style="{ width: `${Math.min(100, Math.max(updater.percent > 0 ? 4 : 0, updater.percent))}%` }" />
          </span>
          <span class="upd-pct num">{{ updater.percent }}%</span>
          <span class="upd-desc">下载期间可继续正常备课</span>
        </template>

        <template v-else>
          <strong class="upd-title">新版本 v{{ updater.version }} 已下载就绪</strong>
          <span class="upd-desc">
            {{
              hasRunningJobs
                ? `当前有 ${live.runningJobs.length} 个任务在运行，建议完成后再重启升级`
                : '重启后约 3～5 秒完成覆盖升级，本地课程与密钥完整保留'
            }}
          </span>
        </template>
      </div>

      <div class="upd-actions">
        <template v-if="updater.status === 'available'">
          <el-button size="small" text @click="updater.dialogOpen = true">查看详情</el-button>
          <el-button size="small" type="primary" @click="updater.startDownload">
            <AppIcon name="download" :size="12" style="margin-right: 4px" /> 立即下载更新
          </el-button>
          <button
            type="button"
            class="upd-close"
            title="本次先收起（顶栏仍保留更新入口）"
            aria-label="收起更新横幅"
            @click="updater.dismissBanner"
          >
            <AppIcon name="x" :size="14" />
          </button>
        </template>

        <template v-else-if="updater.status === 'downloading'">
          <el-button size="small" plain @click="updater.dialogOpen = true">查看进度</el-button>
          <button type="button" class="upd-close" title="收起横幅，继续后台下载" aria-label="收起更新横幅" @click="updater.dismissBanner">
            <AppIcon name="x" :size="14" />
          </button>
        </template>

        <template v-else>
          <el-button size="small" text :disabled="updater.status === 'installing'" @click="updater.dismissBanner">稍后</el-button>
          <el-button
            size="small"
            type="primary"
            :loading="updater.status === 'installing'"
            @click="onReadyAction"
          >
            <AppIcon v-if="updater.status !== 'installing'" name="rocket" :size="12" style="margin-right: 4px" />
            {{
              updater.status === 'installing'
                ? '正在重启安装…'
                : hasRunningJobs
                  ? '查看并安装'
                  : '立即重启安装'
            }}
          </el-button>
        </template>
      </div>
    </div>
  </Transition>
</template>

<style scoped>
.upd-banner {
  flex: 0 0 auto;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 7px 14px;
  border-bottom: 1px solid color-mix(in srgb, var(--accent) 30%, var(--border));
  background: linear-gradient(
    90deg,
    color-mix(in srgb, var(--accent) 13%, var(--bg-surface)) 0%,
    color-mix(in srgb, var(--accent) 6%, var(--bg-surface)) 100%
  );
  color: var(--text-1);
  font-size: var(--fs-sm);
}

.upd-banner.is-ready,
.upd-banner.is-installing {
  border-bottom-color: color-mix(in srgb, var(--ok) 36%, var(--border));
  background: linear-gradient(
    90deg,
    color-mix(in srgb, var(--ok) 15%, var(--bg-surface)) 0%,
    color-mix(in srgb, var(--ok) 7%, var(--bg-surface)) 100%
  );
}

.upd-left {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
  flex: 1;
}

.upd-pulse {
  width: 8px;
  height: 8px;
  flex: 0 0 auto;
  border-radius: 50%;
  background: var(--accent);
  box-shadow: 0 0 0 0 color-mix(in srgb, var(--accent) 55%, transparent);
  animation: upd-ping 1.8s ease-out infinite;
}

@keyframes upd-ping {
  0% {
    box-shadow: 0 0 0 0 color-mix(in srgb, var(--accent) 55%, transparent);
  }
  70% {
    box-shadow: 0 0 0 6px color-mix(in srgb, var(--accent) 0%, transparent);
  }
  100% {
    box-shadow: 0 0 0 0 color-mix(in srgb, var(--accent) 0%, transparent);
  }
}

.upd-ico {
  flex: 0 0 auto;
  color: var(--accent);
}

.upd-banner.is-ready .upd-ico,
.upd-banner.is-installing .upd-ico {
  color: var(--ok);
}

.upd-title {
  flex: 0 0 auto;
  font-size: var(--fs-sm);
  font-weight: 650;
  color: var(--text-1);
}

.upd-ver-tag {
  flex: 0 0 auto;
  padding: 1px 7px;
  border-radius: 999px;
  background: color-mix(in srgb, var(--text-1) 7%, transparent);
  color: var(--text-2);
  font-family: var(--font-mono, ui-monospace, monospace);
  font-size: var(--fs-xs);
}

.upd-desc {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--text-2);
  font-size: var(--fs-xs);
}

.upd-bar {
  display: block;
  width: 110px;
  height: 6px;
  flex: 0 0 auto;
  border-radius: 999px;
  background: color-mix(in srgb, var(--text-1) 12%, transparent);
  overflow: hidden;
}

.upd-bar-fill {
  display: block;
  height: 100%;
  border-radius: 999px;
  background: var(--accent);
  transition: width 0.2s ease;
}

.upd-pct {
  flex: 0 0 auto;
  font-size: var(--fs-xs);
  font-weight: 600;
  color: var(--accent);
}

.upd-actions {
  display: flex;
  align-items: center;
  gap: 6px;
  flex: 0 0 auto;
}

.upd-close {
  width: 24px;
  height: 24px;
  display: grid;
  place-items: center;
  border: 0;
  border-radius: var(--r-btn);
  background: transparent;
  color: var(--text-3);
  cursor: pointer;
  transition: background-color var(--dur-fast), color var(--dur-fast);
}

.upd-close:hover {
  background: color-mix(in srgb, var(--text-1) 8%, transparent);
  color: var(--text-1);
}

.upd-slide-enter-active,
.upd-slide-leave-active {
  transition: opacity 0.18s ease, transform 0.18s ease;
}

.upd-slide-enter-from,
.upd-slide-leave-to {
  opacity: 0;
  transform: translateY(-6px);
}
</style>
