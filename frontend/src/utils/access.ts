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

export interface NavItem {
  readonly to: string
  readonly label: string
  readonly group?: string
  readonly icon?: NavIconKey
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
 * 管理员九条入口（保持既有路由与顺序，匹配 `access.test.ts`）。
 */
export const ADMIN_NAV: readonly NavItem[] = [
  { to: '/admin/accounts', label: '账号管理', group: '运营管理', icon: 'accounts' },
  { to: '/admin/plans', label: '套餐管理', group: '运营管理', icon: 'plans' },
  { to: '/admin/audit', label: '审计日志', group: '运营管理', icon: 'audit' },
  { to: '/admin/models', label: '模型配置', group: '模型与检索', icon: 'models' },
  { to: '/admin/retrieval', label: '检索参数', group: '模型与检索', icon: 'retrieval' },
  { to: '/admin/observability', label: '观测', group: '观测与评测', icon: 'observability' },
  { to: '/admin/traces', label: '检索记录', group: '观测与评测', icon: 'traces' },
  { to: '/admin/usage', label: '用量', group: '观测与评测', icon: 'usage' },
  { to: '/admin/evaluation', label: '语义评测', group: '观测与评测', icon: 'evaluation' },
]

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
