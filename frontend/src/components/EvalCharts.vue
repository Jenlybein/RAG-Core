<script setup lang="ts">
/**
 * 渐进式阶梯评测可视化看板（按需 ECharts + 自适应主题令牌）：
 * - 顶部 6 个克制清晰的只读 KPI 卡片（hit@1 / hit@K / MRR / NDCG@K / Full-Hit@K / 最低交付 Token）
 * - 左图：Stage 质量演进折线（hit@1 / hit@K / MRR / NDCG@K / Full-Hit@K / R@K）
 * - 右图：代价权衡双轴图（平均交付 Token 渐变柱 + P95 延迟折线）
 */
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { chartPalette, echarts, onThemeChange } from '../lib/charts'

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
let disposeThemeWatch: (() => void) | null = null

function detectDarkTheme(): boolean {
  if (typeof document === 'undefined') return false
  return document.documentElement.dataset.theme === 'dark' || document.documentElement.classList.contains('dark')
}

const isDarkTheme = ref<boolean>(detectDarkTheme())

/**
 * 6 条质量曲线采用全色轮高区分度色板（明/暗双主题独立调优，保证 WCAG 高对比度）：
 * - hit@1：电光天蓝（199°）
 * - hit@5：珊瑚红（0°，与 hit@1 成强冷暖反差）
 * - MRR：明艳紫罗兰（270°，脱离蓝色系）
 * - R@5：琥珀金（43°，与相邻 MRR 紫成互补反差）
 * - NDCG@5：翡翠绿虚线（158°，与相邻 hit@1 蓝实线清晰区分）
 * - Full-Hit@5：玫粉红（330°）
 */
const qualityColors = computed(() =>
  isDarkTheme.value
    ? {
        hit1: '#38bdf8',
        hitK: '#f87171',
        mrr: '#c084fc',
        recall: '#fbbf24',
        ndcg: '#34d399',
        fullHit: '#f472b6',
      }
    : {
        hit1: '#0284c7',
        hitK: '#dc2626',
        mrr: '#9333ea',
        recall: '#c26a00',
        ndcg: '#059669',
        fullHit: '#db2777',
      },
)

const kValue = computed(() => props.stages[0]?.summary?.k ?? 5)

const bestMetrics = computed(() => {
  let bestHit1: { val: number; stage: string } | null = null
  let bestHitK: { val: number; stage: string } | null = null
  let bestMrr: { val: number; stage: string } | null = null
  let bestNdcg: { val: number; stage: string } | null = null
  let bestFullHit: { val: number; stage: string } | null = null
  let minTokens: { val: number; stage: string } | null = null

  for (const item of props.stages) {
    const r = item.summary?.ranking ?? {}
    const v = item.summary?.delivered_volume ?? {}
    const k = item.summary?.k ?? kValue.value
    const h1 = r.hit_at_1
    const hk = r[`hit_at_${k}`] ?? r.hit_at_k
    const mrr = r.mrr
    const ndcg = r[`ndcg_at_${k}`] ?? r.ndcg_at_k
    const fullHit = r[`full_hit_at_${k}`] ?? r.full_hit_at_k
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
    if (typeof ndcg === 'number' && (!bestNdcg || ndcg > bestNdcg.val)) {
      bestNdcg = { val: ndcg, stage: item.stage }
    }
    if (typeof fullHit === 'number' && (!bestFullHit || fullHit > bestFullHit.val)) {
      bestFullHit = { val: fullHit, stage: item.stage }
    }
    if (typeof tok === 'number' && (!minTokens || tok < minTokens.val)) {
      minTokens = { val: tok, stage: item.stage }
    }
  }
  return { bestHit1, bestHitK, bestMrr, bestNdcg, bestFullHit, minTokens }
})

function pct(val: number | undefined): string {
  if (val === undefined || Number.isNaN(val)) return '—'
  return `${(val * 100).toFixed(1)}%`
}

const METRIC_HINTS: Record<string, string> = {
  'hit@1': '首条即命中金标答案单元的题目占比（越高越好）',
  MRR: '首个命中位置的倒数均值（第 1 名=1.0，第 2 名=0.5，越高越好）',
  '平均交付 Token': '单次检索最终返回给下游的全部切片平均总 Token 数（量化上下文体积与 small2big 代价）',
  'P95 延迟 (ms)': '95% 的请求都能在该耗时内完成（端到端检索延迟第 95 百分位，毫秒）',
}

function legendHint(name: string): string {
  if (METRIC_HINTS[name]) return METRIC_HINTS[name]
  if (name.startsWith('hit@')) return `前 ${kValue.value} 条结果中至少命中 1 个金标答案单元的题目占比`
  if (name.startsWith('NDCG@')) return `前 ${kValue.value} 条排序质量（兼顾命中数量与排序靠前程度）`
  if (name.startsWith('Full-Hit@')) return `前 ${kValue.value} 条同时命齐该题全部金标答案单元的题目占比（多跳/多要点关键指标）`
  if (name.startsWith('R@')) return `前 ${kValue.value} 条召回的金标答案单元数 / 标注单元总数`
  return name
}

function resizeCharts(): void {
  qualityChart?.resize()
  costChart?.resize()
}

function attachResizeObserver(): void {
  if (typeof ResizeObserver === 'undefined') return
  resizeObserver?.disconnect()
  resizeObserver = new ResizeObserver(() => {
    resizeCharts()
  })
  if (qualityChartRef.value) resizeObserver.observe(qualityChartRef.value)
  if (costChartRef.value) resizeObserver.observe(costChartRef.value)
}

function renderCharts(): void {
  if (!props.stages.length) return
  const palette = chartPalette()

  const labels = props.stages.map((s) => s.stage)
  const hit1Data = props.stages.map((s) => Number(((s.summary?.ranking?.hit_at_1 ?? 0) * 100).toFixed(2)))
  const hitKData = props.stages.map((s) => {
    const r = s.summary?.ranking ?? {}
    const k = s.summary?.k ?? kValue.value
    const val = r[`hit_at_${k}`] ?? r.hit_at_k ?? 0
    return Number((val * 100).toFixed(2))
  })
  const mrrData = props.stages.map((s) => Number(((s.summary?.ranking?.mrr ?? 0) * 100).toFixed(2)))
  const ndcgData = props.stages.map((s) => {
    const r = s.summary?.ranking ?? {}
    const k = s.summary?.k ?? kValue.value
    const val = r[`ndcg_at_${k}`] ?? r.ndcg_at_k
    return typeof val === 'number' ? Number((val * 100).toFixed(2)) : null
  })
  const fullHitData = props.stages.map((s) => {
    const r = s.summary?.ranking ?? {}
    const k = s.summary?.k ?? kValue.value
    const val = r[`full_hit_at_${k}`] ?? r.full_hit_at_k
    return typeof val === 'number' ? Number((val * 100).toFixed(2)) : null
  })
  const recallData = props.stages.map((s) => {
    const r = s.summary?.ranking ?? {}
    const k = s.summary?.k ?? kValue.value
    const val = r[`recall_at_${k}`] ?? r.recall_at_k ?? 0
    return Number((val * 100).toFixed(2))
  })
  const tokenData = props.stages.map((s) =>
    Math.round(s.summary?.delivered_volume?.avg_delivered_tokens ?? 0),
  )
  const p95Data = props.stages.map((s) =>
    Number((s.operational?.p95_ms ?? 0).toFixed(1)),
  )

  const hasNdcg = ndcgData.some((v) => v !== null)
  const hasFullHit = fullHitData.some((v) => v !== null)

  const tooltipSurface = {
    backgroundColor: palette.surface,
    borderColor: palette.line,
    borderWidth: 1,
    textStyle: { color: palette.ink, fontSize: 12, fontFamily: palette.font },
  }

  const legendTooltip = {
    show: true,
    confine: true,
    ...tooltipSurface,
    formatter: (params: { name?: string }) =>
      `<b>${params.name ?? ''}</b><br/>${legendHint(params.name ?? '')}`,
  }

  if (qualityChartRef.value) {
    if (!qualityChart) {
      qualityChart = echarts.init(qualityChartRef.value)
    }
    const colors = qualityColors.value
    const qualitySeries: Array<Record<string, unknown>> = [
      {
        name: 'hit@1',
        type: 'line',
        smooth: true,
        symbolSize: 6,
        lineStyle: { width: 2.4, color: colors.hit1 },
        emphasis: { focus: 'series' },
        data: hit1Data,
        itemStyle: { color: colors.hit1 },
      },
      {
        name: `hit@${kValue.value}`,
        type: 'line',
        smooth: true,
        symbolSize: 6,
        lineStyle: { width: 2.4, color: colors.hitK },
        emphasis: { focus: 'series' },
        data: hitKData,
        itemStyle: { color: colors.hitK },
      },
      {
        name: 'MRR',
        type: 'line',
        smooth: true,
        symbolSize: 6,
        lineStyle: { width: 2.4, color: colors.mrr },
        emphasis: { focus: 'series' },
        data: mrrData,
        itemStyle: { color: colors.mrr },
      },
      {
        name: `R@${kValue.value}`,
        type: 'line',
        smooth: true,
        symbolSize: 6,
        lineStyle: { width: 2.2, color: colors.recall },
        emphasis: { focus: 'series' },
        data: recallData,
        itemStyle: { color: colors.recall },
      },
    ]
    if (hasNdcg) {
      qualitySeries.push({
        name: `NDCG@${kValue.value}`,
        type: 'line',
        smooth: true,
        symbolSize: 5,
        lineStyle: { width: 2, type: 'dashed', color: colors.ndcg },
        emphasis: { focus: 'series' },
        data: ndcgData,
        itemStyle: { color: colors.ndcg },
      })
    }
    if (hasFullHit) {
      qualitySeries.push({
        name: `Full-Hit@${kValue.value}`,
        type: 'line',
        smooth: true,
        symbolSize: 5,
        lineStyle: { width: 2.2, color: colors.fullHit },
        emphasis: { focus: 'series' },
        data: fullHitData,
        itemStyle: { color: colors.fullHit },
      })
    }

    qualityChart.setOption(
      {
        animation: false,
        backgroundColor: 'transparent',
        textStyle: { color: palette.ink, fontFamily: palette.font },
        tooltip: {
          trigger: 'axis',
          ...tooltipSurface,
          valueFormatter: (val: unknown) => (val === null || val === undefined ? '—' : `${val}%`),
        },
        legend: {
          top: 0,
          icon: 'circle',
          itemWidth: 8,
          itemHeight: 8,
          textStyle: { fontSize: 11, color: palette.muted, fontFamily: palette.font },
          tooltip: legendTooltip,
        },
        grid: { left: 42, right: 16, top: 44, bottom: 26 },
        xAxis: {
          type: 'category',
          data: labels,
          axisLine: { lineStyle: { color: palette.line } },
          axisTick: { show: false },
          axisLabel: { color: palette.muted, fontSize: 11, fontFamily: palette.font },
        },
        yAxis: {
          type: 'value',
          min: (v: { min: number }) => Math.max(0, Math.floor((v.min - 5) / 5) * 5),
          max: 100,
          axisLabel: { formatter: '{value}%', color: palette.muted, fontSize: 11, fontFamily: palette.font },
          splitLine: { lineStyle: { color: palette.line, type: 'dashed' } },
        },
        series: qualitySeries,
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
        animation: false,
        backgroundColor: 'transparent',
        textStyle: { color: palette.ink, fontFamily: palette.font },
        tooltip: {
          trigger: 'axis',
          ...tooltipSurface,
        },
        legend: {
          top: 0,
          icon: 'circle',
          itemWidth: 8,
          itemHeight: 8,
          textStyle: { fontSize: 11, color: palette.muted, fontFamily: palette.font },
          tooltip: legendTooltip,
        },
        grid: { left: 52, right: 54, top: 44, bottom: 26 },
        xAxis: {
          type: 'category',
          data: labels,
          axisLine: { lineStyle: { color: palette.line } },
          axisTick: { show: false },
          axisLabel: { color: palette.muted, fontSize: 11, fontFamily: palette.font },
        },
        yAxis: [
          {
            type: 'value',
            name: 'Token',
            nameTextStyle: { color: palette.muted, fontSize: 10, fontFamily: palette.font },
            axisLabel: { color: palette.muted, fontSize: 11, fontFamily: palette.font },
            splitLine: { lineStyle: { color: palette.line, type: 'dashed' } },
          },
          {
            type: 'value',
            name: 'P95 (ms)',
            nameTextStyle: { color: palette.muted, fontSize: 10, fontFamily: palette.font },
            axisLabel: { color: palette.muted, fontSize: 11, fontFamily: palette.font },
            splitLine: { show: false },
          },
        ],
        series: [
          {
            name: '平均交付 Token',
            type: 'bar',
            barMaxWidth: 26,
            itemStyle: {
              borderRadius: [6, 6, 0, 0],
              color: {
                type: 'linear',
                x: 0,
                y: 0,
                x2: 0,
                y2: 1,
                colorStops: [
                  { offset: 0, color: 'rgba(94, 92, 230, 0.72)' },
                  { offset: 1, color: 'rgba(94, 92, 230, 0.18)' },
                ],
              },
            },
            data: tokenData,
          },
          {
            name: 'P95 延迟 (ms)',
            type: 'line',
            yAxisIndex: 1,
            smooth: true,
            symbolSize: 6,
            lineStyle: { width: 2.2 },
            itemStyle: { color: palette.danger },
            data: p95Data,
          },
        ],
      },
      true,
    )
  }

  attachResizeObserver()
}

watch(
  () => props.stages,
  () => {
    void nextTick().then(renderCharts)
  },
  { deep: true },
)

onMounted(() => {
  isDarkTheme.value = detectDarkTheme()
  void nextTick().then(renderCharts)
  disposeThemeWatch = onThemeChange(() => {
    isDarkTheme.value = detectDarkTheme()
    renderCharts()
  })
  window.addEventListener('resize', resizeCharts)
})

onBeforeUnmount(() => {
  window.removeEventListener('resize', resizeCharts)
  disposeThemeWatch?.()
  disposeThemeWatch = null
  resizeObserver?.disconnect()
  resizeObserver = null
  qualityChart?.dispose()
  costChart?.dispose()
  qualityChart = null
  costChart = null
})
</script>

<template>
  <div v-if="stages.length > 0" class="space-y-4">
    <p v-if="partial" class="callout callout--warn text-xs">
      该跑批尚未全部完成，当前展示已完成阶段（{{ stages.length }}<span v-if="plannedCount"> / {{ plannedCount }}</span> 个阶段）的实测效果。
    </p>

    <!-- 静态只读 6 项核心 KPI 卡片 -->
    <div class="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-6">
      <div class="kpi-card">
        <div class="flex items-center gap-1.5">
          <span class="h-1.5 w-1.5 rounded-full" :style="{ backgroundColor: qualityColors.hit1 }" />
          <p class="kpi-label">最佳 hit@1</p>
        </div>
        <p class="kpi-value">{{ pct(bestMetrics.bestHit1?.val) }}</p>
        <p class="kpi-sub">{{ bestMetrics.bestHit1?.stage ?? '—' }}</p>
      </div>
      <div class="kpi-card">
        <div class="flex items-center gap-1.5">
          <span class="h-1.5 w-1.5 rounded-full" :style="{ backgroundColor: qualityColors.hitK }" />
          <p class="kpi-label">最佳 hit@{{ kValue }}</p>
        </div>
        <p class="kpi-value">{{ pct(bestMetrics.bestHitK?.val) }}</p>
        <p class="kpi-sub">{{ bestMetrics.bestHitK?.stage ?? '—' }}</p>
      </div>
      <div class="kpi-card">
        <div class="flex items-center gap-1.5">
          <span class="h-1.5 w-1.5 rounded-full" :style="{ backgroundColor: qualityColors.mrr }" />
          <p class="kpi-label">最佳 MRR</p>
        </div>
        <p class="kpi-value">{{ pct(bestMetrics.bestMrr?.val) }}</p>
        <p class="kpi-sub">{{ bestMetrics.bestMrr?.stage ?? '—' }}</p>
      </div>
      <div class="kpi-card">
        <div class="flex items-center gap-1.5">
          <span class="h-1.5 w-1.5 rounded-full" :style="{ backgroundColor: qualityColors.ndcg }" />
          <p class="kpi-label">最佳 NDCG@{{ kValue }}</p>
        </div>
        <p class="kpi-value">{{ pct(bestMetrics.bestNdcg?.val) }}</p>
        <p class="kpi-sub">{{ bestMetrics.bestNdcg?.stage ?? '—' }}</p>
      </div>
      <div class="kpi-card">
        <div class="flex items-center gap-1.5">
          <span class="h-1.5 w-1.5 rounded-full" :style="{ backgroundColor: qualityColors.fullHit }" />
          <p class="kpi-label">最佳 Full-Hit@{{ kValue }}</p>
        </div>
        <p class="kpi-value">{{ pct(bestMetrics.bestFullHit?.val) }}</p>
        <p class="kpi-sub">{{ bestMetrics.bestFullHit?.stage ?? '—' }}</p>
      </div>
      <div class="kpi-card">
        <div class="flex items-center gap-1.5">
          <span class="h-1.5 w-1.5 rounded-full bg-muted" />
          <p class="kpi-label">最低交付 Token</p>
        </div>
        <p class="kpi-value">{{ bestMetrics.minTokens ? Math.round(bestMetrics.minTokens.val) : '—' }}</p>
        <p class="kpi-sub">{{ bestMetrics.minTokens?.stage ?? '—' }}</p>
      </div>
    </div>

    <!-- ECharts 双图 -->
    <div class="grid grid-cols-1 gap-4 lg:grid-cols-2">
      <div class="chart-panel">
        <h4 class="chart-title">质量演进曲线（Stage 对比）</h4>
        <div ref="qualityChartRef" class="h-64 w-full" role="img" aria-label="Stage 质量演进曲线" />
      </div>
      <div class="chart-panel">
        <h4 class="chart-title">代价权衡（交付 Token vs P95 延迟）</h4>
        <div ref="costChartRef" class="h-64 w-full" role="img" aria-label="平均交付 Token 与 P95 延迟对比图" />
      </div>
    </div>
  </div>
</template>

<style scoped>
.kpi-card {
  border-radius: var(--r-control, 10px);
  border: 1px solid rgb(var(--c-line));
  background: rgb(var(--c-surface-muted));
  padding: 12px 14px;
}

.kpi-label {
  font-size: 11px;
  letter-spacing: 0.01em;
  color: rgb(var(--c-muted));
}

.kpi-value {
  margin-top: 6px;
  font-size: 21px;
  font-weight: 600;
  line-height: 1.1;
  letter-spacing: -0.02em;
  font-variant-numeric: tabular-nums;
  color: rgb(var(--c-ink));
}

.kpi-sub {
  margin-top: 4px;
  font-size: 11px;
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  color: rgb(var(--c-muted));
}

.chart-panel {
  border-radius: 14px;
  border: 1px solid rgb(var(--c-line));
  background: rgb(var(--c-surface-muted));
  padding: 14px 16px 10px;
}

.chart-title {
  margin-bottom: 8px;
  font-size: 12px;
  font-weight: 600;
  letter-spacing: -0.01em;
  color: rgb(var(--c-ink));
}
</style>
