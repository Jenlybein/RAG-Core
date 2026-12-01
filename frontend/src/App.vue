<script setup lang="ts">
/**
 * 布局壳层：
 * - `meta.layout === 'blank'`（如 `/login`）：整屏直出，不挂导航壳；
 * - 业务页：左侧可折叠 `AppSidebar` + 右侧 56px 吸顶 `AppHeader` + 宽画布主区（`max-w-page: 1360px`）。
 */
import { computed, ref, watch } from 'vue'
import { useRoute } from 'vue-router'

import AppHeader from './components/AppHeader.vue'
import AppSidebar from './components/AppSidebar.vue'

const SIDEBAR_STORAGE_KEY = 'rag-console.sidebar.collapsed'

const route = useRoute()
const isBlankLayout = computed(() => route.meta.layout === 'blank')

function readCollapsed(): boolean {
  try {
    return window.localStorage.getItem(SIDEBAR_STORAGE_KEY) === '1'
  } catch {
    return false
  }
}

const sidebarCollapsed = ref<boolean>(readCollapsed())
const mobileNavOpen = ref(false)

watch(sidebarCollapsed, (val) => {
  try {
    window.localStorage.setItem(SIDEBAR_STORAGE_KEY, val ? '1' : '0')
  } catch {
    // 隐私模式忽略
  }
})
</script>

<template>
  <div v-if="isBlankLayout" class="min-h-dvh bg-canvas">
    <main id="main-content" tabindex="-1">
      <RouterView />
    </main>
  </div>

  <div v-else class="flex min-h-dvh bg-canvas">
    <AppSidebar
      v-model:collapsed="sidebarCollapsed"
      v-model:mobile-open="mobileNavOpen"
    />

    <div class="flex min-w-0 flex-1 flex-col">
      <AppHeader @open-mobile-nav="mobileNavOpen = true" />

      <main
        id="main-content"
        tabindex="-1"
        class="mx-auto w-full max-w-page flex-1 px-4 pb-14 pt-6 sm:px-6 lg:px-8"
      >
        <RouterView />
      </main>
    </div>
  </div>
</template>
