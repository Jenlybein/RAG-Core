<script setup lang="ts">
/**
 * 页面头：可选上级面包屑 + 24px 精密工程标题 + 一行说明 + 右侧操作槽。
 */
export interface PageBreadcrumb {
  label: string
  to?: string
}

defineProps<{
  title: string
  subtitle?: string
  breadcrumbs?: readonly PageBreadcrumb[]
}>()
</script>

<template>
  <div class="space-y-2 pb-1">
    <nav
      v-if="breadcrumbs && breadcrumbs.length > 0"
      aria-label="面包屑导航"
      class="flex flex-wrap items-center gap-1.5 text-xs text-muted"
    >
      <template v-for="(crumb, index) in breadcrumbs" :key="`${crumb.label}-${index}`">
        <span v-if="index > 0" class="text-faint" aria-hidden="true">/</span>
        <RouterLink
          v-if="crumb.to"
          :to="crumb.to"
          class="inline-flex items-center gap-1 transition-colors duration-150 hover:text-accent"
        >
          {{ crumb.label }}
        </RouterLink>
        <span v-else class="font-medium text-ink">{{ crumb.label }}</span>
      </template>
    </nav>

    <div class="flex flex-wrap items-end justify-between gap-3">
      <div class="min-w-0">
        <div class="flex flex-wrap items-center gap-2.5">
          <h1 class="page-title">{{ title }}</h1>
          <slot name="badge" />
        </div>
        <p v-if="subtitle" class="page-subtitle">{{ subtitle }}</p>
      </div>
      <div v-if="$slots.actions" class="flex shrink-0 flex-wrap items-center gap-2">
        <slot name="actions" />
      </div>
    </div>
  </div>
</template>
