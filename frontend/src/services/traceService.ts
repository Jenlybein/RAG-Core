import { consoleHttp } from '../lib/consoleHttp'

/**
 * 检索记录搜索与观测配置（控制面，租户 + 管理员双端复用）。
 *
 * **这里没有原文**：归属索引不落盘查询原文与切片正文（ADR-0021），列表与详情只返回
 * 结构化追踪字段与人工评分备注。
 */

export type TraceEndpointFilter = 'all' | 'retrieve' | 'rewrite' | 'decompose' | 'research'
export type TraceOutcomeFilter = 'all' | 'ok' | 'error' | 'degraded' | 'empty' | 'abnormal'
export type TraceRatingFilter = 'all' | 'rated' | 'unrated' | 'low' | '1' | '2' | '3' | '4' | '5'
export type TraceSortOption = 'created_desc' | 'latency_desc' | 'score_asc'

export interface RecentTrace {
  log_id: string
  trace_id: string
  created_at: string | null
  endpoint: string | null
  code: number | null
  key_id: string | null
  key_label: string | null
  kb_ids: string[]
  kb_names: string[]
  kb_count: number
  top_k: number | null
  hit_count: number
  latency_ms: number | null
  degraded_reason: string | null
  empty_reason: string | null
  /** 已打的分数；**未评分是 `null`，不是 0**（1~5 的取值域里没有 0）。 */
  score: number | null
  comment: string | null
  doc_versions: Record<string, number>
  index_generations: Record<string, number>
  meter_r: number
  meter_rr: number
  meter_llm: number
  /** 管理员全站列表附带的租户归属。 */
  tenant_id?: string
  tenant_name?: string | null
}

export interface TraceSearchSummary {
  total: number
  abnormal_count: number
  rated_count: number
  avg_latency_ms: number | null
}

export interface RecentTracesPayload {
  items: RecentTrace[]
  total: number
  page: number
  page_size: number
  limit: number
  summary: TraceSearchSummary
}

export interface TraceSearchParams {
  q?: string
  endpoint?: TraceEndpointFilter
  outcome?: TraceOutcomeFilter
  code?: number | null
  kb_id?: string
  key_id?: string
  tenant_id?: string
  rating?: TraceRatingFilter
  since?: string
  until?: string
  min_latency_ms?: number | null
  sort?: TraceSortOption
  page?: number
  page_size?: number
}

export interface RuntimeInfo {
  /** `jsonl` / `langfuse` / `none`，原样来自 `TRACE_SINK`。 */
  trace_sink: string
  /** 观测栈 UI 的对外地址；只有去向真是 `langfuse` 时才非空。 */
  langfuse_host: string | null
  /** 数据面是否开着真实鉴权。 */
  auth_enabled: boolean
}

function cleanParams(params: TraceSearchParams): Record<string, string | number> {
  const out: Record<string, string | number> = {}
  if (params.q && params.q.trim() !== '') out.q = params.q.trim()
  if (params.endpoint && params.endpoint !== 'all') out.endpoint = params.endpoint
  if (params.outcome && params.outcome !== 'all') out.outcome = params.outcome
  if (params.code !== undefined && params.code !== null && Number.isFinite(params.code)) {
    out.code = params.code
  }
  if (params.kb_id && params.kb_id.trim() !== '') out.kb_id = params.kb_id.trim()
  if (params.key_id && params.key_id.trim() !== '') out.key_id = params.key_id.trim()
  if (params.tenant_id && params.tenant_id.trim() !== '') out.tenant_id = params.tenant_id.trim()
  if (params.rating && params.rating !== 'all') out.rating = params.rating
  if (params.since && params.since.trim() !== '') out.since = params.since.trim()
  if (params.until && params.until.trim() !== '') out.until = params.until.trim()
  if (
    params.min_latency_ms !== undefined &&
    params.min_latency_ms !== null &&
    Number.isFinite(params.min_latency_ms) &&
    params.min_latency_ms >= 0
  ) {
    out.min_latency_ms = params.min_latency_ms
  }
  if (params.sort && params.sort !== 'created_desc') out.sort = params.sort
  if (params.page !== undefined && params.page >= 1) out.page = params.page
  if (params.page_size !== undefined && params.page_size >= 1) out.page_size = params.page_size
  return out
}

export function recentTracesQueryKey(params: TraceSearchParams | number): readonly unknown[] {
  if (typeof params === 'number') {
    return ['console', 'retrieval-traces', 'recent', { page_size: params }]
  }
  return ['console', 'retrieval-traces', 'recent', cleanParams(params)]
}

export function adminRecentTracesQueryKey(params: TraceSearchParams): readonly unknown[] {
  return ['console', 'admin', 'retrieval-traces', 'recent', cleanParams(params)]
}

export function runtimeInfoQueryKey(): readonly unknown[] {
  return ['console', 'runtime-info']
}

export function fetchRecentTraces(
  paramsOrLimit: TraceSearchParams | number = 20,
): Promise<RecentTracesPayload> {
  const query =
    typeof paramsOrLimit === 'number'
      ? { limit: paramsOrLimit }
      : cleanParams(paramsOrLimit)
  return consoleHttp.get<RecentTracesPayload>('/console/retrieval-traces/recent', {
    params: query,
  })
}

export function fetchAdminRecentTraces(
  params: TraceSearchParams = {},
): Promise<RecentTracesPayload> {
  return consoleHttp.get<RecentTracesPayload>('/console/admin/retrieval-traces/recent', {
    params: cleanParams(params),
  })
}

export function fetchRuntimeInfo(): Promise<RuntimeInfo> {
  return consoleHttp.get<RuntimeInfo>('/console/runtime-info')
}
