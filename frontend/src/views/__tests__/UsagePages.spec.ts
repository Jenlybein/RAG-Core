// @vitest-environment jsdom
import { QueryClient, VueQueryPlugin } from '@tanstack/vue-query'
import { flushPromises, mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'

const usageMocks = vi.hoisted(() => ({
  fetchTenantUsage: vi.fn(),
}))

const routeMocks = vi.hoisted(() => ({
  params: { keyId: 'uuid-1234-5678-90ab' } as Record<string, string>,
  push: vi.fn(),
}))

vi.mock('../../services/usageService', async () => {
  const actual = await vi.importActual<typeof import('../../services/usageService')>(
    '../../services/usageService',
  )
  return {
    ...actual,
    fetchTenantUsage: usageMocks.fetchTenantUsage,
  }
})

vi.mock('vue-router', () => ({
  useRoute: () => ({ params: routeMocks.params }),
  useRouter: () => ({ push: routeMocks.push }),
}))

import UsageMetricsBoard from '../../components/UsageMetricsBoard.vue'
import QUOTA_PANEL_RAW from '../../components/QuotaPanel.vue?raw'
import type { TenantUsageView, UsageBucket, UsageSeries } from '../../types/usage'
import USAGE_KEY_PAGE_RAW from '../UsageKeyPage.vue?raw'
import UsageKeyPage from '../UsageKeyPage.vue'
import USAGE_PAGE_RAW from '../UsagePage.vue?raw'
import ADMIN_TENANT_USAGE_RAW from '../admin/TenantUsagePage.vue?raw'
import ADMIN_USAGE_RAW from '../admin/UsagePage.vue?raw'

function makeBuckets(count: number, activeIndex?: number): UsageBucket[] {
  return Array.from({ length: count }, (_, idx) => ({
    bucket: `${String(idx).padStart(2, '0')}:00`,
    bucketStart: `2026-12-02T${String(idx).padStart(2, '0')}:00:00Z`,
    requests: idx === activeIndex ? 5 : 0,
    ok: idx === activeIndex ? 5 : 0,
    failed: 0,
    meterR: idx === activeIndex ? 5 : 0,
    meterRr: 0,
    meterLlm: 0,
    meterChunk: 0,
    p95Ms: idx === activeIndex ? 210 : null,
  }))
}

function makeSeries(overrides: { requests?: number; meterChunk?: number } = {}): UsageSeries {
  const requests = overrides.requests ?? 0
  const meterChunk = overrides.meterChunk ?? 0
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
      p95Ms: requests > 0 ? 210 : null,
      meterR: requests,
      meterRr: 0,
      meterLlm: 0,
      meterChunk,
    },
    buckets: makeBuckets(24, requests > 0 ? 8 : undefined),
  }
}

const commonStubs = {
  UsageChart: {
    props: ['buckets', 'kind', 'bucketWidth', 'height'],
    template: '<div class="stub-usage-chart" :data-kind="kind" :data-width="bucketWidth" />',
  },
  InfoHint: {
    props: ['text', 'label'],
    template: '<button type="button" class="stub-info-hint" :data-text="text">i</button>',
  },
  RouterLink: {
    props: ['to'],
    template: '<a><slot /></a>',
  },
  ElRadioGroup: { template: '<div><slot /></div>' },
  ElRadioButton: { template: '<button type="button"><slot /></button>' },
  ElButton: { template: '<button type="button"><slot /></button>' },
}

beforeEach(() => {
  usageMocks.fetchTenantUsage.mockReset()
  routeMocks.push.mockReset()
})

describe('UsageMetricsBoard：空态判定与视觉去噪', () => {
  it('即使后端补齐 24 个全 0 桶，requests=0 且 meterChunk=0 时也渲染空态而非空白零轴图', () => {
    const wrapper = mount(UsageMetricsBoard, {
      props: {
        data: makeSeries({ requests: 0, meterChunk: 0 }),
        emptyText: '这个窗口内还没有调用记录。',
      },
      global: { stubs: commonStubs },
    })

    expect(wrapper.findAll('.stub-usage-chart')).toHaveLength(0)
    expect(wrapper.text()).toContain('这个窗口内还没有调用记录。')
  })

  it('仅有切块 token 消耗而无检索请求时，四本账渲染图表而成功率图展示空态', () => {
    const wrapper = mount(UsageMetricsBoard, {
      props: {
        data: makeSeries({ requests: 0, meterChunk: 4200 }),
        emptyText: '这个窗口内还没有调用记录。',
      },
      global: { stubs: commonStubs },
    })

    const charts = wrapper.findAll('.stub-usage-chart')
    expect(charts).toHaveLength(1)
    expect(charts[0].attributes('data-kind')).toBe('stacked')
    expect(charts[0].attributes('data-width')).toBe('1h')
  })

  it('已移除大段冗余解释文案，必要口径收进 InfoHint', () => {
    const wrapper = mount(UsageMetricsBoard, {
      props: {
        data: makeSeries({ requests: 5, meterChunk: 0 }),
      },
      global: { stubs: commonStubs },
    })

    const text = wrapper.text()
    for (const verbose of [
      '分母只算结局已知的请求',
      '中位响应延迟',
      '两者量纲不同，不合并',
      '无样本桶自动断线',
      '左轴成功率（%），右轴 P95（ms）',
    ]) {
      expect(text).not.toContain(verbose)
    }
    expect(wrapper.findAll('.stub-info-hint').length).toBeGreaterThanOrEqual(3)
    expect(wrapper.findAll('.stub-usage-chart')).toHaveLength(2)
  })
})

describe('UsageKeyPage：单 Key 标题读取后端返回的 key 元信息', () => {
  it('keys 为空数组时从 data.key 展示真实 Key 名称与脱敏尾号，而非截断 UUID', async () => {
    const response: TenantUsageView = {
      ...makeSeries({ requests: 5 }),
      key: {
        keyId: 'uuid-1234-5678-90ab',
        label: '生产客服',
        masked: 'rc_live_…4f3a2',
        deleted: false,
      },
      keys: [],
    }
    usageMocks.fetchTenantUsage.mockResolvedValue(response)

    const queryClient = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    })

    const wrapper = mount(UsageKeyPage, {
      global: {
        plugins: [[VueQueryPlugin, { queryClient }]],
        stubs: commonStubs,
      },
    })

    await flushPromises()

    expect(wrapper.text()).toContain('生产客服')
    expect(wrapper.text()).toContain('rc_live_…4f3a2')
    expect(wrapper.text()).not.toContain('uuid-123…')
    expect(wrapper.text()).not.toContain('单把 API Key 的调用量、成功率与延迟趋势')
  })
})

describe('四张用量页与 QuotaPanel：去噪、InfoHint 与空态一致性守卫', () => {
  it('租户用量页与单 Key 页移除冗余副标题与点击提示', () => {
    expect(USAGE_PAGE_RAW).not.toContain(
      '当前租户的调用次数、成功率、四本账趋势与各把 API Key 消耗分布',
    )
    expect(USAGE_PAGE_RAW).not.toContain('点击任意行下钻查看单把 Key 的趋势')
    expect(USAGE_KEY_PAGE_RAW).not.toContain('单把 API Key 的调用量、成功率与延迟趋势')
  })

  it('QuotaPanel 将 UTC 换天说明收进 InfoHint', () => {
    expect(QUOTA_PANEL_RAW).toContain('InfoHint')
  })

  it('管理员站点用量页与单租户用量页移除冗余副标题、接入 InfoHint 并修复空态判定', () => {
    for (const raw of [ADMIN_USAGE_RAW, ADMIN_TENANT_USAGE_RAW]) {
      expect(raw).not.toContain('subtitle=')
      expect(raw).toContain('InfoHint')
      expect(raw).toContain('hasUsageActivity')
      expect(raw).not.toContain('buckets.length ?? 0) === 0')
      expect(raw).toContain(':bucket-width=')
    }
    expect(ADMIN_USAGE_RAW).not.toContain('点击任意一行下钻查看租户明细')
  })
})
