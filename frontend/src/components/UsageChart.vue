<script setup lang="ts">
/**
 * 用量图（第 14 步 #203）：两种形态，一个组件。
 *
 * - `stacked`：四本账（检索 / 重排 / 大模型 三条堆叠柱 = 次数，加切块一条线 = token，右轴）；
 * - `quality`：成功率（左轴 %）+ P95（右轴 ms）。
 *
 * 遥测图表默认关闭入场动画（`animation: false`），并采用 `ResizeObserver` 响应侧边栏折叠与容器尺寸变化。
 */
import { onBeforeUnmount, onMounted, ref, watch } from 'vue'

import { chartPalette, echarts, onThemeChange } from '../lib/charts'
import type { UsageBucket } from '../types/usage'

const props = withDefaults(
  defineProps<{
    buckets: UsageBucket[]
    kind?: 'stacked' | 'quality'
    height?: number
  }>(),
  { kind: 'stacked', height: 220 },
)

const host = ref<HTMLDivElement | null>(null)
let chart: echarts.ECharts | null = null
let disposeThemeWatch: (() => void) | null = null
let resizeObserver: ResizeObserver | null = null

function percentOf(bucket: UsageBucket): number | null {
  const known = bucket.ok + bucket.failed
  return known === 0 ? null : (bucket.ok / known) * 100
}

function formatWan(value: number): string {
  if (value >= 10000) {
    return `${(value / 10000).toFixed(1).replace(/\.0$/, '')}万`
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

function option() {
  const palette = chartPalette()
  const labels = props.buckets.map((item) => item.bucket)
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
    grid: { left: 4, right: 8, top: 28, bottom: 4, containLabel: true },
    tooltip: {
      trigger: 'axis' as const,
      axisPointer: { type: props.kind === 'quality' ? ('line' as const) : ('shadow' as const) },
      backgroundColor: palette.surface,
      borderColor: palette.line,
      textStyle: { color: palette.ink, fontSize: 12, fontFamily: palette.font },
    },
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
    return {
      ...base,
      legend: { ...base.legend, show: true },
      yAxis: [
        {
          type: 'value' as const,
          min: 0,
          max: 100,
          ...axisCommon,
          axisLabel: { ...axisCommon.axisLabel, formatter: '{value}%' },
        },
        {
          type: 'value' as const,
          splitLine: { show: false },
          axisLine: { show: false },
          axisTick: { show: false },
          axisLabel: {
            ...axisCommon.axisLabel,
            formatter: (value: number) => `${value}ms`,
          },
        },
      ],
      series: [
        {
          name: '成功率',
          type: 'line' as const,
          smooth: true,
          symbol: 'circle',
          symbolSize: 4,
          showSymbol: props.buckets.length <= 2,
          yAxisIndex: 0,
          connectNulls: false,
          lineStyle: { width: 2, color: palette.accent },
          itemStyle: { color: palette.accent },
          data: props.buckets.map(percentOf),
        },
        {
          name: 'P95',
          type: 'line' as const,
          smooth: true,
          symbol: 'circle',
          symbolSize: 4,
          showSymbol: props.buckets.length <= 2,
          yAxisIndex: 1,
          connectNulls: false,
          lineStyle: { width: 2, type: 'dotted' as const, color: palette.violet },
          itemStyle: { color: palette.violet },
          data: props.buckets.map((item) => item.p95Ms),
        },
      ],
    }
  }

  return {
    ...base,
    yAxis: [
      { type: 'value' as const, minInterval: 1, ...axisCommon },
      {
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
      },
    ],
    series: [
      {
        name: '检索',
        type: 'bar' as const,
        stack: 'meters',
        barMaxWidth: 22,
        itemStyle: { color: palette.accent },
        data: props.buckets.map((item) =>
          barItem(item.meterR, item.meterRr === 0 && item.meterLlm === 0),
        ),
      },
      {
        name: '重排',
        type: 'bar' as const,
        stack: 'meters',
        barMaxWidth: 22,
        itemStyle: { color: palette.warm },
        data: props.buckets.map((item) => barItem(item.meterRr, item.meterLlm === 0)),
      },
      {
        name: '大模型',
        type: 'bar' as const,
        stack: 'meters',
        barMaxWidth: 22,
        itemStyle: { color: palette.violet },
        data: props.buckets.map((item) => barItem(item.meterLlm, true)),
      },
      {
        // 第四本账：切块（token，右轴，不堆进 stack: 'meters'）。
        name: '切块（token）',
        type: 'line' as const,
        smooth: false,
        symbol: 'circle',
        symbolSize: 4,
        yAxisIndex: 1,
        connectNulls: false,
        lineStyle: { width: 1.5, color: palette.teal },
        itemStyle: { color: palette.teal },
        data: props.buckets.map((item) => item.meterChunk),
      },
    ],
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
