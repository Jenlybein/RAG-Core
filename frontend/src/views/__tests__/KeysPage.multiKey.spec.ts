// @vitest-environment jsdom
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { nextTick, ref } from 'vue'

import type { IssuedKeyData, KeyData, KeyPolicyData, KeyPolicyGroupData } from '../../types/key'

const routerMocks = vi.hoisted(() => ({
  push: vi.fn(),
  replace: vi.fn(),
}))

const queryMocks = vi.hoisted(() => ({
  invalidateQueries: vi.fn().mockResolvedValue(undefined),
  policiesData: null as unknown,
  keysData: null as unknown,
}))

const serviceMocks = vi.hoisted(() => ({
  createKey: vi.fn(),
  deleteKey: vi.fn(),
  deleteKeyPolicy: vi.fn(),
  patchPolicy: vi.fn(),
  regenerateKey: vi.fn(),
  revokePreviousKey: vi.fn(),
}))

const messageMocks = vi.hoisted(() => ({
  info: vi.fn(),
  warning: vi.fn(),
  success: vi.fn(),
  error: vi.fn(),
}))

vi.mock('vue-router', () => ({
  useRoute: () => ({ query: {} }),
  useRouter: () => routerMocks,
}))

vi.mock('@tanstack/vue-query', () => ({
  useQuery: (opts: { queryKey: readonly string[] }) => {
    const key = opts.queryKey[0]
    if (key === 'key-policies') {
      return { data: queryMocks.policiesData, isPending: ref(false), error: ref(null) }
    }
    if (key === 'keys') {
      return { data: queryMocks.keysData, isPending: ref(false), error: ref(null) }
    }
    return { data: ref(null), isPending: ref(false), error: ref(null) }
  },
  useQueryClient: () => ({ invalidateQueries: queryMocks.invalidateQueries }),
}))

vi.mock('../../services/keyService', () => ({
  KEYS_QUERY_KEY: ['keys'] as const,
  KEY_POLICIES_QUERY_KEY: ['key-policies'] as const,
  fetchKeys: vi.fn(),
  fetchKeyPolicies: vi.fn(),
  createKey: serviceMocks.createKey,
  issueKey: serviceMocks.createKey,
  deleteKey: serviceMocks.deleteKey,
  deleteKeyPolicy: serviceMocks.deleteKeyPolicy,
  patchPolicy: serviceMocks.patchPolicy,
  regenerateKey: serviceMocks.regenerateKey,
  revokePreviousKey: serviceMocks.revokePreviousKey,
}))

vi.mock('element-plus', () => ({
  ElMessage: messageMocks,
}))

import KeyPolicyEditor from '../../components/KeyPolicyEditor.vue'
import KeysPage from '../KeysPage.vue'

function makePolicy(overrides: Partial<KeyPolicyData> = {}): KeyPolicyData {
  return {
    policy_id: 'policy_shared',
    name: '线上生产策略',
    allowed_kb_ids: ['kb_1', 'kb_2'],
    retrieve_allowed: true,
    rewrite_allowed: true,
    decompose_allowed: false,
    research_allowed: false,
    rerank_allowed: true,
    retrieve_qps: 10,
    retrieve_daily: 5000,
    rerank_qps: 5,
    rerank_daily: 1000,
    llm_qps: 2,
    llm_daily: 500,
    retrieval_mode: 'hybrid',
    retrieval_top_k: 5,
    retrieval_rerank: true,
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
  }
}

const SHARED_POLICY = makePolicy()
const IDLE_POLICY = makePolicy({
  policy_id: 'policy_idle',
  name: '旧版测试策略',
  allowed_kb_ids: ['kb_1'],
  rewrite_allowed: false,
  rerank_allowed: false,
})

const GROUPS: KeyPolicyGroupData[] = [
  {
    policy: SHARED_POLICY,
    key_count: 2,
    keys: [
      {
        key_id: 'key_a',
        label: '华东节点 A',
        key_masked: 'rc_live_…11111',
        status: 'active',
        created_at: '2026-12-01T08:00:00Z',
        prev_key_masked: null,
        prev_key_expires_at: null,
        rotated_at: null,
      },
      {
        key_id: 'key_b',
        label: '华北节点 B',
        key_masked: 'rc_live_…22222',
        status: 'active',
        created_at: '2026-12-02T09:30:00Z',
        prev_key_masked: null,
        prev_key_expires_at: null,
        rotated_at: null,
      },
    ],
  },
  {
    policy: IDLE_POLICY,
    key_count: 0,
    keys: [],
  },
]

const FLAT_KEYS: KeyData[] = [
  {
    key_id: 'key_a',
    label: '华东节点 A',
    key_masked: 'rc_live_…11111',
    status: 'active',
    policy: SHARED_POLICY,
    prev_key_masked: null,
    prev_key_expires_at: null,
    rotated_at: null,
  },
  {
    key_id: 'key_b',
    label: '华北节点 B',
    key_masked: 'rc_live_…22222',
    status: 'active',
    policy: SHARED_POLICY,
    prev_key_masked: null,
    prev_key_expires_at: null,
    rotated_at: null,
  },
]

function mountKeysPage() {
  setActivePinia(createPinia())
  return mount(KeysPage, {
    global: {
      stubs: {
        RouterLink: { props: ['to'], template: '<a :href="to"><slot /></a>' },
        'el-card': { template: '<div class="el-card"><slot name="header" /><slot /></div>' },
        'el-dialog': {
          props: ['modelValue', 'title'],
          template: '<div v-if="modelValue" :data-dialog-title="title"><slot /><slot name="footer" /></div>',
        },
        'el-drawer': {
          props: ['modelValue', 'title'],
          template: '<div v-if="modelValue" data-testid="policy-drawer" :data-drawer-title="title"><slot /></div>',
        },
        'el-form': { template: '<form><slot /></form>' },
        'el-form-item': { props: ['label'], template: '<div><label>{{ label }}</label><slot /></div>' },
        'el-input': {
          props: ['modelValue', 'placeholder', 'size', 'clearable', 'maxlength', 'showWordLimit'],
          emits: ['update:modelValue'],
          template:
            '<input :value="modelValue" :placeholder="placeholder" @input="$emit(\'update:modelValue\', $event.target.value)" />',
        },
        'el-select': {
          props: ['modelValue'],
          emits: ['update:modelValue'],
          template:
            '<select :value="modelValue" @change="$emit(\'update:modelValue\', $event.target.value)"><slot /></select>',
        },
        'el-option': {
          props: ['label', 'value'],
          template: '<option :value="value">{{ label }}</option>',
        },
        'el-tooltip': { template: '<span><slot /></span>' },
        'el-button': {
          props: ['disabled', 'type', 'loading'],
          emits: ['click'],
          template:
            '<button :disabled="disabled" @click="$emit(\'click\')"><slot /></button>',
        },
        PageHeader: { template: '<header><slot name="actions" /></header>' },
        KeyPolicyEditor: {
          name: 'KeyPolicyEditorStub',
          props: ['modelValue'],
          emits: ['update:modelValue'],
          template: '<div data-testid="editor-stub" />',
        },
        ConfirmDialog: {
          name: 'ConfirmDialogStub',
          props: ['modelValue', 'title', 'message'],
          emits: ['update:modelValue', 'confirm'],
          template:
            '<div v-if="modelValue" :data-confirm-title="title"><p>{{ message }}</p><button data-testid="confirm-ok" @click="$emit(\'confirm\')">确认</button></div>',
        },
        OneTimeKeyDialog: {
          name: 'OneTimeKeyDialogStub',
          props: ['modelValue', 'mode', 'plaintext'],
          emits: ['update:modelValue', 'cancel', 'confirm', 'debug'],
          template:
            '<div v-if="modelValue" data-testid="one-time-dialog" :data-mode="mode" :data-plaintext="plaintext ?? \'\'" />',
        },
      },
    },
  })
}

beforeEach(() => {
  queryMocks.policiesData = ref<KeyPolicyGroupData[]>(GROUPS)
  queryMocks.keysData = ref<KeyData[]>(FLAT_KEYS)
  queryMocks.invalidateQueries.mockClear()
  serviceMocks.createKey.mockReset()
  serviceMocks.deleteKey.mockReset()
  serviceMocks.deleteKeyPolicy.mockReset()
  serviceMocks.patchPolicy.mockReset()
  serviceMocks.regenerateKey.mockReset()
  serviceMocks.revokePreviousKey.mockReset()
  messageMocks.info.mockClear()
  messageMocks.warning.mockClear()
  messageMocks.success.mockClear()
  messageMocks.error.mockClear()
})

describe('KeysPage 多 Key 策略分组与复用（#307）', () => {
  it('展示单一「按策略分组」卡片，支持展开/收起密钥列表，仅空闲策略显示删除按钮', async () => {
    const wrapper = mountKeysPage()

    expect(wrapper.find('[data-testid="grouped-view"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="view-mode-flat"]').exists()).toBe(false)
    const cards = wrapper.findAll('[data-testid="policy-group-card"]')
    expect(cards).toHaveLength(2)

    // 第一张卡：共享策略（2 把 Key），默认展开，不显示删除按钮
    expect(cards[0].text()).toContain('线上生产策略')
    expect(cards[0].text()).toContain('2 把 Key')
    expect(cards[0].text()).toContain('2 个知识库')
    expect(cards[0].text()).toContain('检索')
    expect(cards[0].text()).toContain('改写')
    expect(cards[0].text()).toContain('重排')
    expect(cards[0].findAll('[data-testid="policy-key-row"]')).toHaveLength(2)
    expect(cards[0].find('[data-testid="delete-policy-btn"]').exists()).toBe(false)

    // 点击折叠开关可收起/重新展开 Key 列表
    const toggleBtn = cards[0].find('[data-testid="policy-group-toggle"]')
    expect(toggleBtn.attributes('aria-expanded')).toBe('true')
    await toggleBtn.trigger('click')
    await nextTick()
    expect(toggleBtn.attributes('aria-expanded')).toBe('false')
    expect(cards[0].find('[data-testid="policy-keys-collapse"]').classes()).not.toContain('is-open')
    await toggleBtn.trigger('click')
    await nextTick()
    expect(toggleBtn.attributes('aria-expanded')).toBe('true')

    // 第二张卡：空闲策略（0 把 Key），显示空闲标签与删除按钮
    expect(cards[1].text()).toContain('旧版测试策略')
    expect(cards[1].find('[data-testid="policy-idle-badge"]').text()).toContain('空闲')
    expect(cards[1].find('[data-testid="delete-policy-btn"]').exists()).toBe(true)
  })

  it('策略卡片点击「+ 签发新 Key」走 policy_id 复用签发并直接展示一次性明文 Key', async () => {
    const issued: IssuedKeyData = {
      key_id: 'key_c',
      label: '预发节点 C',
      key_masked: 'rc_live_…33333',
      status: 'active',
      policy: SHARED_POLICY,
      prev_key_masked: null,
      prev_key_expires_at: null,
      rotated_at: null,
      key_plaintext: 'rc_live_key_c.secretplaintext',
    }
    serviceMocks.createKey.mockResolvedValue(issued)

    const wrapper = mountKeysPage()
    await wrapper.findAll('[data-testid="quick-issue-btn"]')[0].trigger('click')
    await nextTick()

    const input = wrapper.find('[data-testid="quick-issue-label-input"]')
    await input.setValue('预发节点 C')
    await wrapper.find('[data-testid="quick-issue-submit-btn"]').trigger('click')
    await flushPromises()

    expect(serviceMocks.createKey).toHaveBeenCalledWith({
      label: '预发节点 C',
      policy_id: 'policy_shared',
    })
    expect(queryMocks.invalidateQueries).toHaveBeenCalledWith({ queryKey: ['keys'] })
    expect(queryMocks.invalidateQueries).toHaveBeenCalledWith({ queryKey: ['key-policies'] })

    const dialog = wrapper.find('[data-testid="one-time-dialog"]')
    expect(dialog.exists()).toBe(true)
    expect(dialog.attributes('data-plaintext')).toBe('rc_live_key_c.secretplaintext')
  })

  it('空闲策略可确认删除并失效两个缓存', async () => {
    serviceMocks.deleteKeyPolicy.mockResolvedValue({ policy_id: 'policy_idle', deleted: true })

    const wrapper = mountKeysPage()
    await wrapper.find('[data-testid="delete-policy-btn"]').trigger('click')
    await nextTick()

    await wrapper.find('[data-confirm-title="删除空闲策略"] [data-testid="confirm-ok"]').trigger('click')
    await nextTick()

    expect(serviceMocks.deleteKeyPolicy).toHaveBeenCalledWith('policy_idle')
    expect(queryMocks.invalidateQueries).toHaveBeenCalledWith({ queryKey: ['keys'] })
    expect(queryMocks.invalidateQueries).toHaveBeenCalledWith({ queryKey: ['key-policies'] })
    expect(messageMocks.success).toHaveBeenCalledWith('空闲策略已删除')
  })

  it('编辑被 ≥2 把 Key 共用的策略时展示影响范围警示条，保存后提示生效 Key 数量', async () => {
    serviceMocks.patchPolicy.mockResolvedValue({
      policy_id: 'policy_shared',
      before: { retrieval_top_k: 5 },
      after: { retrieval_top_k: 8 },
      changed: ['retrieval_top_k'],
      affected_key_count: 2,
    })

    const wrapper = mountKeysPage()
    await wrapper.findAll('[data-testid="edit-policy-btn"]')[0].trigger('click')
    await nextTick()

    const warn = wrapper.find('[data-testid="shared-policy-warning"]')
    expect(warn.exists()).toBe(true)
    expect(warn.text()).toContain('此策略正被 2 把密钥共用')
    expect(warn.text()).toContain('华东节点 A')
    expect(warn.text()).toContain('华北节点 B')

    const editor = wrapper.findComponent({ name: 'KeyPolicyEditorStub' })
    editor.vm.$emit('update:modelValue', { ...SHARED_POLICY, retrieval_top_k: 8 })
    await nextTick()

    const saveBtn = wrapper
      .findAll('button')
      .find((b) => b.text().trim() === '保存配置')!
    await saveBtn.trigger('click')
    await nextTick()

    expect(serviceMocks.patchPolicy).toHaveBeenCalledWith('policy_shared', { retrieval_top_k: 8 })
    expect(messageMocks.success).toHaveBeenCalledWith('策略已更新，已对 2 把密钥生效')
  })

  it('顶部搜索框支持按备注名或策略名过滤，命中时自动展开策略卡片', async () => {
    const wrapper = mountKeysPage()

    // 先手动收起第一张卡片
    await wrapper.find('[data-testid="policy-group-toggle"]').trigger('click')
    await nextTick()
    expect(wrapper.find('[data-testid="policy-keys-collapse"]').classes()).not.toContain('is-open')

    // 输入 Key 备注关键字，自动过滤且展开对应策略卡片
    await wrapper.find('[data-testid="keys-search-input"]').setValue('华北')
    await nextTick()
    expect(wrapper.findAll('[data-testid="policy-group-card"]')).toHaveLength(1)
    expect(wrapper.find('[data-testid="policy-keys-collapse"]').classes()).toContain('is-open')
    const rows = wrapper.findAll('[data-testid="policy-key-row"]')
    expect(rows).toHaveLength(1)
    expect(rows[0].text()).toContain('华北节点 B')
  })

  it('全局「+ 新建密钥」抽屉支持切换「复用已有策略」并展示只读策略预览', async () => {
    const wrapper = mountKeysPage()
    await wrapper.find('[data-testid="global-issue-btn"]').trigger('click')
    await nextTick()

    expect(wrapper.find('[data-testid="editor-stub"]').exists()).toBe(true)

    await wrapper.find('[data-testid="issue-mode-reuse"]').trigger('click')
    await nextTick()

    expect(wrapper.find('[data-testid="editor-stub"]').exists()).toBe(false)
    const preview = wrapper.find('[data-testid="reuse-policy-preview"]')
    expect(preview.exists()).toBe(true)
    expect(preview.text()).toContain('线上生产策略')
    expect(preview.text()).toContain('2 个知识库')
  })

  it('KeyPolicyEditor 限额区通过 ⓘ 提示展示单把密钥独立计量说明', () => {
    const wrapper = mount(KeyPolicyEditor, {
      props: {
        kbOptions: [{ kb_id: 'kb_1', name: '知识库 A' }],
        plan: null,
        modelValue: SHARED_POLICY,
      },
      global: {
        stubs: {
          'el-form': { template: '<form><slot /></form>' },
          'el-dropdown': { template: '<div><slot /><slot name="dropdown" /></div>' },
          'el-dropdown-menu': { template: '<div><slot /></div>' },
          'el-dropdown-item': { template: '<div><slot /></div>' },
          'el-select': { template: '<select><slot /></select>' },
          'el-option': { template: '<option />' },
          'el-input-number': { template: '<input />' },
          'el-tooltip': { template: '<span><slot /><slot name="content" /></span>' },
          'el-switch': { template: '<span />' },
          'el-checkbox': { template: '<label><slot /></label>' },
          'el-collapse': { template: '<div><slot /></div>' },
          'el-collapse-item': { template: '<div><slot name="title" /><slot /></div>' },
          'el-button': { template: '<button><slot /></button>' },
        },
      },
    })

    expect(wrapper.find('[data-testid="per-key-quota-note"]').text()).toContain(
      '此处限额按单把密钥独立计量（共用同一策略的每把 Key 各自享有该上限，总消耗仍受租户套餐封顶）。',
    )
  })
})
