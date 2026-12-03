// @vitest-environment jsdom
import { QueryClient, VueQueryPlugin } from '@tanstack/vue-query'
import { flushPromises, mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { reactive } from 'vue'

const settingsMocks = vi.hoisted(() => ({
  fetchSettings: vi.fn(),
  updateSettings: vi.fn(),
}))

const messageMocks = vi.hoisted(() => ({
  info: vi.fn(),
  warning: vi.fn(),
  error: vi.fn(),
  success: vi.fn(),
}))

const routeState = reactive<{ params: Record<string, string | undefined> }>({
  params: { section: 'retrieval' },
})

vi.mock('vue-router', () => ({
  useRoute: () => routeState,
}))

vi.mock('element-plus', async () => {
  const actual = await vi.importActual<typeof import('element-plus')>('element-plus')
  return {
    ...actual,
    ElMessage: messageMocks,
  }
})

vi.mock('../../services/consoleSettings', async () => {
  const actual = await vi.importActual<typeof import('../../services/consoleSettings')>(
    '../../services/consoleSettings',
  )
  return {
    ...actual,
    fetchSettings: settingsMocks.fetchSettings,
    updateSettings: settingsMocks.updateSettings,
  }
})

import type { SettingRow, SettingsListData } from '../../types/runtimeSettings'
import RetrievalPage from '../admin/RetrievalPage.vue'

function makeRow(key: string, overrides: Partial<SettingRow> = {}): SettingRow {
  return {
    key,
    tier: 'hot',
    editable: true,
    value: 'val',
    source: 'env',
    invalid: false,
    why: `白名单说明：${key}`,
    invalid_reason: null,
    minimum: null,
    maximum: null,
    ...overrides,
  }
}

function makeFixture(): SettingsListData {
  const rows: SettingRow[] = [
    // retrieval
    makeRow('RETRIEVAL_MODE', { value: 'hybrid' }),
    makeRow('TOP_K', { value: 5, minimum: 1 }),
    makeRow('HYBRID_RECALL_TOP_K', { value: 20, minimum: 1 }),
    makeRow('RRF_K', { value: 60, minimum: 1, maximum: 500 }),
    makeRow('KEYWORD_SEARCH_TIMEOUT_S', { value: 2.0, minimum: 0.1, maximum: 30 }),
    makeRow('KEYWORD_SEARCH_PROVIDER', { tier: 'restart', value: 'elasticsearch' }),
    // query
    makeRow('QUERY_REWRITE_ENABLED', { value: false }),
    makeRow('DECOMPOSE_TIMEOUT_MS', { value: 8000, minimum: 500, maximum: 60000 }),
    makeRow('model.role.default', { value: 'cfg-prod-1', source: 'db' }),
    // rerank
    makeRow('RERANK_ENABLED', { value: true, source: 'db' }),
    makeRow('RERANK_MAX_CANDIDATES', { value: 20, minimum: 1 }),
    makeRow('RERANK_API_KEY', { tier: 'locked', editable: false, value: 'sk-***1234' }),
    // research
    makeRow('RESEARCH_FINALIZER_TIMEOUT_SECONDS', { value: 45, minimum: 10, maximum: 180 }),
    makeRow('RESEARCH_DECIDER_MAX_MATERIAL_CHARS', {
      value: 20000,
      minimum: 4000,
      maximum: 100000,
    }),
    makeRow('RESEARCH_DECIDER_MAX_ITEM_CHARS', { value: 1500, minimum: 300, maximum: 10000 }),
    // runtime
    makeRow('WORKER_SLOTS', { tier: 'restart', value: 4, minimum: 1, maximum: 64 }),
    makeRow('TENANT_MAX_CONCURRENT_INDEX', { tier: 'restart', value: 2, minimum: 1, maximum: 64 }),
    makeRow('SIDE_EVIDENCE_CONCURRENCY', { value: 4, minimum: 1, maximum: 16 }),
    makeRow('RETENTION_DOCUMENT_VERSIONS', { value: 5, minimum: 1, maximum: 20 }),
    makeRow('RETENTION_INDEX_GENERATIONS', { value: 2, minimum: 1, maximum: 10 }),
    makeRow('RETENTION_USAGE_EVENTS_DAYS', { value: 90, minimum: 7, maximum: 365 }),
    // infra
    makeRow('APP_ENV', { tier: 'locked', editable: false, value: 'production' }),
    makeRow('AUTH_ENABLED', { tier: 'locked', editable: false, value: true }),
  ]

  return {
    groups: [
      {
        tier: 'locked',
        title: '不可迁移 · 只读展示',
        editable: false,
        settings: rows.filter((r) => r.tier === 'locked'),
      },
      {
        tier: 'restart',
        title: '可迁但需重启 + 重建',
        editable: true,
        settings: rows.filter((r) => r.tier === 'restart'),
      },
      {
        tier: 'hot',
        title: '可迁移 · 热生效',
        editable: true,
        settings: rows.filter((r) => r.tier === 'hot'),
      },
    ],
    cache_ttl_seconds: 30,
    embedding_batch: { model: 'qwen3.7-text-embedding', limit: 20 },
  }
}

const stubs = {
  ElButton: {
    props: ['loading', 'disabled', 'type', 'size'],
    emits: ['click'],
    template:
      '<button type="button" :disabled="disabled" @click="$emit(\'click\')"><slot /></button>',
  },
  ElInput: {
    props: ['modelValue', 'placeholder', 'size', 'clearable'],
    emits: ['update:modelValue'],
    template:
      '<input class="stub-el-input" :value="modelValue" :placeholder="placeholder" @input="$emit(\'update:modelValue\', $event.target.value)" />',
  },
  ElInputNumber: {
    props: ['modelValue', 'min', 'max', 'step'],
    emits: ['update:modelValue'],
    template:
      '<input class="stub-el-input-number" type="number" :value="modelValue" @input="$emit(\'update:modelValue\', Number($event.target.value))" />',
  },
  ElSwitch: {
    props: ['modelValue'],
    emits: ['update:modelValue'],
    template:
      '<button type="button" class="stub-el-switch" :data-checked="String(modelValue)" @click="$emit(\'update:modelValue\', !modelValue)">toggle</button>',
  },
  ElSelect: {
    props: ['modelValue'],
    emits: ['update:modelValue'],
    template: '<div class="stub-el-select"><slot /></div>',
  },
  ElOption: {
    props: ['value', 'label'],
    template: '<div class="stub-el-option">{{ label }}</div>',
  },
}

function mountPage(section?: string) {
  routeState.params.section = section
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  })
  return mount(RetrievalPage, {
    global: {
      plugins: [[VueQueryPlugin, { queryClient }]],
      stubs,
    },
  })
}

beforeEach(() => {
  settingsMocks.fetchSettings.mockReset()
  settingsMocks.updateSettings.mockReset()
  messageMocks.info.mockReset()
  messageMocks.warning.mockReset()
  messageMocks.error.mockReset()
  messageMocks.success.mockReset()
  settingsMocks.fetchSettings.mockResolvedValue(makeFixture())
})

describe('RetrievalPage：7 能力子页分组、筛选、单行还原与试算保存', () => {
  it('按路由 section 过滤并渲染对应的语义卡片与中文标题', async () => {
    const wrapper = mountPage('rerank')
    await flushPromises()

    expect(wrapper.text()).toContain('重排 Rerank')
    expect(wrapper.findAll('[data-card-id]').map((el) => el.attributes('data-card-id'))).toEqual([
      'rerank-endpoint',
      'rerank-budget',
    ])
    expect(wrapper.find('[data-setting-key="RERANK_ENABLED"]').exists()).toBe(true)
    expect(wrapper.find('[data-setting-key="RERANK_MAX_CANDIDATES"]').exists()).toBe(true)
    expect(wrapper.find('[data-setting-key="TOP_K"]').exists()).toBe(false)
    expect(wrapper.find('[data-setting-key="APP_ENV"]').exists()).toBe(false)
    expect(wrapper.find('[data-card-id="research-policy-bounds"]').exists()).toBe(false)
  })

  it('受控研究子页渲染 2 张参数卡片并在底部展示只读「租户预算硬边界参考」卡片', async () => {
    const wrapper = mountPage('research')
    await flushPromises()

    expect(wrapper.text()).toContain('受控研究 Research')
    expect(wrapper.findAll('[data-card-id]').map((el) => el.attributes('data-card-id'))).toEqual([
      'research-finalizer',
      'research-decider',
      'research-policy-bounds',
    ])
    expect(wrapper.find('[data-setting-key="RESEARCH_FINALIZER_TIMEOUT_SECONDS"]').exists()).toBe(
      true,
    )
    expect(wrapper.find('[data-setting-key="RESEARCH_DECIDER_MAX_MATERIAL_CHARS"]').exists()).toBe(
      true,
    )
    expect(wrapper.find('[data-setting-key="RESEARCH_DECIDER_MAX_ITEM_CHARS"]').exists()).toBe(true)

    const boundsCard = wrapper.find('[data-card-id="research-policy-bounds"]')
    expect(boundsCard.exists()).toBe(true)
    expect(boundsCard.text()).toContain('租户预算硬边界参考（KeyPolicy 安全护栏）')
    expect(boundsCard.findAll('[data-bound-key]').map((el) => el.attributes('data-bound-key'))).toEqual([
      'research_max_points',
      'research_max_first_round_queries',
      'research_max_followup_rounds',
      'research_max_followup_queries',
      'research_max_model_calls',
      'research_stage_budget_seconds',
    ])
    expect(boundsCard.text()).toContain('1 ~ 6')
    expect(boundsCard.text()).toContain('15 ~ 180s')
  })

  it('受控研究子页支持修改超时参数并走试算后落库', async () => {
    settingsMocks.updateSettings
      .mockResolvedValueOnce({
        dry_run: true,
        updated: [],
        hot: ['RESEARCH_FINALIZER_TIMEOUT_SECONDS'],
        restart: [],
        before: { RESEARCH_FINALIZER_TIMEOUT_SECONDS: 45 },
        after: { RESEARCH_FINALIZER_TIMEOUT_SECONDS: 60 },
        impact: {
          quality_degraded: { count: 0, sample: [] },
          keyword_channel_lost: { count: 0, sample: [] },
        },
        note: '试算未保存',
      })
      .mockResolvedValueOnce({
        dry_run: false,
        updated: ['RESEARCH_FINALIZER_TIMEOUT_SECONDS'],
        hot: ['RESEARCH_FINALIZER_TIMEOUT_SECONDS'],
        restart: [],
        before: { RESEARCH_FINALIZER_TIMEOUT_SECONDS: 45 },
        after: { RESEARCH_FINALIZER_TIMEOUT_SECONDS: 60 },
        impact: null,
        note: '已推送',
      })

    const wrapper = mountPage('research')
    await flushPromises()

    const timeoutInput = wrapper.find(
      '[data-setting-key="RESEARCH_FINALIZER_TIMEOUT_SECONDS"] input.stub-el-input-number',
    )
    await timeoutInput.setValue('60')

    expect(wrapper.text()).toContain('已修改 1 项配置')
    const saveBtn = wrapper.findAll('button').find((b) => b.text().includes('预估并保存'))
    expect(saveBtn).toBeDefined()
    await saveBtn!.trigger('click')
    await flushPromises()

    expect(settingsMocks.updateSettings).toHaveBeenNthCalledWith(
      1,
      { RESEARCH_FINALIZER_TIMEOUT_SECONDS: 60 },
      true,
    )
    expect(settingsMocks.updateSettings).toHaveBeenNthCalledWith(
      2,
      { RESEARCH_FINALIZER_TIMEOUT_SECONDS: 60 },
      false,
    )
    expect(messageMocks.success).toHaveBeenCalledTimes(1)
  })

  it('未传或传入未知 section 时默认渲染「基础召回」子页', async () => {
    const wrapper = mountPage(undefined)
    await flushPromises()

    expect(wrapper.text()).toContain('基础召回')
    expect(wrapper.find('[data-card-id="retrieval-hybrid"]').exists()).toBe(true)
    expect(wrapper.find('[data-setting-key="RETRIEVAL_MODE"]').exists()).toBe(true)
    expect(wrapper.find('[data-setting-key="KEYWORD_SEARCH_TIMEOUT_S"]').exists()).toBe(true)
  })

  it('支持单行修改、显示脏态保存条与单行「还原」撤销', async () => {
    const wrapper = mountPage('retrieval')
    await flushPromises()

    // 切换分段选择器 RETRIEVAL_MODE -> vector
    const modeRow = wrapper.find('[data-setting-key="RETRIEVAL_MODE"]')
    const vectorBtn = modeRow.findAll('button').find((b) => b.text() === '向量')
    expect(vectorBtn).toBeDefined()
    await vectorBtn!.trigger('click')

    expect(wrapper.text()).toContain('已修改 1 项配置')
    const resetBtn = wrapper.find('[data-reset-key="RETRIEVAL_MODE"]')
    expect(resetBtn.exists()).toBe(true)
    expect(resetBtn.text()).toBe('还原')

    await resetBtn.trigger('click')
    expect(wrapper.text()).not.toContain('已修改 1 项配置')
  })

  it('角色指针行（source=db）提供「恢复默认」按钮以清空指向回落 .env', async () => {
    const wrapper = mountPage('query')
    await flushPromises()

    const resetBtn = wrapper.find('[data-reset-key="model.role.default"]')
    expect(resetBtn.exists()).toBe(true)
    expect(resetBtn.text()).toBe('恢复默认')

    await resetBtn.trigger('click')
    expect(wrapper.text()).toContain('已修改 1 项配置')
  })

  it('点击「预估并保存」先发 dry_run=true 试算，无影响时直接 dry_run=false 落库', async () => {
    settingsMocks.updateSettings
      .mockResolvedValueOnce({
        dry_run: true,
        updated: [],
        hot: ['TOP_K'],
        restart: [],
        before: { TOP_K: 5 },
        after: { TOP_K: 8 },
        impact: {
          quality_degraded: { count: 0, sample: [] },
          keyword_channel_lost: { count: 0, sample: [] },
        },
        note: '试算未保存',
      })
      .mockResolvedValueOnce({
        dry_run: false,
        updated: ['TOP_K'],
        hot: ['TOP_K'],
        restart: [],
        before: { TOP_K: 5 },
        after: { TOP_K: 8 },
        impact: null,
        note: '已推送',
      })

    const wrapper = mountPage('retrieval')
    await flushPromises()

    const topKInput = wrapper.find('[data-setting-key="TOP_K"] input.stub-el-input-number')
    await topKInput.setValue('8')

    const saveBtn = wrapper.findAll('button').find((b) => b.text().includes('预估并保存'))
    expect(saveBtn).toBeDefined()
    await saveBtn!.trigger('click')
    await flushPromises()

    expect(settingsMocks.updateSettings).toHaveBeenNthCalledWith(1, { TOP_K: 8 }, true)
    expect(settingsMocks.updateSettings).toHaveBeenNthCalledWith(2, { TOP_K: 8 }, false)
    expect(messageMocks.success).toHaveBeenCalledTimes(1)
  })

  it('跨键校验拦截 TENANT_MAX_CONCURRENT_INDEX > WORKER_SLOTS，不发送 PATCH', async () => {
    const wrapper = mountPage('runtime')
    await flushPromises()

    const tenantInput = wrapper.find(
      '[data-setting-key="TENANT_MAX_CONCURRENT_INDEX"] input.stub-el-input-number',
    )
    await tenantInput.setValue('6')

    const saveBtn = wrapper.findAll('button').find((b) => b.text().includes('预估并保存'))
    expect(saveBtn).toBeDefined()
    await saveBtn!.trigger('click')
    await flushPromises()

    expect(settingsMocks.updateSettings).not.toHaveBeenCalled()
    expect(messageMocks.warning).toHaveBeenCalledWith(expect.stringContaining('不能超过'))
  })
})
