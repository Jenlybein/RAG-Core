// @vitest-environment jsdom
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { describe, expect, it, vi } from 'vitest'
import { ref } from 'vue'

import type { DecomposeData } from '../../types/retrieval'

const decomposeRetrieveMock = vi.fn<() => Promise<DecomposeData>>()

vi.mock('vue-router', () => ({
  useRoute: () => ({ query: {} }),
  useRouter: () => ({ push: vi.fn() }),
  RouterLink: { template: '<a><slot /></a>' },
}))

vi.mock('@tanstack/vue-query', () => ({
  useQuery: (options: { queryKey: unknown }) => {
    const keyStr = JSON.stringify(
      typeof options.queryKey === 'object' && options.queryKey !== null && 'value' in options.queryKey
        ? (options.queryKey as { value: unknown }).value
        : options.queryKey,
    )
    if (keyStr.includes('my-kbs')) {
      return {
        data: ref({ knowledge_bases: [{ kb_id: 'kb-1', name: '知识库一' }] }),
        isPending: ref(false),
        isSuccess: ref(true),
        error: ref(null),
      }
    }
    return {
      data: ref({ auth_enabled: true }),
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
  readRetrieveApiKey: () => 'rc_live_test_key',
  writeRetrieveApiKey: vi.fn(),
  clearRetrieveApiKey: vi.fn(),
}))

vi.mock('../../services/consoleTraces', () => ({
  fetchWaterfall: vi.fn(),
  resolveLogId: vi.fn().mockRejectedValue(new Error('skip rating lookup')),
}))

vi.mock('../../services/ragService', () => ({
  retrieve: vi.fn(),
  rewriteRetrieve: vi.fn(),
  decomposeRetrieve: (...args: unknown[]) => decomposeRetrieveMock(...(args as [])),
  research: vi.fn(),
}))

import { useRetrieveStore } from '../../stores/retrieve'
import RetrievePage from '../RetrievePage.vue'

describe('RetrievePage decompose 空结果不隐藏双视图', () => {
  it('decompose 返回空 retrieved_chunks 时同时展示诚实空提示与 DecomposeResultView（含子查询降级原因）', async () => {
    setActivePinia(createPinia())
    const store = useRetrieveStore()
    store.setSelection(['kb-1'])

    decomposeRetrieveMock.mockResolvedValueOnce({
      query: '对比方案 A 和方案 B',
      kb_ids: ['kb-1'],
      action: 'decompose',
      sub_results: [
        { sub_query: '方案 A 规格', chunks: [], degraded_reason: 'keyword search failed' },
        { sub_query: '方案 B 规格', chunks: [], degraded_reason: null },
      ],
      retrieved_chunks: [],
      metadata: {
        mode: 'hybrid',
        top_k: 5,
        decompose_max_sub_queries: 4,
        decompose_per_sub_top_k: 3,
        vector_store: 'pgvector',
        trace_id: 'b'.repeat(32),
        retrieval: {
          mode: 'hybrid',
          degraded: true,
          degraded_reason: 'keyword search failed',
          empty_reason: 'no_chunks_matched',
          rerank: { applied: false, calls: 0, per_sub_query: true },
          decomposition: {
            action: 'decompose',
            queries: ['方案 A 规格', '方案 B 规格'],
          },
        },
      },
    })

    const wrapper = mount(RetrievePage, {
      global: {
        stubs: {
          'el-card': { template: '<div><slot name="header" /><slot /></div>' },
          'el-input': {
            props: ['modelValue'],
            emits: ['update:modelValue'],
            template:
              '<textarea :value="modelValue" @input="$emit(\'update:modelValue\', $event.target.value)" />',
          },
          'el-button': {
            props: ['disabled', 'nativeType'],
            emits: ['click'],
            template: '<button :type="nativeType || \'button\'" :disabled="disabled" @click="$emit(\'click\')"><slot /></button>',
          },
          'el-tooltip': { template: '<span><slot /></span>' },
          'el-popover': { template: '<div><slot name="reference" /><slot /></div>' },
          InfoHint: { template: '<span />' },
          'el-radio-group': {
            props: ['modelValue'],
            emits: ['update:modelValue'],
            template: '<div><slot /></div>',
          },
          'el-radio-button': {
            props: ['value'],
            template: '<button type="button" :data-capability="value"><slot /></button>',
          },
          'el-form': {
            emits: ['submit'],
            template: '<form @submit.prevent="$emit(\'submit\', $event)"><slot /></form>',
          },
          'el-form-item': { template: '<div><slot /></div>' },
          'el-dialog': { template: '<div />' },
          'el-checkbox-group': { template: '<div />' },
          'el-checkbox': { template: '<div />' },
          RouterLink: { template: '<a><slot /></a>' },
          PageHeader: { template: '<header />' },
          CollapsibleCard: { template: '<div />' },
          ComparePanel: { template: '<div />' },
          DataPlanePanel: { template: '<div />' },
          RunSummary: { template: '<div />' },
          StageWaterfall: { template: '<div />' },
        },
      },
    })

    // 选中库并触发 decompose 能力提交
    store.setSelection(['kb-1'])
    const vm = wrapper.vm as unknown as {
      runCapability: string
      queryText: string
      submitRetrieve: () => void
    }
    vm.runCapability = 'decompose'
    vm.queryText = '对比方案 A 和方案 B'
    vm.submitRetrieve()
    await flushPromises()

    const text = wrapper.text()
    // 1) 诚实空提示可见
    expect(text).toContain('no_chunks_matched')
    // 2) DecomposeResultView 同样可见（动作徽章、参数回显、子查询分组与单条降级原因）
    expect(text).toContain('已分解为 2 个子问题')
    expect(text).toContain('max_sub_queries=4')
    expect(text).toContain('per_sub_top_k=3')
    expect(text).toContain('方案 A 规格')
    expect(text).toContain('方案 B 规格')
    expect(text).toContain('keyword search failed')
    expect(wrapper.findAll('[data-testid="sub-query-group"]')).toHaveLength(2)
  })
})
