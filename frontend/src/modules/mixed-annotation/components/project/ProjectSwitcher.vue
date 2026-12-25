<script setup lang="ts">
import { useHeaderMenu } from '../../composables/useHeaderMenu'
import type { Project } from '../../types'

const props = defineProps<{
  projects: Project[]
  currentProject: Project | null
  /** 批量导入/保存期间锁定项目切换，避免写入错误项目。 */
  projectSwitchDisabled?: boolean
}>()

const emit = defineEmits<{
  'select-project': [id: string]
  create: []
}>()

const menu = useHeaderMenu('rootRef', () => Boolean(props.projectSwitchDisabled))

function selectProject(id: string): void {
  const isSame = props.currentProject?.id === id
  menu.close(true)
  // 切到同一项目时只关闭面板，不重复触发父级加载。
  if (!isSame) emit('select-project', id)
}

/** 面板内「新建项目」入口：先收起面板，再把焦点交还触发器。 */
function createProject(): void {
  menu.close(true)
  emit('create')
}
</script>

<template>
  <div
    ref="rootRef"
    class="project-switch"
    @keydown="menu.onKeydown"
    @focusout="menu.onFocusout"
  >
    <button
      type="button"
      class="project-switch-trigger"
      :class="{ 'is-open': menu.open }"
      :disabled="projectSwitchDisabled"
      :title="
        projectSwitchDisabled
          ? '当前操作进行中，暂时无法切换项目'
          : currentProject
            ? `当前项目「${currentProject.name}」，点击切换或新建项目`
            : '切换或新建项目'
      "
      aria-haspopup="menu"
      :aria-expanded="menu.open"
      :aria-controls="menu.open ? 'project-switch-panel' : undefined"
      @click="menu.toggle"
    >
      <svg class="project-switch-icon" viewBox="0 0 20 20" aria-hidden="true">
        <path d="M2 5a1.5 1.5 0 0 1 1.5-1.5H8l2 2h6.5A1.5 1.5 0 0 1 18 7v8a1.5 1.5 0 0 1-1.5 1.5h-13A1.5 1.5 0 0 1 2 15zM2 8h16" />
      </svg>
      <span class="sr-only">当前项目</span>
      <span class="project-switch-name">{{ currentProject?.name ?? '选择或新建项目' }}</span>
      <svg
        class="project-switch-chevron"
        viewBox="0 0 16 16"
        fill="none"
        stroke="currentColor"
        stroke-width="1.5"
        stroke-linecap="round"
        stroke-linejoin="round"
        aria-hidden="true"
      >
        <path d="m4.5 6.5 3.5 3.5 3.5-3.5" />
      </svg>
    </button>

    <div
      v-if="menu.open"
      id="project-switch-panel"
      class="project-switch-panel"
      role="menu"
      aria-label="项目切换"
    >
      <!-- 包裹层用 presentation，避免 menu 内出现非 menuitem 的可访问节点。 -->
      <div class="project-switch-caption" role="presentation">
        <span>全部项目</span>
        <span class="project-switch-count">{{ projects.length }}</span>
      </div>

      <div class="project-switch-list" role="presentation">
        <button
          v-for="project in projects"
          :key="project.id"
          type="button"
          role="menuitemradio"
          tabindex="-1"
          class="project-switch-item"
          :class="{ 'is-active': project.id === currentProject?.id }"
          :aria-checked="project.id === currentProject?.id"
          @click="selectProject(project.id)"
        >
          <span class="project-switch-item-name">{{ project.name }}</span>
          <svg
            v-if="project.id === currentProject?.id"
            class="project-switch-check"
            viewBox="0 0 16 16"
            fill="none"
            stroke="currentColor"
            stroke-width="1.8"
            stroke-linecap="round"
            stroke-linejoin="round"
            aria-hidden="true"
          >
            <path d="m3.5 8.5 3 3 6-6.5" />
          </svg>
        </button>
        <p v-if="projects.length === 0" class="project-switch-empty">
          还没有项目，先新建一个吧
        </p>
      </div>

      <div class="project-switch-sep" role="separator" />

      <button
        type="button"
        role="menuitem"
        tabindex="-1"
        class="project-switch-create"
        @click="createProject"
      >
        <svg
          viewBox="0 0 16 16"
          fill="none"
          stroke="currentColor"
          stroke-width="1.6"
          stroke-linecap="round"
          aria-hidden="true"
        >
          <path d="M8 3v10M3 8h10" />
        </svg>
        新建项目
      </button>
    </div>
  </div>
</template>
