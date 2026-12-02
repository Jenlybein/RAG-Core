/**
 * 检索接口的类型：字段以 `step8/00-facts.md` §5 为准，不自己发明。
 *
 * `metadata` 在后端是 `dict`，这里把**本页实际会读**的那些字段写实：运行摘要必须
 * 只从响应读，所以每个标签在类型上都能对应到一条真实路径（不存在的字段别再引用：
 * 00-facts 明确列过 `latency_ms` / `log_id` / `trace_id` / 各计数 / `keyword_search`
 * 都不存在）。
 *
 * 「未命中的那一路是 null 而不是 0」是本文件所有可空数值字段的共同语义：
 * 渲染时用 `formatScore` / `formatPercent` / `formatRank` 折成「—」，不能 `?? 0`。
 */

/** `POST /rag/retrieve` 的请求体。后端 `extra=forbid`：**只有这两个字段**。 */
export interface RetrieveRequest {
  kb_ids: string[]
  query: string
}

/** 一条召回结果（折叠后一条 = 一节，`chunk_id` 是让这一节浮上来的代表片）。 */
export interface RetrievedChunk {
  document_id: string
  chunk_id: string
  title: string
  content: string
  /** 本次最终排序分（折叠开启时是单元内命中片的最高分，见 ADR-0010）。 */
  score: number
  /** 跨库检索时才知道这条来自哪个库。 */
  kb_id: string | null
  vector_score: number | null
  bm25_score: number | null
  vector_rank: number | null
  bm25_rank: number | null
  rrf_score: number | null
  /** 只在真的发生重排时出现，与 `score` 同值。 */
  rerank_score: number | null
  section_id: string | null
  source_chunk_ids: string[]
  /** 这次上下文给了多大范围：neighbors / parent / table / chunk（块类型）。 */
  expansion: string | null
  heading_path: string | null
  page: number | null
  doc_version: number | null
  split_strategy: string | null
  /**
   * 问题分解检索专用：哪几条子问题把这一节顶上来的。直接检索 / 改写检索没有这个键
   * （后端缺省时不序列化），所以是可选。
   */
  matched_queries?: string[]
}

/** `metadata.retrieval.rerank`：重排事实；单模式下恒为 null。 */
export interface RerankInfo {
  applied?: boolean
  calls?: number
  per_sub_query?: boolean
  candidates?: number
  returned?: number
  duration_ms?: number
  /**
   * 这一轮用哪种重排（`qwen3` / `llm` / 未跑时 `null`）。
   *
   * 为什么要它：`applied=true` 只说明「重排发生过」，说明不了「是哪种实现」——同一次
   * 开关下既可能跑专用端点，也可能跑旧的大模型重排（评测对照）。没有这两个字段，
   * 页面与归档都分不出「这次慢是因为哪个实现」。
   */
  provider?: string | null
  /** 重排模型名（专用端点是 `qwen3.7-text-rerank`；旧实现或未跑时为 `null`）。 */
  model?: string | null
}

/** `/rag/decompose` 的执行动作：`direct` 单问题直查快路径，`decompose` 正交拆解并行路径。 */
export type DecomposeAction = 'direct' | 'decompose'

/** `metadata.retrieval.query_optimization`：`/rag/rewrite` 返回的查询改写事实。 */
export interface QueryOptimizationInfo {
  rewrite_applied?: boolean
  action?: 'direct' | 'keep' | 'expand' | 'denoise' | string
  effective_query?: string
  recall_queries?: string[]
  rerank_queries?: string[]
}

/** `metadata.retrieval`：降级与空结果都挂在这一层，读一个地方就够。 */
export interface RetrievalBlock {
  /** 后端这里给的是**本次实际解析出**的检索模式。 */
  mode: string
  degraded: boolean
  /** 四个英文码之一（照抄原文，不做中文替身），不降级时为 null。 */
  degraded_reason: string | null
  /** `no_indexed_chunks` / `no_chunks_matched`，有结果时为 null。 */
  empty_reason: string | null
  rerank: RerankInfo | null
  /** 仅 `/rag/rewrite` 返回，供结果区顶部展示原句/改写句对比条。 */
  query_optimization?: QueryOptimizationInfo | null
  /**
   * 问题分解检索：本次执行动作与实际执行的子查询原句。只有 /rag/decompose 有。
   */
  decomposition?: { action?: DecomposeAction; queries: string[] }
}

/** `metadata.tenant_policy`：这次调用**实际生效**了什么（GLOSSARY）。 */
export interface TenantPolicy {
  plan: string
  mode: string
  top_k: number
  rerank: boolean
  kb_count: number
  /** 被平台/套餐上限裁掉的字段名；空数组表示没裁。 */
  clipped: string[]
}

/** 响应的 `metadata`。 */
export interface RetrievalMetadata {
  mode: string
  top_k: number
  /** 问题分解生效参数回显（仅 `/rag/decompose` 返回）。 */
  decompose_max_sub_queries?: number
  decompose_per_sub_top_k?: number
  vector_store: string
  retrieval: RetrievalBlock
  /**
   * 本次调用的身份线（#101，ADR-0010「第五次修订」）。**永远非空**，由中台以 log_id
   * 确定性派生；关掉观测也有值。评分控件靠它反查 log_id，瀑布图靠它对上那根线。
   */
  trace_id: string
  /**
   * 只有经套餐门禁解析的调用才有这一栏；内部 / 评测调用没有套餐可回显。
   * 摘要里「若有才显示」的就是它。
   */
  tenant_policy?: TenantPolicy
}

/** `POST /rag/retrieve` 的响应 data。`kb_ids` 是这次**实际**查询的库（服务端回显）。 */
export interface RetrieveData {
  query: string
  kb_ids: string[]
  retrieved_chunks: RetrievedChunk[]
  metadata: RetrievalMetadata
}

/** 问题分解单条子查询的独立检索结果（组内分数严格可比，#246）。 */
export interface SubQueryResult {
  sub_query: string
  chunks: RetrievedChunk[]
  degraded_reason: string | null
}

/** `POST /rag/decompose` 的双视图响应 data（#246）。 */
export interface DecomposeData extends RetrieveData {
  action: DecomposeAction
  sub_results: SubQueryResult[]
}
