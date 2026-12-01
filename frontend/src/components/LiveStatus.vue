<script setup lang="ts">
import { computed } from 'vue'

import { refreshModeLabel, type RefreshMode } from '../lib/refreshPolicy'

const props = defineProps<{
  updatedAt: string | null
  mode: RefreshMode
  refreshing?: boolean
}>()

const emit = defineEmits<{ refresh: [] }>()

const clock = computed<string>(() => {
  if (props.updatedAt === null) return '尚未读取'
  const at = new Date(props.updatedAt)
  if (Number.isNaN(at.getTime())) return '时间未知'
  return at.toLocaleTimeString('zh-CN', { hour12: false })
})

const label = computed<string>(() => refreshModeLabel(props.mode))
</script>

<template>
  <div class="flex flex-wrap items-center gap-x-2 gap-y-1 text-xs text-muted">
    <span class="tabular-nums">更新于 {{ clock }}</span>
    <span class="text-line-strong" aria-hidden="true">·</span>
    <span
      class="inline-flex items-center gap-1.5"
      :class="mode === 'live' ? 'font-medium text-accent' : ''"
    >
      <span
        v-if="mode === 'live'"
        class="h-1.5 w-1.5 rounded-full bg-accent"
        aria-hidden="true"
      />
      {{ label }}
    </span>
    <el-button
      link
      type="primary"
      size="small"
      :loading="refreshing === true"
      @click="emit('refresh')"
    >
      刷新
    </el-button>
  </div>
</template>
