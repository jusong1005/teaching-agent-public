/**
 * 没有渲染引擎时的引导。
 *
 * 新课件要先转成图片（PowerPoint / WPS / LibreOffice 三选一）才能生成；一个都没有时，
 * 起任务只会在出图那一步失败，老师还得去翻日志。所以起「要出图」的任务之前先看一眼：
 * 没有就直接说清楚，并给出免费的 LibreOffice 的下载入口。
 */
import { ElMessageBox } from 'element-plus'

import { openExternal } from '@/lib/desktop'
import { useLiveStore } from '@/stores/live'

/**
 * LibreOffice 简体中文官网的下载页。带 `type=win-x86_64` 时主按钮直接是 64 位安装包
 * （不带时主按钮是已经不再维护的 32 位版）。后端 `ppt.LIBREOFFICE_DOWNLOAD_URL` 是同一个地址；
 * 桌面壳只允许打开这个站点（capabilities/default.json）。
 */
function detectLibreOfficeType(): string {
  if (typeof navigator !== 'undefined' && /mac/i.test(navigator.userAgent)) {
    return 'mac-aarch64'
  }
  return 'win-x86_64'
}

export const LIBREOFFICE_URL = `https://zh-cn.libreoffice.org/download/libreoffice/?type=${detectLibreOfficeType()}`

export function downloadLibreOffice() {
  void openExternal(LIBREOFFICE_URL)
}

/**
 * 起「要出图」的任务（导入后第一次生成 / 渲染）之前调用：有能用的引擎返回 true。
 *
 * `.pptx` 与标准 OLE2 `.ppt` 的文本预检只用 Python 读文字、不出图，不需要引擎，直接放行
 * （极少数非 OLE2 的 `.ppt` 若需转换，会在后台任务里如实提示）。
 * 显示的探测结果可能是打开程序时的：老师刚装好 LibreOffice，先重新探测一次再下结论。
 * 连不上本机服务时不拦（起任务那一步会如实报错）。
 */
export function canSkipRenderer(kind?: string, ppt?: string): boolean {
  const p = (ppt ?? '').trim()
  if (/\.pdf$/i.test(p)) return true
  return kind === 'dry-run' && /\.(?:pptx?|zip)$/i.test(p)
}

export async function ensureRenderer(kind?: string, ppt?: string): Promise<boolean> {
  const live = useLiveStore()
  if (canSkipRenderer(kind, ppt)) return true
  if (!live.online || !live.noRenderer) return true
  await live.refreshHealth()
  if (!live.noRenderer) return true
  try {
    await ElMessageBox.confirm(
      'PPT 需要先转成图片才能生成。若未激活 Office，可直接将 PPT 另存为 PDF 或导入幻灯片图片（免 Office 渲染），也可以安装免费的 LibreOffice。',
      '没有可用的 PPT 渲染引擎',
      { confirmButtonText: '下载 LibreOffice', cancelButtonText: '取消', type: 'warning' },
    )
    downloadLibreOffice()
  } catch {
    /* 取消 */
  }
  return false
}
