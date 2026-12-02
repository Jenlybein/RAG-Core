<script setup lang="ts">
/**
 * 租户用量与单把 Key 用量共用的核心指标看板：
 * 4 张等高 KPI 卡（含骨架屏）+ `xl:grid-cols-2` 并排双图（四本账 + 成功率与 P95）。
 */
import { computed } from 'vue'

import InfoHint from './InfoHint.vue'
import UsageChart from './UsageChart.vue'
import type { UsageSeries } from '../types/usage'
import {
  formatCount,
  formatMs,
  formatRatio,
  formatTokens,
  hasUsageActivity,
  p95Label,
  sourceLabel,
} from '../utils/usageFormat'

const props = withDefaults(
  defineProps<{
    data: UsageSeries | null
    loading?: boolean
    emptyText?: string
  }>(),
  {
    loading: false,
    emptyText: '这个窗口内还没有调用记录。',
  },
)

const showSkeleton = computed(() => props.loading && props.data === null)

const kpis = computed(() => {
  const totals = props.data?.totals
  return {
    requests: totals?.requests ?? null,
    ok: totals?.ok ?? 0,
    successRate: totals?.successRate ?? null,
    p50: totals?.p50Ms ?? null,
    p95: totals?.p95Ms ?? null,
    unknown: totals?.unknownCode ?? 0,
    failed: totals?.failed ?? 0,
    meters: [totals?.meterR ?? 0, totals?.meterRr ?? 0, totals?.meterLlm ?? 0] as const,
    chunkTokens: totals?.meterChunk ?? 0,
  }
})

const hasStackedActivity = computed(() => hasUsageActivity(props.data))
const hasQualityActivity = computed(() => (props.data?.totals.requests ?? 0) > 0)

const stackedHint = computed(() => {
  const tail = props.data?.partialLastBucket ? '当前最后一桶仍在统计中。' : ''
  return `左轴为检索、重排、大模型调用次数（堆叠）；右轴为切块消耗（token，无消耗时自动隐藏）。${tail}`
})
</script>

<template>
  <div class="space-y-5">
    <!-- 4 张等高 KPI 卡 -->
    <div class="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
      <div class="card card-body flex flex-col justify-between">
        <p class="metric-label">调用次数</p>
        <div v-if="showSkeleton" class="mt-2 h-7 w-24 animate-pulse rounded bg-surface-sunken" />
        <p v-else class="metric-value mt-1.5 text-[26px]">{{ formatCount(kpis.requests) }}</p>
        <p class="mt-1.5 text-xs tabular-nums text-muted">
          成功 {{ formatCount(kpis.ok) }} · 失败
          <span :class="kpis.failed > 0 ? 'font-medium text-fail' : ''">{{ formatCount(kpis.failed) }}</span>
        </p>
      </div>

      <div class="card card-body flex flex-col justify-between">
        <div class="flex items-center gap-1.5">
          <p class="metric-label">成功率</p>
          <InfoHint
            label="成功率统计口径"
            text="仅以结局已知的请求作为分母；历史无业务码记录不计入成功或失败。"
          />
        </div>
        <div v-if="showSkeleton" class="mt-2 h-7 w-20 animate-pulse rounded bg-surface-sunken" />
        <p v-else class="metric-value mt-1.5 text-[26px]">{{ formatRatio(kpis.successRate) }}</p>
        <p v-if="kpis.unknown > 0" class="mt-1.5 text-xs tabular-nums text-muted">
          其中 {{ formatCount(kpis.unknown) }} 次未统计
        </p>
      </div>

      <div class="card card-body flex flex-col justify-between">
        <p class="metric-label">P50 耗时</p>
        <div v-if="showSkeleton" class="mt-2 h-7 w-20 animate-pulse rounded bg-surface-sunken" />
        <p v-else class="metric-value mt-1.5 text-[26px]">{{ formatMs(kpis.p50) }}</p>
      </div>

      <div class="card card-body flex flex-col justify-between">
        <p class="metric-label">{{ p95Label(data?.p95Source ?? 'exact') }}</p>
        <div v-if="showSkeleton" class="mt-2 h-7 w-20 animate-pulse rounded bg-surface-sunken" />
        <p v-else class="metric-value mt-1.5 text-[26px]">{{ formatMs(kpis.p95) }}</p>
        <p class="mt-1.5 text-xs tabular-nums text-muted">
          三本账 {{ kpis.meters[0] }} / {{ kpis.meters[1] }} / {{ kpis.meters[2] }} · 切块
          {{ formatTokens(kpis.chunkTokens) }} token
        </p>
      </div>
    </div>

    <!-- 并排双图 -->
    <div class="grid gap-4 xl:grid-cols-2">
      <section class="card card-body">
        <div class="flex flex-wrap items-center justify-between gap-2">
          <div class="flex items-center gap-1.5">
            <h2 class="section-title">四本账</h2>
            <InfoHint label="四本账图表说明" :text="stackedHint" />
          </div>
          <span class="text-xs text-muted">{{ sourceLabel(data?.source ?? 'events') }}</span>
        </div>
        <div v-if="showSkeleton" class="mt-4 h-[240px] animate-pulse rounded-control bg-surface-sunken" />
        <div
          v-else-if="!hasStackedActivity"
          class="mt-4 flex h-[240px] items-center justify-center rounded-control border border-dashed border-line text-sm text-faint"
        >
          {{ emptyText }}
        </div>
        <UsageChart
          v-else
          class="mt-3"
          :buckets="data?.buckets ?? []"
          :bucket-width="data?.bucket"
          kind="stacked"
          :height="240"
        />
      </section>

      <section class="card card-body">
        <div class="flex flex-wrap items-center justify-between gap-2">
          <div class="flex items-center gap-1.5">
            <h2 class="section-title">成功率与 P95</h2>
            <InfoHint
              label="成功率与 P95 图表说明"
              text="左轴为成功率（%），右轴为 P95 耗时（虚线）；无流量时段自动断线。"
            />
          </div>
        </div>
        <div v-if="showSkeleton" class="mt-4 h-[240px] animate-pulse rounded-control bg-surface-sunken" />
        <div
          v-else-if="!hasQualityActivity"
          class="mt-4 flex h-[240px] items-center justify-center rounded-control border border-dashed border-line text-sm text-faint"
        >
          {{ emptyText }}
        </div>
        <UsageChart
          v-else
          class="mt-3"
          :buckets="data?.buckets ?? []"
          :bucket-width="data?.bucket"
          kind="quality"
          :height="240"
        />
      </section>
    </div>
  </div>
</template>
