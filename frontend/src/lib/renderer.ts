/**
 * 课件转图前置校验（已全面切换为内置「PPT → PDF → 图片」免外部依赖通道）。
 *
 * `.pptx`、`.ppt`、`.pdf` 与幻灯片图片均支持直接转为 PDF 并逐页切出高清图片，
 * 不再拦截提示安装 Office / WPS / LibreOffice。
 */

export function canSkipRenderer(_kind?: string, _ppt?: string): boolean {
  return true
}

export async function ensureRenderer(_kind?: string, _ppt?: string): Promise<boolean> {
  return true
}
