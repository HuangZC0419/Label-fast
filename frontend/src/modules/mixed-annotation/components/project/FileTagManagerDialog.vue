<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { ApiError, createFileTag, deleteFileTag } from '../../api/client'
import type { FileTagSummary } from '../../api/client'

/**
 * 全局文件分类标签管理弹窗。
 *
 * 职责边界：
 * - 只负责「标签目录」的增删（调 API、展示后端错误、把最新目录 emit 给父组件）；
 * - 标签总量、每个标签的使用数全部来自 props，组件不自行拉统计；
 * - 与单个文件打标签无关（那由文件列表的复选框经父组件完成）。
 *
 * 沿用 ProjectSettingsDialog 的做法：不 Teleport，始终渲染在 `.mx-root` 内以继承主题令牌；
 * 关闭/忙碌语义也保持一致（busy 期间不允许关闭，避免请求结果落在已关闭的弹窗上）。
 */
const props = withDefaults(
  defineProps<{
    open: boolean
    /** 当前标签目录（与文件列表勾选项同源）。 */
    tags: string[]
    /** 各标签统计，用于显示「N 份文档」与判断是否可删除。 */
    stats?: FileTagSummary[]
  }>(),
  {
    stats: () => [],
  },
)

const emit = defineEmits<{
  'update:open': [open: boolean]
  /** 目录已变化（新增/删除成功）后抛出最新标签列表。 */
  changed: [tags: string[]]
}>()

const draft = ref('')
const error = ref('')
const busy = ref(false)
/** 当前进行中的操作类型，仅用于按钮文案，避免「删除中」显示成「添加中」。 */
const busyAction = ref<'add' | 'delete' | null>(null)

const dialogRef = ref<HTMLElement | null>(null)
const inputRef = ref<HTMLInputElement | null>(null)
let restoreFocus: HTMLElement | null = null

const canAdd = computed(() => draft.value.trim().length > 0 && !busy.value)

/** 按标签名索引统计，避免模板里反复线性查找。 */
const statsByName = computed(() => {
  const map = new Map<string, FileTagSummary>()
  for (const item of Array.isArray(props.stats) ? props.stats : []) {
    map.set(item.name, item)
  }
  return map
})

/** 有多少份文件使用该标签；统计缺失（旧后端 / 尚未刷新）时按 0 处理。 */
function usageCount(name: string): number {
  const count = statsByName.value.get(name)?.documents
  return typeof count === 'number' && Number.isFinite(count) && count > 0
    ? Math.floor(count)
    : 0
}

/** 提取可直接展示的错误文案：优先后端 detail（409/400 的说明就在其中）。 */
function errorMessage(value: unknown): string {
  if (value instanceof ApiError) {
    return value.detail || value.message || `请求失败（HTTP ${value.status}）`
  }
  if (value instanceof Error && value.message) return value.message
  return '操作失败，请稍后重试。'
}

function resetState(): void {
  draft.value = ''
  error.value = ''
}

function close(): void {
  if (busy.value) return
  emit('update:open', false)
}

async function addTag(): Promise<void> {
  const name = draft.value.trim()
  if (!name || busy.value) return

  error.value = ''
  if (props.tags.includes(name)) {
    error.value = `标签「${name}」已存在。`
    return
  }

  busy.value = true
  busyAction.value = 'add'
  try {
    const tags = await createFileTag(name)
    emit('changed', tags)
    draft.value = ''
  } catch (err) {
    error.value = errorMessage(err)
  } finally {
    busy.value = false
    busyAction.value = null
  }
}

async function removeTag(name: string): Promise<void> {
  if (busy.value) return
  error.value = ''
  busy.value = true
  busyAction.value = 'delete'
  try {
    const tags = await deleteFileTag(name)
    emit('changed', tags)
  } catch (err) {
    error.value = errorMessage(err)
  } finally {
    busy.value = false
    busyAction.value = null
  }
}

/** 标签仍被文件使用时禁用删除；统计可能过期，真正被后端以 409 拒绝时上面会显示 detail。 */
function removeDisabled(name: string): boolean {
  return busy.value || usageCount(name) > 0
}

function removeTitle(name: string): string {
  const count = usageCount(name)
  return count > 0
    ? `仍有 ${count} 份文档使用该标签，无法删除`
    : `删除标签「${name}」`
}

const FOCUSABLE =
  'button:not(:disabled), [href], input:not(:disabled), select:not(:disabled), textarea:not(:disabled), [tabindex]:not([tabindex="-1"])'

watch(
  () => props.open,
  async (open) => {
    if (!open) {
      if (restoreFocus?.isConnected) restoreFocus.focus()
      restoreFocus = null
      resetState()
      return
    }
    resetState()
    restoreFocus =
      document.activeElement instanceof HTMLElement ? document.activeElement : null
    await nextTick()
    inputRef.value?.focus()
  },
)

function onKeydown(event: KeyboardEvent): void {
  if (!props.open) return

  if (event.key === 'Escape') {
    close()
    return
  }

  // 弹窗打开期间屏蔽全局 Ctrl+S，避免在背景触发保存。
  if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 's') {
    event.preventDefault()
    return
  }

  if (event.key !== 'Tab' || !dialogRef.value) return
  const focusable = dialogRef.value.querySelectorAll<HTMLElement>(FOCUSABLE)
  if (focusable.length === 0) {
    event.preventDefault()
    dialogRef.value.focus()
    return
  }
  const first = focusable[0]
  const last = focusable[focusable.length - 1]
  if (event.shiftKey && document.activeElement === first) {
    event.preventDefault()
    last.focus()
  } else if (!event.shiftKey && document.activeElement === last) {
    event.preventDefault()
    first.focus()
  }
}

// 捕获阶段监听：不依赖与工作区全局快捷键的注册顺序。
onMounted(() => window.addEventListener('keydown', onKeydown, true))
onBeforeUnmount(() => window.removeEventListener('keydown', onKeydown, true))
</script>

<template>
  <div v-if="open" class="mx-modal-backdrop" @mousedown.self="close">
    <section
      ref="dialogRef"
      class="mx-modal ftm-dialog"
      role="dialog"
      aria-modal="true"
      aria-labelledby="ftm-title"
      tabindex="-1"
    >
      <header class="ftm-head">
        <div class="ftm-head-copy">
          <span class="ftm-eyebrow">File Categories</span>
          <h2 id="ftm-title" class="ftm-title">文件分类标签</h2>
          <p class="ftm-subtitle">
            全局标签目录。在左侧文件列表勾选后，左上角统计会按标签汇总。
          </p>
        </div>
        <button
          type="button"
          class="ftm-close"
          aria-label="关闭"
          :disabled="busy"
          @click="close"
        >
          ×
        </button>
      </header>

      <form class="ftm-add" @submit.prevent="addTag">
        <label class="ftm-add-label" for="ftm-add-input">新增标签</label>
        <div class="ftm-add-row">
          <input
            id="ftm-add-input"
            ref="inputRef"
            v-model="draft"
            class="mx-input ftm-add-input"
            type="text"
            maxlength="30"
            placeholder="例如：电气装配"
            autocomplete="off"
            :disabled="busy"
          />
          <button
            type="submit"
            class="mx-btn mx-btn-primary ftm-add-btn"
            :disabled="!canAdd"
          >
            {{ busyAction === 'add' ? '添加中…' : '添加' }}
          </button>
        </div>
      </form>

      <p v-if="error" class="ftm-error" role="alert">{{ error }}</p>

      <div class="ftm-body">
        <p v-if="tags.length === 0" class="ftm-empty">
          还没有文件分类标签，先在上方添加一个。
        </p>
        <ul v-else class="ftm-list">
          <li v-for="name in tags" :key="name" class="ftm-item">
            <span class="ftm-item-name" :title="name">{{ name }}</span>
            <span class="ftm-item-usage">{{ usageCount(name) }} 份文档</span>
            <button
              type="button"
              class="ftm-remove"
              :title="removeTitle(name)"
              :aria-label="`删除标签 ${name}`"
              :disabled="removeDisabled(name)"
              @click="removeTag(name)"
            >
              删除
            </button>
          </li>
        </ul>
      </div>

      <footer class="ftm-foot">
        <span class="ftm-count">共 {{ tags.length }} 个标签</span>
        <button type="button" class="mx-btn ftm-close-btn" :disabled="busy" @click="close">
          关闭
        </button>
      </footer>
    </section>
  </div>
</template>

<style scoped>
.ftm-dialog {
  display: flex;
  flex-direction: column;
  width: min(520px, 100%);
  overflow: hidden;
}

.ftm-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  flex-shrink: 0;
  padding: 16px 18px 10px;
}

.ftm-head-copy {
  min-width: 0;
}

.ftm-eyebrow {
  display: block;
  margin-bottom: 3px;
  font-family: var(--font-mono);
  font-size: 9.5px;
  letter-spacing: 0.14em;
  text-transform: uppercase;
  color: var(--ink-3);
}

.ftm-title {
  margin: 0;
  font-size: 14px;
  font-weight: 600;
  line-height: 1.3;
  color: var(--ink);
}

.ftm-subtitle {
  margin: 4px 0 0;
  font-size: 11px;
  line-height: 1.5;
  color: var(--ink-3);
}

.ftm-close {
  display: grid;
  place-items: center;
  flex: 0 0 auto;
  width: 24px;
  height: 24px;
  padding: 0;
  border: 0;
  border-radius: var(--radius-sm);
  background: transparent;
  color: var(--ink-4);
  font-size: 17px;
  line-height: 1;
  cursor: pointer;
}

.ftm-close:hover:not(:disabled) {
  background: var(--surface-sunken);
  color: var(--ink-2);
}

.ftm-close:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}

.ftm-add {
  display: flex;
  flex-direction: column;
  gap: 5px;
  flex-shrink: 0;
  padding: 2px 18px 10px;
}

.ftm-add-label {
  font-size: 11px;
  font-weight: 600;
  color: var(--ink-2);
}

.ftm-add-row {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}

.ftm-add-input {
  flex: 1;
  min-width: 0;
}

.ftm-add-btn {
  flex: 0 0 auto;
  height: 34px;
}

.ftm-error {
  margin: 0 18px 8px;
  padding: 6px 9px;
  border-radius: var(--radius-sm);
  background: var(--danger-bg, #f7e7e5);
  color: var(--danger, #b5403a);
  font-size: 11px;
  line-height: 1.45;
  overflow-wrap: anywhere;
}

.ftm-body {
  flex: 1;
  min-height: 96px;
  overflow-y: auto;
  padding: 0 14px 10px;
  border-top: 1px solid var(--line);
}

.ftm-empty {
  margin: 24px 8px;
  color: var(--ink-3);
  font-size: 11.5px;
  text-align: center;
}

.ftm-list {
  margin: 0;
  padding: 6px 0 0;
  list-style: none;
}

.ftm-item {
  display: flex;
  align-items: center;
  gap: 10px;
  min-width: 0;
  padding: 7px 8px;
  border-radius: var(--radius-sm);
}

.ftm-item:hover {
  background: var(--surface-sunken);
}

.ftm-item-name {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--ink);
  font-size: 12px;
  font-weight: 600;
}

.ftm-item-usage {
  flex: 0 0 auto;
  font-family: var(--font-mono);
  font-size: 10px;
  color: var(--ink-3);
  white-space: nowrap;
}

.ftm-remove {
  flex: 0 0 auto;
  height: 24px;
  padding: 0 8px;
  border: 1px solid var(--line);
  border-radius: var(--radius-sm);
  background: var(--surface);
  color: var(--ink-3);
  font-family: inherit;
  font-size: 10.5px;
  white-space: nowrap;
  cursor: pointer;
}

.ftm-remove:hover:not(:disabled) {
  border-color: rgba(181, 64, 58, 0.36);
  background: var(--danger-bg, #f7e7e5);
  color: var(--danger, #b5403a);
}

.ftm-remove:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}

.ftm-remove:focus-visible,
.ftm-close:focus-visible {
  outline: 2px solid var(--signal);
  outline-offset: 1px;
}

.ftm-foot {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  flex-shrink: 0;
  padding: 10px 18px 14px;
  border-top: 1px solid var(--line);
}

.ftm-count {
  color: var(--ink-3);
  font-size: 10.5px;
  white-space: nowrap;
}

.ftm-close-btn {
  height: 32px;
  padding: 0 14px;
  font-size: 11.5px;
}

@media (max-width: 520px) {
  .ftm-add-row {
    flex-wrap: wrap;
  }

  .ftm-add-input {
    flex-basis: 100%;
  }

  .ftm-add-btn {
    margin-left: auto;
  }
}
</style>
