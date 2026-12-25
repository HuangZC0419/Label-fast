<script setup lang="ts">
import { computed } from 'vue'
import { useHeaderMenu } from '../composables/useHeaderMenu'
import type { FileSearchItem, MixedFile, Project } from '../types'
import ProjectSwitcher from './project/ProjectSwitcher.vue'
import FileSearch from './project/FileSearch.vue'

const props = defineProps<{
  projects: Project[]
  currentProject: Project | null
  selectedFile: MixedFile | null
  fileStatusLabel: string
  /** 父组件正在导出项目 ZIP；用于禁用重复点击并切换按钮文案。 */
  exporting?: boolean
  /** 父组件正在生成标注明细 Excel；用于禁用重复点击并切换按钮文案。 */
  excelExporting?: boolean
  /** 父组件正在生成当前文件的标注版 PDF（首次可能 30–90 秒）；用于禁用重复点击并切换按钮文案。 */
  overlayExporting?: boolean
  /** 批量导入/保存期间锁定项目切换，避免写入错误项目。 */
  projectSwitchDisabled?: boolean
  /** 当前项目没有可拆分的文件时禁用「拆分项目」入口。 */
  splitDisabled?: boolean
}>()

const emit = defineEmits<{
  'select-project': [id: string]
  create: []
  /** 打开项目设置弹窗（名称 + 转换参数）。 */
  settings: []
  /** 打开项目按文件序号区间拆分弹窗。 */
  'split-project': []
  'delete-project': []
  /** 打开导入弹窗（拖拽/选择文件/选择文件夹 + 上传进度 + 队列统计）。 */
  import: []
  /** 打开当前文件的「重新 OCR」参数弹窗。 */
  reconvert: []
  /** 顶栏文件名搜索选中某条结果：由主视图切项目/选文件并高亮。 */
  'search-jump': [item: FileSearchItem]
  export: []
  /** 打开「导出 Excel 表单」弹窗（可多选项目）。 */
  'export-excel': []
  /** 导出当前选中文件的标注版 PDF（原 PDF + 标注叠加）。 */
  'overlay-pdf': []
}>()

const projectLocked = computed(() => !props.currentProject || Boolean(props.projectSwitchDisabled))
const reconvertDisabled = computed(
  () => !props.currentProject || !props.selectedFile || props.selectedFile.status === 'converting',
)
const moreDisabled = computed(() => projectLocked.value && reconvertDisabled.value)
const projectMenu = useHeaderMenu('projectMenuRoot', () => moreDisabled.value)

// ZIP 和 Excel 各自防重复，标注版 PDF 生成期间需避免与其他导出任务并发启动。
const exportBusy = computed(() => Boolean(props.exporting || props.excelExporting || props.overlayExporting))
const zipDisabled = computed(() => !props.currentProject || props.exporting)
const excelDisabled = computed(() => !props.projects.length || props.excelExporting)
const overlayPdfDisabled = computed(() => props.selectedFile?.status !== 'completed' || exportBusy.value)
const exportDisabled = computed(() => Boolean(zipDisabled.value && excelDisabled.value && overlayPdfDisabled.value))
const exportMenu = useHeaderMenu('exportMenuRoot', () => exportDisabled.value)

const overlayPdfTitle = computed(() => {
  if (!props.selectedFile) return '请先选择要导出标注版 PDF 的文件'
  if (props.selectedFile.status !== 'completed') {
    return '该文件尚未完成转换，暂时无法生成标注版 PDF'
  }
  if (props.overlayExporting) return '正在生成标注版 PDF（首次约需 1 分钟），请稍候…'
  if (props.exporting || props.excelExporting) return '当前有其它导出任务进行中，请稍候再试'
  return '把当前文件的标注叠加到原始 PDF 上并下载（首次约需 1 分钟）'
})

</script>

<template>
  <div class="mx-header">
    <ProjectSwitcher
      :projects="projects"
      :current-project="currentProject"
      :project-switch-disabled="projectSwitchDisabled"
      @select-project="emit('select-project', $event)"
      @create="emit('create')"
    />

    <div
      ref="projectMenuRoot"
      class="header-menu"
      @keydown="projectMenu.onKeydown"
      @focusout="projectMenu.onFocusout"
    >
      <button
        type="button"
        class="mx-btn btn-ghost header-menu-btn"
        :disabled="moreDisabled"
        aria-haspopup="menu"
        :aria-expanded="projectMenu.open"
        :aria-controls="projectMenu.open ? 'mx-project-menu' : undefined"
        title="更多操作（项目设置、拆分、重新 OCR、删除）"
        aria-label="更多操作"
        @click="projectMenu.toggle"
      >
        <svg viewBox="0 0 16 16" fill="currentColor" aria-hidden="true">
          <circle cx="3" cy="8" r="1.35" />
          <circle cx="8" cy="8" r="1.35" />
          <circle cx="13" cy="8" r="1.35" />
        </svg>
      </button>
      <div
        v-if="projectMenu.open"
        id="mx-project-menu"
        class="header-menu-panel"
        role="menu"
        aria-label="更多操作"
      >
        <button
          type="button"
          role="menuitem"
          tabindex="-1"
          class="header-menu-item"
          :disabled="projectLocked"
          @click="projectMenu.close(true); emit('settings')"
        >
          <svg viewBox="0 0 20 20" aria-hidden="true">
            <path d="M3 6h3m4 0h7M3 14h7m4 0h3" />
            <circle cx="8" cy="6" r="2" />
            <circle cx="12" cy="14" r="2" />
          </svg>
          项目设置
        </button>
        <button
          type="button"
          role="menuitem"
          tabindex="-1"
          class="header-menu-item"
          :disabled="projectLocked || splitDisabled"
          :title="splitDisabled ? '当前项目没有可拆分的文件' : '按文件序号区间拆分为多个新项目'"
          @click="projectMenu.close(true); emit('split-project')"
        >
          <svg viewBox="0 0 20 20" aria-hidden="true">
            <path d="M10 17v-4a7 7 0 0 0-7-7m7 7a7 7 0 0 1 7-7M3 10V3h4m10 7V3h-4" />
          </svg>
          拆分项目
        </button>
        <button
          type="button"
          role="menuitem"
          tabindex="-1"
          class="header-menu-item"
          :disabled="reconvertDisabled"
          :title="!selectedFile ? '请先选择要重新识别的文件' : selectedFile.status === 'converting'
            ? '文件转换中，请稍后再试' : '重新识别将清空当前文件已有的标注'"
          @click="projectMenu.close(true); emit('reconvert')"
        >
          <svg viewBox="0 0 20 20" aria-hidden="true">
            <path d="M16.8 8a7 7 0 1 0 .2 3.5M17 3v5h-5" />
          </svg>
          重新 OCR 当前文件
        </button>
        <div class="header-menu-sep" role="separator" />
        <button
          type="button"
          role="menuitem"
          tabindex="-1"
          class="header-menu-item is-danger"
          :disabled="projectLocked"
          @click="projectMenu.close(true); emit('delete-project')"
        >
          <svg viewBox="0 0 20 20" aria-hidden="true">
            <path d="M3 5h14M7 5V3h6v2M5 5l1 12h8l1-12M8.5 8.5v5m3-5v5" />
          </svg>
          删除项目
        </button>
      </div>
    </div>

    <button
      type="button"
      class="mx-btn header-import"
      :disabled="!currentProject"
      :title="currentProject ? '导入 PDF、图片或整个文件夹' : '请先新建或选择项目'"
      @click="emit('import')"
    >
      <svg viewBox="0 0 20 20" aria-hidden="true">
        <path d="M10 12V3m-4 4 4-4 4 4M3 13v2.5A1.5 1.5 0 0 0 4.5 17h11a1.5 1.5 0 0 0 1.5-1.5V13" />
      </svg>
      导入
    </button>

    <FileSearch @jump="emit('search-jump', $event)" />

    <!-- 保留工作区的常驻挂载点，文件标题与视图控件由 MixedWorkspace 传送至此。 -->
    <div class="header-workspace">
      <slot name="workspace">
        <div class="header-file" :class="{ 'is-empty': !selectedFile }" :title="selectedFile?.name">
          <span class="file-state-dot" :class="selectedFile && `is-${selectedFile.status}`" aria-hidden="true" />
          <span v-if="selectedFile" class="header-file-name">{{ selectedFile.name }}</span>
          <span class="header-file-state">{{ selectedFile ? fileStatusLabel : '未选择文件' }}</span>
        </div>
      </slot>
    </div>

    <div
      ref="exportMenuRoot"
      class="header-menu header-export"
      @keydown="exportMenu.onKeydown"
      @focusout="exportMenu.onFocusout"
    >
      <button
        type="button"
        class="mx-btn mx-btn-primary"
        :disabled="exportDisabled"
        :aria-busy="exportBusy"
        aria-haspopup="menu"
        :aria-expanded="exportMenu.open"
        :aria-controls="exportMenu.open ? 'mx-export-menu' : undefined"
        :title="overlayExporting ? overlayPdfTitle : '导出项目、标注明细或标注版 PDF'"
        @click="exportMenu.toggle"
      >
        <span v-if="exportBusy" class="spinner spinner-sm" aria-hidden="true" />
        <svg v-else viewBox="0 0 20 20" aria-hidden="true">
          <path d="M10 3v9m-4-4 4 4 4-4M3 13v2.5A1.5 1.5 0 0 0 4.5 17h11a1.5 1.5 0 0 0 1.5-1.5V13" />
        </svg>
        {{ exportBusy ? '导出中' : '导出' }}
        <svg class="header-chevron" viewBox="0 0 16 16" aria-hidden="true">
          <path d="m4 6 4 4 4-4" />
        </svg>
      </button>
      <div
        v-if="exportMenu.open"
        id="mx-export-menu"
        class="header-menu-panel"
        role="menu"
        aria-label="导出"
      >
        <button
          type="button"
          role="menuitem"
          tabindex="-1"
          class="header-menu-item"
          :disabled="zipDisabled"
          :aria-busy="exporting"
          title="将当前项目导出为 ZIP 压缩包"
          @click="exportMenu.close(true); emit('export')"
        >
          <svg viewBox="0 0 20 20" aria-hidden="true">
            <path d="M3 3h14v4H3zM4 7v10h12V7M8 10h4" />
          </svg>
          {{ exporting ? '当前项目导出中…' : '当前项目' }}
          <span class="header-format">ZIP</span>
        </button>
        <button
          type="button"
          role="menuitem"
          tabindex="-1"
          class="header-menu-item"
          :disabled="excelDisabled"
          :aria-busy="excelExporting"
          title="导出标注明细 Excel，可选择多个项目"
          @click="exportMenu.close(true); emit('export-excel')"
        >
          <svg viewBox="0 0 20 20" aria-hidden="true">
            <rect x="2.5" y="3.5" width="15" height="13" rx="1.5" />
            <path d="M3 8h14M8 8v8m0-4h9" />
          </svg>
          {{ excelExporting ? '标注明细导出中…' : '标注明细（可多选项目）' }}
          <span class="header-format">Excel</span>
        </button>
        <button
          type="button"
          role="menuitem"
          tabindex="-1"
          class="header-menu-item"
          :disabled="overlayPdfDisabled"
          :aria-busy="overlayExporting"
          :title="overlayPdfTitle"
          @click="exportMenu.close(true); emit('overlay-pdf')"
        >
          <svg viewBox="0 0 20 20" aria-hidden="true">
            <path d="M4 2.5h7L16 7v10.5H4zM11 3v4h5M7 10.5h4M7 14h6" />
          </svg>
          {{ overlayExporting ? '标注版生成中…' : '当前文件（含标注）' }}
          <span class="header-format">PDF</span>
        </button>
      </div>
    </div>
  </div>
</template>
