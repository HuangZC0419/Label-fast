<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import {
  aiAnnotate,
  type AiAnnotationSuggestion,
  type AiAnnotateStats,
} from '../../api/client'
import { labelColor } from '../../composables/useMarkdownAnnotation'
import type { AiSpanInput } from '../../composables/useMarkdownAnnotation'

/**
 * AI 辅助标注弹窗。
 *
 * 职责边界：
 * - 只负责“请求 + 复核 + 勾选”，并把选中的建议抛给父组件；
 * - 真正写入标注由画布（addAiSpans）完成，弹窗不直接改数据，
 *   这样偏移校验、重叠跳过、撤销栈都只有一处实现；
 * - 请求可能耗时数十秒，因此运行态禁止关闭：关闭并不等于中止，
 *   让用户误以为“取消成功”比多等几秒更糟。
 */

const props = withDefaults(
  defineProps<{
    open: boolean
    fileId: string
    /** 当前项目的实体标签，用于展示色点并提示标签是否可用。 */
    labels: string[]
    /** 当前文的 canonical text，也就是要分析的文本。 */
    text: string
  }>(),
  {
    labels: () => [],
    text: '',
  },
)

const emit = defineEmits<{
  close: []
  /** 用户确认应用：只返回被勾选的建议。 */
  apply: [items: AiSpanInput[]]
}>()

type Phase = 'idle' | 'running' | 'done' | 'error'

/** 弹窗内的建议视图模型：附带勾选态与标签可用性，避免模板里反复计算。 */
interface SuggestionItem extends AiSpanInput {
  key: number
  text: string
  /** 标签是否在项目字典中；字典外标签在画布上只能显示为灰色。 */
  known: boolean
  selected: boolean
}

const phase = ref<Phase>('idle')
const items = ref<SuggestionItem[]>([])
const errorText = ref('')
const elapsedText = ref('')
const modelText = ref('')
const statsText = ref('')
const startButtonRef = ref<HTMLButtonElement | null>(null)

/**
 * 运行令牌：关闭后重新打开、或重复点击「重新分析」时，
 * 旧请求的响应必须被丢弃，否则会把上一次的结果写进新的状态。
 */
let runToken = 0

const running = computed(() => phase.value === 'running')
const selectedCount = computed(() => items.value.filter((item) => item.selected).length)
const allSelected = computed(
  () => items.value.length > 0 && selectedCount.value === items.value.length,
)
const canApply = computed(() => !running.value && selectedCount.value > 0)
const charCount = computed(() => props.text.length)
const hasLabels = computed(() => props.labels.length > 0)
/** 前置条件不满足时不发请求：空文本/无字典的请求必定拿不到可应用的建议。 */
const canStart = computed(
  () => Boolean(props.fileId) && props.text.trim().length > 0 && hasLabels.value,
)
const startHint = computed(() => {
  if (!props.fileId) return '没有可分析的文件。'
  if (!props.text.trim()) return '当前文件没有可分析的文本内容。'
  if (!hasLabels.value) return '当前项目还没有实体标签，请先在左侧字典中添加。'
  return ''
})

/* ============================================================
   状态
   ============================================================ */

function reset(): void {
  phase.value = 'idle'
  items.value = []
  errorText.value = ''
  elapsedText.value = ''
  modelText.value = ''
  statsText.value = ''
}

function formatElapsed(ms: number): string {
  if (!Number.isFinite(ms) || ms < 0) return ''
  if (ms < 1000) return `耗时 ${Math.round(ms)} ms`
  return `耗时 ${(ms / 1000).toFixed(1)} s`
}

/** 统计信息压缩成一行等宽小字：字段全为 0（旧后端）时不展示。 */
function describeStats(stats: AiAnnotateStats | undefined): string {
  if (!stats) return ''
  const parts: string[] = []
  if (stats.batches > 0) parts.push(`批次 ${stats.batches}`)
  if (stats.blocks > 0) parts.push(`块 ${stats.blocks}`)
  if (stats.raw > 0) parts.push(`原始 ${stats.raw}`)
  if (stats.skipped_overlap > 0) parts.push(`重叠跳过 ${stats.skipped_overlap}`)
  return parts.join(' · ')
}

function toErrorMessage(cause: unknown): string {
  if (cause instanceof Error && cause.message) return cause.message
  if (cause && typeof cause === 'object') {
    const value = cause as { detail?: unknown; message?: unknown }
    if (typeof value.detail === 'string' && value.detail.trim()) return value.detail
    if (typeof value.message === 'string' && value.message.trim()) return value.message
  }
  return String(cause)
}

/** 组装视图模型：按 start 排序，默认全选，原文缺失时回退到 canonical text 截取。 */
function buildItems(suggestions: AiAnnotationSuggestion[]): SuggestionItem[] {
  const known = new Set(props.labels)
  return [...suggestions]
    .sort((left, right) => left.start - right.start || left.end - right.end)
    .map((suggestion, index) => {
      const item: SuggestionItem = {
        key: index,
        start: suggestion.start,
        end: suggestion.end,
        label: suggestion.label,
        text: suggestion.text || props.text.slice(suggestion.start, suggestion.end),
        known: known.has(suggestion.label),
        selected: true,
      }
      if (suggestion.blockId) item.blockId = suggestion.blockId
      return item
    })
}

/* ============================================================
   请求
   ============================================================ */

async function run(): Promise<void> {
  if (running.value || !canStart.value) return

  const token = ++runToken
  const startedAt = Date.now()
  phase.value = 'running'
  items.value = []
  errorText.value = ''
  elapsedText.value = ''
  modelText.value = ''
  statsText.value = ''

  try {
    const response = await aiAnnotate(props.fileId, props.text)
    if (token !== runToken) return

    items.value = buildItems(response.suggestions)
    elapsedText.value = formatElapsed(response.elapsed_ms ?? Date.now() - startedAt)
    modelText.value = response.model ?? ''
    statsText.value = describeStats(response.stats)
    phase.value = 'done'
  } catch (error) {
    if (token !== runToken) return
    // 后端 detail 已是可展示文案，直接呈现；用户可原地重试。
    errorText.value = toErrorMessage(error)
    phase.value = 'error'
  }
}

/* ============================================================
   勾选与提交
   ============================================================ */

function toggleAll(): void {
  if (running.value) return
  const next = !allSelected.value
  for (const item of items.value) item.selected = next
}

function applySelected(): void {
  if (!canApply.value) return
  const payload: AiSpanInput[] = items.value
    .filter((item) => item.selected)
    .map((item) => {
      const input: AiSpanInput = { start: item.start, end: item.end, label: item.label }
      if (item.blockId) input.blockId = item.blockId
      return input
    })
  emit('apply', payload)
}

/* ============================================================
   关闭
   ============================================================ */

function requestClose(): void {
  // 运行中不允许关闭：请求无法真正中止，继续等待比“假装取消”更诚实。
  if (running.value) return
  runToken += 1
  emit('close')
}

function labelChipStyle(label: string): Record<string, string> {
  return { background: labelColor(label, props.labels) }
}

function handleKeydown(event: KeyboardEvent): void {
  if (!props.open) return
  if (event.key !== 'Escape') return
  event.preventDefault()
  requestClose()
}

watch(
  () => props.open,
  (open) => {
    // 关闭即作废在途请求，避免响应回来时把已关闭的弹窗重新点亮。
    if (!open) {
      runToken += 1
      reset()
      return
    }
    reset()
    void nextTick(() => startButtonRef.value?.focus())
  },
)

onMounted(() => window.addEventListener('keydown', handleKeydown))
onBeforeUnmount(() => window.removeEventListener('keydown', handleKeydown))
</script>

<template>
  <Teleport to="body">
    <div v-if="open" class="ai-backdrop" @mousedown.self="requestClose">
      <section
        class="ai-dialog"
        role="dialog"
        aria-modal="true"
        aria-labelledby="ai-dialog-title"
      >
        <header class="ai-head">
          <div class="ai-head-copy">
            <span class="ai-eyebrow">AI Assist</span>
            <h2 id="ai-dialog-title" class="ai-title">AI 辅助标注</h2>
            <p class="ai-subtitle">
              当前文档 {{ charCount }} 字
              <span class="ai-subtitle-sep" aria-hidden="true">/</span>
              建议由 AI 生成，需人工复核
            </p>
          </div>
          <button
            type="button"
            class="ai-close"
            aria-label="关闭"
            :disabled="running"
            :title="running ? '分析进行中，完成前无法关闭' : '关闭'"
            @click="requestClose"
          >
            <svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" aria-hidden="true">
              <path d="M6 6l12 12M18 6L6 18" />
            </svg>
          </button>
        </header>

        <div class="ai-body">
          <!-- 初始态：说明能力边界 + 当前标签，避免用户误以为 AI 会“全自动标注”。 -->
          <template v-if="phase === 'idle'">
            <p class="ai-lead">
              AI 只建议<strong>规范、要求、参数</strong>类内容（例如“每组有效试样应不少于 5 个”、
              “M8×1.25”），不会改动已有标注。分析结果会先列在这里，勾选后才写入画布。
            </p>

            <div class="ai-labels">
              <span class="ai-labels-title">当前项目标签</span>
              <span v-if="!hasLabels" class="ai-labels-empty">尚无实体标签</span>
              <span
                v-for="label in labels"
                :key="label"
                class="ai-label-chip"
                :style="labelChipStyle(label)"
              >{{ label }}</span>
            </div>

            <p v-if="startHint" class="ai-note ai-note--warn">{{ startHint }}</p>
            <p v-else class="ai-note">
              分析只读取当前文本，不发送其它文件；应用后仍可像手动标注一样修改或删除。
            </p>
          </template>

          <!-- 运行态：长文档可能要几十秒，明确告诉用户在等什么。 -->
          <div v-else-if="phase === 'running'" class="ai-running" role="status" aria-live="polite">
            <span class="ai-spinner" aria-hidden="true"></span>
            <span class="ai-running-copy">
              <strong>正在分析…</strong>
              <span>长文档可能需要 1 分钟，请保持弹窗打开。</span>
            </span>
          </div>

          <!-- 错误态：detail 直接展示，底部按钮即重试。 -->
          <div v-else-if="phase === 'error'" class="ai-error" role="alert">
            <strong>分析失败</strong>
            <p>{{ errorText }}</p>
            <p class="ai-error-hint">可稍后重试；若持续失败，请确认后端 AI 标注接口是否已就绪。</p>
          </div>

          <!-- 成功态 -->
          <template v-else>
            <div v-if="items.length === 0" class="ai-empty">
              <strong>没有找到可建议的内容</strong>
              <p>AI 未在本文档中识别出规范、要求或参数类片段，请手动标注。</p>
            </div>

            <template v-else>
              <div class="ai-summary">
                <span class="ai-summary-count">共 {{ items.length }} 条建议</span>
                <span v-if="statsText" class="ai-summary-meta">{{ statsText }}</span>
                <span v-if="elapsedText" class="ai-summary-meta">{{ elapsedText }}</span>
                <span v-if="modelText" class="ai-summary-meta">{{ modelText }}</span>
                <span class="ai-summary-spacer"></span>
                <button type="button" class="ai-text-btn" @click="toggleAll">
                  {{ allSelected ? '清除' : '全选' }}
                </button>
              </div>

              <ul class="ai-list">
                <li
                  v-for="(item, index) in items"
                  :key="item.key"
                  class="ai-item"
                  :class="{ 'is-unchecked': !item.selected }"
                >
                  <label class="ai-item-label">
                    <input v-model="item.selected" type="checkbox" class="ai-item-check" />
                    <span class="ai-item-copy">
                      <span class="ai-item-head">
                        <span class="ai-item-index" aria-hidden="true">{{ index + 1 }}</span>
                        <span class="ai-label-chip" :style="labelChipStyle(item.label)">
                          {{ item.label }}
                        </span>
                        <span v-if="!item.known" class="ai-item-warn">标签不在字典中</span>
                        <span class="ai-item-range">{{ item.start }}–{{ item.end }}</span>
                      </span>
                      <span class="ai-item-quote">{{ item.text }}</span>
                    </span>
                  </label>
                </li>
              </ul>
            </template>
          </template>
        </div>

        <footer class="ai-foot">
          <span class="ai-foot-hint">
            {{ running ? '分析进行中，完成前无法关闭' : '应用后写入当前文件标注并自动保存' }}
          </span>
          <span class="ai-foot-spacer"></span>
          <button type="button" class="ai-btn" :disabled="running" @click="requestClose">
            取消
          </button>
          <button
            v-if="phase === 'idle'"
            ref="startButtonRef"
            type="button"
            class="ai-btn ai-btn--primary"
            :disabled="!canStart"
            :title="startHint || '分析当前文本并给出标注建议'"
            @click="run"
          >
            开始分析
          </button>
          <button
            v-else-if="phase === 'done' && items.length > 0"
            type="button"
            class="ai-btn ai-btn--primary"
            :disabled="!canApply"
            @click="applySelected"
          >
            应用 {{ selectedCount }} 条到画布
          </button>
          <button
            v-else
            type="button"
            class="ai-btn ai-btn--primary"
            :disabled="running || !canStart"
            @click="run"
          >
            {{ running ? '分析中…' : '重新分析' }}
          </button>
        </footer>
      </section>
    </div>
  </Teleport>
</template>

<style scoped>
.ai-backdrop {
  --ai-surface: var(--surface, #fffdf9);
  --ai-raised: var(--surface-raised, #fff);
  --ai-sunken: var(--surface-sunken, #f2eee6);
  --ai-paper: var(--paper, #f6f3ec);
  --ai-ink: var(--ink, #17181b);
  --ai-ink-2: var(--ink-2, #3e4147);
  --ai-ink-3: var(--ink-3, #6e727a);
  --ai-ink-4: var(--ink-4, #9a9da3);
  --ai-line: var(--line, #e2dccf);
  --ai-line-strong: var(--line-strong, #d2caba);
  --ai-signal: var(--signal, #e4572e);
  --ai-signal-deep: var(--signal-deep, #c44722);
  --ai-signal-soft: var(--signal-soft, #fbe8e1);
  --ai-signal-ink: var(--signal-ink, #8e2f14);
  --ai-warning: var(--warning, #a9761e);
  --ai-warning-bg: var(--warning-bg, #faf2e1);
  --ai-danger: var(--danger, #b5403a);
  --ai-danger-bg: var(--danger-bg, #faecea);
  --ai-mono: var(--font-mono, 'Geist Mono', ui-monospace, Consolas, monospace);
  --ai-display: var(--font-display, 'Instrument Serif', Georgia, serif);
  --ai-ease: var(--ease-out, cubic-bezier(0.22, 1, 0.36, 1));

  position: fixed;
  inset: 0;
  /* 高于 FigureDialog（120）与重新 OCR（130）：AI 复核属于最上层决策。 */
  z-index: 140;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 24px;
  background: rgba(20, 22, 25, 0.42);
  backdrop-filter: blur(5px);
  -webkit-backdrop-filter: blur(5px);
  animation: ai-fade 160ms var(--ai-ease) both;
}

.ai-dialog {
  display: flex;
  flex-direction: column;
  width: min(760px, 100%);
  max-height: min(88vh, 780px);
  overflow: hidden;
  border: 1px solid var(--ai-line);
  border-radius: 20px;
  background: var(--ai-surface);
  box-shadow: 0 28px 60px -24px rgba(35, 29, 19, 0.34);
  animation: ai-rise 200ms var(--ai-ease) both;
}

/* ------------------------------------------------------------
   头部
   ------------------------------------------------------------ */
.ai-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  flex-shrink: 0;
  padding: 18px 22px 14px;
  border-bottom: 1px solid var(--ai-line);
}

.ai-head-copy {
  min-width: 0;
}

.ai-eyebrow {
  display: block;
  margin-bottom: 3px;
  font-family: var(--ai-mono);
  font-size: 9.5px;
  letter-spacing: 0.16em;
  text-transform: uppercase;
  color: var(--ai-ink-3);
}

.ai-title {
  margin: 0;
  font-family: var(--ai-display);
  font-size: 26px;
  font-weight: 400;
  line-height: 1.15;
  color: var(--ai-ink);
}

.ai-subtitle {
  margin: 5px 0 0;
  color: var(--ai-ink-3);
  font-size: 11.5px;
  line-height: 1.5;
}

.ai-subtitle-sep {
  margin: 0 5px;
  color: var(--ai-ink-4);
}

.ai-close {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
  width: 30px;
  height: 30px;
  padding: 0;
  border: 1px solid var(--ai-line);
  border-radius: 8px;
  background: var(--ai-raised);
  color: var(--ai-ink-3);
  cursor: pointer;
}

.ai-close:hover:not(:disabled) {
  border-color: var(--ai-line-strong);
  color: var(--ai-ink);
}

.ai-close:disabled {
  opacity: 0.4;
  cursor: not-allowed;
}

/* ------------------------------------------------------------
   主体
   ------------------------------------------------------------ */
.ai-body {
  display: flex;
  flex-direction: column;
  gap: 14px;
  min-height: 0;
  padding: 16px 22px 18px;
  overflow-y: auto;
}

.ai-lead {
  margin: 0;
  color: var(--ai-ink-2);
  font-size: 12px;
  line-height: 1.7;
}

.ai-lead strong {
  color: var(--ai-signal-ink);
  font-weight: 650;
}

.ai-labels {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  padding: 11px 12px;
  border: 1px solid var(--ai-line);
  border-radius: 12px;
  background: var(--ai-sunken);
}

.ai-labels-title {
  margin-right: 2px;
  color: var(--ai-ink-3);
  font-size: 10.5px;
  font-weight: 600;
}

.ai-labels-empty {
  color: var(--ai-ink-4);
  font-size: 10.5px;
}

/* 标签 chip 与画布上的 .mx-label-chip 同一套取色逻辑，颜色可对应到正文底色。 */
.ai-label-chip {
  display: inline-flex;
  align-items: center;
  min-height: 22px;
  padding: 2px 8px;
  border: 1px solid rgba(23, 24, 27, 0.18);
  border-radius: 6px;
  color: var(--ai-ink);
  font-family: inherit;
  font-size: 10.5px;
  font-weight: 500;
  line-height: 1.3;
  white-space: nowrap;
  user-select: none;
}

.ai-note {
  margin: 0;
  color: var(--ai-ink-3);
  font-size: 10.5px;
  line-height: 1.6;
}

.ai-note--warn {
  padding: 8px 10px;
  border: 1px solid rgba(169, 118, 30, 0.28);
  border-radius: 8px;
  background: var(--ai-warning-bg);
  color: #7a5716;
}

/* 运行态 */
.ai-running {
  display: flex;
  align-items: flex-start;
  gap: 11px;
  padding: 20px 4px;
}

.ai-running-copy {
  display: flex;
  flex-direction: column;
  gap: 3px;
  min-width: 0;
}

.ai-running-copy strong {
  color: var(--ai-ink);
  font-size: 12.5px;
  font-weight: 650;
}

.ai-running-copy span {
  color: var(--ai-ink-3);
  font-size: 10.5px;
  line-height: 1.55;
}

.ai-spinner {
  flex-shrink: 0;
  width: 16px;
  height: 16px;
  margin-top: 1px;
  border: 2px solid rgba(228, 87, 46, 0.26);
  border-top-color: var(--ai-signal);
  border-radius: 50%;
  animation: ai-spin 720ms linear infinite;
}

/* 错误态 */
.ai-error {
  display: flex;
  flex-direction: column;
  gap: 5px;
  padding: 11px 12px;
  border: 1px solid rgba(181, 64, 58, 0.24);
  border-radius: 10px;
  background: var(--ai-danger-bg);
}

.ai-error strong {
  color: var(--ai-danger);
  font-size: 12px;
  font-weight: 650;
}

.ai-error p {
  margin: 0;
  color: var(--ai-danger);
  font-size: 11px;
  line-height: 1.6;
  white-space: pre-wrap;
  word-break: break-word;
}

.ai-error-hint {
  opacity: 0.72;
}

/* 空结果 */
.ai-empty {
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: 22px 4px;
  text-align: center;
}

.ai-empty strong {
  color: var(--ai-ink);
  font-size: 12.5px;
  font-weight: 650;
}

.ai-empty p {
  margin: 0;
  color: var(--ai-ink-3);
  font-size: 11px;
  line-height: 1.6;
}

/* ------------------------------------------------------------
   建议列表
   ------------------------------------------------------------ */
.ai-summary {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  font-size: 10.5px;
  color: var(--ai-ink-3);
}

.ai-summary-count {
  color: var(--ai-ink);
  font-size: 11.5px;
  font-weight: 650;
}

.ai-summary-meta {
  padding: 1px 6px;
  border-radius: 999px;
  background: var(--ai-sunken);
  font-family: var(--ai-mono);
  font-size: 9.5px;
  letter-spacing: 0.01em;
}

.ai-summary-spacer {
  flex: 1;
}

.ai-text-btn {
  padding: 0;
  border: 0;
  background: transparent;
  color: var(--ai-signal-deep);
  font-family: inherit;
  font-size: 10.5px;
  font-weight: 600;
  text-decoration: underline;
  text-underline-offset: 2px;
  cursor: pointer;
}

.ai-text-btn:hover {
  color: var(--ai-ink);
}

.ai-list {
  display: flex;
  flex-direction: column;
  gap: 7px;
  margin: 0;
  padding: 0;
  list-style: none;
}

.ai-item {
  border: 1px solid var(--ai-line);
  border-radius: 10px;
  background: var(--ai-raised);
  transition:
    border-color 160ms var(--ai-ease),
    opacity 160ms var(--ai-ease);
}

.ai-item:hover {
  border-color: var(--ai-line-strong);
}

/* 未勾选的条目整体降透明度：一眼能看出“哪些不会写进画布”。 */
.ai-item.is-unchecked {
  opacity: 0.55;
}

.ai-item-label {
  display: flex;
  align-items: flex-start;
  gap: 9px;
  padding: 9px 11px;
  cursor: pointer;
}

.ai-item-check {
  flex-shrink: 0;
  margin-top: 3px;
  accent-color: var(--ai-signal-deep);
  cursor: pointer;
}

.ai-item-copy {
  display: flex;
  flex-direction: column;
  gap: 4px;
  min-width: 0;
}

.ai-item-head {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
}

.ai-item-index {
  min-width: 16px;
  color: var(--ai-ink-4);
  font-family: var(--ai-mono);
  font-size: 9.5px;
}

.ai-item-warn {
  padding: 1px 6px;
  border-radius: 999px;
  background: var(--ai-warning-bg);
  color: var(--ai-warning);
  font-size: 9px;
}

.ai-item-range {
  margin-left: auto;
  color: var(--ai-ink-4);
  font-family: var(--ai-mono);
  font-size: 9.5px;
}

.ai-item-quote {
  color: var(--ai-ink-2);
  font-size: 11.5px;
  line-height: 1.65;
  white-space: pre-wrap;
  word-break: break-word;
}

/* ------------------------------------------------------------
   底部
   ------------------------------------------------------------ */
.ai-foot {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-shrink: 0;
  padding: 12px 22px 16px;
  border-top: 1px solid var(--ai-line);
  background: var(--ai-paper);
}

.ai-foot-hint {
  min-width: 0;
  overflow: hidden;
  color: var(--ai-ink-3);
  font-size: 10.5px;
  line-height: 1.5;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.ai-foot-spacer {
  flex: 1;
}

.ai-btn {
  height: 32px;
  padding: 0 14px;
  border: 1px solid var(--ai-line);
  border-radius: 8px;
  background: var(--ai-raised);
  color: var(--ai-ink-2);
  font-family: inherit;
  font-size: 11.5px;
  font-weight: 500;
  line-height: 1;
  white-space: nowrap;
  cursor: pointer;
  transition:
    background-color 160ms var(--ai-ease),
    border-color 160ms var(--ai-ease),
    color 160ms var(--ai-ease);
}

.ai-btn:hover:not(:disabled) {
  border-color: var(--ai-line-strong);
  background: var(--ai-surface);
  color: var(--ai-ink);
}

.ai-btn--primary {
  border-color: transparent;
  background: var(--ai-signal-deep);
  color: #fffdf9;
  font-weight: 600;
}

.ai-btn--primary:hover:not(:disabled) {
  border-color: transparent;
  background: var(--ai-signal);
  color: #fffdf9;
}

.ai-btn:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}

@keyframes ai-fade {
  from {
    opacity: 0;
  }
  to {
    opacity: 1;
  }
}

@keyframes ai-rise {
  from {
    opacity: 0;
    transform: translateY(8px) scale(0.99);
  }
  to {
    opacity: 1;
    transform: none;
  }
}

@keyframes ai-spin {
  to {
    transform: rotate(360deg);
  }
}

/* ------------------------------------------------------------
   响应式：窄屏下压缩内边距，底栏提示让位给按钮
   ------------------------------------------------------------ */
@media (max-width: 720px) {
  .ai-backdrop {
    padding: 12px;
  }

  .ai-dialog {
    max-height: 92vh;
    border-radius: 16px;
  }

  .ai-head {
    padding: 14px 14px 11px;
  }

  .ai-body {
    padding: 12px 14px 14px;
  }

  .ai-foot {
    padding: 10px 14px 14px;
  }

  .ai-foot-hint {
    display: none;
  }

  .ai-title {
    font-size: 23px;
  }
}

@media (prefers-reduced-motion: reduce) {
  .ai-backdrop,
  .ai-dialog,
  .ai-spinner {
    animation: none;
  }

  .ai-close,
  .ai-item,
  .ai-btn {
    transition: none;
  }
}
</style>
