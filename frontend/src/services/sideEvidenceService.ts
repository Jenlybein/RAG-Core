import { consoleHttp } from '../lib/consoleHttp'

/**
 * 语义旁证跑批的两个端点（#109）：触发一次、查它的状态。
 *
 * 走**控制面会话身份**：旁证跑的是本租户可见的题库与检索，与调用方的业务系统无关；
 * 观测服务的密钥也只留在服务端。分钟级的跑批不该挂在 HTTP 请求上，所以触发只投递任务
 * 并立刻返回 `run_id`，结论写在 `status.json` 里（由 Worker 落地）。
 */

export interface SideEvidenceChunkMeta {
  rank?: number
  chunk_id?: string
  document?: string
  heading_path?: string
  score?: number | null
  char_len?: number
  hit_status?: 'hit' | 'trap' | 'miss' | string
  excerpt?: string | null
}

export interface SideEvidenceSubQueryResult {
  sub_query: string
  degraded_reason?: string | null
  chunks: SideEvidenceChunkMeta[]
}

export interface SideEvidenceResearchPoint {
  point_id: string
  text: string
  depends_on?: string[]
}

export interface SideEvidenceResearchQuery {
  point_id?: string
  query: string
  round?: number
  reason?: string | null
  chunks?: SideEvidenceChunkMeta[]
}

export interface SideEvidenceCoveragePoint {
  point_id: string
  status: 'supported' | 'none' | 'unknown' | string
  evidence_ids?: string[]
  bridge_fact?: string | null
}

export interface SideEvidenceHopStep {
  step: 'search' | 'judge' | 'followup' | 'recheck' | string
  round?: number
  route?: string | null
  added_count?: number
  queries?: SideEvidenceResearchQuery[]
  coverage?: SideEvidenceCoveragePoint[]
  gaps?: string[]
  proposed_queries?: SideEvidenceResearchQuery[]
}

export interface SideEvidenceRetrievalTrace {
  endpoint?: string
  mode?: string
  rerank?: boolean
  action?: string | null
  route?: string | null
  plan_reason?: string | null
  rewritten_query?: string | null
  recall_queries?: string[]
  sub_queries?: string[]
  sub_results?: SideEvidenceSubQueryResult[]
  plan_points?: string[]
  plan_points_detail?: SideEvidenceResearchPoint[]
  plan_queries?: string[]
  plan_queries_detail?: SideEvidenceResearchQuery[]
  coverage_points?: SideEvidenceCoveragePoint[]
  hops?: SideEvidenceHopStep[]
  stop_reason?: string | null
  evidence_state?: string | null
  followup_rounds?: number | null
  searches?: number | null
  model_calls?: number | null
  gaps?: string[]
  research_answer?: string | null
  citations?: Array<number | string | Record<string, unknown>>
  latency_ms?: number | null
}

export interface RagasCpJudgeItem {
  rank: number
  verdict: 0 | 1
  reason: string
}

export interface RagasCrJudgeItem {
  statement: string
  attributed: 0 | 1
  reason: string
}

export interface RagasFaithJudgeItem {
  statement: string
  verdict: 0 | 1
  reason: string
}

export interface RagasRelevancyJudgeDetail {
  all_noncommittal: boolean
  generated_questions: Array<{
    question: string
    noncommittal: boolean
    similarity: number
  }>
}

export interface RagasJudgeDetails {
  context_precision?: RagasCpJudgeItem[]
  context_recall?: RagasCrJudgeItem[]
  faithfulness?: RagasFaithJudgeItem[]
  answer_relevancy?: RagasRelevancyJudgeDetail
}

export interface SideEvidenceCaseResult {
  id: string
  type: string
  question: string
  cp?: number | null
  cr?: number | null
  faithfulness?: number | null
  answer_relevancy?: number | null
  response?: string
  reference?: string
  error?: string | null
  retrieval_trace?: SideEvidenceRetrievalTrace | null
  retrieved_chunks?: SideEvidenceChunkMeta[] | null
  judge_details?: RagasJudgeDetails | null
}

export type RagasEndpoint = 'retrieve' | 'rewrite' | 'decompose' | 'research'

export interface SideEvidenceSummary {
  context_precision?: number | null
  context_recall?: number | null
  faithfulness?: number | null
  answer_relevancy?: number | null
  count?: number
  scored?: number
  unscored?: number
  by_type?: Record<
    string,
    {
      count?: number
      scored?: number
      context_precision?: number | null
      context_recall?: number | null
      faithfulness?: number | null
      answer_relevancy?: number | null
    }
  >
}

export interface SideEvidenceEndpointDetail {
  endpoint: RagasEndpoint | string
  summary?: SideEvidenceSummary | null
  case_count?: number
  cases?: SideEvidenceCaseResult[]
}

export interface SideEvidenceEndpointSummary {
  endpoint: RagasEndpoint | string
  context_precision?: number | null
  context_recall?: number | null
  faithfulness?: number | null
  answer_relevancy?: number | null
  scored?: number
  count?: number
}

export interface SideEvidenceStatus {
  run_id: string
  /** `queued`（任务还在队列里）/ `running` / `ok` / `partial` / `failed`。 */
  status: string
  judge_model?: string | null
  error?: string | null
  summary?: SideEvidenceSummary | null
  dataset_id?: string | null
  dataset_version?: string | null
  dataset_fingerprint?: string | null
  query_variant?: string | null
  endpoints?: string[]
  endpoints_detail?: SideEvidenceEndpointDetail[]
  cases?: SideEvidenceCaseResult[]
  has_report?: boolean
  report_path?: string | null
  progress?: { done?: number; total?: number; current_endpoint?: string } | null
}

export interface SideEvidenceCrossEndpointScoreRow {
  endpoint: RagasEndpoint | string
  executed?: boolean
  cp?: number | null
  cr?: number | null
  faithfulness?: number | null
  answer_relevancy?: number | null
  latency_ms?: number | null
  error?: string | null
}

export interface SideEvidenceCasesQueryParams {
  endpoint?: string
  page?: number
  page_size?: number
  q?: string
  type?: string
  score?: 'all' | 'low' | 'high' | 'error'
  sort?: 'default' | 'cp_asc' | 'cr_asc' | 'faith_asc' | 'rel_asc'
}

export interface SideEvidenceCasesPagePayload {
  run_id: string
  dataset_id?: string | null
  endpoints: string[]
  executed_endpoints?: string[]
  active_endpoint?: string | null
  items: SideEvidenceCaseResult[]
  total: number
  filtered_total: number
  page: number
  page_size: number
  type_options: string[]
}

export interface SideEvidenceCaseDetailPayload {
  run_id: string
  case_id: string
  endpoint: string
  case: SideEvidenceCaseResult
  cross_endpoint_scores?: SideEvidenceCrossEndpointScoreRow[] | null
  excerpts?: Record<string, string>
}

export interface SideEvidenceTriggerRequest {
  dataset_id?: string
  query_variant?: 'direct' | 'rewrite'
  endpoints?: RagasEndpoint[]
  limit?: number
}

export interface SideEvidenceTrigger {
  run_id: string
  status: string
  dataset_id?: string
  query_variant?: string
  endpoints?: string[]
  note: string
}

/** 触发一次 RAGAS 语义评测跑批；返回的 `run_id` 拿去做轮询。 */
export function triggerSideEvidence(
  body?: SideEvidenceTriggerRequest,
): Promise<SideEvidenceTrigger> {
  return consoleHttp.post<SideEvidenceTrigger>('/console/eval/side-evidence', body ?? {})
}

/** 读一次跑批的状态与汇总（`queued` 也是成功响应）。 */
export function fetchSideEvidence(runId: string): Promise<SideEvidenceStatus> {
  return consoleHttp.get<SideEvidenceStatus>(
    `/console/eval/side-evidence/${encodeURIComponent(runId)}`,
  )
}

/** 历史列表里的一行：与状态端点同形，外加「有没有报告可看」。 */
export interface SideEvidenceRun {
  run_id: string
  status: string
  judge_model?: string | null
  error?: string | null
  progress?: { done?: number; total?: number; current_endpoint?: string } | null
  summary?: SideEvidenceSummary | null
  has_report: boolean
  dataset_id?: string | null
  dataset_version?: string | null
  dataset_fingerprint?: string | null
  query_variant?: string | null
  endpoints?: string[]
  endpoints_summary?: SideEvidenceEndpointSummary[]
}

export interface SideEvidenceRunsPayload {
  items: SideEvidenceRun[]
  limit: number
}

/**
 * 最近若干次跑批（控制台历史）。
 *
 * 为什么要它：状态端点只能查**一个** `run_id`，而 `run_id` 是秒级时间戳、刷新页面就丢。
 * 没有列表的话，「昨天跑的那轮 CP 是多少」只能去服务器上翻目录。
 */
export function fetchSideEvidenceRuns(limit = 10): Promise<SideEvidenceRunsPayload> {
  return consoleHttp.get<SideEvidenceRunsPayload>('/console/eval/side-evidence', {
    params: { limit },
  })
}

export interface SideEvidenceReport {
  run_id: string
  /** Markdown 原文；没有报告时是 `null`（不是空串——「没有」与「空文件」要分得开）。 */
  report: string | null
}

/**
 * 读报告原文，由前端在弹窗里渲染。
 *
 * **不拼文件路径**：`report.md` 在服务端磁盘上，浏览器没有那条路径；而把 `eval/runs/` 当
 * 静态目录挂出去，等于把「按名字读任意文件」交给调用方。这条端点只认 `run_id` 形状、
 * 只读那一个固定文件名、并校验归属。
 */
export function fetchSideEvidenceReport(runId: string): Promise<SideEvidenceReport> {
  return consoleHttp.get<SideEvidenceReport>(
    `/console/eval/side-evidence/${encodeURIComponent(runId)}/report`,
  )
}

export interface SideEvidenceChunkExcerptsPayload {
  run_id: string
  excerpts: Record<string, string>
}

/** L1：分页查询 RAGAS 语义评测轻量逐题摘要（不读 detail_json）。 */
export function fetchSideEvidenceCases(
  runId: string,
  params?: SideEvidenceCasesQueryParams,
  signal?: AbortSignal,
): Promise<SideEvidenceCasesPagePayload> {
  const query: Record<string, string | number> = {}
  if (params?.endpoint) query.endpoint = params.endpoint
  if (params?.page != null) query.page = params.page
  if (params?.page_size != null) query.page_size = params.page_size
  if (params?.q) query.q = params.q
  if (params?.type && params.type !== 'all') query.type = params.type
  if (params?.score && params.score !== 'all') query.score = params.score
  if (params?.sort && params.sort !== 'default') query.sort = params.sort
  return consoleHttp.get<SideEvidenceCasesPagePayload>(
    `/console/eval/side-evidence/${encodeURIComponent(runId)}/cases`,
    { params: query, signal },
  )
}

/** L2/L3：按需读取单道 RAGAS 题在指定接口下的完整详情、跨接口分数与内联正文预览。 */
export function fetchSideEvidenceCaseDetail(
  runId: string,
  caseId: string,
  endpoint: string,
  options?: { includeCrossScores?: boolean; includeExcerpts?: boolean; signal?: AbortSignal },
): Promise<SideEvidenceCaseDetailPayload> {
  return consoleHttp.get<SideEvidenceCaseDetailPayload>(
    `/console/eval/side-evidence/${encodeURIComponent(runId)}/cases/${encodeURIComponent(caseId)}`,
    {
      params: {
        endpoint,
        include_cross_scores: options?.includeCrossScores ?? true,
        include_excerpts: options?.includeExcerpts ?? true,
      },
      signal: options?.signal,
    },
  )
}

/** 按需回表读取 RAGAS 跑批检出 chunk 的正文预览（支持精确 chunk_ids）。 */
export function fetchSideEvidenceChunkExcerpts(
  runId: string,
  chunkIds?: string[],
): Promise<SideEvidenceChunkExcerptsPayload> {
  return consoleHttp.get<SideEvidenceChunkExcerptsPayload>(
    `/console/eval/side-evidence/${encodeURIComponent(runId)}/chunk-excerpts`,
    chunkIds && chunkIds.length > 0 ? { params: { chunk_ids: chunkIds.join(',') } } : undefined,
  )
}

/** 删除已完成/失败的 RAGAS 语义评测记录及其磁盘产物（运行中或排队中后端会拒绝）。 */
export function deleteSideEvidenceRun(
  runId: string,
): Promise<{ run_id: string; deleted: boolean }> {
  return consoleHttp.delete<{ run_id: string; deleted: boolean }>(
    `/console/eval/side-evidence/${encodeURIComponent(runId)}`,
  )
}
