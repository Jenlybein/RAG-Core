import { consoleHttp } from '../lib/consoleHttp'
import type {
  DocumentContent,
  DocumentDeleteReceipt,
  DocumentListItem,
  DocumentPendingVersionDiscardReceipt,
  DocumentReindexReceipt,
  DocumentRollbackReceipt,
  DocumentUploadReceipt,
  DocumentVersionCreateReceipt,
  DocumentVersionList,
} from '../types/document'
import { KB_CHUNK_OVERLAP_DEFAULT, KB_SECTION_PART_DEFAULT } from '../types/knowledgeBase'
import type {
  ConsoleTreeData,
  KbDocumentsPayload,
  KbDocumentsQuery,
  KbListPayload,
  ConsoleTreeDocument,
  CreatedKnowledgeBase,
  CreateKnowledgeBaseRequest,
  KbSettingsPreview,
  KnowledgeBaseDeleteReceipt,
  KnowledgeBaseNode,
  RebuildKbReceipt,
  UpdateKbSettingsReceipt,
  UpdateKbSettingsRequest,
} from '../types/knowledgeBase'

/**
 * 控制面「知识库与文档」接口（`app/api/routes/console_kbs.py`）。
 *
 * 本票 (#89) 先把**读**（树）切到控制面；#92 再把**写**（建库、上传、删文档、重建）
 * 切过来，于是上传页与列表页都不再打数据面。为什么单独放一个 `consoleKb.ts` 而不是
 * 塞进 `knowledgeBaseService.ts`：后者历史上是数据面（Bearer Key）的入口，本文件是
 * 唯一走控制面（会话 cookie）的知识库文件。把「哪扇门」提到文件粒度后，
 * `grep consoleHttp` 就能看全控制面接口。`fetchTree` 留在 `knowledgeBaseService`：
 * 它的签名被页面与轮询依赖，换个文件等于改调用点。
 *
 * 为什么页面一行不用改：端点直出的形状（`kb_id/name/split_strategy/allowed_formats/
 * chunk_size/documents[]`）与页面认的 `KnowledgeBaseNode[]` 一致；建库与上传/重建/删除的
 * 回执也复用数据面的模型（换的是门，不是契约）。
 */
export const CONSOLE_KB_TREE_PATH = '/console/knowledge-bases/tree'

/** 改库切块设置（第 16 步 #207）：提交即整库重建，所以请求体里带 `confirm`。 */
export function kbSettingsPath(kbId: string): string {
  return `/console/knowledge-bases/${kbId}/settings`
}

/** 确认弹窗前读的那份事实：当前设置、生效参数、这次重建的量。 */
export function fetchKbSettingsPreview(
  kbId: string,
  /**
   * **将要保存的那份设置**。带上它，回答的是「按这份设置保存会重切几篇」；不带就是
   * 「按现在的设置，库里已经落后几篇」。
   *
   * 确认弹窗必须带：改设置之后每篇的指纹都必然变，所以按当前设置算出来是 0，而那个 0
   * 会被读成「这次改动什么都不做」（现场实测就是这句）。
   */
  proposed?: {
    split_strategy?: string
    chunk_size?: number
    chunk_overlap?: number
    section_part_max_chars?: number
  },
): Promise<KbSettingsPreview> {
  const query: string[] = []
  if (proposed?.split_strategy !== undefined) {
    query.push(`split_strategy=${encodeURIComponent(proposed.split_strategy)}`)
  }
  if (proposed?.chunk_size !== undefined) {
    query.push(`chunk_size=${proposed.chunk_size}`)
  }
  if (proposed?.chunk_overlap !== undefined) {
    query.push(`chunk_overlap=${proposed.chunk_overlap}`)
  }
  if (proposed?.section_part_max_chars !== undefined) {
    query.push(`section_part_max_chars=${proposed.section_part_max_chars}`)
  }
  const suffix = query.length > 0 ? `?${query.join('&')}` : ''
  return consoleHttp.get<KbSettingsPreview>(`${kbSettingsPath(kbId)}/preview${suffix}`)
}

/** 改设置：仅改基础信息免 confirm 不重建；改切块参数时 `confirm=false` 后端回 20015。 */
export function updateKbSettingsConsole(
  kbId: string,
  payload: UpdateKbSettingsRequest,
): Promise<UpdateKbSettingsReceipt> {
  return consoleHttp.patch<UpdateKbSettingsReceipt>(kbSettingsPath(kbId), payload)
}

/**
 * 按**当前**切块设置重建整个库。
 *
 * 语义是「整库范围内按篇投递」：后端不再起一个库级构建，而是把每篇文档按其当前设置
 * 重新排队重切（每篇各自推进自己的索引版本）。所以回执里没有构建行，只有投了多少篇
 * （见 :type:`RebuildKbReceipt`）。
 *
 * 这不是「逐篇点重建」的替代品：它是一次全库操作，代价仍是全库重嵌入。
 */
export function rebuildKbConsole(kbId: string): Promise<RebuildKbReceipt> {
  return consoleHttp.post<RebuildKbReceipt>(`/console/knowledge-bases/${kbId}/rebuild`)
}

// ── 读模型（第 17 步 #227）：库摘要 / 详情一页 ────────────────

/**
 * 两个查询键。**前缀刻意相同**（`['knowledge-bases', ...]`）：写操作之后一次
 * `invalidateQueries({ queryKey: ['knowledge-bases'] })` 就能把列表、详情与老树接口
 * 一起失效——少一个键没失效，症状就是「改完这一屏那一屏还是旧的」。
 */
export const KB_LIST_QUERY_KEY = ['knowledge-bases', 'list'] as const
export const KB_DOCUMENTS_QUERY_KEY = ['knowledge-bases', 'documents'] as const
export const DOC_VERSIONS_QUERY_KEY = ['knowledge-bases', 'doc-versions'] as const
/** 所有知识库读模型共同的前缀（失效用）。 */
export const KB_QUERY_PREFIX = ['knowledge-bases'] as const

export const KB_LIST_PATH = '/console/knowledge-bases'
export const CONSOLE_EVENTS_PATH = '/console/events'

/** 库列表（卡片网格）：只有摘要，不读文档行。 */
export function fetchKbList(): Promise<KbListPayload> {
  return consoleHttp.get<KbListPayload>(KB_LIST_PATH)
}

function _documentsQueryString(query: KbDocumentsQuery): string {
  const params = new URLSearchParams()
  if (query.page !== undefined) params.set('page', String(query.page))
  if (query.pageSize !== undefined) params.set('page_size', String(query.pageSize))
  if (query.status !== undefined) params.set('status', String(query.status))
  const keyword = query.keyword?.trim()
  if (keyword) params.set('keyword', keyword)
  const encoded = params.toString()
  return encoded === '' ? '' : `?${encoded}`
}

/**
 * 详情页**打开即取**的那一份：库摘要 + 一页文档。
 *
 * 「进详情要不要按 F5」的正面回答就是这个函数存在本身：它以前没有自己的请求，只能读
 * 列表页那份树，而树只在「有在途工作时」每 3 秒刷一次、一旦全终态就**永久停止**。
 *
 * 响应里没有构建摘要：库级构建层已退场，每篇文档的状态四态就是它的进度。
 */
export function fetchKbDocuments(
  kbId: string,
  query: KbDocumentsQuery = {},
): Promise<KbDocumentsPayload> {
  return consoleHttp.get<KbDocumentsPayload>(
    `${KB_LIST_PATH}/${kbId}/documents${_documentsQueryString(query)}`,
  )
}

/** 读树：租户来自会话，后端不做白名单收窄（控制面要看整个租户）。 */
export function fetchConsoleTree(): Promise<ConsoleTreeData> {
  return consoleHttp.get<ConsoleTreeData>(CONSOLE_KB_TREE_PATH)
}

/**
 * 建知识库（面板身份，含套餐静态配额）。
 *
 * 与数据面同一条规则：路径是 `POST /console/knowledge-bases`，请求体是 `CreateKBRequest`
 * （`extra=forbid`，多传一个字段就是 20002）。
 */
export function createKbConsole(
  payload: CreateKnowledgeBaseRequest,
): Promise<CreatedKnowledgeBase> {
  return consoleHttp.post<CreatedKnowledgeBase>('/console/knowledge-bases', payload)
}

/** 上传入口的两种形态：文件（multipart）与正文（JSON）。`kb_id` 恒在路径里。 */
export type UploadConsolePayload =
  | { kb_id: string; title: string; content: string }
  | { kb_id: string; title: string; file: File }

/**
 * 上传一份文档并异步索引（单端点按内容类型分流）。
 *
 * 为什么两个入口合成一个函数而不是各写一个：控制面路由本来就是**同一个 URL**，
 * 只是按 `content-type` 分流；前端也应当只有一个「上传」动作。文件形态刻意不手写
 * `Content-Type`：一旦写成 `multipart/form-data` 而没有 boundary，FastAPI 会解不出
 * `file` 字段并回 20002，这个坑只在真机上传时才会出现。
 */
export function uploadConsole(payload: UploadConsolePayload): Promise<DocumentUploadReceipt> {
  const url = `/console/knowledge-bases/${payload.kb_id}/documents`
  if ('file' in payload) {
    const form = new FormData()
    form.append('title', payload.title)
    form.append('file', payload.file)
    return consoleHttp.post<DocumentUploadReceipt>(url, form)
  }
  return consoleHttp.post<DocumentUploadReceipt>(url, {
    title: payload.title,
    content: payload.content,
  })
}

/**
 * 删除单文档：后端会清切片、删原文件、删记录，三步都不回滚。
 * 页面必须先二次确认再调它；服务层不做「可撤销」的承诺。
 */
export function deleteDocumentConsole(documentId: string): Promise<DocumentDeleteReceipt> {
  return consoleHttp.delete<DocumentDeleteReceipt>(`/console/documents/${documentId}`)
}

/**
 * 读一份文档的原文（只读）。
 *
 * 走**读门**：不带 `x-requested-with`——那个头是写操作的防跨站要求，加在读接口上
 * 只会让「看一眼原文」多一步没意义的配合。
 *
 * 后端保证返回的是「被切块的那份文本」（JSON 模式读库里 content，文件模式现场解析
 * 落盘文件，与 Worker 同一个函数），所以看到的原文与检索命中的切片同源。
 */
export function fetchDocumentContentConsole(documentId: string): Promise<DocumentContent> {
  return consoleHttp.get<DocumentContent>(`/console/documents/${documentId}/content`)
}

/**
 * 删除空知识库。
 *
 * **只对空库有效**：库内还有文档时后端回 `20015`（提示先删文档），而不是级联删除。
 * 级联会跨越「清向量 / 清关键词 / 删文件 / 删记录」四件事，中途失败就留下一半一半的
 * 状态——所以这条拒绝是有意的，页面要把 20015 的原文展示出来，不要翻译成「删除失败」。
 */
export function deleteKbConsole(kbId: string): Promise<KnowledgeBaseDeleteReceipt> {
  return consoleHttp.delete<KnowledgeBaseDeleteReceipt>(`/console/knowledge-bases/${kbId}`)
}

export interface ReindexDocumentOptions {
  /** 重新解析原始文件（忽略库内保存的正文）；默认沿用库内正文。 */
  reparse?: boolean
  /**
   * 对**成功**文档重建必须显式 `force=true`，否则后端回 20027：
   * 成功文档已有可用索引，静默覆盖等于替用户丢掉一份还能用的结果。
   * 失败 / 未成功的文档不需要 force；列表页的「重试」就属于这一种。
   */
  force?: boolean
}

/**
 * 重建单文档索引。
 *
 * 回执 `status` 恒为 3：这里只负责排队 + 投递，purge 与写入在 Worker 的事务里完成。
 * 所以调用方成功后不能把行改成「成功」，要等轮询看到终态。
 */
export function reindexDocumentConsole(
  documentId: string,
  options: ReindexDocumentOptions = {},
): Promise<DocumentReindexReceipt> {
  return consoleHttp.post<DocumentReindexReceipt>(
    `/console/documents/${documentId}/reindex`,
    undefined,
    { params: { reparse: options.reparse ?? false, force: options.force ?? false } },
  )
}

/**
 * 列一篇文档的**保留稿次**（控制面只读，按稿号倒序）。
 *
 * `includeContent` 默认 false：正文可能是整篇文档，而列表只需要稿号 / 状态 / 校验和 /
 * 字符数 / 时间。要正文再显式要求——不要求时后端一格都不会返回。
 */
export function fetchDocumentVersionsConsole(
  documentId: string,
  options: { includeContent?: boolean } = {},
): Promise<DocumentVersionList> {
  return consoleHttp.get<DocumentVersionList>(`/console/documents/${documentId}/versions`, {
    params: { include_content: options.includeContent ?? false },
  })
}

/** 控制面更新文档（新建版本）的两种形态：上传新文件或在线编辑正文。 */
export type CreateDocumentVersionPayload =
  | { document_id: string; content: string }
  | { document_id: string; file: File }

/**
 * 提交文档新版本（`POST /console/documents/{id}/versions`）。
 *
 * 后端以零中断方式落盘新版本并入队索引：构建期间旧在线版本持续服务检索，成功后原子切换。
 */
export function createDocumentVersionConsole(
  payload: CreateDocumentVersionPayload,
): Promise<DocumentVersionCreateReceipt> {
  const url = `/console/documents/${payload.document_id}/versions`
  if ('file' in payload) {
    const form = new FormData()
    form.append('file', payload.file)
    return consoleHttp.post<DocumentVersionCreateReceipt>(url, form)
  }
  return consoleHttp.post<DocumentVersionCreateReceipt>(url, { content: payload.content })
}

/**
 * 回滚到某一版本。**会影响所有调用方**：构建完成后会自动无感切换生效。
 *
 * 回执 `status` 恒为 4（排队中）：构建期间当前在线版本保持可检索，终态由详情轮询反映。
 *
 * 三种拒绝与数据面同码：20025 处理中 / 20030 该版本不存在 / 20032 已是当前在线版本。
 */
export function rollbackDocumentVersionConsole(
  documentId: string,
  version: number,
): Promise<DocumentRollbackReceipt> {
  return consoleHttp.post<DocumentRollbackReceipt>(
    `/console/documents/${documentId}/versions/${version}/rollback`,
  )
}

/**
 * 取消失败的待生效版本草稿（`DELETE /console/documents/{id}/pending-version`）。
 * 仅在文档已有健康在线索引版本且待生效版本构建失败时允许，取消后文档恢复成功态。
 */
export function discardPendingVersionConsole(
  documentId: string,
): Promise<DocumentPendingVersionDiscardReceipt> {
  return consoleHttp.delete<DocumentPendingVersionDiscardReceipt>(
    `/console/documents/${documentId}/pending-version`,
  )
}

/**
 * 线上树 → 既有 `KnowledgeBaseNode[]`。
 * 抽成纯函数而不是留在 `fetchTree` 里：映射是本次切换唯一真正变了的行为，
 * 纯函数让空库、多个库、字段缺省三种形状都能在 vitest 里直接钉住，不用起后端。
 *
 * 两个数组在这里兜底（`?? []`）：页面直接读 `documents.length`、遍历
 * `allowed_formats`，缺一个就是白屏；后端契约里它们恒在，但这里是渲染前
 * 最后一个还能「给安全默认」的位置。
 */
export function toKnowledgeBaseNodes(data: ConsoleTreeData): KnowledgeBaseNode[] {
  return data.knowledge_bases.map((node) => ({
    kb_id: node.kb_id,
    name: node.name,
    description: node.description ?? null,
    split_strategy: node.split_strategy,
    allowed_formats: node.allowed_formats ?? [],
    chunk_size: node.chunk_size,
    chunk_overlap: node.chunk_overlap ?? KB_CHUNK_OVERLAP_DEFAULT,
    // 第 16 步 #207：老缓存里没有这一项时给安全默认。
    section_part_max_chars: node.section_part_max_chars ?? KB_SECTION_PART_DEFAULT,
    token_usage: node.token_usage ?? null,
    // 老缓存里没有这个字段时按 0（= 都是最新的）：这里猜一个非零会让每张卡片都挂一条
    // 「N 篇待更新」，而那种噪音会让人学会永久忽略它。
    stale_documents: node.stale_documents ?? 0,
    documents: (node.documents ?? []).map(toDocumentListItem),
  }))
}

/** 文档项逐字段搬过来并补齐 `error_message`：`StatusBadge` 拿 null 才不显示失败原因。 */
function toDocumentListItem(document: ConsoleTreeDocument): DocumentListItem {
  return {
    document_id: document.document_id,
    title: document.title,
    status: document.status,
    chunk_count: document.chunk_count,
    error_message: document.error_message ?? null,
    source_type: document.source_type,
    created_at: document.created_at,
    token_count: document.token_count ?? 0,
  }
}
