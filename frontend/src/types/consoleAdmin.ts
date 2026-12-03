/**
 * 管理员面板三页（账号 / 套餐 / 审计）的请求与响应形状。
 *
 * 逐字段抄自 `app/schemas/console.py`，不是照「REST 应该长什么样」猜的：这组接口的字段名
 * 与嵌套（`account.plan`、`impact.over_max_kb.count`、`audit_logs`）都是后端契约的一部分，
 * 猜错只会在运行时变成 undefined 而不会在编译期报错。
 *
 * 这里只取三页用得到的字段；后端多给的字段进不了前端，少给的字段在使用处被 TS 拦住。
 */

/** 套餐快照 + 主键与更新时间（`PlanData`，管理员视角）。 */
export interface PlanData {
  plan_id: number
  code: string
  name: string
  /** 五个授权位（与密钥配置同名同义，这里是上限）。 */
  retrieve_allowed: boolean
  rewrite_allowed: boolean
  decompose_allowed: boolean
  research_allowed: boolean
  rerank_allowed: boolean
  /** 三本账 × 两格；`retrieve_*` ≥1，其余四格 0 合法（= 这项能力没买）。 */
  retrieve_qps: number
  retrieve_daily: number
  rerank_qps: number
  rerank_daily: number
  llm_qps: number
  llm_daily: number
  /** 质量封顶：0 = 不额外封顶，退回平台硬上限。 */
  max_top_k: number
  max_kb: number
  max_kb_per_retrieve: number
  max_documents_per_kb: number
  /** 单库累计正文 token 上限（第 17 步 #220）。与文档数上限并存：那一条是兜底，这一条才是容量。 */
  max_tokens_per_kb: number
  /** 每日切块额度（token，第四本账 #222）。 */
  chunk_daily_tokens: number
  /** 后端是 `datetime`；没有时区后缀，前端按本地时间展示（见 `utils/datetime.ts`）。 */
  updated_at: string | null
}

/** `GET /console/plans` 的 data。 */
export interface PlanListData {
  plans: PlanData[]
}

/** `GET /console/accounts` 的一行：账号 + 它所属租户 + 那个租户当前的套餐。 */
export interface AccountItem {
  account_id: string
  username: string
  role: string
  status: string
  tenant_id: string | null
  tenant_name: string | null
  tenant_status: string | null
  /** 管理员不属于任何租户，这里为 `null`。 */
  plan: PlanData | null
}

/** `GET /console/accounts` 的 data。 */
export interface AccountListData {
  accounts: AccountItem[]
}

/** `POST /console/accounts` 的请求体（Spec #299）。 */
export interface CreateAccountRequest {
  tenant_id: string
  tenant_name: string
  plan_code: string
  username: string
  password: string
}

/** `POST /console/accounts` 的 data（不含密码）。 */
export interface CreateAccountData {
  account_id: string
  tenant_id: string
  tenant_name: string
  username: string
  role: string
  status: string
  plan_code: string
  plan_name: string
  default_policy_id: string
}

/**
 * `PATCH /console/accounts/{id}` 的请求体。
 *
 * 后端 `extra=forbid`，所以键名只允许这三个；`undefined` 的键会被 axios 从 JSON 里丢掉，
 * 与「不发这个键」是同一件事（后端用 `exclude_none` 表达「这次不动它」）。
 */
export interface AccountPatchRequest {
  /** 换的是账号所属**租户**的套餐：套餐挂在租户上。 */
  plan_id?: number
  /** `active` / `disabled`。 */
  status?: string
  /** `active` / `disabled`；管理员账号没有租户，发这个会被 20002 拒绝。 */
  tenant_status?: string
}

/** `PATCH /console/accounts/{id}` 的 data：改前 / 改后的三键快照。 */
export interface AccountPatchData {
  account_id: string
  before: Record<string, unknown>
  after: Record<string, unknown>
}

/** 影响面里的一组对象：`count` 是全量计数，`sample` 只是最多 5 个名字。 */
export interface ImpactGroup {
  count: number
  sample: string[]
}

/** 套餐改动的试算结果（`PlanImpactData`）。 */
export interface PlanImpact {
  tenants_checked: number
  over_max_kb: ImpactGroup
  /** 新授权位之下「配置给了、套餐不给」的租户（下一次调用撞 20013）。 */
  over_capability: ImpactGroup
  policies_over_capability: number
}

/** 改 / 删套餐的请求体（`PlanPatchRequest`）；`null` 与「不发」等价，这里用可选键表达。 */
export interface PlanPatchBody {
  operation?: 'update' | 'delete'
  code?: string
  name?: string
  retrieve_allowed?: boolean
  rewrite_allowed?: boolean
  decompose_allowed?: boolean
  research_allowed?: boolean
  rerank_allowed?: boolean
  retrieve_qps?: number
  retrieve_daily?: number
  rerank_qps?: number
  rerank_daily?: number
  llm_qps?: number
  llm_daily?: number
  max_top_k?: number
  max_kb?: number
  max_kb_per_retrieve?: number
  max_documents_per_kb?: number
  max_tokens_per_kb?: number
  chunk_daily_tokens?: number
}

/** `PATCH /console/plans/{id}` 的 data：试算与真写共用这个形状。 */
export interface PlanPatchData {
  plan_id: number
  dry_run: boolean
  deleted: boolean
  before: PlanData | null
  after: PlanData | null
  /** 只有试算（`dry_run=true`）的 update 才有；delete 与真写都是 `null`。 */
  impact: PlanImpact | null
}

/** `GET /console/audit-logs` 的一行。 */
export interface AuditLogItem {
  audit_id: string
  /** 系统动作没有操作者，如实为 `null`（页面显示「系统」而不是编一个账号）。 */
  actor_id: string | null
  action: string
  target: string
  before: Record<string, unknown> | null
  after: Record<string, unknown> | null
  created_at: string
}

/** `GET /console/audit-logs` 的 data。 */
export interface AuditLogListData {
  audit_logs: AuditLogItem[]
  /** 当前筛选条件下的**全量**条数（不是本页条数）：分页器据此画页码。 */
  total: number
  /** 本页起点，原样回显请求参数——响应自解释，页面不必记住上一次的入参。 */
  offset: number
  /** 全表去重后的动作枚举，供前端动作下拉框完整展示。 */
  available_actions?: string[]
}

export interface AuditLogFilters {
  action?: string
  q?: string
  actor_id?: string
  target?: string
  start_at?: string
  end_at?: string
}

/** 「≥ 1」的数值上限；清单来自后端 `PLAN_NUMERIC_COLUMNS`。 */
export type PlanNumericField =
  | 'retrieve_qps'
  | 'retrieve_daily'
  | 'max_kb'
  | 'max_kb_per_retrieve'
  | 'max_documents_per_kb'
  | 'max_tokens_per_kb'
  | 'chunk_daily_tokens'

/** 五个「≥ 0」的数值列（0 = 关闭 / 不额外封顶）；清单来自后端 `PLAN_ZEROABLE_COLUMNS`。 */
export type PlanZeroableField =
  | 'rerank_qps'
  | 'rerank_daily'
  | 'llm_qps'
  | 'llm_daily'
  | 'max_top_k'

/** 五个授权位。 */
export type PlanCapabilityField =
  | 'retrieve_allowed'
  | 'rewrite_allowed'
  | 'decompose_allowed'
  | 'research_allowed'
  | 'rerank_allowed'

/**
 * 套餐编辑表单真正能改的字段。
 *
 * `plan_id` 与 `code` 不在里面：`code` 是脚本与日志指代这一档的名字（后端另有唯一约束），
 * 在一个勾选框面板里顺手改名，代价是所有既有脚本与文档的指代悄悄失效。名字 `name` 才是
 * 给人看的展示值，所以只有它可编辑。
 */
export type PlanEditableFields = Pick<
  PlanData,
  | 'name'
  | PlanCapabilityField
  | PlanNumericField
  | PlanZeroableField
>