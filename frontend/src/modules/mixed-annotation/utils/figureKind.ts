/**
 * 截图记录类型的展示规则（图 / 表 / 公式）。
 *
 * 集中一处，避免 PDF 叠加层、删除确认、弹窗标题等位置各写一份
 * `kind === 'table' ? … : …` 的分支，新增类型时漏改其中一处。
 * 保持无副作用、无 Vue 依赖，纯函数便于复用与测试。
 */
import type { FigureKind } from '../types'

/** 叠加层与提示里使用的单字标签：图 / 表 / 式。 */
export function figureKindLabel(kind: FigureKind | null | undefined): string {
  if (kind === 'table') return '表'
  if (kind === 'formula') return '式'
  return '图'
}

/** 正文里使用的类型名：图 / 表 / 公式（用于弹窗标题、按钮文案）。 */
export function figureKindName(kind: FigureKind | null | undefined): string {
  if (kind === 'table') return '表'
  if (kind === 'formula') return '公式'
  return '图'
}

/** PDF 叠加框的配色类名，与 PdfPreview 里的 .figure-box 样式一一对应。 */
export function figureKindClass(kind: FigureKind | null | undefined): string {
  if (kind === 'table') return 'is-table'
  if (kind === 'formula') return 'is-formula'
  return 'is-figure'
}
