// @vitest-environment jsdom
import { mount } from '@vue/test-utils'
import { describe, expect, it, vi } from 'vitest'

import CreateKbDialog from '../CreateKbDialog.vue'
import { KB_FORMATS } from '../../types/knowledgeBase'

const createKbConsoleMock = vi.fn()

vi.mock('../../services/consoleKb', () => ({
  createKbConsole: (...args: unknown[]) => createKbConsoleMock(...args),
}))

vi.mock('element-plus', () => ({
  ElMessage: { success: vi.fn(), error: vi.fn() },
}))

const STUBS = {
  'el-dialog': { template: '<div><slot /><slot name="footer" /></div>' },
  'el-form': { template: '<form @submit.prevent><slot /></form>' },
  'el-form-item': { template: '<div><slot /></div>' },
  'el-input': {
    props: ['modelValue'],
    emits: ['update:modelValue'],
    template:
      '<input :value="modelValue" @input="$emit(\'update:modelValue\', $event.target.value)" />',
  },
  'el-input-number': {
    props: ['modelValue'],
    emits: ['update:modelValue'],
    template: '<input type="number" :value="modelValue" />',
  },
  'el-radio-group': {
    props: ['modelValue'],
    emits: ['update:modelValue'],
    template: '<div class="radio-group"><slot /></div>',
  },
  'el-radio': {
    props: ['value'],
    template: '<label><input type="radio" :value="value" /><slot /></label>',
  },
  'el-checkbox-group': {
    props: ['modelValue'],
    emits: ['update:modelValue'],
    template: '<div class="format-checkbox-group" :data-count="modelValue?.length"><slot /></div>',
  },
  'el-checkbox': {
    props: ['value', 'disabled', 'modelValue'],
    template:
      '<label class="format-checkbox" :data-value="value" :data-disabled="String(Boolean(disabled))"><slot /></label>',
  },
  'el-collapse': { template: '<div><slot /></div>' },
  'el-collapse-item': { template: '<div><slot /></div>' },
  'el-button': { template: '<button type="button"><slot /></button>' },
}

describe('CreateKbDialog：structure 策略默认放行全部格式（#234）', () => {
  it('默认选中 structure 策略时展示全部五种可勾选格式，而非锁定仅 Markdown', () => {
    const wrapper = mount(CreateKbDialog, {
      props: { modelValue: true },
      global: { stubs: STUBS },
    })

    const group = wrapper.find('.format-checkbox-group')
    expect(group.exists()).toBe(true)
    expect(group.attributes('data-count')).toBe(String(KB_FORMATS.length))

    const checkboxes = wrapper.findAll('.format-checkbox')
    expect(checkboxes.map((cb) => cb.attributes('data-value'))).toEqual([...KB_FORMATS])
    expect(checkboxes.every((cb) => cb.attributes('data-disabled') === 'false')).toBe(true)
    expect(wrapper.text()).toContain('PDF（.pdf）')
    expect(wrapper.text()).toContain('HTML（.html / .htm）')
  })

  it('以默认 structure 策略提交时，allowed_formats 包含全部五种格式', async () => {
    createKbConsoleMock.mockReset()
    createKbConsoleMock.mockResolvedValue({
      kb_id: 'kb-1',
      name: '产品手册',
      tenant_id: 'tenant-1',
      split_strategy: 'structure',
      allowed_formats: [...KB_FORMATS],
      chunk_size: 512,
      section_part_max_chars: 2000,
      created_at: '2026-11-30T00:00:00Z',
    })

    const wrapper = mount(CreateKbDialog, {
      props: { modelValue: true },
      global: { stubs: STUBS },
    })

    await wrapper.find('input').setValue('产品手册')
    const createBtn = wrapper.findAll('button').find((btn) => btn.text().trim() === '创建')
    expect(createBtn).toBeDefined()
    await createBtn!.trigger('click')

    expect(createKbConsoleMock).toHaveBeenCalledTimes(1)
    expect(createKbConsoleMock).toHaveBeenCalledWith(
      expect.objectContaining({
        name: '产品手册',
        split_strategy: 'structure',
        allowed_formats: [...KB_FORMATS],
      }),
    )
  })
})
