<script setup lang="ts">
import { computed } from 'vue'
import { useRoute } from 'vue-router'
import { useAuth } from '../composables/useAuth'

const route = useRoute()
// 顶栏只承担登出动作，用户身份展示已按需求移除
const { logout } = useAuth()

const moduleTitle = computed(() =>
  typeof route.meta.title === 'string' ? route.meta.title : '标注工作台',
)

// 当前模块的英文眉题，配合中文标题形成「展示字 + 界面字」的层级
const moduleEyebrow = computed(() => {
  switch (route.name) {
    case 'text-annotation':
      return 'Text Annotation'
    case 'image-annotation':
      return 'Image Annotation'
    case 'qa-annotation':
      return 'Q&A Annotation'
    case 'standard-classify':
      return 'Standard Classification'
    case 'mixed-annotation':
      return 'Mixed Annotation'
    case 'model-annotation':
      return 'Model Annotation'
    default:
      return 'Workspace'
  }
})

function handleLogout(): void {
  logout()
  // 整页跳转以清空图像标注页的模块级共享状态，避免换账号后看到上一账号的数据
  window.location.assign(`${import.meta.env.BASE_URL}login`)
}
</script>

<template>
  <header class="header app-header">
    <div class="header-brand">
      <span class="header-brand-name header-wordmark">数据标注与分类工具</span>
      <span class="header-separator" aria-hidden="true"></span>
      <div class="header-module">
        <span class="header-module-eyebrow">{{ moduleEyebrow }}</span>
        <h1 class="header-module-title">{{ moduleTitle }}</h1>
      </div>
    </div>

    <!--
      统计宿主：公共顶栏各页面共用；只有混合标注会通过 Teleport 往里渲染统计条，
      其他页面保持空节点（flex: 1 空白占位，不影响品牌与退出按钮的位置）。
    -->
    <div id="app-header-stats" class="app-header-extra"></div>

    <div class="user-info">
      <button type="button" class="logout-btn" @click="handleLogout">
        <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
          <path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4" />
          <path d="m16 17 5-5-5-5" />
          <path d="M21 12H9" />
        </svg>
        退出
      </button>
    </div>
  </header>
</template>
