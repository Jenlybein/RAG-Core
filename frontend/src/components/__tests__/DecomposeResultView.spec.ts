// @vitest-environment jsdom
import { mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'

import DecomposeResultView from '../DecomposeResultView.vue'
import type { DecomposeData, RetrievedChunk } from '../../types/retrieval'

function makeChunk(id: string, overrides: Partial<RetrievedChunk> = {}): RetrievedChunk {
  return {
    document_id: `doc-${id}`,
    chunk_id: id,
    title: `标题-${id}`,
    content: `${id} 正文内容`,
    score: 0.91,
    kb_id: 'kb-1',
    vector_score: 0.88,
    bm25_score: 12.3,
    vector_rank: 1,
    bm25_rank: 2,
    rrf_score: 0.03,
    rerank_score: 0.91,
    section_id: `sec-${id}`,
    source_chunk_ids: [id],
    expansion: 'parent',
    heading_path: `章节 > ${id}`,
    page: 1,
    doc_version: 1,
    split_strategy: 'structure',
    ...overrides,
  }
}

function makeDecomposeData(overrides: Partial<DecomposeData> = {}): DecomposeData {
  return {
    query: '对比方案 A 与方案 B 的价格',
    kb_ids: ['kb-1'],
    action: 'decompose',
    sub_results: [
      {
        sub_query: '方案 A 价格',
        chunks: [makeChunk('c-a1'), makeChunk('c-shared')],
        degraded_reason: null,
      },
      {
        sub_query: '方案 B 价格',
        chunks: [makeChunk('c-shared'), makeChunk('c-b1')],
        degraded_reason: 'keyword search failed',
      },
    ],
    retrieved_chunks: [
      makeChunk('c-a1', { matched_queries: ['方案 A 价格'] }),
      makeChunk('c-shared', { matched_queries: ['方案 A 价格', '方案 B 价格'] }),
      makeChunk('c-b1', { matched_queries: ['方案 B 价格'] }),
    ],
    metadata: {
      mode: 'hybrid',
      top_k: 5,
      decompose_max_sub_queries: 4,
      decompose_per_sub_top_k: 3,
      vector_store: 'pgvector',
      trace_id: 'a'.repeat(32),
      retrieval: {
        mode: 'hybrid',
        degraded: true,
        degraded_reason: 'keyword search failed',
        empty_reason: null,
        rerank: { applied: true, calls: 2, per_sub_query: true },
        decomposition: {
          action: 'decompose',
          queries: ['方案 A 价格', '方案 B 价格'],
        },
      },
    },
    ...overrides,
  }
}

describe('DecomposeResultView', () => {
  it('decompose 态展示动作与生效参数徽章，默认按子问题分组渲染且标注单子查询降级', () => {
    const wrapper = mount(DecomposeResultView, {
      props: { data: makeDecomposeData() },
    })

    const text = wrapper.text()
    expect(text).toContain('已分解为 2 个子问题')
    expect(text).toContain('max_sub_queries=4')
    expect(text).toContain('per_sub_top_k=3')
    expect(text).toContain('方案 A 价格')
    expect(text).toContain('方案 B 价格')
    expect(text).toContain('keyword search failed')
    expect(wrapper.findAll('[data-testid="sub-query-group"]')).toHaveLength(2)
    expect(wrapper.find('[data-testid="merged-chunk-list"]').exists()).toBe(false)
  })

  it('点击切换到「合并去重列表」视图，展示全局去重切片与 matched_queries 标签', async () => {
    const wrapper = mount(DecomposeResultView, {
      props: { data: makeDecomposeData() },
    })

    await wrapper.get('[data-testid="view-mode-merged"]').trigger('click')

    expect(wrapper.find('[data-testid="merged-chunk-list"]').exists()).toBe(true)
    expect(wrapper.findAll('[data-testid="sub-query-group"]')).toHaveLength(0)
    const mergedText = wrapper.get('[data-testid="merged-chunk-list"]').text()
    expect(mergedText).toContain('c-a1 正文内容')
    expect(mergedText).toContain('c-shared 正文内容')
    expect(mergedText).toContain('c-b1 正文内容')
    expect(mergedText).toContain('方案 A 价格')
    expect(mergedText).toContain('方案 B 价格')

    await wrapper.get('[data-testid="view-mode-grouped"]').trigger('click')
    expect(wrapper.findAll('[data-testid="sub-query-group"]')).toHaveLength(2)
  })

  it('direct 快路径展示直查徽章与生效 top_k', () => {
    const directData = makeDecomposeData({
      query: '退款多久到账',
      action: 'direct',
      sub_results: [
        {
          sub_query: '退款多久到账',
          chunks: [makeChunk('c-1')],
          degraded_reason: null,
        },
      ],
      retrieved_chunks: [makeChunk('c-1')],
    })

    const wrapper = mount(DecomposeResultView, {
      props: { data: directData },
    })

    const text = wrapper.text()
    expect(text).toContain('direct')
    expect(text).toContain('top_k=5')
    expect(wrapper.findAll('[data-testid="sub-query-group"]')).toHaveLength(1)
  })

  it('retrieved_chunks 为空时仍展示动作/参数徽章与各子查询的降级原因', () => {
    const emptyDecompose = makeDecomposeData({
      action: 'decompose',
      sub_results: [
        {
          sub_query: '方案 A 价格',
          chunks: [],
          degraded_reason: 'keyword search failed',
        },
        {
          sub_query: '方案 B 价格',
          chunks: [],
          degraded_reason: null,
        },
      ],
      retrieved_chunks: [],
    })

    const wrapper = mount(DecomposeResultView, {
      props: { data: emptyDecompose },
    })

    const text = wrapper.text()
    expect(text).toContain('已分解为 2 个子问题')
    expect(text).toContain('max_sub_queries=4')
    expect(text).toContain('per_sub_top_k=3')
    expect(text).toContain('keyword search failed')
    expect(text).toContain('该子问题未命中切片。')
    expect(wrapper.findAll('[data-testid="sub-query-group"]')).toHaveLength(2)
  })
})
