import { describe, expect, it } from 'vitest'

import { PARAM_PRESETS, type KeyPolicyData, type KeyPolicyInput, type PolicyForm } from '../../types/key'
import {
  applyParamPreset,
  buildPolicyPatch,
  decomposeParamsValid,
  fundLlmQuota,
  llmCapabilitiesOpen,
  llmQuotaUnfunded,
  policyFormFrom,
  researchParamsValid,
  toPolicyInput,
} from '../keyPolicy'

/**
 * 编辑器里几件「看起来是界面、其实是规则」的事：表单怎么从线上配置拷出来、
 * 保存时到底发哪几个字段、预设按钮填哪三项。
 *
 * 为什么必须是纯函数：这些规则在 `KeyPolicyEditor.vue` 的模板里出现过一次就会变成
 * 「只能打开浏览器点一遍才能验」的规则；抽出来之后，部分更新不能把没改的字段也发出去、
 * 白名单按集合比较、0 是真实额度而不是「没填」，都能在 vitest 里钉死。
 * 期望值全部写成字面量，不复用被测函数的入参对象（否则断言只是回显）。
 */

const ORIGINAL: KeyPolicyData = {
  policy_id: 'policy_1',
  name: '集成 A',
  allowed_kb_ids: ['kb_1'],
  retrieve_allowed: true,
  rewrite_allowed: false,
  decompose_allowed: false,
  research_allowed: false,
  rerank_allowed: false,
  retrieve_qps: 10,
  retrieve_daily: 1000,
  rerank_qps: 0,
  rerank_daily: 0,
  llm_qps: 0,
  llm_daily: 0,
  retrieval_mode: 'hybrid',
  retrieval_top_k: 5,
  retrieval_rerank: false,
  decompose_max_sub_queries: 4,
  decompose_per_sub_top_k: 3,
  research_max_points: 5,
  research_max_first_round_queries: 4,
  research_max_followup_rounds: 2,
  research_max_followup_queries: 2,
  research_max_model_calls: 5,
  research_stage_budget_seconds: 90,
  include_parent: true,
  expand_table_rows: true,
  max_unit_chars: 2000,
}

describe('policyFormFrom', () => {
  it('照抄全部配置字段，但不带 policy_id / name（它们进不了签发请求）', () => {
    const form = policyFormFrom(ORIGINAL)

    expect(form).toEqual({
      allowed_kb_ids: ['kb_1'],
      retrieve_allowed: true,
      rewrite_allowed: false,
      decompose_allowed: false,
      research_allowed: false,
      rerank_allowed: false,
      retrieve_qps: 10,
      retrieve_daily: 1000,
      rerank_qps: 0,
      rerank_daily: 0,
      llm_qps: 0,
      llm_daily: 0,
      retrieval_mode: 'hybrid',
      retrieval_top_k: 5,
      retrieval_rerank: false,
      decompose_max_sub_queries: 4,
      decompose_per_sub_top_k: 3,
      research_max_points: 5,
      research_max_first_round_queries: 4,
      research_max_followup_rounds: 2,
      research_max_followup_queries: 2,
      research_max_model_calls: 5,
      research_stage_budget_seconds: 90,
      include_parent: true,
      expand_table_rows: true,
      max_unit_chars: 2000,
    })
  })

  it('白名单是拷贝而不是引用，且不修改原对象', () => {
    const form = policyFormFrom(ORIGINAL)

    expect(form.allowed_kb_ids).toEqual(['kb_1'])
    expect(form.allowed_kb_ids).not.toBe(ORIGINAL.allowed_kb_ids)
    form.allowed_kb_ids.push('kb_2')
    expect(ORIGINAL.allowed_kb_ids).toEqual(['kb_1'])
  })
})

describe('buildPolicyPatch', () => {
  it('一个字段都没改时返回空对象：不把没动的字段也发出去', () => {
    const form: PolicyForm = policyFormFrom(ORIGINAL)

    expect(buildPolicyPatch(form, ORIGINAL)).toEqual({})
  })

  it('只改限额：补丁里只有 retrieve_qps', () => {
    const form = { ...policyFormFrom(ORIGINAL), retrieve_qps: 5 }

    expect(buildPolicyPatch(form, ORIGINAL)).toEqual({ retrieve_qps: 5 })
  })

  it('白名单只是顺序变了不算改动（集合语义），真加一个库才算', () => {
    const twoKbs: KeyPolicyData = { ...ORIGINAL, allowed_kb_ids: ['kb_1', 'kb_2'] }

    const reordered = {
      ...policyFormFrom(twoKbs),
      allowed_kb_ids: ['kb_2', 'kb_1'],
    }
    expect(buildPolicyPatch(reordered, twoKbs)).toEqual({})

    const widened = {
      ...policyFormFrom(twoKbs),
      allowed_kb_ids: ['kb_2', 'kb_1', 'kb_3'],
    }
    expect(buildPolicyPatch(widened, twoKbs)).toEqual({
      allowed_kb_ids: ['kb_2', 'kb_1', 'kb_3'],
    })
  })

  it('打开一个授权位只发那一个位', () => {
    const form = { ...policyFormFrom(ORIGINAL), rerank_allowed: true }

    expect(buildPolicyPatch(form, ORIGINAL)).toEqual({ rerank_allowed: true })
  })

  it('三项直参数各自独立可改：只动 top_k 就只发 top_k', () => {
    const form = { ...policyFormFrom(ORIGINAL), retrieval_top_k: 8 }

    expect(buildPolicyPatch(form, ORIGINAL)).toEqual({ retrieval_top_k: 8 })
  })

  it('加工额度从 0 调大、或从有调回 0，都是真实改动（0 不被吞掉）', () => {
    const opened = { ...policyFormFrom(ORIGINAL), rerank_qps: 3, rerank_daily: 100 }
    expect(buildPolicyPatch(opened, ORIGINAL)).toEqual({ rerank_qps: 3, rerank_daily: 100 })

    const withQuota: KeyPolicyData = { ...ORIGINAL, llm_qps: 2, llm_daily: 50 }
    const closed = { ...policyFormFrom(withQuota), llm_qps: 0, llm_daily: 0 }
    expect(buildPolicyPatch(closed, withQuota)).toEqual({ llm_qps: 0, llm_daily: 0 })
  })

  it('改结果形状只发对应的两个字段', () => {
    const form = { ...policyFormFrom(ORIGINAL), include_parent: false, expand_table_rows: false }

    expect(buildPolicyPatch(form, ORIGINAL)).toEqual({
      include_parent: false,
      expand_table_rows: false,
    })
  })

  it('查询分解独立参数各自独立比对，只发真改了的那一项', () => {
    const form = { ...policyFormFrom(ORIGINAL), decompose_max_sub_queries: 6 }
    expect(buildPolicyPatch(form, ORIGINAL)).toEqual({ decompose_max_sub_queries: 6 })

    const form2 = { ...policyFormFrom(ORIGINAL), decompose_per_sub_top_k: 5 }
    expect(buildPolicyPatch(form2, ORIGINAL)).toEqual({ decompose_per_sub_top_k: 5 })
  })

  it('受控 Research 预算参数各自独立比对，只发真改了的那几项', () => {
    const form = {
      ...policyFormFrom(ORIGINAL),
      research_max_points: 6,
      research_stage_budget_seconds: 120,
    }
    expect(buildPolicyPatch(form, ORIGINAL)).toEqual({
      research_max_points: 6,
      research_stage_budget_seconds: 120,
    })
  })
})

describe('toPolicyInput', () => {
  it('签发时给全量值，白名单去重去空串，不带 policy_id / name', () => {
    const form = {
      ...policyFormFrom(ORIGINAL),
      allowed_kb_ids: ['kb_1', ' kb_1 ', '', 'kb_2'],
    }

    expect(toPolicyInput(form)).toEqual({
      allowed_kb_ids: ['kb_1', 'kb_2'],
      retrieve_allowed: true,
      rewrite_allowed: false,
      decompose_allowed: false,
      research_allowed: false,
      rerank_allowed: false,
      retrieve_qps: 10,
      retrieve_daily: 1000,
      rerank_qps: 0,
      rerank_daily: 0,
      llm_qps: 0,
      llm_daily: 0,
      retrieval_mode: 'hybrid',
      retrieval_top_k: 5,
      retrieval_rerank: false,
      decompose_max_sub_queries: 4,
      decompose_per_sub_top_k: 3,
      research_max_points: 5,
      research_max_first_round_queries: 4,
      research_max_followup_rounds: 2,
      research_max_followup_queries: 2,
      research_max_model_calls: 5,
      research_stage_budget_seconds: 90,
      include_parent: true,
      expand_table_rows: true,
      max_unit_chars: 2000,
    })
  })
})

describe('applyParamPreset', () => {
  it('quality 预设填好三项直参数，不碰授权位与额度，返回新对象', () => {
    const form = policyFormFrom(ORIGINAL)
    const quality = PARAM_PRESETS.find((preset) => preset.name === 'quality')
    expect(quality).toBeDefined()

    const next = applyParamPreset(form, quality!)

    expect(next.retrieval_mode).toBe('hybrid')
    expect(next.retrieval_top_k).toBe(5)
    expect(next.retrieval_rerank).toBe(true)
    // 参数想要重排 ≠ 授权允许重排：授权位保持原样，由用户自己打开。
    expect(next.rerank_allowed).toBe(false)
    expect(next.retrieve_qps).toBe(10)
    expect(next).not.toBe(form)
    expect(form.retrieval_rerank).toBe(false)
  })

  it('speed 预设把混合检索填回向量、关掉重排参数', () => {
    const form = { ...policyFormFrom(ORIGINAL), retrieval_rerank: true }
    const speed = PARAM_PRESETS.find((preset) => preset.name === 'speed')
    expect(speed).toBeDefined()

    const next = applyParamPreset(form, speed!)

    expect(next.retrieval_mode).toBe('vector')
    expect(next.retrieval_rerank).toBe(false)
  })
})

describe('llmQuotaUnfunded / fundLlmQuota（能力位开着、模型额度却是 0）', () => {
  const base = (overrides: Partial<KeyPolicyInput> = {}): KeyPolicyInput => ({
    allowed_kb_ids: ['kb-1'],
    retrieve_allowed: true,
    rewrite_allowed: false,
    decompose_allowed: false,
    research_allowed: false,
    rerank_allowed: false,
    retrieve_qps: 1,
    retrieve_daily: 100,
    rerank_qps: 0,
    rerank_daily: 0,
    llm_qps: 0,
    llm_daily: 0,
    retrieval_mode: 'vector',
    retrieval_top_k: 5,
    retrieval_rerank: false,
    decompose_max_sub_queries: 4,
    decompose_per_sub_top_k: 3,
    research_max_points: 5,
    research_max_first_round_queries: 4,
    research_max_followup_rounds: 2,
    research_max_followup_queries: 2,
    research_max_model_calls: 5,
    research_stage_budget_seconds: 90,
    include_parent: true,
    expand_table_rows: true,
    max_unit_chars: 2000,
    ...overrides,
  })

  const plan = { llm_qps: 5, llm_daily: 1500 }

  it('能力位全关时不报警（两本账 0 是合法的「这套不用它」）', () => {
    expect(llmCapabilitiesOpen(base())).toBe(false)
    expect(llmQuotaUnfunded(base())).toBe(false)
  })

  it('勾上改写而模型额度仍是 0 → 这就是那次「操作太频繁」的来源', () => {
    expect(llmQuotaUnfunded(base({ rewrite_allowed: true }))).toBe(true)
    expect(llmQuotaUnfunded(base({ decompose_allowed: true }))).toBe(true)
    expect(llmQuotaUnfunded(base({ research_allowed: true }))).toBe(true)
  })

  it('重排位开着但额度 0 **不算**这种情形：那是「跳过重排」的合法状态', () => {
    expect(llmQuotaUnfunded(base({ rerank_allowed: true, retrieval_rerank: true }))).toBe(false)
  })

  it('只要有一格有额度就不再算「没开」：日额度用尽走 20014，而不是 20013', () => {
    expect(llmQuotaUnfunded(base({ rewrite_allowed: true, llm_qps: 5 }))).toBe(false)
    expect(llmQuotaUnfunded(base({ rewrite_allowed: true, llm_daily: 1500 }))).toBe(false)
  })

  it('补齐只补仍为 0 的那一格，且用套餐上限而不是魔数', () => {
    const funded = fundLlmQuota(base({ rewrite_allowed: true }), plan)
    expect(funded.llm_qps).toBe(5)
    expect(funded.llm_daily).toBe(1500)

    const half = fundLlmQuota(base({ rewrite_allowed: true, llm_qps: 2 }), plan)
    expect(half.llm_qps).toBe(2)
    expect(half.llm_daily).toBe(1500)
  })

  it('套餐本身就是 0 时不编数字（没有上限可补）', () => {
    const funded = fundLlmQuota(base({ rewrite_allowed: true }), { llm_qps: 0, llm_daily: 0 })
    expect(funded.llm_qps).toBe(0)
    expect(funded.llm_daily).toBe(0)
  })

  it('套餐还没读到时原样返回（不拿猜测的默认值填用户的配置）', () => {
    const form = base({ rewrite_allowed: true })
    expect(fundLlmQuota(form, null)).toBe(form)
  })
})

describe('decomposeParamsValid（与后端 2..6 / 1..5 整数边界对齐）', () => {
  it('合法边界值返回 true', () => {
    expect(decomposeParamsValid({ decompose_max_sub_queries: 2, decompose_per_sub_top_k: 1 })).toBe(true)
    expect(decomposeParamsValid({ decompose_max_sub_queries: 4, decompose_per_sub_top_k: 3 })).toBe(true)
    expect(decomposeParamsValid({ decompose_max_sub_queries: 6, decompose_per_sub_top_k: 5 })).toBe(true)
  })

  it('越界或非整数返回 false', () => {
    expect(decomposeParamsValid({ decompose_max_sub_queries: 1, decompose_per_sub_top_k: 3 })).toBe(false)
    expect(decomposeParamsValid({ decompose_max_sub_queries: 7, decompose_per_sub_top_k: 3 })).toBe(false)
    expect(decomposeParamsValid({ decompose_max_sub_queries: 3.5, decompose_per_sub_top_k: 3 })).toBe(false)
    expect(decomposeParamsValid({ decompose_max_sub_queries: 4, decompose_per_sub_top_k: 0 })).toBe(false)
    expect(decomposeParamsValid({ decompose_max_sub_queries: 4, decompose_per_sub_top_k: 6 })).toBe(false)
    expect(decomposeParamsValid({ decompose_max_sub_queries: 4, decompose_per_sub_top_k: 2.5 })).toBe(false)
    expect(decomposeParamsValid({ decompose_max_sub_queries: Number.NaN, decompose_per_sub_top_k: 3 })).toBe(false)
  })

  it('未勾选 decompose_allowed 且隐藏分解参数非法时，toPolicyInput 回落默认值、buildPolicyPatch 跳过非法字段', () => {
    const form = {
      allowed_kb_ids: ['kb-1'],
      retrieve_allowed: true,
      rewrite_allowed: false,
      decompose_allowed: false,
      research_allowed: false,
      rerank_allowed: false,
      retrieve_qps: 10,
      retrieve_daily: 1000,
      rerank_qps: 0,
      rerank_daily: 0,
      llm_qps: 0,
      llm_daily: 0,
      retrieval_mode: 'vector',
      retrieval_top_k: 5,
      retrieval_rerank: false,
      decompose_max_sub_queries: 0,
      decompose_per_sub_top_k: 99,
      research_max_points: 5,
      research_max_first_round_queries: 4,
      research_max_followup_rounds: 2,
      research_max_followup_queries: 2,
      research_max_model_calls: 5,
      research_stage_budget_seconds: 90,
      include_parent: true,
      expand_table_rows: true,
      max_unit_chars: 2000,
    }
    const input = toPolicyInput(form)
    expect(input.decompose_max_sub_queries).toBe(4)
    expect(input.decompose_per_sub_top_k).toBe(3)

    const original = {
      policy_id: 'pol-1',
      name: '默认策略',
      ...form,
      decompose_max_sub_queries: 4,
      decompose_per_sub_top_k: 3,
      retrieval_top_k: 3,
    }
    const patch = buildPolicyPatch(form, original)
    expect(patch).toEqual({ retrieval_top_k: 5 })
    expect('decompose_max_sub_queries' in patch).toBe(false)
    expect('decompose_per_sub_top_k' in patch).toBe(false)
  })
})

describe('researchParamsValid（与后端全局硬上下界与轮次调用自洽对齐，#267）', () => {
  const defaults = {
    research_max_points: 5,
    research_max_first_round_queries: 4,
    research_max_followup_rounds: 2,
    research_max_followup_queries: 2,
    research_max_model_calls: 5,
    research_stage_budget_seconds: 90,
  }

  it('合法边界值返回 true', () => {
    expect(researchParamsValid(defaults)).toBe(true)
    expect(
      researchParamsValid({
        research_max_points: 1,
        research_max_first_round_queries: 1,
        research_max_followup_rounds: 0,
        research_max_followup_queries: 1,
        research_max_model_calls: 2,
        research_stage_budget_seconds: 15,
      }),
    ).toBe(true)
    expect(
      researchParamsValid({
        ...defaults,
        research_max_followup_rounds: 1,
        research_max_model_calls: 4,
      }),
    ).toBe(true)
    expect(
      researchParamsValid({
        ...defaults,
        research_max_followup_rounds: 3,
        research_max_model_calls: 6,
      }),
    ).toBe(true)
    expect(
      researchParamsValid({
        research_max_points: 6,
        research_max_first_round_queries: 5,
        research_max_followup_rounds: 3,
        research_max_followup_queries: 4,
        research_max_model_calls: 7,
        research_stage_budget_seconds: 180,
      }),
    ).toBe(true)
  })

  it('越界、非整数或模型调用上限低于补证轮数所需最低次数时返回 false', () => {
    expect(researchParamsValid({ ...defaults, research_max_points: 0 })).toBe(false)
    expect(researchParamsValid({ ...defaults, research_max_points: 7 })).toBe(false)
    expect(researchParamsValid({ ...defaults, research_max_first_round_queries: 6 })).toBe(false)
    expect(researchParamsValid({ ...defaults, research_max_followup_rounds: 4 })).toBe(false)
    expect(researchParamsValid({ ...defaults, research_max_followup_queries: 5 })).toBe(false)
    expect(researchParamsValid({ ...defaults, research_max_model_calls: 8 })).toBe(false)
    expect(researchParamsValid({ ...defaults, research_stage_budget_seconds: 14 })).toBe(false)
    expect(researchParamsValid({ ...defaults, research_stage_budget_seconds: 181 })).toBe(false)
    expect(researchParamsValid({ ...defaults, research_max_points: 2.5 })).toBe(false)
    expect(
      researchParamsValid({
        ...defaults,
        research_max_followup_rounds: 1,
        research_max_model_calls: 3,
      }),
    ).toBe(false)
    expect(
      researchParamsValid({
        ...defaults,
        research_max_followup_rounds: 2,
        research_max_model_calls: 4,
      }),
    ).toBe(false)
    expect(
      researchParamsValid({
        ...defaults,
        research_max_followup_rounds: 3,
        research_max_model_calls: 5,
      }),
    ).toBe(false)
  })

  it('未勾选 research_allowed 且隐藏参数非法时，toPolicyInput 回落默认值、buildPolicyPatch 跳过非法字段', () => {
    const form: PolicyForm = {
      ...policyFormFrom(ORIGINAL),
      research_allowed: false,
      research_max_points: 99,
      research_max_model_calls: 1,
      retrieval_top_k: 8,
    }
    const input = toPolicyInput(form)
    expect(input.research_max_points).toBe(5)
    expect(input.research_max_model_calls).toBe(5)

    const patch = buildPolicyPatch(form, ORIGINAL)
    expect(patch).toEqual({ retrieval_top_k: 8 })
    expect('research_max_points' in patch).toBe(false)
    expect('research_max_model_calls' in patch).toBe(false)
  })
})
