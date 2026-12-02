import { describe, expect, it } from 'vitest'

import type { UsageSeries } from '../../types/usage'
import {
  formatBucketLabel,
  formatBucketTooltipTime,
  formatLatencyAxis,
  hasUsageActivity,
} from '../usageFormat'

function makeSeries(requests: number, meterChunk: number): UsageSeries {
  return {
    window: '1d',
    bucket: '1h',
    since: '2026-12-01T09:00:00Z',
    until: '2026-12-02T09:00:00Z',
    partialLastBucket: true,
    source: 'events',
    p95Source: 'exact',
    totals: {
      requests,
      ok: requests,
      failed: 0,
      unknownCode: 0,
      successRate: requests > 0 ? 1 : null,
      p50Ms: requests > 0 ? 120 : null,
      p95Ms: requests > 0 ? 420 : null,
      meterR: requests,
      meterRr: 0,
      meterLlm: 0,
      meterChunk,
    },
    buckets: [],
  }
}

describe('usageFormat：本地时区桶标签、延迟轴格式与空窗口判定', () => {
  it('把 UTC bucket_start 按指定本地时区渲染小时/十分钟桶，按 UTC 日历日渲染天桶（负时区不前移一天）', () => {
    // UTC 08:00 在东八区（Asia/Shanghai）为 16:00
    expect(formatBucketLabel('2026-12-02T08:00:00Z', '1h', '08:00', 'Asia/Shanghai')).toBe('16:00')
    expect(formatBucketLabel('2026-12-02T08:20:00Z', '10m', '08:20', 'Asia/Shanghai')).toBe('16:20')
    // 天桶（1d）始终对齐 usage_daily.day 的 UTC 日历日，负时区（如 America/New_York UTC-5）绝不倒退一天
    expect(formatBucketLabel('2026-12-02T00:00:00Z', '1d', '12-02', 'Asia/Shanghai')).toBe('12-02')
    expect(formatBucketLabel('2026-12-02T00:00:00Z', '1d', '12-02', 'America/New_York')).toBe(
      '12-02',
    )
    // 缺失或非法时间时安全回落到 bucket 原标签
    expect(formatBucketLabel(undefined, '1h', '08:00', 'Asia/Shanghai')).toBe('08:00')
    expect(formatBucketLabel('not-a-date', '1h', '08:00', 'Asia/Shanghai')).toBe('08:00')
  })

  it('Tooltip 时间：小时/十分钟走本地时区，天桶固定 UTC 日历日', () => {
    expect(formatBucketTooltipTime('2026-12-02T08:00:00Z', '1h', '08:00', 'Asia/Shanghai')).toBe(
      '12-02 16:00',
    )
    expect(formatBucketTooltipTime('2026-12-02T00:00:00Z', '1d', '12-02', 'Asia/Shanghai')).toBe(
      '2026-12-02',
    )
    expect(
      formatBucketTooltipTime('2026-12-02T00:00:00Z', '1d', '12-02', 'America/New_York'),
    ).toBe('2026-12-02')
  })

  it('P95 右轴刻度在 ms 与 s 间智能切换', () => {
    expect(formatLatencyAxis(0)).toBe('0')
    expect(formatLatencyAxis(424)).toBe('424 ms')
    expect(formatLatencyAxis(1500)).toBe('1.5 s')
    expect(formatLatencyAxis(2000)).toBe('2 s')
  })

  it('空窗口判定看 totals.requests 与 totals.meterChunk（不看补齐的 buckets.length）', () => {
    expect(hasUsageActivity(null)).toBe(false)
    expect(hasUsageActivity(makeSeries(0, 0))).toBe(false)
    expect(hasUsageActivity(makeSeries(3, 0))).toBe(true)
    expect(hasUsageActivity(makeSeries(0, 500))).toBe(true)
  })
})
