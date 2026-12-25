/**
 * 图像标注页（框选 / 问答）共享的快捷键规则。
 *
 * 只包含纯判断：不读写 DOM 状态、不触发业务动作，保证两个视图对以下语义保持一致：
 * - 文本输入控件（INPUT / TEXTAREA / contentEditable）保留原生键盘行为；
 * - SELECT 不视为文本输入控件，残留焦点不会吞掉 A/D/Space；
 * - A/D 优先按物理键 event.code 识别，键盘布局、CapsLock、输入法开启时依然稳定；
 * - Space 是唯一确认键，Ctrl/Meta/Alt 组合与输入法组合期间都不触发；
 * - 输入法组合期间不响应任何页面快捷键。
 */

export type ImageNavigation = 'prev' | 'next'

/** 快捷键判断所需的最小事件结构；KeyboardEvent 天然满足，也便于用普通对象验证。 */
export interface ShortcutKeyEvent {
  readonly code?: string
  readonly key?: string
  readonly ctrlKey?: boolean
  readonly metaKey?: boolean
  readonly altKey?: boolean
  readonly isComposing?: boolean
  /** 部分浏览器在输入法组合期间给出 keyCode 229，作为 isComposing 的兜底。 */
  readonly keyCode?: number
}

/** 快捷键判断所需的元素结构。 */
export interface ShortcutTarget {
  readonly tagName?: string
  readonly type?: string
  readonly isContentEditable?: boolean
}

/** 不承载文字输入的 INPUT 类型：它们的 Space/A/D 不属于文字编辑语义。 */
const NON_TEXT_INPUT_TYPES = new Set([
  'button',
  'checkbox',
  'color',
  'file',
  'hidden',
  'image',
  'radio',
  'range',
  'reset',
  'submit',
])

/**
 * 当前键盘事件目标是否正在输入文字。
 * SELECT（项目下拉框）刻意排除：选择项目后 A/D/Space 应立即恢复为全局快捷键。
 */
export function isTextEntryTarget(
  target: EventTarget | ShortcutTarget | null | undefined,
): boolean {
  if (!target) return false

  const element = target as ShortcutTarget
  const tagName = typeof element.tagName === 'string' ? element.tagName.toUpperCase() : ''

  if (tagName === 'TEXTAREA') return true
  if (tagName === 'INPUT') {
    const inputType = typeof element.type === 'string' ? element.type.toLowerCase() : 'text'
    return !NON_TEXT_INPUT_TYPES.has(inputType)
  }
  return element.isContentEditable === true
}

/** 输入法组合期间（含 keyCode 229 兜底）不响应任何页面快捷键。 */
export function isImeComposing(event: ShortcutKeyEvent): boolean {
  return event.isComposing === true || event.keyCode === 229
}

/** Ctrl / Meta / Alt 组合留给浏览器与其它功能；Shift 不在此列，大写 A/D 仍可切图。 */
export function hasShortcutModifier(event: ShortcutKeyEvent): boolean {
  return event.ctrlKey === true || event.metaKey === true || event.altKey === true
}

/**
 * 把按键解析为上一张 / 下一张。
 * 事件带有物理键 code 时只认物理键，避免非拉丁键盘布局下把字符 'a'/'d' 误判为导航；
 * 仅在运行环境未提供 code（或 code 为空）时才回退到 event.key。
 */
export function resolveImageNavigation(event: ShortcutKeyEvent): ImageNavigation | null {
  if (hasShortcutModifier(event) || isImeComposing(event)) return null

  const code = typeof event.code === 'string' ? event.code : ''
  if (code) {
    if (code === 'KeyA') return 'prev'
    if (code === 'KeyD') return 'next'
    return null
  }

  const key = typeof event.key === 'string' ? event.key.toLowerCase() : ''
  if (key === 'a') return 'prev'
  if (key === 'd') return 'next'
  return null
}

/** Space 确认：物理键稳定识别，带 Ctrl/Meta/Alt 或处于输入法组合时一律不确认。 */
export function isSpaceConfirm(event: ShortcutKeyEvent): boolean {
  if (hasShortcutModifier(event) || isImeComposing(event)) return false

  const code = typeof event.code === 'string' ? event.code : ''
  if (code) return code === 'Space'

  const key = typeof event.key === 'string' ? event.key : ''
  return key === ' ' || key === 'Spacebar'
}

/** Escape（非输入法组合）用于退出文本输入焦点；是否取消绘制由调用方决定。 */
export function isEscapeKey(event: ShortcutKeyEvent): boolean {
  return !isImeComposing(event) && event.key === 'Escape'
}
