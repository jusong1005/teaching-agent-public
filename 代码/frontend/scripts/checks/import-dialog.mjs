/**
 * 检查项：导入本地课件对话框。
 *
 * 为什么单独一项：老师最常做的第一件事就是"把我电脑里的 PPT 导进来"，
 * 而这个入口曾经被删过一次（示例数据时代的假对话框）。所以这里钉住三件事：
 *   ① 课程页上有「导入课件」按钮，点开是真的对话框；
 *   ② 选中一个文件之后：文件名显示出来、导入按钮可用（没选文件时不可用）；
 *   ③ 取消能关掉。
 *
 * **不上传**：真正上传+跑任务的验证在 `pnpm run verify:import`（会落盘、会起任务），
 * 这里只用 DataTransfer 塞一个内存里的假文件，检查界面行为。
 */

const FAKE_DECK = `(() => {
  const bytes = new Uint8Array([0x50, 0x4b, 0x03, 0x04, 1, 2, 3, 4])
  const file = new File([bytes], '第7章 网络安全.pptx', { type: 'application/vnd.openxmlformats-officedocument.presentationml.presentation' })
  const input = document.querySelector('.el-dialog input[type=file]')
  if (!input) return { found: false }
  const dt = new DataTransfer()
  dt.items.add(file)
  input.files = dt.files
  input.dispatchEvent(new Event('change', { bubbles: true }))
  return { found: true, count: input.files.length }
})()`

const DIALOG = `(() => {
  const dlg = [...document.querySelectorAll('.el-dialog')].pop()
  if (!dlg) return null
  const text = dlg.textContent.replace(/\\s+/g, ' ').trim()
  return {
    hasTitle: text.includes('导入课件'),
    text: text.slice(0, 90),
    /** 文件名在对话框里；**别在截断后的文本里找**（第一版就这么错的） */
    pickText: dlg.querySelector('.pick-btn')?.textContent?.replace(/\\s+/g, ' ').trim() ?? '',
    visible: dlg.offsetParent !== null,
    footer: [...document.querySelectorAll('.el-dialog__footer button')].map((b) => ({
      text: b.textContent.trim(),
      disabled: b.disabled,
    })),
  }
})()`

export default {
  name: 'import-dialog',
  title: '导入课件',
  async run(client) {
    const problems = []
    await client.goto('#/courses', { reload: true })
    await new Promise((r) => setTimeout(r, 1500))

    const opened = await client.evaluate(`(() => {
      const btn = [...document.querySelectorAll('.page-head button')].find((b) => b.textContent.includes('导入课件'))
      btn?.click()
      return Boolean(btn)
    })()`)
    if (!opened) {
      problems.push('课程页上找不到「导入课件」按钮')
      return { passed: false, details: problems }
    }
    await new Promise((r) => setTimeout(r, 900))

    const before = await client.evaluate(DIALOG)
    if (!before) {
      problems.push('点了「导入课件」没有弹出对话框')
      return { passed: false, details: problems }
    }
    if (!before.hasTitle) problems.push(`对话框标题不对：${before.text}`)
    const importBtnBefore = before.footer.find((b) => b.text === '导入')
    if (!importBtnBefore) problems.push(`对话框里没有「导入」按钮（footer=${JSON.stringify(before.footer)}）`)
    else if (!importBtnBefore.disabled) problems.push('还没选文件，「导入」就已经可点了')

    // 塞一个文件进 input
    const picked = await client.evaluate(FAKE_DECK)
    if (!picked.found) problems.push('对话框里没有文件选择框（input[type=file]）')
    await new Promise((r) => setTimeout(r, 600))

    const after = await client.evaluate(DIALOG)
    if (picked.found) {
      if (!String(after?.pickText ?? '').includes('网络安全.pptx')) {
        problems.push(`选中文件后没显示文件名：pickText=「${after?.pickText}」`)
      }
      const importBtn = after?.footer.find((b) => b.text === '导入')
      if (importBtn?.disabled) problems.push('选中文件了，「导入」还是不可点')
    }

    // 取消：EP 关掉对话框后 DOM 节点还在（只是隐藏），所以判"不可见"，不能判"不存在"
    await client.evaluate(`(() => {
      const cancel = [...document.querySelectorAll('.el-dialog__footer button')].find((b) => b.textContent.includes('取消'))
      cancel?.click()
      return true
    })()`)
    await new Promise((r) => setTimeout(r, 700))
    const stillVisible = await client.evaluate(`(() => {
      const dlg = [...document.querySelectorAll('.el-dialog')].pop()
      return dlg ? dlg.offsetParent !== null : false
    })()`)
    if (stillVisible) problems.push('点「取消」之后对话框还看得见')

    return problems.length
      ? { passed: false, details: problems }
      : {
          passed: true,
          details: [
            `入口在课程页；标题「导入课件」；选中文件前「导入」禁用、选中 ${picked.count} 个文件后可用`,
            '取消能关掉（真正上传+跑任务的验证在 pnpm run verify:import）',
          ],
        }
  },
}
