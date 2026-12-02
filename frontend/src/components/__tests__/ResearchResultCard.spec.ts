// @vitest-environment jsdom
import { mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'

import ResearchResultCard from '../ResearchResultCard.vue'
import type { ResearchData } from '../../types/research'
import type { RetrievedChunk } from '../../types/retrieval'

function chunkOf(overrides: Partial<RetrievedChunk> = {}): RetrievedChunk {
  return {
    document_id: 'doc-1',
    chunk_id: 'chunk-1',
    title: '退款政策文档',
    content: '普通订单提交退款申请后，将在 3 个工作日内原路退回至支付账户。',
    score: 0.9234,
    kb_id: 'kb-1',
    vector_score: 0.89,
    bm25_score: 11.4,
    vector_rank: 1,
    bm25_rank: 1,
    rrf_score: 0.032,
    rerank_score: 0.9234,
    section_id: null,
    source_chunk_ids: [],
    expansion: null,
    heading_path: '售后 > 退款时效',
    page: 1,
    doc_version: 1,
    split_strategy: null,
    ...overrides,
  }
}

function researchDataOf(overrides: Partial<ResearchData> = {}): ResearchData {
  return {
    query: '退款一般几天到账，发票怎么处理？',
    kb_ids: ['kb-1'],
    answer: '普通订单退款一般 3 个工作日到账[E1]，大额订单需财务复核[E2]。',
    citations: [
      { text: '普通订单退款一般 3 个工作日到账', evidence_ids: ['E1'], status: 'supported' },
      { text: '大额订单需财务复核', evidence_ids: ['E2'], status: 'supported' },
    ],
    materials: [
      chunkOf({ chunk_id: 'c1', title: '退款时效说明', content: '普通订单 3 个工作日内原路退回。' }),
      chunkOf({ chunk_id: 'c2', title: '大额退款审批', content: '超过 5 万元需财务二级审批。' }),
    ],
    plan: {
      points: [
        { point_id: 'P1', text: '普通订单退款到账时间' },
        { point_id: 'P2', text: '退款后电子发票冲红流程' },
      ],
      queries: [],
    },
    rounds: { searches: 3, followup: 1 },
    coverage: {
      points: [
        { point_id: 'P1', status: 'covered' },
        { point_id: 'P2', status: 'none' },
      ],
      gaps: ['P2', 'P_MISSING'],
    },
    metadata: {
      trace_id: 'a'.repeat(32),
      stop_reason: 'max_rounds',
      evidence_state: 'partial',
      sub_search_degraded_reasons: [],
    },
    ...overrides,
  }
}

const globalStubs = {
  stubs: {
    ElTooltip: {
      template: '<span class="stub-tooltip"><slot /><span class="stub-tooltip-content"><slot name="content" /></span></span>',
    },
    InfoHint: {
      props: ['text'],
      template: '<span class="stub-info-hint" :data-text="text" />',
    },
  },
}

describe('ResearchResultCard：综合回答、引用徽章联动与缺口文案解析', () => {
  it('把 [E#] 渲染成可交互引用徽章，悬停预览对应证据，点击触发 selectEvidence', async () => {
    const wrapper = mount(ResearchResultCard, {
      props: { data: researchDataOf(), activeEvidenceId: null },
      global: globalStubs,
    })

    const chips = wrapper.findAll('[data-testid="citation-chip"]')
    expect(chips).toHaveLength(2)
    expect(chips[0].text()).toBe('E1')
    expect(chips[1].text()).toBe('E2')

    // 悬停预览插槽里包含对应材料的标题与摘录
    const previews = wrapper.findAll('.stub-tooltip-content')
    expect(previews[0].text()).toContain('退款时效说明')
    expect(previews[0].text()).toContain('3 个工作日内原路退回')
    expect(previews[1].text()).toContain('大额退款审批')

    await chips[0].trigger('mouseenter')
    expect(wrapper.emitted('hoverEvidence')?.[0]).toEqual(['E1'])
    await chips[0].trigger('mouseleave')
    expect(wrapper.emitted('hoverEvidence')?.[1]).toEqual([null])

    await chips[1].trigger('click')
    expect(wrapper.emitted('selectEvidence')?.[0]).toEqual(['E2'])
  })

  it('coverage.gaps 通过 plan.points 解析为可读要点文本，仅缺失时回退 point_id', () => {
    const wrapper = mount(ResearchResultCard, {
      props: { data: researchDataOf(), activeEvidenceId: null },
      global: globalStubs,
    })

    const gapsEl = wrapper.get('[data-testid="research-coverage-gaps"]')
    expect(gapsEl.text()).toContain('退款后电子发票冲红流程')
    expect(gapsEl.text()).not.toContain('P2')
    expect(gapsEl.text()).toContain('P_MISSING')
  })

  it('answer 为 null 时诚实提示引用块未通过校验', () => {
    const wrapper = mount(ResearchResultCard, {
      props: {
        data: researchDataOf({ answer: null, coverage: { points: [], gaps: [] } }),
        activeEvidenceId: null,
      },
      global: globalStubs,
    })

    expect(wrapper.text()).toContain('answer')
    expect(wrapper.findAll('[data-testid="citation-chip"]')).toHaveLength(0)
    expect(wrapper.find('[data-testid="research-coverage-gaps"]').exists()).toBe(false)
  })
})
