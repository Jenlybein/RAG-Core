import { createRouter, createWebHistory, type RouteLocation } from 'vue-router'

import { queryClient } from '../lib/queryClient'
import { CONSOLE_ME_QUERY_KEY, fetchMe } from '../services/console'
import { decideRedirect, probeFromError, type MeProbe } from '../utils/access'

const routes = [
  {
    path: '/login',
    name: 'login',
    meta: { layout: 'blank' as const, title: '登录' },
    component: () => import('../views/LoginPage.vue'),
  },
  {
    path: '/',
    redirect: (to: RouteLocation) => ({ path: '/knowledge-bases', query: to.query }),
  },
  {
    path: '/knowledge-bases',
    name: 'knowledge-bases',
    meta: { title: '知识库管理' },
    component: () => import('../views/KnowledgeManagePage.vue'),
  },
  {
    path: '/keys',
    name: 'keys',
    meta: { title: 'Key 与密钥配置' },
    component: () => import('../views/KeysPage.vue'),
  },
  {
    path: '/retrieve',
    name: 'retrieve',
    meta: { title: '检索调试台' },
    component: () => import('../views/RetrievePage.vue'),
  },
  {
    path: '/traces',
    name: 'traces',
    meta: { title: '检索记录' },
    component: () => import('../views/TracesPage.vue'),
  },
  {
    path: '/usage/keys/:keyId',
    name: 'usage-key',
    meta: { title: '单把 Key 用量' },
    component: () => import('../views/UsageKeyPage.vue'),
  },
  {
    path: '/usage',
    name: 'usage',
    meta: { title: '用量与额度' },
    component: () => import('../views/UsagePage.vue'),
  },
  {
    path: '/admin/accounts/register',
    name: 'admin-accounts-register',
    meta: { requiresAuth: true, role: 'admin', title: '账号注册' },
    component: () => import('../views/admin/AccountRegisterPage.vue'),
  },
  {
    path: '/admin/accounts',
    name: 'admin-accounts',
    meta: { title: '账号管理' },
    component: () => import('../views/admin/AccountsPage.vue'),
  },
  {
    path: '/admin/plans',
    name: 'admin-plans',
    meta: { title: '套餐管理' },
    component: () => import('../views/admin/PlansPage.vue'),
  },
  {
    path: '/admin/audit',
    name: 'admin-audit',
    meta: { title: '审计日志' },
    component: () => import('../views/admin/AuditPage.vue'),
  },
  {
    path: '/admin/models',
    name: 'admin-models',
    meta: { title: '模型配置' },
    component: () => import('../views/admin/ModelsPage.vue'),
  },
  {
    path: '/admin/retrieval',
    redirect: '/admin/settings/retrieval',
  },
  {
    path: '/admin/settings',
    redirect: '/admin/settings/retrieval',
  },
  {
    path: '/admin/settings/:section(retrieval|query|rerank|research|indexing|evaluation|runtime|infra)',
    name: 'admin-settings-section',
    meta: { requiresAuth: true, role: 'admin', title: '系统参数' },
    component: () => import('../views/admin/RetrievalPage.vue'),
  },
  {
    path: '/admin/observability',
    name: 'admin-observability',
    meta: { title: '观测总览' },
    component: () => import('../views/admin/ObservabilityPage.vue'),
  },
  {
    path: '/admin/traces',
    name: 'admin-traces',
    meta: { title: '检索记录' },
    component: () => import('../views/admin/TracesPage.vue'),
  },
  {
    path: '/admin/usage',
    name: 'admin-usage',
    meta: { title: '站点用量' },
    component: () => import('../views/admin/UsagePage.vue'),
  },
  {
    path: '/admin/usage/:tenantId',
    name: 'admin-usage-tenant',
    meta: { title: '租户用量' },
    component: () => import('../views/admin/TenantUsagePage.vue'),
  },
  {
    path: '/admin/evaluation',
    redirect: '/admin/evaluation/standard',
  },
  {
    path: '/admin/evaluation/standard',
    name: 'admin-evaluation-standard',
    meta: { title: '标准指标评测' },
    props: { section: 'runs' },
    component: () => import('../views/EvaluationPage.vue'),
  },
  {
    path: '/admin/evaluation/ragas',
    name: 'admin-evaluation-ragas',
    meta: { title: 'RAGAS 语义评测' },
    props: { section: 'side-evidence' },
    component: () => import('../views/EvaluationPage.vue'),
  },
  {
    path: '/admin/evaluation/datasets',
    name: 'admin-evaluation-datasets',
    meta: { title: '评测集管理' },
    props: { section: 'datasets' },
    component: () => import('../views/EvaluationPage.vue'),
  },
  {
    path: '/:pathMatch(.*)*',
    name: 'not-found',
    meta: { title: '页面不存在' },
    component: () => import('../views/NotFoundPage.vue'),
  },
]

const router = createRouter({
  history: createWebHistory(),
  routes,
})

/**
 * 与壳层共享同一份 Vue Query 身份缓存（短窗口 10s 去重，登出/登录会显式刷新）。
 * 既保证守卫不猜身份，又彻底消除首屏与登录后连续触发 3 次 `/console/me`。
 */
async function probeMe(): Promise<MeProbe> {
  try {
    const me = await queryClient.fetchQuery({
      queryKey: CONSOLE_ME_QUERY_KEY,
      queryFn: fetchMe,
      staleTime: 10_000,
    })
    return { status: 'ok', me }
  } catch (error) {
    queryClient.removeQueries({ queryKey: CONSOLE_ME_QUERY_KEY })
    return probeFromError(error)
  }
}

router.beforeEach(async (to) => {
  // `/login` 无条件放行：短路在 `probeMe()` 之前，避免未登录访问登录页再多打一次 401/20010。
  if (to.path === '/login') return true

  const probe = await probeMe()
  const redirect = decideRedirect({ path: to.path, me: probe })

  if (redirect === null || redirect === to.path) return true

  return {
    path: redirect,
    query: probe.status === 'unavailable' ? { offline: '1' } : {},
  }
})

// 路由落定后，若焦点停留在导航栏旧项上，温和转移到主内容容器以消除残留焦点环。
router.afterEach(() => {
  const active = document.activeElement
  if (active instanceof HTMLElement && active.closest('aside, header')) {
    const main = document.getElementById('main-content')
    if (main !== null) {
      main.focus({ preventScroll: true })
    } else {
      active.blur()
    }
  }
})

export default router
