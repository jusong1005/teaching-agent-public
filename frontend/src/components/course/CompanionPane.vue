<script setup lang="ts">
/** 教学配套：章节讨论话题 + 章节导学，支持一键复制粘贴到学习通及 Word / Markdown / HTML 导出。 */
import { computed, reactive, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'

import AppIcon from '@/components/AppIcon.vue'
import EmptyState from '@/components/EmptyState.vue'
import { ApiError, api, type ChapterCompanion, type CompanionTopic } from '@/api/client'
import { useLiveStore } from '@/stores/live'
import { useProviderStore } from '@/stores/providers'

const live = useLiveStore()
const providers = useProviderStore()
const router = useRouter()

const chapters = computed(() => (live.currentGroup?.chapters ?? []).filter((c) => c.summary).map((c) => c.id))
const chapterId = ref(chapters.value.includes(live.currentId) ? live.currentId : (chapters.value[0] ?? ''))
const subTab = ref<'topics' | 'guide'>('topics')
const exportScope = ref<'chapter' | 'course'>('chapter')

const data = ref<ChapterCompanion | null>(null)
const loading = ref(false)
const genTopicsBusy = ref(false)
const genGuideBusy = ref(false)
const saving = ref(false)

const topicCount = ref(3)
const replaceTopics = ref(false)

const guideEditing = ref(false)
const guideDraft = reactive({
  objectives: '',
  keyPoints: '',
  hardPoints: '',
  summary: '',
  reflectionQuestions: '',
})

function syncGuideDraft(comp: ChapterCompanion | null) {
  const g = comp?.guide
  guideDraft.objectives = (g?.objectives ?? []).join('\n')
  guideDraft.keyPoints = (g?.keyPoints ?? []).join('\n')
  guideDraft.hardPoints = (g?.hardPoints ?? []).join('\n')
  guideDraft.summary = g?.summary ?? ''
  guideDraft.reflectionQuestions = (g?.reflectionQuestions ?? []).join('\n')
}

function errMsg(error: unknown): string {
  return error instanceof ApiError ? error.message : String(error)
}

async function load() {
  const id = chapterId.value
  if (!id) {
    data.value = null
    return
  }
  loading.value = true
  try {
    const res = await api.companion(id)
    if (chapterId.value === id) {
      data.value = res
      syncGuideDraft(res)
    }
  } catch (error) {
    ElMessage.error(`读取教学配套失败：${errMsg(error)}`)
  } finally {
    loading.value = false
  }
}

watch(
  () => live.currentId,
  (id) => {
    if (id && chapters.value.includes(id) && id !== chapterId.value) {
      chapterId.value = id
    }
  },
)

watch(
  () => live.currentGroup?.id,
  () => {
    if (!chapters.value.includes(chapterId.value)) {
      chapterId.value = chapters.value.includes(live.currentId) ? live.currentId : (chapters.value[0] ?? '')
    }
  },
)

watch(chapterId, (id) => {
  if (id && id !== live.currentId) void live.selectCourse(id)
  guideEditing.value = false
  void load()
}, { immediate: true })

watch(
  () => live.knowledgeVersion,
  () => {
    if (chapterId.value) void load()
  },
)

/* ------------------------------------------------------------ 讨论话题 */

async function generateTopics() {
  if (!chapterId.value || genTopicsBusy.value) return
  if (!providers.hasOwnKey) {
    ElMessage.warning('尚未配置 API Key，请先在设置中配置')
    return
  }
  genTopicsBusy.value = true
  try {
    const res = await api.generateCompanionTopics(chapterId.value, {
      count: topicCount.value,
      replace: replaceTopics.value,
    })
    data.value = res
    ElMessage.success(`已生成 ${res.added} 条讨论话题`)
  } catch (error) {
    ElMessage.error(`生成讨论话题失败：${errMsg(error)}`)
  } finally {
    genTopicsBusy.value = false
  }
}

const topicModalOpen = ref(false)
const editingTopicIdx = ref<number | null>(null)
const topicDraft = reactive({
  id: '',
  title: '',
  prompt: '',
  pointsText: '',
  criteria: '',
})

function openAddTopic() {
  editingTopicIdx.value = null
  topicDraft.id = ''
  topicDraft.title = ''
  topicDraft.prompt = ''
  topicDraft.pointsText = ''
  topicDraft.criteria = ''
  topicModalOpen.value = true
}

function openEditTopic(topic: CompanionTopic, idx: number) {
  editingTopicIdx.value = idx
  topicDraft.id = topic.id
  topicDraft.title = topic.title
  topicDraft.prompt = topic.prompt
  topicDraft.pointsText = topic.points.join('、')
  topicDraft.criteria = topic.criteria
  topicModalOpen.value = true
}

async function saveTopicDraft() {
  if (!chapterId.value || !data.value || saving.value) return
  if (!topicDraft.title.trim() && !topicDraft.prompt.trim()) {
    ElMessage.warning('请填写话题标题或引导正文')
    return
  }
  const nextItem: CompanionTopic = {
    id: topicDraft.id,
    title: topicDraft.title.trim(),
    prompt: topicDraft.prompt.trim(),
    points: topicDraft.pointsText
      .split(/[,，、;；\r\n]+/)
      .map((s) => s.trim())
      .filter(Boolean),
    criteria: topicDraft.criteria.trim(),
  }
  const nextList = [...data.value.topics]
  if (editingTopicIdx.value === null) nextList.push(nextItem)
  else nextList[editingTopicIdx.value] = nextItem

  saving.value = true
  try {
    data.value = await api.saveCompanion(chapterId.value, { topics: nextList })
    topicModalOpen.value = false
    ElMessage.success('讨论话题已保存')
  } catch (error) {
    ElMessage.error(`保存失败：${errMsg(error)}`)
  } finally {
    saving.value = false
  }
}

async function deleteTopic(idx: number) {
  if (!chapterId.value || !data.value) return
  try {
    await ElMessageBox.confirm('将删除该讨论话题。', '删除话题', {
      confirmButtonText: '删除',
      cancelButtonText: '取消',
      type: 'warning',
      confirmButtonClass: 'el-button--danger',
    })
  } catch {
    return
  }
  const nextList = data.value.topics.filter((_, i) => i !== idx)
  try {
    data.value = await api.saveCompanion(chapterId.value, { topics: nextList })
    ElMessage.success('已删除')
  } catch (error) {
    ElMessage.error(`删除失败：${errMsg(error)}`)
  }
}

async function copyTopic(topic: CompanionTopic) {
  const parts = [topic.title, '', topic.prompt]
  if (topic.points.length) parts.push('', `关联知识点：${topic.points.join('、')}`)
  try {
    await navigator.clipboard.writeText(parts.join('\n'))
    ElMessage.success('已复制话题正文，可直接粘贴到学习通讨论区')
  } catch {
    ElMessage.warning('复制失败，请手动选中文本复制')
  }
}

/* ------------------------------------------------------------ 章节导学 */

function linesOf(text: string): string[] {
  return text
    .split(/\r?\n/)
    .map((s) => s.trim())
    .filter(Boolean)
}

async function generateGuide() {
  if (!chapterId.value || genGuideBusy.value) return
  if (!providers.hasOwnKey) {
    ElMessage.warning('尚未配置 API Key，请先在设置中配置')
    return
  }
  genGuideBusy.value = true
  try {
    const res = await api.generateCompanionGuide(chapterId.value)
    data.value = res
    syncGuideDraft(res)
    guideEditing.value = false
    ElMessage.success('已生成章节导学')
  } catch (error) {
    ElMessage.error(`生成章节导学失败：${errMsg(error)}`)
  } finally {
    genGuideBusy.value = false
  }
}

async function saveGuide() {
  if (!chapterId.value || saving.value) return
  saving.value = true
  try {
    const res = await api.saveCompanion(chapterId.value, {
      guide: {
        objectives: linesOf(guideDraft.objectives),
        keyPoints: linesOf(guideDraft.keyPoints),
        hardPoints: linesOf(guideDraft.hardPoints),
        summary: guideDraft.summary.trim(),
        reflectionQuestions: linesOf(guideDraft.reflectionQuestions),
      },
    })
    data.value = res
    syncGuideDraft(res)
    guideEditing.value = false
    ElMessage.success('章节导学已保存')
  } catch (error) {
    ElMessage.error(`保存失败：${errMsg(error)}`)
  } finally {
    saving.value = false
  }
}

async function copyGuideHtml() {
  if (!chapterId.value || !data.value?.hasGuide) return
  try {
    const resp = await fetch(api.companionExportUrl(chapterId.value, 'guide', 'html', 'chapter'))
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`)
    const htmlText = await resp.text()
    await navigator.clipboard.writeText(htmlText)
    ElMessage.success('已复制学习通富文本 HTML，可在编辑区源码模式直接粘贴')
  } catch (error) {
    ElMessage.error(`复制失败：${errMsg(error)}`)
  }
}
</script>

<template>
  <EmptyState v-if="!chapters.length" icon="messages" title="本课程暂无已生成的课件" />

  <div v-else class="comp">
    <div class="toolbar">
      <div class="toolbar-left">
        <el-select v-model="chapterId" size="small" class="ch-select">
          <el-option v-for="id in chapters" :key="id" :value="id" :label="id" />
        </el-select>
        <div class="seg" role="tablist" aria-label="配套内容">
          <button type="button" role="tab" :aria-selected="subTab === 'topics'" :class="{ on: subTab === 'topics' }" @click="subTab = 'topics'">
            讨论话题 <span v-if="data?.topics.length" class="cnt num">{{ data.topics.length }}</span>
          </button>
          <button type="button" role="tab" :aria-selected="subTab === 'guide'" :class="{ on: subTab === 'guide' }" @click="subTab = 'guide'">
            章节导学
          </button>
        </div>
        <el-select v-if="chapters.length > 1" v-model="exportScope" size="small" class="scope-sel" title="导出范围">
          <el-option value="chapter" label="导出本章" />
          <el-option value="course" label="导出整门课" />
        </el-select>
      </div>

      <div class="toolbar-ops">
        <template v-if="subTab === 'topics'">
          <label class="count-input">
            <span>条数</span>
            <el-input-number v-model="topicCount" :min="1" :max="6" size="small" controls-position="right" />
          </label>
          <el-checkbox v-model="replaceTopics" size="small">覆盖已有</el-checkbox>
          <el-button
            size="small"
            type="primary"
            :loading="genTopicsBusy"
            :disabled="!data?.hasNotes"
            @click="generateTopics"
          >
            <AppIcon name="sparkles" :size="13" /> 生成讨论话题<em class="paid">计费</em>
          </el-button>
          <el-button size="small" @click="openAddTopic">
            <AppIcon name="plus" :size="13" /> 新增话题
          </el-button>
          <el-dropdown v-if="data?.hasTopics" trigger="click" placement="bottom-end">
            <el-button size="small">
              <AppIcon name="download" :size="13" /> 导出 <AppIcon name="chevron-down" :size="12" class="caret" />
            </el-button>
            <template #dropdown>
              <el-dropdown-menu>
                <el-dropdown-item class="export-drop-item">
                  <a class="drop-link" :href="api.companionExportUrl(chapterId, 'topics', 'docx', exportScope)">Word 文档 (.docx)</a>
                </el-dropdown-item>
                <el-dropdown-item class="export-drop-item">
                  <a class="drop-link" :href="api.companionExportUrl(chapterId, 'topics', 'md', exportScope)">Markdown (.md)</a>
                </el-dropdown-item>
              </el-dropdown-menu>
            </template>
          </el-dropdown>
        </template>

        <template v-else>
          <el-button
            size="small"
            type="primary"
            :loading="genGuideBusy"
            :disabled="!data?.hasNotes"
            @click="generateGuide"
          >
            <AppIcon name="sparkles" :size="13" /> {{ data?.hasGuide ? '重新生成导学' : '生成章节导学' }}<em class="paid">计费</em>
          </el-button>
          <el-button size="small" @click="guideEditing = !guideEditing">
            <AppIcon :name="guideEditing ? 'eye' : 'pencil'" :size="13" /> {{ guideEditing ? '预览' : '编辑' }}
          </el-button>
          <el-button v-if="data?.hasGuide" size="small" @click="copyGuideHtml">
            <AppIcon name="copy" :size="13" /> 复制学习通 HTML
          </el-button>
          <el-dropdown v-if="data?.hasGuide" trigger="click" placement="bottom-end">
            <el-button size="small">
              <AppIcon name="download" :size="13" /> 导出 <AppIcon name="chevron-down" :size="12" class="caret" />
            </el-button>
            <template #dropdown>
              <el-dropdown-menu>
                <el-dropdown-item class="export-drop-item">
                  <a class="drop-link" :href="api.companionExportUrl(chapterId, 'guide', 'docx', exportScope)">Word 文档 (.docx)</a>
                </el-dropdown-item>
                <el-dropdown-item class="export-drop-item">
                  <a class="drop-link" :href="api.companionExportUrl(chapterId, 'guide', 'md', exportScope)">Markdown (.md)</a>
                </el-dropdown-item>
                <el-dropdown-item class="export-drop-item">
                  <a class="drop-link" :href="api.companionExportUrl(chapterId, 'guide', 'html', exportScope)">学习通 HTML (.html)</a>
                </el-dropdown-item>
              </el-dropdown-menu>
            </template>
          </el-dropdown>
        </template>
      </div>
    </div>

    <div class="comp-scroll">
      <EmptyState v-if="!loading && data && !data.hasNotes" icon="file" title="本章暂无讲义">
        <el-button size="small" type="primary" @click="router.push('/courses?tab=overview&focus=generate')">前往生成</el-button>
      </EmptyState>

      <!-- ① 讨论话题 -->
      <template v-else-if="subTab === 'topics'">
        <EmptyState
          v-if="!loading && !(data?.topics.length)"
          icon="messages"
          title="暂无讨论话题"
          hint="点击上方「生成讨论话题」由讲义自动提炼，或手动新增"
        />
        <div v-else class="topic-list">
          <article v-for="(t, idx) in data?.topics ?? []" :key="t.id || idx" class="topic-card">
            <header class="tc-head">
              <span class="tc-idx num">话题 {{ idx + 1 }}</span>
              <h3 class="tc-title">{{ t.title }}</h3>
              <div class="tc-ops">
                <el-button size="small" text type="primary" @click="copyTopic(t)">
                  <AppIcon name="copy" :size="12" /> 复制贴学习通
                </el-button>
                <el-button size="small" text @click="openEditTopic(t, idx)">编辑</el-button>
                <el-button size="small" text type="danger" @click="deleteTopic(idx)">删除</el-button>
              </div>
            </header>
            <div v-if="t.points.length" class="tc-points">
              <span v-for="pt in t.points" :key="pt" class="chip chip--outline">{{ pt }}</span>
            </div>
            <p class="tc-prompt">{{ t.prompt }}</p>
            <div v-if="t.criteria" class="tc-criteria">
              <span class="tc-tag">评分参考</span>
              <span>{{ t.criteria }}</span>
            </div>
          </article>
        </div>
      </template>

      <!-- ② 章节导学 -->
      <template v-else>
        <div v-if="guideEditing" class="guide-editor">
          <label class="ge-field">
            <span>一、学习目标（每行一条）</span>
            <el-input v-model="guideDraft.objectives" type="textarea" :autosize="{ minRows: 3, maxRows: 8 }" />
          </label>
          <label class="ge-field">
            <span>二、本章重点（每行一条）</span>
            <el-input v-model="guideDraft.keyPoints" type="textarea" :autosize="{ minRows: 3, maxRows: 8 }" />
          </label>
          <label class="ge-field">
            <span>三、本章难点（每行一条）</span>
            <el-input v-model="guideDraft.hardPoints" type="textarea" :autosize="{ minRows: 2, maxRows: 6 }" />
          </label>
          <label class="ge-field">
            <span>四、知识脉络概述</span>
            <el-input v-model="guideDraft.summary" type="textarea" :autosize="{ minRows: 4, maxRows: 10 }" />
          </label>
          <label class="ge-field">
            <span>五、预习与思考（每行一条）</span>
            <el-input v-model="guideDraft.reflectionQuestions" type="textarea" :autosize="{ minRows: 3, maxRows: 8 }" />
          </label>
          <div class="ge-foot">
            <el-button size="small" @click="guideEditing = false">取消</el-button>
            <el-button size="small" type="primary" :loading="saving" @click="saveGuide">保存导学</el-button>
          </div>
        </div>

        <EmptyState
          v-else-if="!loading && !data?.hasGuide"
          icon="book"
          title="暂无章节导学"
          hint="点击上方「生成章节导学」一键提炼学习目标、重难点、知识脉络与思考题"
        />

        <div v-else-if="data?.guide" class="guide-sheet">
          <h2 class="gs-title">{{ chapterId }} · 章节导学</h2>
          <section v-if="data.guide.objectives.length" class="gs-sec">
            <h3>一、学习目标</h3>
            <ul>
              <li v-for="(item, i) in data.guide.objectives" :key="i">{{ item }}</li>
            </ul>
          </section>
          <section v-if="data.guide.keyPoints.length" class="gs-sec">
            <h3>二、本章重点</h3>
            <ul>
              <li v-for="(item, i) in data.guide.keyPoints" :key="i">{{ item }}</li>
            </ul>
          </section>
          <section v-if="data.guide.hardPoints.length" class="gs-sec">
            <h3>三、本章难点</h3>
            <ul>
              <li v-for="(item, i) in data.guide.hardPoints" :key="i">{{ item }}</li>
            </ul>
          </section>
          <section v-if="data.guide.summary" class="gs-sec">
            <h3>四、知识脉络</h3>
            <p class="gs-summary">{{ data.guide.summary }}</p>
          </section>
          <section v-if="data.guide.reflectionQuestions.length" class="gs-sec">
            <h3>五、预习与思考</h3>
            <ol>
              <li v-for="(item, i) in data.guide.reflectionQuestions" :key="i">{{ item }}</li>
            </ol>
          </section>
        </div>
      </template>
    </div>

    <!-- 新增 / 编辑讨论话题弹窗 -->
    <el-dialog v-model="topicModalOpen" :title="editingTopicIdx === null ? '新增讨论话题' : '编辑讨论话题'" width="600px" append-to-body>
      <el-form label-width="84px">
        <el-form-item label="话题标题">
          <el-input v-model="topicDraft.title" maxlength="80" placeholder="简洁醒目的讨论标题" />
        </el-form-item>
        <el-form-item label="引导正文">
          <el-input v-model="topicDraft.prompt" type="textarea" :autosize="{ minRows: 3, maxRows: 8 }" placeholder="情境背景与讨论设问" />
        </el-form-item>
        <el-form-item label="关联知识点">
          <el-input v-model="topicDraft.pointsText" placeholder="多个以顿号分隔" />
        </el-form-item>
        <el-form-item label="评分参考">
          <el-input v-model="topicDraft.criteria" type="textarea" :autosize="{ minRows: 2, maxRows: 5 }" placeholder="教师评阅关注点" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="topicModalOpen = false">取消</el-button>
        <el-button type="primary" :loading="saving" @click="saveTopicDraft">保存</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
.comp {
  display: flex;
  flex-direction: column;
  height: 100%;
  min-height: 0;
  padding: var(--sp-4) var(--sp-5);
  gap: var(--sp-3);
}

.toolbar {
  flex: 0 0 auto;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 8px 12px;
  padding: 8px 12px;
  border: 1px solid var(--border);
  border-radius: var(--r-card);
  background: var(--bg-surface);
  box-shadow: var(--shadow-1);
}

.toolbar-left,
.toolbar-ops {
  display: inline-flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}

.toolbar-ops .el-button + .el-button {
  margin-left: 0;
}

.ch-select {
  width: 220px;
}

.scope-sel {
  width: 110px;
}

.count-input {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  color: var(--text-2);
  font-size: var(--fs-xs);
}

.count-input :deep(.el-input-number) {
  width: 72px;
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
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 3px 12px;
  border: 0;
  border-radius: var(--r-chip);
  background: transparent;
  color: var(--text-2);
  font-size: var(--fs-sm);
  font-weight: 500;
  line-height: 20px;
  cursor: pointer;
}

.seg button.on {
  background: var(--bg-surface);
  color: var(--accent);
  font-weight: 600;
  box-shadow: var(--shadow-1);
}

.cnt {
  padding: 0 5px;
  border-radius: var(--r-pill);
  background: var(--accent-weak);
  color: var(--accent);
  font-size: 11px;
  font-weight: 700;
}

.comp-scroll {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding-right: 4px;
}

.topic-list {
  max-width: 920px;
  margin: 0 auto;
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.topic-card {
  padding: 16px 18px;
  border: 1px solid var(--border);
  border-radius: var(--r-card);
  background: var(--bg-surface);
  box-shadow: var(--shadow-1);
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.tc-head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}

.tc-idx {
  padding: 1px 8px;
  border-radius: var(--r-pill);
  background: var(--accent-weak);
  color: var(--accent);
  font-size: var(--fs-xs);
  font-weight: 700;
}

.tc-title {
  margin: 0;
  flex: 1 1 240px;
  color: var(--text-1);
  font-size: var(--fs-emph);
  font-weight: 700;
}

.tc-ops {
  display: inline-flex;
  align-items: center;
  gap: 2px;
}

.tc-ops .el-button + .el-button {
  margin-left: 0;
}

.tc-points {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.tc-prompt {
  margin: 0;
  color: var(--text-1);
  font-size: var(--fs-md);
  line-height: 1.7;
  white-space: pre-wrap;
}

.tc-criteria {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  padding: 9px 12px;
  border-radius: var(--r-btn);
  border: 1px solid var(--border);
  border-left: 3px solid var(--accent);
  background: var(--bg-app);
  color: var(--text-2);
  font-size: var(--fs-sm);
  line-height: 1.6;
}

.tc-tag {
  flex: 0 0 auto;
  padding: 1px 6px;
  border-radius: var(--r-xs);
  background: var(--accent-weak);
  color: var(--accent);
  font-size: var(--fs-xs);
  font-weight: 700;
}

.guide-sheet,
.guide-editor {
  max-width: 880px;
  margin: 0 auto var(--sp-5);
  padding: 24px 28px;
  border: 1px solid var(--border);
  border-radius: var(--r-card);
  background: var(--bg-surface);
  box-shadow: var(--shadow-1);
}

.gs-title {
  margin: 0 0 18px;
  padding-bottom: 12px;
  border-bottom: 1px solid var(--border);
  color: var(--text-1);
  font-size: 18px;
  font-weight: 700;
}

.gs-sec + .gs-sec {
  margin-top: 18px;
}

.gs-sec h3 {
  margin: 0 0 8px;
  color: var(--accent);
  font-size: var(--fs-md);
  font-weight: 700;
}

.gs-sec ul,
.gs-sec ol {
  margin: 0;
  padding-left: 20px;
  color: var(--text-1);
  font-size: var(--fs-md);
  line-height: 1.75;
}

.gs-summary {
  margin: 0;
  color: var(--text-1);
  font-size: var(--fs-md);
  line-height: 1.8;
  white-space: pre-wrap;
}

.guide-editor {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.ge-field {
  display: flex;
  flex-direction: column;
  gap: 6px;
  color: var(--text-2);
  font-size: var(--fs-sm);
  font-weight: 600;
}

.ge-foot {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
  padding-top: 8px;
  border-top: 1px solid var(--border);
}

.caret {
  margin-left: 3px;
}

.paid {
  margin-left: 5px;
  padding: 0 5px;
  border-radius: var(--r-xs);
  background: rgb(0 0 0 / 20%);
  font-size: 10px;
  font-style: normal;
  line-height: 15px;
}
</style>
