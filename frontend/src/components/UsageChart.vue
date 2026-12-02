<script setup lang="ts">
/**
 * 用量图（第 14 步 #203，T1 #280 重构）：两种形态，一个组件。
 *
 * - `stacked`：四本账（检索 / 重排 / 大模型 三条堆叠柱 = 次数；存在切块消耗时启用右轴折线 = token）；
 * - `quality`：成功率（左轴 %，100% 留出顶部留白）+ P95（右轴虚线，智能 ms / s）。
 *
 * 遥测图表默认关闭入场动画（`animation: false`），并采用 `ResizeObserver` 响应侧边栏折叠与容器尺寸变化。
 */
import { onBeforeUnmount, onMounted, ref, watch } from 'vue'

import { chartPalette, echarts, onThemeChange } from '../lib/charts'
import type { UsageBucket } from '../types/usage'
import {
  formatBucketLabel,
  formatBucketTooltipTime,
  formatCount,
  formatLatencyAxis,
  formatMs,
} from '../utils/usageFormat'

const props = withDefaults(
  defineProps<{
    buckets: UsageBucket[]
    kind?: 'stacked' | 'quality'
    bucketWidth?: string
    height?: number
  }>(),
  { kind: 'stacked', bucketWidth: undefined, height: 220 },
)

const host = ref<HTMLDivElement | null>(null)
let chart: echarts.ECharts | null = null
let disposeThemeWatch: (() => void) | null = null
let resizeObserver: ResizeObserver | null = null

function escapeHtml(text: string): string {
  return text
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
}

function resolveBucketWidth(): string {
  if (props.bucketWidth) return props.bucketWidth
  const sample = props.buckets[0]?.bucket ?? ''
  if (/^\d{2}-\d{2}$/.test(sample)) return '1d'
  if (sample.endsWith(':00')) return '1h'
  return '10m'
}

function percentOf(bucket: UsageBucket): number | null {
  const known = bucket.ok + bucket.failed
  return known === 0 ? null : (bucket.ok / known) * 100
}

function formatWan(value: number): string {
  if (value >= 10_000) {
    return `${(value / 10_000).toFixed(1).replace(/\.0$/, '')}万`
  }
  return String(value)
}

/** 仅给每个时间桶中最顶部的非零堆叠柱加顶部圆角，避免平头或中间圆角裂缝。 */
function barItem(value: number, isTopVisible: boolean) {
  return {
    value,
    itemStyle: {
      borderRadius: isTopVisible && value > 0 ? [3, 3, 0, 0] : [0, 0, 0, 0],
    },
  }
}

function tooltipRow(color: string, label: string, value: string, mutedColor: string): string {
  return (
    `<div style="display:flex;align-items:center;justify-content:space-between;gap:16px;margin-top:3px;">` +
    `<span style="display:inline-flex;align-items:center;gap:6px;color:${mutedColor};">` +
    `<span style="width:7px;height:7px;border-radius:9999px;background:${color};display:inline-block;"></span>` +
    `${escapeHtml(label)}</span>` +
    `<span style="font-weight:600;font-variant-numeric:tabular-nums;">${escapeHtml(value)}</span>` +
    `</div>`
  )
}

function tooltipIndex(params: unknown): number {
  const list = Array.isArray(params) ? params : [params]
  const first = list[0] as { dataIndex?: number } | undefined
  return first?.dataIndex ?? -1
}

function option() {
  const palette = chartPalette()
  const width = resolveBucketWidth()
  const labels = props.buckets.map((item) =>
    formatBucketLabel(item.bucketStart, width, item.bucket),
  )
  const axisCommon = {
    axisLine: { lineStyle: { color: palette.line } },
    axisTick: { show: false },
    axisLabel: { color: palette.muted, fontSize: 11, fontFamily: palette.font },
    splitLine: { lineStyle: { color: palette.line, type: 'dashed' as const } },
  }
  const base = {
    animation: false,
    backgroundColor: 'transparent',
    textStyle: { fontFamily: palette.font },
    grid: { left: 4, right: 8, top: 30, bottom: 4, containLabel: true },
    legend: {
      show: true,
      top: 0,
      left: 0,
      itemWidth: 8,
      itemHeight: 8,
      itemGap: 14,
      textStyle: { color: palette.muted, fontSize: 11, fontFamily: palette.font },
    },
    xAxis: { type: 'category' as const, data: labels, ...axisCommon, splitLine: { show: false } },
  }

  if (props.kind === 'quality') {
    const markerStyle = (color: string) => ({
      color,
      borderColor: palette.surface,
      borderWidth: 1.5,
    })

    return {
      ...base,
      grid: { ...base.grid, top: 36 },
      tooltip: {
        trigger: 'axis' as const,
        axisPointer: {
          type: 'line' as const,
          lineStyle: { color: palette.line, width: 1, type: 'dashed' as const },
        },
        backgroundColor: palette.surface,
        borderColor: palette.line,
        borderWidth: 1,
        textStyle: { color: palette.ink, fontSize: 12, fontFamily: palette.font },
        formatter: (params: unknown) => {
          const idx = tooltipIndex(params)
          const bucket = idx >= 0 ? props.buckets[idx] : undefined
          if (!bucket) return ''
          const header = formatBucketTooltipTime(bucket.bucketStart, width, bucket.bucket)
          const known = bucket.ok + bucket.failed
          const rateText =
            known > 0 ? `${((bucket.ok / known) * 100).toFixed(1)}% (${bucket.ok}/${known})` : '—'
          const p95Text = formatMs(bucket.p95Ms)
          return (
            `<div style="font-weight:600;margin-bottom:4px;font-variant-numeric:tabular-nums;">${escapeHtml(header)}</div>` +
            tooltipRow(palette.accent, '成功率', rateText, palette.muted) +
            tooltipRow(palette.violet, 'P95', p95Text, palette.muted)
          )
        },
      },
      yAxis: [
        {
          type: 'value' as const,
          min: 0,
          max: 100,
          interval: 20,
          ...axisCommon,
          axisLabel: {
            ...axisCommon.axisLabel,
            formatter: (value: number) => `${value}%`,
          },
        },
        {
          type: 'value' as const,
          min: 0,
          splitNumber: 5,
          alignTicks: true,
          splitLine: { show: false },
          axisLine: { show: false },
          axisTick: { show: false },
          axisLabel: {
            ...axisCommon.axisLabel,
            formatter: formatLatencyAxis,
          },
        },
      ],
      series: [
        {
          name: '成功率',
          type: 'line' as const,
          smooth: false,
          symbol: 'circle',
          symbolSize: 6,
          showSymbol: true,
          yAxisIndex: 0,
          connectNulls: false,
          lineStyle: { width: 2, color: palette.accent },
          itemStyle: markerStyle(palette.accent),
          emphasis: { scale: 1.3 },
          data: props.buckets.map(percentOf),
        },
        {
          name: 'P95',
          type: 'line' as const,
          smooth: false,
          symbol: 'circle',
          symbolSize: 6,
          showSymbol: true,
          yAxisIndex: 1,
          connectNulls: false,
          lineStyle: { width: 2, type: 'dashed' as const, color: palette.violet },
          itemStyle: markerStyle(palette.violet),
          emphasis: { scale: 1.3 },
          data: props.buckets.map((item) => item.p95Ms),
        },
      ],
    }
  }

  const hasChunk = props.buckets.some((item) => item.meterChunk > 0)
  const yAxis: Array<Record<string, unknown>> = [
    { type: 'value' as const, minInterval: 1, ...axisCommon },
  ]
  if (hasChunk) {
    yAxis.push({
      type: 'value' as const,
      minInterval: 1,
      ...axisCommon,
      splitLine: { show: false },
      axisLabel: {
        ...axisCommon.axisLabel,
        formatter: formatWan,
      },
      name: 'token',
      nameTextStyle: { color: palette.muted, fontSize: 11, fontFamily: palette.font },
    })
  }

  const series: Array<Record<string, unknown>> = [
    {
      name: '检索',
      type: 'bar' as const,
      stack: 'meters',
      barMaxWidth: 20,
      itemStyle: { color: palette.accent },
      emphasis: { focus: 'none' as const },
      data: props.buckets.map((item) =>
        barItem(item.meterR, item.meterRr === 0 && item.meterLlm === 0),
      ),
    },
    {
      name: '重排',
      type: 'bar' as const,
      stack: 'meters',
      barMaxWidth: 20,
      itemStyle: { color: palette.warm },
      emphasis: { focus: 'none' as const },
      data: props.buckets.map((item) => barItem(item.meterRr, item.meterLlm === 0)),
    },
    {
      name: '大模型',
      type: 'bar' as const,
      stack: 'meters',
      barMaxWidth: 20,
      itemStyle: { color: palette.violet },
      emphasis: { focus: 'none' as const },
      data: props.buckets.map((item) => barItem(item.meterLlm, true)),
    },
  ]

  if (hasChunk) {
    series.push({
      // 第四本账：切块（token，右轴，不堆进 stack: 'meters'）。
      name: '切块（token）',
      type: 'line' as const,
      smooth: false,
      symbol: 'circle',
      symbolSize: 5,
      showSymbol: true,
      yAxisIndex: 1,
      connectNulls: false,
      lineStyle: { width: 1.8, color: palette.teal },
      itemStyle: { color: palette.teal, borderColor: palette.surface, borderWidth: 1.5 },
      data: props.buckets.map((item) => item.meterChunk),
    })
  }

  return {
    ...base,
    tooltip: {
      trigger: 'axis' as const,
      axisPointer: { type: 'shadow' as const },
      backgroundColor: palette.surface,
      borderColor: palette.line,
      borderWidth: 1,
      textStyle: { color: palette.ink, fontSize: 12, fontFamily: palette.font },
      formatter: (params: unknown) => {
        const idx = tooltipIndex(params)
        const bucket = idx >= 0 ? props.buckets[idx] : undefined
        if (!bucket) return ''
        const header = formatBucketTooltipTime(bucket.bucketStart, width, bucket.bucket)
        return (
          `<div style="font-weight:600;margin-bottom:4px;font-variant-numeric:tabular-nums;">${escapeHtml(header)}</div>` +
          tooltipRow(palette.accent, '检索', `${formatCount(bucket.meterR)} 次`, palette.muted) +
          tooltipRow(palette.warm, '重排', `${formatCount(bucket.meterRr)} 次`, palette.muted) +
          tooltipRow(palette.violet, '大模型', `${formatCount(bucket.meterLlm)} 次`, palette.muted) +
          tooltipRow(palette.teal, '切块', `${formatCount(bucket.meterChunk)} token`, palette.muted)
        )
      },
    },
    yAxis,
    series,
  }
}

function render(): void {
  if (chart === null) return
  chart.setOption(option(), { notMerge: true })
}

function resize(): void {
  chart?.resize()
}

onMounted(() => {
  if (host.value === null) return
  chart = echarts.init(host.value)
  render()
  disposeThemeWatch = onThemeChange(render)
  if (typeof ResizeObserver !== 'undefined') {
    resizeObserver = new ResizeObserver(resize)
    resizeObserver.observe(host.value)
  } else {
    window.addEventListener('resize', resize)
  }
})

onBeforeUnmount(() => {
  if (resizeObserver !== null) {
    resizeObserver.disconnect()
    resizeObserver = null
  } else {
    window.removeEventListener('resize', resize)
  }
  disposeThemeWatch?.()
  chart?.dispose()
  chart = null
})

watch(() => props.buckets, render, { deep: true })
watch(() => props.kind, render)
watch(() => props.bucketWidth, render)
</script>

<template>
  <div
    ref="host"
    class="w-full"
    :style="{ height: `${height}px` }"
    role="img"
    :aria-label="kind === 'quality' ? '成功率与 P95 耗时趋势' : '四本账用量趋势（右轴为切块 token）'"
  />
</template>
