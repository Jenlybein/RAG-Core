// @vitest-environment jsdom
import { QueryClient, VueQueryPlugin } from '@tanstack/vue-query'
import { flushPromises, mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'

const adminMocks = vi.hoisted(() => ({
  fetchPlans: vi.fn(),
  createAccount: vi.fn(),
}))

const elMessageMocks = vi.hoisted(() => ({
  success: vi.fn(),
  error: vi.fn(),
}))

vi.mock('../../services/consoleAdmin', async () => {
  const actual = await vi.importActual<typeof import('../../services/consoleAdmin')>(
    '../../services/consoleAdmin',
  )
  return {
    ...actual,
    fetchPlans: adminMocks.fetchPlans,
    createAccount: adminMocks.createAccount,
  }
})

vi.mock('element-plus', () => ({
  ElMessage: elMessageMocks,
}))

import { ACCOUNTS_QUERY_KEY } from '../../services/consoleAdmin'
import type { CreateAccountData, PlanData } from '../../types/consoleAdmin'
import AccountRegisterPage from '../admin/AccountRegisterPage.vue'

const FREE_PLAN: PlanData = {
  plan_id: 1,
  code: 'free',
  name: '免费版',
  retrieve_allowed: true,
  rewrite_allowed: false,
  decompose_allowed: false,
  research_allowed: false,
  rerank_allowed: false,
  retrieve_qps: 5,
  retrieve_daily: 1000,
  rerank_qps: 0,
  rerank_daily: 0,
  llm_qps: 0,
  llm_daily: 0,
  max_top_k: 20,
  max_kb: 3,
  max_kb_per_retrieve: 2,
  max_documents_per_kb: 100,
  max_tokens_per_kb: 500000,
  chunk_daily_tokens: 100000,
  updated_at: '2026-12-01T00:00:00Z',
}

const PRO_PLAN: PlanData = {
  plan_id: 2,
  code: 'pro',
  name: '专业版',
  retrieve_allowed: true,
  rewrite_allowed: true,
  decompose_allowed: true,
  research_allowed: true,
  rerank_allowed: true,
  retrieve_qps: 30,
  retrieve_daily: 50000,
  rerank_qps: 15,
  rerank_daily: 20000,
  llm_qps: 10,
  llm_daily: 10000,
  max_top_k: 0,
  max_kb: 50,
  max_kb_per_retrieve: 10,
  max_documents_per_kb: 5000,
  max_tokens_per_kb: 20000000,
  chunk_daily_tokens: 5000000,
  updated_at: '2026-12-01T00:00:00Z',
}

const commonStubs = {
  RouterLink: {
    props: ['to'],
    template: '<a :href="to"><slot /></a>',
  },
  ElButton: {
    props: ['type', 'nativeType', 'loading', 'disabled', 'size', 'link'],
    template:
      '<button :type="nativeType || \'button\'" :disabled="disabled || loading"><slot /></button>',
  },
  ElInput: {
    props: ['modelValue', 'id', 'type', 'placeholder', 'disabled'],
    emits: ['update:modelValue', 'blur'],
    template:
      '<input :id="id" :type="type || \'text\'" :value="modelValue" :placeholder="placeholder" :disabled="disabled" @input="$emit(\'update:modelValue\', $event.target.value)" @blur="$emit(\'blur\')" />',
  },
  ElSelect: {
    props: ['modelValue', 'id', 'disabled', 'loading'],
    emits: ['update:modelValue', 'blur'],
    template:
      '<select :id="id" :value="modelValue" :disabled="disabled" @change="$emit(\'update:modelValue\', $event.target.value)" @blur="$emit(\'blur\')"><slot /></select>',
  },
  ElOption: {
    props: ['value', 'label'],
    template: '<option :value="value">{{ label }}</option>',
  },
}

function mountPage() {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  })
  const invalidateSpy = vi.spyOn(queryClient, 'invalidateQueries')
  const wrapper = mount(AccountRegisterPage, {
    global: {
      plugins: [[VueQueryPlugin, { queryClient }]],
      stubs: commonStubs,
    },
  })
  return { wrapper, queryClient, invalidateSpy }
}

beforeEach(() => {
  adminMocks.fetchPlans.mockReset()
  adminMocks.createAccount.mockReset()
  elMessageMocks.success.mockReset()
  elMessageMocks.error.mockReset()
  adminMocks.fetchPlans.mockResolvedValue({ plans: [FREE_PLAN, PRO_PLAN] })
})

describe('AccountRegisterPage：账号注册表单、套餐预览与创建后凭据交付', () => {
  it('加载套餐列表后自动选中 free，并在右侧实时预览所选套餐配额与能力位', async () => {
    const { wrapper } = mountPage()
    await flushPromises()

    const preview = wrapper.get('[data-testid="plan-preview-card"]')
    expect(preview.text()).toContain('免费版')
    expect(preview.text()).toContain('free')
    expect(preview.text()).toContain('1,000 次/天')
    expect(preview.text()).toContain('3 个')

    // 切换套餐到 pro，预览卡同步刷新
    await wrapper.get('#register-plan-code').setValue('pro')
    expect(preview.text()).toContain('专业版')
    expect(preview.text()).toContain('50,000 次/天')
    expect(preview.text()).toContain('50 个')
    expect(preview.text()).toContain('跟随平台上限')
  })

  it('支持随机生成合规租户 ID 与一键生成强密码', async () => {
    const { wrapper } = mountPage()
    await flushPromises()

    await wrapper.get('[data-testid="generate-tenant-id-btn"]').trigger('click')
    const tid = (wrapper.get('#register-tenant-id').element as HTMLInputElement).value
    expect(tid).toMatch(/^tenant_[a-z0-9]{6}$/)

    await wrapper.get('[data-testid="generate-password-btn"]').trigger('click')
    const pwd = (wrapper.get('#register-password').element as HTMLInputElement).value
    expect(pwd.length).toBeGreaterThanOrEqual(8)
    expect(/[A-Z]/.test(pwd)).toBe(true)
    expect(/[a-z]/.test(pwd)).toBe(true)
    expect(/[0-9]/.test(pwd)).toBe(true)
  })

  it('非法租户 ID 或过短密码会拦截提交并展示校验提示', async () => {
    const { wrapper } = mountPage()
    await flushPromises()

    await wrapper.get('#register-tenant-id').setValue('Invalid Tenant!')
    await wrapper.get('#register-tenant-name').setValue('测试租户')
    await wrapper.get('#register-username').setValue('demo_user')
    await wrapper.get('#register-password').setValue('short')

    await wrapper.get('form').trigger('submit')
    await flushPromises()

    expect(adminMocks.createAccount).not.toHaveBeenCalled()
    expect(wrapper.text()).toContain('须以小写字母或数字开头')
    expect(wrapper.text()).toContain('初始密码至少 8 位字符')
  })

  it('提交成功后失效账号缓存、展示一次性凭据卡片并支持一键复制与继续注册', async () => {
    const created: CreateAccountData = {
      account_id: 'acc_001',
      tenant_id: 'tenant_acme',
      tenant_name: '星辰智能',
      username: 'acme_admin',
      role: 'user',
      status: 'active',
      plan_code: 'pro',
      plan_name: '专业版',
      default_policy_id: 'pol_default_001',
    }
    adminMocks.createAccount.mockResolvedValue(created)

    const writeText = vi.fn().mockResolvedValue(undefined)
    Object.defineProperty(navigator, 'clipboard', {
      value: { writeText },
      configurable: true,
    })

    const { wrapper, invalidateSpy } = mountPage()
    await flushPromises()

    await wrapper.get('#register-tenant-id').setValue('  tenant_acme  ')
    await wrapper.get('#register-tenant-name').setValue('  星辰智能  ')
    await wrapper.get('#register-plan-code').setValue('pro')
    await wrapper.get('#register-username').setValue('  acme_admin  ')
    await wrapper.get('#register-password').setValue('StrongPass!2026')

    await wrapper.get('form').trigger('submit')
    await flushPromises()

    expect(adminMocks.createAccount).toHaveBeenCalledWith({
      tenant_id: 'tenant_acme',
      tenant_name: '星辰智能',
      plan_code: 'pro',
      username: 'acme_admin',
      password: 'StrongPass!2026',
    })
    expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ACCOUNTS_QUERY_KEY })

    const successCard = wrapper.get('[data-testid="register-success-card"]')
    expect(successCard.text()).toContain('tenant_acme')
    expect(successCard.text()).toContain('acme_admin')
    expect(successCard.text()).toContain('StrongPass!2026')
    expect(successCard.text()).toContain('pol_default_001')

    await wrapper.get('[data-testid="copy-credentials-btn"]').trigger('click')
    await flushPromises()
    expect(writeText).toHaveBeenCalledTimes(1)
    expect(writeText.mock.calls[0][0]).toContain('tenant_acme')
    expect(writeText.mock.calls[0][0]).toContain('StrongPass!2026')
    expect(writeText.mock.calls[0][0]).toContain('pol_default_001')

    await wrapper.get('[data-testid="register-next-btn"]').trigger('click')
    expect(wrapper.find('[data-testid="register-success-card"]').exists()).toBe(false)
    expect(wrapper.find('#register-tenant-id').exists()).toBe(true)
  })

  it('后端拒绝创建时展示错误提示且保留当前表单输入', async () => {
    adminMocks.createAccount.mockRejectedValue(new Error('租户 ID 已存在'))

    const { wrapper } = mountPage()
    await flushPromises()

    await wrapper.get('#register-tenant-id').setValue('tenant_dup')
    await wrapper.get('#register-tenant-name').setValue('重复租户')
    await wrapper.get('#register-username').setValue('dup_user')
    await wrapper.get('#register-password').setValue('StrongPass!2026')

    await wrapper.get('form').trigger('submit')
    await flushPromises()

    expect(wrapper.text()).toContain('租户 ID 已存在')
    expect((wrapper.get('#register-tenant-id').element as HTMLInputElement).value).toBe('tenant_dup')
  })
})
