import { describe, expect, it } from 'vitest'

import { ApiError } from '../../lib/envelope'
import type { ConsoleMe } from '../../types/console'
import {
  decideRedirect,
  isNavParentActive,
  isNavPathActive,
  navFor,
  navGroupsFor,
  probeFromError,
} from '../access'

/**
 * 这些用例钉的是「谁能看见哪几个入口」与「拦到哪一页」这两条产品规则，
 * 不碰组件渲染：顶栏与守卫都只是这两个纯函数的调用方。
 */

function meOf(role: string, tenantId: string | null): ConsoleMe {
  return {
    account: {
      account_id: `${role}-1`,
      username: `${role}-1`,
      role,
      status: 'active',
      tenant_id: tenantId,
    },
    tenant: null,
    plan: null,
    usage: null,
    llm_usage: null,
    rerank_usage: null,
  chunk_usage: null,
  }
}

const normalMe = meOf('user', 'tenant-a')
const adminMe = meOf('admin', null)

describe('navFor：入口按角色分流，未知身份一个入口都不给', () => {
  it('普通账号拿到用户面板的五条入口', () => {
    // 建库与上传已并入「知识库管理」，入口数跟着页面数走。
    // 第四条 `/traces`（检索记录）回答「已经发生过什么」。
    // 第 13 步：语义评测是平台自检工具，搬到管理员后台，用户面板不再有它。
    // 第 14 步：`/usage`（用量）排在 Key 之后——先管 Key，再看它用了多少。
    expect(navFor('user').map((item) => item.to)).toEqual([
      '/knowledge-bases',
      '/keys',
      '/usage',
      '/retrieve',
      '/traces',
    ])
  })

  it('用户面板不再直接暴露根路径：`/` 只做重定向', () => {
    expect(navFor('user').map((item) => item.to)).not.toContain('/')
  })

  it('管理员只拿管理员入口，绝不混入用户面板的路由', () => {
    const items = navFor('admin')

    // 具体条数由 #95/#96 往 ADMIN_NAV 里补，所以这里不钉死数量；
    // 但「一条都不能是用户面板路径」是身份隔离的底线。
    expect(items.length).toBeGreaterThan(0)
    for (const item of items) {
      expect(item.to.startsWith('/admin')).toBe(true)
    }
    expect(items.map((item) => item.to)).not.toContain('/keys')
    expect(items.map((item) => item.to)).not.toContain('/retrieve')
  })

  it.each([null, undefined, '', 'admin-lite', 'guest'])(
    '未知角色 %s 不渲染任何入口',
    (role) => {
      expect(navFor(role)).toEqual([])
    },
  )

  it('管理员入口包含「租户与账号」与「系统参数」两个可折叠二级父级菜单', () => {
    const adminNav = navFor('admin')
    expect(adminNav.map((item) => item.to)).toEqual([
      '/admin/accounts',
      '/admin/plans',
      '/admin/audit',
      '/admin/models',
      '/admin/settings',
      '/admin/observability',
      '/admin/traces',
      '/admin/usage',
      '/admin/evaluation',
    ])

    const accountsParent = adminNav.find((item) => item.to === '/admin/accounts')
    expect(accountsParent?.label).toBe('租户与账号')
    expect(accountsParent?.children).toEqual([
      { to: '/admin/accounts/register', label: '账号注册' },
      { to: '/admin/accounts', label: '账号管理' },
    ])

    const settingsParent = adminNav.find((item) => item.to === '/admin/settings')
    expect(settingsParent?.label).toBe('系统参数')
    expect(settingsParent?.children).toEqual([
      { to: '/admin/settings/retrieval', label: '基础召回' },
      { to: '/admin/settings/query', label: '改写与分解' },
      { to: '/admin/settings/rerank', label: '重排 Rerank' },
      { to: '/admin/settings/research', label: '受控研究 Research' },
      { to: '/admin/settings/indexing', label: '解析与切块' },
      { to: '/admin/settings/evaluation', label: '评测配置' },
      { to: '/admin/settings/runtime', label: '调度与安全' },
      { to: '/admin/settings/infra', label: '基础环境' },
    ])

    // 所有子路由都落在 /admin/ 下，且分组结构完整
    const groups = navGroupsFor('admin')
    expect(groups.map((g) => g.title)).toEqual(['运营管理', '模型与检索', '观测与评测'])
    for (const item of adminNav) {
      for (const child of item.children ?? []) {
        expect(child.to.startsWith('/admin/')).toBe(true)
      }
    }
  })

  it('isNavPathActive 严格区分 /admin/accounts 与 /admin/accounts/register，避免同时高亮', () => {
    expect(isNavPathActive('/admin/accounts', '/admin/accounts')).toBe(true)
    expect(isNavPathActive('/admin/accounts', '/admin/accounts/register')).toBe(false)
    expect(isNavPathActive('/admin/accounts/register', '/admin/accounts/register')).toBe(true)
    expect(isNavPathActive('/admin/accounts/register', '/admin/accounts')).toBe(false)

    expect(isNavPathActive('/admin/settings/retrieval', '/admin/settings/retrieval')).toBe(true)
    expect(isNavPathActive('/admin/settings/query', '/admin/settings/retrieval')).toBe(false)
    expect(isNavPathActive('/admin/usage', '/admin/usage/tenant_1')).toBe(true)

    const accountsParent = navFor('admin').find((item) => item.to === '/admin/accounts')!
    expect(isNavParentActive(accountsParent, '/admin/accounts/register')).toBe(true)
    expect(isNavParentActive(accountsParent, '/admin/accounts')).toBe(true)
    expect(isNavParentActive(accountsParent, '/admin/plans')).toBe(false)

    const settingsParent = navFor('admin').find((item) => item.to === '/admin/settings')!
    expect(isNavParentActive(settingsParent, '/admin/settings/rerank')).toBe(true)
    expect(isNavParentActive(settingsParent, '/admin/settings/research')).toBe(true)
    expect(isNavParentActive(settingsParent, '/admin/models')).toBe(false)
  })
})

describe('decideRedirect：守卫的判定全在这里，页面只做执行', () => {
  it('/login 永远放行，否则登录页自己会把自己拦住', () => {
    expect(decideRedirect({ path: '/login', me: { status: 'unauthenticated' } })).toBeNull()
    expect(decideRedirect({ path: '/login', me: { status: 'unavailable' } })).toBeNull()
  })

  it('未登录（20010）访问任何业务页都跳登录页', () => {
    expect(decideRedirect({ path: '/', me: { status: 'unauthenticated' } })).toBe('/login')
    expect(decideRedirect({ path: '/retrieve', me: { status: 'unauthenticated' } })).toBe('/login')
  })

  it('后端连不上时也跳登录页，只是提示不同（拿不到业务码，按未认证兜底）', () => {
    expect(decideRedirect({ path: '/keys', me: { status: 'unavailable' } })).toBe('/login')
  })

  it('普通账号进管理员路由被拦回知识库列表', () => {
    for (const path of ['/admin/accounts', '/admin/plans', '/admin/audit']) {
      expect(decideRedirect({ path, me: { status: 'ok', me: normalMe } })).toBe('/knowledge-bases')
    }
  })

  it('管理员进用户面板路由被拦回管理员首页（管理员 tenant_id 为空，那些接口对他是 20011）', () => {
    expect(decideRedirect({ path: '/keys', me: { status: 'ok', me: adminMe } })).toBe(
      '/admin/accounts',
    )
    expect(decideRedirect({ path: '/', me: { status: 'ok', me: adminMe } })).toBe('/admin/accounts')
  })

  it('角色与路径对得上时放行（返回 null）', () => {
    expect(decideRedirect({ path: '/knowledge-bases', me: { status: 'ok', me: normalMe } })).toBeNull()
    expect(decideRedirect({ path: '/', me: { status: 'ok', me: normalMe } })).toBeNull()
    for (const path of ['/admin/accounts', '/admin/plans', '/admin/audit']) {
      expect(decideRedirect({ path, me: { status: 'ok', me: adminMe } })).toBeNull()
    }
  })

  it('20011 永不触发跳登录：那是「没权限 / 缺防跨站头」，会话还活着', () => {
    const probe = probeFromError(
      new ApiError(20011, 'console', 'missing x-requested-with header'),
    )

    expect(probe.status).toBe('forbidden')
    expect(decideRedirect({ path: '/admin/accounts', me: probe })).toBeNull()
    expect(decideRedirect({ path: '/keys', me: probe })).toBeNull()
  })
})

describe('probeFromError：把控制面失败折成守卫能读的三种结论', () => {
  it('20010 是「没会话」，跳登录', () => {
    expect(probeFromError(new ApiError(20010, 'console', 'missing console session'))).toEqual({
      status: 'unauthenticated',
    })
  })

  it('code=-1 表示没拿到业务码（连不上后端 / 非信封响应）', () => {
    expect(probeFromError(new ApiError(-1, 'console', '', '连不上后端'))).toEqual({
      status: 'unavailable',
    })
  })

  it('非 ApiError 的意外异常同样按「拿不到业务码」处理，不让页面白屏', () => {
    expect(probeFromError(new TypeError('Failed to fetch'))).toEqual({ status: 'unavailable' })
  })
})
