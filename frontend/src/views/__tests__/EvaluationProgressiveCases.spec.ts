// @vitest-environment jsdom
import { flushPromises, mount } from '@vue/test-utils'
import ElementPlus from 'element-plus'
import { afterEach, describe, expect, it, vi } from 'vitest'

import * as consoleModels from '../../services/consoleModels'
import * as evalService from '../../services/evalService'
import * as sideEvidenceService from '../../services/sideEvidenceService'
import EvaluationPage from '../EvaluationPage.vue'

function mockBaseBootstrap(): void {
  vi.spyOn(consoleModels, 'fetchModelConfigs').mockResolvedValue({ items: [], roles: {} } as never)
  vi.spyOn(evalService, 'fetchEvalDatasets').mockResolvedValue({ items: [] })
  vi.spyOn(evalService, 'fetchEvalRuns').mockResolvedValue({
    items: [
      {
        id: '20261205T173237Z-09ae2e',
        dataset_id: 'hard-distractor-v1',
        run_type: 'ladder',
        stages: ['stage0', 'stage3', 'stage5', 'stage7'],
        status: 'ok',
        config_snapshot: {},
        comparability_key: {},
        is_baseline: false,
        summary_metrics: {
          stages_detail: [
            {
              stage: 'stage7',
              summary: {
                count: 137,
                total_cases: 137,
                k: 5,
                ranking: { mrr: 0.89 },
                set_gate: {},
                delivered_volume: { avg_delivered_chars: 1200, avg_delivered_tokens: 800 },
              },
            } as never,
          ],
        },
      },
    ],
    limit: 20,
  })
  vi.spyOn(sideEvidenceService, 'fetchSideEvidenceRuns').mockResolvedValue({
    items: [
      {
        run_id: '20261205T201825Z',
        status: 'ok',
        judge_model: 'deepseek-chat',
        has_report: true,
        dataset_id: 'ragas-hard-v1',
        endpoints: ['retrieve', 'decompose', 'research'],
        summary: {
          context_precision: 0.93,
          context_recall: 0.98,
          faithfulness: 0.96,
          answer_relevancy: 0.73,
          scored: 90,
          unscored: 0,
          count: 90,
        },
      },
    ],
    limit: 10,
  })
}

const commonStubs = {
  RouterLink: { template: '<a><slot /></a>' },
  ElDrawer: {
    props: ['modelValue'],
    template: '<div v-if="modelValue" class="stub-drawer"><slot name="header" /><slot /></div>',
  },
  EvalCharts: { template: '<div class="stub-eval-charts" />' },
  RagasCharts: { template: '<div class="stub-ragas-charts" />' },
}

afterEach(() => {
  vi.restoreAllMocks()
})

describe('EvaluationPage progressive detail workbenches (ADR-0012)', () => {
  it('standard drawer: paginates L1, lazy-loads L2/L3 with cache, never falls back to S7 on error, resets override on top switch', async () => {
    mockBaseBootstrap()

    const fetchCasesSpy = vi.spyOn(evalService, 'fetchEvalRunCases').mockImplementation(
      async (_runId, params) => ({
        run_id: '20261205T173237Z-09ae2e',
        dataset_id: 'hard-distractor-v1',
        stages: ['stage0', 'stage3', 'stage5', 'stage7'],
        executed_stages: ['stage0', 'stage5', 'stage7'],
        active_stage: params?.stage ?? 'stage7',
        items: [
          {
            id: 'hq001',
            query: '跨跳计费规则是什么？',
            type: 'multi_hop',
            slice: 'bridge',
            k: 5,
            hit_at_1: 1,
            hit_at_k: 1,
            full_hit_at_k: 1,
            reciprocal_rank: 1,
            latency_ms: params?.stage === 'stage5' ? 420 : 10014,
          },
        ],
        total: 137,
        filtered_total: 137,
        page: params?.page ?? 1,
        page_size: params?.page_size ?? 20,
        type_options: ['multi_hop'],
      }),
    )

    const fetchDetailSpy = vi.spyOn(evalService, 'fetchEvalRunCaseDetail').mockImplementation(
      async (_runId, caseId, stage) => {
        if (stage === 'stage0') {
          throw new Error('HTTP 504 timeout')
        }
        return {
          run_id: '20261205T173237Z-09ae2e',
          dataset_id: 'hard-distractor-v1',
          case_id: caseId,
          stage,
          case: {
            id: caseId,
            query: '跨跳计费规则是什么？',
            type: 'multi_hop',
            latency_ms: stage === 'stage5' ? 420 : 10014,
            query_optimization:
              stage === 'stage5'
                ? { action: 'rewrite', rewritten_query: '改写后的跨跳计费问句', recall_queries: [] }
                : null,
            research:
              stage === 'stage7'
                ? { route: 'parallel', stop_reason: 'complete', plan_points: ['要点A'] }
                : null,
            returned: [{ document: 'billing_policy', start: 0, end: 20, hit_status: 'hit', excerpt: `正文-${stage}` }],
          },
          cross_stage_scores: [
            { stage: 'stage0', executed: true, hit_at_1: 0, hit_at_k: 1, full_hit_at_k: 0, reciprocal_rank: 0.5 },
            { stage: 'stage3', executed: false, hit_at_1: null, hit_at_k: null, full_hit_at_k: null, reciprocal_rank: null },
            { stage: 'stage5', executed: true, hit_at_1: 1, hit_at_k: 1, full_hit_at_k: 1, reciprocal_rank: 1 },
            { stage: 'stage7', executed: true, hit_at_1: 1, hit_at_k: 1, full_hit_at_k: 1, reciprocal_rank: 1 },
          ],
        }
      },
    )

    const wrapper = mount(EvaluationPage, {
      props: { section: 'runs' },
      global: { plugins: [ElementPlus], stubs: commonStubs },
    })
    await flushPromises()

    // 打开「明细」：只触发 L1 分页，不提前拉 L2
    const detailBtn = wrapper.findAll('button').find((b) => b.text().trim() === '明细')
    expect(detailBtn).toBeTruthy()
    await detailBtn!.trigger('click')
    await flushPromises()

    expect(fetchCasesSpy).toHaveBeenCalledTimes(1)
    expect(fetchCasesSpy.mock.calls[0][1]).toMatchObject({ page: 1, page_size: 20 })
    expect(fetchDetailSpy).toHaveBeenCalledTimes(0)
    expect(wrapper.text()).toContain('hq001')

    // 展开 hq001：触发 L2（stage7，includeCrossScores: true）
    const caseHeader = wrapper.find('.wb-case-header')
    await caseHeader.trigger('click')
    await flushPromises()
    expect(fetchDetailSpy).toHaveBeenCalledTimes(1)
    expect(fetchDetailSpy.mock.calls[0][2]).toBe('stage7')
    expect(fetchDetailSpy.mock.calls[0][3]).toMatchObject({ includeCrossScores: true })
    expect(wrapper.text()).toContain('要点A')

    // 点击未执行阶段 S3：不发请求
    const s3Row = wrapper.findAll('tbody tr').find((tr) => tr.text().includes('S3 重排'))
    expect(s3Row?.text()).toContain('未执行')
    await s3Row!.trigger('click')
    await flushPromises()
    expect(fetchDetailSpy).toHaveBeenCalledTimes(1)

    // 点击 S5：触发 L3（includeCrossScores: false），且卡片头挂「正对照 S5 查询改写」胶囊
    const s5Row = wrapper.findAll('tbody tr').find((tr) => tr.text().includes('S5 查询改写'))
    await s5Row!.trigger('click')
    await flushPromises()
    expect(fetchDetailSpy).toHaveBeenCalledTimes(2)
    expect(fetchDetailSpy.mock.calls[1][2]).toBe('stage5')
    expect(fetchDetailSpy.mock.calls[1][3]).toMatchObject({ includeCrossScores: false })
    expect(wrapper.text()).toContain('改写后的跨跳计费问句')
    expect(wrapper.text()).toContain('正对照 S5 查询改写')

    // 切回 S7：命中客户端缓存，0 新增请求
    const s7Row = wrapper.findAll('tbody tr').find((tr) => tr.text().includes('S7 受控研究'))
    await s7Row!.trigger('click')
    await flushPromises()
    expect(fetchDetailSpy).toHaveBeenCalledTimes(2)

    // 切到会失败的 S0：显示显式错误与重试按钮，绝不静默显示 S7 的「要点A」
    const s0Row = wrapper.findAll('tbody tr').find((tr) => tr.text().includes('S0 固定切块'))
    await s0Row!.trigger('click')
    await flushPromises()
    expect(fetchDetailSpy).toHaveBeenCalledTimes(3)
    expect(wrapper.text()).toContain('详情加载失败')
    expect(wrapper.text()).toContain('重试')
    expect(wrapper.text()).not.toContain('要点A')

    // 切顶部阶段条到 S5：清空局部覆写、自动收起卡片并拉取 S5 第 1 页 L1
    const topS5Btn = wrapper
      .findAll('button[role="tab"]')
      .find((b) => b.text().trim() === 'S5 查询改写')
    await topS5Btn!.trigger('click')
    await flushPromises()
    expect(fetchCasesSpy).toHaveBeenCalledTimes(2)
    expect(fetchCasesSpy.mock.calls[1][1]).toMatchObject({ stage: 'stage5', page: 1 })
    expect(wrapper.text()).not.toContain('正对照')
    expect(wrapper.text()).not.toContain('该题跨阶段演进')
  })

  it('ragas drawer: skips eager report/excerpts fetch, inlines excerpts on L2 expand, clears override on top switch', async () => {
    mockBaseBootstrap()

    const fetchL0Spy = vi.spyOn(sideEvidenceService, 'fetchSideEvidence').mockResolvedValue({
      run_id: '20261205T201825Z',
      status: 'ok',
      judge_model: 'deepseek-chat',
      has_report: true,
      endpoints: ['retrieve', 'decompose', 'research'],
      endpoints_detail: [
        { endpoint: 'retrieve', summary: { count: 90, context_precision: 0.96 }, case_count: 90 },
        { endpoint: 'research', summary: { count: 90, context_precision: 0.93 }, case_count: 90 },
      ],
      cases: [],
    })
    const fetchReportSpy = vi.spyOn(sideEvidenceService, 'fetchSideEvidenceReport').mockResolvedValue({
      run_id: '20261205T201825Z',
      report: '# report',
    })
    const fetchRagasCasesSpy = vi
      .spyOn(sideEvidenceService, 'fetchSideEvidenceCases')
      .mockImplementation(async (_runId, params) => ({
        run_id: '20261205T201825Z',
        dataset_id: 'ragas-hard-v1',
        endpoints: ['retrieve', 'decompose', 'research'],
        executed_endpoints: ['retrieve', 'research'],
        active_endpoint: params?.endpoint ?? 'research',
        items: [
          {
            id: 'ragas-hard-01',
            type: 'multi_hop',
            question: '边缘节点闪存磨损怎么处理？',
            cp: 0.9,
            cr: 1.0,
            faithfulness: 0.95,
            answer_relevancy: 0.8,
          },
        ],
        total: 90,
        filtered_total: 90,
        page: params?.page ?? 1,
        page_size: params?.page_size ?? 20,
        type_options: ['multi_hop'],
      }))
    const fetchRagasDetailSpy = vi
      .spyOn(sideEvidenceService, 'fetchSideEvidenceCaseDetail')
      .mockImplementation(async (_runId, caseId, ep) => ({
        run_id: '20261205T201825Z',
        case_id: caseId,
        endpoint: ep,
        case: {
          id: caseId,
          type: 'multi_hop',
          question: '边缘节点闪存磨损怎么处理？',
          cp: ep === 'retrieve' ? 0.5 : 0.9,
          cr: 1.0,
          response: `回答-${ep}`,
          reference: '参考答案',
          retrieval_trace: { endpoint: ep, latency_ms: 300 },
          retrieved_chunks: [{ rank: 1, chunk_id: `chk-${ep}`, document: 'edge_guide' }],
        },
        cross_endpoint_scores: [
          { endpoint: 'retrieve', executed: true, cp: 0.5, cr: 1.0 },
          { endpoint: 'decompose', executed: false, cp: null, cr: null },
          { endpoint: 'research', executed: true, cp: 0.9, cr: 1.0 },
        ],
        excerpts: { [`chk-${ep}`]: `内联正文-${ep}` },
      }))

    const wrapper = mount(EvaluationPage, {
      props: { section: 'side-evidence' },
      global: { plugins: [ElementPlus], stubs: commonStubs },
    })
    await flushPromises()

    const detailBtn = wrapper.findAll('button').find((b) => b.text().trim() === '明细')
    await detailBtn!.trigger('click')
    await flushPromises()

    expect(fetchL0Spy).toHaveBeenCalledTimes(1)
    expect(fetchRagasCasesSpy).toHaveBeenCalledTimes(1)
    expect(fetchReportSpy).toHaveBeenCalledTimes(0)
    expect(fetchRagasDetailSpy).toHaveBeenCalledTimes(0)

    // 展开 ragas-hard-01：触发 L2 并内联 excerpts
    await wrapper.find('.wb-case-header').trigger('click')
    await flushPromises()
    expect(fetchRagasDetailSpy).toHaveBeenCalledTimes(1)
    expect(fetchRagasDetailSpy.mock.calls[0][3]).toMatchObject({
      includeCrossScores: true,
      includeExcerpts: true,
    })
    expect(wrapper.text()).toContain('回答-research')

    // 题内点「普通检索」：挂「正对照 普通检索」胶囊
    const retRow = wrapper.findAll('tbody tr').find((tr) => tr.text().includes('普通检索'))
    await retRow!.trigger('click')
    await flushPromises()
    expect(fetchRagasDetailSpy).toHaveBeenCalledTimes(2)
    expect(wrapper.text()).toContain('回答-retrieve')
    expect(wrapper.text()).toContain('正对照 普通检索')

    // 切顶部接口条到「普通检索」：自动收起并清除局部覆写
    const topRetTab = wrapper
      .findAll('button[role="tab"]')
      .find((b) => b.text().trim() === '普通检索')
    await topRetTab!.trigger('click')
    await flushPromises()
    expect(fetchRagasCasesSpy).toHaveBeenCalledTimes(2)
    expect(wrapper.text()).not.toContain('正对照')
    expect(wrapper.text()).not.toContain('同题多接口对比')
  })
})
