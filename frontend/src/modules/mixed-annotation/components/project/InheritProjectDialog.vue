<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import type { Project } from '../../types'

/**
 * 按项目继承字典：选一个源项目，把它的实体标签和关系类型并集合并到当前项目。
 *
 * 只提交「当前项目还没有」的增量，已存在的项自动跳过；保存仍走父组件的
 * 字典增量 PATCH，不覆盖当前项目已有或其他人刚加的内容。
 */
const props = defineProps<{
  open: boolean
  projects: Project[]
  currentProjectId: string
  existingLabels: string[]
  existingRelationTypes: string[]
}>()

const emit = defineEmits<{
  close: []
  submit: [payload: { labels: string[]; relation_types: string[] }]
}>()

const selectedId = ref('')
const dialogRef = ref<HTMLElement | null>(null)

const sources = computed(() =>
  props.projects.filter((project) => project.id !== props.currentProjectId),
)

const source = computed(
  () => sources.value.find((project) => project.id === selectedId.value) ?? null,
)

const existingLabelSet = computed(() => new Set(props.existingLabels))
const existingRelationSet = computed(() => new Set(props.existingRelationTypes))

const newLabels = computed(() =>
  (source.value?.labels ?? []).filter((label) => !existingLabelSet.value.has(label)),
)
const newRelations = computed(() =>
  (source.value?.relation_types ?? []).filter(
    (relation) => !existingRelationSet.value.has(relation),
  ),
)

const allLabels = computed(() => source.value?.labels ?? [])
const allRelations = computed(() => source.value?.relation_types ?? [])
const canSubmit = computed(
  () => Boolean(source.value) && (newLabels.value.length > 0 || newRelations.value.length > 0),
)

function reset(): void {
  const first = sources.value[0]
  selectedId.value = first?.id ?? ''
}

watch(
  () => props.open,
  (open) => {
    if (!open) return
    reset()
  },
  { immediate: true },
)

// 项目列表可能在打开期间刷新：当前选择失效时回退到第一个源项目。
watch(
  sources,
  (list) => {
    if (!selectedId.value || !list.some((item) => item.id === selectedId.value)) {
      selectedId.value = list[0]?.id ?? ''
    }
  },
)

function close(): void {
  emit('close')
}

function submit(): void {
  if (!canSubmit.value) return
  emit('submit', {
    labels: [...newLabels.value],
    relation_types: [...newRelations.value],
  })
}

function handleKeydown(event: KeyboardEvent): void {
  if (!props.open) return
  if (event.key === 'Escape') {
    event.preventDefault()
    close()
  }
}

onMounted(() => window.addEventListener('keydown', handleKeydown))
onBeforeUnmount(() => window.removeEventListener('keydown', handleKeydown))
</script>

<template>
  <div v-if="open" class="mx-modal-backdrop" @click.self="close">
    <section
      ref="dialogRef"
      class="mx-modal ipd-dialog"
      role="dialog"
      aria-modal="true"
      aria-labelledby="ipd-title"
      tabindex="-1"
    >
      <header class="ipd-head">
        <div>
          <span class="ipd-eyebrow">Project Dictionary</span>
          <h2 id="ipd-title" class="ipd-title">继承项目字典</h2>
          <p class="ipd-subtitle">
            选择已配置好的项目，把它的实体标签和关系类型合并到当前项目。
          </p>
        </div>
        <button type="button" class="ipd-close" aria-label="关闭" @click="close">×</button>
      </header>

      <div class="ipd-body">
        <label class="ipd-field">
          <span class="ipd-field-label">源项目</span>
          <select v-model="selectedId" class="ipd-select">
            <option v-if="sources.length === 0" value="">没有其他项目可继承</option>
            <option v-for="item in sources" :key="item.id" :value="item.id">
              {{ item.name }}（{{ item.labels.length }} 标签 / {{ item.relation_types.length }} 关系）
            </option>
          </select>
        </label>

        <div v-if="source" class="ipd-preview">
          <div class="ipd-summary">
            <span class="ipd-count">标签 {{ allLabels.length }} 个</span>
            <span class="ipd-count">关系 {{ allRelations.length }} 种</span>
            <span class="ipd-new">
              将新增 {{ newLabels.length }} 个标签、{{ newRelations.length }} 种关系
            </span>
          </div>

          <div v-if="newLabels.length > 0" class="ipd-preview-block">
            <span class="ipd-preview-label">新增标签</span>
            <div class="ipd-chips">
              <span v-for="label in newLabels" :key="label" class="ipd-chip">{{ label }}</span>
            </div>
          </div>
          <div v-if="newRelations.length > 0" class="ipd-preview-block">
            <span class="ipd-preview-label">新增关系</span>
            <div class="ipd-chips">
              <span v-for="relation in newRelations" :key="relation" class="ipd-chip is-relation">
                {{ relation }}
              </span>
            </div>
          </div>
          <p v-if="canSubmit === false" class="ipd-empty">
            源项目的标签和关系当前项目都已经有了，无需继承。
          </p>
          <p v-else class="ipd-hint">
            已有同名标签/关系会保留当前项目版本，不会覆盖；继承后仍可继续编辑。
          </p>
        </div>
      </div>

      <footer class="ipd-actions">
        <span class="ipd-spacer"></span>
        <button type="button" class="mx-btn btn-ghost" @click="close">取消</button>
        <button
          type="button"
          class="mx-btn mx-btn-primary"
          :disabled="!canSubmit"
          @click="submit"
        >
          继承到当前项目
        </button>
      </footer>
    </section>
  </div>
</template>

<style scoped>
.ipd-dialog {
  width: min(520px, 100%);
}

.ipd-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  padding: 16px 18px 10px;
}

.ipd-eyebrow {
  color: var(--ink-4);
  font-family: var(--font-mono);
  font-size: 9px;
  letter-spacing: 0.12em;
  text-transform: uppercase;
}

.ipd-title {
  margin: 2px 0 3px;
  color: var(--ink);
  font-family: var(--font-serif);
  font-size: 20px;
  font-weight: 500;
}

.ipd-subtitle {
  margin: 0;
  color: var(--ink-3);
  font-size: 11px;
  line-height: 1.55;
}

.ipd-close {
  flex: none;
  width: 26px;
  height: 26px;
  border: 0;
  border-radius: 50%;
  background: transparent;
  color: var(--ink-3);
  font-size: 18px;
  line-height: 1;
  cursor: pointer;
}

.ipd-close:hover {
  background: var(--surface-sunken);
  color: var(--ink);
}

.ipd-body {
  display: flex;
  flex-direction: column;
  gap: 13px;
  padding: 4px 18px 14px;
}

.ipd-field {
  display: flex;
  flex-direction: column;
  gap: 5px;
}

.ipd-field-label {
  color: var(--ink-2);
  font-size: 11px;
  font-weight: 600;
}

.ipd-select {
  width: 100%;
  height: 34px;
  padding: 0 9px;
  border: 1px solid var(--line);
  border-radius: var(--radius-sm);
  background: var(--surface-raised);
  color: var(--ink);
  font-size: 12px;
}

.ipd-preview {
  padding: 11px 12px;
  border: 1px solid var(--line);
  border-radius: var(--radius);
  background: var(--surface-sunken);
}

.ipd-summary {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px 10px;
}

.ipd-count {
  color: var(--ink-2);
  font-size: 11px;
  font-weight: 600;
}

.ipd-new {
  color: var(--signal);
  font-size: 10.5px;
}

.ipd-preview-block {
  margin-top: 9px;
}

.ipd-preview-label {
  display: block;
  margin-bottom: 4px;
  color: var(--ink-3);
  font-size: 10.5px;
}

.ipd-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
  max-height: 112px;
  overflow-y: auto;
}

.ipd-chip {
  padding: 2px 7px;
  border: 1px solid var(--line);
  border-radius: 999px;
  background: var(--surface-raised);
  color: var(--ink-2);
  font-size: 10.5px;
}

.ipd-chip.is-relation {
  border-color: color-mix(in srgb, var(--signal) 22%, var(--line));
  color: var(--signal);
}

.ipd-empty,
.ipd-hint {
  margin: 9px 0 0;
  color: var(--ink-4);
  font-size: 10.5px;
  line-height: 1.5;
}

.ipd-empty {
  color: var(--danger);
}

.ipd-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 11px 18px;
  border-top: 1px solid var(--line);
  background: var(--surface-sunken);
}

.ipd-spacer {
  flex: 1;
}
</style>
