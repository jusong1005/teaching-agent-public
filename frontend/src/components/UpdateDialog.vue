<script setup lang="ts">
import { computed } from 'vue'

import AppIcon from '@/components/AppIcon.vue'
import { useLiveStore } from '@/stores/live'
import { useUpdaterStore } from '@/stores/updater'

const updater = useUpdaterStore()
const live = useLiveStore()

function formatMb(bytes: number): string {
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`
}

const formattedDate = computed(() => {
  const raw = updater.pubDate
  if (!raw) return ''
  const d = new Date(raw)
  if (Number.isNaN(d.getTime())) return raw.slice(0, 10)
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`
})

const progressLabel = computed(() => {
  const done = formatMb(updater.downloadedBytes)
  if (updater.totalBytes && updater.totalBytes > 0) {
    return `${done} / ${formatMb(updater.totalBytes)}（${updater.percent}%）`
  }
  return `已下载 ${done}`
})

const runningCount = computed(() => live.runningJobs.length)
</script>

<template>
  <el-dialog
    v-model="updater.dialogOpen"
    title="软件更新"
    width="520px"
    align-center
    :close-on-click-modal="updater.status !== 'installing'"
    :show-close="updater.status !== 'installing'"
  >
    <div class="upd-body">
      <div class="upd-head">
        <div class="upd-ver-row">
          <span class="ver-pill old">v{{ updater.currentVersion }}</span>
          <AppIcon name="arrow-right" :size="14" class="ver-arrow" />
          <span class="ver-pill next">v{{ updater.version }}</span>
          <span v-if="formattedDate" class="upd-date">发布于 {{ formattedDate }}</span>
        </div>
        <p class="upd-sub">覆盖升级仅更新程序本体，本地课程、课件、微课视频与 API Key 配置完整保留。</p>
      </div>

      <div v-if="updater.notes" class="upd-notes">
        <div class="notes-title">更新说明</div>
        <pre class="notes-content">{{ updater.notes }}</pre>
      </div>

      <div v-if="updater.status === 'downloading'" class="upd-progress-box">
        <div class="prog-meta">
          <span>正在后台下载安装包…</span>
          <span class="mono">{{ progressLabel }}</span>
        </div>
        <div class="prog-track">
          <div class="prog-fill" :style="{ width: `${Math.max(4, updater.percent)}%` }" />
        </div>
        <p class="prog-hint">下载期间可关闭此窗口继续备课，下载完成后在顶部栏点击即可安装。</p>
      </div>

      <div v-else-if="updater.status === 'ready' || updater.status === 'installing'" class="upd-ready-box">
        <div class="ready-banner">
          <AppIcon name="circle-check" :size="15" />
          <span>安装包已下载并通过签名校验，重启后约 3～5 秒完成覆盖升级。</span>
        </div>
        <div v-if="runningCount > 0" class="job-warn">
          <AppIcon name="triangle-alert" :size="15" />
          <span>
            当前有 <b>{{ runningCount }}</b> 个生成任务正在运行。立即重启会中断任务（已完成页面会保留在缓存中），建议等任务完成后再安装。
          </span>
        </div>
      </div>

      <div v-if="updater.error" class="upd-error">
        <AppIcon name="circle-alert" :size="14" />
        <span>{{ updater.error }}</span>
      </div>
    </div>

    <template #footer>
      <div class="upd-foot">
        <button type="button" class="ext-link" @click="updater.openReleasesPage">
          <AppIcon name="external-link" :size="13" />
          <span>浏览器打开下载页</span>
        </button>

        <div class="foot-actions">
          <template v-if="updater.status === 'available'">
            <el-button size="small" text @click="updater.skipCurrentVersion">跳过此版本</el-button>
            <el-button size="small" @click="updater.dialogOpen = false">稍后</el-button>
            <el-button size="small" type="primary" @click="updater.startDownload">
              <AppIcon name="download" :size="13" style="margin-right: 4px" /> 立即下载更新
            </el-button>
          </template>

          <template v-else-if="updater.status === 'downloading'">
            <el-button size="small" @click="updater.dialogOpen = false">后台继续下载</el-button>
          </template>

          <template v-else-if="updater.status === 'ready' || updater.status === 'installing'">
            <el-button
              size="small"
              :disabled="updater.status === 'installing'"
              @click="updater.dialogOpen = false"
            >
              稍后安装
            </el-button>
            <el-button
              size="small"
              type="primary"
              :loading="updater.status === 'installing'"
              @click="updater.startInstall"
            >
              <AppIcon v-if="updater.status !== 'installing'" name="rocket" :size="13" style="margin-right: 4px" />
              {{ runningCount > 0 ? '仍然重启并安装' : '立即重启并安装' }}
            </el-button>
          </template>
        </div>
      </div>
    </template>
  </el-dialog>
</template>

<style scoped>
.upd-body {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.upd-head {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.upd-ver-row {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.ver-pill {
  padding: 2px 8px;
  border-radius: var(--r-chip);
  font-family: var(--font-mono);
  font-size: var(--fs-xs);
  font-weight: 600;
}

.ver-pill.old {
  background: var(--bg-subtle);
  color: var(--text-2);
}

.ver-pill.next {
  background: var(--accent-weak);
  color: var(--accent);
  border: 1px solid var(--accent-soft);
}

.ver-arrow {
  color: var(--text-3);
}

.upd-date {
  margin-left: auto;
  font-size: var(--fs-xs);
  color: var(--text-3);
}

.upd-sub {
  margin: 0;
  font-size: var(--fs-sm);
  color: var(--text-2);
  line-height: 1.5;
}

.upd-notes {
  border: 1px solid var(--border);
  border-radius: var(--r-input);
  background: var(--bg-elevated);
  padding: 10px 12px;
}

.notes-title {
  font-size: var(--fs-xs);
  font-weight: 600;
  color: var(--text-2);
  margin-bottom: 6px;
}

.notes-content {
  margin: 0;
  max-height: 220px;
  overflow-y: auto;
  white-space: pre-wrap;
  word-break: break-word;
  font-family: inherit;
  font-size: var(--fs-sm);
  line-height: 1.6;
  color: var(--text-1);
}

.upd-progress-box {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 12px;
  border-radius: var(--r-input);
  background: var(--bg-elevated);
  border: 1px solid var(--border);
}

.prog-meta {
  display: flex;
  justify-content: space-between;
  align-items: center;
  font-size: var(--fs-xs);
  color: var(--text-2);
}

.prog-track {
  height: 6px;
  border-radius: 999px;
  background: var(--bg-sunken);
  overflow: hidden;
}

.prog-fill {
  height: 100%;
  border-radius: 999px;
  background: var(--accent);
  transition: width 0.2s ease;
}

.prog-hint {
  margin: 0;
  font-size: var(--fs-xs);
  color: var(--text-3);
}

.upd-ready-box {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.ready-banner {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 10px 12px;
  border-radius: var(--r-input);
  background: var(--ok-weak);
  color: var(--ok);
  font-size: var(--fs-sm);
}

.job-warn {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  padding: 10px 12px;
  border-radius: var(--r-input);
  background: var(--warn-weak);
  color: var(--warn);
  font-size: var(--fs-xs);
  line-height: 1.5;
}

.upd-error {
  display: flex;
  align-items: flex-start;
  gap: 6px;
  padding: 8px 10px;
  border-radius: var(--r-input);
  background: var(--danger-weak);
  color: var(--danger);
  font-size: var(--fs-xs);
  word-break: break-word;
}

.upd-foot {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  width: 100%;
}

.ext-link {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 0;
  border: 0;
  background: none;
  color: var(--text-3);
  font-size: var(--fs-xs);
  cursor: pointer;
}

.ext-link:hover {
  color: var(--text-1);
}

.foot-actions {
  display: flex;
  align-items: center;
  gap: 8px;
}
</style>
