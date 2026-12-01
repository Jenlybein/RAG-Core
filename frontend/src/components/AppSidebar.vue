<script setup lang="ts">
/**
 * 左侧导航栏（桌面可折叠 232px / 64px，窄屏 <1024px 切换为玻璃抽屉）。
 * 彻底解决 8 项管理导航在 920–1120px 顶栏横向裁切与拥挤问题。
 */
import { useQuery } from '@tanstack/vue-query'
import { computed, watch } from 'vue'
import { useRoute } from 'vue-router'

import { CONSOLE_ME_QUERY_KEY, fetchMe } from '../services/console'
import { homePathFor, navGroupsFor, type NavIconKey } from '../utils/access'

const props = defineProps<{
  collapsed: boolean
  mobileOpen: boolean
}>()

const emit = defineEmits<{
  'update:collapsed': [value: boolean]
  'update:mobileOpen': [value: boolean]
}>()

const route = useRoute()

const meQuery = useQuery({
  queryKey: CONSOLE_ME_QUERY_KEY,
  queryFn: fetchMe,
  staleTime: 10_000,
  retry: false,
})

const account = computed(() => meQuery.data.value?.account ?? null)
const role = computed(() => account.value?.role ?? null)
const groups = computed(() => navGroupsFor(role.value))
const homePath = computed(() => homePathFor(role.value))
const roleBadge = computed(() => {
  if (role.value === 'admin') return '平台管理台'
  if (role.value === 'user') return '租户工作台'
  return '控制台'
})

function isCurrent(to: string): boolean {
  if (to === '/usage') {
    return route.path === '/usage' || route.path.startsWith('/usage/')
  }
  if (to === '/admin/usage') {
    return route.path === '/admin/usage' || route.path.startsWith('/admin/usage/')
  }
  return to === '/' ? route.path === '/' : route.path.startsWith(to)
}

watch(
  () => route.fullPath,
  () => {
    if (props.mobileOpen) emit('update:mobileOpen', false)
  },
)

/** 简洁线性 16×16 图标路径集合（零额外图标库体积，1.75px 统一线宽）。 */
function iconPath(icon?: NavIconKey): string {
  switch (icon) {
    case 'kb':
      return 'M4 5.5A2.5 2.5 0 0 1 6.5 3H20v15.5a2.5 2.5 0 0 1-2.5 2.5H6.5A2.5 2.5 0 0 1 4 18.5v-13ZM8 7h8M8 11h8M8 15h5'
    case 'keys':
      return 'M15 7a4 4 0 1 1-3.46 6H9v2H7v2H4v-3l6.17-6.17A4 4 0 0 1 15 7Zm1 1.5a1 1 0 1 0 0 2 1 1 0 0 0 0-2Z'
    case 'usage':
      return 'M4 19h16M7 15v-4M12 15V7M17 15v-6'
    case 'retrieve':
      return 'M11 4a7 7 0 1 0 4.95 11.95L20 20l-4.05-4.05A7 7 0 0 0 11 4Zm-3 7h6M11 8v6'
    case 'traces':
      return 'M4 6h5v3H4V6Zm4 5h8v3H8v-3Zm4 5h8v3h-8v-3Z'
    case 'accounts':
      return 'M16 19v-1.5A3.5 3.5 0 0 0 12.5 14h-5A3.5 3.5 0 0 0 4 17.5V19m11-11a3 3 0 1 1-6 0 3 3 0 0 1 6 0Zm5 11v-1.5a3 3 0 0 0-2.2-2.9M16.5 5.3a3 3 0 0 1 0 5.4'
    case 'plans':
      return 'M4 7a2 2 0 0 1 2-2h12a2 2 0 0 1 2 2v10a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V7Zm0 4h16M8 15h3'
    case 'audit':
      return 'M6 4h9l3 3v13a1 1 0 0 1-1 1H6a1 1 0 0 1-1-1V5a1 1 0 0 1 1-1Zm3 7h6M9 15h6M9 7h3'
    case 'models':
      return 'M12 3 4 7.5v9L12 21l8-4.5v-9L12 3Zm0 0v9m0 0 8-4.5M12 12 4 7.5'
    case 'retrieval':
      return 'M4 7h10m4 0h2M14 7a2 2 0 1 1-4 0 2 2 0 0 1 4 0ZM4 12h4m4 0h8M12 12a2 2 0 1 1-4 0 2 2 0 0 1 4 0ZM4 17h12m4 0h0M18 17a2 2 0 1 1-4 0 2 2 0 0 1 4 0Z'
    case 'observability':
      return 'M3 12h4l2.5-6 4 12 2.5-6H21'
    case 'evaluation':
      return 'M9 12.5 11 14.5 15.5 10M7 4h10a2 2 0 0 1 2 2v12a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2Z'
    default:
      return 'M4 6h16M4 12h16M4 18h16'
  }
}
</script>

<template>
  <!-- 桌面固定可折叠左侧边栏（≥1024px） -->
  <aside
    class="sticky top-0 hidden h-dvh shrink-0 flex-col border-r border-line/80 bg-surface transition-[width] duration-200 ease-ease-out-expo lg:flex"
    :class="collapsed ? 'w-[68px]' : 'w-[236px]'"
    aria-label="主导航"
  >
    <!-- 顶部品牌与折叠按钮 -->
    <div
      class="flex h-[56px] shrink-0 items-center border-b border-line/70 px-3.5"
      :class="collapsed ? 'justify-center' : 'justify-between gap-2'"
    >
      <RouterLink
        :to="homePath"
        class="flex min-w-0 items-center gap-2.5"
        :title="collapsed ? 'RAG-Core' : undefined"
      >
        <span
          class="grid h-8 w-8 shrink-0 place-items-center rounded-[10px] bg-accent text-[13px] font-semibold leading-none text-white shadow-sm"
          aria-hidden="true"
          >R</span
        >
        <div v-if="!collapsed" class="min-w-0">
          <p class="truncate text-[14px] font-semibold tracking-tight text-ink">RAG-Core</p>
          <p class="truncate text-[11px] text-muted">{{ roleBadge }}</p>
        </div>
      </RouterLink>

      <button
        v-if="!collapsed"
        type="button"
        class="pressable grid h-7 w-7 shrink-0 place-items-center rounded-small text-muted hover:bg-surface-muted hover:text-ink"
        title="折叠导航栏"
        aria-label="折叠导航栏"
        @click="emit('update:collapsed', true)"
      >
        <svg viewBox="0 0 24 24" class="h-4 w-4" fill="none" stroke="currentColor" stroke-width="1.8">
          <path stroke-linecap="round" stroke-linejoin="round" d="M15 6l-6 6 6 6" />
        </svg>
      </button>
    </div>

    <!-- 分组导航列表 -->
    <nav class="flex-1 overflow-y-auto px-2.5 py-3.5">
      <div v-for="(group, idx) in groups" :key="group.title" :class="idx > 0 ? 'mt-4' : ''">
        <p
          v-if="!collapsed"
          class="mb-1.5 px-3 text-[11px] font-semibold tracking-wide text-faint"
        >
          {{ group.title }}
        </p>
        <div v-else-if="idx > 0" class="mx-2 mb-2.5 border-t border-line/70" />

        <div class="space-y-0.5">
          <RouterLink
            v-for="item in group.items"
            :key="item.to"
            :to="item.to"
            class="sidebar-item"
            :class="[
              isCurrent(item.to) ? 'is-active' : '',
              collapsed ? 'justify-center px-0' : '',
            ]"
            :title="collapsed ? item.label : undefined"
            :aria-current="isCurrent(item.to) ? 'page' : undefined"
          >
            <svg
              viewBox="0 0 24 24"
              class="h-[17px] w-[17px] shrink-0"
              fill="none"
              stroke="currentColor"
              stroke-width="1.75"
              stroke-linecap="round"
              stroke-linejoin="round"
              aria-hidden="true"
            >
              <path :d="iconPath(item.icon)" />
            </svg>
            <span v-if="!collapsed" class="truncate">{{ item.label }}</span>
          </RouterLink>
        </div>
      </div>
    </nav>

    <!-- 折叠态底部展开按钮 -->
    <div v-if="collapsed" class="flex shrink-0 justify-center border-t border-line/70 p-2.5">
      <button
        type="button"
        class="pressable grid h-8 w-8 place-items-center rounded-small text-muted hover:bg-surface-muted hover:text-ink"
        title="展开导航栏"
        aria-label="展开导航栏"
        @click="emit('update:collapsed', false)"
      >
        <svg viewBox="0 0 24 24" class="h-4 w-4" fill="none" stroke="currentColor" stroke-width="1.8">
          <path stroke-linecap="round" stroke-linejoin="round" d="M9 6l6 6-6 6" />
        </svg>
      </button>
    </div>
  </aside>

  <!-- 平板/移动端玻璃抽屉导航（<1024px） -->
  <el-drawer
    :model-value="mobileOpen"
    direction="ltr"
    size="264px"
    :with-header="false"
    append-to-body
    class="lg:hidden"
    @update:model-value="(val: boolean) => emit('update:mobileOpen', val)"
  >
    <div class="flex h-full flex-col">
      <div class="flex items-center justify-between border-b border-line/70 pb-3.5">
        <RouterLink :to="homePath" class="flex items-center gap-2.5">
          <span
            class="grid h-8 w-8 place-items-center rounded-[10px] bg-accent text-[13px] font-semibold text-white"
            aria-hidden="true"
            >R</span
          >
          <div>
            <p class="text-[14px] font-semibold text-ink">RAG-Core</p>
            <p class="text-[11px] text-muted">{{ roleBadge }}</p>
          </div>
        </RouterLink>

        <button
          type="button"
          class="pressable grid h-7 w-7 place-items-center rounded-small text-muted hover:text-ink"
          aria-label="关闭导航菜单"
          @click="emit('update:mobileOpen', false)"
        >
          ✕
        </button>
      </div>

      <nav class="mt-3 flex-1 overflow-y-auto">
        <div v-for="(group, idx) in groups" :key="group.title" :class="idx > 0 ? 'mt-4' : ''">
          <p class="mb-1.5 px-3 text-[11px] font-semibold tracking-wide text-faint">
            {{ group.title }}
          </p>
          <div class="space-y-0.5">
            <RouterLink
              v-for="item in group.items"
              :key="item.to"
              :to="item.to"
              class="sidebar-item"
              :class="isCurrent(item.to) ? 'is-active' : ''"
              :aria-current="isCurrent(item.to) ? 'page' : undefined"
            >
              <svg
                viewBox="0 0 24 24"
                class="h-[17px] w-[17px] shrink-0"
                fill="none"
                stroke="currentColor"
                stroke-width="1.75"
                stroke-linecap="round"
                stroke-linejoin="round"
                aria-hidden="true"
              >
                <path :d="iconPath(item.icon)" />
              </svg>
              <span class="truncate">{{ item.label }}</span>
            </RouterLink>
          </div>
        </div>
      </nav>
    </div>
  </el-drawer>
</template>
