// @vitest-environment jsdom
import { mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'

import EvalPipelineTrace from '../EvalPipelineTrace.vue'
import RagasJudgeBreakdown from '../RagasJudgeBreakdown.vue'

describe('EvalPipelineTrace：改写 / 分解 / 多跳研究细粒度链路展示', () => {
  it('展示查询改写原句与改写句对照以及双路召回查询', () => {
    const wrapper = mount(EvalPipelineTrace, {
      props: {
        mode: 'rewrite',
        originalQuery: '退款多久到账呀',
        rewrite: {
          action: 'rewrite',
          rewritten_query: 'Pro 会员退款审核与原路退回时限',
          recall_queries: ['退款多久到账呀', 'Pro 会员退款审核与原路退回时限'],
          rerank: true,
          latency_ms: 420,
        },
      },
    })
    expect(wrapper.text()).toContain('语义重写 (rewrite)')
    expect(wrapper.text()).toContain('退款多久到账呀')
    expect(wrapper.text()).toContain('Pro 会员退款审核与原路退回时限')
    expect(wrapper.text()).toContain('2 路 RRF 融合')
  })

  it('展示分解模式的每个子问题及各自召回片段，并可展开正文', async () => {
    const wrapper = mount(EvalPipelineTrace, {
      props: {
        mode: 'decompose',
        originalQuery: '对比 SLA 与退款规则',
        decompose: {
          action: 'decompose',
          sub_queries: ['SLA 赔付比例', '退款时限规则'],
          sub_results: [
            {
              sub_query: 'SLA 赔付比例',
              chunks: [
                {
                  rank: 1,
                  chunk_id: 'c-1',
                  document: 'sla_policy',
                  heading_path: '## 赔付比例',
                  score: 0.912,
                  hit_status: 'hit',
                },
              ],
            },
            {
              sub_query: '退款时限规则',
              chunks: [
                {
                  rank: 1,
                  chunk_id: 'c-2',
                  document: 'refund_policy',
                  heading_path: '## 7天无理由',
                  score: 0.884,
                  hit_status: 'hit',
                },
              ],
            },
          ],
        },
        excerptsMap: {
          'c-1': 'SLA 低于 99.9% 时按 10% 返还月费。',
          'c-2': '签收 7 天内支持原路退款。',
        },
      },
    })
    expect(wrapper.text()).toContain('SLA 赔付比例')
    expect(wrapper.text()).toContain('sla_policy')
    expect(wrapper.text()).toContain('退款时限规则')
    expect(wrapper.text()).toContain('refund_policy')
    // 点击第一条子问题片段展开正文
    const chunkBtn = wrapper.findAll('button').find((b) => b.text().includes('sla_policy'))
    expect(chunkBtn).toBeDefined()
    await chunkBtn!.trigger('click')
    expect(wrapper.text()).toContain('SLA 低于 99.9% 时按 10% 返还月费。')
  })

  it('展示受控研究多跳时间轴、桥接事实与可点击引用块', async () => {
    const wrapper = mount(EvalPipelineTrace, {
      props: {
        mode: 'research',
        originalQuery: 'P0 事故复盘中主因对应的组件超时阈值是多少？',
        research: {
          route: 'multihop',
          evidence_state: 'complete',
          stop_reason: 'evidence_complete',
          searches: 3,
          followup_rounds: 1,
          model_calls: 4,
          plan_points_detail: [
            { point_id: 'A1', text: '确定 P0 事故主因涉及的核心组件', depends_on: [] },
            { point_id: 'A2', text: '查询该组件的超时阈值', depends_on: ['A1'] },
          ],
          hops: [
            {
              step: 'search',
              round: 1,
              added_count: 2,
              queries: [
                {
                  point_id: 'A1',
                  query: 'P0 事故复盘主因组件',
                  chunks: [{ rank: 1, chunk_id: 'ch-p0', document: 'incident_p0', score: 0.95 }],
                },
              ],
            },
            {
              step: 'judge',
              round: 1,
              coverage: [
                {
                  point_id: 'A1',
                  status: 'supported',
                  evidence_ids: ['E1'],
                  bridge_fact: '主因组件为 Gateway-Proxy',
                },
                { point_id: 'A2', status: 'none', evidence_ids: [] },
              ],
              gaps: ['A2'],
              proposed_queries: [
                { point_id: 'A2', query: 'Gateway-Proxy 超时阈值', reason: 'bridge_hop' },
              ],
            },
            {
              step: 'followup',
              round: 2,
              added_count: 1,
              queries: [
                {
                  point_id: 'A2',
                  query: 'Gateway-Proxy 超时阈值',
                  reason: 'bridge_hop',
                  chunks: [{ rank: 1, chunk_id: 'ch-gw', document: 'gateway_cfg', score: 0.93 }],
                },
              ],
            },
          ],
          answer: 'P0 事故主因组件为 Gateway-Proxy [E1]，其超时阈值为 3000ms [E2]。',
          citations: [
            { text: '主因组件为 Gateway-Proxy', evidence_ids: ['E1'], status: 'supported' },
          ],
        },
      },
    })
    expect(wrapper.text()).toContain('依赖多跳推理 (multihop)')
    expect(wrapper.text()).toContain('依赖 A1')
    expect(wrapper.text()).toContain('主因组件为 Gateway-Proxy')
    expect(wrapper.text()).toContain('桥接多跳')
    expect(wrapper.text()).toContain('gateway_cfg')

    const e1Btn = wrapper.findAll('button').find((b) => b.text().trim() === 'E1')
    expect(e1Btn).toBeDefined()
    await e1Btn!.trigger('click')
    expect(wrapper.emitted('focus-evidence')).toEqual([[0]])
  })
})

describe('RagasJudgeBreakdown：四维模型裁判判断理由面板', () => {
  it('支持切换 CP / CR / Faithfulness / Relevancy 并完整呈现裁判理由', async () => {
    const wrapper = mount(RagasJudgeBreakdown, {
      props: {
        cp: 1.0,
        cr: 0.5,
        faithfulness: 1.0,
        answerRelevancy: 0.89,
        retrievedChunks: [
          { rank: 1, chunk_id: 'c1', document: 'support_refund', heading_path: '## 退款时限' },
        ],
        excerptsMap: { c1: '7天内可全额退款。' },
        judgeDetails: {
          context_precision: [
            { rank: 1, verdict: 1, reason: '该切片直接说明了 7 天内可全额退款的核心规则。' },
          ],
          context_recall: [
            { statement: '7 天内可全额退款', attributed: 1, reason: '上下文明确提及 7 天内全额退。' },
            { statement: '专票需退回纸质发票', attributed: 0, reason: '召回片段未包含专票规则。' },
          ],
          faithfulness: [
            { statement: '7 天内可全额退款', verdict: 1, reason: '与切片原文完全一致。' },
          ],
          answer_relevancy: {
            all_noncommittal: false,
            generated_questions: [
              { question: '多少天内可以全额退款？', noncommittal: false, similarity: 0.891 },
            ],
          },
        },
      },
    })

    // 默认 CP 面板
    expect(wrapper.text()).toContain('该切片直接说明了 7 天内可全额退款的核心规则。')

    // 切换 CR
    const crTab = wrapper.findAll('button[role="tab"]').find((b) => b.text().includes('召回率 CR'))
    await crTab!.trigger('click')
    expect(wrapper.text()).toContain('召回片段未包含专票规则。')

    // 切换 Faithfulness
    const faithTab = wrapper.findAll('button[role="tab"]').find((b) => b.text().includes('忠实度 Faith'))
    await faithTab!.trigger('click')
    expect(wrapper.text()).toContain('与切片原文完全一致。')

    // 切换 Relevancy
    const relTab = wrapper.findAll('button[role="tab"]').find((b) => b.text().includes('相关性 Rel'))
    await relTab!.trigger('click')
    expect(wrapper.text()).toContain('多少天内可以全额退款？')
    expect(wrapper.text()).toContain('89.1%')
  })
})
