// @vitest-environment jsdom
import { flushPromises, mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { ApiError } from '../../lib/envelope'

const mocks = vi.hoisted(() => ({
  createVersion: vi.fn(),
  fetchContent: vi.fn(),
  msgSuccess: vi.fn(),
  msgError: vi.fn(),
  msgInfo: vi.fn(),
}))

vi.mock('../../services/consoleKb', () => ({
  createDocumentVersionConsole: mocks.createVersion,
  fetchDocumentContentConsole: mocks.fetchContent,
}))

vi.mock('element-plus', () => ({
  ElMessage: {
    success: mocks.msgSuccess,
    error: mocks.msgError,
    info: mocks.msgInfo,
  },
}))

const { default: UpdateDocumentDialog } = await import('../UpdateDocumentDialog.vue')

const STUBS = {
  'el-dialog': {
    template: '<div><slot name="header" /><slot /><slot name="footer" /></div>',
  },
  'el-button': {
    props: ['disabled', 'loading'],
    template: '<button type="button" :disabled="disabled"><slot /></button>',
  },
}

function mountDialog(props: { allowedFormats?: string[] } = {}) {
  return mount(UpdateDocumentDialog, {
    props: {
      modelValue: true,
      documentId: 'doc-1',
      documentTitle: '操作手册',
      allowedFormats: props.allowedFormats ?? ['markdown', 'text'],
    },
    global: { stubs: STUBS },
  })
}

beforeEach(() => {
  mocks.createVersion.mockReset()
  mocks.fetchContent.mockReset()
  mocks.msgSuccess.mockReset()
  mocks.msgError.mockReset()
  mocks.msgInfo.mockReset()
  mocks.fetchContent.mockResolvedValue({
    document_id: 'doc-1',
    title: '操作手册',
    source_type: 'markdown',
    source_filename: 'manual.md',
    status: 1,
    content: '# 当前正文',
    truncated: false,
    length: 6,
  })
  mocks.createVersion.mockResolvedValue({
    document_id: 'doc-1',
    version: 2,
    previous_version: 1,
    checksum: 'a'.repeat(64),
    status: 4,
  })
})

describe('UpdateDocumentDialog：上传新文件与在线编辑正文双 Tab', () => {
  it('上传文件 Tab 校验知识库允许格式，不允许的格式阻断提交', async () => {
    const wrapper = mountDialog({ allowedFormats: ['markdown'] })
    const input = wrapper.get('[data-testid="update-doc-file-input"]')
    const pdfFile = new File(['%PDF'], 'manual.pdf', { type: 'application/pdf' })
    Object.defineProperty(input.element, 'files', { value: [pdfFile], configurable: true })
    await input.trigger('change')

    expect(wrapper.get('[data-testid="file-format-error"]').text()).toContain('不接受 pdf')
    expect(wrapper.get('[data-testid="update-doc-submit"]').attributes('disabled')).toBeDefined()
  })

  it('切换到在线编辑正文 Tab 预载当前正文并提交创建新版本', async () => {
    const wrapper = mountDialog()
    await wrapper.get('[data-testid="tab-edit-text"]').trigger('click')
    await flushPromises()

    expect(mocks.fetchContent).toHaveBeenCalledWith('doc-1')
    const textarea = wrapper.get('[data-testid="update-doc-textarea"]')
    expect((textarea.element as HTMLTextAreaElement).value).toBe('# 当前正文')

    await textarea.setValue('# 更新后的正文')
    await wrapper.get('[data-testid="update-doc-submit"]').trigger('click')
    await flushPromises()

    expect(mocks.createVersion).toHaveBeenCalledWith({
      document_id: 'doc-1',
      content: '# 更新后的正文',
    })
    expect(wrapper.emitted('updated')).toHaveLength(1)
    expect(mocks.msgSuccess).toHaveBeenCalled()
  })

  it('提交内容未变（20031）时温和提示并保持弹窗开启', async () => {
    mocks.createVersion.mockRejectedValue(
      new ApiError(20031, 'console', 'unchanged'),
    )
    const wrapper = mountDialog()
    await wrapper.get('[data-testid="tab-edit-text"]').trigger('click')
    await flushPromises()

    await wrapper.get('[data-testid="update-doc-submit"]').trigger('click')
    await flushPromises()

    expect(wrapper.get('[data-testid="version-unchanged-notice"]').text()).toContain('一致')
    expect(mocks.msgInfo).toHaveBeenCalled()
    expect(wrapper.emitted('updated')).toBeUndefined()
  })
})
