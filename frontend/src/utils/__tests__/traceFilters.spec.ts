import { describe, expect, it } from 'vitest'

import {
  DEFAULT_TRACE_FILTER_STATE,
  buildActiveChips,
  describeOutcome,
  endpointLabel,
  isAbnormalTrace,
  parseTraceFilterState,
  toApiParams,
  toRouteQuery,
} from '../traceFilters'

describe('traceFilters：结局判定修复 code != 0 误判', () => {
  it('code != 0 返回 error 红色结局与短语义，绝不判为正常', () => {
    const res = describeOutcome({
      code: 20014,
      degraded_reason: null,
      empty_reason: null,
    })
    expect(res.kind).toBe('error')
    expect(res.label).toContain('20014')
    expect(res.label).toContain('额度用尽')
    expect(res.label).not.toBe('正常')
    expect(isAbnormalTrace({ code: 20014, degraded_reason: null, empty_reason: null })).toBe(true)
  })

  it('code=0 且无降级/空结果返回 ok；历史 code=null 同样按正常或降级/空结果判断', () => {
    expect(describeOutcome({ code: 0, degraded_reason: null, empty_reason: null })).toEqual({
      kind: 'ok',
      label: '正常',
    })
    expect(describeOutcome({ code: null, degraded_reason: null, empty_reason: null })).toEqual({
      kind: 'ok',
      label: '正常',
    })
    expect(
      describeOutcome({ code: 0, degraded_reason: 'keyword search failed', empty_reason: null }),
    ).toEqual({
      kind: 'degraded',
      label: '降级：keyword search failed',
    })
    expect(
      describeOutcome({ code: 0, degraded_reason: null, empty_reason: 'no_chunks_matched' }),
    ).toEqual({
      kind: 'empty',
      label: '空结果：no_chunks_matched',
    })
  })

  it('能力中文标签映射与历史 NULL 兜底', () => {
    expect(endpointLabel('retrieve')).toBe('检索')
    expect(endpointLabel('rewrite')).toBe('改写')
    expect(endpointLabel('decompose')).toBe('分解')
    expect(endpointLabel('research')).toBe('研究')
    expect(endpointLabel(null)).toBe('历史')
  })
})

describe('traceFilters：URL Query 双向同步与 trace_id 深链', () => {
  it('支持 /traces?trace_id=xxx 跳转并自动回填到搜索词 q', () => {
    const state = parseTraceFilterState({ trace_id: 'a1b2c3d4e5' }, false)
    expect(state.q).toBe('a1b2c3d4e5')
    expect(toRouteQuery(state, false)).toEqual({ q: 'a1b2c3d4e5' })
  })

  it('租户模式忽略 URL 中的 tenant_id，管理员模式完整往返同步', () => {
    const tenantState = parseTraceFilterState(
      { tenant_id: 'tenant_beta', outcome: 'error', min_latency_ms: '1000', page: '2' },
      false,
    )
    expect(tenantState.tenant_id).toBe('')
    expect(toRouteQuery(tenantState, false)).toEqual({
      outcome: 'error',
      min_latency_ms: '1000',
      page: '2',
    })

    const adminState = parseTraceFilterState(
      { tenant_id: 'tenant_beta', range: '24h', sort: 'latency_desc', rating: 'low' },
      true,
    )
    expect(adminState.tenant_id).toBe('tenant_beta')
    expect(toRouteQuery(adminState, true)).toEqual({
      range: '24h',
      tenant_id: 'tenant_beta',
      rating: 'low',
      sort: 'latency_desc',
    })
  })

  it('时间预设换算为 UTC ISO since，并产出可移除的激活条件 Chip', () => {
    const now = new Date('2026-12-02T12:00:00.000Z')
    const state = {
      ...DEFAULT_TRACE_FILTER_STATE,
      range: '24h' as const,
      outcome: 'error' as const,
      kb_id: 'kb-1',
    }
    const apiParams = toApiParams(state, false, now)
    expect(apiParams.since).toBe('2026-12-01T12:00:00.000Z')

    const chips = buildActiveChips(state, false, { kbNames: { 'kb-1': '产品手册' } })
    expect(chips.map((c) => c.label)).toEqual([
      '时间：24 小时',
      '结局：失败',
      '知识库：产品手册',
    ])
  })
})
