<script setup lang="ts">
/**
 * 召回切片卡片（供 `RetrievePage.vue` 与 `DecomposeResultView.vue` 共用）。
 *
 * 统一三段结构：主行（位次 + 标题/章节 + 主分与双路分）→ 正文（保留换行）→ 底注与可展开全部字段。
 */
import ResponseFields from './ResponseFields.vue'
import type { RetrievedChunk } from '../types/retrieval'
import { formatPercent, formatRank, formatScore } from '../utils/format'

const props = defineProps<{
  chunk: RetrievedChunk
  /** 0-based 序号，显示为 1-based 位次。 */
  index: number
  /** 是否展开「全部字段」树。 */
  expanded: boolean
  /** 是否显示 `matched_queries` 命中子问题标签（问题分解合并视图使用）。 */
  showMatchedQueries?: boolean
}>()

const emit = defineEmits<{
  toggleFields: []
}>()

function shortId(value: string): string {
  return value.slice(0, 8)
}
</script>

<template>
  <li class="py-4 first:pt-2 last:pb-2">
    <div class="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1.5">
      <div class="flex min-w-0 items-baseline gap-2">
        <span
          class="inline-flex h-5 min-w-[22px] shrink-0 items-center justify-center rounded-pill bg-accent-soft px-1.5 font-mono text-[11.5px] font-semibold tabular-nums text-accent"
        >
          {{ index + 1 }}
        </span>
        <h3 class="truncate text-[13.5px] font-semibold text-ink">
          {{ chunk.title || '（无标题）' }}
        </h3>
        <span v-if="chunk.heading_path !== null" class="truncate text-xs text-muted">
          › {{ chunk.heading_path }}
        </span>
      </div>

      <div class="flex shrink-0 items-baseline gap-3 font-mono tabular-nums">
        <span class="text-[13px] font-semibold text-ink">
          {{ formatScore(chunk.score) }}
        </span>
        <span class="text-xs text-muted">
          语义 {{ formatPercent(chunk.vector_score) }}
        </span>
        <span class="text-xs text-muted">
          关键词 {{ formatScore(chunk.bm25_score) }}
        </span>
      </div>
    </div>

    <div
      v-if="props.showMatchedQueries && chunk.matched_queries && chunk.matched_queries.length > 0"
      class="mt-2 flex flex-wrap items-center gap-1.5 text-xs"
    >
      <span class="text-faint">命中子问题：</span>
      <span
        v-for="mq in chunk.matched_queries"
        :key="mq"
        class="chip text-[11px]"
      >
        {{ mq }}
      </span>
    </div>

    <p class="mt-2.5 whitespace-pre-wrap break-words text-[13px] leading-[1.8] text-ink/90">
      {{ chunk.content }}
    </p>

    <div class="mt-2.5 flex flex-wrap items-center gap-x-3.5 gap-y-1 text-xs text-faint tabular-nums">
      <span v-if="chunk.expansion !== null">扩展：{{ chunk.expansion }}</span>
      <span>语义名次 {{ formatRank(chunk.vector_rank) }}</span>
      <span>关键词名次 {{ formatRank(chunk.bm25_rank) }}</span>
      <span class="font-mono" :title="chunk.chunk_id">切片 {{ shortId(chunk.chunk_id) }}</span>
      <span class="font-mono" :title="chunk.document_id">文档 {{ shortId(chunk.document_id) }}</span>
      <span v-if="chunk.kb_id !== null" class="font-mono" :title="chunk.kb_id">
        库 {{ shortId(chunk.kb_id) }}
      </span>
      <button
        type="button"
        class="pressable text-accent underline underline-offset-2 transition-colors duration-150 hover:text-ink"
        @click="emit('toggleFields')"
      >
        {{ expanded ? '收起字段' : '全部字段' }}
      </button>
    </div>

    <Transition name="panel-reveal">
      <div
        v-if="expanded"
        class="mt-2.5 rounded-control border border-line bg-surface-muted px-3 py-2 text-xs"
      >
        <ResponseFields :value="chunk" />
      </div>
    </Transition>
  </li>
</template>
