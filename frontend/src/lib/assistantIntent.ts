/**
 * AI 备课助手「自由提问」模式下的轻量意图识别：
 * 用于提示老师是否需要切到可落盘的「出题草稿」或「改写讲稿」模式。
 *
 * 原则：宁可少弹、绝不误弹。
 * - 按标点分句独立判断，前句否定不影响后句明确指令（如「不想出单选，出 3 道简答题」）；
 * - 命中动词前的短窗口内若出现否定词（不想 / 不要 / 不用 / 别 / 无需 / 不是 / 没打算等）或
 *   概念咨询词（什么是 / 为什么 / 怎么 / 如何 / 讲一下等），一律不触发提示；
 * - 避免把「出现这个问题」「如何来判断」「无损压缩原理」「方法重写」等教学讨论误判为操作指令。
 */

const CLAUSE_SPLIT_RE = /[，,。！？!?\n；;]+/

/** 动词前短窗口内的否定表达 */
const NEGATION_BEFORE_RE =
  /(?:不(?:想|要|用|必|需要|打算|准备|再|会)?|别|勿|无需|无须|没(?:想|打算|准备|要)|并非|不是(?:想|要)?|暂不|先不|先别|停止|取消|放弃|拒绝|免得)[^，,。！？!?\n；;]{0,8}$/

/** 动词前短窗口内的概念询问 / 元讨论表达（问“怎么出题/什么是重写”而非立刻执行） */
const META_QUESTION_BEFORE_RE =
  /(?:什么是|什么叫|为什么|为何|怎么(?:去|来)?|如何(?:去|来)?|怎样|聊聊|谈谈|讨论(?:一下)?|分析(?:一下)?|解释(?:一下)?|讲解(?:一下)?|讲(?:一下|讲)|介绍(?:一下)?)[^，,。！？!?\n；;]{0,6}$/

/**
 * 出题指令匹配（需配合 `matchAll` 逐个检查前置否定与元问题）：
 * - 显式动宾：`出题 / 命题 / 出卷 / 组卷`
 * - 动词 + 题型/题目名词，避开「出现 / 导出 / 输出 / 提出 / 给出结论 / 问题 / 主题 / 标题 / 这道题」
 */
const EXERCISE_ACTION_RE =
  /(?:出题|命题|出卷|组卷|(?:(?<![现导输找指列提突超引发推弹退看查算得说])出(?!现|去|口|错|发|差|示|售|版|席|场|生|身|门|国|行|色|众|奇|格|神|手|力|钱|血|汗|气|声|面|头|主意)|生成|设计|命制|编写|拟定|来(?=\s*(?:一些|几|若干|点|两|\d+|[一二三四五六七八九十]+)\s*(?:道|个|套)?))\s*(?:一些|几道|几|若干|点|\d+|[一二两三四五六七八九十]+)?\s*(?:道|个|套)?[^，,。！？!?\n；;问题分析讲解说明回答解答]{0,12}(?:(?<![问主标话议难课专])题目|(?<![问主标话议难课专这那该此每哪])题(?![目干型库])|习题|考题|试题|练习题|测试题|测验题|作业题|思考题|选择题|单选题|多选题|判断题|填空题|简答题|问答题|计算题|编程题|应用题|(?:道|个|套)\s*(?:单选|多选|判断|填空|简答|选择)))/g

/**
 * 改稿 / 改讲义指令匹配：
 * - 避开计算机/通识课程中的「方法重写 / 数据压缩 / 无损压缩 / 压缩算法 / 动态扩充」等术语。
 */
const REWRITE_ACTION_RE =
  /(?:改写|(?<![方法函数运算符虚])重写(?!方法|函数|运算符)|扩写|精简|瘦身|润色|(?:扩充|压缩)(?=[^，,。！？!?\n；;]{0,8}(?:讲稿|讲义|内容|这页|本页|字数|时长|篇幅|\d+%))|(?:修改|调整|优化|精修)(?:一下)?[^，,。！？!?\n；;]{0,6}(?:讲稿|讲义|这页|本页|这部分|口播)|(?:再)?讲得?(?:更)?(?:详细|细致|通俗|口语|接地气|简短|精炼|生动|清楚))/g

function hasPositiveClauseMatch(text: string, pattern: RegExp): boolean {
  const trimmed = text.trim()
  if (!trimmed) return false

  for (const rawClause of trimmed.split(CLAUSE_SPLIT_RE)) {
    const clause = rawClause.trim()
    if (!clause) continue

    pattern.lastIndex = 0
    for (const match of clause.matchAll(pattern)) {
      const idx = match.index ?? 0
      const prefix = clause.slice(0, idx)
      if (NEGATION_BEFORE_RE.test(prefix)) continue
      if (META_QUESTION_BEFORE_RE.test(prefix)) continue
      return true
    }
  }
  return false
}

export function detectExerciseIntent(text: string): boolean {
  return hasPositiveClauseMatch(text, EXERCISE_ACTION_RE)
}

export function detectRewriteIntent(text: string): boolean {
  return hasPositiveClauseMatch(text, REWRITE_ACTION_RE)
}
