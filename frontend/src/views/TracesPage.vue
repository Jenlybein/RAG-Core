<script setup lang="ts">
/**
 * 检索记录页：本租户最近若干次检索的列表 + 右侧抽屉六段耗时瀑布。
 *
 * 瀑布请求走 TanStack Query（`enabled: openLogId !== null` + 透传 `AbortSignal`），
 * 避免快速切换行产生 `canceled + 200` 竞态；抽屉内无条件渲染 `StageWaterfall` 以保留
 * `sink_disabled` / `no_record` 排障引导。
 */
import { useQuery } from '@tanstack/vue-query'
import { computed, ref } from 'vue'

import PageHeader from '../components/PageHeader.vue'
import StageWaterfall from '../components/StageWaterfall.vue'
import { fetchWaterfall } from '../services/consoleTraces'
import {
  fetchRecentTraces,
  fetchRuntimeInfo,
  recentTracesQueryKey,
  runtimeInfoQueryKey,
  type RecentTrace,
} from '../services/traceService'
import { formatDateTime } from '../utils/datetime'
import { errorText } from '../utils/errorText'

type QuickFilter = 'all' | 'abnormal' | 'rated'

const limit = ref(20)
const quickFilter = ref<QuickFilter>('all')

const tracesQuery = useQuery({
  queryKey: computed(() => recentTracesQueryKey(limit.value)),
  queryFn: () => fetchRecentTraces(limit.value),
})

const runtimeQuery = useQuery({
  queryKey: computed(() => runtimeInfoQueryKey()),
  queryFn: fetchRuntimeInfo,
})

const rows = computed(() => tracesQuery.data.value?.items ?? [])
const loading = computed(() => tracesQuery.isPending.value)
const loadError = computed(() =>
  tracesQuery.isError.value ? errorText(tracesQuery.error.value) : '',
)

const langfuseHost = computed(() => runtimeQuery.data.value?.langfuse_host ?? null)

function isAbnormal(row: RecentTrace): boolean {
  return Boolean(row.degraded_reason || row.empty_reason)
}

const abnormalCount = computed(() => rows.value.filter(isAbnormal).length)
const ratedCount = computed(() => rows.value.filter((row) => row.score !== null).length)
const avgLatencyMs = computed<number | null>(() => {
  const valid = rows.value
    .map((row) => row.latency_ms)
    .filter((ms): ms is number => typeof ms === 'number' && Number.isFinite(ms))
  if (valid.length === 0) return null
  return Math.round(valid.reduce((sum, ms) => sum + ms, 0) / valid.length)
})

const filteredRows = computed(() => {
  if (quickFilter.value === 'abnormal') return rows.value.filter(isAbnormal)
  if (quickFilter.value === 'rated') return rows.value.filter((row) => row.score !== null)
  return rows.value
})

// —— 单条瀑布（声明式 useQuery，自带请求取消与缓存） ——
const openLogId = ref<string | null>(null)
const drawerOpen = computed({
  get: () => openLogId.value !== null,
  set: (value: boolean) => {
    if (!value) openLogId.value = null
  },
})

const waterfallQuery = useQuery({
  queryKey: computed(() => ['console', 'waterfall', openLogId.value]),
  queryFn: ({ signal }) => fetchWaterfall(openLogId.value!, signal),
  enabled: computed(() => openLogId.value !== null),
  retry: false,
})

const waterfall = computed(() => waterfallQuery.data.value ?? null)
const waterfallLoading = computed(() => waterfallQuery.isFetching.value)
const waterfallError = computed(() =>
  waterfallQuery.isError.value ? errorText(waterfallQuery.error.value) : null,
)

function openRowWaterfall(row: RecentTrace): void {
  openLogId.value = row.log_id
}

function traceUrl(traceId: string): string | null {
  const host = langfuseHost.value
  if (host === null || host === '') return null
  return `${host}/traces/${traceId}`
}

function shortId(value: string): string {
  return value.length > 10 ? `${value.slice(0, 8)}…` : value
}

function outcomeOf(row: RecentTrace): string {
  if (row.degraded_reason) return `降级：${row.degraded_reason}`
  if (row.empty_reason) return `空结果：${row.empty_reason}`
  return '正常'
}

function scoreLabel(row: RecentTrace): string {
  return row.score === null ? '—' : `${row.score} 分`
}

function asTrace(row: unknown): RecentTrace {
  return row as RecentTrace
}

const FILTER_OPTIONS: readonly { key: QuickFilter; label: string }[] = [
  { key: 'all', label: '全部' },
  { key: 'abnormal', label: '仅异常' },
  { key: 'rated', label: '已评分' },
]
</script>

<template>
  <section class="space-y-5">
    <PageHeader title="检索记录" subtitle="查看最近检索链路耗时、异常结局与人工评分；点击行查看六段耗时瀑布">
      <template #actions>
        <el-select v-model="limit" size="small" class="w-24">
          <el-option :value="10" label="10 条" />
          <el-option :value="20" label="20 条" />
          <el-option :value="50" label="50 条" />
          <el-option :value="100" label="100 条" />
        </el-select>
        <el-button
          size="small"
          :loading="tracesQuery.isFetching.value"
          @click="tracesQuery.refetch()"
        >
          刷新
        </el-button>
      </template>
    </PageHeader>

    <div v-if="loadError !== ''" role="alert" class="callout callout--fail text-xs">
      {{ loadError }}
    </div>

    <el-card shadow="never">
      <template #header>
        <div class="flex flex-wrap items-center justify-between gap-3">
          <!-- 窗口统计芯片 -->
          <div class="flex flex-wrap items-center gap-2 text-xs tabular-nums">
            <span class="chip">窗口 {{ rows.length }} 条</span>
            <span
              class="chip"
              :class="abnormalCount > 0 ? '!border-indexing-border !bg-indexing-bg !text-indexing' : ''"
            >
              异常 {{ abnormalCount }}
            </span>
            <span class="chip">已评分 {{ ratedCount }}</span>
            <span v-if="avgLatencyMs !== null" class="chip">均值 {{ avgLatencyMs }} ms</span>
          </div>

          <!-- 快筛胶囊 -->
          <div
            role="group"
            aria-label="记录筛选"
            class="inline-flex items-center gap-0.5 rounded-small border border-line bg-surface-sunken p-0.5 text-xs"
          >
            <button
              v-for="opt in FILTER_OPTIONS"
              :key="opt.key"
              type="button"
              class="pressable rounded-[6px] px-2.5 py-1 font-medium transition-colors duration-150"
              :class="
                quickFilter === opt.key
                  ? 'bg-surface text-ink shadow-sm'
                  : 'text-muted hover:text-ink'
              "
              @click="quickFilter = opt.key"
            >
              {{ opt.label }}
            </button>
          </div>
        </div>
      </template>

      <el-table
        v-loading="loading"
        :data="filteredRows"
        size="small"
        row-class-name="cursor-pointer"
        empty-text="当前筛选下没有检索记录。"
        @row-click="(row: unknown) => openRowWaterfall(asTrace(row))"
      >
        <el-table-column label="时间" min-width="150">
          <template #default="{ row }">
            <span class="text-xs tabular-nums text-muted">{{ formatDateTime(row.created_at) }}</span>
          </template>
        </el-table-column>

        <el-table-column label="trace_id" min-width="120">
          <template #default="{ row }">
            <span class="font-mono text-xs text-muted" :title="row.trace_id">
              {{ shortId(row.trace_id) }}
            </span>
          </template>
        </el-table-column>

        <el-table-column label="耗时" width="96" align="right" class-name="num-end">
          <template #default="{ row }">
            <span class="font-mono text-xs tabular-nums text-ink">
              {{ row.latency_ms === null ? '—' : `${row.latency_ms} ms` }}
            </span>
          </template>
        </el-table-column>

        <el-table-column label="库数" width="76" align="right" class-name="num-end">
          <template #default="{ row }">
            <span class="text-xs tabular-nums text-ink">{{ row.kb_count }}</span>
          </template>
        </el-table-column>

        <el-table-column label="结局" min-width="170">
          <template #default="{ row }">
            <span
              class="inline-flex items-center rounded-pill border px-2 py-0.5 text-[11.5px] font-medium"
              :class="
                isAbnormal(asTrace(row))
                  ? 'border-indexing-border bg-indexing-bg text-indexing'
                  : 'border-ok-border bg-ok-bg text-ok'
              "
            >
              {{ outcomeOf(asTrace(row)) }}
            </span>
          </template>
        </el-table-column>

        <el-table-column label="评分" width="84" align="right" class-name="num-end">
          <template #default="{ row }">
            <span
              class="text-xs tabular-nums"
              :class="row.score === null ? 'text-faint' : 'font-medium text-ink'"
            >
              {{ scoreLabel(asTrace(row)) }}
            </span>
          </template>
        </el-table-column>

        <el-table-column label="操作" width="160" align="right">
          <template #default="{ row }">
            <div class="inline-flex items-center justify-end gap-2">
              <el-button
                link
                type="primary"
                size="small"
                @click.stop="openRowWaterfall(asTrace(row))"
              >
                耗时瀑布
              </el-button>
              <a
                v-if="traceUrl(row.trace_id) !== null"
                :href="traceUrl(row.trace_id)!"
                target="_blank"
                rel="noopener noreferrer"
                class="pressable text-xs font-medium text-accent transition-colors duration-150 hover:underline"
                @click.stop
              >
                Langfuse ↗
              </a>
            </div>
          </template>
        </el-table-column>
      </el-table>
    </el-card>

    <!-- 六段耗时抽屉：无条件渲染 StageWaterfall，保留 sink_disabled / no_record 排障引导 -->
    <el-drawer
      v-model="drawerOpen"
      append-to-body
      title="六段耗时"
      size="min(580px, 94vw)"
    >
      <div class="space-y-3">
        <p v-if="openLogId !== null" class="text-xs text-muted">
          log_id <code class="mono-tag ml-1">{{ openLogId }}</code>
        </p>
        <div v-if="waterfallError !== null" role="alert" class="callout callout--fail text-xs">
          {{ waterfallError }}
        </div>
        <div v-else-if="waterfallLoading" class="py-8 text-center text-xs text-muted">
          正在读取六段耗时…
        </div>
        <StageWaterfall v-else-if="waterfall !== null" :data="waterfall" />
      </div>
    </el-drawer>
  </section>
</template>
