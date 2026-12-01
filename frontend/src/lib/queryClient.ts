import { QueryClient } from '@tanstack/vue-query'

/**
 * 全站共享的 Vue Query 客户端单例。
 *
 * 把它抽成独立模块而不是让 `VueQueryPlugin` 内部隐式创建：
 * 路由守卫（`router/index.ts`）、登录页（`LoginPage.vue`）和壳层（`AppHeader` / `AppSidebar`）
 * 都能读写同一份 `CONSOLE_ME_QUERY_KEY` 缓存，彻底消灭启动与登录时连续打 3 次 `/console/me`。
 */
export const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      refetchOnWindowFocus: false,
    },
  },
})
