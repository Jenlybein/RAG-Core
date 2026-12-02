<script setup lang="ts">
import { Refresh } from '@element-plus/icons-vue'
import { computed } from 'vue'

import {
  syncStatusOf,
  type RefreshMode,
  type SseConnectionState,
} from '../lib/refreshPolicy'
import InfoHint from './InfoHint.vue'

const props = withDefaults(
  defineProps<{
    updatedAt: string | null
    mode: RefreshMode
    sseState?: SseConnectionState
    refreshing?: boolean
  }>(),
  {
    sseState: 'disconnected',
    refreshing: false,
  },
)

const emit = defineEmits<{ refresh: [] }>()

const clock = computed<string>(() => {
  if (props.updatedAt === null) return '尚未读取'
  const at = new Date(props.updatedAt)
  if (Number.isNaN(at.getTime())) return '时间未知'
  return at.toLocaleTimeString('zh-CN', { hour12: false })
})

const statusView = computed(() => syncStatusOf(props.mode, props.sseState))
</script>

<template>
  <div class="inline-flex items-center gap-1.5 text-xs text-muted">
    <span
      data-testid="live-status-pill"
      :data-variant="statusView.variant"
      class="inline-flex items-center gap-1.5 rounded-pill px-2 py-0.5 text-[11px] font-medium"
      :class="{
        'border border-ok-border bg-ok-bg text-ok': statusView.variant === 'connected',
        'border border-accent/30 bg-accent/10 text-accent': statusView.variant === 'polling',
        'border border-indexing-border bg-indexing-bg text-indexing':
          statusView.variant === 'reconnecting',
        'px-0 text-muted font-normal tabular-nums': statusView.variant === 'idle',
      }"
    >
      <span
        v-if="statusView.variant === 'connected'"
        class="live-pulse-dot h-1.5 w-1.5 rounded-full bg-ok"
        aria-hidden="true"
      />
      <span
        v-else-if="statusView.variant === 'polling'"
        class="h-1.5 w-1.5 rounded-full bg-accent"
        aria-hidden="true"
      />
      <span
        v-else-if="statusView.variant === 'reconnecting'"
        class="h-1.5 w-1.5 rounded-full border border-indexing bg-transparent"
        aria-hidden="true"
      />
      <template v-if="statusView.variant === 'idle'">更新于 {{ clock }}</template>
      <template v-else>{{ statusView.label }}</template>
    </span>

    <InfoHint label="同步状态说明" :max-width="280">
      <div class="space-y-1">
        <p class="m-0 font-medium tabular-nums">上次同步：{{ clock }}</p>
        <p class="m-0 opacity-85">{{ statusView.hint }}</p>
      </div>
    </InfoHint>

    <el-button
      link
      size="small"
      data-testid="live-status-refresh"
      aria-label="刷新"
      title="手动刷新"
      :loading="refreshing === true"
      @click="emit('refresh')"
    >
      <el-icon v-if="!refreshing"><Refresh /></el-icon>
    </el-button>
  </div>
</template>

<style scoped>
.live-pulse-dot {
  animation: live-status-pulse 2.2s ease-in-out infinite;
}

@keyframes live-status-pulse {
  0%,
  100% {
    opacity: 1;
  }
  50% {
    opacity: 0.4;
  }
}

@media (prefers-reduced-motion: reduce) {
  .live-pulse-dot {
    animation: none;
  }
}
</style>
