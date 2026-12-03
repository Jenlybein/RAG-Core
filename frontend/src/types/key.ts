/**
 * 控制面 Key 与密钥配置的类型：字段逐个照 `app/schemas/console_keys.py`，
 * 一个都不发明。
 *
 * 为什么要在前端再抄一份契约：`GET /console/keys` 一行的形状（打码形态 + 它引用的
 * 那套配置）是页面的全部输入；只写 `unknown` 或随手 `any` 会让「后端加了一列」和
 * 「后端改了一列的名字」两种事故都等到运行时才暴露。这里显式列出来，`vue-tsc` 就会
 * 在字段名对不上时先报错。
 *
 * 几个刻意写下的契约事实：
 *
 * - **`policy` 可以是 `null`**（结构上成立：配置独立于 Key，删 Key 不删配置，反过来一条
 *   指向已不存在配置的 Key 也可能存在）。页面不能拿它当「一定有配置」来渲染；
 * - **列表里没有原文**：库里只存 scrypt 哈希与末 5 位，完整 Key 只在签发响应
 *   （`IssuedKeyData.key_plaintext`）里出现一次。调试台由用户自己把那一串粘进去；
 * - **第 13 步起没有档位**（ADR-0032）：`profile` / `custom_options` 已从后端表里删除，
 *   用多好由 `retrieval_mode` / `retrieval_top_k` / `retrieval_rerank` 三项直参数表达。
 *   界面上的 speed / balanced / quality 只是「一键填好这三项」的预设按钮，不是契约字段。
 */

/** 三项直参数里的检索方式；与 `app/core/config.py` 的 `SUPPORTED_RETRIEVAL_MODES` 同源。 */
export const RETRIEVAL_MODES = ['vector', 'bm25', 'hybrid'] as const
export type RetrievalMode = (typeof RETRIEVAL_MODES)[number]

/** `retrieval_top_k` 的平台上下限（`app/services/retrieval_options.py` 的 MIN/MAX_TOP_K）。 */
export const TOP_K_MIN = 1
export const TOP_K_MAX = 50
/** 新建配置时的默认返回条数：与后端 `KeyPolicyInput.retrieval_top_k` 的默认值一致。 */
export const TOP_K_DEFAULT = 5

/**
 * 查询分解独立参数的上下限与默认值（#244）：与后端 `app/services/retrieval_options.py`
 * 同源，前端校验边界与后端 20015 校验保持一致。
 */
export const DECOMPOSE_MAX_SUB_QUERIES_MIN = 2
export const DECOMPOSE_MAX_SUB_QUERIES_MAX = 6
export const DECOMPOSE_MAX_SUB_QUERIES_DEFAULT = 4
export const DECOMPOSE_PER_SUB_TOP_K_MIN = 1
export const DECOMPOSE_PER_SUB_TOP_K_MAX = 5
export const DECOMPOSE_PER_SUB_TOP_K_DEFAULT = 3

/**
 * 受控 Research 独立预算参数的全局硬上下限与默认值（#267）：与后端
 * `app/services/research_limits.py` 同源，前端校验边界与后端 20015 校验保持一致。
 */
export const RESEARCH_MAX_POINTS_MIN = 1
export const RESEARCH_MAX_POINTS_MAX = 6
export const RESEARCH_MAX_POINTS_DEFAULT = 5

export const RESEARCH_MAX_FIRST_ROUND_QUERIES_MIN = 1
export const RESEARCH_MAX_FIRST_ROUND_QUERIES_MAX = 5
export const RESEARCH_MAX_FIRST_ROUND_QUERIES_DEFAULT = 4

export const RESEARCH_MAX_FOLLOWUP_ROUNDS_MIN = 0
export const RESEARCH_MAX_FOLLOWUP_ROUNDS_MAX = 3
export const RESEARCH_MAX_FOLLOWUP_ROUNDS_DEFAULT = 2

export const RESEARCH_MAX_FOLLOWUP_QUERIES_MIN = 1
export const RESEARCH_MAX_FOLLOWUP_QUERIES_MAX = 4
export const RESEARCH_MAX_FOLLOWUP_QUERIES_DEFAULT = 2

export const RESEARCH_MAX_MODEL_CALLS_MIN = 2
export const RESEARCH_MAX_MODEL_CALLS_MAX = 7
export const RESEARCH_MAX_MODEL_CALLS_DEFAULT = 5

export const RESEARCH_STAGE_BUDGET_SECONDS_MIN = 15
export const RESEARCH_STAGE_BUDGET_SECONDS_MAX = 180
export const RESEARCH_STAGE_BUDGET_SECONDS_DEFAULT = 90

export const RESEARCH_PARAM_FIELDS = [
  'research_max_points',
  'research_max_first_round_queries',
  'research_max_followup_rounds',
  'research_max_followup_queries',
  'research_max_model_calls',
  'research_stage_budget_seconds',
] as const
export type ResearchParamField = (typeof RESEARCH_PARAM_FIELDS)[number]

/**
 * 一条结果正文的硬上限（字符，第 16 步 #207）。与后端
 * `KeyPolicySnapshot.max_unit_chars` 的默认值同源；正常情况永不触发（节段 ≤ 库阈值 ≤ 上限），
 * 它管的是老索引、表格单元与「片边界使节段超阈值」。
 */
export const MAX_UNIT_CHARS_DEFAULT = 2000
export const MAX_UNIT_CHARS_MIN = 200
export const MAX_UNIT_CHARS_MAX = 20000

/** 五项授权位对应的配置字段名；清单与后端 `KeyPolicyData` 的第二组一致。 */
export const POLICY_CAPABILITY_FIELDS = [
  'retrieve_allowed',
  'rewrite_allowed',
  'decompose_allowed',
  'research_allowed',
  'rerank_allowed',
] as const
export type PolicyCapabilityField = (typeof POLICY_CAPABILITY_FIELDS)[number]

/** 三本账 × 两格的六个额度字段；`retrieve_*` 必须 ≥1，其余四格 0 合法（= 不给额度）。 */
export const POLICY_QUOTA_FIELDS = [
  'retrieve_qps',
  'retrieve_daily',
  'rerank_qps',
  'rerank_daily',
  'llm_qps',
  'llm_daily',
] as const
export type PolicyQuotaField = (typeof POLICY_QUOTA_FIELDS)[number]

/** 三项直参数 + 查询分解独立参数 + 受控 Research 预算参数 + 两个形状开关 + 正文上限。 */
export const POLICY_PARAM_FIELDS = [
  'retrieval_mode',
  'retrieval_top_k',
  'retrieval_rerank',
  'decompose_max_sub_queries',
  'decompose_per_sub_top_k',
  'research_max_points',
  'research_max_first_round_queries',
  'research_max_followup_rounds',
  'research_max_followup_queries',
  'research_max_model_calls',
  'research_stage_budget_seconds',
  'include_parent',
  'expand_table_rows',
  'max_unit_chars',
] as const

/**
 * 参数预设：只是把三项直参数一键填好的按钮，**不是契约字段**。
 *
 * 后端不再有档位概念（ADR-0032）：点一下等于替用户填三个输入框，之后每一项都可以
 * 单独再改。预设不承诺链路、不参与判定，所以这里不导出「档位类型」。
 */
export const PARAM_PRESETS = [
  { name: 'speed', hint: '只走向量检索', mode: 'vector', top_k: TOP_K_DEFAULT, rerank: false },
  { name: 'balanced', hint: '向量 + 关键词', mode: 'hybrid', top_k: TOP_K_DEFAULT, rerank: false },
  { name: 'quality', hint: '混合检索 + 重排', mode: 'hybrid', top_k: TOP_K_DEFAULT, rerank: true },
] as const satisfies readonly {
  name: string
  hint: string
  mode: RetrievalMode
  top_k: number
  rerank: boolean
}[]

/**
 * 一套配置的**全量**五组值（`KeyPolicyData` 去掉 id 与 name）。
 *
 * 签发时与后端 `KeyPolicyInput` 的默认值同义：只开基线 `retrieve` 一个位、加工能力的
 * 两本账全 0、形状全开、白名单为空（空 = 什么都没圈定，不是「全部」）。
 * `retrieve_qps` / `retrieve_daily` 没有默认值——它们必须由人填。
 */
export interface KeyPolicyInput {
  /** 第一组：数据范围。空列表 = 什么都没圈定（不是「全部」）。 */
  allowed_kb_ids: string[]
  /** 第二组：五个授权位。 */
  retrieve_allowed: boolean
  rewrite_allowed: boolean
  decompose_allowed: boolean
  research_allowed: boolean
  rerank_allowed: boolean
  /** 第三组：三本账额度（Key 级那一半）。 */
  retrieve_qps: number
  retrieve_daily: number
  rerank_qps: number
  rerank_daily: number
  llm_qps: number
  llm_daily: number
  /** 第四组：三项直参数 + 查询分解独立参数（#244）+ 受控 Research 预算参数（#267）。 */
  retrieval_mode: string
  retrieval_top_k: number
  retrieval_rerank: boolean
  decompose_max_sub_queries: number
  decompose_per_sub_top_k: number
  research_max_points: number
  research_max_first_round_queries: number
  research_max_followup_rounds: number
  research_max_followup_queries: number
  research_max_model_calls: number
  research_stage_budget_seconds: number
  /** 第五组：结果形状。 */
  include_parent: boolean
  expand_table_rows: boolean
  /** 一条结果正文的硬上限（字符）。与 `top_k` 同类：这次调用要多少东西。 */
  max_unit_chars: number
}

/** 一套配置（列表 / 签发 / 改配置的响应都用这一个形状）。 */
export interface KeyPolicyData extends KeyPolicyInput {
  policy_id: string
  name: string
}

/** 一条 Key（列表的一行）。 */
export interface KeyData {
  key_id: string
  label: string | null
  /** `rc_live_…4f3a2`：库里只有哈希与末 5 位，这是**唯一**能看到的形态。 */
  key_masked: string
  status: string
  /** 配置缺失（或指向别的租户的坏数据）时如实为 `null`，不是编一套默认值。 */
  policy: KeyPolicyData | null
  /**
   * 过渡密钥（重新生成后 24 小时内仍可用的旧密钥本体）的打码形态。
   *
   * 没轮换过是 `null`；**轮换过就一直在**——哪怕窗口自然到期、或被提前作废之后，
   * 后端仍保留这一列（显示旧址末 5 位、审计也靠它）。所以它只回答「轮换过没有」，
   * 「现在还能不能用」必须看 `prev_key_expires_at > now`。
   */
  prev_key_masked: string | null
  /**
   * 过渡窗口的截止时刻（带时区 ISO 串）；`null` = 从没轮换过。
   *
   * 提前作废实现成「把截止时刻改到过去」，因此这个值仍然存在、只是已经小于现在——
   * 界面上「过渡期还在不在」的唯一判据就是它，而不是 `prev_key_masked`。
   */
  prev_key_expires_at: string | null
  /** 最近一次重新生成的时刻；`null` = 从没轮换过。 */
  rotated_at: string | null
}

/**
 * 签发成功的返回值：列表那一行 + **只此一次**的完整 Key。
 *
 * `key_plaintext` 只在签发响应里出现。此后连平台管理员都取不回来（库里只存 scrypt
 * 哈希），所以页面必须在弹窗里当场把它交给人：复制走，或者直接去调试台试一把。
 */
export interface IssuedKeyData extends KeyData {
  key_plaintext: string
}

export interface KeyListData {
  keys: KeyData[]
}

/** 策略分组卡片里的一把 Key 摘要（不重复嵌套整份 policy）。 */
export interface KeySummaryItem {
  key_id: string
  label: string | null
  key_masked: string
  status: string
  created_at: string | null
  prev_key_masked: string | null
  prev_key_expires_at: string | null
  rotated_at: string | null
}

/** 一套策略及其旗下绑定的全部 Key（含 0 Key 空闲策略）。 */
export interface KeyPolicyGroupData {
  policy: KeyPolicyData
  key_count: number
  keys: KeySummaryItem[]
}

export interface KeyPolicyListData {
  policies: KeyPolicyGroupData[]
}

/**
 * 签发请求：`label` 只是备注名，鉴权永远不读它。
 *
 * `policy_id`（复用已有策略）与 `policy`（新建独立策略）互斥二选一。
 */
export type KeyIssueRequest =
  | {
      label?: string | null
      policy: KeyPolicyInput
      policy_id?: undefined
    }
  | {
      label?: string | null
      policy_id: string
      policy?: undefined
    }

/** 改配置的请求：**部分更新**，没发的字段（以及发 `null` 的）都表示「这次不动它」。 */
export type KeyPolicyPatch = Partial<KeyPolicyInput> & { name?: string }

/** 改配置的回执：真变了的字段在 `changed` 里，空列表表示给出的字段都与原值相同。 */
export interface KeyPolicyPatchResult {
  policy_id: string
  before: Record<string, unknown>
  after: Record<string, unknown>
  changed: string[]
  /** 当前绑定到该策略的 API Key 数量（改完下一次调用即对这些 Key 全部生效）。 */
  affected_key_count?: number
}

/** 删 Key 的回执（配置不跟着删）。 */
export interface KeyDeleteReceipt {
  key_id: string
  deleted: boolean
}

/** 删除空闲策略的回执（仅 0 Key 引用时允许）。 */
export interface DeleteKeyPolicyReceipt {
  policy_id: string
  deleted: boolean
}

/**
 * 作废过渡密钥的回执。
 *
 * `revoked=false` 是**幂等**答案（已经没有过渡密钥可作废），不是失败：按钮只在窗口期内
 * 出现，但重试、双击、两个标签页同时点都不该变成一个错误码，界面也就不该弹红字。
 */
export interface KeyRevokePreviousReceipt {
  key_id: string
  revoked: boolean
}

/**
 * 配置编辑器的表单状态。
 *
 * 第 13 步起与 `KeyPolicyInput` 完全同形：所有字段都是具名的具体值（不再有「缺键 =
 * 跟部署缺省走」的自由字典），`el-select` / `el-input-number` / `el-switch` 直接绑。
 */
export type PolicyForm = KeyPolicyInput

/** 可勾选的知识库选项（来自控制面树，只取页面要用的两列）。 */
export interface KbOption {
  kb_id: string
  name: string
}