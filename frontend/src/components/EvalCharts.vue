<script setup lang="ts">
/**
 * 渐进式阶梯评测可视化看板（ECharts + Apple Design 层次）：
 * - 顶部 4 个关键 KPI 卡片（tabular-nums、清晰对比度）
 * - 左图：Stage 质量演进曲线（hit@1 / hit@5 / MRR / R@K）
 * - 右图：代价权衡双轴图（平均交付 Token 柱状 + P95 延迟折线）
 */
import * as echarts from 'echarts'
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'

export interface StageDetailItem {
  stage: string
  stage_name?: string
  split_strategy?: string
  summary?: {
    k?: number
    ranking?: Record<string, number | null | undefined>
    set_gate?: Record<string, string | number | null | undefined>
    delivered_volume?: Record<string, number | null | undefined>
  }
  operational?: {
    p50_ms?: number | null
    p95_ms?: number | null
    degraded_rate?: number | null
  }
}

const props = defineProps<{
  stages: StageDetailItem[]
  partial?: boolean
  plannedCount?: number
}>()

const qualityChartRef = ref<HTMLElement | null>(null)
const costChartRef = ref<HTMLElement | null>(null)
let qualityChart: echarts.ECharts | null = null
let costChart: echarts.ECharts | null = null
let resizeObserver: ResizeObserver | null = null

const kValue = computed(() => props.stages[0]?.summary?.k ?? 5)

const bestMetrics = computed(() => {
  let bestHit1: { val: number; stage: string } | null = null
  let bestHitK: { val: number; stage: string } | null = null
  let bestMrr: { val: number; stage: string } | null = null
  let minTokens: { val: number; stage: string } | null = null

  for (const item of props.stages) {
    const r = item.summary?.ranking ?? {}
    const v = item.summary?.delivered_volume ?? {}
    const h1 = r.hit_at_1
    const hk = r[`hit_at_${kValue.value}`] ?? r.hit_at_k
    const mrr = r.mrr
    const tok = v.avg_delivered_tokens

    if (typeof h1 === 'number' && (!bestHit1 || h1 > bestHit1.val)) {
      bestHit1 = { val: h1, stage: item.stage }
    }
    if (typeof hk === 'number' && (!bestHitK || hk > bestHitK.val)) {
      bestHitK = { val: hk, stage: item.stage }
    }
    if (typeof mrr === 'number' && (!bestMrr || mrr > bestMrr.val)) {
      bestMrr = { val: mrr, stage: item.stage }
    }
    if (typeof tok === 'number' && (!minTokens || tok < minTokens.val)) {
      minTokens = { val: tok, stage: item.stage }
    }
  }
  return { bestHit1, bestHitK, bestMrr, minTokens }
})

function pct(val: number | undefined): string {
  if (val === undefined || Number.isNaN(val)) return '—'
  return `${(val * 100).toFixed(1)}%`
}

function reducedMotion(): boolean {
  return typeof window !== 'undefined' && window.matchMedia('(prefers-reduced-motion: reduce)').matches
}

function renderCharts(): void {
  if (!props.stages.length) return
  const animate = !reducedMotion()
  const labels = props.stages.map((s) => s.stage)
  const hit1Data = props.stages.map((s) => Number(((s.summary?.ranking?.hit_at_1 ?? 0) * 100).toFixed(2)))
  const hitKData = props.stages.map((s) => {
    const r = s.summary?.ranking ?? {}
    const val = r[`hit_at_${kValue.value}`] ?? r.hit_at_k ?? 0
    return Number((val * 100).toFixed(2))
  })
  const mrrData = props.stages.map((s) => Number(((s.summary?.ranking?.mrr ?? 0) * 100).toFixed(2)))
  const recallData = props.stages.map((s) => {
    const r = s.summary?.ranking ?? {}
    const val = r[`recall_at_${kValue.value}`] ?? r.recall_at_k ?? 0
    return Number((val * 100).toFixed(2))
  })
  const tokenData = props.stages.map((s) =>
    Math.round(s.summary?.delivered_volume?.avg_delivered_tokens ?? 0),
  )
  const p95Data = props.stages.map((s) =>
    Number((s.operational?.p95_ms ?? 0).toFixed(1)),
  )

  if (qualityChartRef.value) {
    if (!qualityChart) {
      qualityChart = echarts.init(qualityChartRef.value)
    }
    qualityChart.setOption(
      {
        animation: animate,
        animationDuration: 380,
        tooltip: {
          trigger: 'axis',
          valueFormatter: (val: unknown) => `${val}%`,
        },
        legend: {
          top: 0,
          textStyle: { fontSize: 11, color: '#6b7280' },
        },
        grid: { left: 42, right: 16, top: 36, bottom: 26 },
        xAxis: {
          type: 'category',
          data: labels,
          axisLine: { lineStyle: { color: '#e5e7eb' } },
          axisLabel: { color: '#6b7280', fontSize: 11 },
        },
        yAxis: {
          type: 'value',
          min: (v: { min: number }) => Math.max(0, Math.floor((v.min - 5) / 5) * 5),
          max: 100,
          axisLabel: { formatter: '{value}%', color: '#6b7280', fontSize: 11 },
          splitLine: { lineStyle: { color: 'rgba(148,163,184,0.16)' } },
        },
        series: [
          { name: 'hit@1', type: 'line', smooth: true, symbolSize: 6, data: hit1Data, itemStyle: { color: '#0071e3' } },
          { name: `hit@${kValue.value}`, type: 'line', smooth: true, symbolSize: 6, data: hitKData, itemStyle: { color: '#34c759' } },
          { name: 'MRR', type: 'line', smooth: true, symbolSize: 6, data: mrrData, itemStyle: { color: '#af52de' } },
          { name: `R@${kValue.value}`, type: 'line', smooth: true, symbolSize: 6, data: recallData, itemStyle: { color: '#ff9500' } },
        ],
      },
      true,
    )
  }

  if (costChartRef.value) {
    if (!costChart) {
      costChart = echarts.init(costChartRef.value)
    }
    costChart.setOption(
      {
        animation: animate,
        animationDuration: 380,
        tooltip: { trigger: 'axis' },
        legend: {
          top: 0,
          textStyle: { fontSize: 11, color: '#6b7280' },
        },
        grid: { left: 52, right: 54, top: 36, bottom: 26 },
        xAxis: {
          type: 'category',
          data: labels,
          axisLine: { lineStyle: { color: '#e5e7eb' } },
          axisLabel: { color: '#6b7280', fontSize: 11 },
        },
        yAxis: [
          {
            type: 'value',
            name: 'Token',
            nameTextStyle: { color: '#6b7280', fontSize: 10 },
            axisLabel: { color: '#6b7280', fontSize: 11 },
            splitLine: { lineStyle: { color: 'rgba(148,163,184,0.16)' } },
          },
          {
            type: 'value',
            name: 'P95 (ms)',
            nameTextStyle: { color: '#6b7280', fontSize: 10 },
            axisLabel: { color: '#6b7280', fontSize: 11 },
            splitLine: { show: false },
          },
        ],
        series: [
          {
            name: '平均交付 Token',
            type: 'bar',
            barMaxWidth: 28,
            itemStyle: { color: 'rgba(0, 113, 227, 0.72)', borderRadius: [6, 6, 0, 0] },
            data: tokenData,
          },
          {
            name: 'P95 延迟 (ms)',
            type: 'line',
            yAxisIndex: 1,
            smooth: true,
            symbolSize: 6,
            itemStyle: { color: '#ff3b30' },
            data: p95Data,
          },
        ],
      },
      true,
    )
  }
}

watch(
  () => props.stages,
  () => {
    void nextTick().then(renderCharts)
  },
  { deep: true },
)

onMounted(() => {
  void nextTick().then(renderCharts)
  if (typeof ResizeObserver !== 'undefined') {
    resizeObserver = new ResizeObserver(() => {
      qualityChart?.resize()
      costChart?.resize()
    })
    if (qualityChartRef.value) resizeObserver.observe(qualityChartRef.value)
    if (costChartRef.value) resizeObserver.observe(costChartRef.value)
  }
})

onUnmounted(() => {
  resizeObserver?.disconnect()
  qualityChart?.dispose()
  costChart?.dispose()
  qualityChart = null
  costChart = null
})
</script>

<template>
  <div v-if="stages.length > 0" class="space-y-4">
    <p
      v-if="partial"
      class="rounded-control border border-amber-200 bg-amber-50 px-3 py-2 text-xs text-amber-800"
    >
      该跑批尚未全部完成，当前展示已完成阶段（{{ stages.length }}<span v-if="plannedCount"> / {{ plannedCount }}</span> 个阶段）的实测效果。
    </p>

    <!-- Apple-style KPI 卡片 -->
    <div class="grid grid-cols-2 gap-3 sm:grid-cols-4">
      <div class="apple-kpi-card">
        <p class="apple-kpi-label">最佳 hit@1</p>
        <p class="apple-kpi-value text-[#0071e3]">{{ pct(bestMetrics.bestHit1?.val) }}</p>
        <p class="apple-kpi-sub">{{ bestMetrics.bestHit1?.stage ?? '—' }}</p>
      </div>
      <div class="apple-kpi-card">
        <p class="apple-kpi-label">最佳 hit@{{ kValue }}</p>
        <p class="apple-kpi-value text-[#34c759]">{{ pct(bestMetrics.bestHitK?.val) }}</p>
        <p class="apple-kpi-sub">{{ bestMetrics.bestHitK?.stage ?? '—' }}</p>
      </div>
      <div class="apple-kpi-card">
        <p class="apple-kpi-label">最佳 MRR</p>
        <p class="apple-kpi-value text-[#af52de]">{{ pct(bestMetrics.bestMrr?.val) }}</p>
        <p class="apple-kpi-sub">{{ bestMetrics.bestMrr?.stage ?? '—' }}</p>
      </div>
      <div class="apple-kpi-card">
        <p class="apple-kpi-label">最低平均交付 Token</p>
        <p class="apple-kpi-value">{{ bestMetrics.minTokens ? Math.round(bestMetrics.minTokens.val) : '—' }}</p>
        <p class="apple-kpi-sub">{{ bestMetrics.minTokens?.stage ?? '—' }}</p>
      </div>
    </div>

    <!-- ECharts 双图 -->
    <div class="grid grid-cols-1 gap-4 lg:grid-cols-2">
      <div class="apple-chart-panel">
        <h4 class="apple-chart-title">质量演进曲线（Stage 对比）</h4>
        <div ref="qualityChartRef" class="h-60 w-full" />
      </div>
      <div class="apple-chart-panel">
        <h4 class="apple-chart-title">代价权衡（交付 Token vs P95 延迟）</h4>
        <div ref="costChartRef" class="h-60 w-full" />
      </div>
    </div>
  </div>
</template>

<style scoped>
.apple-kpi-card {
  border-radius: 12px;
  border: 1px solid var(--color-line, rgba(148, 163, 184, 0.22));
  background: rgba(255, 255, 255, 0.6);
  backdrop-filter: blur(12px);
  padding: 12px 14px;
  transition: transform 140ms cubic-bezier(0.22, 1, 0.36, 1);
}

.apple-kpi-card:active {
  transform: scale(0.985);
}

.apple-kpi-label {
  font-size: 11px;
  letter-spacing: 0.01em;
  color: var(--color-muted, #6b7280);
}

.apple-kpi-value {
  margin-top: 4px;
  font-size: 24px;
  font-weight: 600;
  line-height: 1.1;
  letter-spacing: -0.02em;
  font-variant-numeric: tabular-nums;
}

.apple-kpi-sub {
  margin-top: 4px;
  font-size: 11px;
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  color: var(--color-muted, #6b7280);
}

.apple-chart-panel {
  border-radius: 14px;
  border: 1px solid var(--color-line, rgba(148, 163, 184, 0.22));
  background: rgba(255, 255, 255, 0.55);
  backdrop-filter: blur(14px);
  padding: 14px 16px 10px;
}

.apple-chart-title {
  margin-bottom: 8px;
  font-size: 12px;
  font-weight: 600;
  letter-spacing: -0.01em;
  color: var(--color-ink, #111827);
}

@media (prefers-reduced-motion: reduce) {
  .apple-kpi-card {
    transition: none;
  }
}

@media (prefers-reduced-transparency: reduce) {
  .apple-kpi-card,
  .apple-chart-panel {
    backdrop-filter: none;
    background: var(--color-surface, #ffffff);
  }
}
</style>
