<script setup lang="ts">
/**
 * 租户用量与单把 Key 用量共用的核心指标看板：
 * 4 张等高 KPI 卡（含骨架屏）+ `xl:grid-cols-2` 并排双图（四本账 + 成功率与 P95）。
 */
import { computed } from 'vue'

import UsageChart from './UsageChart.vue'
import type { UsageSeries } from '../types/usage'
import {
  formatCount,
  formatMs,
  formatRatio,
  formatTokens,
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
    successRate: totals?.successRate ?? null,
    p50: totals?.p50Ms ?? null,
    p95: totals?.p95Ms ?? null,
    unknown: totals?.unknownCode ?? 0,
    failed: totals?.failed ?? 0,
    meters: [totals?.meterR ?? 0, totals?.meterRr ?? 0, totals?.meterLlm ?? 0] as const,
    chunkTokens: totals?.meterChunk ?? 0,
  }
})

const hasBuckets = computed(() => (props.data?.buckets.length ?? 0) > 0)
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
          失败 <span :class="kpis.failed > 0 ? 'font-medium text-fail' : ''">{{ formatCount(kpis.failed) }}</span> 次
        </p>
      </div>

      <div class="card card-body flex flex-col justify-between">
        <p class="metric-label">成功率</p>
        <div v-if="showSkeleton" class="mt-2 h-7 w-20 animate-pulse rounded bg-surface-sunken" />
        <p v-else class="metric-value mt-1.5 text-[26px]">{{ formatRatio(kpis.successRate) }}</p>
        <p class="mt-1.5 text-xs text-muted">
          <template v-if="kpis.unknown > 0">其中 {{ formatCount(kpis.unknown) }} 次未统计</template>
          <template v-else>分母只算结局已知的请求</template>
        </p>
      </div>

      <div class="card card-body flex flex-col justify-between">
        <p class="metric-label">P50 耗时</p>
        <div v-if="showSkeleton" class="mt-2 h-7 w-20 animate-pulse rounded bg-surface-sunken" />
        <p v-else class="metric-value mt-1.5 text-[26px]">{{ formatMs(kpis.p50) }}</p>
        <p class="mt-1.5 text-xs text-muted">中位响应延迟</p>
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
        <div class="flex flex-wrap items-baseline justify-between gap-2">
          <h2 class="section-title">四本账</h2>
          <span class="text-xs text-muted">
            {{ sourceLabel(data?.source ?? 'events') }}
            <template v-if="data?.partialLastBucket"> · 最后一桶未走完</template>
          </span>
        </div>
        <p class="mt-1 text-xs text-muted">
          左轴：检索 / 重排 / 大模型（次数，堆叠）；右轴：切块（token，单条线）—— 两者量纲不同，不合并。
        </p>
        <div v-if="showSkeleton" class="mt-4 h-[240px] animate-pulse rounded-control bg-surface-sunken" />
        <div
          v-else-if="!hasBuckets"
          class="mt-4 flex h-[240px] items-center justify-center rounded-control border border-dashed border-line text-sm text-faint"
        >
          {{ emptyText }}
        </div>
        <UsageChart v-else class="mt-3" :buckets="data?.buckets ?? []" kind="stacked" :height="240" />
      </section>

      <section class="card card-body">
        <div class="flex flex-wrap items-baseline justify-between gap-2">
          <h2 class="section-title">成功率与 P95</h2>
          <span class="text-xs text-muted">无样本桶自动断线</span>
        </div>
        <p class="mt-1 text-xs text-muted">左轴成功率（%），右轴 P95（ms）。</p>
        <div v-if="showSkeleton" class="mt-4 h-[240px] animate-pulse rounded-control bg-surface-sunken" />
        <div
          v-else-if="!hasBuckets"
          class="mt-4 flex h-[240px] items-center justify-center rounded-control border border-dashed border-line text-sm text-faint"
        >
          {{ emptyText }}
        </div>
        <UsageChart v-else class="mt-3" :buckets="data?.buckets ?? []" kind="quality" :height="240" />
      </section>
    </div>
  </div>
</template>
