/**
 * 数据源：本机产物（`output/` + `.work/`，由 `backend/server.py` 提供）。
 *
 * **这是界面唯一的数据源。** 以前还有一个 `stores/project.ts` 装着示例数据
 * （6 章 296 页假课件、假习题、假答疑），界面在连不上后端时拿它兜底——
 * 结果是老师看到的"课件"根本不是自己的 PPT。示例数据已经删掉：
 * 连不上后端就显示空状态与启动命令，宁可空着也不拿假数据糊弄。
 */
import { defineStore } from 'pinia'

import { ApiError, api, type Catalog, type CourseDetail, type Knowledge, type KnowledgeGenerateResult, type CourseSummary, type Health, type ImportedFile, type JobInfo, type JobKind, type NotesHistory, type NotesWriteResult, type PageDetail, type ScriptWriteResult, type SourceInfo, type SpeechRateReport, type StartBatchJobPayload, type StartJobPayload } from '@/api/client'

export type LiveStatus = 'idle' | 'connecting' | 'online' | 'offline'

/**
 * 课程（大课程）里的一章 = 一个 PPT。
 * 生成过的有 `summary`（产物目录），导入了还没生成的只有 `imported`（data/imported 里那份文件）。
 * 章的 id 两边一致：产物目录名 = 导入文件名去掉扩展名。
 */
export interface ChapterItem {
  id: string
  summary: CourseSummary | null
  imported: ImportedFile | null
}

export interface CourseGroup {
  id: string
  name: string
  chapters: ChapterItem[]
  /** 「未归类」：不是真的课程，不能改名、删除 */
  virtual: boolean
}

/** 「未归类」这一组的 id（后端没有这门课，界面自己拼的） */
export const UNASSIGNED = '__unassigned'
const CURRENT_GROUP_KEY = 'ta.currentGroup'

let jobsInFlight: Promise<void> | null = null
let finishTimer: number | null = null
let pageReq = 0
let histReq = 0

function readStored(key: string): string {
  try {
    return localStorage.getItem(key) ?? ''
  } catch {
    return ''
  }
}

function stem(name: string): string {
  return name.replace(/\.(pptx?|pdf|zip)$/i, '')
}

/**
 * 当前选中的课记在本地：老师选了「样例-第1章」去看播放器，刷新一下又跳回第一门课
 * （那门课恰好没有成片），看起来就像"视频没生成"。键名与 ui store 的 ta.* 一致。
 */
const CURRENT_COURSE_KEY = 'ta.currentCourse'

export const useLiveStore = defineStore('live', {
  state: () => ({
    status: 'idle' as LiveStatus,
    error: '' as string,
    health: null as Health | null,
    source: null as SourceInfo | null,
    courses: [] as CourseSummary[],
    currentId: '' as string,
    detail: null as CourseDetail | null,
    detailLoading: false,
    page: null as PageDetail | null,
    pageLoading: false,
    /** 讲义编辑：草稿、脏标记、保存结果与历史版本 */
    notesDraft: '' as string,
    notesDirty: false,
    saving: false,
    lastSaved: null as NotesWriteResult | null,
    history: null as NotesHistory | null,
    scriptDraft: '' as string,
    scriptDirty: false,
    scriptSaved: null as ScriptWriteResult | null,
    scriptHistory: null as NotesHistory | null,
    /** 实测语速（按需触发，读 28 个 mp3 头，不联网） */
    speechRate: null as SpeechRateReport | null,
    speechRateLoading: false,
    /** 任务编排：可发起的类型、最近的任务、当前正在跑的那个 */
    jobKinds: [] as JobKind[],
    jobSources: {} as Record<string, string>,
    jobs: [] as JobInfo[],
    starting: false,
    /** 已导入但可能还没生成的课件（data/imported/） */
    imported: [] as ImportedFile[],
    /** 课程清单：哪门课程装哪几章（`.work/courses.json`） */
    catalog: { courses: [], unassigned: [] } as Catalog,
    /** 当前选中的课程（大课程）；空 = 跟着当前这一章走 */
    groupId: readStored(CURRENT_GROUP_KEY),
    /**
     * 正在出题的课程（请求还在路上）。放在这里而不是习题页里：出题要几十秒，
     * 老师切到别的页再回来，习题页是新建的，不知道有题在出，读到的还是旧列表；
     * 等题出完，「已生成」的提示照样弹出来，列表却不动，「生成」按钮也不再转圈，再点一次就又出一遍
     */
    exerciseGenerating: [] as string[],
    /** 出题请求每结束一次加一：习题页据此重新读取 */
    exerciseVersion: 0,
    /** 正在抽知识点的章（同出题：要几十秒，切走再回来也要知道） */
    knowledgeGenerating: [] as string[],
    /** 某一章的知识点变了就加一：知识图谱据此重新读取 */
    knowledgeVersion: 0,
    /** 导入后排队渲染画面的课件还剩几份：大于 0 时继续盯任务列表（两份之间有一小段没有任务在跑） */
    pendingRenders: 0,
    /** 正在自动渲染或排队渲染画面的章节 ID（精确提示「正在自动渲染画面」） */
    pendingRenderCourses: [] as string[],
    /** 盯任务收尾的轮询句柄（全局只开一个） */
    jobTimer: undefined as number | undefined,
  }),

  getters: {
    online: (state) => state.status === 'online',
    /** 课程清单 + 每章的产物概览或导入文件，「未归类」放最后 */
    groups(state): CourseGroup[] {
      const summaries = new Map(state.courses.map((c) => [c.id, c]))
      const files = new Map(state.imported.filter((f) => f.kind === 'ppt').map((f) => [stem(f.name), f]))
      const chapter = (id: string): ChapterItem => ({
        id,
        summary: summaries.get(id) ?? null,
        imported: summaries.has(id) ? null : (files.get(id) ?? null),
      })
      const list: CourseGroup[] = state.catalog.courses.map((c) => ({
        id: c.id,
        name: c.name,
        chapters: c.chapters.map(chapter),
        virtual: false,
      }))
      if (state.catalog.unassigned.length) {
        list.push({ id: UNASSIGNED, name: '未归类', chapters: state.catalog.unassigned.map(chapter), virtual: true })
      }
      return list
    },
    /** 当前课程：选过的那门还在就用它，否则用当前这一章所在的那门，再不行第一门 */
    currentGroup(): CourseGroup | undefined {
      const groups = this.groups
      return (
        groups.find((g) => g.id === this.groupId) ??
        groups.find((g) => g.chapters.some((c) => c.id === this.currentId)) ??
        groups[0]
      )
    },
    /** 某一章在哪门课程里（「未归类」返回 UNASSIGNED） */
    groupOf(): (chapterId: string) => CourseGroup | undefined {
      return (chapterId: string) => this.groups.find((g) => g.chapters.some((c) => c.id === chapterId))
    },
    /** 探测过、但一个能用的渲染引擎都没有（新课件出不了图）。没探测过不算 */
    noRenderer: (state) => Boolean(state.health?.renderer) && !state.health?.renderer?.active,
    hasCourses: (state) => state.courses.length > 0,
    currentCourse(state): CourseSummary | undefined {
      return state.courses.find((c) => c.id === state.currentId)
    },
    /** 这门课能播真实音频吗（有 audio/page_*.mp3） */
    currentHasAudio(state): boolean {
      const course = state.courses.find((c) => c.id === state.currentId)
      return (course?.artifacts.audio ?? 0) > 0
    },
    /**
     * 课件里的某一章叫什么（**PPT 的真名**）。
     * 产物目录名就是章名，而课件包里那一章的 `.ppt` 文件名通常也是章名——
     * 所以用"去掉扩展名相等"来对上；对不上返回 null，界面就退回课程名。
     */
    pptNameFor(state) {
      return (courseTitle: string): string | null => {
        const chapters = state.source?.chapters ?? []
        const bare = (name: string) => name.replace(/\.(ppt|pptx)$/i, '').trim()
        const hit = chapters.find((c) => bare(c.name) === courseTitle.trim())
        return hit?.name ?? null
      }
    },
    /** 课件包名（`data/ppt.zip`）+ 章数，课程页与产物页的副标题用它 */
    coursewareLabel(state): string {
      const source = state.source
      if (!source?.present) return ''
      const zip = (source.zip ?? 'ppt.zip').split(/[\\/]/).pop() ?? 'ppt.zip'
      const chapters = source.chapters ?? []
      return `${zip} · ${chapters.length} 章 · ${source.mb ?? 0} MB`
    },
    /** 右上角 chip：**写当前课件的名字**（去掉 .ppt/.pptx 后缀，完整文件名留在悬停提示里） */
    sourceLabel(state): string {
      if (state.status === 'connecting') return '正在连接本机服务'
      if (state.status !== 'online') return '本机服务未连接'
      const course = state.courses.find((c) => c.id === state.currentId) ?? state.courses[0]
      if (!course) return '暂无课程'
      return course.title.replace(/\.(pptx?)$/i, '')
    },
    /** 课程标题 → 对应 PPT 的文件名（课件包里找不到同名 PPT 就用标题本身） */
    pptNameOf(state): (title: string) => string {
      const bare = (name: string) => name.replace(/\.(ppt|pptx)$/i, '').trim()
      const chapters = state.source?.chapters ?? []
      return (title: string) => chapters.find((c) => bare(c.name) === title.trim())?.name ?? title
    },
    /** 所有进行中或排队中的任务 */
    runningJobs(state): JobInfo[] {
      return state.jobs.filter((j) => j.status === 'running' || j.status === 'queued')
    },
    /**
     * **当前这门课**正在跑（或排队中）的任务（有的话界面显示进度条与停止按钮、禁用生成按钮）。
     *
     * 以前是「任何一个在跑的任务」：第 1 章在合成音频，打开第 5 章也显示第 1 章的进度条，
     * 第 5 章的生成按钮全灰——老师以为不能同时做两门课。
     */
    activeJob(state): JobInfo | undefined {
      return state.jobs.find((j) => (j.status === 'running' || j.status === 'queued') && j.courseId === state.currentId)
    },
    /** 其他课程正在跑或排队中的任务（只做提示，不挡当前这门课） */
    otherJobs(state): JobInfo[] {
      return state.jobs.filter((j) => (j.status === 'running' || j.status === 'queued') && j.courseId !== state.currentId)
    },
    /** 某章是否正处于自动渲染或排队渲染画面中 */
    isRenderPending(state): (courseId: string) => boolean {
      return (courseId: string) =>
        Boolean(courseId) &&
        (state.pendingRenderCourses.includes(courseId) ||
          state.jobs.some((j) => j.status === 'running' && j.kind === 'render' && j.courseId === courseId))
    },
  },

  actions: {
    /** 探测本机 API。失败不抛错——界面要能一直在没有后端的情况下跑。 */
    async connect() {
      // 已经在线时静默刷新，不要把 status 切回 connecting 导致整个界面与侧栏闪烁空白
      if (this.status !== 'online') this.status = 'connecting'
      this.error = ''
      try {
        this.health = await api.health(6000)
        this.status = 'online'
        await Promise.all([this.loadCourses(), this.loadSource(), this.loadJobKinds(), this.loadJobs(), this.loadImported(), this.loadCatalog()])
        this.knowledgeVersion += 1
        this.exerciseVersion += 1
        this.watchJobs()
      } catch (error) {
        this.status = 'offline'
        this.error = error instanceof ApiError ? error.message : String(error)
        // 连不上就别留着上一次的探测结果：向导第 1 步、设置页会把旧的引擎列表当成现在的状态显示
        this.health = null
      }
      return this.status
    },

    /** 只重新探测一次（渲染引擎、依赖）：老师刚装好 LibreOffice 时用，不重载课程与任务 */
    async refreshHealth() {
      try {
        this.health = await api.health(6000)
      } catch {
        /* 连不上就留着上一次的结果 */
      }
      return this.health
    },

    /**
     * 盯住在跑的任务：**任务一结束就自动刷新产物列表**。
     *
     * 为什么需要：导入课件后立刻刷新列表是没用的——`output/<课>/` 要等任务跑完才出现，
     * 所以老师看到的是"导入完什么都没有，刷新一下才出来"。这个轮询把那一刻补上。
     */
    watchJobs() {
      if (this.jobTimer || typeof window === 'undefined') return
      this.jobTimer = window.setInterval(() => {
        if (
          this.pendingRenders > 0 ||
          this.pendingRenderCourses.length > 0 ||
          this.jobs.some((job) => job.status === 'running' || job.status === 'queued')
        ) {
          void this.loadJobs()
        }
      }, 1200)
    },

    /**
     * 有任务刚收尾：可能多了一门课、多了一批产物、导入的课件从「待生成」变成了课程。
     *
     * 由 `loadJobs` 在发现「上次还在跑、这次不跑了」时调用。以前这件事只在上面的定时器里判断，
     * 而课程页自己也每 1.5 秒拉一次任务列表：它先拉到「已完成」，定时器再看时已经没有在跑的任务，
     * 就不刷新了。实测导入课件、文本预检跑完以后，课程页一直停在「暂无已生成的课程」，要手动点刷新。
     */
    async afterJobsFinished() {
      // 课程 → 源课件的记录也要跟着刷：以前只在连上本机服务时拉一次，导入的课跑完以后
      // 编辑器手里还是旧表，查不到这门课用的课件，「重新生成」退回了 data/ppt.zip
      await Promise.all([this.loadCourses(), this.loadSource(), this.loadImported(), this.loadJobKinds(), this.loadCatalog()])
      await this.refreshCurrent()
      this.knowledgeVersion += 1
      this.exerciseVersion += 1
    },

    async loadCatalog() {
      if (this.status !== 'online') return
      try {
        this.catalog = await api.catalog()
      } catch {
        /* 清单拿不到：所有章都显示在「未归类」里也能用 */
        this.catalog = { courses: [], unassigned: this.courses.map((c) => c.id) }
      }
      // 清理已失效的课程缓存（例如删光课程或切换到全新空数据目录）
      if (this.groupId && !this.groups.some((g) => g.id === this.groupId)) {
        this.groupId = ''
        try {
          localStorage.removeItem(CURRENT_GROUP_KEY)
        } catch {
          /* ignore */
        }
      }
    },

    /** 选一门课程：当前这一章不在里面就换成这门课里第一章生成过的 */
    async selectGroup(id: string) {
      this.groupId = id
      try {
        localStorage.setItem(CURRENT_GROUP_KEY, id)
      } catch {
        /* 存不了不影响使用 */
      }
      const group = this.groups.find((g) => g.id === id)
      if (!group || group.chapters.some((c) => c.id === this.currentId)) return
      const first = group.chapters.find((c) => c.summary)
      if (first) await this.selectCourse(first.id)
    },

    async loadImported() {
      if (this.status !== 'online') return
      try {
        this.imported = (await api.imported()).files
      } catch {
        this.imported = []
      }
    },

    async loadCourses(retryOnTimeout = true): Promise<void> {
      if (this.status !== 'online') return
      try {
        const data = await api.courses()
        this.courses = data.courses
        if (!this.courses.length) {
          this.currentId = ''
          this.detail = null
          this.page = null
          try {
            localStorage.removeItem(CURRENT_COURSE_KEY)
          } catch {
            /* ignore */
          }
          return
        }
        // 上次选的那门课还在就用它；否则优先留在当前课程里的另一章，再退回第一门
        const remembered = localStorage.getItem(CURRENT_COURSE_KEY)
        const keep = Boolean(this.currentId) && this.courses.some((c) => c.id === this.currentId)
        if (!keep) {
          const sameGroup = this.currentGroup?.chapters.find((c) => c.summary && this.courses.some((x) => x.id === c.id))
          const hit =
            (sameGroup ? this.courses.find((c) => c.id === sameGroup.id) : undefined) ??
            this.courses.find((c) => c.id === remembered) ??
            this.courses[0]
          await this.selectCourse(hit.id)
        }
      } catch (error) {
        if (retryOnTimeout && error instanceof ApiError && error.status === 0) {
          await new Promise((r) => setTimeout(r, 600))
          return this.loadCourses(false)
        }
        this.error = error instanceof ApiError ? error.message : String(error)
      }
    },

    async loadSource() {
      if (this.status !== 'online') return
      try {
        this.source = await api.source()
      } catch {
        this.source = null
      }
    },

    /* ------------------------------------------------------------ 任务编排 */

    async loadJobKinds() {
      if (this.status !== 'online') return
      try {
        const data = await api.jobKinds()
        this.jobKinds = data.kinds
        this.jobSources = data.sources ?? {}
      } catch {
        this.jobKinds = []
      }
    },

    /** 拉任务列表。单飞去重 + 渲染收尾防抖，避免批量渲染每完一份触发全量刷新风暴 */
    async loadJobs() {
      if (this.status !== 'online') return
      if (jobsInFlight) return jobsInFlight
      jobsInFlight = (async () => {
        try {
          const wasRunning = new Set(this.jobs.filter((job) => job.status === 'running' || job.status === 'queued').map((job) => job.id))
          const prevDone = new Set(this.jobs.filter((job) => job.status !== 'running' && job.status !== 'queued').map((job) => job.id))
          const wasPending = this.pendingRenders
          const wasPendingCourses = new Set(this.pendingRenderCourses)
          const data = await api.jobs()
          this.jobs = data.jobs
          this.pendingRenders = data.pendingRenders ?? 0
          this.pendingRenderCourses = data.pendingRenderCourses ?? []
          const finishedRunning = this.jobs.some(
            (job) => wasRunning.has(job.id) && job.status !== 'running' && job.status !== 'queued',
          )
          // 极快渲染（如 PDF / 少页 PPT）可能在两次轮询之间起跑并结束，wasRunning 没抓到也要触发刷新
          const renderDropped =
            (wasPending > 0 && this.pendingRenders < wasPending) ||
            [...wasPendingCourses].some((cid) => !this.pendingRenderCourses.includes(cid)) ||
            (wasPending > 0 && this.jobs.some((job) => job.kind === 'render' && job.status !== 'running' && !prevDone.has(job.id)))
          if (finishedRunning || renderDropped) {
            if (finishTimer) window.clearTimeout(finishTimer)
            finishTimer = window.setTimeout(() => {
              finishTimer = null
              void this.afterJobsFinished()
            }, 500)
          }
        } catch {
          /* 任务列表拿不到不影响看产物 */
        } finally {
          jobsInFlight = null
        }
      })()
      return jobsInFlight
    },

    /** 发起真实任务。返回 job；跑起来之后由界面轮询 loadJobs 看进度。 */
    async startJob(payload: StartJobPayload): Promise<JobInfo | null> {
      this.starting = true
      try {
        const job = await api.startJob(payload)
        await this.loadJobs()
        this.watchJobs()
        return job
      } catch (error) {
        this.error = error instanceof ApiError ? error.message : String(error)
        return null
      } finally {
        this.starting = false
      }
    },

    /** 按大课程的全部章节或显式 chapterIds 发起批量任务。后端返回的子任务仍是普通 JobInfo。 */
    async startBatchJob(groupId: string, payload: StartBatchJobPayload): Promise<{ jobs: JobInfo[]; total: number } | null> {
      this.starting = true
      try {
        const result = await api.startBatchJob(groupId, payload)
        await this.loadJobs()
        this.watchJobs()
        return { jobs: result.jobs, total: result.total }
      } catch (error) {
        this.error = error instanceof ApiError ? error.message : String(error)
        return null
      } finally {
        this.starting = false
      }
    },

    /**
     * 把导入的课件排队渲染成图片：渲完课件页就有幻灯片画面，不用先生成。
     * 后端一次渲染一份；没有渲染引擎就不排（课件页照旧显示文字）。失败不打扰老师。
     */
    async renderImported(paths: string[]): Promise<number> {
      if (!paths.length || this.status !== 'online') return 0
      try {
        const { queued } = await api.renderImported(paths)
        if (queued > 0) {
          this.pendingRenders = Math.max(this.pendingRenders, queued)
          const stems = paths
            .map((p) => stem(p.split(/[\\/]/).pop() ?? ''))
            .filter(Boolean)
          this.pendingRenderCourses = [...new Set([...this.pendingRenderCourses, ...stems])]
          this.watchJobs()
          void this.loadJobs()
        }
        return queued
      } catch {
        return 0
      }
    },

    async stopJob(id: string): Promise<JobInfo | null> {
      try {
        const job = await api.stopJob(id)
        await this.loadJobs()
        return job
      } catch (error) {
        this.error = error instanceof ApiError ? error.message : String(error)
        return null
      }
    },

    /** 一键停止全部运行中与排队中任务（先清队列再停进程，避免误拉起下一章计费） */
    async stopAllJobs(): Promise<number | null> {
      try {
        const res = await api.stopAllJobs()
        this.jobs = res.jobs
        this.pendingRenders = 0
        this.pendingRenderCourses = []
        await this.loadJobs()
        return res.stopped
      } catch (error) {
        this.error = error instanceof ApiError ? error.message : String(error)
        return null
      }
    },

    /** 按原参数重试失败或已停止的任务 */
    async retryJob(id: string): Promise<JobInfo | null> {
      this.starting = true
      try {
        const job = await api.retryJob(id)
        await this.loadJobs()
        this.watchJobs()
        return job
      } catch (error) {
        this.error = error instanceof ApiError ? error.message : String(error)
        return null
      } finally {
        this.starting = false
      }
    },

    /** 清理已结束的历史任务记录 */
    async clearFinishedJobs(): Promise<number | null> {
      try {
        const res = await api.clearFinishedJobs()
        this.jobs = res.jobs
        return res.cleared
      } catch (error) {
        this.error = error instanceof ApiError ? error.message : String(error)
        return null
      }
    },

    /** 拉某个任务的详情（含日志尾部），界面展开日志时用 */
    async jobDetail(id: string): Promise<JobInfo | null> {
      try {
        return await api.job(id)
      } catch {
        return null
      }
    },

    /**
     * 任务做完后，把正在看的这门课与这一页重新取一遍。
     *
     * 以前只刷新课程列表：对一门还没有页面的课做完文本预检，页头已经是「第 1 / 28 页」，
     * 舞台却还是「本页暂无渲染图」——逐页明细和当前页都还是任务开始前取的空数据。
     * 讲义 / 讲稿有没保存的改动时不重取这一页，免得把老师正在改的内容冲掉。
     */
    /**
     * 只重取当前这门课的逐页明细（左侧缩略图的超出/低于目标标记、各页字数都在里面）。
     *
     * 以前保存讲义/讲稿后只刷新课程列表（概览），逐页明细还是打开时的：
     * 把第 2 页讲稿从 364 字改到 313 字，右边已经「字数状态 正常」，左侧缩略图还挂着「超出目标」的点。
     */
    async reloadDetail(): Promise<boolean> {
      const id = this.currentId
      if (!id || this.status !== 'online') return false
      try {
        const detail = await api.course(id)
        if (this.currentId === id) this.detail = detail
        return true
      } catch {
        return false
      }
    },

    async refreshCurrent() {
      if (!this.currentId || this.status !== 'online') return
      if (!(await this.reloadDetail())) return
      const rows = this.detail?.pageRows ?? []
      if (!rows.length || this.notesDirty || this.scriptDirty) return
      const index = this.page?.index ?? rows[0].index
      await this.selectPage(rows.some((r) => r.index === index) ? index : rows[0].index)
    },

    async selectCourse(id: string) {
      pageReq += 1
      histReq += 1
      this.currentId = id
      try {
        localStorage.setItem(CURRENT_COURSE_KEY, id)
      } catch {
        /* ignore */
      }
      // 从别处（标题栏、搜索、任务页）换到另一门课程里的章：当前课程跟着换
      const group = this.groupOf(id)
      if (group && group.id !== this.currentGroup?.id) {
        this.groupId = group.id
        try {
          localStorage.setItem(CURRENT_GROUP_KEY, group.id)
        } catch {
          /* 存不了不影响使用 */
        }
      }
      this.detail = null
      this.detailLoading = true
      this.page = null
      this.notesDraft = ''
      this.notesDirty = false
      this.scriptDraft = ''
      this.scriptDirty = false
      this.history = null
      this.scriptHistory = null
      this.lastSaved = null
      this.scriptSaved = null
      this.speechRate = null
      try {
        const detail = await api.course(id)
        if (this.currentId === id) this.detail = detail
      } catch (error) {
        if (this.currentId === id) this.error = error instanceof ApiError ? error.message : String(error)
      } finally {
        if (this.currentId === id) this.detailLoading = false
      }
    },

    /** 这一章的知识点换了（生成、编辑、清空）：当前明细跟着换，知识图谱重新读 */
    setKnowledge(chapterId: string, knowledge: Knowledge) {
      if (this.detail?.id === chapterId) this.detail = { ...this.detail, knowledge }
      this.knowledgeVersion += 1
    },

    /** 让模型抽这一章的知识点。出错抛 ApiError，由调用方提示 */
    async generateKnowledge(chapterId: string): Promise<KnowledgeGenerateResult | null> {
      if (this.knowledgeGenerating.includes(chapterId)) return null
      this.knowledgeGenerating = [...this.knowledgeGenerating, chapterId]
      try {
        const result = await api.generateKnowledge(chapterId)
        this.setKnowledge(chapterId, result.knowledge)
        return result
      } finally {
        this.knowledgeGenerating = this.knowledgeGenerating.filter((x) => x !== chapterId)
      }
    },

    /** 量实测语速：读真实 mp3 时长与讲稿字数对账（只读，不联网） */
    async measureSpeechRate() {
      if (!this.currentId) return null
      this.speechRateLoading = true
      try {
        this.speechRate = await api.speechRate(this.currentId)
        return this.speechRate
      } catch (error) {
        this.error = error instanceof ApiError ? error.message : String(error)
        return null
      } finally {
        this.speechRateLoading = false
      }
    },

    /**
     * 丢掉这一页没保存的改动，回到磁盘上的内容。
     * 「放弃修改」离开后再回到同一页时页面不会重新加载（页码没变），
     * 不在这里清掉，刚放弃的字和「未保存」标记都还在。
     */
    discardDrafts() {
      this.notesDraft = this.page?.noteFile || this.page?.note || ''
      this.notesDirty = false
      this.scriptDraft = this.page?.speechFile || this.page?.script || ''
      this.scriptDirty = false
    },

    /** 按页码取真实的一页：讲义、讲稿、幻灯片图、音频、字幕都在里面 */
    async selectPage(index: number) {
      const courseId = this.currentId
      if (!courseId) return
      const req = ++pageReq
      this.pageLoading = true
      try {
        const loaded = await api.page(courseId, index)
        if (req !== pageReq || this.currentId !== courseId) return
        this.page = loaded
        this.notesDraft = loaded.noteFile || loaded.note || ''
        this.notesDirty = false
        this.lastSaved = null
        this.scriptDraft = loaded.speechFile || loaded.script || ''
        this.scriptDirty = false
        this.scriptSaved = null
        void this.loadHistory(index)
      } catch (error) {
        if (req !== pageReq || this.currentId !== courseId) return
        this.error = error instanceof ApiError ? error.message : String(error)
        this.page = null
      } finally {
        if (req === pageReq) this.pageLoading = false
      }
    },

    async loadHistory(index?: number) {
      const courseId = this.currentId
      const target = index ?? this.page?.index
      if (!courseId || !target) return
      const req = ++histReq
      const [notesHist, scriptHist] = await Promise.all([
        api.notesHistory(courseId, target).catch(() => null),
        api.scriptHistory(courseId, target).catch(() => null),
      ])
      if (req !== histReq || this.currentId !== courseId || (this.page && this.page.index !== target)) return
      this.history = notesHist
      this.scriptHistory = scriptHist
    },

    /**
     * 保存讲义。返回后端用**真实 pacing 模块**重算的结果：
     * 字数 / 时长 / 是否超预算 / 下游哪些环节过期。保存后不重读整页，避免抽屉闪一下。
     */
    async saveNotes(syncScript = false): Promise<NotesWriteResult | null> {
      const courseId = this.currentId
      const page = this.page
      if (!courseId || !page) return null
      const snap = this.notesDraft
      this.saving = true
      try {
        const result = await api.saveNotes(courseId, page.index, { text: snap, syncScript })
        const samePage = this.currentId === courseId && this.page?.index === page.index
        if (!samePage) {
          void Promise.all([this.loadCourses(), this.reloadDetail()])
          return result
        }
        const editedDuringSave = this.notesDraft !== snap
        if (!editedDuringSave) this.notesDirty = false
        if (result.scriptSync?.synced) {
          const curNotes = this.notesDraft
          // 讲稿被重写了：重读这一页，讲稿页签、字数、时长一起更新，同时保留在途期间的讲义输入
          await this.selectPage(page.index)
          if (editedDuringSave && this.currentId === courseId && this.page?.index === page.index) {
            this.notesDraft = curNotes
            this.notesDirty = true
          }
          this.lastSaved = result
          void Promise.all([this.loadCourses(), this.reloadDetail()])
          return result
        }
        this.lastSaved = result
        if (this.page) {
          this.page.noteFile = snap
          // 仅保存讲义（未同步讲稿）时只更新讲义字数 notesChars，不能把讲义字数覆盖到讲稿字数 chars / speechChars 上
          this.page.notesChars = result.chars
        }
        await this.loadHistory(page.index)
        // 课程概览里的字数/超支页数也变了，顺手刷新
        void Promise.all([this.loadCourses(), this.reloadDetail()])
        return result
      } catch (error) {
        this.error = error instanceof ApiError ? error.message : String(error)
        return null
      } finally {
        this.saving = false
      }
    },

    /** 保存讲稿（或从历史版本还原）。后端会同步时长表、报告与缓存，这里重读这一页。 */
    async saveScript(restore?: string): Promise<ScriptWriteResult | null> {
      const courseId = this.currentId
      const page = this.page
      if (!courseId || !page) return null
      const snap = this.scriptDraft
      this.saving = true
      try {
        const payload = restore ? { restore } : { text: snap }
        const result = await api.saveScript(courseId, page.index, payload)
        const samePage = this.currentId === courseId && this.page?.index === page.index
        if (!samePage) {
          void Promise.all([this.loadCourses(), this.reloadDetail()])
          return result
        }
        const editedDuringSave = !restore && this.scriptDraft !== snap
        if (!result.unchanged) {
          const notes = this.notesDraft
          const notesDirty = this.notesDirty
          const curScript = this.scriptDraft
          await this.selectPage(page.index)
          if (this.currentId === courseId && this.page?.index === page.index) {
            if (notesDirty) {
              this.notesDraft = notes
              this.notesDirty = true
            }
            if (editedDuringSave) {
              this.scriptDraft = curScript
              this.scriptDirty = true
            }
          }
          void Promise.all([this.loadCourses(), this.reloadDetail()])
        } else if (!editedDuringSave) {
          this.scriptDirty = false
        }
        this.scriptSaved = result
        return result
      } catch (error) {
        this.error = error instanceof ApiError ? error.message : String(error)
        return null
      } finally {
        this.saving = false
      }
    },

    /** 把一条待复核标成已复核 / 撤销 */
    async markReview(flagId: string, resolved: boolean): Promise<boolean> {
      if (!this.currentId) return false
      try {
        await api.markReview(this.currentId, flagId, resolved)
        await Promise.all([this.loadCourses(), this.reloadDetail()])
        if (this.page) {
          this.page.review = (this.page.review ?? []).filter((r) => r.id !== flagId)
          if (!this.page.review.length) this.page.review = null
        }
        return true
      } catch (error) {
        this.error = error instanceof ApiError ? error.message : String(error)
        return false
      }
    },

    /** 从历史版本还原（会把当前版本先备份，所以还原本身也可撤销） */
    async restoreNotes(name: string) {
      const courseId = this.currentId
      if (!courseId || !this.page) return null
      const index = this.page.index
      this.saving = true
      try {
        const result = await api.saveNotes(courseId, index, { restore: name })
        this.saving = false
        if (this.currentId === courseId && this.page?.index === index) {
          const script = this.scriptDraft
          const scriptDirty = this.scriptDirty
          await this.selectPage(index)
          if (scriptDirty && this.currentId === courseId && this.page?.index === index) {
            this.scriptDraft = script
            this.scriptDirty = true
          }
          this.lastSaved = result
        }
        void Promise.all([this.loadCourses(), this.reloadDetail()])
        return result
      } catch (error) {
        this.error = error instanceof ApiError ? error.message : String(error)
        this.saving = false
        return null
      }
    },
  },
})
