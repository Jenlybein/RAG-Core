import { consoleHttp } from '../lib/consoleHttp'
import type { TraceLookup } from '../types/feedback'
import type { RetrievalWaterfall } from '../types/traceWaterfall'

/**
 * 控制面「按 `log_id` 读回瀑布」接口（租户 + 管理员双端）。
 *
 * 全部走会话身份（`console_session` cookie），观测服务的密钥留在服务端，绝不下发浏览器。
 */
export function waterfallPath(logId: string): string {
  return `/console/retrieval-traces/${encodeURIComponent(logId)}/waterfall`
}

export function adminWaterfallPath(logId: string): string {
  return `/console/admin/retrieval-traces/${encodeURIComponent(logId)}/waterfall`
}

/** 租户端按 `log_id` 取瀑布；「未启用 / 无记录」也是成功响应（`code=0`），不是异常。 */
export function fetchWaterfall(
  logId: string,
  signal?: AbortSignal,
): Promise<RetrievalWaterfall> {
  return consoleHttp.get<RetrievalWaterfall>(waterfallPath(logId), { signal })
}

/** 管理员端按 `log_id` 取任意租户瀑布（只读，不限租户归属）。 */
export function fetchAdminWaterfall(
  logId: string,
  signal?: AbortSignal,
): Promise<RetrievalWaterfall> {
  return consoleHttp.get<RetrievalWaterfall>(adminWaterfallPath(logId), { signal })
}

/**
 * 按 `trace_id` 反查 `log_id`（`GET /console/retrieval-traces`，#106）。
 */
export function resolveLogId(traceId: string): Promise<TraceLookup> {
  return consoleHttp.get<TraceLookup>('/console/retrieval-traces', {
    params: { trace_id: traceId },
  })
}
