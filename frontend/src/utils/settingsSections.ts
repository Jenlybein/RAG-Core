import type { SettingRow } from '../types/runtimeSettings'
import { MODEL_VENDORS, vendorLabel } from './modelsPage'

/**
 * 系统参数 7 个能力子页与页内语义分组卡片的唯一前端元数据目录。
 *
 * 契约原则：
 * 1. 后端 `app/services/runtime_settings.py` 的 `SETTING_SPECS` 是白名单、档位、上下界与 `why` 的唯一真相；
 * 2. 本文件只负责「页面呈现组织」——子页归属、分组卡片、中文标题、单位、枚举候选与步进值；
 * 3. 若后端将来新增白名单键而前端尚未同步归类，会落入 `infra` 子页末尾的「其他参数」兜底卡，绝不静默消失。
 */

export type SettingsSectionId =
  | 'retrieval'
  | 'query'
  | 'rerank'
  | 'research'
  | 'indexing'
  | 'evaluation'
  | 'runtime'
  | 'infra'

export const DEFAULT_SETTINGS_SECTION: SettingsSectionId = 'retrieval'

export interface SettingOption {
  readonly value: string
  readonly label: string
}

export interface SettingFieldMeta {
  readonly key: string
  readonly label: string
  readonly description?: string
  readonly unit?: string
  readonly options?: readonly SettingOption[]
  readonly placeholder?: string
  readonly step?: number
}

export interface SettingsCardDef {
  readonly id: string
  readonly title: string
  readonly subtitle: string
  readonly keys: readonly string[]
}

export interface SettingsSectionDef {
  readonly id: SettingsSectionId
  readonly title: string
  readonly subtitle: string
  readonly cards: readonly SettingsCardDef[]
}

export interface ResolvedSettingsCard {
  readonly id: string
  readonly title: string
  readonly subtitle: string
  readonly rows: SettingRow[]
}

export const SETTINGS_SECTIONS: readonly SettingsSectionDef[] = [
  {
    id: 'retrieval',
    title: '基础召回',
    subtitle: '配置默认检索模式、双路召回深度与 Elasticsearch 关键词通道',
    cards: [
      {
        id: 'retrieval-hybrid',
        title: '混合召回与默认参数',
        subtitle: '控制默认检索模式、返回条数、双路候选池深度、RRF 融合常数与两路加权比、关键词超时降级',
        keys: [
          'RETRIEVAL_MODE',
          'TOP_K',
          'HYBRID_RECALL_TOP_K',
          'RRF_K',
          'RRF_VECTOR_WEIGHT',
          'RRF_BM25_WEIGHT',
          'KEYWORD_SEARCH_TIMEOUT_S',
        ],
      },
      {
        id: 'retrieval-keyword',
        title: '关键词引擎（Elasticsearch）',
        subtitle: '管理 BM25 关键词检索通道开关、集群地址与物理索引名',
        keys: ['KEYWORD_SEARCH_PROVIDER', 'ELASTICSEARCH_URL', 'ELASTICSEARCH_INDEX'],
      },
    ],
  },
  {
    id: 'query',
    title: '改写与分解',
    subtitle: '分别配置查询改写、查询分解规划器与默认生成大模型参数',
    cards: [
      {
        id: 'query-rewrite',
        title: '查询改写（/rewrite）',
        subtitle: '控制多轮查询改写与意图判定开关及单次超时预算',
        keys: ['QUERY_REWRITE_ENABLED', 'QUERY_REWRITE_TIMEOUT_MS'],
      },
      {
        id: 'query-decompose',
        title: '查询分解（/decompose）',
        subtitle: '控制复杂多跳问题的分解规划器超时预算',
        keys: ['DECOMPOSE_TIMEOUT_MS'],
      },
      {
        id: 'query-llm',
        title: '默认大模型（改写 / 分解 / Research 共用）',
        subtitle: '管理默认模型角色指针及回落单供应商的连接与推理参数',
        keys: [
          'model.role.default',
          'LLM_PROVIDER',
          'LLM_BASE_URL',
          'LLM_MODEL',
          'LLM_TIMEOUT_SECONDS',
          'LLM_REASONING_EFFORT',
        ],
      },
    ],
  },
  {
    id: 'rerank',
    title: '重排 Rerank',
    subtitle: '独立管理 Cross-Encoder 重排开关、端点、候选池宽度与超时降级',
    cards: [
      {
        id: 'rerank-endpoint',
        title: '重排开关与服务端点',
        subtitle: '配置专用 Cross-Encoder 开关、服务端点、模型与密钥状态',
        keys: ['RERANK_ENABLED', 'RERANK_BASE_URL', 'RERANK_MODEL', 'RERANK_API_KEY'],
      },
      {
        id: 'rerank-budget',
        title: '候选池与成本控制',
        subtitle: '限制送入重排的候选数量、单条切片截断长度与超时降级预算',
        keys: ['RERANK_MAX_CANDIDATES', 'RERANK_CHUNK_MAX_CHARS', 'RERANK_TIMEOUT_SECONDS'],
      },
    ],
  },
  {
    id: 'research',
    title: '受控研究 Research',
    subtitle: '配置受控多跳补证（/rag/research）的引用块生成超时与覆盖判定上下文上限',
    cards: [
      {
        id: 'research-finalizer',
        title: '生成阶段硬超时',
        subtitle: '控制最终引用块生成（Finalizer）的单次硬超时，超时后降级返回已收集证据',
        keys: ['RESEARCH_FINALIZER_TIMEOUT_SECONDS'],
      },
      {
        id: 'research-decider',
        title: '覆盖判定证据上下文上限',
        subtitle: '限制覆盖判定（Decider）喂给模型的证据总字符与单条截断长度',
        keys: ['RESEARCH_DECIDER_MAX_MATERIAL_CHARS', 'RESEARCH_DECIDER_MAX_ITEM_CHARS'],
      },
    ],
  },
  {
    id: 'indexing',
    title: '解析与切块',
    subtitle: '调整切块窗口、表格分片、章节上下文增强、Embedding 与 OCR 资产',
    cards: [
      {
        id: 'indexing-chunking',
        title: '切块窗口与文档上限',
        subtitle: '控制切片 token 窗口、重叠长度、表格分片行数与单文件上传上限',
        keys: ['CHUNK_SIZE', 'CHUNK_OVERLAP', 'TABLE_MAX_ROWS_PER_CHUNK', 'DOCUMENT_MAX_SIZE_MB'],
      },
      {
        id: 'indexing-section-context',
        title: '章节上下文增强',
        subtitle: '索引期为每个章节生成简短摘要并拼入检索文本，提升长文档召回',
        keys: [
          'SECTION_CONTEXT_ENABLED',
          'SECTION_CONTEXT_TIMEOUT_MS',
          'SECTION_CONTEXT_MAX_INPUT_CHARS',
        ],
      },
      {
        id: 'indexing-embedding',
        title: '向量化（Embedding）',
        subtitle: '配置文本向量化实现、模型名、向量维度与单批请求大小',
        keys: [
          'EMBEDDING_PROVIDER',
          'EMBEDDING_MODEL',
          'EMBEDDING_DIMENSIONS',
          'EMBEDDING_BATCH_SIZE',
        ],
      },
      {
        id: 'indexing-ocr',
        title: 'OCR 与分词词表',
        subtitle: '部署期绑定的 OCR 解析策略、离线模型目录与 Qwen 分词词表',
        keys: ['OCR_MODE', 'OCR_OFFLINE', 'OCR_MODEL_DIRECTORY', 'QWEN_TOKENIZER_PATH'],
      },
    ],
  },
  {
    id: 'evaluation',
    title: '评测配置',
    subtitle: '调整标准指标评测与 RAGAS 语义评测的并发度、指标并行策略及裁判模型超时预算（全部热生效）',
    cards: [
      {
        id: 'evaluation-standard',
        title: '标准指标评测并发',
        subtitle: '控制 S0–S7 阶梯评测单阶段内的题级并发度，每道题使用独立数据库会话并保持原顺序落盘',
        keys: ['EVAL_CONCURRENCY'],
      },
      {
        id: 'evaluation-ragas',
        title: 'RAGAS 语义评测与裁判参数',
        subtitle: '调节 RAGAS 题目并发数、单题内独立指标双波并行开关以及裁判模型超时与最大输出上限',
        keys: [
          'SIDE_EVIDENCE_CONCURRENCY',
          'SIDE_EVIDENCE_METRICS_PARALLEL',
          'SIDE_EVIDENCE_JUDGE_TIMEOUT_SECONDS',
          'SIDE_EVIDENCE_JUDGE_MAX_TOKENS',
        ],
      },
    ],
  },
  {
    id: 'runtime',
    title: '调度与安全',
    subtitle: '管理 Hatchet 单 Worker 并发槽位、缓存有效期、用量告警与数据保留期',
    cards: [
      {
        id: 'runtime-concurrency',
        title: 'Hatchet 公平调度与索引并发',
        subtitle: '调整单 Worker 并发槽位与单租户索引并发上限',
        keys: ['WORKER_SLOTS', 'TENANT_MAX_CONCURRENT_INDEX'],
      },
      {
        id: 'runtime-cache-session',
        title: '鉴权缓存与会话安全',
        subtitle: '控制 API Key 校验缓存、套餐缓存与控制台登录会话有效期',
        keys: [
          'KEY_VERIFY_CACHE_TTL_SECONDS',
          'PLAN_CACHE_TTL_SECONDS',
          'CONSOLE_SESSION_TTL_SECONDS',
        ],
      },
      {
        id: 'runtime-alerts-traces',
        title: '用量告警与数据保留',
        subtitle: '配置用量看板告警阈值、本地检索轨迹与历史文档/索引/用量明细的自动保留期',
        keys: [
          'USAGE_ALERT_QUOTA_PCT',
          'USAGE_ALERT_SUCCESS_DROP_PP',
          'TRACE_JSONL_RETENTION_DAYS',
          'RETENTION_DOCUMENT_VERSIONS',
          'RETENTION_INDEX_GENERATIONS',
          'RETENTION_USAGE_EVENTS_DAYS',
        ],
      },
    ],
  },
  {
    id: 'infra',
    title: '基础环境',
    subtitle: '基础设施连接地址、动态库路径与安全开关（部署期锁定，仅作运维排障查看）',
    cards: [
      {
        id: 'infra-connections',
        title: '数据库、存储与调度连接',
        subtitle: '进程启动期绑定的数据库、缓存、调度引擎、存储目录与动态库路径',
        keys: [
          'APP_ENV',
          'DATABASE_URL',
          'REDIS_URL',
          'VECTOR_STORE',
          'HATCHET_CLIENT_HOST_PORT',
          'HATCHET_CLIENT_SERVER_URL',
          'HATCHET_CLIENT_TLS_STRATEGY',
          'DOCUMENT_STORAGE_PATH',
          'PDFIUM_LIB_PATH',
          'ORT_DYLIB_PATH',
          'MODEL_BASE_URL',
          'MODEL_API_KEY',
        ],
      },
      {
        id: 'infra-security-logs',
        title: '安全门禁与日志',
        subtitle: '鉴权、限流、MCP 开关、开发占位凭证与结构化日志配置',
        keys: [
          'AUTH_ENABLED',
          'RATE_LIMIT_ENABLED',
          'ENABLE_MCP',
          'LOG_LEVEL',
          'LOG_DIR',
          'DEV_API_KEY',
          'DEV_TENANT_ID',
        ],
      },
    ],
  },
] as const

const LLM_PROVIDER_OPTIONS: readonly SettingOption[] = MODEL_VENDORS.map((vendor) => ({
  value: vendor,
  label: `${vendorLabel(vendor)} (${vendor})`,
}))

export const SETTING_FIELD_META: Readonly<Record<string, SettingFieldMeta>> = {
  // ── 1. 基础召回 ──
  RETRIEVAL_MODE: {
    key: 'RETRIEVAL_MODE',
    label: '默认检索模式',
    description: '密钥配置未指定模式时的缺省检索策略',
    options: [
      { value: 'hybrid', label: '混合' },
      { value: 'vector', label: '向量' },
      { value: 'bm25', label: '关键词' },
    ],
  },
  TOP_K: {
    key: 'TOP_K',
    label: '默认返回条数',
    description: '检索最终返回给调用方的默认切片数量',
    unit: '条',
  },
  HYBRID_RECALL_TOP_K: {
    key: 'HYBRID_RECALL_TOP_K',
    label: '双路召回深度',
    description: '混合检索时向量与关键词各路召回的候选条数',
    unit: '条',
  },
  RRF_K: {
    key: 'RRF_K',
    label: 'RRF 融合常数 k',
    description: '混合检索与多句池内合并共用的 RRF 平滑常数，值越小越偏重头部名次',
    unit: '排名常数',
    step: 5,
  },
  RRF_VECTOR_WEIGHT: {
    key: 'RRF_VECTOR_WEIGHT',
    label: 'RRF 向量通道权重',
    description: '混合检索 RRF 公式中向量语义路的权重（默认 1.0；语义主导场景常用 1.0 : 0.5 或 0.7 : 0.3）',
    unit: '权重',
    step: 0.1,
  },
  RRF_BM25_WEIGHT: {
    key: 'RRF_BM25_WEIGHT',
    label: 'RRF 关键词通道权重',
    description: '混合检索 RRF 公式中 BM25 关键词路的权重（默认 1.0；降为 0.5 可减少口语题字面噪声干扰）',
    unit: '权重',
    step: 0.1,
  },
  KEYWORD_SEARCH_TIMEOUT_S: {
    key: 'KEYWORD_SEARCH_TIMEOUT_S',
    label: '关键词通道超时',
    description: 'ES 关键词查询单次超时预算，超时后自动降级',
    unit: 's',
    step: 0.5,
  },
  KEYWORD_SEARCH_PROVIDER: {
    key: 'KEYWORD_SEARCH_PROVIDER',
    label: '关键词引擎实现',
    description: '控制 BM25 关键词检索通道是否启用',
    options: [
      { value: 'none', label: '关闭 (none)' },
      { value: 'elasticsearch', label: 'Elasticsearch' },
    ],
  },
  ELASTICSEARCH_URL: {
    key: 'ELASTICSEARCH_URL',
    label: 'Elasticsearch 地址',
    description: '关键词检索引擎的 HTTP 连接地址',
  },
  ELASTICSEARCH_INDEX: {
    key: 'ELASTICSEARCH_INDEX',
    label: '物理索引名称',
    description: '读写删统一命中的唯一 Elasticsearch 物理索引',
  },

  // ── 2. 改写与分解 ──
  QUERY_REWRITE_ENABLED: {
    key: 'QUERY_REWRITE_ENABLED',
    label: '启用查询改写',
    description: '开启后对多轮检索问题进行意图判定与单句改写',
  },
  QUERY_REWRITE_TIMEOUT_MS: {
    key: 'QUERY_REWRITE_TIMEOUT_MS',
    label: '查询改写超时',
    description: '单次改写模型调用的最大等待时间',
    unit: 'ms',
    step: 500,
  },
  DECOMPOSE_TIMEOUT_MS: {
    key: 'DECOMPOSE_TIMEOUT_MS',
    label: '查询分解超时',
    description: '复杂多跳查询分解规划器的单次超时预算',
    unit: 'ms',
    step: 500,
  },
  'model.role.default': {
    key: 'model.role.default',
    label: '默认模型角色指针',
    description: '指向模型配置表中的一条接入；留空则回落下方 .env 单供应商',
    placeholder: '留空 = 不指向（回落 .env）',
  },
  LLM_PROVIDER: {
    key: 'LLM_PROVIDER',
    label: '默认模型供应商',
    description: '未配置角色指针时回落使用的大模型供应商',
    options: LLM_PROVIDER_OPTIONS,
  },
  LLM_BASE_URL: {
    key: 'LLM_BASE_URL',
    label: '模型网关地址',
    description: '自定义兼容网关地址；留空使用该供应商默认端点',
    placeholder: '留空使用该供应商默认地址',
  },
  LLM_MODEL: {
    key: 'LLM_MODEL',
    label: '默认模型名称',
    description: '改写、分解与 Research 共用的默认模型标识',
  },
  LLM_TIMEOUT_SECONDS: {
    key: 'LLM_TIMEOUT_SECONDS',
    label: '模型调用超时',
    description: '大模型单次生成的超时预算',
    unit: 's',
    step: 5,
  },
  LLM_REASONING_EFFORT: {
    key: 'LLM_REASONING_EFFORT',
    label: '思考强度',
    description: '控制推理模型的思考档位，关闭可降低延迟与成本',
    options: [
      { value: 'off', label: '关闭' },
      { value: 'low', label: '低' },
      { value: 'medium', label: '中' },
      { value: 'high', label: '高' },
    ],
  },

  // ── 3. 重排 Rerank ──
  RERANK_ENABLED: {
    key: 'RERANK_ENABLED',
    label: '启用重排',
    description: '开启后 quality 档位检索将调用 Cross-Encoder 重排模型',
  },
  RERANK_BASE_URL: {
    key: 'RERANK_BASE_URL',
    label: '重排服务端点',
    description: '专用 Cross-Encoder 重排服务的兼容接口地址',
    placeholder: '如 https://.../compatible-api/v1',
  },
  RERANK_MODEL: {
    key: 'RERANK_MODEL',
    label: '重排模型名称',
    description: '用于候选片段精排的专用模型标识',
  },
  RERANK_API_KEY: {
    key: 'RERANK_API_KEY',
    label: '重排 API 密钥',
    description: '重排端点专用凭证（只读脱敏展示，留空回落全局模型 Key）',
  },
  RERANK_MAX_CANDIDATES: {
    key: 'RERANK_MAX_CANDIDATES',
    label: '最大重排候选数',
    description: '单次送入重排模型的候选切片数量上限',
    unit: '条',
  },
  RERANK_CHUNK_MAX_CHARS: {
    key: 'RERANK_CHUNK_MAX_CHARS',
    label: '单条切片截断长度',
    description: '送入重排前每条切片保留的最大字符数，直接影响成本',
    unit: '字符',
    step: 64,
  },
  RERANK_TIMEOUT_SECONDS: {
    key: 'RERANK_TIMEOUT_SECONDS',
    label: '重排调用超时',
    description: '重排请求超时预算，超时后自动降级返回初排结果',
    unit: 's',
    step: 1,
  },

  // ── 4. 受控研究 Research ──
  RESEARCH_FINALIZER_TIMEOUT_SECONDS: {
    key: 'RESEARCH_FINALIZER_TIMEOUT_SECONDS',
    label: '生成阶段单次硬超时',
    description: '受控研究最终引用块生成（Finalizer）的单次超时预算',
    unit: 's',
    step: 1,
  },
  RESEARCH_DECIDER_MAX_MATERIAL_CHARS: {
    key: 'RESEARCH_DECIDER_MAX_MATERIAL_CHARS',
    label: '覆盖判定证据总字符上限',
    description: '覆盖判定（Decider）喂给模型的全部证据文本最大字符数',
    unit: '字符',
    step: 1000,
  },
  RESEARCH_DECIDER_MAX_ITEM_CHARS: {
    key: 'RESEARCH_DECIDER_MAX_ITEM_CHARS',
    label: '覆盖判定单条证据上限',
    description: '覆盖判定（Decider）单条证据片段的最大截断字符数',
    unit: '字符',
    step: 100,
  },

  // ── 5. 解析与切块 ──
  CHUNK_SIZE: {
    key: 'CHUNK_SIZE',
    label: '切块目标长度',
    description: '单条切片的目标 token 窗口大小',
    unit: 'token',
  },
  CHUNK_OVERLAP: {
    key: 'CHUNK_OVERLAP',
    label: '相邻切块重叠',
    description: '相邻切片之间保留的重叠 token 数',
    unit: 'token',
  },
  TABLE_MAX_ROWS_PER_CHUNK: {
    key: 'TABLE_MAX_ROWS_PER_CHUNK',
    label: '单块表格最大行数',
    description: '长表格拆分为多个切片时每块允许的最大数据行数',
    unit: '行',
  },
  DOCUMENT_MAX_SIZE_MB: {
    key: 'DOCUMENT_MAX_SIZE_MB',
    label: '单文件上传上限',
    description: '知识库单次上传文档允许的最大体积',
    unit: 'MB',
  },
  SECTION_CONTEXT_ENABLED: {
    key: 'SECTION_CONTEXT_ENABLED',
    label: '启用章节上下文',
    description: '索引期为每个章节生成摘要说明并拼入检索文本',
  },
  SECTION_CONTEXT_TIMEOUT_MS: {
    key: 'SECTION_CONTEXT_TIMEOUT_MS',
    label: '章节摘要超时',
    description: '单次生成章节说明的超时预算',
    unit: 'ms',
    step: 500,
  },
  SECTION_CONTEXT_MAX_INPUT_CHARS: {
    key: 'SECTION_CONTEXT_MAX_INPUT_CHARS',
    label: '章节正文输入上限',
    description: '送入模型生成章节说明时截取的最大正文字符数',
    unit: '字符',
    step: 100,
  },
  EMBEDDING_PROVIDER: {
    key: 'EMBEDDING_PROVIDER',
    label: '向量化实现',
    description: '文本向量化客户端的底层实现方式',
    options: [
      { value: 'langchain', label: 'LangChain' },
      { value: 'openai_compatible', label: 'OpenAI 兼容直连' },
    ],
  },
  EMBEDDING_MODEL: {
    key: 'EMBEDDING_MODEL',
    label: '向量模型名称',
    description: '用于文档切块与查询编码的 Embedding 模型',
  },
  EMBEDDING_DIMENSIONS: {
    key: 'EMBEDDING_DIMENSIONS',
    label: '向量维度',
    description: '向量列存储的固定维度，须与数据库表结构一致',
    unit: '维',
  },
  EMBEDDING_BATCH_SIZE: {
    key: 'EMBEDDING_BATCH_SIZE',
    label: '向量化单批大小',
    description: '单次 HTTP 请求批量发送的切片数量，需不超过供应商上限',
    unit: '条',
  },
  OCR_MODE: {
    key: 'OCR_MODE',
    label: 'OCR 解析模式',
    description: 'PDF 扫描页的 OCR 触发策略（off / auto / force）',
  },
  OCR_OFFLINE: {
    key: 'OCR_OFFLINE',
    label: 'OCR 离线模式',
    description: '开启后仅使用本地模型目录，禁止运行期联网下载资产',
  },
  OCR_MODEL_DIRECTORY: {
    key: 'OCR_MODEL_DIRECTORY',
    label: 'OCR 模型目录',
    description: '本地 OCR 推理模型资产存放路径',
  },
  QWEN_TOKENIZER_PATH: {
    key: 'QWEN_TOKENIZER_PATH',
    label: 'Qwen 分词词表路径',
    description: '切块 token 计数所依赖的本地词表文件路径',
  },

  // ── 6. 调度与安全 ──
  WORKER_SLOTS: {
    key: 'WORKER_SLOTS',
    label: '单 Worker 并发槽位',
    description: 'Hatchet 单个 Worker 进程可同时执行的任务槽位总数',
    unit: '槽',
  },
  TENANT_MAX_CONCURRENT_INDEX: {
    key: 'TENANT_MAX_CONCURRENT_INDEX',
    label: '单租户最大并发索引',
    description: '单个租户同时运行的文档索引任务上限（须 ≤ 并发槽位）',
    unit: '篇',
  },
  EVAL_CONCURRENCY: {
    key: 'EVAL_CONCURRENCY',
    label: '标准评测并发题数',
    description: '标准指标阶梯评测（S0–S7）单阶段同时执行的题目数量（建议 4~8，视模型 RPM 而定）',
    unit: '题',
    step: 1,
  },
  SIDE_EVIDENCE_CONCURRENCY: {
    key: 'SIDE_EVIDENCE_CONCURRENCY',
    label: 'RAGAS 并发题数',
    description: 'RAGAS 语义评测跑批时同时评分的题目并发数（建议 4~8）',
    unit: '题',
    step: 1,
  },
  SIDE_EVIDENCE_METRICS_PARALLEL: {
    key: 'SIDE_EVIDENCE_METRICS_PARALLEL',
    label: '单题指标并行评判',
    description: '开启后每道题分两波并行计算独立指标（CP+CR+参考回答 → Faith+Relevancy）并并行评判逐切片',
  },
  SIDE_EVIDENCE_JUDGE_TIMEOUT_SECONDS: {
    key: 'SIDE_EVIDENCE_JUDGE_TIMEOUT_SECONDS',
    label: '裁判模型调用超时',
    description: 'RAGAS 裁判模型与向量化单次请求的超时上限',
    unit: 's',
    step: 15,
  },
  SIDE_EVIDENCE_JUDGE_MAX_TOKENS: {
    key: 'SIDE_EVIDENCE_JUDGE_MAX_TOKENS',
    label: '裁判输出 Token 上限',
    description: 'RAGAS 裁判模型单次响应允许的最大 token 数（长题建议 ≥ 4096）',
    unit: 'tok',
    step: 1024,
  },
  KEY_VERIFY_CACHE_TTL_SECONDS: {
    key: 'KEY_VERIFY_CACHE_TTL_SECONDS',
    label: 'Key 校验缓存 TTL',
    description: 'API Key 密码学校验结果的 Redis 缓存有效期',
    unit: 's',
    step: 10,
  },
  PLAN_CACHE_TTL_SECONDS: {
    key: 'PLAN_CACHE_TTL_SECONDS',
    label: '套餐配置缓存 TTL',
    description: '租户套餐与配额规则的缓存有效期',
    unit: 's',
    step: 10,
  },
  CONSOLE_SESSION_TTL_SECONDS: {
    key: 'CONSOLE_SESSION_TTL_SECONDS',
    label: '控制台会话有效期',
    description: '管理员与租户登录控制台后的会话保持时长',
    unit: 's',
    step: 600,
  },
  USAGE_ALERT_QUOTA_PCT: {
    key: 'USAGE_ALERT_QUOTA_PCT',
    label: '配额快满告警阈值',
    description: '当日用量达到该百分比时在看板触发告警提示',
    unit: '%',
  },
  USAGE_ALERT_SUCCESS_DROP_PP: {
    key: 'USAGE_ALERT_SUCCESS_DROP_PP',
    label: '成功率骤降阈值',
    description: '成功率较上一窗口下降超过该百分点时触发告警提示',
    unit: 'pp',
  },
  TRACE_JSONL_RETENTION_DAYS: {
    key: 'TRACE_JSONL_RETENTION_DAYS',
    label: '轨迹日志保留天数',
    description: '本地 JSONL 检索轨迹文件的自动保留天数',
    unit: '天',
  },
  RETENTION_DOCUMENT_VERSIONS: {
    key: 'RETENTION_DOCUMENT_VERSIONS',
    label: '文档历史归档保留稿数',
    description: '每篇文档自动保留的历史归档稿数上限，超出由清扫器回收',
    unit: '稿',
  },
  RETENTION_INDEX_GENERATIONS: {
    key: 'RETENTION_INDEX_GENERATIONS',
    label: '索引产物保留代数',
    description: '每篇文档自动保留的索引产物代数上限，超出由清扫器回收',
    unit: '版',
  },
  RETENTION_USAGE_EVENTS_DAYS: {
    key: 'RETENTION_USAGE_EVENTS_DAYS',
    label: '用量明细保留天数',
    description: '用量明细（usage_events）自动保留天数，过期由清扫器清理',
    unit: '天',
  },

  // ── 7. 基础环境 ──
  APP_ENV: {
    key: 'APP_ENV',
    label: '运行环境',
    description: '当前部署环境标识（local / staging / production）',
  },
  DATABASE_URL: {
    key: 'DATABASE_URL',
    label: 'PostgreSQL 连接地址',
    description: '主业务与向量数据所在的数据库连接串',
  },
  REDIS_URL: {
    key: 'REDIS_URL',
    label: 'Redis 连接地址',
    description: '限流、缓存与 SSE 消息总线共用的 Redis 实例地址',
  },
  VECTOR_STORE: {
    key: 'VECTOR_STORE',
    label: '向量存储引擎',
    description: '底层向量索引存储实现类型',
  },
  HATCHET_CLIENT_HOST_PORT: {
    key: 'HATCHET_CLIENT_HOST_PORT',
    label: 'Hatchet gRPC 地址',
    description: '任务投递端与 Worker 连接 Hatchet 引擎的 gRPC 地址',
  },
  HATCHET_CLIENT_SERVER_URL: {
    key: 'HATCHET_CLIENT_SERVER_URL',
    label: 'Hatchet REST 地址',
    description: 'Hatchet 管理面 REST API 服务地址',
  },
  HATCHET_CLIENT_TLS_STRATEGY: {
    key: 'HATCHET_CLIENT_TLS_STRATEGY',
    label: 'Hatchet TLS 策略',
    description: 'Hatchet gRPC 客户端连接加密策略（none / tls / mtls）',
  },
  DOCUMENT_STORAGE_PATH: {
    key: 'DOCUMENT_STORAGE_PATH',
    label: '原始文档存储路径',
    description: '上传文档落盘的本地绝对或相对目录',
  },
  PDFIUM_LIB_PATH: {
    key: 'PDFIUM_LIB_PATH',
    label: 'PDFium 动态库路径',
    description: 'PDF 页面渲染依赖的 PDFium 动态库路径',
  },
  ORT_DYLIB_PATH: {
    key: 'ORT_DYLIB_PATH',
    label: 'ONNX Runtime 动态库路径',
    description: '本地模型推理依赖的 ONNX Runtime 动态库路径',
  },
  MODEL_BASE_URL: {
    key: 'MODEL_BASE_URL',
    label: '全局模型网关地址',
    description: '单供应商模式下 Embedding 与默认模型共用的网关地址',
  },
  MODEL_API_KEY: {
    key: 'MODEL_API_KEY',
    label: '全局模型 API 密钥',
    description: '单供应商模式下的主 API 密钥（脱敏展示）',
  },
  AUTH_ENABLED: {
    key: 'AUTH_ENABLED',
    label: '启用 API Key 鉴权',
    description: '安全开关：生产环境必须开启，关闭仅用于本地开发',
  },
  RATE_LIMIT_ENABLED: {
    key: 'RATE_LIMIT_ENABLED',
    label: '启用限流与日配额',
    description: '安全开关：控制秒级限流与租户日配额拦截是否生效',
  },
  ENABLE_MCP: {
    key: 'ENABLE_MCP',
    label: '启用 MCP 子应用',
    description: '控制启动期是否挂载 /mcp/ 协议服务',
  },
  LOG_LEVEL: {
    key: 'LOG_LEVEL',
    label: '日志输出级别',
    description: '结构化日志处理器的最低输出级别',
  },
  LOG_DIR: {
    key: 'LOG_DIR',
    label: '日志文件目录',
    description: '滚动日志文件的本地落盘目录',
  },
  DEV_API_KEY: {
    key: 'DEV_API_KEY',
    label: '开发环境占位 Key',
    description: '关闭鉴权时用于识别本地开发请求的固定口令',
  },
  DEV_TENANT_ID: {
    key: 'DEV_TENANT_ID',
    label: '开发环境默认租户',
    description: '关闭鉴权时本地开发请求归属的默认租户 ID',
  },
}

const SECTION_BY_ID: ReadonlyMap<SettingsSectionId, SettingsSectionDef> = new Map(
  SETTINGS_SECTIONS.map((section) => [section.id, section]),
)

const SECTION_ID_BY_KEY: ReadonlyMap<string, SettingsSectionId> = (() => {
  const map = new Map<string, SettingsSectionId>()
  for (const section of SETTINGS_SECTIONS) {
    for (const card of section.cards) {
      for (const key of card.keys) {
        map.set(key, section.id)
      }
    }
  }
  return map
})()

/** 目录中已显式归类的全部参数键（顺序与子页及卡片声明一致）。 */
export const ALL_MAPPED_SETTING_KEYS: readonly string[] = SETTINGS_SECTIONS.flatMap((section) =>
  section.cards.flatMap((card) => [...card.keys]),
)

const MAPPED_KEY_SET: ReadonlySet<string> = new Set(ALL_MAPPED_SETTING_KEYS)

/** 将路由参数规整为合法子页 ID，缺失或非法值回落到默认子页 `retrieval`。 */
export function resolveSectionId(raw: unknown): SettingsSectionId {
  const candidate = Array.isArray(raw) ? raw[0] : raw
  if (typeof candidate === 'string' && SECTION_BY_ID.has(candidate as SettingsSectionId)) {
    return candidate as SettingsSectionId
  }
  return DEFAULT_SETTINGS_SECTION
}

export function getSectionDef(id: SettingsSectionId): SettingsSectionDef {
  return SECTION_BY_ID.get(id) ?? SETTINGS_SECTIONS[0]
}

export function getFieldMeta(key: string): SettingFieldMeta {
  return SETTING_FIELD_META[key] ?? { key, label: key }
}

export function sectionIdOfKey(key: string): SettingsSectionId | null {
  return SECTION_ID_BY_KEY.get(key) ?? null
}

/** 兜底子页：后端新增但尚未编入前端目录的键统一落到 `infra` 的「其他参数」卡，保证不遗漏。 */
export const UNMAPPED_FALLBACK_SECTION: SettingsSectionId = 'infra'

/**
 * 取出当前子页归属的全部行（含 `infra` 子页下的未归类兜底行），保留卡片声明顺序。
 */
export function rowsForSection(
  sectionId: SettingsSectionId,
  allRows: readonly SettingRow[],
): SettingRow[] {
  const rowByKey = new Map(allRows.map((row) => [row.key, row]))
  const section = getSectionDef(sectionId)
  const result: SettingRow[] = []

  for (const card of section.cards) {
    for (const key of card.keys) {
      const row = rowByKey.get(key)
      if (row !== undefined) result.push(row)
    }
  }

  if (sectionId === UNMAPPED_FALLBACK_SECTION) {
    for (const row of allRows) {
      if (!MAPPED_KEY_SET.has(row.key)) {
        result.push(row)
      }
    }
  }

  return result
}

/**
 * 将后端返回的参数行按当前子页组装为语义卡片列表；可选传入过滤谓词，空卡片自动省略。
 */
export function buildSectionCards(
  sectionId: SettingsSectionId,
  allRows: readonly SettingRow[],
  predicate?: (row: SettingRow) => boolean,
): ResolvedSettingsCard[] {
  const rowByKey = new Map(allRows.map((row) => [row.key, row]))
  const section = getSectionDef(sectionId)
  const cards: ResolvedSettingsCard[] = []

  for (const card of section.cards) {
    const matched: SettingRow[] = []
    for (const key of card.keys) {
      const row = rowByKey.get(key)
      if (row === undefined) continue
      if (predicate !== undefined && !predicate(row)) continue
      matched.push(row)
    }
    if (matched.length > 0) {
      cards.push({
        id: card.id,
        title: card.title,
        subtitle: card.subtitle,
        rows: matched,
      })
    }
  }

  if (sectionId === UNMAPPED_FALLBACK_SECTION) {
    const unmapped = allRows.filter(
      (row) => !MAPPED_KEY_SET.has(row.key) && (predicate === undefined || predicate(row)),
    )
    if (unmapped.length > 0) {
      cards.push({
        id: 'infra-other-unmapped',
        title: '其他参数',
        subtitle: '后端新增但尚未归入专属能力分组的运行时参数',
        rows: unmapped,
      })
    }
  }

  return cards
}
