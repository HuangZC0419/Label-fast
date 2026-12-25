<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import ProjectSidebar from '../components/image/ProjectSidebar.vue'
import ImageViewer from '../components/image/ImageViewer.vue'
import QaPanel from '../components/image/QaPanel.vue'
import { useImageProject } from '../composables/useImageProject'
import {
  hasShortcutModifier,
  isEscapeKey,
  isImeComposing,
  isSpaceConfirm,
  isTextEntryTarget,
  resolveImageNavigation,
} from '../utils/imageShortcuts'
import '../styles/image.css'

const {
  projects,
  currentProjectId,
  currentProject,
  labels,
  images,
  labeledSet,
  currentIndex,
  imagesError,
  saveStatus,
  currentImageName,
  boxesForCurrentImage,
  userContent,
  assistantContent,
  fetchProjects,
  ensureDefaultProject,
  fetchImages,
  createProject,
  switchProject,
  persistCurrentProject,
  deleteProject,
  selectImage,
  prevImage,
  nextImage,
  loadQaDraftForImage,
  saveQa,
  exportZip,
  cancelAdvance,
} = useImageProject()

const newProjectName = ref('')

/** 新建项目名称输入框由侧栏持有，仅在创建成功后由视图通知其释放焦点。 */
const sidebarRef = ref<InstanceType<typeof ProjectSidebar> | null>(null)

const hasImage = computed(() => Boolean(currentImageName.value))
const canExport = computed(() => Boolean(currentProjectId.value))

const positionLabel = computed(() => {
  if (currentIndex.value < 0 || images.value.length === 0) return ''
  return `${currentIndex.value + 1} / ${images.value.length}`
})

const emptyHint = computed(() => {
  if (!currentProjectId.value) return '请先在左侧选择或创建一个项目'
  if (imagesError.value) return imagesError.value
  return '暂无图片，请将图片放入图片存放目录'
})

const projectSelection = computed<string>({
  get: () => currentProjectId.value,
  set: (value) => {
    void handleProjectSwitch(value)
  },
})

async function handleProjectSwitch(id: string): Promise<void> {
  if (!id || id === currentProject.value.id) return

  const previousId = currentProject.value.id
  currentProjectId.value = id
  const switched = await switchProject(id)

  if (!switched) {
    currentProjectId.value = previousId
  }
}

async function handleCreateProject(): Promise<void> {
  const created = await createProject(newProjectName.value)
  if (!created) return

  newProjectName.value = ''
  // 仅在创建成功后释放名称输入框；失败时保留焦点与输入内容，便于修改后重试。
  sidebarRef.value?.releaseNewProjectFocus()
}

async function handleSaveProject(): Promise<void> {
  await persistCurrentProject()
}

async function handleDeleteProject(): Promise<void> {
  await deleteProject()
}

async function handleRefreshImages(): Promise<void> {
  await fetchImages(currentImageName.value ?? currentProject.value.last_image ?? '')
}

function handleSelectImage(index: number): void {
  selectImage(index)
}

function handleSave(): void {
  void saveQa(true)
}

function handleSkip(): void {
  saveStatus.value = null
  // “跳过（不保存）”应丢弃当前未保存的修改：恢复该图片上一次保存的内容后再切换
  loadQaDraftForImage(currentImageName.value)
  nextImage()
}

function handleExport(): void {
  void exportZip('qa')
}

function handleKeydown(event: KeyboardEvent): void {
  // 长按产生的重复按键不重复触发保存 / 切图，避免连续写入与跳过多张。
  if (event.repeat) return
  // 输入法组合期间不拦截任何按键，Space / Escape 全部交给输入法。
  if (isImeComposing(event)) return

  if (isEscapeKey(event)) {
    // 文本输入控件内只退出焦点、不改动已输入文字，随后 A/D/Space 立即可用。
    if (isTextEntryTarget(event.target) && event.target instanceof HTMLElement) {
      event.target.blur()
    }
    return
  }

  // 文本输入控件内保留原生输入语义（包括换行、空格与字符 A/D），不劫持。
  if (isTextEntryTarget(event.target)) return
  // Ctrl / Meta / Alt 组合留给浏览器，不触发确认或切图；确认键只有 Space。
  if (hasShortcutModifier(event)) return

  // Space 是唯一确认键：保存当前问答并自动下一张。
  if (isSpaceConfirm(event)) {
    event.preventDefault()
    void saveQa(true)
    return
  }

  const navigation = resolveImageNavigation(event)
  if (navigation === 'prev') {
    event.preventDefault()
    prevImage()
    return
  }
  if (navigation === 'next') {
    event.preventDefault()
    nextImage()
  }
}

onMounted(async () => {
  window.addEventListener('keydown', handleKeydown)

  await fetchProjects()
  // 首次进入且未选中项目时，默认展示示例项目
  await ensureDefaultProject()
  if (currentProjectId.value && images.value.length === 0 && !imagesError.value) {
    await fetchImages(currentProject.value.last_image || '')
  }
})

onBeforeUnmount(() => {
  window.removeEventListener('keydown', handleKeydown)
  // 页面离开时取消保存后的自动跳图，避免在另一个页面推进共享状态
  cancelAdvance()
})
</script>

<template>
  <div class="image-page image-page-qa">
    <ProjectSidebar
      ref="sidebarRef"
      v-model="projectSelection"
      v-model:newProjectName="newProjectName"
      :projects="projects"
      :current-project="currentProject"
      :images="images"
      :labeled-set="labeledSet"
      :current-index="currentIndex"
      :images-error="imagesError"
      @create-project="handleCreateProject"
      @save-project="handleSaveProject"
      @delete-project="handleDeleteProject"
      @refresh-images="handleRefreshImages"
      @select-image="handleSelectImage"
    />

    <div class="image-workspace">
      <ImageViewer
        :image-name="currentImageName"
        :boxes="boxesForCurrentImage"
        :labels="labels"
        :drawing-enabled="false"
        current-label=""
        :can-prev="currentIndex > 0"
        :can-next="currentIndex >= 0 && currentIndex < images.length - 1"
        :position-label="positionLabel"
        :empty-hint="emptyHint"
        @prev="prevImage"
        @next="nextImage"
      />

      <QaPanel
        v-model:userContent="userContent"
        v-model:assistantContent="assistantContent"
        :status="saveStatus"
        :has-image="hasImage"
        :can-export="canExport"
        @save="handleSave"
        @skip="handleSkip"
        @export-zip="handleExport"
      />
    </div>
  </div>
</template>
