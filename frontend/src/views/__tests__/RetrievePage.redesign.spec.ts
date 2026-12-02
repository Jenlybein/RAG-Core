// @vitest-environment jsdom
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { nextTick, ref } from 'vue'

import type { ResearchData } from '../../types/research'
import type { RetrievedChunk, RetrieveData } from '../../types/retrieval'

const {
  retrieveMock,
  rewriteRetrieveMock,
  decomposeRetrieveMock,
  researchMock,
  routerPushMock,
  readKeyMock,
  writeKeyMock,
  clearKeyMock,
  authEnabledRef,
  myKbsSuccessRef,
  myKbsErrorRef,
} = vi.hoisted(() => ({
  retrieveMock: vi.fn(),
  rewriteRetrieveMock: vi.fn(),
  decomposeRetrieveMock: vi.fn(),
  researchMock: vi.fn(),
  routerPushMock: vi.fn(),
  readKeyMock: vi.fn<() => string | null>(() => null),
  writeKeyMock: vi.fn(),
  clearKeyMock: vi.fn(),
  authEnabledRef: { value: true },
  myKbsSuccessRef: { value: true },
  myKbsErrorRef: { value: null as Error | null },
}))

vi.mock('vue-router', () => ({
  useRoute: () => ({ query: {} }),
  useRouter: () => ({ push: routerPushMock }),
  RouterLink: {
    props: ['to'],
    template:
      '<a class="stub-router-link" :data-to="typeof to === \'string\' ? to : JSON.stringify(to)"><slot /></a>',
  },
}))

vi.mock('@tanstack/vue-query', () => ({
  useQuery: (options: { queryKey: unknown; enabled?: { value: boolean } }) => {
    const keyStr = JSON.stringify(
      typeof options.queryKey === 'object' && options.queryKey !== null && 'value' in options.queryKey
        ? (options.queryKey as { value: unknown }).value
        : options.queryKey,
    )
    if (keyStr.includes('my-kbs')) {
      return {
        data: ref({ knowledge_bases: [{ kb_id: 'kb-1', name: '知识库一' }] }),
        isPending: ref(false),
        isSuccess: ref(myKbsSuccessRef.value),
        error: ref(myKbsErrorRef.value),
      }
    }
    return {
      data: ref({ auth_enabled: authEnabledRef.value }),
      isPending: ref(false),
      isSuccess: ref(true),
      error: ref(null),
    }
  },
  useMutation: (options: {
    mutationFn: (vars: unknown) => Promise<unknown>
    onMutate?: () => void
    onSuccess?: (data: unknown, vars: unknown) => void
    onError?: (err: unknown) => void
  }) => {
    const isPending = ref(false)
    const mutate = async (vars: unknown) => {
      isPending.value = true
      options.onMutate?.()
      try {
        const data = await options.mutationFn(vars)
        options.onSuccess?.(data, vars)
      } catch (err) {
        options.onError?.(err)
      } finally {
        isPending.value = false
      }
    }
    return { mutate, isPending }
  },
}))

vi.mock('element-plus', () => ({
  ElMessage: {
    info: vi.fn(),
    warning: vi.fn(),
    success: vi.fn(),
    error: vi.fn(),
  },
}))

vi.mock('../../lib/apiKeySession', () => ({
  readRetrieveApiKey: () => readKeyMock(),
  writeRetrieveApiKey: (...args: unknown[]) => writeKeyMock(...args),
  clearRetrieveApiKey: (...args: unknown[]) => clearKeyMock(...args),
}))

vi.mock('../../services/consoleTraces', () => ({
  fetchWaterfall: vi.fn(),
  resolveLogId: vi.fn().mockRejectedValue(new Error('skip rating lookup')),
}))

vi.mock('../../services/ragService', () => ({
  retrieve: (...args: unknown[]) => retrieveMock(...args),
  rewriteRetrieve: (...args: unknown[]) => rewriteRetrieveMock(...args),
  decomposeRetrieve: (...args: unknown[]) => decomposeRetrieveMock(...args),
  research: (...args: unknown[]) => researchMock(...args),
}))

import { useRetrieveStore } from '../../stores/retrieve'
import RetrievePage from '../RetrievePage.vue'

function makeChunk(id: string, overrides: Partial<RetrievedChunk> = {}): RetrievedChunk {
  return {
    document_id: `doc-${id}`,
    chunk_id: id,
    title: `文档-${id}`,
    content: `${id} 的正文内容`,
    score: 0.88,
    kb_id: 'kb-1',
    vector_score: 0.85,
    bm25_score: 9.2,
    vector_rank: 1,
    bm25_rank: 2,
    rrf_score: 0.03,
    rerank_score: 0.88,
    section_id: null,
    source_chunk_ids: [],
    expansion: null,
    heading_path: `章节 > ${id}`,
    page: 1,
    doc_version: 1,
    split_strategy: null,
    ...overrides,
  }
}

const STUBS = {
  'el-card': { template: '<div><slot name="header" /><slot /></div>' },
  'el-popover': {
    props: ['visible'],
    emits: ['update:visible'],
    template:
      '<div class="stub-popover" :data-visible="String(visible)"><span class="stub-popover-ref" @click="$emit(\'update:visible\', !visible)"><slot name="reference" /></span><div v-if="visible" class="stub-popover-body"><slot /></div></div>',
  },
  'el-input': {
    props: ['modelValue', 'type', 'placeholder'],
    emits: ['update:modelValue'],
    template:
      '<input v-if="type !== \'textarea\'" :value="modelValue" :placeholder="placeholder" @input="$emit(\'update:modelValue\', $event.target.value)" /><textarea v-else :value="modelValue" :placeholder="placeholder" @input="$emit(\'update:modelValue\', $event.target.value)" />',
  },
  'el-button': {
    props: ['disabled', 'nativeType'],
    emits: ['click'],
    template:
      '<button :type="nativeType || \'button\'" :disabled="disabled" @click="$emit(\'click\')"><slot /></button>',
  },
  'el-tooltip': {
    template: '<span><slot /></span>',
  },
  'el-dialog': { template: '<div />' },
  'el-checkbox-group': { template: '<div />' },
  'el-checkbox': { template: '<div />' },
  InfoHint: {
    props: ['text', 'label'],
    template: '<span class="stub-info-hint" :data-text="text" :data-label="label"><slot /></span>',
  },
  RouterLink: {
    props: ['to'],
    template:
      '<a class="stub-router-link" :data-to="typeof to === \'string\' ? to : JSON.stringify(to)"><slot /></a>',
  },
}

beforeEach(() => {
  setActivePinia(createPinia())
  retrieveMock.mockReset()
  rewriteRetrieveMock.mockReset()
  decomposeRetrieveMock.mockReset()
  researchMock.mockReset()
  routerPushMock.mockReset()
  readKeyMock.mockReset()
  readKeyMock.mockReturnValue(null)
  writeKeyMock.mockReset()
  clearKeyMock.mockReset()
  authEnabledRef.value = true
  myKbsSuccessRef.value = true
  myKbsErrorRef.value = null
})

describe('RetrievePage 视觉重构与四能力专属体验（#282）', () => {
  it('顶栏统一标题「检索调试台」无冗余副标题；开发模式以紧凑胶囊 + InfoHint 呈现', () => {
    authEnabledRef.value = false
    const wrapper = mount(RetrievePage, { global: { stubs: STUBS } })

    expect(wrapper.get('h1').text()).toBe('检索调试台')
    expect(wrapper.text()).not.toContain('粘贴数据面 API Key，实测四种检索能力')
    const devPill = wrapper.get('[data-testid="dev-auth-pill"]')
    expect(devPill.text()).toContain('开发模式')
    expect(devPill.find('.stub-info-hint').exists()).toBe(true)
    expect(wrapper.find('.callout--warn').exists()).toBe(false)
  })

  it('API Key 顶栏胶囊：未配置显示高亮入口，应用后收起为脱敏状态胶囊，点击可清除', async () => {
    const wrapper = mount(RetrievePage, { global: { stubs: STUBS } })

    const pill = wrapper.get('[data-testid="api-key-pill"]')
    expect(pill.text()).toContain('配置 API Key')

    // 点击展开 Popover 粘贴并应用
    await pill.trigger('click')
    await nextTick()
    const popoverBody = wrapper.get('.stub-popover-body')
    await popoverBody.get('input').setValue('rc_live_3f8a9911.0123456789abcdef0123456789abcdef')
    await popoverBody.get('[data-testid="apply-key-btn"]').trigger('click')
    await flushPromises()

    expect(writeKeyMock).toHaveBeenCalledWith('rc_live_3f8a9911.0123456789abcdef0123456789abcdef')
    expect(wrapper.get('[data-testid="api-key-pill"]').text()).toContain('rc_live_3f8a…')
    expect(wrapper.get('[data-testid="api-key-pill"]').text()).toContain('有效')
    expect(wrapper.get('[data-testid="api-key-pill"]').text()).not.toContain('0123456789abcdef')

    // 再次点击弹出 Popover 并清除 Key
    await wrapper.get('[data-testid="api-key-pill"]').trigger('click')
    await nextTick()
    await wrapper.get('[data-testid="clear-key-btn"]').trigger('click')
    await nextTick()

    expect(clearKeyMock).toHaveBeenCalledTimes(1)
    expect(wrapper.get('[data-testid="api-key-pill"]').text()).toContain('配置 API Key')
  })

  it('rewrite 模式在结果区顶部展示单行查询优化对比条（原句 → 改写句 / 保持原句）', async () => {
    readKeyMock.mockReturnValue('rc_live_3f8a9911.0123456789abcdef0123456789abcdef')
    const store = useRetrieveStore()
    store.setSelection(['kb-1'])

    const rewrittenResponse: RetrieveData = {
      query: '退款啥时候到账',
      kb_ids: ['kb-1'],
      retrieved_chunks: [makeChunk('c1')],
      metadata: {
        mode: 'hybrid',
        top_k: 5,
        vector_store: 'pgvector',
        trace_id: '1'.repeat(32),
        retrieval: {
          mode: 'hybrid',
          degraded: false,
          degraded_reason: null,
          empty_reason: null,
          rerank: null,
          query_optimization: {
            rewrite_applied: true,
            action: 'expand',
            effective_query: '退款申请提交后的到账时间',
            recall_queries: ['退款啥时候到账', '退款申请提交后的到账时间'],
          },
        },
      },
    }
    rewriteRetrieveMock.mockResolvedValueOnce(rewrittenResponse)

    const wrapper = mount(RetrievePage, { global: { stubs: STUBS } })
    store.setSelection(['kb-1'])

    // 通过分段控件切换到「改写」
    await wrapper.get('[data-testid="mode-rewrite"]').trigger('click')
    await wrapper.get('[data-testid="query-input"]').setValue('退款啥时候到账')
    await wrapper.get('form').trigger('submit')
    await flushPromises()

    const strip = wrapper.get('[data-testid="rewrite-diff-strip"]')
    expect(strip.text()).toContain('退款啥时候到账')
    expect(strip.text()).toContain('退款申请提交后的到账时间')

    // 再测试保持原句（action=keep）
    rewriteRetrieveMock.mockResolvedValueOnce({
      ...rewrittenResponse,
      metadata: {
        ...rewrittenResponse.metadata,
        retrieval: {
          ...rewrittenResponse.metadata.retrieval,
          query_optimization: {
            rewrite_applied: true,
            action: 'keep',
            effective_query: '退款啥时候到账',
          },
        },
      },
    })
    await wrapper.get('form').trigger('submit')
    await flushPromises()

    expect(wrapper.get('[data-testid="rewrite-diff-strip"]').text()).toContain('保持原句')
  })

  it('research 模式渲染综合回答、E1..En 证据角标、点击引用滚动高亮、缺口要点解析并进入对比历史', async () => {
    readKeyMock.mockReturnValue('rc_live_3f8a9911.0123456789abcdef0123456789abcdef')
    const store = useRetrieveStore()
    store.setSelection(['kb-1'])

    const researchResponse: ResearchData = {
      query: '退款时效与开票流程',
      kb_ids: ['kb-1'],
      answer: '普通退款 3 天到账[E1]，异常单由财务审批[E2]。',
      citations: [
        { text: '普通退款 3 天到账', evidence_ids: ['E1'], status: 'supported' },
        { text: '异常单由财务审批', evidence_ids: ['E2'], status: 'supported' },
      ],
      materials: [
        makeChunk('m1', { title: '退款时效说明' }),
        makeChunk('m2', { title: '异常单审批制度' }),
      ],
      plan: {
        points: [
          { point_id: 'P1', text: '普通退款到账天数' },
          { point_id: 'P2', text: '退款后的发票冲红步骤' },
        ],
        queries: [],
      },
      rounds: { searches: 2, followup: 1 },
      coverage: {
        points: [
          { point_id: 'P1', status: 'covered' },
          { point_id: 'P2', status: 'none' },
        ],
        gaps: ['P2'],
      },
      metadata: {
        trace_id: 'c'.repeat(32),
        stop_reason: 'max_rounds',
        evidence_state: 'partial',
        sub_search_degraded_reasons: [],
      },
    }
    researchMock.mockResolvedValueOnce(researchResponse)

    const wrapper = mount(RetrievePage, { global: { stubs: STUBS } })
    store.setSelection(['kb-1'])

    await wrapper.get('[data-testid="mode-research"]').trigger('click')
    await wrapper.get('[data-testid="query-input"]').setValue('退款时效与开票流程')
    await wrapper.get('form').trigger('submit')
    await flushPromises()

    // 1. 综合回答卡片 & 缺口解析为 plan.points 真实文案
    expect(wrapper.find('[data-testid="research-answer-card"]').exists()).toBe(true)
    const gapsText = wrapper.get('[data-testid="research-coverage-gaps"]').text()
    expect(gapsText).toContain('退款后的发票冲红步骤')
    expect(gapsText).not.toContain('P2')

    // 2. 下方材料卡片带有 E1..En 角标
    const badges = wrapper.findAll('[data-testid="evidence-badge"]').map((n) => n.text())
    expect(badges).toEqual(['E1', 'E2'])

    // 3. 点击 [E2] 徽章滚动并高亮对应证据卡片
    const targetCard = wrapper.get('[data-evidence-card="E2"]')
    const scrollIntoViewMock = vi.fn()
    ;(targetCard.element as HTMLElement).scrollIntoView = scrollIntoViewMock

    const e2Chip = wrapper.get('[data-testid="citation-chip"][data-evidence-id="E2"]')
    await e2Chip.trigger('click')
    await nextTick()

    expect(scrollIntoViewMock).toHaveBeenCalledTimes(1)
    expect(targetCard.classes().join(' ')).toContain('ring-accent')

    // 4. Research 结果进入对比面板历史（计数变为 1）
    expect(wrapper.get('[data-testid="tab-compare"]').text()).toContain('(1)')

    // 5. 右栏摘要同样提供 trace_id 跳转链接
    const traceLink = wrapper.get('[data-testid="trace-link"]')
    expect(traceLink.attributes('data-to')).toContain('/traces')
    expect(traceLink.attributes('data-to')).toContain('c'.repeat(32))
  })

  it('右侧检视器支持一键折叠与重新展开', async () => {
    const wrapper = mount(RetrievePage, { global: { stubs: STUBS } })

    expect(wrapper.find('[data-testid="right-inspector"]').exists()).toBe(true)
    await wrapper.get('[data-testid="toggle-inspector"]').trigger('click')
    await nextTick()

    expect(wrapper.find('[data-testid="right-inspector"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="expand-inspector"]').exists()).toBe(true)

    await wrapper.get('[data-testid="expand-inspector"]').trigger('click')
    await nextTick()

    expect(wrapper.find('[data-testid="right-inspector"]').exists()).toBe(true)
  })
})
