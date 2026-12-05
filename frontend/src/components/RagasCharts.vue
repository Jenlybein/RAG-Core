<script setup lang="ts">
/**
 * RAGAS 四维语义评测可视化看板（按需 ECharts + 自适应主题令牌）：
 * - 左图：多接口四维横向对比（retrieve / rewrite / decompose / research × CP/CR/Faith/Rel）
 * - 右图：当前视角分题型四维表现（multi_hop / comparison / troubleshooting / ...）
 */
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { chartPalette, echarts, onThemeChange } from '../lib/charts'
import type { SideEvidenceEndpointDetail, SideEvidenceSummary } from '../services/sideEvidenceService'
import InfoHint from './InfoHint.vue'

const props = defineProps<{
  endpointsDetail: SideEvidenceEndpointDetail[]
  activeEndpoint: string
  activeSummary: SideEvidenceSummary | null
}>()

const ENDPOINT_SHORT_LABELS: Record<string, string> = {
  retrieve: '普通检索',
  rewrite: '改写检索',
  decompose: '拆解检索',
  research: '深度研究',
}

const TYPE_LABELS: Record<string, string> = {
  multi_hop: '多跳推理',
  comparison: '横向对比',
  troubleshooting: '故障排查',
  policy: '条款规则',
  integration: '系统集成',
  factual: '事实单点',
  unanswerable: '无解拒答',
}

const METRIC_HINTS: Record<string, string> = {
  '上下文精确率 (CP)': '召回片段中真正支撑参考答案的有效片段占比与排序靠前程度（越高噪点越少）',
  '上下文召回率 (CR)': '标准参考答案里的关键事实被召回片段覆盖的比例（越高漏召越少）',
  '忠实度 (Faithfulness)': '离线参考回答中的事实陈述能被召回上下文直接印证的比例（越高幻觉越少）',
  '回答相关性 (Relevancy)': '离线参考回答切中用户原问题的语义相关度（越高越不跑题）',
}

const endpointChartRef = ref<HTMLElement | null>(null)
const typeChartRef = ref<HTMLElement | null>(null)
let endpointChart: echarts.ECharts | null = null
let typeChart: echarts.ECharts | null = null
let resizeObserver: ResizeObserver | null = null
let disposeThemeWatch: (() => void) | null = null

const hasEndpointChart = computed(() => props.endpointsDetail.length > 0)
const byTypeEntries = computed(() => {
  const byType = props.activeSummary?.by_type
  if (!byType) return []
  return Object.entries(byType).sort(([a], [b]) => a.localeCompare(b))
})
const hasTypeChart = computed(() => byTypeEntries.value.length > 0)

function toPct(val: number | null | undefined): number | null {
  if (typeof val !== 'number' || Number.isNaN(val)) return null
  return Number((val * 100).toFixed(1))
}

function resizeCharts(): void {
  endpointChart?.resize()
  typeChart?.resize()
}

function attachResizeObserver(): void {
  if (typeof ResizeObserver === 'undefined') return
  resizeObserver?.disconnect()
  resizeObserver = new ResizeObserver(() => resizeCharts())
  if (endpointChartRef.value) resizeObserver.observe(endpointChartRef.value)
  if (typeChartRef.value) resizeObserver.observe(typeChartRef.value)
}

function renderCharts(): void {
  const palette = chartPalette()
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
      `<b>${params.name ?? ''}</b><br/>${METRIC_HINTS[params.name ?? ''] ?? params.name ?? ''}`,
  }

  const seriesMeta = [
    { name: '上下文精确率 (CP)', key: 'context_precision' as const, color: palette.accent },
    { name: '上下文召回率 (CR)', key: 'context_recall' as const, color: palette.teal },
    { name: '忠实度 (Faithfulness)', key: 'faithfulness' as const, color: palette.violet },
    { name: '回答相关性 (Relevancy)', key: 'answer_relevancy' as const, color: palette.warm },
  ]

  if (endpointChartRef.value && hasEndpointChart.value) {
    if (!endpointChart) {
      endpointChart = echarts.init(endpointChartRef.value)
    }
    const labels = props.endpointsDetail.map(
      (item) => ENDPOINT_SHORT_LABELS[item.endpoint] ?? item.endpoint,
    )
    const isMulti = props.endpointsDetail.length > 1
    endpointChart.setOption(
      {
        animation: false,
        backgroundColor: 'transparent',
        textStyle: { color: palette.ink, fontFamily: palette.font },
        tooltip: {
          trigger: 'axis',
          axisPointer: { type: 'shadow' },
          ...tooltipSurface,
          valueFormatter: (val: unknown) => (val === null || val === undefined ? '—' : `${val}%`),
        },
        legend: {
          top: 0,
          left: 0,
          itemWidth: 10,
          itemHeight: 8,
          textStyle: { color: palette.muted, fontSize: 11 },
          tooltip: legendTooltip,
        },
        grid: { left: 42, right: 14, top: 44, bottom: 28 },
        xAxis: {
          type: 'category',
          data: labels,
          axisLine: { lineStyle: { color: palette.line } },
          axisLabel: { color: palette.muted, fontSize: 11 },
        },
        yAxis: {
          type: 'value',
          min: 0,
          max: 100,
          axisLabel: { color: palette.muted, fontSize: 11, formatter: '{value}%' },
          splitLine: { lineStyle: { color: palette.line, type: 'dashed' } },
        },
        series: seriesMeta.map((m) => ({
          name: m.name,
          type: 'bar',
          barMaxWidth: isMulti ? 18 : 32,
          barGap: '14%',
          itemStyle: { color: m.color, borderRadius: [4, 4, 0, 0] },
          data: props.endpointsDetail.map((item) => toPct(item.summary?.[m.key])),
        })),
      },
      true,
    )
  }

  if (typeChartRef.value && hasTypeChart.value) {
    if (!typeChart) {
      typeChart = echarts.init(typeChartRef.value)
    }
    const labels = byTypeEntries.value.map(([k]) => TYPE_LABELS[k] ?? k)
    typeChart.setOption(
      {
        animation: false,
        backgroundColor: 'transparent',
        textStyle: { color: palette.ink, fontFamily: palette.font },
        tooltip: {
          trigger: 'axis',
          axisPointer: { type: 'shadow' },
          ...tooltipSurface,
          valueFormatter: (val: unknown) => (val === null || val === undefined ? '—' : `${val}%`),
        },
        legend: {
          top: 0,
          left: 0,
          itemWidth: 10,
          itemHeight: 8,
          textStyle: { color: palette.muted, fontSize: 11 },
          tooltip: legendTooltip,
        },
        grid: { left: 42, right: 14, top: 44, bottom: 28 },
        xAxis: {
          type: 'category',
          data: labels,
          axisLine: { lineStyle: { color: palette.line } },
          axisLabel: { color: palette.muted, fontSize: 11, interval: 0 },
        },
        yAxis: {
          type: 'value',
          min: 0,
          max: 100,
          axisLabel: { color: palette.muted, fontSize: 11, formatter: '{value}%' },
          splitLine: { lineStyle: { color: palette.line, type: 'dashed' } },
        },
        series: seriesMeta.map((m) => ({
          name: m.name,
          type: 'bar',
          barMaxWidth: 16,
          barGap: '12%',
          itemStyle: { color: m.color, borderRadius: [4, 4, 0, 0] },
          data: byTypeEntries.value.map(([, block]) => toPct(block?.[m.key])),
        })),
      },
      true,
    )
  }
}

watch(
  () => [props.endpointsDetail, props.activeEndpoint, props.activeSummary],
  async () => {
    await nextTick()
    renderCharts()
    attachResizeObserver()
  },
  { deep: true },
)

onMounted(async () => {
  await nextTick()
  renderCharts()
  attachResizeObserver()
  disposeThemeWatch = onThemeChange(() => renderCharts())
})

onBeforeUnmount(() => {
  resizeObserver?.disconnect()
  disposeThemeWatch?.()
  endpointChart?.dispose()
  typeChart?.dispose()
  endpointChart = null
  typeChart = null
})
</script>

<template>
  <div class="ragas-charts-grid">
    <section v-if="hasEndpointChart" class="chart-card">
      <header class="chart-card-head">
        <div class="chart-card-title">
          <span>{{ endpointsDetail.length > 1 ? '多接口四维横向对比' : '当前接口四维指标分布' }}</span>
          <InfoHint
            text="横向对比所选数据面接口（普通检索 / 改写检索 / 拆解检索 / 深度研究）在同一题库与同一裁判尺子下的 RAGAS 四维表现；悬停图例可查看单项定义。"
          />
        </div>
        <span class="chart-card-sub">
          {{ endpointsDetail.length }} 路接口 · 悬停图例看指标说明
        </span>
      </header>
      <div ref="endpointChartRef" class="chart-canvas" />
    </section>

    <section v-if="hasTypeChart" class="chart-card">
      <header class="chart-card-head">
        <div class="chart-card-title">
          <span>分题型四维表现</span>
          <InfoHint
            text="按题目类型（多跳推理、横向对比、故障排查等）拆解当前接口的四维得分，快速定位哪类复杂场景存在召回短板或幻觉风险。"
          />
        </div>
        <span class="chart-card-sub">
          {{ ENDPOINT_SHORT_LABELS[activeEndpoint] ?? activeEndpoint }}
        </span>
      </header>
      <div ref="typeChartRef" class="chart-canvas" />
    </section>
  </div>
</template>

<style scoped>
.ragas-charts-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 12px;
}

@media (max-width: 960px) {
  .ragas-charts-grid {
    grid-template-columns: 1fr;
  }
}

.chart-card {
  border: 1px solid rgb(var(--c-line));
  border-radius: var(--radius-md);
  background: rgb(var(--c-surface));
  padding: 12px 14px;
}

.chart-card-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin-bottom: 6px;
}

.chart-card-title {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 13px;
  font-weight: 600;
  color: rgb(var(--c-ink));
}

.chart-card-sub {
  font-size: 11px;
  color: rgb(var(--c-muted));
}

.chart-canvas {
  width: 100%;
  height: 240px;
}
</style>
