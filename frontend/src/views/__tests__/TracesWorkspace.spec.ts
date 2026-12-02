// @vitest-environment jsdom
import { QueryClient, VueQueryPlugin } from '@tanstack/vue-query'
import { flushPromises, mount } from '@vue/test-utils'
import { defineComponent, inject, provide, reactive } from 'vue'
import { beforeEach, describe, expect, it, vi } from 'vitest'

const traceMocks = vi.hoisted(() => ({
  fetchRecentTraces: vi.fn(),
  fetchAdminRecentTraces: vi.fn(),
  fetchRuntimeInfo: vi.fn(),
  fetchWaterfall: vi.fn(),
  fetchAdminWaterfall: vi.fn(),
  fetchKbList: vi.fn(),
  fetchKeys: vi.fn(),
  fetchAccounts: vi.fn(),
  fetchObservabilityStack: vi.fn(),
}))

const routeState = vi.hoisted(() => ({
  query: {} as Record<string, string>,
  replace: vi.fn(),
  push: vi.fn(),
}))

vi.mock('../../services/traceService', async () => {
  const actual = await vi.importActual<typeof import('../../services/traceService')>(
    '../../services/traceService',
  )
  return {
    ...actual,
    fetchRecentTraces: traceMocks.fetchRecentTraces,
    fetchAdminRecentTraces: traceMocks.fetchAdminRecentTraces,
    fetchRuntimeInfo: traceMocks.fetchRuntimeInfo,
  }
})

vi.mock('../../services/consoleTraces', async () => {
  const actual = await vi.importActual<typeof import('../../services/consoleTraces')>(
    '../../services/consoleTraces',
  )
  return {
    ...actual,
    fetchWaterfall: traceMocks.fetchWaterfall,
    fetchAdminWaterfall: traceMocks.fetchAdminWaterfall,
  }
})

vi.mock('../../services/consoleKb', async () => {
  const actual = await vi.importActual<typeof import('../../services/consoleKb')>(
    '../../services/consoleKb',
  )
  return {
    ...actual,
    fetchKbList: traceMocks.fetchKbList,
  }
})

vi.mock('../../services/keyService', async () => {
  const actual = await vi.importActual<typeof import('../../services/keyService')>(
    '../../services/keyService',
  )
  return {
    ...actual,
    fetchKeys: traceMocks.fetchKeys,
  }
})

vi.mock('../../services/consoleAdmin', async () => {
  const actual = await vi.importActual<typeof import('../../services/consoleAdmin')>(
    '../../services/consoleAdmin',
  )
  return {
    ...actual,
    fetchAccounts: traceMocks.fetchAccounts,
  }
})

vi.mock('../../services/adminObservability', async () => {
  const actual = await vi.importActual<typeof import('../../services/adminObservability')>(
    '../../services/adminObservability',
  )
  return {
    ...actual,
    fetchObservabilityStack: traceMocks.fetchObservabilityStack,
  }
})

vi.mock('vue-router', () => ({
  useRoute: () => reactive({ query: routeState.query }),
  useRouter: () => ({
    replace: routeState.replace,
    push: routeState.push,
  }),
}))

import TracesWorkspace from '../../components/TracesWorkspace.vue'
import type { RecentTrace, RecentTracesPayload } from '../../services/traceService'
import OBSERVABILITY_RAW from '../admin/ObservabilityPage.vue?raw'
import TRACES_WORKSPACE_RAW from '../../components/TracesWorkspace.vue?raw'

function makeTrace(overrides: Partial<RecentTrace> = {}): RecentTrace {
  return {
    log_id: 'aaaa1111-1111-4111-8111-111111111111',
    trace_id: 'deadbeef1234567890abcdef12345678',
    created_at: '2026-12-02T08:00:00Z',
    endpoint: 'retrieve',
    code: 0,
    key_id: 'key-1',
    key_label: '生产客服',
    kb_ids: ['kb-1'],
    kb_names: ['产品手册'],
    kb_count: 1,
    top_k: 5,
    hit_count: 3,
    latency_ms: 210,
    degraded_reason: null,
    empty_reason: null,
    score: 4,
    comment: '回答覆盖完整',
    doc_versions: { 'doc-1': 2 },
    index_generations: { 'doc-1': 3 },
    meter_r: 1,
    meter_rr: 1,
    meter_llm: 0,
    ...overrides,
  }
}

function makePayload(items: RecentTrace[]): RecentTracesPayload {
  return {
    items,
    total: items.length,
    page: 1,
    page_size: 20,
    limit: 20,
    summary: {
      total: items.length,
      abnormal_count: items.filter((item) => (item.code ?? 0) !== 0 || item.degraded_reason || item.empty_reason).length,
      rated_count: items.filter((item) => item.score !== null).length,
      avg_latency_ms: items.length > 0 ? 210 : null,
    },
  }
}

const commonStubs = {
  InfoHint: {
    props: ['text', 'label'],
    template: '<button type="button" class="stub-info-hint" :data-text="text">i</button>',
  },
  StageWaterfall: {
    props: ['data'],
    template: '<div class="stub-stage-waterfall" :data-log-id="data.log_id" />',
  },
  ElCard: {
    template: '<div class="stub-card"><slot name="header" /><slot /></div>',
  },
  ElButton: {
    props: ['loading', 'size', 'link', 'type'],
    template: '<button type="button" @click="$emit(\'click\', $event)"><slot /></button>',
  },
  ElInput: {
    inheritAttrs: false,
    props: ['modelValue', 'placeholder', 'size', 'clearable'],
    emits: ['update:modelValue', 'keyup', 'clear'],
    template:
      '<input class="stub-input" :value="modelValue" :placeholder="placeholder" @input="$emit(\'update:modelValue\', $event.target.value)" />',
  },
  ElSelect: {
    inheritAttrs: false,
    props: ['modelValue', 'placeholder', 'size', 'filterable', 'allowCreate', 'clearable'],
    emits: ['update:modelValue'],
    template: '<select class="stub-select" :value="modelValue" @change="$emit(\'update:modelValue\', $event.target.value)"><slot /></select>',
  },
  ElOption: {
    props: ['value', 'label'],
    template: '<option :value="value">{{ label }}</option>',
  },
  ElPopover: {
    template: '<div class="stub-popover"><slot name="reference" /><slot /></div>',
  },
  ElPagination: {
    props: ['total', 'currentPage', 'pageSize'],
    template: '<div class="stub-pagination" :data-total="total" />',
  },
  ElDrawer: {
    props: ['modelValue', 'title'],
    template: '<div v-if="modelValue" class="stub-drawer"><h3>{{ title }}</h3><slot /></div>',
  },
  RouterLink: {
    props: ['to'],
    template: '<a><slot /></a>',
  },
  ElTable: defineComponent({
    props: {
      data: { type: Array, default: () => [] },
    },
    emits: ['row-click'],
    setup(props) {
      provide('tableData', () => props.data ?? [])
      return {}
    },
    template: `
      <div class="stub-table">
        <button
          v-for="(r, idx) in data"
          :key="idx"
          type="button"
          class="open-row-btn"
          @click="$emit('row-click', r)"
        >
          open
        </button>
        <slot />
      </div>
    `,
  }),
  ElTableColumn: defineComponent({
    setup() {
      const tableData = inject<() => unknown[]>('tableData', () => [])
      return { tableData }
    },
    template: `
      <div class="stub-col">
        <template v-for="(r, idx) in tableData()" :key="idx">
          <slot :row="r" />
        </template>
      </div>
    `,
  }),
}

beforeEach(() => {
  Object.values(traceMocks).forEach((fn) => fn.mockReset())
  routeState.query = {}
  routeState.replace.mockReset()
  routeState.push.mockReset()

  traceMocks.fetchRuntimeInfo.mockResolvedValue({
    trace_sink: 'langfuse',
    langfuse_host: 'http://localhost:3000',
    auth_enabled: true,
  })
  traceMocks.fetchObservabilityStack.mockResolvedValue({
    sink: 'langfuse',
    has_keys: true,
    langfuse_host: 'http://localhost:3000',
    stack_layer_available: true,
  })
  traceMocks.fetchKbList.mockResolvedValue({ items: [{ kb_id: 'kb-1', name: '产品手册' }], generated_at: '' })
  traceMocks.fetchKeys.mockResolvedValue([{ key_id: 'key-1', label: '生产客服', key_masked: 'rc_live_…11111' }])
  traceMocks.fetchAccounts.mockResolvedValue({
    accounts: [
      {
        account_id: 'acc-1',
        username: 'alice',
        role: 'user',
        status: 'active',
        tenant_id: 'tenant_alpha',
        tenant_name: 'Alpha Corp',
        tenant_status: 'active',
        plan: null,
      },
    ],
  })
  traceMocks.fetchWaterfall.mockResolvedValue({
    log_id: 'aaaa1111-1111-4111-8111-111111111111',
    trace_id: 'deadbeef1234567890abcdef12345678',
    enabled: true,
    source: 'jsonl',
    reason: null,
    note: null,
    latency_ms: 210,
    created_at: '2026-12-02T08:00:00Z',
    stages: [{ name: 'vector_recall', duration_ms: 50 }],
  })
  traceMocks.fetchAdminWaterfall.mockResolvedValue({
    log_id: 'bbbb1111-1111-4111-8111-111111111111',
    trace_id: 'beefdead1234567890abcdef12345678',
    enabled: true,
    source: 'jsonl',
    reason: null,
    note: null,
    latency_ms: 950,
    created_at: '2026-12-02T11:30:00Z',
    stages: [{ name: 'vector_recall', duration_ms: 80 }],
  })
})

function mountWorkspace(mode: 'tenant' | 'admin') {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  })
  return mount(TracesWorkspace, {
    props: { mode },
    global: {
      plugins: [[VueQueryPlugin, { queryClient }]],
      directives: { loading: () => {} },
      stubs: commonStubs,
    },
  })
}

describe('TracesWorkspace：租户与管理员共用检索记录工作台', () => {
  it('支持从 /retrieve 携带 ?trace_id=... 深链跳转，并自动以 q 参数查询服务端', async () => {
    routeState.query = { trace_id: 'deadbeef1234' }
    traceMocks.fetchRecentTraces.mockResolvedValue(makePayload([makeTrace()]))

    mountWorkspace('tenant')
    await flushPromises()

    expect(traceMocks.fetchRecentTraces).toHaveBeenCalledWith(
      expect.objectContaining({ q: 'deadbeef1234', page: 1, page_size: 20 }),
    )
  })

  it('将 code != 0 的记录渲染为红色错误结局徽章而非绿色正常，并在抽屉展示完整元信息与瀑布', async () => {
    const failedRow = makeTrace({
      log_id: 'aaaa2222-2222-4222-8222-222222222222',
      trace_id: 'cafe1234567890abcdef1234567890ab',
      endpoint: 'rewrite',
      code: 20014,
      hit_count: 0,
      comment: '额度超限导致失败',
      doc_versions: { 'doc-9': 4 },
      index_generations: { 'doc-9': 7 },
      meter_r: 0,
      meter_rr: 0,
      meter_llm: 1,
    })
    traceMocks.fetchRecentTraces.mockResolvedValue(makePayload([failedRow]))
    traceMocks.fetchWaterfall.mockResolvedValue({
      log_id: failedRow.log_id,
      trace_id: failedRow.trace_id,
      enabled: true,
      source: 'jsonl',
      reason: null,
      note: null,
      latency_ms: 210,
      created_at: '2026-12-02T08:00:00Z',
      stages: [],
    })

    const wrapper = mountWorkspace('tenant')

    await flushPromises()

    // 结局徽章：红色失败样式，含 20014 与 额度用尽，绝不能显示为「正常」
    const outcomeBadge = wrapper.find('[data-testid="outcome-badge"]')
    expect(outcomeBadge.exists()).toBe(true)
    expect(outcomeBadge.classes()).toContain('text-fail')
    expect(outcomeBadge.text()).toContain('20014')
    expect(outcomeBadge.text()).toContain('额度用尽')
    expect(outcomeBadge.text()).not.toContain('正常')

    // 点击行打开详情抽屉
    await wrapper.find('.open-row-btn').trigger('click')
    await flushPromises()

    const drawer = wrapper.find('.stub-drawer')
    expect(drawer.exists()).toBe(true)
    expect(drawer.text()).toContain(failedRow.trace_id)
    expect(drawer.text()).toContain(failedRow.log_id)
    expect(drawer.text()).toContain('生产客服')
    expect(drawer.text()).toContain('产品手册')
    expect(drawer.text()).toContain('额度超限导致失败')
    expect(drawer.text()).toContain('doc-9')
    expect(drawer.text()).toContain('v4')
    expect(drawer.text()).toContain('#7')
    expect(drawer.find('.stub-stage-waterfall').exists()).toBe(true)
    expect(traceMocks.fetchWaterfall).toHaveBeenCalledWith(failedRow.log_id, expect.anything())
  })

  it('管理员模式调用管理员端点并传递 tenant_id 筛选参数', async () => {
    routeState.query = { tenant_id: 'tenant_alpha', outcome: 'error' }
    traceMocks.fetchAdminRecentTraces.mockResolvedValue(
      makePayload([
        makeTrace({
          log_id: 'bbbb1111-1111-4111-8111-111111111111',
          tenant_id: 'tenant_alpha',
          tenant_name: 'Alpha Corp',
          code: 50003,
        }),
      ]),
    )

    mountWorkspace('admin')
    await flushPromises()

    expect(traceMocks.fetchAdminRecentTraces).toHaveBeenCalledWith(
      expect.objectContaining({ tenant_id: 'tenant_alpha', outcome: 'error' }),
    )
    expect(traceMocks.fetchRecentTraces).not.toHaveBeenCalled()
    expect(traceMocks.fetchObservabilityStack).toHaveBeenCalled()
  })

  it('页面去噪与观测页下钻守卫：无冗长副标题，使用 InfoHint，观测页具备 /admin/traces 下钻', () => {
    expect(TRACES_WORKSPACE_RAW).not.toContain('subtitle=')
    expect(TRACES_WORKSPACE_RAW).toContain('InfoHint')
    expect(OBSERVABILITY_RAW).not.toContain('subtitle=')
    expect(OBSERVABILITY_RAW).toContain('/admin/traces')
  })
})
