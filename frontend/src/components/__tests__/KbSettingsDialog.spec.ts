// @vitest-environment jsdom
import { flushPromises, mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import KbSettingsDialog from '../KbSettingsDialog.vue'
import { KB_FORMATS, type KbSettingsPreview } from '../../types/knowledgeBase'

const fetchPreviewMock = vi.fn()
const updateSettingsMock = vi.fn()
const successMsgMock = vi.fn()

vi.mock('../../services/consoleKb', () => ({
  fetchKbSettingsPreview: (...args: unknown[]) => fetchPreviewMock(...args),
  updateKbSettingsConsole: (...args: unknown[]) => updateSettingsMock(...args),
}))

vi.mock('element-plus', () => ({
  ElMessage: {
    success: (...args: unknown[]) => successMsgMock(...args),
    error: vi.fn(),
  },
}))

const STUBS = {
  'el-dialog': {
    props: ['modelValue', 'title'],
    template:
      '<div v-if="modelValue" data-testid="kb-settings-dialog"><h2>{{ title }}</h2><slot /><slot name="footer" /></div>',
  },
  'el-form': { template: '<form @submit.prevent><slot /></form>' },
  'el-form-item': {
    props: ['label'],
    template: '<div class="form-item"><label>{{ label }}</label><slot /></div>',
  },
  'el-input': {
    props: ['modelValue', 'type'],
    emits: ['update:modelValue'],
    template:
      '<textarea v-if="type === \'textarea\'" :value="modelValue" @input="$emit(\'update:modelValue\', $event.target.value)" />' +
      '<input v-else :value="modelValue" @input="$emit(\'update:modelValue\', $event.target.value)" />',
  },
  'el-input-number': {
    props: ['modelValue', 'min', 'max', 'disabled'],
    emits: ['update:modelValue'],
    template:
      '<input type="number" :value="modelValue" :disabled="disabled" @input="$emit(\'update:modelValue\', Number($event.target.value))" />',
  },
  'el-radio-group': {
    props: ['modelValue', 'disabled'],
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
    template: '<div class="format-checkbox-group"><slot /></div>',
  },
  'el-checkbox': {
    props: ['value'],
    template: '<label class="format-checkbox" :data-value="value"><slot /></label>',
  },
  'el-button': {
    props: ['disabled', 'loading', 'type'],
    emits: ['click'],
    template:
      '<button type="button" :disabled="disabled" @click="$emit(\'click\')"><slot /></button>',
  },
}

function basePreview(overrides: Partial<KbSettingsPreview> = {}): KbSettingsPreview {
  return {
    kb_id: 'kb-1',
    name: '产品手册',
    description: '旧简介',
    split_strategy: 'structure',
    allowed_formats: [...KB_FORMATS],
    chunk_size: 512,
    chunk_overlap: 50,
    section_part_max_chars: 2000,
    documents_to_rebuild: 0,
    chunks_to_rebuild: 0,
    ...overrides,
  }
}

beforeEach(() => {
  fetchPreviewMock.mockReset()
  updateSettingsMock.mockReset()
  successMsgMock.mockReset()
})

describe('KbSettingsDialog：基础信息与切块设置分层保存', () => {
  it('展示「基础信息」与「切块与索引设置」两个区块，含 description、allowed_formats 与 chunk_overlap', async () => {
    fetchPreviewMock.mockResolvedValue(basePreview())

    const wrapper = mount(KbSettingsDialog, {
      props: { kbId: null },
      global: { stubs: STUBS },
    })
    await wrapper.setProps({ kbId: 'kb-1' })
    await flushPromises()

    expect(wrapper.text()).toContain('基础信息')
    expect(wrapper.text()).toContain('切块与索引设置')
    expect(wrapper.text()).toContain('切块重叠')
    expect(wrapper.text()).toContain('允许上传格式')
    expect(wrapper.text()).not.toContain('产物')
    expect(wrapper.text()).not.toContain('最新一代')
  })

  it('仅修改基础信息时直接保存（confirm=false），不请求影响预览也不展示重建确认', async () => {
    fetchPreviewMock.mockResolvedValue(basePreview())
    updateSettingsMock.mockResolvedValue({
      ...basePreview({ name: '产品手册 v2', description: '新简介' }),
      documents_dispatched: 0,
      documents_total: 0,
    })

    const wrapper = mount(KbSettingsDialog, {
      props: { kbId: null },
      global: { stubs: STUBS },
    })
    await wrapper.setProps({ kbId: 'kb-1' })
    await flushPromises()

    const nameInput = wrapper.find('[data-testid="kb-name-input"]')
    await nameInput.setValue('产品手册 v2')
    const descInput = wrapper.find('[data-testid="kb-description-input"]')
    await descInput.setValue('新简介')

    const saveBtn = wrapper.findAll('button').find((btn) => btn.text().trim() === '保存')
    expect(saveBtn).toBeDefined()
    await saveBtn!.trigger('click')
    await flushPromises()

    // 只在打开弹窗时调过 1 次 preview，保存基础信息时不额外拉取影响预览
    expect(fetchPreviewMock).toHaveBeenCalledTimes(1)
    expect(updateSettingsMock).toHaveBeenCalledTimes(1)
    expect(updateSettingsMock).toHaveBeenCalledWith(
      'kb-1',
      expect.objectContaining({
        name: '产品手册 v2',
        description: '新简介',
        confirm: false,
      }),
    )
    expect(wrapper.emitted('updated')).toEqual([['kb-1']])
  })

  it('修改切块重叠（chunk_overlap）时拉取影响预览、展示索引版本提示，确认后携带 confirm=true 提交', async () => {
    fetchPreviewMock
      .mockResolvedValueOnce(basePreview())
      .mockResolvedValueOnce(basePreview({ documents_to_rebuild: 4, chunks_to_rebuild: 38 }))
    updateSettingsMock.mockResolvedValue({
      ...basePreview({ chunk_overlap: 80 }),
      documents_dispatched: 4,
      documents_total: 4,
    })

    const wrapper = mount(KbSettingsDialog, {
      props: { kbId: null },
      global: { stubs: STUBS },
    })
    await wrapper.setProps({ kbId: 'kb-1' })
    await flushPromises()

    const overlapInput = wrapper.find('[data-testid="kb-chunk-overlap-input"]')
    await overlapInput.setValue('80')

    const saveBtn = wrapper.findAll('button').find((btn) => btn.text().trim() === '保存')
    await saveBtn!.trigger('click')
    await flushPromises()

    expect(fetchPreviewMock).toHaveBeenNthCalledWith(2, 'kb-1', {
      split_strategy: 'structure',
      chunk_size: 512,
      chunk_overlap: 80,
      section_part_max_chars: 2000,
    })
    expect(wrapper.text()).toContain('4')
    expect(wrapper.text()).toContain('38')
    expect(wrapper.text()).toContain('索引版本')
    expect(wrapper.text()).not.toContain('产物')
    expect(updateSettingsMock).not.toHaveBeenCalled()

    const confirmBtn = wrapper.findAll('button').find((btn) => btn.text().trim() === '确认并重建')
    expect(confirmBtn).toBeDefined()
    await confirmBtn!.trigger('click')
    await flushPromises()

    expect(updateSettingsMock).toHaveBeenCalledWith(
      'kb-1',
      expect.objectContaining({
        chunk_overlap: 80,
        confirm: true,
      }),
    )
    expect(wrapper.emitted('updated')).toEqual([['kb-1']])
  })

  it('chunk_overlap >= chunk_size 时前端拦截报错，不发预览与保存请求', async () => {
    fetchPreviewMock.mockResolvedValue(basePreview({ chunk_size: 300, chunk_overlap: 50 }))

    const wrapper = mount(KbSettingsDialog, {
      props: { kbId: null },
      global: { stubs: STUBS },
    })
    await wrapper.setProps({ kbId: 'kb-1' })
    await flushPromises()

    await wrapper.find('[data-testid="kb-chunk-overlap-input"]').setValue('300')
    const saveBtn = wrapper.findAll('button').find((btn) => btn.text().trim() === '保存')
    await saveBtn!.trigger('click')
    await flushPromises()

    expect(fetchPreviewMock).toHaveBeenCalledTimes(1)
    expect(updateSettingsMock).not.toHaveBeenCalled()
    expect(wrapper.find('[role="alert"]').text()).toContain('切块重叠')
  })
})
