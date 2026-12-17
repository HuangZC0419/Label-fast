<script setup lang="ts">
import { computed } from 'vue'
import type { AnnotationSummary, FileTagSummary } from '../../api/client'

/**
 * 左上角全局统计条（紧凑信息条，不是卡片）。
 *
 * 职责边界：
 * - 纯展示：不请求、不重试、不弹错误；数据与加载态全部由父组件传入。
 * - 失败语义：`stats === null && !loading` 时整体不渲染，
 *   因此接口不可用（旧后端 404 / 网络失败）时页面不会出现任何异常留痕。
 * - 已有数据时的后台刷新不闪回「统计加载中…」，避免数字在视觉上反复跳变。
 */
const props = defineProps<{
  /** 统计快照；null 表示尚无数据或接口不可用。 */
  stats: AnnotationSummary | null
  /** 首次加载中：仅在还没有任何数据时展示加载文案。 */
  loading: boolean
}>()

/** 千分位格式化：异常值统一兜底 0，避免渲染出 NaN / undefined。 */
function formatCount(value: number | null | undefined): string {
  const num = Number(value)
  return Number.isFinite(num) ? num.toLocaleString('zh-CN') : '0'
}

const documentsText = computed(() => formatCount(props.stats?.documents))
const entriesText = computed(() => formatCount(props.stats?.entries))
const formulasText = computed(() => formatCount(props.stats?.formulas))

/** 公式计数为 0 或旧后端未提供该字段时，不占位置、不误导展示。 */
const hasFormulas = computed(() => (props.stats?.formulas ?? 0) > 0)

/**
 * 「多模态知识」的悬停分项说明：文本实体 + 图表/公式 + 覆盖项目数。
 * 公式属于 figures 的子集，必须明确说明它已包含在图表/公式总数内，避免被重复相加。
 */
const entriesTitle = computed(() => {
  const stats = props.stats
  if (!stats) return ''
  return (
    `文本实体 ${formatCount(stats.knowledge)} 条` +
    ` · 图表/公式 ${formatCount(stats.figures)} 份` +
    (hasFormulas.value
      ? `（其中公式 ${formatCount(stats.formulas)} 条，已包含在内）`
      : '') +
    ` · 覆盖 ${formatCount(stats.projects)} 个项目`
  )
})

/** 按标签统计：字段缺失 / 非数组时按空数组处理，不渲染标签区。 */
const tagStats = computed<FileTagSummary[]>(() => {
  const list = props.stats?.file_tags
  return Array.isArray(list) ? list : []
})

/** 标签行的悬停细分说明：文本实体 + 图表/公式（含公式）。 */
function tagTitle(tag: FileTagSummary): string {
  return (
    `${formatCount(tag.documents)} 份文档` +
    ` · 文本实体 ${formatCount(tag.knowledge)} 条` +
    ` · 图表/公式 ${formatCount(tag.figures)} 份（其中公式 ${formatCount(tag.formulas)} 条）`
  )
}

/** 只有「正在首次加载」或「已有统计」时才占位，失败态自然消失。 */
const visible = computed(() => props.loading || props.stats !== null)
/** 加载文案只出现在没有旧数据的首次加载，刷新期间继续展示上一份数字。 */
const showLoading = computed(() => props.loading && props.stats === null)
</script>

<template>
  <div v-if="visible" class="stats-bar" role="note" aria-label="全局标注统计">
    <span v-if="showLoading" class="stats-loading">统计加载中…</span>

    <template v-else-if="stats">
      <span class="stat">
        <span class="stat-label">共标注</span>
        <span class="stat-value">{{ documentsText }}</span>
        <span class="stat-unit">份文档</span>
      </span>

      <span class="stat-sep" aria-hidden="true">·</span>

      <!-- entries 是「文本实体 + 图表/公式」的合计，明细放在 title 里，保持单行紧凑。 -->
      <span class="stat is-hoverable" :title="entriesTitle">
        <span class="stat-label">共标注</span>
        <span class="stat-value">{{ entriesText }}</span>
        <span class="stat-unit">份多模态知识</span>
      </span>

      <template v-if="hasFormulas">
        <span class="stat-sep" aria-hidden="true">·</span>

        <!-- 公式是 figures 的子集，单列展示但不重复计入知识总数。 -->
        <span class="stat is-formula" title="图表/公式中 kind=formula 的数量，已包含在多模态知识内">
          <span class="stat-label">其中公式</span>
          <span class="stat-value">{{ formulasText }}</span>
          <span class="stat-unit">条</span>
        </span>
      </template>

      <!-- 每个标签一行：名称过长省略，明细走 title；使用数为 0 也照常展示。 -->
      <div v-if="tagStats.length > 0" class="stats-tags">
        <span
          v-for="tag in tagStats"
          :key="tag.name"
          class="stats-tag is-hoverable"
          :title="tagTitle(tag)"
        >
          <span class="stats-tag-name">{{ tag.name }}</span>
          <span class="stats-tag-value">{{ formatCount(tag.documents) }} 份文档</span>
          <span class="stats-tag-dot" aria-hidden="true">·</span>
          <span class="stats-tag-value">{{ formatCount(tag.entries) }} 条知识</span>
        </span>
      </div>
    </template>
  </div>
</template>

<style scoped>
/*
 * 一行信息条：与侧栏面板共用暖纸底 / 细线分隔 / ink 与 mono 变量。
 * 刻意不加圆角与阴影——它是侧栏的元信息，不是独立卡片。
 */
.stats-bar {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 4px 6px;
  flex-shrink: 0;
  min-width: 0;
  padding: 8px 16px 7px;
  border-bottom: 1px solid var(--line);
  font-size: 10.5px;
  line-height: 1.35;
  color: var(--ink-3);
}

.stats-loading {
  font-size: 10px;
  color: var(--ink-4);
}

/* 每个数字段整体不折行；窄侧栏时允许两段各占一行。 */
.stat {
  display: inline-flex;
  align-items: baseline;
  gap: 3px;
  min-width: 0;
  white-space: nowrap;
}

/* 第二段挂在 title 上，用手型光标提示「可悬停看分项」。 */
.stat.is-hoverable,
.stats-tag.is-hoverable {
  cursor: help;
  transition: color 160ms var(--ease-out);
}

.stat.is-hoverable:hover,
.stats-tag.is-hoverable:hover {
  color: var(--ink-2);
}

/* 公式是补充说明，字号再收紧一档，避免喧宾夺主。 */
.stat.is-formula .stat-label {
  font-size: 9.5px;
}

.stat.is-formula .stat-value {
  font-size: 11.5px;
  font-weight: 500;
  color: var(--ink-2);
}

.stat-label,
.stat-unit {
  font-size: 10px;
  font-weight: 400;
  color: var(--ink-4);
}

/* 数字用等宽字体、比侧栏正文略大，形成「数字优先」的阅读顺序。 */
.stat-value {
  font-family: var(--font-mono);
  font-size: 12.5px;
  font-weight: 600;
  line-height: 1.1;
  font-variant-numeric: tabular-nums;
  letter-spacing: -0.01em;
  color: var(--ink);
}

.stat-sep {
  font-size: 10px;
  color: var(--line-strong);
}

/* 标签统计另起一段，独占整行宽度，内部自动换行，不横向撑破侧栏。 */
.stats-tags {
  display: flex;
  flex-wrap: wrap;
  gap: 1px 10px;
  flex-basis: 100%;
  min-width: 0;
  margin-top: 1px;
}

.stats-tag {
  display: inline-flex;
  align-items: baseline;
  gap: 3px;
  min-width: 0;
  max-width: 100%;
  font-size: 10px;
  line-height: 1.5;
  color: var(--ink-4);
}

/* 标签名过长时省略，完整名称与细分数据走 title。 */
.stats-tag-name {
  flex: 0 1 auto;
  min-width: 0;
  max-width: 100%;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--ink-3);
  font-weight: 500;
}

.stats-tag-value {
  flex: 0 0 auto;
  white-space: nowrap;
  font-variant-numeric: tabular-nums;
}

.stats-tag-dot {
  flex: 0 0 auto;
  color: var(--line-strong);
}

@media (prefers-reduced-motion: reduce) {
  .stat.is-hoverable,
  .stats-tag.is-hoverable {
    transition: none;
  }
}
</style>
