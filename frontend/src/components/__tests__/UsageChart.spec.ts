// @vitest-environment jsdom
import { mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'

const chartMocks = vi.hoisted(() => {
  const setOption = vi.fn()
  const resize = vi.fn()
  const dispose = vi.fn()
  const init = vi.fn(() => ({ setOption, resize, dispose }))
  return { init, setOption, resize, dispose }
})

vi.mock('../../lib/charts', async () => {
  const actual = await vi.importActual<typeof import('../../lib/charts')>('../../lib/charts')
  return {
    ...actual,
    echarts: {
      ...actual.echarts,
      init: chartMocks.init,
    },
  }
})

import type { UsageBucket } from '../../types/usage'
import { formatBucketLabel } from '../../utils/usageFormat'
import UsageChart from '../UsageChart.vue'

function makeBucket(overrides: Partial<UsageBucket> = {}): UsageBucket {
  return {
    bucket: '08:00',
    bucketStart: '2026-12-02T08:00:00Z',
    requests: 0,
    ok: 0,
    failed: 0,
    meterR: 0,
    meterRr: 0,
    meterLlm: 0,
    meterChunk: 0,
    p95Ms: null,
    ...overrides,
  }
}

function lastOption(): Record<string, any> {
  const calls = chartMocks.setOption.mock.calls
  expect(calls.length).toBeGreaterThan(0)
  return calls[calls.length - 1][0] as Record<string, any>
}

beforeEach(() => {
  chartMocks.init.mockClear()
  chartMocks.setOption.mockClear()
  chartMocks.resize.mockClear()
  chartMocks.dispose.mockClear()
})

describe('UsageChart：四本账与成功率/P95 重构回归守卫', () => {
  it('四本账在 meterChunk 全为 0 时自动隐藏右轴与贴底折线，但 Tooltip 仍展示 0 token 与次单位', () => {
    const buckets = [
      makeBucket({
        bucket: '07:00',
        bucketStart: '2026-12-02T07:00:00Z',
        requests: 5,
        ok: 5,
        meterR: 5,
        meterRr: 2,
        meterLlm: 1,
        meterChunk: 0,
      }),
      makeBucket({
        bucket: '08:00',
        bucketStart: '2026-12-02T08:00:00Z',
        requests: 3,
        ok: 3,
        meterR: 3,
        meterRr: 0,
        meterLlm: 0,
        meterChunk: 0,
      }),
    ]

    const wrapper = mount(UsageChart, {
      props: { buckets, kind: 'stacked', bucketWidth: '1h' },
    })

    const opt = lastOption()
    const yAxes = Array.isArray(opt.yAxis) ? opt.yAxis : [opt.yAxis]
    const visibleRightAxes = yAxes.slice(1).filter((axis: Record<string, any>) => axis.show !== false)
    expect(visibleRightAxes).toHaveLength(0)

    const seriesNames = (opt.series as Array<{ name: string }>).map((s) => s.name)
    expect(seriesNames).toEqual(['检索', '重排', '大模型'])

    // X 轴使用本地时区格式化
    expect(opt.xAxis.data[1]).toBe(formatBucketLabel('2026-12-02T08:00:00Z', '1h', '08:00'))

    // Tooltip 格式化必须包含「次」与「0 token」
    expect(typeof opt.tooltip.formatter).toBe('function')
    const html = opt.tooltip.formatter([{ dataIndex: 0 }]) as string
    expect(html).toContain('5 次')
    expect(html).toContain('2 次')
    expect(html).toContain('1 次')
    expect(html).toContain('0 token')

    wrapper.unmount()
  })

  it('四本账在存在真实切块消耗时启用双轴并绘制右轴切块折线', () => {
    const buckets = [
      makeBucket({
        bucket: '08:00',
        bucketStart: '2026-12-02T08:00:00Z',
        requests: 2,
        ok: 2,
        meterR: 2,
        meterChunk: 12400,
      }),
    ]

    const wrapper = mount(UsageChart, {
      props: { buckets, kind: 'stacked', bucketWidth: '1h' },
    })

    const opt = lastOption()
    expect(Array.isArray(opt.yAxis)).toBe(true)
    expect(opt.yAxis).toHaveLength(2)
    expect(opt.yAxis[1].show).not.toBe(false)

    const chunkSeries = (opt.series as Array<Record<string, any>>).find(
      (s) => s.name === '切块（token）',
    )
    expect(chunkSeries).toBeDefined()
    expect(chunkSeries?.yAxisIndex).toBe(1)
    expect(chunkSeries?.stack).toBeUndefined()

    const html = opt.tooltip.formatter([{ dataIndex: 0 }]) as string
    expect(html).toContain('12,400 token')

    wrapper.unmount()
  })

  it('成功率与 P95：24 桶中仅有 1 个非空孤点时仍显示可见圆点、禁越界样条、100% 顶部留白、P95 虚线与定制 Tooltip', () => {
    const buckets = Array.from({ length: 24 }, (_, idx) =>
      makeBucket({
        bucket: `${String(idx).padStart(2, '0')}:00`,
        bucketStart: `2026-12-02T${String(idx).padStart(2, '0')}:00:00Z`,
        ...(idx === 8
          ? { requests: 15, ok: 14, failed: 1, meterR: 15, p95Ms: 424 }
          : {}),
      }),
    )

    const wrapper = mount(UsageChart, {
      props: { buckets, kind: 'quality', bucketWidth: '1h' },
    })

    const opt = lastOption()
    const [rateSeries, p95Series] = opt.series as Array<Record<string, any>>

    // 非空点必须可见，杜绝孤点空白
    expect(rateSeries.showSymbol).toBe(true)
    expect(p95Series.showSymbol).toBe(true)
    // 禁止 smooth 样条冲破 100% / 跌破 0ms
    expect(rateSeries.smooth).toBe(false)
    expect(p95Series.smooth).toBe(false)
    // 左轴精确 5 等分（0%..100%，interval=20）+ grid.top=36 顶部留白，右轴 5 等分并 alignTicks 对齐网格线
    expect(opt.grid.top).toBe(36)
    expect(opt.yAxis[0].min).toBe(0)
    expect(opt.yAxis[0].max).toBe(100)
    expect(opt.yAxis[0].interval).toBe(20)
    expect(opt.yAxis[0].axisLabel.formatter(100)).toBe('100%')
    expect(opt.yAxis[0].axisLabel.formatter(20)).toBe('20%')
    // P95 使用 dashed 虚线且右轴从 0 起、5 等分对齐、智能格式化 ms / s
    expect(p95Series.lineStyle.type).toBe('dashed')
    expect(opt.yAxis[1].min).toBe(0)
    expect(opt.yAxis[1].splitNumber).toBe(5)
    expect(opt.yAxis[1].alignTicks).toBe(true)
    expect(opt.yAxis[1].axisLabel.formatter(1500)).toBe('1.5 s')
    expect(opt.yAxis[1].axisLabel.formatter(424)).toBe('424 ms')

    // Tooltip 精确展示「93.3% (14/15)」与「424 ms」
    expect(typeof opt.tooltip.formatter).toBe('function')
    const html = opt.tooltip.formatter([{ dataIndex: 8 }]) as string
    expect(html).toContain('93.3% (14/15)')
    expect(html).toContain('424 ms')

    const emptyHtml = opt.tooltip.formatter([{ dataIndex: 0 }]) as string
    expect(emptyHtml).toContain('—')

    wrapper.unmount()
  })
})
