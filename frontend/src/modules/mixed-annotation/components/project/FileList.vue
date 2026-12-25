<script setup lang="ts">
import { nextTick, ref, watch } from 'vue'
import type { MixedFile } from '../../types'
import ConversionProgress from './ConversionProgress.vue'
import EmptyState from '../common/EmptyState.vue'

const props = defineProps<{
  files: MixedFile[]
  selectedId: string | null
  loading: boolean
  retryingId: string | null
  /** 批量导入/目录扫描期间锁定刷新、删除、重试，避免并发覆盖文件列表。 */
  busy: boolean
  /** 全局文件分类标签目录；空数组时不渲染勾选区（旧后端没有该能力）。 */
  tags?: string[]
  /** 搜索结果跳转后的临时高亮文件 ID（4 秒后由父组件清空），不影响选中逻辑。 */
  searchHighlightId?: string | null
}>()

const emit = defineEmits<{
  select: [id: string]
  remove: [file: MixedFile]
  retry: [file: MixedFile]
  refresh: []
  /** 勾选/取消某个文件的分类标签；持久化与乐观更新由父组件负责。 */
  toggleTag: [file: MixedFile, tag: string, checked: boolean]
  /** 打开全局标签管理弹窗。 */
  manageTags: []
}>()

/** 已勾选状态来自后端返回的 `file_tags`；缺失按空数组处理。 */
function hasTag(file: MixedFile, tag: string): boolean {
  return Array.isArray(file.file_tags) && file.file_tags.includes(tag)
}

/**
 * 原生 checkbox 的 change 事件。
 * 复选框对父级行点击/键盘冒泡已做阻断，这里只负责把结果抛给父组件；
 * 乐观回写由父组件完成，因此这里不维护本地副本，避免两份状态打架。
 */
function onToggleTag(file: MixedFile, tag: string, event: Event): void {
  const target = event.target as HTMLInputElement | null
  emit('toggleTag', file, tag, target?.checked ?? false)
}

/** 文件列表滚动容器：搜索定位时只在列表内部滚动，避免整个页面跳动。 */
const scrollRef = ref<HTMLElement | null>(null)

/**
 * 搜索结果命中文件时，等行节点渲染完成后滚动到可视区居中。
 * 用 data-file-id 在容器内线性匹配而不是拼 CSS 选择器，避免文件 ID 含特殊字符时选择器失效。
 */
watch(
  () => props.searchHighlightId ?? null,
  async (id) => {
    if (!id) return
    await nextTick()
    const container = scrollRef.value
    if (!container) return
    const target = Array.from(
      container.querySelectorAll<HTMLElement>('[data-file-id]'),
    ).find((node) => node.dataset.fileId === id)
    target?.scrollIntoView({ block: 'center', behavior: 'smooth' })
  },
)
</script>

<template>
  <section class="panel file-panel">
    <header class="panel-head">
      <h2 class="panel-title">
        项目文件
        <span class="panel-count">{{ files.length }}</span>
      </h2>
      <div class="file-head-actions">
        <button
          type="button"
          class="mx-btn mx-btn-icon"
          title="管理文件分类标签"
          aria-label="管理文件分类标签"
          :disabled="busy"
          @click="emit('manageTags')"
        >
          <svg
            viewBox="0 0 16 16"
            fill="none"
            stroke="currentColor"
            stroke-width="1.4"
            stroke-linecap="round"
            stroke-linejoin="round"
            aria-hidden="true"
          >
            <path d="M2.5 8.5V3.2c0-.4.3-.7.7-.7h5.3l5 5a.7.7 0 0 1 0 1l-4.1 4.1a.7.7 0 0 1-1 0l-5-5" />
            <circle cx="5.7" cy="5.7" r="1" />
          </svg>
        </button>
        <button
          type="button"
          class="mx-btn mx-btn-icon"
          title="刷新文件列表"
          :disabled="loading || busy"
          @click="emit('refresh')"
        >
          <svg
            class="file-refresh-icon"
            :class="{ 'is-spinning': loading }"
            viewBox="0 0 16 16"
            fill="none"
            stroke="currentColor"
            stroke-width="1.4"
            stroke-linecap="round"
            stroke-linejoin="round"
            aria-hidden="true"
          >
            <path d="M13 8a5 5 0 1 1-1.5-3.5" />
            <path d="M13 2.5V5h-2.5" />
          </svg>
        </button>
      </div>
    </header>

    <div ref="scrollRef" class="file-scroll">
      <p v-if="loading && files.length === 0" class="file-loading">正在读取文件…</p>

      <!-- 上传入口已移到顶栏「导入数据」，空状态必须指路，否则用户会继续在侧栏找上传。 -->
      <EmptyState
        v-else-if="files.length === 0"
        compact
        title="Nothing filed yet"
        message="点击顶部「导入数据」上传 PDF 或图片"
      />

      <div
        v-for="(file, index) in files"
        :key="file.id"
        class="file-item"
        :class="{
          'is-selected': selectedId === file.id,
          'is-search-hit': searchHighlightId === file.id,
        }"
        :data-file-id="file.id"
        role="option"
        :aria-selected="selectedId === file.id"
        tabindex="0"
        @click="emit('select', file.id)"
        @keydown.enter.prevent="emit('select', file.id)"
        @keydown.space.prevent="emit('select', file.id)"
      >
        <span class="file-kind" :class="{ 'is-image': file.source_type !== 'pdf' }">
          {{ index + 1 }}
        </span>

        <div class="file-body">
          <div class="file-top">
            <span class="file-name" :title="file.name">{{ file.name }}</span>
            <div class="file-actions" @click.stop>
              <button
                v-if="file.status === 'failed'"
                type="button"
                class="mx-btn mx-btn-icon file-action"
                title="重新转换"
                :disabled="busy || retryingId === file.id"
                @click="emit('retry', file)"
              >
                <span
                  v-if="retryingId === file.id"
                  class="spinner spinner-sm"
                  aria-hidden="true"
                />
                <svg
                  v-else
                  viewBox="0 0 16 16"
                  fill="none"
                  stroke="currentColor"
                  stroke-width="1.4"
                  stroke-linecap="round"
                  stroke-linejoin="round"
                  aria-hidden="true"
                >
                  <path d="M13 8a5 5 0 1 1-1.5-3.5" />
                  <path d="M13 2.5V5h-2.5" />
                </svg>
              </button>
              <button
                type="button"
                class="mx-btn mx-btn-icon file-action is-danger"
                title="删除文件"
                :disabled="busy"
                @click="emit('remove', file)"
              >
                <svg
                  viewBox="0 0 16 16"
                  fill="none"
                  stroke="currentColor"
                  stroke-width="1.4"
                  stroke-linecap="round"
                  stroke-linejoin="round"
                  aria-hidden="true"
                >
                  <path d="M3 4.5h10" />
                  <path d="M6.5 4.5V3h3v1.5" />
                  <path d="M4.5 4.5 5 13h6l.5-8.5" />
                </svg>
              </button>
            </div>
          </div>

          <!-- 国标名称：没有（图片/未识别）时整行不渲染，不占位、不影响原有间距。 -->
          <span
            v-if="file.standard_name"
            class="file-standard"
            :title="file.standard_name"
          >
            {{ file.standard_name }}
          </span>

          <!--
            文件分类标签勾选：对目录中的每个标签各渲染一个小复选框，支持多选、自动换行。
            整块阻断点击/键盘冒泡，避免点标签时触发父级行的「选中文件」。
          -->
          <div
            v-if="tags && tags.length > 0"
            class="file-tags"
            role="group"
            aria-label="文件分类标签"
            @click.stop
          >
            <label
              v-for="tag in tags"
              :key="tag"
              class="file-tag"
              :class="{ 'is-checked': hasTag(file, tag) }"
              :title="tag"
            >
              <input
                class="file-tag-input"
                type="checkbox"
                :checked="hasTag(file, tag)"
                :disabled="busy"
                @click.stop
                @keydown.stop
                @change="onToggleTag(file, tag, $event)"
              />
              <span class="file-tag-name">{{ tag }}</span>
            </label>
          </div>

          <div v-if="file.status === 'completed'" class="file-meta">
            <span class="file-status">
              <span class="file-status-dot" aria-hidden="true" />
              已完成
            </span>
            <span v-if="file.page_count > 0" class="file-pages">
              {{ file.page_count }} 页
            </span>
            <span
              class="file-annot"
              :class="file.has_annotations ? 'is-done' : 'is-pending'"
            >
              {{ file.has_annotations ? '已标注' : '未标注' }}
            </span>
          </div>

          <ConversionProgress
            v-else
            :status="file.status"
            :progress="file.progress"
            :stage="file.stage"
            :message="file.message"
            :error="file.error"
            compact
          />
        </div>
      </div>
    </div>
  </section>
</template>

<style scoped>
.file-panel .panel-title {
  font-size: 13px;
  font-weight: 600;
  letter-spacing: normal;
  color: var(--ink);
}

.file-panel .panel-count {
  font-size: 12px;
  color: var(--ink-3);
}

/* 头部右侧的两个小图标按钮：并排紧贴，避免 panel-head 的 space-between 把它们拆开。 */
.file-head-actions {
  display: inline-flex;
  align-items: center;
  gap: 2px;
  flex: 0 0 auto;
}

/* 文件分类标签勾选区：紧凑、可换行，宽度不超过行内容。 */
.file-tags {
  display: flex;
  flex-wrap: wrap;
  gap: 2px 8px;
  min-width: 0;
  max-width: 100%;
}

.file-tag {
  display: inline-flex;
  align-items: center;
  gap: 3px;
  min-width: 0;
  max-width: 100%;
  padding: 1px 0;
  font-size: 10px;
  line-height: 1.35;
  color: var(--ink-4);
  cursor: pointer;
  user-select: none;
}

.file-tag:hover {
  color: var(--ink-2);
}

.file-tag.is-checked {
  color: var(--ink-2);
}

.file-tag-input {
  flex: 0 0 auto;
  width: 11px;
  height: 11px;
  margin: 0;
  accent-color: var(--signal-deep);
  cursor: pointer;
}

.file-tag-input:disabled {
  cursor: not-allowed;
  opacity: 0.5;
}

/* 标签名过长时省略，完整名称走 label 的 title。 */
.file-tag-name {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

/* 原生 checkbox 的焦点态在个别浏览器里不明显，补一圈 signal 外框。 */
.file-tag-input:focus-visible {
  outline: 2px solid var(--signal);
  outline-offset: 1px;
}

/* 文件名下方的国标名称：次要信息，单行省略，完整内容走 title。 */
.file-standard {
  display: block;
  min-width: 0;
  max-width: 100%;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 11px;
  line-height: 1.35;
  color: var(--ink-3);
}

.file-meta {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.file-status {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  font-size: 9.5px;
  font-weight: 500;
  line-height: 1.4;
  color: var(--success);
  white-space: nowrap;
}

.file-status-dot {
  width: 5px;
  height: 5px;
  flex: 0 0 auto;
  border-radius: 50%;
  background: currentColor;
}

.file-annot {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 1px 6px;
  border-radius: 999px;
  font-size: 9.5px;
  font-weight: 500;
  line-height: 1.4;
  white-space: nowrap;
}

.file-annot::before {
  content: '';
  width: 4px;
  height: 4px;
  border-radius: 50%;
  background: currentColor;
}

.file-annot.is-done {
  background: var(--success-bg, #eaf4ee);
  color: var(--success);
}

.file-annot.is-pending {
  background: var(--surface-sunken);
  color: var(--ink-4);
}
</style>

