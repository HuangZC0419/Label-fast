/**
 * 图/表标注与公式标注的全局快捷键。
 *
 * 两者默认是 F3 / F2；用户可在「快捷键设置」里改成其它 F 键。
 * 这是浏览器级偏好（不随项目变化），保存在 localStorage；项目标签快捷键
 * 仍走服务端项目字段，两者互不覆盖。
 */

export interface CaptureShortcuts {
  /** 图片／表格标注（拖框后填写标题/备注）。 */
  figure: string
  /** 公式标注（拖框后自动编号）。 */
  formula: string
}

export const DEFAULT_CAPTURE_SHORTCUTS: CaptureShortcuts = {
  figure: 'F3',
  formula: 'F2',
}

const STORAGE_KEY = 'labelfast.captureShortcuts'

function normalizeKey(value: unknown): string {
  return typeof value === 'string' ? value.trim().toUpperCase() : ''
}

/** 读取本地配置；坏数据逐项回落到默认 F3 / F2。 */
export function loadCaptureShortcuts(): CaptureShortcuts {
  try {
    const raw = window.localStorage.getItem(STORAGE_KEY)
    if (!raw) return { ...DEFAULT_CAPTURE_SHORTCUTS }
    const parsed = JSON.parse(raw) as Partial<CaptureShortcuts>
    const figure = normalizeKey(parsed.figure)
    const formula = normalizeKey(parsed.formula)
    return {
      figure:
        figure && figure !== formula ? figure : DEFAULT_CAPTURE_SHORTCUTS.figure,
      formula:
        formula && formula !== figure ? formula : DEFAULT_CAPTURE_SHORTCUTS.formula,
    }
  } catch {
    return { ...DEFAULT_CAPTURE_SHORTCUTS }
  }
}

export function saveCaptureShortcuts(shortcuts: CaptureShortcuts): void {
  try {
    window.localStorage.setItem(STORAGE_KEY, JSON.stringify(shortcuts))
  } catch {
    // 隐私模式下只影响下次打开，本次仍使用内存中的新值。
  }
}
