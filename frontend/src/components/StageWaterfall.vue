<script setup lang="ts">
/**
 * 六段瀑布图（只读）：把 `GET /console/retrieval-traces/{log_id}/waterfall` 的结论摊开。
 *
 * 1. 没有段时不留空白（明确区分 `sink_disabled` 与 `no_record`）；
 * 2. 不给数据补形状；
 * 3. `created_at` 用 `formatDateTime` 本地化，窄态自动采用「标签在条上方」防截断。
 */
import { computed } from 'vue'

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
      title: '观测未启用：这次没有六段耗时可看',
      hint:
        '当前观测去向是 none（TRACE_SINK=none），本地也没有这条记录。' +
        '把 TRACE_SINK 设成 jsonl 或 langfuse、重跑一次检索，就能看到六段各花了多久。',
    }
  }
  if (props.data.reason === 'no_record') {
    return {
      title: '观测开着，但这条记录没留下六段耗时',
      hint:
        '本地记录与观测服务里都没有这根 trace。常见原因：记录已过保留期被清掉，' +
        '或这次检索的观测写入失败（旁路失败只留 warning，检索本身仍会正常返回）。',
    }
  }
  return {
    title: '这条记录里没有六段耗时',
    hint: '后端没有给出原因；去看看服务端日志里与这根 trace_id 相关的 warning。',
  }
})
</script>

<template>
  <div>
    <div class="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1 text-xs">
      <span class="flex flex-wrap items-baseline gap-2 text-muted">
        <span>
          来源
          <span class="font-mono text-ink">{{ sourceLabel }}</span>
        </span>
        <span class="text-line-strong">·</span>
        <span :title="data.trace_id">
          trace <span class="font-mono text-ink">{{ data.trace_id.slice(0, 8) }}</span>
        </span>
        <span class="text-line-strong">·</span>
        <span class="tabular-nums">{{ createdLabel }}</span>
      </span>
      <span v-if="hasStages" class="tabular-nums text-muted">
        <el-tooltip
          content="向量一路与关键词一路是同时发出的（并行），所以这里取较长的那一支，而不是把两段相加"
          placement="top"
          :show-after="200"
        >
          <span class="cursor-help underline decoration-dotted underline-offset-2">关键路径</span>
        </el-tooltip>
        <span class="ml-1 font-mono font-medium text-ink">{{ elapsedMs }}</span> ms ·
        本次总耗时
        <span class="font-mono font-medium text-ink">{{ data.latency_ms }}</span> ms
      </span>
    </div>

    <!-- 窄容器友好：段名与耗时居上，进度条满宽居下，400px 侧栏与 580px 抽屉均零截断 -->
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

    <p v-if="hasStages && !data.enabled" class="mt-2 text-xs text-muted">
      当前观测去向是 none：以上六段来自本地记录，新的检索不会再记下新的六段耗时。
    </p>
  </div>
</template>
