<script setup lang="ts">
/**
 * 问题分解双视图组件（#246）：
 * - 顶部展示紧凑动作胶囊（`direct` / `已分解为 N 个子问题`）与生效参数回显；
 * - 提供「按子问题 / 合并去重」分段切换；
 * - 复用 `RetrievedChunkCard.vue` 渲染每条切片。
 */
import { computed, ref, watch } from 'vue'

import RetrievedChunkCard from './RetrievedChunkCard.vue'
import type { DecomposeData, RetrievedChunk } from '../types/retrieval'

const props = defineProps<{
  data: DecomposeData
}>()

type ViewMode = 'grouped' | 'merged'

const viewMode = ref<ViewMode>('grouped')
const expandedKeys = ref<Set<string>>(new Set())

watch(
  () => props.data,
  () => {
    viewMode.value = 'grouped'
    expandedKeys.value = new Set()
  },
)

const actionBadgeText = computed(() =>
  props.data.action === 'direct'
    ? 'direct'
    : `已分解为 ${props.data.sub_results.length} 个子问题`,
)

const paramEchoText = computed(() => {
  const parts: string[] = [`top_k=${props.data.metadata.top_k}`]
  if (props.data.metadata.decompose_max_sub_queries !== undefined) {
    parts.push(`max_sub_queries=${props.data.metadata.decompose_max_sub_queries}`)
  }
  if (props.data.metadata.decompose_per_sub_top_k !== undefined) {
    parts.push(`per_sub_top_k=${props.data.metadata.decompose_per_sub_top_k}`)
  }
  return parts.join(' · ')
})

function toggleFields(key: string): void {
  const next = new Set(expandedKeys.value)
  if (next.has(key)) next.delete(key)
  else next.add(key)
  expandedKeys.value = next
}

function chunkKey(prefix: string, chunk: RetrievedChunk, index: number): string {
  return `${prefix}:${chunk.chunk_id}:${index}`
}
</script>

<template>
  <div class="space-y-4">
    <!-- 动作徽章 + 生效参数 + 双视图分段器 -->
    <div
      class="flex flex-wrap items-center justify-between gap-2.5 rounded-control border border-line/80 bg-surface-muted/70 px-3 py-2"
    >
      <div class="flex flex-wrap items-center gap-2 text-xs">
        <span
          class="rounded-pill border px-2.5 py-0.5 font-medium"
          :class="
            data.action === 'direct'
              ? 'border-ok-border bg-ok-bg font-mono text-ok'
              : 'border-accent/30 bg-accent-soft text-accent'
          "
        >
          {{ actionBadgeText }}
        </span>
        <span class="font-mono text-[11.5px] tabular-nums text-muted">{{ paramEchoText }}</span>
      </div>

      <div
        role="tablist"
        aria-label="分解视图模式"
        class="inline-flex rounded-small border border-line/80 bg-surface-sunken p-0.5 text-xs"
      >
        <button
          type="button"
          role="tab"
          :aria-selected="viewMode === 'grouped'"
          data-testid="view-mode-grouped"
          class="pressable rounded-[6px] px-2.5 py-1 font-medium transition-colors duration-150"
          :class="
            viewMode === 'grouped'
              ? 'bg-surface text-ink shadow-sm'
              : 'text-muted hover:text-ink'
          "
          @click="viewMode = 'grouped'"
        >
          按子问题
        </button>
        <button
          type="button"
          role="tab"
          :aria-selected="viewMode === 'merged'"
          data-testid="view-mode-merged"
          class="pressable rounded-[6px] px-2.5 py-1 font-medium transition-colors duration-150"
          :class="
            viewMode === 'merged'
              ? 'bg-surface text-ink shadow-sm'
              : 'text-muted hover:text-ink'
          "
          @click="viewMode = 'merged'"
        >
          合并去重
          <span class="ml-0.5 tabular-nums text-faint">({{ data.retrieved_chunks.length }})</span>
        </button>
      </div>
    </div>

    <!-- 视图一：按子问题分组（默认） -->
    <div v-if="viewMode === 'grouped'" class="space-y-3.5">
      <section
        v-for="(group, groupIdx) in data.sub_results"
        :key="`${groupIdx}:${group.sub_query}`"
        data-testid="sub-query-group"
        class="overflow-hidden rounded-control border border-line/85 bg-surface"
      >
        <header
          class="flex flex-wrap items-center justify-between gap-2 border-b border-line/70 bg-surface-muted/70 px-4 py-2"
        >
          <div class="flex min-w-0 items-center gap-2">
            <span class="mono-tag shrink-0 text-[11px] font-semibold">
              Q{{ groupIdx + 1 }}
            </span>
            <h3 class="truncate text-[13px] font-semibold text-ink">
              {{ group.sub_query }}
            </h3>
          </div>
          <div class="flex shrink-0 items-center gap-2 text-xs">
            <span
              v-if="group.degraded_reason !== null"
              class="rounded-small border border-indexing-border bg-indexing-bg px-2 py-0.5 font-mono text-[11px] text-indexing"
            >
              降级：{{ group.degraded_reason }}
            </span>
            <span class="tabular-nums text-muted">{{ group.chunks.length }} 条</span>
          </div>
        </header>

        <p v-if="group.chunks.length === 0" class="px-4 py-3 text-xs text-faint">
          该子问题未命中切片。
        </p>

        <ul v-else class="divide-y divide-line/70 px-4">
          <RetrievedChunkCard
            v-for="(chunk, idx) in group.chunks"
            :key="chunkKey(`g${groupIdx}`, chunk, idx)"
            :chunk="chunk"
            :index="idx"
            :expanded="expandedKeys.has(chunkKey(`g${groupIdx}`, chunk, idx))"
            @toggle-fields="toggleFields(chunkKey(`g${groupIdx}`, chunk, idx))"
          />
        </ul>
      </section>
    </div>

    <!-- 视图二：跨子问题去重后的全局合并列表 -->
    <ul
      v-else
      data-testid="merged-chunk-list"
      class="divide-y divide-line/70"
    >
      <RetrievedChunkCard
        v-for="(chunk, idx) in data.retrieved_chunks"
        :key="chunkKey('merged', chunk, idx)"
        :chunk="chunk"
        :index="idx"
        :expanded="expandedKeys.has(chunkKey('merged', chunk, idx))"
        :show-matched-queries="true"
        @toggle-fields="toggleFields(chunkKey('merged', chunk, idx))"
      />
    </ul>
  </div>
</template>
