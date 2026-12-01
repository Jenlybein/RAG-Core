// @vitest-environment jsdom
import { mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { describe, expect, it, vi } from 'vitest'
import { nextTick, ref } from 'vue'

import type { PolicyForm } from '../../types/key'

vi.mock('vue-router', () => ({
  useRoute: () => ({ query: {} }),
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
}))

vi.mock('@tanstack/vue-query', () => ({
  useQuery: () => ({
    data: ref(null),
    isPending: ref(false),
    error: ref(null),
  }),
  useQueryClient: () => ({ invalidateQueries: vi.fn() }),
}))

vi.mock('element-plus', () => ({
  ElMessage: {
    info: vi.fn(),
    warning: vi.fn(),
    success: vi.fn(),
    error: vi.fn(),
  },
}))

import KeysPage from '../KeysPage.vue'

describe('KeysPage canSave 与 decompose_allowed 联动', () => {
  it('取消勾选 decompose_allowed 时隐藏的非法分解参数不得锁死保存按钮，勾选时才阻断', async () => {
    setActivePinia(createPinia())

    const wrapper = mount(KeysPage, {
      global: {
        stubs: {
          'el-card': { template: '<div><slot name="header" /><slot /></div>' },
          'el-dialog': { template: '<div><slot /><slot name="footer" /></div>' },
          'el-form': { template: '<form><slot /></form>' },
          'el-form-item': { template: '<div><slot /></div>' },
          'el-input': { template: '<input />' },
          'el-tooltip': { template: '<span><slot /></span>' },
          'el-button': {
            props: ['disabled', 'type'],
            emits: ['click'],
            template:
              '<button :disabled="disabled" :data-btn-type="type || \'\'" @click="$emit(\'click\')"><slot /></button>',
          },
          PageHeader: { template: '<header />' },
          KeyPolicyEditor: {
            name: 'KeyPolicyEditorStub',
            props: ['modelValue'],
            emits: ['update:modelValue'],
            template: '<div data-testid="editor-stub" />',
          },
          ConfirmDialog: { template: '<div />' },
          OneTimeKeyDialog: { template: '<div />' },
        },
      },
    })

    const editor = wrapper.findComponent({ name: 'KeyPolicyEditorStub' })
    const baseForm: PolicyForm = {
      allowed_kb_ids: ['kb-1'],
      retrieve_allowed: true,
      rewrite_allowed: false,
      decompose_allowed: true,
      research_allowed: false,
      rerank_allowed: false,
      retrieve_qps: 5,
      retrieve_daily: 1000,
      rerank_qps: 0,
      rerank_daily: 0,
      llm_qps: 2,
      llm_daily: 100,
      retrieval_mode: 'hybrid',
      retrieval_top_k: 5,
      retrieval_rerank: false,
      decompose_max_sub_queries: 0, // 非法值（合法区间 2~6）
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

    const findSubmitButton = () =>
      wrapper
        .findAll('button')
        .find((btn) => btn.text().trim() === '签发' || btn.text().trim() === '保存配置')!

    // 1) decompose_allowed=true 且参数越界 → 提交按钮禁用
    editor.vm.$emit('update:modelValue', baseForm)
    await nextTick()
    expect(findSubmitButton().attributes('disabled')).toBeDefined()

    // 2) 取消勾选 decompose_allowed，即使隐藏的 decompose_max_sub_queries 仍为 0 → 提交按钮可用
    editor.vm.$emit('update:modelValue', { ...baseForm, decompose_allowed: false })
    await nextTick()
    expect(findSubmitButton().attributes('disabled')).toBeUndefined()

    // 3) 勾选 research_allowed 且 Research 预算参数矛盾 → 提交按钮禁用；取消勾选后恢复可用
    editor.vm.$emit('update:modelValue', {
      ...baseForm,
      decompose_allowed: false,
      research_allowed: true,
      research_max_followup_rounds: 3,
      research_max_model_calls: 3,
    })
    await nextTick()
    expect(findSubmitButton().attributes('disabled')).toBeDefined()

    editor.vm.$emit('update:modelValue', {
      ...baseForm,
      decompose_allowed: false,
      research_allowed: false,
      research_max_followup_rounds: 3,
      research_max_model_calls: 3,
    })
    await nextTick()
    expect(findSubmitButton().attributes('disabled')).toBeUndefined()
  })
})
