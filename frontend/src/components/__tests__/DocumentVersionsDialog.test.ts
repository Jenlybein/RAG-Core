// @vitest-environment jsdom
import { flushPromises, mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'

/**
 * 版本历史抽屉契约测试（#177 / #284）：
 * - 展示文档版本时间线、当前在线 / 待生效构建中 / 待生效失败状态；
 * - 顶部提供「+ 上传新版本」按钮，失败状态条提供「重试构建」入口；
 * - 支持任意版本正文预览与对照当前在线版本的行级 Diff；
 * - 回滚前强制确认、明说「会影响所有调用方」与零中断切换语义；
 * - 不含内部黑话（「版本行」「索引代」）。
 */

const mocks = vi.hoisted(() => ({
  fetchVersions: vi.fn(),
  rollback: vi.fn(),
  discardPending: vi.fn(),
}))

vi.mock('../../services/consoleKb', () => ({
  fetchDocumentVersionsConsole: mocks.fetchVersions,
  rollbackDocumentVersionConsole: mocks.rollback,
  discardPendingVersionConsole: mocks.discardPending,
}))

vi.mock('element-plus', () => ({
  ElMessage: { success: vi.fn(), error: vi.fn() },
}))

const { default: DocumentVersionsDialog } = await import('../DocumentVersionsDialog.vue')

const STUBS = {
  'el-drawer': {
    template: '<div><slot name="header" /><slot /><slot name="footer" /></div>',
  },
  'el-dialog': {
    props: ['title'],
    template:
      '<div><span>{{ title }}</span><slot name="header" /><slot /><slot name="footer" /></div>',
  },
  'el-button': {
    props: ['disabled'],
    template: '<button type="button" :disabled="disabled"><slot /></button>',
  },
}

const VERSIONS_PLAIN = {
  document_id: 'doc-alpha',
  current_version: 3,
  pending_version: null,
  items: [
    {
      version: 3,
      status: 'current',
      checksum: 'c'.repeat(64),
      char_count: 12,
      created_at: '2026-11-03T10:00:00',
      content: null,
    },
    {
      version: 2,
      status: 'archived',
      checksum: 'b'.repeat(64),
      char_count: 21,
      created_at: '2026-11-02T10:00:00',
      content: null,
    },
    {
      version: 1,
      status: 'archived',
      checksum: 'a'.repeat(64),
      char_count: 9,
      created_at: '2026-11-01T10:00:00',
      content: null,
    },
  ],
}

const VERSIONS_WITH_CONTENT = {
  ...VERSIONS_PLAIN,
  items: [
    { ...VERSIONS_PLAIN.items[0], content: '第 1 行\n新第 2 行' },
    { ...VERSIONS_PLAIN.items[1], content: '第 1 行\n旧第 2 行' },
    { ...VERSIONS_PLAIN.items[2], content: '最初版本内容' },
  ],
}

function mountDrawer(
  props: {
    busy?: boolean
    liveStatus?: number | null
    pendingVersion?: number | null
    errorMessage?: string | null
    hasOnlineIndex?: boolean
  } = {},
) {
  return mount(DocumentVersionsDialog, {
    props: {
      modelValue: true,
      documentId: 'doc-alpha',
      documentTitle: '积分规则',
      ...props,
    },
    global: { stubs: STUBS },
  })
}

function rollbackButtons(wrapper: ReturnType<typeof mountDrawer>) {
  return wrapper.findAll('button').filter((button) => button.text().includes('回滚到此版本'))
}

beforeEach(() => {
  mocks.fetchVersions.mockReset()
  mocks.rollback.mockReset()
  mocks.discardPending.mockReset()
  mocks.fetchVersions.mockImplementation(
    (_id: string, opts?: { includeContent?: boolean }) =>
      Promise.resolve(opts?.includeContent ? VERSIONS_WITH_CONTENT : VERSIONS_PLAIN),
  )
  mocks.rollback.mockImplementation((documentId: string, version: number) =>
    Promise.resolve({ document_id: documentId, version, previous_version: 3, status: 4 }),
  )
  mocks.discardPending.mockImplementation((documentId: string) =>
    Promise.resolve({
      document_id: documentId,
      discarded_version: 2,
      current_version: 3,
      status: 1,
    }),
  )
})

describe('DocumentVersionsDialog：抽屉时间线与入口', () => {
  it('打开时读取版本列表并显示版本号、字符数、本地时间与「上传新版本」按钮', async () => {
    const wrapper = mountDrawer()
    await flushPromises()

    expect(mocks.fetchVersions).toHaveBeenCalledTimes(1)
    expect(mocks.fetchVersions).toHaveBeenCalledWith('doc-alpha')

    const items = wrapper.findAll('[data-testid^="version-item-"]')
    expect(items).toHaveLength(3)
    expect(items[0].text()).toContain('v3')
    expect(items[0].text()).toContain('当前在线')
    expect(items[1].text()).toContain('21 字符')
    expect(items[1].text()).toContain('2026-11-02 10:00')
    expect(wrapper.text()).not.toContain('版本行')
    expect(wrapper.text()).not.toContain('索引代')

    await wrapper.get('[data-testid="drawer-upload-new-version"]').trigger('click')
    expect(wrapper.emitted('uploadNewVersion')).toHaveLength(1)
  })

  it('当前在线版本不给回滚按钮，文档索引中（busy）也不给回滚按钮', async () => {
    const idleWrapper = mountDrawer({ busy: false })
    await flushPromises()
    expect(rollbackButtons(idleWrapper)).toHaveLength(2)

    const busyWrapper = mountDrawer({ busy: true })
    await flushPromises()
    expect(rollbackButtons(busyWrapper)).toHaveLength(0)
  })

  it('支持展开任意版本正文预览与对照当前在线版本的行级 Diff', async () => {
    const wrapper = mountDrawer()
    await flushPromises()

    await wrapper.get('[data-testid="preview-btn-1"]').trigger('click')
    await flushPromises()

    expect(mocks.fetchVersions).toHaveBeenLastCalledWith('doc-alpha', { includeContent: true })
    expect(wrapper.get('[data-testid="version-preview-content"]').text()).toContain('最初版本内容')

    await wrapper.get('[data-testid="diff-btn-2"]').trigger('click')
    await flushPromises()

    const diffText = wrapper.get('[data-testid="version-diff-view"]').text()
    expect(diffText).toContain('旧第 2 行')
    expect(diffText).toContain('新第 2 行')
  })

  it('待生效版本失败时展示失败状态条并提供一键重试与取消草稿（无在线索引时隐藏取消草稿）', async () => {
    const wrapper = mountDrawer({
      liveStatus: 2,
      pendingVersion: 2,
      errorMessage: 'embedding quota exceeded',
      hasOnlineIndex: true,
    })
    await flushPromises()

    const bar = wrapper.get('[data-testid="pending-version-failed-bar"]')
    expect(bar.text()).toContain('v2')
    expect(bar.text()).toContain('构建失败')
    expect(bar.text()).toContain('embedding quota exceeded')

    await wrapper.get('[data-testid="retry-pending-version-btn"]').trigger('click')
    expect(wrapper.emitted('retryPending')).toHaveLength(1)

    await wrapper.get('[data-testid="discard-pending-version-btn"]').trigger('click')
    await flushPromises()
    expect(mocks.discardPending).toHaveBeenCalledTimes(1)
    expect(mocks.discardPending).toHaveBeenCalledWith('doc-alpha')
    expect(wrapper.emitted('pendingDiscarded')).toHaveLength(1)
    expect(mocks.fetchVersions).toHaveBeenCalledTimes(2)

    const noOnlineWrapper = mountDrawer({
      liveStatus: 2,
      pendingVersion: 2,
      errorMessage: 'embedding quota exceeded',
      hasOnlineIndex: false,
    })
    await flushPromises()
    expect(noOnlineWrapper.find('[data-testid="discard-pending-version-btn"]').exists()).toBe(false)
  })

  it('读取失败时显示错误信息，不假装空列表', async () => {
    mocks.fetchVersions.mockRejectedValue(new Error('这条文档不存在'))
    const wrapper = mountDrawer()
    await flushPromises()

    expect(wrapper.text()).toContain('这条文档不存在')
    expect(wrapper.findAll('[data-testid^="version-item-"]')).toHaveLength(0)
  })
})

describe('DocumentVersionsDialog：零中断回滚确认', () => {
  it('点「回滚到此版本」先出确认框，明说影响所有调用方且构建期间旧在线版本保持可检索', async () => {
    const wrapper = mountDrawer()
    await flushPromises()

    await rollbackButtons(wrapper)[0].trigger('click')

    expect(wrapper.text()).toContain('回滚到文档版本 v2')
    expect(wrapper.text()).toContain('会影响所有调用方')
    expect(wrapper.text()).toContain('无感切换')
    expect(mocks.rollback).not.toHaveBeenCalled()
  })

  it('确认后按所选版本号调用回滚并通知父组件刷新', async () => {
    const wrapper = mountDrawer()
    await flushPromises()

    await rollbackButtons(wrapper)[1].trigger('click')
    const confirm = wrapper
      .findAll('button')
      .find((button) => button.text().includes('确认回滚'))
    expect(confirm).toBeDefined()
    await confirm!.trigger('click')
    await flushPromises()

    expect(mocks.rollback).toHaveBeenCalledTimes(1)
    expect(mocks.rollback).toHaveBeenCalledWith('doc-alpha', 1)
    expect(wrapper.emitted('rolledBack')).toEqual([[1]])
  })

  it('后端拒绝时不发射 rolledBack 并重读版本列表', async () => {
    mocks.rollback.mockRejectedValue(new Error('该版本已是当前在线版本'))
    const wrapper = mountDrawer()
    await flushPromises()

    await rollbackButtons(wrapper)[0].trigger('click')
    await wrapper
      .findAll('button')
      .find((button) => button.text().includes('确认回滚'))!
      .trigger('click')
    await flushPromises()

    expect(mocks.rollback).toHaveBeenCalledTimes(1)
    expect(wrapper.emitted('rolledBack')).toBeUndefined()
    expect(mocks.fetchVersions).toHaveBeenCalledTimes(2)
  })
})
