<script setup lang="ts">
/**
 * 问题分解双视图组件（#246）：
 * - 顶部展示动作徽章（`direct` 单问题直查 vs `已分解为 N 个子问题`）与生效参数回显；
 * - 提供「按子问题分组（默认）」与「合并去重列表」双视图切换；
 * - 分组视图保持组内分数严格可比，并单独标出单条子查询的 `degraded_reason`；
 * - 合并视图展示跨子查询去重后的全局列表与 `matched_queries` 来源标签。
 */
import { computed, ref, watch } from 'vue'

import ResponseFields from './ResponseFields.vue'
import type { DecomposeData, RetrievedChunk } from '../types/retrieval'
import { formatPercent, formatRank, formatScore } from '../utils/format'

const props = defineProps<{
  data: DecomposeData
}>()

type ViewMode = 'grouped' | 'merged'

const viewMode = ref<ViewMode>('grouped')
const expandedKeys = ref<Set<string>>(new Set())

// 每次拿到新响应时重置默认视图与展开状态。
watch(
  () => props.data,
  () => {
    viewMode.value = 'grouped'
    expandedKeys.value = new Set()
  },
)

const actionBadgeText = computed(() =>
  props.data.action === 'direct'
    ? '单问题直查（direct）'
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

function shortId(value: string): string {
  return value.slice(0, 8)
}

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
    <!-- 动作徽章 + 生效参数回显 + 双视图切换 -->
    <div
      class="flex flex-wrap items-center justify-between gap-3 rounded border border-line bg-slate-50 px-3.5 py-2.5"
    >
      <div class="flex flex-wrap items-center gap-2 text-xs">
        <span
          class="rounded-full px-2.5 py-0.5 font-medium"
          :class="
            data.action === 'direct'
              ? 'bg-emerald-50 text-emerald-700 ring-1 ring-emerald-200'
              : 'bg-brand/10 text-brand ring-1 ring-brand/20'
          "
        >
          {{ actionBadgeText }}
        </span>
        <span class="font-mono text-slate-500">{{ paramEchoText }}</span>
      </div>

      <div class="inline-flex rounded border border-line bg-white p-0.5 text-xs">
        <button
          type="button"
          data-testid="view-mode-grouped"
          class="rounded px-2.5 py-1 transition"
          :class="
            viewMode === 'grouped'
              ? 'bg-brand text-white'
              : 'text-slate-600 hover:text-ink'
          "
          @click="viewMode = 'grouped'"
        >
          按子问题分组
        </button>
        <button
          type="button"
          data-testid="view-mode-merged"
          class="rounded px-2.5 py-1 transition"
          :class="
            viewMode === 'merged'
              ? 'bg-brand text-white'
              : 'text-slate-600 hover:text-ink'
          "
          @click="viewMode = 'merged'"
        >
          合并去重列表（{{ data.retrieved_chunks.length }}）
        </button>
      </div>
    </div>

    <!-- 视图一：按子问题分组（默认，组内分数严格可比） -->
    <div v-if="viewMode === 'grouped'" class="space-y-4">
      <section
        v-for="(group, groupIdx) in data.sub_results"
        :key="`${groupIdx}:${group.sub_query}`"
        data-testid="sub-query-group"
        class="rounded border border-line bg-white"
      >
        <header
          class="flex flex-wrap items-center justify-between gap-2 border-b border-line bg-slate-50/70 px-4 py-2.5"
        >
          <div class="flex min-w-0 items-center gap-2">
            <span
              class="shrink-0 rounded bg-slate-200 px-1.5 py-0.5 font-mono text-[11px] font-medium text-slate-700"
            >
              Q{{ groupIdx + 1 }}
            </span>
            <h3 class="truncate text-[13px] font-semibold text-ink">
              {{ group.sub_query }}
            </h3>
          </div>
          <div class="flex shrink-0 items-center gap-2 text-xs">
            <span
              v-if="group.degraded_reason !== null"
              class="rounded border border-amber-200 bg-amber-50 px-2 py-0.5 font-mono text-[11px] text-amber-800"
            >
              降级：{{ group.degraded_reason }}
            </span>
            <span class="text-slate-500">{{ group.chunks.length }} 条</span>
          </div>
        </header>

        <p v-if="group.chunks.length === 0" class="px-4 py-3 text-xs text-slate-400">
          该子问题未命中切片。
        </p>

        <ul v-else class="divide-y divide-line px-4">
          <li
            v-for="(chunk, idx) in group.chunks"
            :key="chunkKey(`g${groupIdx}`, chunk, idx)"
            class="py-4"
          >
            <div class="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1">
              <div class="flex min-w-0 items-baseline gap-2.5">
                <span
                  class="shrink-0 rounded-full bg-accent-soft px-2 py-0.5 font-mono text-xs font-medium text-ink"
                >
                  {{ idx + 1 }}
                </span>
                <h4 class="truncate text-[13px] font-semibold text-ink">
                  {{ chunk.title || '（无标题）' }}
                </h4>
                <span v-if="chunk.heading_path !== null" class="truncate text-xs text-muted">
                  › {{ chunk.heading_path }}
                </span>
              </div>

              <div class="flex shrink-0 items-baseline gap-3">
                <span class="font-mono text-[13px] font-medium text-ink">
                  {{ formatScore(chunk.score) }}
                </span>
                <span class="font-mono text-xs text-muted">
                  语义 {{ formatPercent(chunk.vector_score) }}
                </span>
                <span class="font-mono text-xs text-muted">
                  关键词 {{ formatScore(chunk.bm25_score) }}
                </span>
              </div>
            </div>

            <p class="mt-2 whitespace-pre-wrap break-words text-[13px] leading-[1.8] text-slate-700">
              {{ chunk.content }}
            </p>

            <div class="mt-2 flex flex-wrap gap-x-4 gap-y-1 text-xs text-slate-400">
              <span v-if="chunk.expansion !== null">扩展：{{ chunk.expansion }}</span>
              <span>语义名次 {{ formatRank(chunk.vector_rank) }}</span>
              <span>关键词名次 {{ formatRank(chunk.bm25_rank) }}</span>
              <span :title="chunk.chunk_id">切片 {{ shortId(chunk.chunk_id) }}</span>
              <span :title="chunk.document_id">文档 {{ shortId(chunk.document_id) }}</span>
              <span v-if="chunk.kb_id !== null" :title="chunk.kb_id">库 {{ shortId(chunk.kb_id) }}</span>
              <button
                type="button"
                class="text-brand underline underline-offset-2 transition hover:text-ink"
                @click="toggleFields(chunkKey(`g${groupIdx}`, chunk, idx))"
              >
                {{ expandedKeys.has(chunkKey(`g${groupIdx}`, chunk, idx)) ? '收起字段' : '全部字段' }}
              </button>
            </div>

            <div
              v-if="expandedKeys.has(chunkKey(`g${groupIdx}`, chunk, idx))"
              class="mt-2 rounded-control bg-surface-muted px-3 py-2 text-xs"
            >
              <ResponseFields :value="chunk" />
            </div>
          </li>
        </ul>
      </section>
    </div>

    <!-- 视图二：跨子问题轮转去重后的全局合并列表 -->
    <ul
      v-else
      data-testid="merged-chunk-list"
      class="divide-y divide-line"
    >
      <li
        v-for="(chunk, idx) in data.retrieved_chunks"
        :key="chunkKey('merged', chunk, idx)"
        class="py-5"
      >
        <div class="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1">
          <div class="flex min-w-0 items-baseline gap-2.5">
            <span
              class="shrink-0 rounded-full bg-accent-soft px-2 py-0.5 font-mono text-xs font-medium text-ink"
            >
              {{ idx + 1 }}
            </span>
            <h3 class="truncate text-[13px] font-semibold text-ink">
              {{ chunk.title || '（无标题）' }}
            </h3>
            <span v-if="chunk.heading_path !== null" class="truncate text-xs text-muted">
              › {{ chunk.heading_path }}
            </span>
          </div>

          <div class="flex shrink-0 items-baseline gap-3">
            <span class="font-mono text-[13px] font-medium text-ink">
              {{ formatScore(chunk.score) }}
            </span>
            <span class="font-mono text-xs text-muted">
              语义 {{ formatPercent(chunk.vector_score) }}
            </span>
            <span class="font-mono text-xs text-muted">
              关键词 {{ formatScore(chunk.bm25_score) }}
            </span>
          </div>
        </div>

        <div
          v-if="chunk.matched_queries && chunk.matched_queries.length > 0"
          class="mt-2 flex flex-wrap items-center gap-1.5 text-xs"
        >
          <span class="text-slate-400">命中子问题：</span>
          <span
            v-for="mq in chunk.matched_queries"
            :key="mq"
            class="rounded bg-slate-100 px-2 py-0.5 text-[11px] text-slate-600"
          >
            {{ mq }}
          </span>
        </div>

        <p class="mt-2.5 whitespace-pre-wrap break-words text-[13px] leading-[1.8] text-slate-700">
          {{ chunk.content }}
        </p>

        <div class="mt-2.5 flex flex-wrap gap-x-4 gap-y-1 text-xs text-slate-400">
          <span v-if="chunk.expansion !== null">扩展：{{ chunk.expansion }}</span>
          <span>语义名次 {{ formatRank(chunk.vector_rank) }}</span>
          <span>关键词名次 {{ formatRank(chunk.bm25_rank) }}</span>
          <span :title="chunk.chunk_id">切片 {{ shortId(chunk.chunk_id) }}</span>
          <span :title="chunk.document_id">文档 {{ shortId(chunk.document_id) }}</span>
          <span v-if="chunk.kb_id !== null" :title="chunk.kb_id">库 {{ shortId(chunk.kb_id) }}</span>
          <button
            type="button"
            class="text-brand underline underline-offset-2 transition hover:text-ink"
            @click="toggleFields(chunkKey('merged', chunk, idx))"
          >
            {{ expandedKeys.has(chunkKey('merged', chunk, idx)) ? '收起字段' : '全部字段' }}
          </button>
        </div>

        <div
          v-if="expandedKeys.has(chunkKey('merged', chunk, idx))"
          class="mt-2 rounded-control bg-surface-muted px-3 py-2 text-xs"
        >
          <ResponseFields :value="chunk" />
        </div>
      </li>
    </ul>
  </div>
</template>
