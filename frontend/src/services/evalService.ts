import { consoleHttp } from '../lib/consoleHttp'

export interface EvalDatasetQuestion {
  id: string
  query: string
  type: string
  slice?: string
  note?: string
  reference?: string
  relevant?: Array<Record<string, unknown>>
  trap?: Array<Record<string, unknown>>
}

export interface EvalDatasetItem {
  id: string
  name: string
  version: string
  track?: 'standard' | 'ragas' | string
  description?: string | null
  k: number
  question_count: number
  corpus_hash: string
  dataset_fingerprint?: string
  validation_stats?: Record<string, unknown> | null
  source: string
  editable?: boolean
  created_by?: string | null
  created_at?: string | null
  updated_at?: string | null
}

export interface EvalDatasetDetail extends EvalDatasetItem {
  questions: EvalDatasetQuestion[]
  run_count?: number
  outdated_run_count?: number
}

export interface DatasetQuestionMutationPayload {
  id?: string
  query: string
  type?: string
  slice?: string
  note?: string
  reference?: string
}

export interface DatasetQuestionMutationResponse {
  dataset: EvalDatasetDetail
  question?: EvalDatasetQuestion
  deleted_question_id?: string
  affected_runs: number
}

export interface DatasetImportRequest {
  id: string
  name: string
  version?: string
  description?: string | null
  source?: string
  payload: Record<string, unknown>
}

export interface DatasetImportResponse {
  dataset: EvalDatasetItem
  validation: {
    ok: boolean
    problems: string[]
    warnings: string[]
    stats: Record<string, unknown>
  }
}

export interface FeedbackExportRequest {
  max_score?: number
  days?: number
  limit?: number
  k?: number
  kb_ids?: string[]
  tenant_id?: string
}

export interface FeedbackDraftPayload {
  draft: {
    k: number
    questions: Array<Record<string, unknown>>
    meta: {
      source: string
      max_score: number
      days: number
      matched_rows: number
      exported_count: number
    }
  }
}

export interface StageBudgetEstimate {
  stage: string
  question_count: number
  embedding_calls: number
  rerank_calls: number
  llm_calls: number
  total_calls: number
  estimated_cost_usd: number
}

export interface BudgetEstimate {
  stages: StageBudgetEstimate[]
  question_count: number
  avg_sub_queries: number
  total_embedding_calls: number
  total_rerank_calls: number
  total_llm_calls: number
  total_calls: number
  estimated_cost_usd: number
  exceeded_reasons: string[]
  requires_confirmation: boolean
}

export type EvalStageCostBadge = '重排' | 'LLM'

export interface EvalLadderStageOption {
  value: string
  shortLabel: string
  label: string
  badges: readonly EvalStageCostBadge[]
}

export const EVAL_LADDER_STAGE_OPTIONS: readonly EvalLadderStageOption[] = [
  { value: 'stage0', shortLabel: 'S0', label: 'Stage 0: 固定切块 + 单向量', badges: [] },
  { value: 'stage1', shortLabel: 'S1', label: 'Stage 1: 结构化切块 + 单向量', badges: [] },
  { value: 'stage2', shortLabel: 'S2', label: 'Stage 2: 结构化切块 + 混合检索 (RRF)', badges: [] },
  { value: 'stage3', shortLabel: 'S3', label: 'Stage 3: 混合检索 + 重排', badges: ['重排'] },
  { value: 'stage4', shortLabel: 'S4', label: 'Stage 4: 混合检索 + 重排 + small2big', badges: ['重排'] },
  { value: 'stage5', shortLabel: 'S5', label: 'Stage 5: small2big + 查询改写', badges: ['重排', 'LLM'] },
  { value: 'stage6', shortLabel: 'S6', label: 'Stage 6: small2big + 子问题分解', badges: ['重排', 'LLM'] },
  { value: 'stage7', shortLabel: 'S7', label: 'Stage 7: 受控 Research 多跳补证', badges: ['重排', 'LLM'] },
] as const

export const ALL_LADDER_STAGE_VALUES: readonly string[] = EVAL_LADDER_STAGE_OPTIONS.map(
  (item) => item.value,
)

export const EVAL_LADDER_PRESETS = [
  { key: 'all', label: '全选', stages: ALL_LADDER_STAGE_VALUES },
  { key: 'core', label: '基础 S1–S4', stages: ['stage1', 'stage2', 'stage3', 'stage4'] },
  { key: 'advanced', label: '高阶 S5–S7', stages: ['stage5', 'stage6', 'stage7'] },
] as const

export function sortLadderStages(stages: readonly string[]): string[] {
  const chosen = new Set(stages)
  return ALL_LADDER_STAGE_VALUES.filter((s) => chosen.has(s))
}

export function formatStageSelectionSummary(stages: readonly string[]): string {
  const ordered = sortLadderStages(stages)
  if (ordered.length === 0) return '请选择阶段'
  if (ordered.length === ALL_LADDER_STAGE_VALUES.length) return '全阶梯 (S0–S7)'
  if (ordered.length === 1) {
    const matched = EVAL_LADDER_STAGE_OPTIONS.find((item) => item.value === ordered[0])
    return matched ? matched.label : ordered[0]
  }
  const nums = ordered.map((s) => Number(s.replace(/^stage/i, '')))
  const sequential = nums.every((n, i) => i === 0 || n === nums[i - 1] + 1)
  if (sequential) {
    return `S${nums[0]}–S${nums[nums.length - 1]} (${ordered.length} 项)`
  }
  const tokens = nums.map((n) => `S${n}`)
  if (tokens.length <= 3) {
    return `${tokens.join(', ')} (${ordered.length} 项)`
  }
  return `${tokens.slice(0, 3).join(', ')} +${tokens.length - 3}`
}

export const EVAL_STAGE_OPTIONS = [
  { value: 'all', label: '全阶梯 (Stage 0 ~ Stage 7)' },
  { value: 'stage0', label: 'Stage 0: 固定切块 + 单向量' },
  { value: 'stage1', label: 'Stage 1: 结构化切块 + 单向量' },
  { value: 'stage2', label: 'Stage 2: 结构化切块 + 混合检索 (RRF)' },
  { value: 'stage3', label: 'Stage 3: 混合检索 + 重排' },
  { value: 'stage4', label: 'Stage 4: 混合检索 + 重排 + small2big' },
  { value: 'stage5', label: 'Stage 5: small2big + 查询改写' },
  { value: 'stage6', label: 'Stage 6: small2big + 子问题分解' },
  { value: 'stage7', label: 'Stage 7: 受控 Research 多跳补证' },
  { value: 'suite_r', label: 'Suite R: 受控 Research 缺口与引用回溯评测' },
] as const

export interface StageResearchMetrics {
  citation_traceability_rate: number | null
  total_citations?: number
  traceable_citations?: number
  answer_accepted_rate: number | null
  answer_accepted_count?: number
  answerable_count?: number
  absent_gap_honesty_rate: number | null
  absent_gap_honest_count?: number
  absent_gap_total?: number
  stop_reason_counts: Record<string, number>
  avg_searches: number | null
  avg_followup_rounds: number | null
  avg_model_calls: number | null
}

export interface StageTrapReport {
  total?: number
  trap_at_1_count?: number
  trap_at_1_rate?: number | null
  trap_in_top_k_count?: number
  trap_in_top_k_rate?: number | null
}

export interface StageAbsentReport {
  total?: number
  empty_count?: number
  false_positive_count?: number
  false_positive_rate?: number | null
}

export interface StageIntentGateReport {
  valid_total?: number
  no_content_total?: number
  no_content_blocked?: number
  no_content_block_rate?: number | null
  valid_false_refusal?: number
  valid_false_refusal_rate?: number | null
}

export interface StageSliceMetrics {
  count?: number
  hit_at_1?: number | null
  hit_at_k?: number | null
  mrr?: number | null
  ndcg_at_k?: number | null
  recall_at_k?: number | null
  full_hit_at_k?: number | null
  cp_at_k?: number | null
  cr_at_k?: number | null
  avg_delivered_chars?: number | null
  avg_delivered_tokens?: number | null
  absent_false_positive_rate?: number | null
}

export interface StageSummaryDetail {
  stage: string
  stage_name: string
  split_strategy: string
  summary: {
    count: number
    total_cases: number
    k: number
    ranking: Record<string, number | null>
    set_gate: Record<string, number | string | null>
    delivered_volume: {
      avg_delivered_chars: number | null
      avg_delivered_tokens: number | null
      full_hit_per_1k_tokens?: number | null
    }
    by_slice?: Record<string, StageSliceMetrics> | null
    by_type?: Record<string, StageSliceMetrics> | null
    trap_report?: StageTrapReport | null
    absent_report?: StageAbsentReport | null
    intent_gate_report?: StageIntentGateReport | null
    excluded_counts?: Record<string, number> | null
  }
  operational: {
    p50_ms: number | null
    p95_ms: number | null
    avg_ms: number | null
    degraded_count: number
    degraded_rate: number
    error_count?: number
    model_calls: {
      embedding: number
      rerank: number
      llm: number
    }
    estimated_cost_usd: number
    research_metrics?: StageResearchMetrics | null
    intent_gate_report?: StageIntentGateReport | null
  }
  delivered_summary?: StageSummaryDetail['summary'] | null
  delivered_metrics?: Record<string, number | null> | null
  research_metrics?: StageResearchMetrics | null
}

export interface EvalRunItem {
  id: string
  dataset_id: string
  dataset_version?: string
  dataset_fingerprint?: string
  latest_dataset_version?: string
  latest_dataset_fingerprint?: string
  dataset_outdated?: boolean
  run_type: 'stage' | 'ladder' | 'suite_r' | string
  stages: string[]
  status: 'queued' | 'running' | 'ok' | 'failed' | string
  config_snapshot: Record<string, unknown>
  comparability_key: Record<string, unknown>
  budget_estimate?: BudgetEstimate | null
  progress?: {
    done: number
    total: number
    current_stage?: string | null
  } | null
  summary_metrics?: {
    partial?: boolean
    stages_detail?: StageSummaryDetail[]
    small2big_delta?: Record<string, number | null> | null
    suite?: string
    conditions?: string[]
    summary?: Record<string, number | null>
    operational?: Record<string, unknown>
  } | null
  artifact_path?: string | null
  is_baseline: boolean
  error?: string | null
  created_by?: string | null
  created_at?: string | null
  started_at?: string | null
  finished_at?: string | null
}

export function fetchEvalDatasets(): Promise<{ items: EvalDatasetItem[] }> {
  return consoleHttp.get<{ items: EvalDatasetItem[] }>('/console/eval/datasets')
}

export function fetchEvalDatasetDetail(datasetId: string): Promise<EvalDatasetDetail> {
  return consoleHttp.get<EvalDatasetDetail>(
    `/console/eval/datasets/${encodeURIComponent(datasetId)}`,
  )
}

export function addEvalDatasetQuestion(
  datasetId: string,
  body: DatasetQuestionMutationPayload,
): Promise<DatasetQuestionMutationResponse> {
  return consoleHttp.post<DatasetQuestionMutationResponse>(
    `/console/eval/datasets/${encodeURIComponent(datasetId)}/questions`,
    body,
  )
}

export function updateEvalDatasetQuestion(
  datasetId: string,
  questionId: string,
  body: Partial<DatasetQuestionMutationPayload>,
): Promise<DatasetQuestionMutationResponse> {
  return consoleHttp.patch<DatasetQuestionMutationResponse>(
    `/console/eval/datasets/${encodeURIComponent(datasetId)}/questions/${encodeURIComponent(questionId)}`,
    body,
  )
}

export function deleteEvalDatasetQuestion(
  datasetId: string,
  questionId: string,
): Promise<DatasetQuestionMutationResponse> {
  return consoleHttp.delete<DatasetQuestionMutationResponse>(
    `/console/eval/datasets/${encodeURIComponent(datasetId)}/questions/${encodeURIComponent(questionId)}`,
  )
}

export function importEvalDataset(body: DatasetImportRequest): Promise<DatasetImportResponse> {
  return consoleHttp.post<DatasetImportResponse>('/console/eval/datasets', body)
}

export function exportFeedbackDraft(
  body: FeedbackExportRequest = {},
): Promise<FeedbackDraftPayload> {
  return consoleHttp.post<FeedbackDraftPayload>('/console/eval/datasets/export-feedback', body)
}

export function estimateEvalRun(body: {
  dataset_id?: string
  run_type?: 'stage' | 'ladder' | 'suite_r'
  select?: string | string[]
  conditions?: string[]
  dry_run?: boolean
  avg_sub_queries?: number
}): Promise<BudgetEstimate> {
  return consoleHttp.post<BudgetEstimate>('/console/eval/runs/estimate', body)
}

export function triggerEvalRun(body: {
  dataset_id?: string
  run_type?: 'stage' | 'ladder' | 'suite_r'
  select?: string | string[]
  conditions?: string[]
  dry_run?: boolean
  top_k?: number | null
  min_overlap?: number
  rebuild?: boolean
  avg_sub_queries?: number
  confirm_budget?: boolean
}): Promise<EvalRunItem> {
  return consoleHttp.post<EvalRunItem>('/console/eval/runs', body)
}

export function fetchEvalRuns(limit = 20): Promise<{ items: EvalRunItem[]; limit: number }> {
  return consoleHttp.get<{ items: EvalRunItem[]; limit: number }>('/console/eval/runs', {
    params: { limit },
  })
}

export function fetchEvalRun(runId: string): Promise<EvalRunItem> {
  return consoleHttp.get<EvalRunItem>(`/console/eval/runs/${encodeURIComponent(runId)}`)
}

export interface EvalCompareSummarySide {
  stage: string
  is_baseline: boolean
  metrics: Record<string, number | null>
}

export interface EvalCompareStageDelta {
  stage: string
  base_stage: string
  target_stage: string
  base: Record<string, number | null>
  target: Record<string, number | null>
  delta: Record<string, number | null>
  by_type_delta: Record<string, Record<string, number | null>>
  by_slice_delta?: Record<string, Record<string, number | null>>
}

export interface EvalCaseDiffItem {
  id: string
  query: string
  type: string
  base_hit: number | null
  target_hit: number | null
  base_full_hit: number | null
  target_full_hit: number | null
  base_mrr: number | null
  target_mrr: number | null
  delta_hit: number
  delta_full_hit: number
  delta_mrr: number
}

export interface EvalCompareResult {
  base_run_id: string
  target_run_id: string
  comparable: boolean
  reasons: string[]
  comparability: {
    comparable: boolean
    reasons: string[]
    base: Record<string, unknown>
    target: Record<string, unknown>
  }
  base_summary?: EvalCompareSummarySide | null
  target_summary?: EvalCompareSummarySide | null
  overall_delta?: Record<string, number | null> | null
  by_type_delta: Record<string, Record<string, number | null>>
  by_slice_delta?: Record<string, Record<string, number | null>>
  stage_deltas: EvalCompareStageDelta[]
  significance?: Record<string, Record<string, unknown>>
  regressions?: EvalCaseDiffItem[]
  improvements?: EvalCaseDiffItem[]
}

export interface EvalRunReportPayload {
  run_id: string
  filename: string
  report: string
  content: string
}

export function compareEvalRuns(baseRunId: string, targetRunId: string): Promise<EvalCompareResult> {
  return consoleHttp.get<EvalCompareResult>('/console/eval/compare', {
    params: { base_run_id: baseRunId, target_run_id: targetRunId },
  })
}

export function setEvalRunBaseline(runId: string): Promise<EvalRunItem> {
  return consoleHttp.post<EvalRunItem>(`/console/eval/runs/${encodeURIComponent(runId)}/baseline`)
}

export function resumeEvalRun(runId: string): Promise<EvalRunItem> {
  return consoleHttp.post<EvalRunItem>(`/console/eval/runs/${encodeURIComponent(runId)}/resume`)
}

export function cancelEvalRun(runId: string): Promise<EvalRunItem> {
  return consoleHttp.post<EvalRunItem>(`/console/eval/runs/${encodeURIComponent(runId)}/cancel`)
}

export interface EvalCaseReturnedChunk {
  rank?: number
  chunk_id?: string
  document?: string
  chunk_type?: string
  heading_path?: string
  start?: number
  end?: number
  score?: number | null
  char_len?: number
  hit_status?: 'hit' | 'trap' | 'miss' | string
  excerpt?: string | null
}

export interface EvalCaseExpectedSpan {
  document?: string
  heading_path?: string
  start?: number | null
  end?: number | null
  preview?: string | null
}

export interface EvalSubQueryResult {
  sub_query: string
  degraded_reason?: string | null
  chunks: EvalCaseReturnedChunk[]
}

export interface EvalResearchPointDetail {
  point_id: string
  text: string
  depends_on?: string[]
}

export interface EvalResearchQueryDetail {
  point_id?: string
  query: string
  round?: number
  reason?: string | null
  chunks?: EvalCaseReturnedChunk[]
}

export interface EvalResearchCoveragePoint {
  point_id: string
  status: 'supported' | 'none' | 'unknown' | string
  evidence_ids?: string[]
  bridge_fact?: string | null
}

export interface EvalResearchHopStep {
  step: 'search' | 'judge' | 'followup' | 'recheck' | string
  round?: number
  route?: string | null
  added_count?: number
  queries?: EvalResearchQueryDetail[]
  coverage?: EvalResearchCoveragePoint[]
  gaps?: string[]
  proposed_queries?: EvalResearchQueryDetail[]
}

export interface EvalResearchCitationBlock {
  text?: string
  evidence_ids?: string[]
  status?: 'supported' | 'insufficient' | string
}

export interface EvalCaseResearchSnapshot {
  route?: string | null
  plan_reason?: string | null
  rewritten_query?: string | null
  stop_reason?: string | null
  evidence_state?: string | null
  answered?: boolean
  answer?: string | null
  citations_count?: number
  citations?: Array<number | string | EvalResearchCitationBlock | Record<string, unknown>>
  plan_points?: string[]
  plan_points_detail?: EvalResearchPointDetail[]
  plan_queries?: string[]
  plan_queries_detail?: EvalResearchQueryDetail[]
  coverage_points?: EvalResearchCoveragePoint[]
  hops?: EvalResearchHopStep[]
  gaps?: string[]
  searches?: number
  followup_rounds?: number
  model_calls?: number
}

export interface EvalCaseItem {
  id: string
  query?: string
  type?: string
  slice?: string
  k?: number
  hit_at_1?: number | null
  hit_at_k?: number | null
  full_hit_at_k?: number | null
  reciprocal_rank?: number | null
  recall_at_k?: number | null
  ndcg_at_k?: number | null
  cp_at_k?: number | null
  cr_at_k?: number | null
  delivered_tokens?: number | null
  delivered_chars?: number | null
  latency_ms?: number | null
  trap_at_1?: boolean
  trap_in_top_k?: boolean
  degraded?: boolean
  intent_gate_blocked?: boolean
  error?: string | null
  error_code?: string | number | null
  matched_unit_indices?: number[]
  expected?: EvalCaseExpectedSpan[]
  query_optimization?: {
    action?: string
    rewritten_query?: string | null
    recall_queries?: string[]
  } | null
  decomposition?: {
    action?: string
    rewritten_query?: string | null
    queries?: string[]
    sub_results?: EvalSubQueryResult[]
  } | null
  research?: EvalCaseResearchSnapshot | null
  returned?: EvalCaseReturnedChunk[]
}

export interface EvalCrossStageScoreRow {
  stage: string
  executed?: boolean
  hit_at_1?: number | null
  hit_at_k?: number | null
  full_hit_at_k?: number | null
  reciprocal_rank?: number | null
  ndcg_at_k?: number | null
  delivered_tokens?: number | null
  latency_ms?: number | null
  error?: string | null
}

export interface EvalCasesQueryParams {
  stage?: string
  page?: number
  page_size?: number
  q?: string
  type?: string
  status?: 'all' | 'miss' | 'partial' | 'full' | 'trap' | 'error'
  sort?: 'default' | 'rr_asc' | 'hit_asc' | 'ndcg_asc' | 'latency_desc' | 'tokens_desc'
}

export interface EvalRunCasesPayload {
  run_id: string
  dataset_id?: string | null
  stages: string[]
  executed_stages?: string[]
  active_stage?: string | null
  items: EvalCaseItem[]
  total: number
  filtered_total: number
  page: number
  page_size: number
  type_options: string[]
}

export interface EvalRunCaseDetailPayload {
  run_id: string
  dataset_id?: string | null
  case_id: string
  stage: string
  case: EvalCaseItem
  cross_stage_scores?: EvalCrossStageScoreRow[] | null
}

export function fetchEvalRunReport(runId: string): Promise<EvalRunReportPayload> {
  return consoleHttp.get<EvalRunReportPayload>(
    `/console/eval/runs/${encodeURIComponent(runId)}/report`,
  )
}

/** L1：分页查询标准阶梯评测轻量逐题摘要（不读 detail_json 与语料正文）。 */
export function fetchEvalRunCases(
  runId: string,
  params?: EvalCasesQueryParams,
  signal?: AbortSignal,
): Promise<EvalRunCasesPayload> {
  const query: Record<string, string | number> = {}
  if (params?.stage) query.stage = params.stage
  if (params?.page != null) query.page = params.page
  if (params?.page_size != null) query.page_size = params.page_size
  if (params?.q) query.q = params.q
  if (params?.type && params.type !== 'all') query.type = params.type
  if (params?.status && params.status !== 'all') query.status = params.status
  if (params?.sort && params.sort !== 'default') query.sort = params.sort
  return consoleHttp.get<EvalRunCasesPayload>(
    `/console/eval/runs/${encodeURIComponent(runId)}/cases`,
    { params: query, signal },
  )
}

/** L2/L3：按需读取单道标准评测题在指定阶段的完整详情、跨阶段分数与动态正文预览。 */
export function fetchEvalRunCaseDetail(
  runId: string,
  caseId: string,
  stage: string,
  options?: { includeCrossScores?: boolean; signal?: AbortSignal },
): Promise<EvalRunCaseDetailPayload> {
  return consoleHttp.get<EvalRunCaseDetailPayload>(
    `/console/eval/runs/${encodeURIComponent(runId)}/cases/${encodeURIComponent(caseId)}`,
    {
      params: {
        stage,
        include_cross_scores: options?.includeCrossScores ?? true,
      },
      signal: options?.signal,
    },
  )
}

export function rerunEvalRunStages(runId: string, stages: string[]): Promise<EvalRunItem> {
  return consoleHttp.post<EvalRunItem>(
    `/console/eval/runs/${encodeURIComponent(runId)}/rerun-stages`,
    { stages },
  )
}

export function deleteEvalRun(runId: string): Promise<{ run_id: string; deleted: boolean }> {
  return consoleHttp.delete<{ run_id: string; deleted: boolean }>(
    `/console/eval/runs/${encodeURIComponent(runId)}`,
  )
}
