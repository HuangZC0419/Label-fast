import { nextTick, reactive, ref, useTemplateRef, watch } from 'vue'

/** 顶栏菜单共用焦点、键盘和外部点击行为，业务动作由各自的组件处理。 */
export function useHeaderMenu(rootName: string, disabled: () => boolean) {
  const root = useTemplateRef<HTMLElement>(rootName)
  const open = ref(false)

  function close(restoreFocus = false): void {
    if (!open.value) return
    open.value = false
    // 在弹窗挂载前还原触发器焦点，以便关闭弹窗后返回原位置。
    if (restoreFocus) root.value?.querySelector<HTMLButtonElement>('[aria-haspopup="menu"]')?.focus()
  }

  function focusItem(key: string): void {
    const items = Array.from(
      root.value?.querySelectorAll<HTMLButtonElement>('button[role^="menuitem"]:enabled') ?? [],
    )
    if (!items.length) return
    const index = items.findIndex(item => item === document.activeElement)
    if (key === 'initial') {
      const checked = items.find(item => item.getAttribute('aria-checked') === 'true')
      const initial = checked ?? items[0]
      initial.focus()
    } else if (key === 'Home' || (index < 0 && key === 'ArrowDown')) {
      items[0].focus()
    } else if (key === 'End' || (index < 0 && key === 'ArrowUp')) {
      items[items.length - 1].focus()
    } else {
      const delta = key === 'ArrowDown' ? 1 : -1
      items[(index + delta + items.length) % items.length].focus()
    }
  }

  function show(key: string): void {
    if (disabled()) return
    open.value = true
    void nextTick(() => {
      if (open.value) focusItem(key)
    })
  }

  function toggle(): void {
    if (open.value) close()
    else show('initial')
  }

  function onKeydown(event: KeyboardEvent): void {
    const { key } = event
    if (!open.value) {
      if (key !== 'ArrowUp' && key !== 'ArrowDown') return
      event.preventDefault()
      show(key === 'ArrowUp' ? 'End' : 'Home')
      return
    }
    if (key === 'Tab') {
      // 浏览器继续从触发器移动到前一个或后一个控件。
      close(true)
    } else if (key === 'Escape') {
      event.preventDefault()
      event.stopPropagation()
      close(true)
    } else if (['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(key)) {
      event.preventDefault()
      focusItem(key)
    }
  }

  function onFocusout(event: FocusEvent): void {
    if (event.relatedTarget && !root.value?.contains(event.relatedTarget as Node)) close()
  }

  watch(disabled, value => {
    if (value) close()
  })

  watch(open, (value, _, onCleanup) => {
    if (!value) return
    function onPointerDown(event: PointerEvent): void {
      if (!root.value?.contains(event.target as Node)) close()
    }
    document.addEventListener('pointerdown', onPointerDown, true)
    onCleanup(() => document.removeEventListener('pointerdown', onPointerDown, true))
  })

  return reactive({ open, toggle, close, onKeydown, onFocusout })
}
