import type { DocumentListItem } from './document'

/**
 * 建库接口的请求 / 响应类型与契约常量。
 *
 * 字段照 `step8/00-facts.md` §4；数值边界照 `app/models/knowledge_base.py`
 * （MIN/MAX/DEFAULT_CHUNK_SIZE 是同一个来源，前端只是把它显式化成可校验的副本）。
 *
 * ## 为什么这里没有「构建 / 版本」那一层（第 17 步·最后一批）
 *
 * 索引产物已经下放到**篇级**（`documents.current_index_generation` / `chunks.generation`）：
 * 每一篇各有自己的第几代产物，「整个库当前是第几版」这件事不再存在。于是控制面读模型里
 * 那一层字段——`build_state`（这篇与「当前这一版构建」的关系）、`needs_rebuild`（库级
 * 「该重建了」的判断，靠库的生效版本算）、`has_active_version`（库有没有生效版本）、
 * 构建行的进度（`documents_planned` / `documents_done` / `remaining` / `status` /
 * `activated_at`）——全部退场，本文件不再声明它们。
 *
 * 留下来的库级读数只有三个（都是**与构建无关**的聚合）：`document_count` / `chunk_count`
 * / `stale_documents`。最后一个是这次改造的对外读数：按篇比设置指纹，「N 篇的设置与产物
 * 不一致，重建后生效」。
 */

/** 切块策略。**必填无默认**：决定该库按 Markdown 标题结构切还是按固定窗口切。 */
export const KB_SPLIT_STRATEGIES = ['structure', 'size'] as const
export type KbSplitStrategy = (typeof KB_SPLIT_STRATEGIES)[number]

/** 后端 FormatKind 的完整清单；structure 与 size 默认均放行全部五种格式（#234）。 */
export const KB_FORMATS = ['markdown', 'text', 'docx', 'pdf', 'html'] as const
export type KbFormat = (typeof KB_FORMATS)[number]

/** 切块窗口范围与默认值（单位 token，Qwen 分词口径）。 */
export const KB_CHUNK_SIZE_MIN = 200
export const KB_CHUNK_SIZE_MAX = 2000
export const KB_CHUNK_SIZE_DEFAULT = 512

/** 切块重叠范围与默认值（单位 token，须满足 0 <= chunk_overlap < chunk_size）。 */
export const KB_CHUNK_OVERLAP_MIN = 0
export const KB_CHUNK_OVERLAP_DEFAULT = 50

/** 节段阈值范围与默认值（单位字符，第 16 步 #207）。与后端 `knowledge_base.py` 同源。 */
export const KB_SECTION_PART_MIN = 500
export const KB_SECTION_PART_MAX = 10000
export const KB_SECTION_PART_DEFAULT = 2000

/** `POST /knowledge-bases/create` 的请求体；后端 `extra=forbid`，不能多传字段。 */
export interface CreateKnowledgeBaseRequest {
  name: string
  description?: string
  split_strategy: KbSplitStrategy
  allowed_formats?: KbFormat[]
  chunk_size?: number
  /** 切块重叠：可选，缺省 50，须小于 chunk_size。 */
  chunk_overlap?: number
  /** 节段阈值：可选，缺省 2000。 */
  section_part_max_chars?: number
}

/** 建库回执：`kb_id` 就是要回填到上传表单的那个值。 */
export interface CreatedKnowledgeBase {
  kb_id: string
  name: string
  tenant_id: string
  split_strategy: string
  allowed_formats: string[]
  chunk_size: number
  chunk_overlap?: number
  section_part_max_chars: number
  created_at: string
}

/** `PATCH /console/knowledge-bases/{kb_id}/settings` 的请求体。 */
export interface UpdateKbSettingsRequest {
  name?: string
  description?: string | null
  allowed_formats?: KbFormat[]
  split_strategy?: KbSplitStrategy
  chunk_size?: number
  chunk_overlap?: number
  section_part_max_chars?: number
  /**
   * 显式二次确认：仅改动切块参数（策略/窗口/重叠/节段上限）时必须传 true，否则后端返回 20015；
   * 仅修改基础信息（名称/描述/允许上传格式）免确认、不触发重建。
   */
  confirm?: boolean
}

/**
 * 重建一个库的回执。
 *
 * 语义是**按篇投递**待更新文档：单次有批量上限，回执里的 `documents_total` 是索引版本待更新的
 * 篇数（不是全库文档总数）；`documents_dispatched < documents_total` 表示本次未全部投完，
 * 可再次点击继续投递。
 */
export interface RebuildKbReceipt {
  kb_id: string
  /** 本次真的投进队列的篇数（抢不到的篇不计）。 */
  documents_dispatched: number
  /** 索引版本待更新的篇数；大于 `documents_dispatched` 时可再次点击继续投递。 */
  documents_total: number
}

/**
 * 改设置的回执：新设置 + 这次按篇投递了多少篇。
 */
export interface UpdateKbSettingsReceipt {
  kb_id: string
  name: string
  description?: string | null
  split_strategy: string
  allowed_formats: string[]
  chunk_size: number
  chunk_overlap: number
  section_part_max_chars: number
  /** 本次真的投进队列的篇数（仅改基础信息时为 0）。 */
  documents_dispatched: number
  /** 索引版本待更新的总篇数（仅改基础信息时为 0）；大于 `documents_dispatched` 时可再次点重建继续。 */
  documents_total: number
}

/**
 * 确认弹窗读的那份事实（`GET .../settings/preview`）。
 */
export interface KbSettingsPreview {
  kb_id: string
  name: string
  description?: string | null
  split_strategy: string
  allowed_formats: string[]
  chunk_size: number
  chunk_overlap: number
  section_part_max_chars: number
  /** 这次会重建多少篇索引版本待更新的文档。 */
  documents_to_rebuild: number
  /** 这次会重写多少片（让人知道代价的量纲）。 */
  chunks_to_rebuild: number
}

/** `DELETE /console/knowledge-bases/{kb_id}` 的回执；只对空库成功（库内有文档是 20015）。 */
export interface KnowledgeBaseDeleteReceipt {
  kb_id: string
  deleted: boolean
}

/**
 * 列表页的两级树节点：父是知识库，`documents` 是它的子行。
 *
 * 字段清单来自 `step8/00-facts.md` §11 的接缝约定。**第 17 步 #227 之后它不再是列表页的
 * 主读路径**（列表改用 `fetchKbList` 摘要、详情改用 `fetchKbDocuments` 分页），但密钥页
 * （勾选这把 Key 能查哪些库）仍然要「库 + 文档」一次拿全，所以类型留着。
 *
 * 数据面的 `GET /knowledge-bases` 列表类型（`KnowledgeBaseSummary` / `KnowledgeBaseListData`）
 * 已随 #92 删除：那个端点前端不再调用，留着只会让人以为还有第二个取库入口。
 */
export interface KnowledgeBaseNode {
  kb_id: string
  name: string
  description?: string | null
  split_strategy: string
  allowed_formats: string[]
  chunk_size: number
  chunk_overlap: number
  /** 节段阈值（第 16 步 #207）：超过就在片边界把一节切成几段。改它必须重建索引。 */
  section_part_max_chars: number
  /**
   * 「N 篇待更新」（现场九·第三步）：按篇比设置指纹得出的篇数。0 = 全部最新。
   */
  stale_documents: number
  /**
   * 库级 token 容量占用（第 17 步 #221 / 用户故事 #13）；`null` = 容量读不到的降级路径。
   */
  token_usage?: { used: number; limit: number } | null
  documents: DocumentListItem[]
}

export type ConsoleTreeDocument = Omit<DocumentListItem, 'error_message'> & {
  /** 后端恒在；只有失败文档有文案，其余是 `null`。 */
  error_message?: string | null
}

export type ConsoleTreeKnowledgeBase = Omit<
  KnowledgeBaseNode,
  'allowed_formats' | 'documents' | 'chunk_overlap' | 'section_part_max_chars' | 'stale_documents'
> & {
  allowed_formats?: string[]
  documents?: ConsoleTreeDocument[]
  chunk_overlap?: number
  /** 第 16 步 #207：老缓存 / 半截负载可能没有这两项，映射层给安全默认。 */
  section_part_max_chars?: number
  /** 「N 篇待更新」：老缓存里没有时映射层按 0（= 都是最新的）。 */
  stale_documents?: number
}

export interface ConsoleTreeData {
  knowledge_bases: ConsoleTreeKnowledgeBase[]
}

/** 四态各有多少篇（卡片上的「3 篇失败」与顶部「有文档在跑」都读它）。 */
export interface DocumentStatusCounts {
  success: number
  failed: number
  processing: number
  queued: number
}

/**
 * **库摘要**：卡片网格与详情 header 用的那一份，**不含文档数组**。
 */
export interface KbSummary {
  kb_id: string
  name: string
  description?: string | null
  split_strategy: string
  allowed_formats: string[]
  chunk_size: number
  chunk_overlap: number
  section_part_max_chars: number
  document_count: number
  status_counts: DocumentStatusCounts
  /** 这个库当前索引版本 × 当前文档版本的切片总数（与检索口径一致）。 */
  chunk_count: number
  /** 索引版本待更新的篇数。0 = 全部最新。 */
  stale_documents: number
  token_usage: { used: number; limit: number } | null
}

/**
 * 详情表的一行。
 *
 * 以前这里还有第二根轴 `build_state`（「这一篇与**当前这一版构建**的关系」）。构建层
 * 退场后参照物没了：每一篇自己就有当前代，状态四态本身就是它的进度。所以只剩文档自己
 * 的那一根轴。
 */
export interface KbDocumentRow {
  document_id: string
  title: string
  source_type: string
  /** 四态：1 成功 / 2 失败 / 3 索引中 / 4 排队中。 */
  status: number
  chunk_count: number
  token_count: number
  error_message: string | null
  current_version: number
  /** 待生效文档版本号（正在排队/索引或最近一次构建失败的目标版本）。 */
  pending_version?: number | null
  /** 当前在线索引版本号（null 表示尚未生成索引版本）。 */
  current_index_generation?: number | null
  /** 索引版本是否落后于知识库当前切块设置。 */
  is_stale?: boolean
  /** 当前保留的历史文档版本总数。 */
  version_count?: number
  /** 这份文档落库的时刻（上传时写的）；刷新策略拿它判「最近一次写入」。 */
  created_at: string | null
}

/** 库列表（卡片网格）：只有摘要 + 服务端时间戳。 */
export interface KbListPayload {
  items: KbSummary[]
  /** 界面显示「数据更新于 14:03:12」用。没有它，「自动刷新停了」与「卡住了」长得一样。 */
  generated_at: string
}

/** 详情页一次拿全：库摘要 + 一页文档。 */
export interface KbDocumentsPayload {
  kb: KbSummary
  documents: KbDocumentRow[]
  total: number
  page: number
  page_size: number
  generated_at: string
}

/** 详情页取文档时的筛选。 */
export interface KbDocumentsQuery {
  page?: number
  pageSize?: number
  status?: number
  keyword?: string
}
