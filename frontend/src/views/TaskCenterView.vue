<script setup lang="ts">
/** 任务中心：**真实任务驱动**（`GET /api/jobs`）。
 *
 *  这里显示的是后端真的起过的 CLI 任务：状态、进度、Token 用量、日志尾部。
 *  没有任务时给空状态——以前这一页摆的是 6 条假任务。
 *
 *  三个只能在这里看懂的产品决定（都在 `backend/jobs.py` 里落实）：
 *  1. **进度来自进程**：`pipeline.StageRunner` 每完成一页往 stderr 打 `进度 x/y`；
 *  2. **「暂停」= 停进程 + 靠逐页缓存续跑**：已完成页不会重做，再跑一次零花费；
 *  3. 任务状态落在本地库里，日志与产物都在磁盘上（`.work/jobs/<id>.log`），重启后可继续查看。
 */
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'

import AppIcon from '@/components/AppIcon.vue'
import EmptyState from '@/components/EmptyState.vue'
import MetaLine from '@/components/MetaLine.vue'
import SectionCard from '@/components/SectionCard.vue'
import ShellPage from '@/components/ShellPage.vue'
import StatCard from '@/components/StatCard.vue'
import type { JobInfo } from '@/api/client'
import { copyText } from '@/lib/desktop'
import { formatCount } from '@/lib/format'
import { useLiveStore } from '@/stores/live'
import { useProviderStore } from '@/stores/providers'

const live = useLiveStore()
const providers = useProviderStore()
const router = useRouter()
const openLog = ref<string[] | null>(null)
const openId = ref('')
let timer: number | undefined

const jobs = computed(() => live.jobs)
type StatusFilter = 'all' | 'running' | 'done' | 'stopped' | 'failed'
const statusFilter = ref<StatusFilter>('all')
const chapterFilter = ref('')

const chapterOptions = computed(() => {
  const seen = new Set<string>()
  const out: string[] = []
  for (const j of jobs.value) {
    if (j.courseId && !seen.has(j.courseId)) {
      seen.add(j.courseId)
      out.push(j.courseId)
    }
  }
  return out
})

const existingCourses = computed(() => new Set(live.courses.map((c) => c.id)))

const filteredJobs = computed(() =>
  jobs.value.filter((j) => {
    if (statusFilter.value === 'running' && j.status !== 'running' && j.status !== 'queued') return false
    if (statusFilter.value === 'done' && j.status !== 'done') return false
    if (statusFilter.value === 'failed' && j.status !== 'failed') return false
    if (statusFilter.value === 'stopped' && !['stopped', 'cost-capped', 'interrupted'].includes(j.status)) return false
    if (chapterFilter.value && j.courseId !== chapterFilter.value) return false
    return true
  }),
)

function toggleStatusFilter(next: StatusFilter) {
  statusFilter.value = statusFilter.value === next ? 'all' : next
}

async function openChapter(courseId: string) {
  await live.selectCourse(courseId)
  await router.push('/courses?tab=overview')
}

/**
 * 失败任务的"人话结论"。
 *
 * 以前失败只写「退出码 3，看日志最后几行」——老师既不知道发生了什么，
 * 也不知道下一步该动什么。这里把日志尾部读出来，按常见原因给一句话，
 * 顺手把日志一起显示出来（不用老师再点一次）。
 */
const failureHints = ref<Record<string, string>>({})

const HINTS: { re: RegExp; text: string }[] = [
  { re: /api[_ -]?key|unauthorized|401|invalid api/i, text: 'API Key 未配置或无效' },
  { re: /insufficient|quota|balance|402|余额|欠费/i, text: '账户额度或余额不足' },
  { re: /timed? ?out|timeout|连接超时/i, text: '网络超时' },
  { re: /powerpoint|com|win32|\.ppt\b/i, text: 'PowerPoint 渲染失败' },
  { re: /ffmpeg/i, text: 'ffmpeg 合成视频失败' },
  { re: /no such file|not found|找不到|不存在/i, text: '未找到所需文件' },
]

async function diagnoseFailed() {
  const failed = live.jobs.filter((j) => j.status === 'failed').slice(0, 12)
  for (const job of failed) {
    if (failureHints.value[job.id]) continue
    const detail = await live.jobDetail(job.id)
    const tail = (detail?.log ?? []).slice(-12).join('\n')
    const hit = HINTS.find((h) => h.re.test(tail))
    failureHints.value = {
      ...failureHints.value,
      [job.id]: hit?.text ?? '原因未识别，请查看日志',
    }
    if (tail && !openLog.value) {
      // 顺手把最后几行摊开，省一次点击
      openId.value = job.id
      openLog.value = detail?.log ?? []
    }
  }
}

watch(
  () => live.jobs.filter((j) => j.status === 'failed').map((j) => j.id).join(','),
  (sig) => {
    if (sig) void diagnoseFailed()
  },
)

const counts = computed(() => ({
  running: jobs.value.filter((j) => j.status === 'running' || j.status === 'queued').length,
  done: jobs.value.filter((j) => j.status === 'done').length,
  stopped: jobs.value.filter((j) => ['stopped', 'cost-capped', 'interrupted'].includes(j.status)).length,
  interrupted: jobs.value.filter((j) => j.status === 'interrupted').length,
  capped: jobs.value.filter((j) => j.status === 'cost-capped').length,
  failed: jobs.value.filter((j) => j.status === 'failed').length,
}))

const stoppedSub = computed(() => {
  const parts: string[] = []
  if (counts.value.interrupted) parts.push(`已中断 ${counts.value.interrupted}`)
  return parts.length ? parts.join(' · ') : undefined
})

const tokenTotals = computed(() =>
  jobs.value.reduce(
    (acc, j) => {
      acc.prompt += j.promptTokens ?? 0
      acc.completion += j.completionTokens ?? 0
      return acc
    },
    { prompt: 0, completion: 0 },
  ),
)

const queueHint = computed(() => {
  const base =
    filteredJobs.value.length !== jobs.value.length
      ? `筛选 ${filteredJobs.value.length} / ${jobs.value.length} 个`
      : `共 ${jobs.value.length} 个任务`
  const { prompt, completion } = tokenTotals.value
  if (prompt > 0 || completion > 0) {
    return `${base} · 累计 ${formatCount(prompt)} 输入 · ${formatCount(completion)} 输出`
  }
  return base
})

function statusText(status: JobInfo['status']) {
  return (
    {
      queued: '排队中',
      running: '进行中',
      done: '已完成',
      failed: '失败',
      stopped: '已停止',
      'cost-capped': '已达费用上限',
      interrupted: '已中断',
    }[status] ?? status
  )
}

function chipOf(status: JobInfo['status']) {
  if (status === 'done') return 'chip--ok'
  if (status === 'running' || status === 'queued') return 'chip--accent'
  if (status === 'failed') return 'chip--danger'
  return 'chip--warn'
}

function jobCardClass(status: JobInfo['status']) {
  if (status === 'running' || status === 'queued') return 'live'
  if (status === 'done') return 'done'
  if (status === 'failed') return 'failed'
  return 'stopped'
}

async function toggleLog(job: JobInfo) {
  if (openId.value === job.id) {
    openId.value = ''
    openLog.value = null
    return
  }
  const detail = await live.jobDetail(job.id)
  openId.value = job.id
  openLog.value = detail?.log ?? []
}

/** 复制日志路径（桌面版走系统剪贴板）。复制不了就如实说 */
async function copyPath(path: string) {
  if (await copyText(path)) ElMessage.success('路径已复制')
  else ElMessage.warning('复制失败，请手动复制')
}

const stoppingAll = ref(false)
const clearingHistory = ref(false)
const retryingId = ref('')
const finishedCount = computed(() =>
  jobs.value.filter((j) => j.status !== 'running' && j.status !== 'queued').length,
)

async function stop(job: JobInfo) {
  const stopped = await live.stopJob(job.id)
  ElMessage.warning(stopped?.note ?? '已请求停止')
}

async function stopAll() {
  const activeCount = counts.value.running
  if (!activeCount || stoppingAll.value) return
  if (activeCount > 1) {
    try {
      await ElMessageBox.confirm(
        `将立即停止全部 ${activeCount} 个运行中与排队中的任务，已完成页面会保留在缓存中。`,
        '停止全部任务',
        { confirmButtonText: '全部停止', cancelButtonText: '取消', type: 'warning', confirmButtonClass: 'el-button--danger' },
      )
    } catch {
      return
    }
  }
  stoppingAll.value = true
  try {
    const n = await live.stopAllJobs()
    if (n === null) ElMessage.error(live.error || '全部停止失败')
    else ElMessage.warning(`已停止全部 ${n} 个任务`)
  } finally {
    stoppingAll.value = false
  }
}

async function retry(job: JobInfo) {
  if (retryingId.value) return
  retryingId.value = job.id
  try {
    const next = await live.retryJob(job.id)
    if (!next) ElMessage.error(`重试失败：${live.error || '未知错误'}`)
    else ElMessage.success(`已重新发起：${next.title}（已完成页面自动复用）`)
  } finally {
    retryingId.value = ''
  }
}

async function clearHistory() {
  if (clearingHistory.value || !finishedCount.value) return
  try {
    await ElMessageBox.confirm(
      `将清理 ${finishedCount.value} 条已结束的任务记录（进行中与排队任务及已生成课程不受影响）。`,
      '清理历史任务',
      { confirmButtonText: '清理', cancelButtonText: '取消', type: 'warning' },
    )
  } catch {
    return
  }
  clearingHistory.value = true
  try {
    const n = await live.clearFinishedJobs()
    if (n === null) ElMessage.error(`清理失败：${live.error || '未知错误'}`)
    else {
      if (openId.value && !live.jobs.some((j) => j.id === openId.value)) {
        openId.value = ''
        openLog.value = null
      }
      ElMessage.success(`已清理 ${n} 条历史记录`)
    }
  } finally {
    clearingHistory.value = false
  }
}

/** 刷新要有反馈：否则老师点了不知道有没有生效 */
async function refresh() {
  await live.loadJobs()
  void diagnoseFailed()
  if (openId.value) {
    const detail = await live.jobDetail(openId.value)
    if (detail?.log) openLog.value = detail.log
  }
  ElMessage.success(live.jobs.length ? `已刷新：${live.jobs.length} 个任务` : '已刷新：暂无任务')
}

onMounted(() => {
  if (live.status === 'idle') void live.connect()
  void live.loadJobs().then(() => diagnoseFailed())
  // 有任务在跑就每 1.5 秒刷一次（进度与展开日志同步更新）
  timer = window.setInterval(() => {
    if (live.jobs.some((j) => j.status === 'running' || j.status === 'queued')) {
      void live.loadJobs()
      if (openId.value) {
        const cur = live.jobs.find((j) => j.id === openId.value)
        if (cur && cur.status === 'running') {
          void live.jobDetail(openId.value).then((detail) => {
            if (detail?.log && openId.value === cur.id) openLog.value = detail.log
          })
        }
      }
    }
  }, 1500)
})

onBeforeUnmount(() => {
  if (timer) window.clearInterval(timer)
})
</script>

<template>
  <ShellPage title="任务" :sub="live.online ? '' : '本机服务未连接'">
    <template #actions>
      <el-button
        v-if="counts.running > 0"
        size="small"
        type="danger"
        plain
        :loading="stoppingAll"
        @click="stopAll"
      >
        <AppIcon name="pause" :size="13" /> 全部停止（{{ counts.running }}）
      </el-button>
      <el-button
        v-if="finishedCount > 0"
        size="small"
        :loading="clearingHistory"
        @click="clearHistory"
      >
        <AppIcon name="trash" :size="13" /> 清理历史
      </el-button>
      <el-button size="small" @click="refresh">
        <AppIcon name="refresh" :size="13" /> 刷新
      </el-button>
      <el-button v-if="jobs.length" size="small" type="primary" @click="router.push('/courses?focus=generate')">
        <AppIcon name="wand" :size="13" /> 前往课程开始生成
      </el-button>
    </template>

    <EmptyState v-if="!live.online" icon="server" title="本机服务未连接" />

    <EmptyState v-else-if="!jobs.length" icon="list-checks" title="暂无任务" hint="在课程页发起生成后，进度与日志会显示在此处">
      <el-button type="primary" @click="router.push('/courses?focus=generate')">前往课程开始生成</el-button>
    </EmptyState>

    <div v-else class="wrap stack">
      <div class="stats">
        <button type="button" class="stat-btn" :class="{ on: statusFilter === 'running' }" @click="toggleStatusFilter('running')">
          <StatCard label="进行中" :value="String(counts.running)" icon="timer" delta-tone="muted" />
        </button>
        <button type="button" class="stat-btn" :class="{ on: statusFilter === 'done' }" @click="toggleStatusFilter('done')">
          <StatCard label="已完成" :value="String(counts.done)" icon="circle-check" delta-tone="ok" />
        </button>
        <button type="button" class="stat-btn" :class="{ on: statusFilter === 'stopped' }" @click="toggleStatusFilter('stopped')">
          <StatCard label="已停止" :value="String(counts.stopped)" :sub="stoppedSub" icon="info" delta-tone="warn" />
        </button>
        <button type="button" class="stat-btn" :class="{ on: statusFilter === 'failed' }" @click="toggleStatusFilter('failed')">
          <StatCard label="失败" :value="String(counts.failed)" icon="triangle-alert" delta-tone="danger" />
        </button>
      </div>

      <SectionCard
        title="任务队列"
        :hint="queueHint"
      >
        <template #actions>
          <div class="queue-filters">
            <el-button
              size="small"
              text
              class="concurrency-link"
              title="前往设置调整批量生成并发章数（1～4）"
              @click="router.push('/settings?item=batch-concurrency')"
            >
              <AppIcon name="sliders" :size="12" /> 并发上限 {{ providers.batchConcurrency }} 章
            </el-button>
            <el-select
              v-if="chapterOptions.length > 1"
              v-model="chapterFilter"
              size="small"
              clearable
              filterable
              placeholder="全部章节"
              class="chapter-filter"
              aria-label="章节筛选"
            >
              <el-option v-for="cid in chapterOptions" :key="cid" :value="cid" :label="cid" />
            </el-select>
          </div>
        </template>
        <p v-if="!filteredJobs.length" class="filter-empty">无符合条件的任务</p>
        <div v-else class="jobs">
          <div
            v-for="job in filteredJobs"
            :key="job.id"
            class="job"
            :class="jobCardClass(job.status)"
          >
            <div class="jhead">
              <span class="chip" :class="chipOf(job.status)">
                <AppIcon v-if="job.status === 'running'" name="loader" :size="11" class="spin" />
                {{ statusText(job.status) }}
              </span>
              <b class="jt">{{ job.title }}</b>
              <span v-if="job.paid" class="chip chip--outline">计费</span>
              <span class="spacer" />
              <span class="jmeta-right">
                <span v-if="(job.promptTokens ?? 0) + (job.completionTokens ?? 0) > 0" class="jcost num">
                  <AppIcon name="cpu" :size="12" />
                  <span>{{ formatCount(job.promptTokens ?? 0) }} 输入 · {{ formatCount(job.completionTokens ?? 0) }} 输出</span>
                </span>
                <span class="jtime num muted">
                  <AppIcon name="clock" :size="12" />
                  <span>{{ job.startedAt }}</span>
                </span>
              </span>
            </div>

            <MetaLine
              :parts="[
                job.courseId || '未关联课程',
                job.status === 'queued' ? '等待前序任务' : `${job.elapsedSeconds}s`,
                job.progress.total ? `${job.progress.done}/${job.progress.total}` : '',
                job.progress.stage ?? '',
              ]"
            />

            <div v-if="job.status === 'running'" class="jprogress">
              <el-progress
                class="jbar"
                :percentage="job.progress.percent ?? 0"
                :stroke-width="6"
                :show-text="false"
              />
              <span class="jpct num">{{ job.progress.percent ?? 0 }}%</span>
            </div>

            <!-- 失败给一句人话：老师要知道"下一步动什么"，而不是"退出码 3" -->
            <p v-if="job.status === 'failed' && failureHints[job.id]" class="jdiag">
              <AppIcon name="triangle-alert" :size="14" />
              <span>{{ failureHints[job.id] }}</span>
            </p>
            <p v-else-if="job.note && job.note !== statusText(job.status)" class="jnote">{{ job.note }}</p>

            <div class="jops">
              <el-button v-if="job.status === 'running' || job.status === 'queued'" size="small" @click="stop(job)">
                <AppIcon name="pause" :size="12" /> {{ job.status === 'queued' ? '取消排队' : '停止' }}
              </el-button>
              <el-button
                v-if="job.status === 'failed' || job.status === 'stopped' || job.status === 'interrupted'"
                size="small"
                type="primary"
                plain
                :loading="retryingId === job.id"
                :disabled="Boolean(retryingId)"
                title="按原参数继续执行（已完成页自动复用）"
                @click="retry(job)"
              >
                <AppIcon name="rotate-cw" :size="12" /> 重试
              </el-button>
              <el-button
                v-if="job.courseId && existingCourses.has(job.courseId)"
                size="small"
                text
                type="primary"
                @click="openChapter(job.courseId)"
              >
                <AppIcon name="arrow-up-right" :size="13" /> 查看章节
              </el-button>
              <el-button size="small" text @click="toggleLog(job)">
                <AppIcon name="terminal" :size="13" />
                {{ openId === job.id ? '收起日志' : '查看日志' }}
              </el-button>
            </div>

            <div v-if="openId === job.id" class="log-panel">
              <div class="log-head">
                <span class="log-title">
                  <AppIcon name="terminal" :size="12" />
                  <span>终端日志输出</span>
                </span>
                <span class="spacer" />
                <span class="log-count num">{{ (openLog ?? []).length }} 行</span>
                <el-button size="small" text :title="job.logPath" @click="copyPath(job.logPath)">
                  <AppIcon name="copy" :size="12" /> 复制路径
                </el-button>
              </div>
              <pre class="log">{{ (openLog ?? []).join('\n') || '暂无输出' }}</pre>
            </div>
          </div>
        </div>
      </SectionCard>
    </div>
  </ShellPage>
</template>

<style scoped>
.wrap {
  max-width: 980px;
  width: 100%;
  margin: 0 auto;
  padding: 12px 28px 48px;
}

/* 开放式四栏指标带（无外框，居中排布 + 1px 竖向细线） */
.stats {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 0;
  border-top: 1px solid var(--border);
  border-bottom: 1px solid var(--border);
}

.stat-btn {
  display: flex;
  align-items: stretch;
  width: 100%;
  padding: 0;
  border: 0;
  border-right: 1px solid var(--border);
  border-radius: 0;
  background: transparent;
  text-align: center;
  cursor: pointer;
  transition: background-color var(--dur-fast);
}

.stat-btn:last-child {
  border-right: 0;
}

.stat-btn:hover {
  background: var(--bg-elevated);
}

.stat-btn > :deep(.stat) {
  flex: 1;
}

.stat-btn.on {
  background: color-mix(in srgb, var(--accent) 5%, transparent);
  box-shadow: inset 0 -2px 0 var(--accent);
}

.stat-btn.on :deep(.label),
.stat-btn.on :deep(.icon-chip),
.stat-btn.on :deep(.value) {
  color: var(--accent);
}

.queue-filters {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.seg {
  display: inline-flex;
  align-items: center;
  padding: 2px;
  border: 1px solid var(--border);
  border-radius: var(--r-btn);
  background: var(--bg-app);
}

.seg button {
  padding: 2px 9px;
  border: 0;
  border-radius: var(--r-chip);
  background: transparent;
  color: var(--text-2);
  font-size: var(--fs-xs);
  font-weight: 500;
  line-height: 20px;
  cursor: pointer;
  white-space: nowrap;
  transition: background-color var(--dur-fast), color var(--dur-fast), box-shadow var(--dur-fast);
}

.seg button:hover {
  color: var(--text-1);
}

.seg button.on {
  background: var(--bg-surface);
  color: var(--accent);
  font-weight: 600;
  box-shadow: var(--shadow-1);
}

.chapter-filter {
  width: 180px;
}

.filter-empty {
  margin: 0;
  padding: 20px 0;
  text-align: center;
  color: var(--text-3);
  font-size: var(--fs-sm);
}

@media (max-width: 900px) {
  .stats {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }

  .stat-btn:nth-child(2n) {
    border-right: 0;
  }

  .stat-btn:nth-child(-n + 2) {
    border-bottom: 1px solid var(--border);
  }
}

@media (max-width: 600px) {
  .wrap {
    padding: 8px 16px 36px;
  }

  .stats {
    grid-template-columns: minmax(0, 1fr);
  }

  .stat-btn {
    border-right: 0;
    border-bottom: 1px solid var(--border);
  }

  .stat-btn:last-child {
    border-bottom: 0;
  }
}

.jobs {
  display: flex;
  flex-direction: column;
  gap: 0;
}

.job {
  padding: 16px 12px;
  margin: 0 -12px;
  border: 0;
  border-bottom: 1px solid var(--border);
  border-radius: var(--r-btn);
  background: transparent;
  transition: background-color var(--dur-fast);
}

.job:hover {
  background: var(--bg-elevated);
}

.job.live {
  background: color-mix(in srgb, var(--accent-weak) 50%, transparent);
}

.job.failed {
  background: color-mix(in srgb, var(--danger-weak) 45%, transparent);
}

.jhead {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: var(--sp-2);
  margin-bottom: 6px;
}

.jt {
  color: var(--text-1);
  font-size: var(--fs-emph);
  font-weight: 600;
  min-width: 0;
  overflow-wrap: anywhere;
}

.jmeta-right {
  display: inline-flex;
  align-items: center;
  flex-wrap: wrap;
  gap: var(--sp-2);
  flex: 0 0 auto;
}

.jcost {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 2px 9px;
  border-radius: var(--r-chip);
  border: 1px solid var(--border);
  background: var(--bg-surface);
  color: var(--text-1);
  font-size: var(--fs-xs);
  font-weight: 600;
}

.jcost :deep(svg) {
  color: var(--accent);
  flex: 0 0 auto;
}

.jtime {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 2px 8px;
  border-radius: var(--r-chip);
  background: var(--bg-subtle);
  color: var(--text-2);
  font-size: var(--fs-xs);
}

.num {
  font-variant-numeric: tabular-nums;
}

.spin {
  animation: spin 1s linear infinite;
}

@keyframes spin {
  to {
    transform: rotate(360deg);
  }
}

.jprogress {
  display: flex;
  align-items: center;
  gap: var(--sp-3);
  margin-top: 10px;
}

.jbar {
  flex: 1;
  min-width: 0;
}

.jbar :deep(.el-progress-bar__inner) {
  background: var(--accent-fill);
  transition: width 0.35s var(--ease);
}

.jpct {
  flex: 0 0 auto;
  min-width: 36px;
  text-align: right;
  font-size: var(--fs-xs);
  font-weight: 600;
  color: var(--accent);
}

.jdiag {
  margin: 10px 0 0;
  padding: 9px 12px;
  display: flex;
  align-items: center;
  gap: 8px;
  border-radius: var(--r-btn);
  background: var(--danger-weak);
  border: 1px solid color-mix(in srgb, var(--danger) 28%, transparent);
  color: var(--danger);
  font-size: var(--fs-sm);
  font-weight: 500;
  line-height: 1.55;
}

.jdiag :deep(svg) {
  flex: 0 0 auto;
}

.jnote {
  margin: 8px 0 0;
  color: var(--text-2);
  font-size: var(--fs-sm);
  line-height: 1.65;
}

.jops {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: var(--sp-2);
  margin-top: 10px;
}

.jops :deep(.el-button > span) {
  display: inline-flex;
  align-items: center;
  gap: 5px;
}

.log-panel {
  margin-top: 12px;
  border: 1px solid var(--border);
  border-radius: var(--r-panel);
  overflow: hidden;
  background: var(--bg-elevated);
}

.log-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 7px 14px;
  border-bottom: 1px solid var(--border);
  background: var(--bg-subtle);
  color: var(--text-2);
  font-size: var(--fs-xs);
}

.log-title {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-weight: 600;
  color: var(--text-1);
}

.log-title :deep(svg) {
  color: var(--accent);
}

.log-count {
  color: var(--text-3);
}

.log {
  margin: 0;
  max-height: 280px;
  overflow: auto;
  padding: 12px 14px;
  background: var(--bg-elevated);
  color: var(--text-1);
  font-family: var(--font-mono);
  font-size: var(--fs-xs);
  line-height: 1.7;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
</style>
