<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import { searchFiles } from '../../api/client'
import type { FileSearchItem } from '../../types'

/**
 * 顶栏「按文件名搜索」：跨项目实时搜索 + 下拉结果面板。
 *
 * 设计要点：
 * - 组件只负责「查什么、展示什么、选中哪一条」，跳转（切项目/选文件/高亮）由父组件完成，
 *   通过 `jump` 事件抛出 FileSearchItem；因此本组件不依赖主视图状态。
 * - 输入防抖 250ms；每次输入变化立即让在途响应作废（请求序号），
 *   避免慢请求覆盖新查询，也避免清空后仍弹出旧结果。
 * - 结果面板就地绝对定位在输入框下方，z-index 高于顶栏内既有下拉（40），
 *   以现有设计令牌保持一致外观，不引入额外 Teleport 宿主。
 */

const SEARCH_DEBOUNCE = 250
const SEARCH_LIMIT = 20
const PANEL_ID = 'file-search-panel'
const LISTBOX_ID = 'file-search-listbox'
const INPUT_ID = 'file-search-input'

const emit = defineEmits<{
  /** 用户确认某条结果（点击 / Enter）；父组件负责跳转，失败时自行提示。 */
  jump: [item: FileSearchItem]
}>()

/* ------------------------------------------------------------------ */
/* 状态                                                                */
/* ------------------------------------------------------------------ */

const query = ref('')
const keyword = computed(() => query.value.trim())
const items = ref<FileSearchItem[]>([])
const total = ref(0)
const loading = ref(false)
const errorMessage = ref('')
/** 当前查询是否已完成过一次（成功或失败），用于区分「加载中」与「无结果」。 */
const searched = ref(false)
const open = ref(false)
const activeIndex = ref(-1)
const rootRef = ref<HTMLElement | null>(null)
const inputRef = ref<HTMLInputElement | null>(null)
const panelRef = ref<HTMLElement | null>(null)

/** 防抖定时器；清空输入/确认跳转时必须取消，避免已作废的请求继续发出。 */
let debounceTimer: number | null = null
/** 请求序号：输入每次变化都会自增，晚到的响应据此丢弃。 */
let requestSeq = 0

/* ------------------------------------------------------------------ */
/* 数据归一化（后端契约之外再做一层防御，坏数据不能打崩下拉）          */
/* ------------------------------------------------------------------ */

type StatusTone = 'success' | 'warning' | 'danger' | 'muted'

const STATUS_META: Record<FileSearchItem['status'], { label: string; tone: StatusTone }> = {
  completed: { label: '已完成', tone: 'success' },
  converting: { label: '转换中', tone: 'warning' },
  failed: { label: '失败', tone: 'danger' },
  uploaded: { label: '已上传', tone: 'muted' },
}

function statusLabel(status: FileSearchItem['status']): string {
  return STATUS_META[status]?.label ?? '未知状态'
}

function statusTone(status: FileSearchItem['status']): StatusTone {
  return STATUS_META[status]?.tone ?? 'muted'
}

function toCount(value: unknown): number {
  const num = Number(value)
  return Number.isFinite(num) && num > 0 ? Math.floor(num) : 0
}

function toFileStatus(value: unknown): FileSearchItem['status'] {
  return value === 'completed' || value === 'converting' || value === 'failed' || value === 'uploaded'
    ? value
    : 'uploaded'
}

/** 过滤掉缺少定位字段的条目：file_id / project_id 是跳转的硬前提。 */
function normalizeItems(payload: unknown): FileSearchItem[] {
  const record =
    payload !== null && typeof payload === 'object'
      ? (payload as { items?: unknown })
      : {}
  const raw = Array.isArray(record.items) ? record.items : []
  const result: FileSearchItem[] = []
  for (const entry of raw) {
    if (!entry || typeof entry !== 'object') continue
    const item = entry as Record<string, unknown>
    const fileId = typeof item.file_id === 'string' ? item.file_id : ''
    const projectId = typeof item.project_id === 'string' ? item.project_id : ''
    if (!fileId || !projectId) continue
    result.push({
      project_id: projectId,
      project_name: typeof item.project_name === 'string' ? item.project_name : '',
      file_id: fileId,
      file_name: typeof item.file_name === 'string' ? item.file_name : '',
      standard_name: typeof item.standard_name === 'string' ? item.standard_name : '',
      status: toFileStatus(item.status),
      page_count: toCount(item.page_count),
      progress: toCount(item.progress),
      updated_at: typeof item.updated_at === 'string' ? item.updated_at : '',
    })
  }
  return result
}

/* ------------------------------------------------------------------ */
/* 搜索与状态流转                                                      */
/* ------------------------------------------------------------------ */

function cancelDebounce(): void {
  if (debounceTimer !== null) {
    window.clearTimeout(debounceTimer)
    debounceTimer = null
  }
}

/** 清空结果与加载态，但保留输入框文本与面板开合（由调用方决定）。 */
function resetResults(): void {
  cancelDebounce()
  requestSeq += 1
  items.value = []
  total.value = 0
  loading.value = false
  errorMessage.value = ''
  searched.value = false
  activeIndex.value = -1
}

async function runSearch(text: string, seq: number): Promise<void> {
  try {
    const payload = await searchFiles(text, SEARCH_LIMIT)
    if (seq !== requestSeq) return
    const list = normalizeItems(payload)
    const rawTotal = payload?.total
    items.value = list
    // total 缺失或小于本页条数时以本页条数兜底，避免出现「共 0 条结果」却列着条目。
    total.value = Math.max(toCount(rawTotal), list.length)
    activeIndex.value = list.length > 0 ? 0 : -1
    searched.value = true
    errorMessage.value = ''
    open.value = true
  } catch (error) {
    if (seq !== requestSeq) return
    items.value = []
    total.value = 0
    activeIndex.value = -1
    searched.value = true
    errorMessage.value =
      error instanceof Error && error.message ? error.message : '搜索失败，请稍后重试'
    open.value = true
  } finally {
    if (seq === requestSeq) loading.value = false
  }
}

// 只监听去掉首尾空白后的关键词：尾部多敲一个空格不必重新发请求。
watch(keyword, (value) => {
  // 任何输入变化都让在途响应作废，随后再按需启动新的防抖请求。
  cancelDebounce()
  requestSeq += 1

  if (!value) {
    resetResults()
    open.value = false
    return
  }

  // 旧结果立即失效并以加载态展开面板：避免新输入下闪现上一次查询的匹配项。
  items.value = []
  total.value = 0
  activeIndex.value = -1
  searched.value = false
  errorMessage.value = ''
  loading.value = true
  open.value = true

  const seq = requestSeq
  debounceTimer = window.setTimeout(() => {
    debounceTimer = null
    void runSearch(value, seq)
  }, SEARCH_DEBOUNCE)
})

/** 清空搜索并收起面板；refocus 为真时把焦点交还输入框（清除按钮 / Esc）。 */
function clearSearch(refocus: boolean): void {
  resetResults()
  if (query.value !== '') query.value = ''
  open.value = false
  if (refocus) inputRef.value?.focus()
}

function selectItem(item: FileSearchItem): void {
  // 先通知父组件，再立即收起：切换项目/保存可能耗时，期间不应继续暴露结果面板。
  emit('jump', item)
  clearSearch(false)
}

/* ------------------------------------------------------------------ */
/* 键盘与焦点                                                          */
/* ------------------------------------------------------------------ */

function moveActive(delta: 1 | -1): void {
  const count = items.value.length
  if (count === 0) return
  const current = activeIndex.value
  activeIndex.value =
    current < 0
      ? delta > 0
        ? 0
        : count - 1
      : (current + delta + count) % count
}

function onInputKeydown(event: KeyboardEvent): void {
  if (event.key === 'Escape') {
    if (!query.value && !open.value) return
    event.preventDefault()
    clearSearch(true)
    return
  }

  if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
    const delta = event.key === 'ArrowDown' ? 1 : -1
    // 面板被点击外部收起但输入框仍有焦点时，方向键可重新展开已有结果。
    if (!open.value) {
      if (query.value.trim() && items.value.length > 0) {
        event.preventDefault()
        open.value = true
        if (activeIndex.value < 0) activeIndex.value = 0
      }
      return
    }
    if (items.value.length === 0) return
    event.preventDefault()
    moveActive(delta)
    return
  }

  if (event.key === 'Enter') {
    if (!open.value || loading.value || errorMessage.value) return
    const item = items.value[activeIndex.value]
    if (!item) return
    event.preventDefault()
    selectItem(item)
  }
}

function onInputFocus(): void {
  // 失焦时面板可能已被外部点击关闭；重新聚焦且仍有当前查询的结果/错误时恢复展示。
  if (keyword.value && (items.value.length > 0 || searched.value || errorMessage.value)) {
    open.value = true
  }
}

// 键盘移动高亮项时把对应条目滚入可视区（仅在面板内滚动，不带动页面）。
watch(activeIndex, (index) => {
  if (index < 0 || !open.value) return
  void nextTick(() => {
    const target = panelRef.value?.querySelector<HTMLElement>(
      `[data-result-index="${index}"]`,
    )
    target?.scrollIntoView({ block: 'nearest' })
  })
})

/* ------------------------------------------------------------------ */
/* 点击外部关闭（仅在面板展开时挂载监听，避免常驻全局事件）            */
/* ------------------------------------------------------------------ */

function onDocumentPointerDown(event: PointerEvent): void {
  if (!open.value) return
  const target = event.target as Node | null
  if (target && rootRef.value?.contains(target)) return
  open.value = false
}

watch(open, (value) => {
  if (value) document.addEventListener('pointerdown', onDocumentPointerDown)
  else document.removeEventListener('pointerdown', onDocumentPointerDown)
})

onBeforeUnmount(() => {
  cancelDebounce()
  requestSeq += 1
  document.removeEventListener('pointerdown', onDocumentPointerDown)
})

/* ------------------------------------------------------------------ */
/* 查询词高亮                                                          */
/* ------------------------------------------------------------------ */

interface HighlightSegment {
  text: string
  hit: boolean
}

/** 与后端 storage._normalize_filename 对齐：NFKC + 小写 + 去掉空白/分隔符。 */
const SEARCH_SEPARATOR_RE = /[\s/\\_\-‐‑‒–—―−﹣∕∖]/

interface NormalizedText {
  /** 归一化后的文本（用于匹配，不含分隔符）。 */
  text: string
  /** 归一化文本每个字符对应的原文件名起始下标。 */
  starts: number[]
  /** 归一化文本每个字符对应的原文件名结束下标（不含）。 */
  ends: number[]
}

/**
 * 归一化并记录字符映射。
 *
 * 后端的匹配会去掉 `_ / - 空格` 等分隔符，因此 `GB/T` 能命中 `GB_T`；
 * 高亮必须使用同一套归一化，否则这类查询虽能出结果却无法标出命中词。
 * 逐字符映射保证归一化前后长度变化（如全角字符）时原始下标不错位。
 */
function normalizeForSearch(value: string): NormalizedText {
  let text = ''
  const starts: number[] = []
  const ends: number[] = []
  let offset = 0
  for (const char of value) {
    const from = offset
    offset += char.length
    const normalized = char.normalize('NFKC').toLowerCase()
    for (const piece of normalized) {
      if (SEARCH_SEPARATOR_RE.test(piece)) continue
      text += piece
      starts.push(from)
      ends.push(offset)
    }
  }
  return { text, starts, ends }
}

/**
 * 把文件名按查询词切分为普通/命中片段。
 * 查询按空白拆词、每个词独立高亮（AND 匹配由后端判定）；
 * 归一化后匹配并映射回原始下标，多个命中区间会合并，避免片段重叠。
 */
function highlightSegments(text: string, search: string): HighlightSegment[] {
  const tokens = search
    .trim()
    .split(/\s+/)
    .filter(Boolean)
    .map((token) => normalizeForSearch(token).text)
    .filter(Boolean)
  if (tokens.length === 0 || !text) return [{ text, hit: false }]

  const haystack = normalizeForSearch(text)
  const ranges: Array<[number, number]> = []
  for (const token of tokens) {
    let from = 0
    while (from <= haystack.text.length - token.length) {
      const index = haystack.text.indexOf(token, from)
      if (index < 0) break
      const lastPiece = index + token.length - 1
      ranges.push([haystack.starts[index], haystack.ends[lastPiece]])
      from = index + token.length
    }
  }
  if (ranges.length === 0) return [{ text, hit: false }]

  ranges.sort((a, b) => a[0] - b[0] || a[1] - b[1])
  const merged: Array<[number, number]> = []
  for (const [start, end] of ranges) {
    const last = merged[merged.length - 1]
    if (last && start <= last[1]) last[1] = Math.max(last[1], end)
    else merged.push([start, end])
  }

  const segments: HighlightSegment[] = []
  let cursor = 0
  for (const [start, end] of merged) {
    if (start > cursor) segments.push({ text: text.slice(cursor, start), hit: false })
    segments.push({ text: text.slice(start, end), hit: true })
    cursor = Math.max(cursor, end)
  }
  if (cursor < text.length) segments.push({ text: text.slice(cursor), hit: false })
  return segments
}

/** 当前结果 + 各自的高亮片段；统一在 computed 里算，避免模板内重复计算。 */
const renderedItems = computed(() =>
  items.value.map((item) => ({
    item,
    segments: highlightSegments(item.file_name, keyword.value),
  })),
)

function optionId(index: number): string {
  return `file-search-option-${index}`
}
</script>

<template>
  <div ref="rootRef" class="file-search">
    <div class="file-search-field" :class="{ 'is-open': open }">
      <svg
        class="file-search-icon"
        viewBox="0 0 16 16"
        fill="none"
        stroke="currentColor"
        stroke-width="1.5"
        stroke-linecap="round"
        stroke-linejoin="round"
        aria-hidden="true"
      >
        <circle cx="7" cy="7" r="4.4" />
        <path d="m10.4 10.4 3.2 3.2" />
      </svg>

      <input
        :id="INPUT_ID"
        ref="inputRef"
        v-model="query"
        type="text"
        class="file-search-input"
        placeholder="搜索文件名，如 GB_T 33061.1-2016"
        autocomplete="off"
        autocapitalize="off"
        spellcheck="false"
        role="combobox"
        aria-label="按文件名搜索"
        aria-autocomplete="list"
        :aria-expanded="open"
        :aria-controls="LISTBOX_ID"
        :aria-activedescendant="
          open && activeIndex >= 0 && items.length > 0 ? optionId(activeIndex) : undefined
        "
        @focus="onInputFocus"
        @keydown="onInputKeydown"
      />

      <button
        v-if="query.length > 0"
        type="button"
        class="file-search-clear"
        title="清空搜索"
        aria-label="清空搜索"
        @click="clearSearch(true)"
      >
        <svg
          viewBox="0 0 16 16"
          fill="none"
          stroke="currentColor"
          stroke-width="1.6"
          stroke-linecap="round"
          aria-hidden="true"
        >
          <path d="m4 4 8 8M12 4l-8 8" />
        </svg>
      </button>
    </div>

    <div
      v-if="open"
      :id="PANEL_ID"
      ref="panelRef"
      class="file-search-panel"
      aria-label="文件名搜索结果"
    >
      <p v-if="loading" class="file-search-state" role="status">
        <span class="spinner spinner-sm" aria-hidden="true" />
        正在搜索…
      </p>

      <p v-else-if="errorMessage" class="file-search-state is-error" role="alert">
        搜索失败：{{ errorMessage }}
      </p>

      <p v-else-if="searched && items.length === 0" class="file-search-state">
        未找到匹配的文件
      </p>

      <template v-else-if="items.length > 0">
        <div class="file-search-summary">
          <span>共 {{ total }} 条结果</span>
          <span v-if="total > items.length" class="file-search-summary-hint">
            仅显示前 {{ items.length }} 条
          </span>
        </div>
        <ul :id="LISTBOX_ID" class="file-search-list" role="listbox" aria-label="匹配的文件">
          <li v-for="({ item, segments }, index) in renderedItems" :key="item.file_id">
            <button
              :id="optionId(index)"
              type="button"
              role="option"
              class="file-search-item"
              :class="{ 'is-active': activeIndex === index }"
              :aria-selected="activeIndex === index"
              :data-result-index="index"
              :title="item.file_name"
              @mouseenter="activeIndex = index"
              @click="selectItem(item)"
            >
              <span class="file-search-name">
                <template v-for="(segment, segIndex) in segments" :key="segIndex">
                  <mark v-if="segment.hit" class="file-search-mark">{{ segment.text }}</mark>
                  <template v-else>{{ segment.text }}</template>
                </template>
              </span>
              <!-- 国标名称：缺失/空串时不渲染，保持条目原有结构。 -->
              <span
                v-if="item.standard_name"
                class="file-search-standard"
                :title="item.standard_name"
              >
                {{ item.standard_name }}
              </span>
              <span class="file-search-meta">
                <span class="file-search-project" :title="item.project_name">
                  项目：{{ item.project_name || '未命名项目' }}
                </span>
                <span v-if="item.page_count > 0" class="file-search-pages">
                  {{ item.page_count }} 页
                </span>
                <span class="file-search-status" :class="`is-${statusTone(item.status)}`">
                  {{ statusLabel(item.status) }}
                </span>
              </span>
            </button>
          </li>
        </ul>
      </template>

      <p v-else class="file-search-state">输入文件名开始搜索</p>
    </div>
  </div>
</template>

<style scoped>
.file-search {
  position: relative;
  flex: 0 1 300px;
  width: 300px;
  min-width: 0;
}

/* 外观与顶栏现有控件同高（32px），聚焦时用 signal 描边提示这是可输入控件。 */
.file-search-field {
  display: flex;
  align-items: center;
  gap: 6px;
  height: 32px;
  padding: 0 6px 0 9px;
  border: 1px solid var(--line);
  border-radius: var(--radius);
  background: rgba(255, 255, 255, 0.72);
  color: var(--ink-3);
  transition:
    border-color 160ms var(--ease-out),
    background-color 160ms var(--ease-out),
    box-shadow 160ms var(--ease-out);
}

.file-search-field:hover {
  border-color: var(--line-strong);
  background: var(--surface-raised);
}

.file-search-field:focus-within {
  border-color: var(--signal);
  background: var(--surface-raised);
  box-shadow: 0 0 0 3px var(--signal-soft);
  color: var(--signal-deep);
}

.file-search-icon {
  width: 14px;
  height: 14px;
  flex: 0 0 auto;
}

.file-search-input {
  flex: 1 1 auto;
  min-width: 0;
  height: 100%;
  padding: 0;
  border: 0;
  background: transparent;
  color: var(--ink);
  font-size: 12.5px;
  line-height: 1;
  outline: none;
}

.file-search-input::placeholder {
  color: var(--ink-4);
  font-size: 12px;
}

.file-search-clear {
  flex: 0 0 auto;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 20px;
  height: 20px;
  padding: 0;
  border: 0;
  border-radius: 50%;
  background: transparent;
  color: var(--ink-4);
  cursor: pointer;
  transition:
    background-color 140ms var(--ease-out),
    color 140ms var(--ease-out);
}

.file-search-clear:hover {
  background: var(--surface-sunken);
  color: var(--ink-2);
}

.file-search-clear svg {
  width: 11px;
  height: 11px;
}

.file-search-panel {
  position: absolute;
  top: calc(100% + 6px);
  left: 0;
  z-index: 60;
  width: 320px;
  max-width: calc(100vw - 24px);
  padding: 6px;
  border: 1px solid var(--line);
  border-radius: var(--radius);
  background: var(--surface-raised);
  box-shadow: 0 18px 40px -24px rgba(35, 29, 19, 0.32);
  animation: file-search-panel-in 140ms var(--ease-out) both;
}

.file-search-state {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 6px;
  margin: 0;
  padding: 14px 10px;
  font-size: 12px;
  color: var(--ink-4);
  text-align: center;
}

.file-search-state.is-error {
  color: var(--danger);
  line-height: 1.5;
}

.file-search-summary {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 4px 8px 6px;
  font-size: 10.5px;
  color: var(--ink-4);
  white-space: nowrap;
}

.file-search-summary-hint {
  color: var(--ink-4);
}

.file-search-list {
  display: flex;
  flex-direction: column;
  gap: 1px;
  max-height: 300px;
  margin: 0;
  padding: 0;
  overflow-y: auto;
  list-style: none;
}

.file-search-item {
  display: flex;
  flex-direction: column;
  gap: 3px;
  width: 100%;
  padding: 7px 8px;
  border: 1px solid transparent;
  border-radius: var(--radius-sm);
  background: transparent;
  color: var(--ink-2);
  text-align: left;
  cursor: pointer;
  transition:
    background-color 120ms var(--ease-out),
    border-color 120ms var(--ease-out);
}

.file-search-item:hover,
.file-search-item.is-active {
  background: var(--signal-soft);
  border-color: rgba(228, 87, 46, 0.22);
}

.file-search-item:focus-visible {
  outline: 2px solid var(--signal);
  outline-offset: -2px;
}

.file-search-name {
  display: block;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 12.5px;
  font-weight: 500;
  color: var(--ink);
}

.file-search-standard {
  display: block;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 11px;
  line-height: 1.35;
  color: var(--ink-4);
}

.file-search-mark {
  padding: 0;
  border-radius: 2px;
  background: rgba(228, 87, 46, 0.18);
  color: var(--signal-ink);
  font-weight: 600;
}

.file-search-meta {
  display: flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
  font-size: 11px;
  color: var(--ink-4);
}

.file-search-project {
  flex: 1 1 auto;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.file-search-pages {
  flex: 0 0 auto;
  white-space: nowrap;
}

.file-search-status {
  flex: 0 0 auto;
  padding: 1px 6px;
  border-radius: 999px;
  background: var(--surface-sunken);
  color: var(--ink-3);
  font-size: 10px;
  font-weight: 600;
  line-height: 1.4;
  white-space: nowrap;
}

.file-search-status.is-success {
  background: var(--success-bg, #eaf4ee);
  color: var(--success);
}

.file-search-status.is-warning {
  background: var(--warning-bg, #faf2e1);
  color: var(--warning);
}

.file-search-status.is-danger {
  background: var(--danger-bg, #faecea);
  color: var(--danger);
}

.file-search-status.is-muted {
  background: var(--surface-sunken);
  color: var(--ink-3);
}

@keyframes file-search-panel-in {
  from {
    opacity: 0;
    transform: translateY(-4px);
  }
  to {
    opacity: 1;
    transform: none;
  }
}

/* 顶栏在 900px 以下换成多行布局：搜索框与「导入/重新 OCR」同组排序。 */
@media (max-width: 900px) {
  .file-search {
    order: 3;
    flex: 1 1 220px;
    width: auto;
    min-width: 180px;
  }

  .file-search-panel {
    right: 0;
    left: auto;
  }
}

@media (max-width: 640px) {
  .file-search {
    flex: 1 1 100%;
    min-width: 0;
  }
}
</style>
