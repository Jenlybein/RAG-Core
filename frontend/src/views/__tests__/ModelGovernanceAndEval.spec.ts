// @vitest-environment jsdom
import { QueryClient, VueQueryPlugin } from '@tanstack/vue-query'
import { flushPromises, mount } from '@vue/test-utils'
import ElementPlus from 'element-plus'
import { describe, expect, it, vi } from 'vitest'

import * as consoleModels from '../../services/consoleModels'
import * as evalService from '../../services/evalService'
import * as sideEvidenceService from '../../services/sideEvidenceService'
import ModelsPage from '../admin/ModelsPage.vue'
import EvaluationPage from '../EvaluationPage.vue'

vi.mock('../../components/EvalCharts.vue', () => ({
  default: { template: '<div class="eval-charts-stub" />' },
}))
vi.mock('../../components/RagasCharts.vue', () => ({
  default: { template: '<div class="ragas-charts-stub" />' },
}))

describe('ModelsPage three-layer governance UI', () => {
  it('renders scene routing preview, model roles, and blocks deleting referenced roles', async () => {
    vi.spyOn(consoleModels, 'fetchModelConfigs').mockResolvedValue({
      items: [
        {
          id: 'cfg-fast',
          label: 'DeepSeek Fast',
          provider: 'deepseek',
          base_url: 'https://api.deepseek.com/v1',
          model: 'deepseek-chat',
          api_key: 'sk-…1234',
          roles: ['default', 'fast'],
          created_at: '2026-02-01T00:00:00Z',
          updated_at: '2026-02-01T00:00:00Z',
        },
      ],
      roles: ['default', 'fast'],
      role_bindings: [
        {
          name: 'default',
          builtin: true,
          config_id: 'cfg-fast',
          config_label: 'DeepSeek Fast',
          provider: 'deepseek',
          model: 'deepseek-chat',
          scenes: [],
        },
        {
          name: 'fast',
          builtin: false,
          config_id: 'cfg-fast',
          config_label: 'DeepSeek Fast',
          provider: 'deepseek',
          model: 'deepseek-chat',
          scenes: ['query_rewrite'],
        },
      ],
      scenes: [
        {
          scene: 'query_rewrite',
          label: '查询改写',
          description: '/rag/rewrite 意图门禁与查询规范化改写',
          role: 'fast',
          effective_role: 'fast',
          config_id: 'cfg-fast',
          config_label: 'DeepSeek Fast',
          provider: 'deepseek',
          model: 'deepseek-chat',
        },
      ],
    })

    const queryClient = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    })
    const wrapper = mount(ModelsPage, {
      global: {
        plugins: [ElementPlus, [VueQueryPlugin, { queryClient }]],
      },
    })
    await flushPromises()

    expect(wrapper.text()).toContain('业务场景路由')
    expect(wrapper.text()).toContain('模型角色')
    expect(wrapper.text()).toContain('内置 · 不可删除')
    expect(wrapper.text()).toContain('deepseek-chat')
    expect(wrapper.text()).toContain('query_rewrite')
  })
})

describe('EvaluationPage dual-track studio UI', () => {
  it('renders dual-track tabs and highlights outdated dataset runs', async () => {
    vi.spyOn(evalService, 'fetchEvalDatasets').mockResolvedValue({
      items: [
        {
          id: 'golden-v1',
          name: '黄金评测集',
          version: 'v2',
          track: 'standard',
          k: 5,
          question_count: 42,
          corpus_hash: 'abcd1234',
          dataset_fingerprint: '9988776655443322',
          source: 'custom',
        },
        {
          id: 'ragas-complex-v1',
          name: 'RAGAS 复杂语义评测集',
          version: 'v1',
          track: 'ragas',
          k: 5,
          question_count: 8,
          corpus_hash: 'abcd1234',
          dataset_fingerprint: '1122334455667788',
          source: 'builtin',
        },
      ],
    })
    vi.spyOn(evalService, 'fetchEvalRuns').mockResolvedValue({
      items: [
        {
          id: 'run-stale-1',
          dataset_id: 'golden-v1',
          dataset_version: 'v1',
          dataset_fingerprint: '0000111122223333',
          latest_dataset_version: 'v2',
          latest_dataset_fingerprint: '9988776655443322',
          dataset_outdated: true,
          run_type: 'stage',
          stages: ['stage0'],
          status: 'ok',
          config_snapshot: {},
          comparability_key: {},
          is_baseline: false,
        },
      ],
      limit: 20,
    })
    vi.spyOn(sideEvidenceService, 'fetchSideEvidenceRuns').mockResolvedValue({
      items: [
        {
          run_id: '20261205T110000Z',
          status: 'ok',
          judge_model: 'deepseek-chat',
          has_report: true,
          dataset_id: 'ragas-complex-v1',
          dataset_version: 'v1',
          dataset_fingerprint: '1122334455667788',
          endpoints: ['retrieve', 'rewrite', 'decompose', 'research'],
          summary: {
            context_precision: 0.82,
            context_recall: 0.76,
            faithfulness: 0.91,
            answer_relevancy: 0.84,
            scored: 16,
            unscored: 0,
            count: 16,
          },
        },
      ],
      limit: 10,
    })

    const stdWrapper = mount(EvaluationPage, {
      props: { section: 'runs' },
      global: {
        plugins: [ElementPlus],
      },
    })
    await flushPromises()

    expect(stdWrapper.text()).toContain('标准指标评测')
    expect(stdWrapper.text()).toContain('旧版题库')
    expect(stdWrapper.text()).toContain('总览')
    expect(stdWrapper.text()).toContain('明细')

    const ragasWrapper = mount(EvaluationPage, {
      props: { section: 'side-evidence' },
      global: {
        plugins: [ElementPlus],
        stubs: { RouterLink: { template: '<a><slot /></a>' } },
      },
    })
    await flushPromises()

    expect(ragasWrapper.text()).toContain('RAGAS 语义评测')
    expect(ragasWrapper.text()).toContain('对比接口')
    expect(ragasWrapper.text()).toContain('全选 4 接口')
    expect(ragasWrapper.text()).toContain('总览')
    expect(ragasWrapper.text()).toContain('明细')
    expect(ragasWrapper.text()).toContain('开始 RAGAS 评测')

    const dsWrapper = mount(EvaluationPage, {
      props: { section: 'datasets' },
      global: {
        plugins: [ElementPlus],
      },
    })
    await flushPromises()

    expect(dsWrapper.text()).toContain('评测集管理')
    expect(dsWrapper.text()).toContain('ragas-complex-v1')
  })
})
