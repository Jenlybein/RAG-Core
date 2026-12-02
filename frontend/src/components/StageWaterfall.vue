<script setup lang="ts">
/**
 * 六段瀑布图（只读）：把 `GET /console/retrieval-traces/{log_id}/waterfall` 的结论摊开。
 *
 * 1. 没有段时不留空白（明确区分 `sink_disabled` 与 `no_record`）；
 * 2. 不给数据补形状；
 * 3. `created_at` 用 `formatDateTime` 本地化，窄态自动采用「标签在条上方」防截断；
 * 4. 关键路径与本地记录口径收进 `InfoHint`。
 */
import { computed } from 'vue'

import InfoHint from './InfoHint.vue'
import type { RetrievalWaterfall } from '../types/traceWaterfall'
import { formatDateTime } from '../utils/datetime'
import { describeSource, elapsedOf, toWaterfallRows } from '../utils/waterfall'

const props = defineProps<{
  data: RetrievalWaterfall
}>()

const rows = computed(() => toWaterfallRows(props.data.stages))
const elapsedMs = computed(() => elapsedOf(props.data.stages).toFixed(1))
const sourceLabel = computed(() => describeSource(props.data.source))
const hasStages = computed(() => props.data.stages.length > 0)
const createdLabel = computed(() =>
  props.data.created_at === null ? '—' : formatDateTime(props.data.created_at),
)

const emptyCopy = computed(() => {
  if (props.data.reason === 'sink_disabled') {
    return {
      title: '观测未启用（TRACE_SINK=none）',
      hint: '开启 TRACE_SINK=jsonl 或 langfuse 后重跑即可查看六段耗时。',
    }
  }
  if (props.data.reason === 'no_record') {
    return {
      title: '未找到该次六段耗时记录',
      hint: '记录可能已过保留期，或旁路观测写入失败（检索本身正常返回）。',
    }
  }
  return {
    title: '暂无六段耗时数据',
    hint: '可按 trace_id 排查服务端日志中的观测 warning。',
  }
})
</script>

<template>
  <div>
    <div class="flex flex-wrap items-center justify-between gap-x-3 gap-y-1 text-xs">
      <span class="flex flex-wrap items-center gap-1.5 text-muted">
        <span class="font-mono text-ink">{{ sourceLabel }}</span>
        <span class="text-line-strong">·</span>
        <span class="font-mono text-ink" :title="data.trace_id">{{ data.trace_id.slice(0, 8) }}</span>
        <span class="text-line-strong">·</span>
        <span class="tabular-nums">{{ createdLabel }}</span>
      </span>

      <span v-if="hasStages" class="inline-flex items-center gap-1 tabular-nums text-muted">
        <span>关键路径</span>
        <InfoHint
          text="向量召回与关键词召回并行执行，关键路径取较长的一支，因此总耗时可能小于各段之和。"
          label="关键路径说明"
        />
        <span class="font-mono font-medium text-ink">{{ elapsedMs }}</span> ms · 总计
        <span class="font-mono font-medium text-ink">{{ data.latency_ms }}</span> ms
      </span>
    </div>

    <ul v-if="hasStages" class="mt-3 space-y-2.5">
      <li v-for="row in rows" :key="row.name" class="space-y-1">
        <div class="flex items-baseline justify-between gap-2 text-xs">
          <span class="min-w-0 truncate font-mono text-ink" :title="row.label">
            {{ row.name }}
            <span class="ml-1 font-sans text-[11px] text-faint">{{ row.label }}</span>
          </span>
          <span class="shrink-0 font-mono font-medium tabular-nums text-ink">
            {{ row.ms }} ms
          </span>
        </div>
        <div class="h-2 w-full overflow-hidden rounded-full bg-surface-sunken">
          <span
            class="block h-2 min-w-[2px] rounded-full bg-accent"
            :style="{ width: row.width }"
          ></span>
        </div>
      </li>
    </ul>

    <div
      v-else
      class="mt-3 rounded-control border border-line bg-surface-muted px-3.5 py-3"
    >
      <p class="text-[12.5px] font-semibold text-ink">{{ emptyCopy.title }}</p>
      <p class="mt-1 text-xs leading-relaxed text-muted">{{ emptyCopy.hint }}</p>
      <p class="mt-1.5 font-mono text-xs text-faint">
        enabled = {{ data.enabled }} · reason = {{ data.reason ?? '—' }}
      </p>
    </div>

    <p
      v-if="data.note !== null && data.note !== ''"
      class="callout callout--warn mt-2.5 text-xs"
    >
      {{ data.note }}
    </p>

    <div v-if="hasStages && !data.enabled" class="mt-2.5 inline-flex items-center gap-1.5 text-xs text-muted">
      <span>本地历史记录</span>
      <InfoHint
        text="当前观测去向为 none：以上六段来自历史本地记录，新的检索不会继续写入六段耗时。"
        label="观测关闭说明"
      />
    </div>
  </div>
</template>
