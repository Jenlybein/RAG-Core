<script setup lang="ts">
/**
 * 56px 吸顶透明磨砂顶栏。
 *
 * 导航链接已全部迁移至左侧可折叠 `AppSidebar`，顶栏专注呈现：
 * 1) 窄屏抽屉菜单开关 + 当前所在模块定位；
 * 2) 全断点常驻的 `<ThemeSwitch />`（修复移动端无法切明暗）；
 * 3) 当前身份胶囊与登出。
 */
import { useQuery, useQueryClient } from '@tanstack/vue-query'
import { ElMessage } from 'element-plus'
import { computed, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import { ApiError } from '../lib/envelope'
import { CONSOLE_ME_QUERY_KEY, fetchMe, submitLogout } from '../services/console'
import { homePathFor, navFor } from '../utils/access'
import ThemeSwitch from './ThemeSwitch.vue'

const emit = defineEmits<{
  'open-mobile-nav': []
}>()

const route = useRoute()
const router = useRouter()
const queryClient = useQueryClient()

const meQuery = useQuery({
  queryKey: CONSOLE_ME_QUERY_KEY,
  queryFn: fetchMe,
  staleTime: 10_000,
  retry: false,
})

const account = computed(() => meQuery.data.value?.account ?? null)
const homePath = computed(() => homePathFor(account.value?.role))
const navItems = computed(() => navFor(account.value?.role))

const currentSectionLabel = computed(() => {
  const matched = navItems.value.find((item) => route.path.startsWith(item.to))
  if (matched !== undefined) return matched.label
  return typeof route.meta.title === 'string' ? route.meta.title : 'RAG-Core'
})

const loggingOut = ref(false)

async function logout(): Promise<void> {
  loggingOut.value = true
  try {
    await submitLogout()
    queryClient.removeQueries({ queryKey: CONSOLE_ME_QUERY_KEY })
    await router.push('/login')
  } catch (error) {
    ElMessage.error(error instanceof ApiError ? error.message : String(error))
  } finally {
    loggingOut.value = false
  }
}
</script>

<template>
  <header class="sticky top-0 z-30">
    <div
      data-header-capsule
      class="flex h-[56px] w-full items-center justify-between gap-3 border-b border-line/80 bg-surface/90 px-4 backdrop-blur-lg backdrop-saturate-150 sm:px-6"
    >
      <div class="flex min-w-0 items-center gap-2.5">
        <!-- 平板/移动端菜单按钮（<1024px） -->
        <button
          type="button"
          class="pressable grid h-8 w-8 shrink-0 place-items-center rounded-small border border-line/80 bg-surface-muted text-ink lg:hidden"
          aria-label="打开导航菜单"
          @click="emit('open-mobile-nav')"
        >
          <svg viewBox="0 0 24 24" class="h-4 w-4" fill="none" stroke="currentColor" stroke-width="1.8">
            <path stroke-linecap="round" d="M4 7h16M4 12h16M4 17h16" />
          </svg>
        </button>

        <!-- 窄屏品牌标（桌面端已在左侧边栏显示） -->
        <RouterLink :to="homePath" class="flex shrink-0 items-center gap-2 lg:hidden">
          <span
            class="grid h-7 w-7 place-items-center rounded-[8px] bg-accent text-[12px] font-semibold text-white"
            aria-hidden="true"
            >R</span
          >
        </RouterLink>

        <span class="truncate text-[13.5px] font-medium text-ink">
          {{ currentSectionLabel }}
        </span>
      </div>

      <!-- 全断点常驻工具区：主题开关、账号、退出 -->
      <div class="flex shrink-0 items-center gap-2.5">
        <ThemeSwitch />
        <span
          v-if="account !== null"
          class="hidden items-center gap-1.5 rounded-pill border border-line/70 bg-surface-muted px-2.5 py-1 text-[12px] text-ink sm:inline-flex"
        >
          <span class="h-1.5 w-1.5 rounded-full bg-ok" aria-hidden="true" />
          <span class="max-w-[140px] truncate font-medium">{{ account.username }}</span>
        </span>
        <el-button size="small" :loading="loggingOut" @click="logout">登出</el-button>
      </div>
    </div>
  </header>
</template>
