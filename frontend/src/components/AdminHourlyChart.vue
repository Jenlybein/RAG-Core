<script setup lang="ts">
/**
 * 管理端观测总览用的轻量级 ECharts 面积折线图。
 *
 * 复用 `lib/charts.ts` 的按需 ECharts 实例与主题色盘：
 * - `animation: false`：运维图表优先瞬时可读并天然尊重减弱动态；
 * - `ResizeObserver`：侧边栏折叠或视口变化时自动自适应宽度；
 * - `showSymbol: rows.length <= 2`：解决窗口内只有 1~2 个点时折线不可见的缺陷；
 * - Tooltip 深浅双模自适应，支持展示总数及可选的成功/失败明细。
 */
import { onBeforeUnmount, onMounted, ref, watch } from 'vue'

import { chartPalette, echarts, onThemeChange } from '../lib/charts'

export interface HourlyPoint {
  bucket: string
  total: number
  ok?: number
  failed?: number
}

const props = withDefaults(
  defineProps<{
    rows: readonly HourlyPoint[]
    height?: number
  }>(),
  { height: 220 },
)

const host = ref<HTMLDivElement | null>(null)
let chart: echarts.ECharts | null = null
let disposeThemeWatch: (() => void) | null = null
let resizeObserver: ResizeObserver | null = null

/** 将 `rgb(r g b)` / `rgb(r, g, b)` / `#rrggbb` 转为 Canvas 兼容的 `rgba(r, g, b, a)`。 */
function toRgba(color: string, alpha: number): string {
  const rgbMatch = color.match(/rgb\(\s*(\d+)[\s,]+(\d+)[\s,]+(\d+)/)
  if (rgbMatch) {
    return `rgba(${rgbMatch[1]}, ${rgbMatch[2]}, ${rgbMatch[3]}, ${alpha})`
  }
  const hexMatch = color.match(/^#([0-9a-f]{6})$/i)
  if (hexMatch) {
    const num = Number.parseInt(hexMatch[1], 16)
    const r = (num >> 16) & 255
    const g = (num >> 8) & 255
    const b = num & 255
    return `rgba(${r}, ${g}, ${b}, ${alpha})`
  }
  return color
}

function escapeHtml(text: string): string {
  return text
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
}

function buildOption() {
  const palette = chartPalette()
  const labels = props.rows.map((row) => row.bucket)
  const values = props.rows.map((row) => row.total)

  return {
    animation: false,
    backgroundColor: 'transparent',
    textStyle: { fontFamily: palette.font },
    grid: { left: 8, right: 12, top: 18, bottom: 8, containLabel: true },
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
        const list = Array.isArray(params) ? params : [params]
        const first = list[0] as { dataIndex?: number } | undefined
        const idx = first?.dataIndex ?? -1
        const point = idx >= 0 ? props.rows[idx] : undefined
        if (!point) return ''

        const lines: string[] = [
          `<div style="font-weight:600;margin-bottom:4px;">${escapeHtml(point.bucket)}</div>`,
          `<div style="display:flex;justify-content:space-between;gap:16px;">` +
            `<span style="color:${palette.muted}">总数</span>` +
            `<span style="font-weight:600;font-variant-numeric:tabular-nums">${point.total.toLocaleString('zh-CN')}</span>` +
            `</div>`,
        ]
        if (typeof point.ok === 'number') {
          lines.push(
            `<div style="display:flex;justify-content:space-between;gap:16px;">` +
              `<span style="color:${palette.muted}">成功</span>` +
              `<span style="font-variant-numeric:tabular-nums">${point.ok.toLocaleString('zh-CN')}</span>` +
              `</div>`,
          )
        }
        if (typeof point.failed === 'number') {
          lines.push(
            `<div style="display:flex;justify-content:space-between;gap:16px;">` +
              `<span style="color:${palette.muted}">失败</span>` +
              `<span style="font-variant-numeric:tabular-nums">${point.failed.toLocaleString('zh-CN')}</span>` +
              `</div>`,
          )
        }
        return lines.join('')
      },
    },
    xAxis: {
      type: 'category' as const,
      boundaryGap: false,
      data: labels,
      axisLine: { lineStyle: { color: palette.line } },
      axisTick: { show: false },
      axisLabel: { color: palette.muted, fontSize: 11, fontFamily: palette.font },
      splitLine: { show: false },
    },
    yAxis: {
      type: 'value' as const,
      minInterval: 1,
      axisLine: { show: false },
      axisTick: { show: false },
      axisLabel: { color: palette.muted, fontSize: 11, fontFamily: palette.font },
      splitLine: { lineStyle: { color: palette.line, type: 'dashed' as const } },
    },
    series: [
      {
        name: '检索量',
        type: 'line' as const,
        smooth: true,
        showSymbol: props.rows.length <= 2,
        symbol: 'circle',
        symbolSize: 6,
        lineStyle: { width: 2, color: palette.accent },
        itemStyle: { color: palette.accent },
        areaStyle: {
          color: {
            type: 'linear' as const,
            x: 0,
            y: 0,
            x2: 0,
            y2: 1,
            colorStops: [
              { offset: 0, color: toRgba(palette.accent, 0.24) },
              { offset: 1, color: toRgba(palette.accent, 0.01) },
            ],
          },
        },
        data: values,
      },
    ],
  }
}

function render(): void {
  if (chart === null) return
  chart.setOption(buildOption(), { notMerge: true })
}

onMounted(() => {
  if (host.value === null) return
  chart = echarts.init(host.value)
  render()
  disposeThemeWatch = onThemeChange(render)
  if (typeof ResizeObserver !== 'undefined') {
    resizeObserver = new ResizeObserver(() => {
      chart?.resize()
    })
    resizeObserver.observe(host.value)
  }
})

onBeforeUnmount(() => {
  resizeObserver?.disconnect()
  resizeObserver = null
  disposeThemeWatch?.()
  disposeThemeWatch = null
  chart?.dispose()
  chart = null
})

watch(() => props.rows, render, { deep: true })
</script>

<template>
  <div
    ref="host"
    class="w-full"
    :style="{ height: `${height}px` }"
    role="img"
    aria-label="每小时检索量趋势图"
  />
</template>
