<script setup lang="ts">
defineProps<{
  mode: 'annotate' | 'edit'
  disabled?: boolean
}>()

const emit = defineEmits<{
  toggle: []
}>()

const modes = [
  { value: 'annotate', label: '标注', title: '选择正文并标注实体和关系' },
  { value: 'edit', label: '修订', title: '修订正文内容，保存修改会清空已有的实体和关系标注' },
] as const
</script>

<template>
  <div class="mode-switch" role="group" aria-label="正文模式">
    <button
      v-for="item in modes"
      :key="item.value"
      type="button"
      :aria-pressed="mode === item.value"
      :title="item.title"
      :disabled="disabled"
      @click="mode !== item.value && emit('toggle')"
    >
      <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round" stroke-linecap="round" aria-hidden="true">
        <path v-if="item.value === 'annotate'" d="M3 4a1 1 0 0 1 1-1h8l9 9a1.5 1.5 0 0 1 0 2l-7 7a1.5 1.5 0 0 1-2 0l-9-9ZM8 8h.01" />
        <path v-else d="m15 5 4 4M4 16 17 3a2.8 2.8 0 0 1 4 4L8 20l-5 1Z" />
      </svg>
      {{ item.label }}
    </button>
  </div>
</template>

<style scoped>
.mode-switch {
  display: inline-flex;
  align-items: stretch;
  height: 34px;
  padding: 3px;
  border-radius: 9px;
  background: var(--mw-sunken);
}

.mode-switch button {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 0 9px;
  border: 0;
  border-radius: 6px;
  background: transparent;
  color: var(--mw-ink-2);
  font: inherit;
  white-space: nowrap;
  cursor: pointer;
}

.mode-switch button:hover:not(:disabled) {
  color: var(--mw-signal-deep);
}

.mode-switch button[aria-pressed="true"] {
  background: var(--mw-raised);
  color: var(--mw-signal-ink);
  font-weight: 600;
  box-shadow: var(--mw-shadow-xs);
  cursor: default;
}

.mode-switch button:disabled {
  opacity: .5;
  cursor: not-allowed;
}

@container mw-head (max-width: 480px) {
  .mode-switch svg {
    display: none;
  }
}
</style>
