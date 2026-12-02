import { describe, expect, it } from 'vitest'

import type { ResearchCoverage, ResearchPlan } from '../../types/research'
import type { RetrieveData } from '../../types/retrieval'
import {
  extractRewriteSummary,
  maskApiKey,
  parseAnswerSegments,
  resolveCoverageGaps,
} from '../retrieveView'

function retrieveDataOf(queryOptimization?: unknown): RetrieveData {
  return {
    query: '退款啥时候到账啊',
    kb_ids: ['kb-1'],
    retrieved_chunks: [],
    metadata: {
      mode: 'hybrid',
      top_k: 5,
      vector_store: 'pgvector',
      trace_id: 'a1b2c3d4e5f6a7b8c9d0e1f2a3b4c5d6',
      retrieval: {
        mode: 'hybrid',
        degraded: false,
        degraded_reason: null,
        empty_reason: null,
        rerank: null,
        ...(queryOptimization !== undefined ? { query_optimization: queryOptimization as never } : {}),
      },
    },
  }
}

describe('maskApiKey：顶栏状态胶囊脱敏', () => {
  it('标准 rc_live_ Key 仅暴露前缀与前 4 位标识，绝不泄露密钥尾段', () => {
    const masked = maskApiKey('rc_live_3f8a9911.0123456789abcdef0123456789abcdef')
    expect(masked).toBe('rc_live_3f8a…')
    expect(masked).not.toContain('0123456789abcdef')
  })

  it('非标准或短 Key 也安全截断', () => {
    expect(maskApiKey('dev-custom-token-123456')).toBe('dev-cu…3456')
    expect(maskApiKey('short')).toBe('shor…')
    expect(maskApiKey('   ')).toBe('')
  })
})

describe('extractRewriteSummary：读取 metadata.retrieval.query_optimization', () => {
  it('无 query_optimization 或 rewrite_applied 非 true 时返回 null', () => {
    expect(extractRewriteSummary(null)).toBeNull()
    expect(extractRewriteSummary(retrieveDataOf())).toBeNull()
    expect(extractRewriteSummary(retrieveDataOf({ rewrite_applied: false }))).toBeNull()
  })

  it('expand / denoise 改写生效时返回原句、改写句与动作', () => {
    const summary = extractRewriteSummary(
      retrieveDataOf({
        rewrite_applied: true,
        action: 'expand',
        effective_query: '退款申请提交后的到账时效',
        recall_queries: ['退款啥时候到账啊', '退款申请提交后的到账时效'],
      }),
    )

    expect(summary).toEqual({
      kept: false,
      action: 'expand',
      originalQuery: '退款啥时候到账啊',
      rewrittenQuery: '退款申请提交后的到账时效',
    })
  })

  it('action=keep 或改写句与原句相同时标记 kept=true', () => {
    const keepAction = extractRewriteSummary(
      retrieveDataOf({
        rewrite_applied: true,
        action: 'keep',
        effective_query: '退款啥时候到账啊',
      }),
    )
    expect(keepAction?.kept).toBe(true)
    expect(keepAction?.rewrittenQuery).toBe('退款啥时候到账啊')

    const sameText = extractRewriteSummary(
      retrieveDataOf({
        rewrite_applied: true,
        action: 'expand',
        effective_query: '  退款啥时候到账啊  ',
      }),
    )
    expect(sameText?.kept).toBe(true)
  })
})

describe('parseAnswerSegments：解析 [E#] 与（E#、E#）引用标记', () => {
  it('解析方括号 [E1] 与合并 [E1, E2] 标记并给出 0-based 材料索引', () => {
    const segments = parseAnswerSegments('退款一般 3 个工作日到账[E1]，异常单需复核[E2, E3]。')

    expect(segments).toEqual([
      { kind: 'text', value: '退款一般 3 个工作日到账' },
      { kind: 'citation', id: 'E1', materialIndex: 0 },
      { kind: 'text', value: '，异常单需复核' },
      { kind: 'citation', id: 'E2', materialIndex: 1 },
      { kind: 'citation', id: 'E3', materialIndex: 2 },
      { kind: 'text', value: '。' },
    ])
  })

  it('兼容后端 citation_blocks 渲染的中文括号（E1、E3）且不误伤（材料不足）', () => {
    const segments = parseAnswerSegments('核心结论（E1、E3）\n发票规则（材料不足）')

    expect(segments).toEqual([
      { kind: 'text', value: '核心结论' },
      { kind: 'citation', id: 'E1', materialIndex: 0 },
      { kind: 'citation', id: 'E3', materialIndex: 2 },
      { kind: 'text', value: '\n发票规则（材料不足）' },
    ])
  })
})

describe('resolveCoverageGaps：将 point_id 映射为 plan.points 真实文案', () => {
  it('命中 plan.points 时返回可读要点文本，缺失时仅回退 point_id', () => {
    const plan: ResearchPlan = {
      points: [
        { point_id: 'P1', text: '普通订单退款到账时效' },
        { point_id: 'P2', text: '异常订单人工审核流程' },
      ],
      queries: [],
    }
    const coverage: ResearchCoverage = {
      points: [
        { point_id: 'P1', status: 'covered' },
        { point_id: 'P2', status: 'none' },
      ],
      gaps: ['P2', 'P_UNKNOWN'],
    }

    expect(resolveCoverageGaps(coverage, plan)).toEqual([
      { pointId: 'P2', text: '异常订单人工审核流程', resolved: true },
      { pointId: 'P_UNKNOWN', text: 'P_UNKNOWN', resolved: false },
    ])
  })
})
