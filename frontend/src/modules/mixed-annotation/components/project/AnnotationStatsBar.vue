<script setup lang="ts">
import { computed, useId } from 'vue'
import type { AnnotationSummary } from '../../api/client'

const props = defineProps<{
  stats: AnnotationSummary | null
  loading: boolean
}>()

const detailsId = useId()
const countFormatter = new Intl.NumberFormat('zh-CN')

function formatCount(value?: number): string {
  return countFormatter.format(value && Number.isFinite(value) ? value : 0)
}

const columns = [
  { key: 'documents', label: '文档' },
  { key: 'entries', label: '知识' },
  { key: 'knowledge', label: '文本实体' },
  { key: 'figures', label: '图表及公式' },
  { key: 'formulas', label: '其中公式' },
] as const

const rows = computed(() => {
  const stats = props.stats
  if (!stats) return []
  const tags = (stats.file_tags ?? []).map(tag => ({ label: tag.name, counts: tag }))
  return [{ label: '全部', counts: stats }, ...tags]
})
</script>

<template>
  <!-- 首次加载失败时不占位，后台刷新时继续显示上一次的统计。 -->
  <div v-if="stats || loading" class="stats-bar">
    <template v-if="stats">
      <button
        type="button"
        class="stats-trigger"
        :popovertarget="detailsId"
        title="查看全局标注统计和标签明细"
      >
        <span class="stats-compact">统计</span>
        <span class="stat">文档 <strong>{{ formatCount(stats.documents) }}</strong></span>
        <span class="stat">知识 <strong>{{ formatCount(stats.entries) }}</strong></span>
        <span v-if="stats.formulas > 0" class="stat">
          公式 <strong>{{ formatCount(stats.formulas) }}</strong>
        </span>
        <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
          <path d="m6 9 6 6 6-6" />
        </svg>
      </button>

      <!-- 使用浏览器顶层浮层，避开公共顶栏的裁切，并支持点击外部及 Esc 关闭。 -->
      <section :id="detailsId" popover="auto" class="stats-details" aria-label="全局标注统计">
        <div class="stats-heading">
          <strong>全局标注统计</strong>
          <span>覆盖 {{ formatCount(stats.projects) }} 个项目</span>
        </div>
        <div class="stats-scroll" tabindex="0" role="region" aria-label="按文件标签统计">
          <table>
            <thead>
              <tr>
                <th scope="col">文件标签</th>
                <th v-for="column in columns" :key="column.key" scope="col">{{ column.label }}</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="(row, index) in rows" :key="index === 0 ? 0 : row.label">
                <th scope="row">{{ row.label }}</th>
                <td v-for="column in columns" :key="column.key">
                  {{ formatCount(row.counts[column.key]) }}
                </td>
              </tr>
            </tbody>
          </table>
        </div>
        <p>知识总数包含文本实体、图表和公式。</p>
      </section>
    </template>
    <span v-else role="status">统计加载中…</span>
  </div>
</template>

<style scoped>
.stats-bar {
  container-type: inline-size;
  width: 100%;
  min-width: 0;
  padding-left: 12px;
  border-left: 1px solid var(--line);
  color: var(--ink-3);
  font-size: 12px;
  white-space: nowrap;
}

.stats-trigger {
  display: inline-flex;
  align-items: center;
  gap: 10px;
  height: 34px;
  padding: 0 9px;
  border: 0;
  border-radius: 8px;
  color: inherit;
  background: transparent;
  font: inherit;
  cursor: pointer;
}

.stats-trigger:hover,
.stats-bar:has(:popover-open) .stats-trigger {
  background: var(--surface-sunken);
  color: var(--ink-2);
}

.stats-bar:has(:popover-open) svg {
  transform: rotate(180deg);
}

.stat {
  display: inline-flex;
  align-items: baseline;
  gap: 6px;
}

.stat + .stat::before {
  content: '';
  height: 11px;
  margin-right: 4px;
  border-left: 1px solid var(--line);
}

.stat strong {
  color: var(--ink);
  font-size: 14px;
  font-weight: 600;
  font-variant-numeric: tabular-nums;
}

.stats-compact {
  display: none;
}

@container (max-width: 355px) {
  .stat {
    display: none;
  }

  .stats-compact {
    display: inline;
  }
}

.stats-details {
  --panel-width: min(560px, 100vw - 24px);
  position: fixed;
  inset: 68px 0 auto;
  width: var(--panel-width);
  max-height: calc(100dvh - 80px);
  margin: 0 auto;
  padding: 16px;
  border: 1px solid var(--line);
  border-radius: 12px;
  background: var(--surface);
  color: var(--ink-2);
  box-shadow: var(--shadow);
  font-size: 12px;
  white-space: normal;
}

/* 支持锚点定位时跟随统计按钮，否则在顶栏下方居中。 */
@supports (left: anchor(left)) {
  .stats-details {
    left: clamp(12px, anchor(left), 100vw - var(--panel-width) - 12px);
    right: auto;
  }
}

.stats-heading {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
  margin-bottom: 12px;
}

.stats-heading strong {
  font-size: 14px;
  color: var(--ink);
}

.stats-scroll {
  max-height: 48dvh;
  overflow: auto;
  overscroll-behavior: contain;
}

.stats-details table {
  width: 100%;
  border-collapse: collapse;
  text-align: right;
  font-variant-numeric: tabular-nums;
}

.stats-details :is(td, th) {
  padding: 8px 6px;
  border-bottom: 1px solid var(--line);
  white-space: nowrap;
  font-weight: 400;
}

.stats-details thead th {
  position: sticky;
  top: 0;
  background: var(--surface-sunken);
  font-weight: 500;
}

.stats-details th:first-child {
  min-width: 80px;
  text-align: left;
  white-space: normal;
  overflow-wrap: anywhere;
}

.stats-details tbody tr:first-child > * {
  font-weight: 600;
}

.stats-details p {
  margin: 12px 0 0;
  color: var(--ink-3);
}
</style>
