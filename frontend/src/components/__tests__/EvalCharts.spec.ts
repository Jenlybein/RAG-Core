// @vitest-environment jsdom
import { mount } from '@vue/test-utils'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { nextTick } from 'vue'

const { setOptionMock, initMock } = vi.hoisted(() => {
  const setOptionMock = vi.fn()
  const initMock = vi.fn(() => ({
    setOption: setOptionMock,
    dispose: vi.fn(),
    resize: vi.fn(),
  }))
  return { setOptionMock, initMock }
})

vi.mock('../../lib/charts', () => ({
  echarts: { init: initMock },
  chartPalette: () => ({
    ink: '#f8fafc',
    muted: '#94a3b8',
    line: '#334155',
    accent: '#3b82f6',
    warm: '#ff9f0a',
    violet: '#5e5ce6',
    teal: '#30b0c7',
    danger: '#ef4444',
    surface: '#111827',
    font: 'sans-serif',
  }),
  onThemeChange: (cb: () => void) => {
    const observer = new MutationObserver(() => cb())
    observer.observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme'] })
    return () => observer.disconnect()
  },
}))

import EvalCharts, { type StageDetailItem } from '../EvalCharts.vue'

const SAMPLE_STAGES: StageDetailItem[] = [
  {
    stage: 'stage0',
    summary: {
      k: 5,
      ranking: {
        hit_at_1: 0.641,
        hit_at_5: 0.923,
        mrr: 0.761,
        recall_at_5: 0.745,
        ndcg_at_5: 0.684,
        full_hit_at_5: 0.521,
      },
      delivered_volume: { avg_delivered_tokens: 2086 },
    },
    operational: { p95_ms: 261.5 },
  },
  {
    stage: 'stage7',
    summary: {
      k: 5,
      ranking: {
        hit_at_1: 0.778,
        hit_at_5: 0.991,
        mrr: 0.864,
        recall_at_5: 0.905,
        ndcg_at_5: 0.838,
        full_hit_at_5: 0.761,
      },
      delivered_volume: { avg_delivered_tokens: 2178 },
    },
    operational: { p95_ms: 22057 },
  },
]

describe('EvalCharts 高对比度配色与图例联动', () => {
  beforeEach(() => {
    setOptionMock.mockClear()
    initMock.mockClear()
    document.documentElement.dataset.theme = 'dark'
    document.documentElement.classList.add('dark')
  })

  afterEach(() => {
    delete document.documentElement.dataset.theme
    document.documentElement.classList.remove('dark')
  })

  it('暗色模式下 6 条质量曲线互不撞色且 hit@1 / hit@5 / MRR 分属蓝/红/紫高对比色系', async () => {
    const wrapper = mount(EvalCharts, { props: { stages: SAMPLE_STAGES } })
    await nextTick()
    await nextTick()

    expect(setOptionMock).toHaveBeenCalled()
    const qualityOption = setOptionMock.mock.calls[0]?.[0] as {
      series: Array<{ name: string; itemStyle?: { color?: string }; emphasis?: { focus?: string } }>
    }
    const byName = Object.fromEntries(qualityOption.series.map((s) => [s.name, s]))

    expect(byName['hit@1']?.itemStyle?.color).toBe('#38bdf8')
    expect(byName['hit@5']?.itemStyle?.color).toBe('#f87171')
    expect(byName['MRR']?.itemStyle?.color).toBe('#c084fc')
    expect(byName['R@5']?.itemStyle?.color).toBe('#fbbf24')
    expect(byName['NDCG@5']?.itemStyle?.color).toBe('#34d399')
    expect(byName['Full-Hit@5']?.itemStyle?.color).toBe('#f472b6')

    const uniqueColors = new Set(qualityOption.series.map((s) => s.itemStyle?.color))
    expect(uniqueColors.size).toBe(6)
    for (const s of qualityOption.series) {
      expect(s.emphasis?.focus).toBe('series')
    }

    wrapper.unmount()
  })

  it('切换浅色主题时自动更新 6 条曲线为浅底高对比度配色', async () => {
    document.documentElement.dataset.theme = 'light'
    document.documentElement.classList.remove('dark')
    const wrapper = mount(EvalCharts, { props: { stages: SAMPLE_STAGES } })
    await nextTick()
    await nextTick()

    const qualityOption = setOptionMock.mock.calls[0]?.[0] as {
      series: Array<{ name: string; itemStyle?: { color?: string } }>
    }
    const byName = Object.fromEntries(qualityOption.series.map((s) => [s.name, s]))

    expect(byName['hit@1']?.itemStyle?.color).toBe('#0284c7')
    expect(byName['hit@5']?.itemStyle?.color).toBe('#dc2626')
    expect(byName['MRR']?.itemStyle?.color).toBe('#9333ea')
    expect(byName['R@5']?.itemStyle?.color).toBe('#c26a00')
    expect(byName['NDCG@5']?.itemStyle?.color).toBe('#059669')
    expect(byName['Full-Hit@5']?.itemStyle?.color).toBe('#db2777')

    wrapper.unmount()
  })
})
