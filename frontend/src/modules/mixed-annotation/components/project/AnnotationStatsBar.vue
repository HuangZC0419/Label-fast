<script setup lang="ts">
import { computed } from 'vue'
import type { AnnotationSummary, FileTagSummary } from '../../api/client'

/**
 * 全局统计条（紧凑信息条，不是卡片）。
 *
 * 位置：由 MixedAnnotationView 通过 Teleport 渲染进公共顶栏的 `#app-header-stats`，
 * 不再占用左侧栏。顶栏只有 64px 高，因此这里固定为「总量 + 标签」两行并垂直居中。
 *
 * 职责边界：
 * - 纯展示：不请求、不重试、不弹错误；数据与加载态全部由父组件传入。
 * - 失败语义：`stats === null && !loading` 时整体不渲染，
 *   因此接口不可用（旧后端 404 / 网络失败）时顶栏不会出现任何异常留痕。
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

/**
 * 标签行的整行兜底说明：顶栏空间不足时标签会被裁切，
 * 悬停在裁切后的空白处能看到全部标签的用量。
 */
const tagsTitle = computed(() =>
  tagStats.value
    .map(
      (tag) =>
        `${tag.name} ${formatCount(tag.documents)} 份文档 · ${formatCount(tag.entries)} 条知识`,
    )
    .join('；'),
)

/** 只有「正在首次加载」或「已有统计」时才占位，失败态自然消失。 */
const visible = computed(() => props.loading || props.stats !== null)
/** 加载文案只出现在没有旧数据的首次加载，刷新期间继续展示上一份数字。 */
const showLoading = computed(() => props.loading && props.stats === null)
</script>

<template>
  <div v-if="visible" class="stats-bar" role="note" aria-label="全局标注统计">
    <span v-if="showLoading" class="stats-loading">统计加载中…</span>

    <template v-else-if="stats">
      <!-- 第一行：总量。窄屏时空间不足由外层裁切，绝不换行撑高顶栏。 -->
      <div class="stats-global">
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
      </div>

      <!-- 第二行：标签统计。单行展示，超出裁切；使用数为 0 也照常展示。 -->
      <div
        v-if="tagStats.length > 0"
        class="stats-tags"
        :title="tagsTitle"
      >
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
 * 顶栏统计条：渲染进公共 AppHeader 的 #app-header-stats 宿主（Teleport）。
 * 顶栏高 64px，这里固定两行（总量 / 标签）并垂直居中；宽度吃满宿主，
 * 超出部分用 overflow 裁切，避免把品牌、模块标题与退出按钮挤坏。
 */
.stats-bar {
  display: flex;
  flex-direction: column;
  justify-content: center;
  gap: 1px;
  width: 100%;
  min-width: 0;
  max-width: 100%;
  height: 100%;
  overflow: hidden;
  padding: 0 0 0 18px;
  border-left: 1px solid var(--line);
  font-size: 10.5px;
  line-height: 1.35;
  color: var(--ink-3);
}

/* 第一行：总量。不换行，空间不足由右端渐隐 + 裁切提示。 */
.stats-global {
  display: flex;
  align-items: baseline;
  gap: 3px 6px;
  min-width: 0;
  white-space: nowrap;
  overflow: hidden;
  -webkit-mask-image: linear-gradient(to right, #000 calc(100% - 18px), transparent);
  mask-image: linear-gradient(to right, #000 calc(100% - 18px), transparent);
}

.stats-loading {
  font-size: 10px;
  color: var(--ink-4);
  white-space: nowrap;
}

/* 每个数字段整体不折行，由所在行统一裁切。 */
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

/* 第二行：标签统计。单行不换行，超出裁切；整行 title 兜底展示全部标签。 */
.stats-tags {
  display: flex;
  flex-wrap: nowrap;
  align-items: baseline;
  gap: 1px 12px;
  min-width: 0;
  overflow: hidden;
  white-space: nowrap;
  -webkit-mask-image: linear-gradient(to right, #000 calc(100% - 18px), transparent);
  mask-image: linear-gradient(to right, #000 calc(100% - 18px), transparent);
}

.stats-tag {
  display: inline-flex;
  align-items: baseline;
  gap: 3px;
  flex: 0 0 auto;
  font-size: 10px;
  line-height: 1.35;
  color: var(--ink-4);
}

/* 标签名限制最大宽度并省略，完整名称与细分数据走 title。 */
.stats-tag-name {
  flex: 0 1 auto;
  min-width: 0;
  max-width: 18ch;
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

/* 中等宽度：收紧字号与内边距，尽量在一行内放下总量。 */
@media (max-width: 1100px) {
  .stats-bar {
    padding-left: 12px;
  }

  .stat-label,
  .stat-unit {
    font-size: 9.5px;
  }

  .stat-value {
    font-size: 12px;
  }

  .stats-tags {
    gap: 1px 9px;
  }

  .stats-tag {
    font-size: 9.5px;
  }
}

/*
 * 移动端：顶栏空间有限，只保留总量行，并隐藏两处「共标注」前缀，
 * 让数字与单位优先显示；仍放不下时由右端裁切，不会横向溢出。
 */
@media (max-width: 640px) {
  .stats-bar {
    gap: 0;
    padding-left: 8px;
    font-size: 9.5px;
  }

  .stats-tags {
    display: none;
  }

  .stat:not(.is-formula) .stat-label {
    display: none;
  }

  .stats-global {
    gap: 2px 4px;
  }

  .stat-value {
    font-size: 11px;
  }
}

@media (prefers-reduced-motion: reduce) {
  .stat.is-hoverable,
  .stats-tag.is-hoverable {
    transition: none;
  }
}
</style>
