import { ApiError } from '../lib/envelope'
import type { ConsoleMe } from '../types/console'

export type RoleLike = string | null | undefined

export type NavIconKey =
  | 'kb'
  | 'keys'
  | 'usage'
  | 'retrieve'
  | 'traces'
  | 'accounts'
  | 'plans'
  | 'audit'
  | 'models'
  | 'retrieval'
  | 'observability'
  | 'evaluation'

export interface NavChildItem {
  readonly to: string
  readonly label: string
}

export interface NavItem {
  readonly to: string
  readonly label: string
  readonly group?: string
  readonly icon?: NavIconKey
  readonly children?: readonly NavChildItem[]
}

export interface NavGroup {
  readonly title: string
  readonly items: readonly NavItem[]
}

/**
 * 用户面板五条入口（保持既有路由与顺序，匹配 `access.test.ts`）。
 */
export const USER_NAV: readonly NavItem[] = [
  { to: '/knowledge-bases', label: '知识库管理', group: '知识资产', icon: 'kb' },
  { to: '/keys', label: 'Key 与密钥配置', group: '接入与用量', icon: 'keys' },
  { to: '/usage', label: '用量', group: '接入与用量', icon: 'usage' },
  { to: '/retrieve', label: '检索调试台', group: '调试与观测', icon: 'retrieve' },
  { to: '/traces', label: '检索记录', group: '调试与观测', icon: 'traces' },
]

/**
 * 管理员导航入口（含「租户与账号」「系统参数」两个可折叠二级父级菜单）。
 */
export const ADMIN_NAV: readonly NavItem[] = [
  {
    to: '/admin/accounts',
    label: '租户与账号',
    group: '运营管理',
    icon: 'accounts',
    children: [
      { to: '/admin/accounts/register', label: '账号注册' },
      { to: '/admin/accounts', label: '账号管理' },
    ],
  },
  { to: '/admin/plans', label: '套餐管理', group: '运营管理', icon: 'plans' },
  { to: '/admin/audit', label: '审计日志', group: '运营管理', icon: 'audit' },
  { to: '/admin/models', label: '模型配置', group: '模型与检索', icon: 'models' },
  {
    to: '/admin/settings',
    label: '系统参数',
    group: '模型与检索',
    icon: 'retrieval',
    children: [
      { to: '/admin/settings/retrieval', label: '基础召回' },
      { to: '/admin/settings/query', label: '改写与分解' },
      { to: '/admin/settings/rerank', label: '重排 Rerank' },
      { to: '/admin/settings/research', label: '受控研究 Research' },
      { to: '/admin/settings/indexing', label: '解析与切块' },
      { to: '/admin/settings/evaluation', label: '评测配置' },
      { to: '/admin/settings/runtime', label: '调度与安全' },
      { to: '/admin/settings/infra', label: '基础环境' },
    ],
  },
  { to: '/admin/observability', label: '观测', group: '观测与评测', icon: 'observability' },
  { to: '/admin/traces', label: '检索记录', group: '观测与评测', icon: 'traces' },
  { to: '/admin/usage', label: '用量', group: '观测与评测', icon: 'usage' },
  {
    to: '/admin/evaluation',
    label: '检索评测',
    group: '观测与评测',
    icon: 'evaluation',
    children: [
      { to: '/admin/evaluation/standard', label: '标准指标评测' },
      { to: '/admin/evaluation/ragas', label: 'RAGAS 语义评测' },
      { to: '/admin/evaluation/datasets', label: '评测集管理' },
    ],
  },
]

/**
 * 判断某个叶子路由是否命中当前路径。
 * 特别区分 `/admin/accounts`（精确匹配）与 `/admin/accounts/register`，
 * 避免进入注册页时两个子项同时高亮。
 */
export function isNavPathActive(to: string, currentPath: string): boolean {
  if (to === '/' || to === '/admin/accounts') {
    return currentPath === to
  }
  return currentPath === to || currentPath.startsWith(`${to}/`)
}

/** 判断带子菜单的父级项是否包含当前激活路由。 */
export function isNavParentActive(item: NavItem, currentPath: string): boolean {
  if (!item.children || item.children.length === 0) {
    return isNavPathActive(item.to, currentPath)
  }
  return item.children.some((child) => isNavPathActive(child.to, currentPath))
}

export function navFor(role: RoleLike): readonly NavItem[] {
  if (role === 'admin') return ADMIN_NAV
  if (role === 'user') return USER_NAV
  return []
}

/** 按声明顺序聚合侧边栏分组，供 AppSidebar 渲染。 */
export function navGroupsFor(role: RoleLike): readonly NavGroup[] {
  const flat = navFor(role)
  const map = new Map<string, NavItem[]>()
  for (const item of flat) {
    const title = item.group ?? '工作台'
    const bucket = map.get(title)
    if (bucket !== undefined) {
      bucket.push(item)
    } else {
      map.set(title, [item])
    }
  }
  return Array.from(map.entries()).map(([title, items]) => ({ title, items }))
}

export function homePathFor(role: RoleLike): '/admin/accounts' | '/knowledge-bases' {
  return role === 'admin' ? '/admin/accounts' : '/knowledge-bases'
}

export type MeProbe =
  | { status: 'ok'; me: ConsoleMe }
  | { status: 'unauthenticated' }
  | { status: 'unavailable' }
  | { status: 'forbidden' }

export type RedirectTarget = '/login' | '/knowledge-bases' | '/admin/accounts'

export function decideRedirect({ path, me }: { path: string; me: MeProbe }): RedirectTarget | null {
  if (path === '/login') return null

  if (me.status === 'unauthenticated' || me.status === 'unavailable') return '/login'
  if (me.status === 'forbidden') return null

  const isAdminPath = path === '/admin' || path.startsWith('/admin/')
  if (me.me.account.role === 'admin') {
    return isAdminPath ? null : '/admin/accounts'
  }
  return isAdminPath ? '/knowledge-bases' : null
}

export function probeFromError(error: unknown): MeProbe {
  if (!(error instanceof ApiError)) return { status: 'unavailable' }
  if (error.code === 20010) return { status: 'unauthenticated' }
  if (error.code === -1) return { status: 'unavailable' }
  return { status: 'forbidden' }
}
