/** 数据面文档接口的请求 / 回执类型。字段照 `step8/00-facts.md` §4，不自己发明。 */

/** 上传回执。异步化后上传只登记 + 投递，`status` 恒为 4（排队中）。 */
export interface DocumentUploadReceipt {
  document_id: string
  kb_id: string
  /** 1 成功 / 2 失败 / 3 索引中 / 4 排队中（`app/utils/status.py` 的 DocumentStatus）。 */
  status: number
  chunk_count: number
  error_message: string | null
  source_type: string
}

/*
 * 上传请求体的两种形态（JSON / multipart）随 `documentService.ts` 一起搬到了
 * `services/consoleKb.ts` 的 `UploadConsolePayload`：控制面把 `kb_id` 放进路径，
 * 请求体只收 `title` / `content` / `file`，与数据面那套入参不同，所以这里不再声明它们。
 */

/**
 * 文档列表行（`GET /documents?kb_id=`）。
 *
 * 列表页把它挂在知识库父节点下当子行；字段照 `step8/00-facts.md` §4，
 * 不在这里加 `tenant_id` 之类的后端内部字段——列表页用不到，加了只会诱使页面越权。
 */
export interface DocumentListItem {
  document_id: string
  title: string
  /** 1 成功 / 2 失败 / 3 索引中 / 4 排队中；映射只走 `StatusBadge`。 */
  status: number
  chunk_count: number
  error_message: string | null
  source_type: string
  created_at: string
  /**
   * 这一篇的正文 token 数（第 17 步 #220）。
   *
   * 与「切块窗口」那个 token 数是同一把尺子（Qwen 词表），所以它可以和库容量上限直接
   * 相加比较——这一点是用户故事 #12 的全部意义：用户能自己算出「再传一篇会不会超」。
   * 老行（迁移回填前）是 0。
   */
  token_count?: number
}

/**
 * 重建回执。`status` 恒为 3：路由只做「排队 + 投递」，purge 与写入仍归 Worker，
 * 因此重建成功后也要等轮询看到终态，不能就地改成成功。
 */
export interface DocumentReindexReceipt {
  document_id: string
  status: number
  chunk_count: number
  reparse: boolean
}

/** 删除回执。`deleted=true` 是后端确认，不是前端乐观更新。 */
export interface DocumentDeleteReceipt {
  document_id: string
  deleted: boolean
}

/**
 * 一份文档的原文（`GET /console/documents/{id}/content`，控制面只读）。
 *
 * `truncated` 与 `length` 是一对：前者只说「给全了没有」，后者是**原文真实长度**。
 * 页面必须把截断说出来——只显示截断后的文本会让人以为文档就这么长。
 */
export interface DocumentContent {
  document_id: string
  title: string
  source_type: string
  source_filename: string | null
  /** 1 成功 / 2 失败 / 3 索引中 / 4 排队中；原文能看与索引成功是两件事。 */
  status: number
  content: string
  truncated: boolean
  length: number
}

/**
 * 版本列表里的一行（`GET /console/documents/{id}/versions`，控制面只读）。
 *
 * `char_count` 是这一稿正文的**字符数**：正文默认不返回，所以「哪一稿是那一大篇」只能
 * 靠它回答。它与切块窗口那个口径（按模型分词的 token 长度）不是一回事——同一段中文，
 * 字符数与分词长度相差近一倍。
 */
export interface DocumentVersionItem {
  version: number
  /** `current` / `archived`：指针（`current_version`）指向的那一稿是 current。 */
  status: string
  checksum: string
  char_count: number
  created_at: string
  /** 只有显式要正文时才有值；列表默认 `null`。 */
  content: string | null
}

/** 一篇文档的全部保留版本（按版本号倒序）+ 当前在线版本与待生效版本指针。 */
export interface DocumentVersionList {
  document_id: string
  current_version: number
  pending_version?: number | null
  items: DocumentVersionItem[]
}

/** 创建新文档版本的受理回执（零中断构建中，旧在线版本持续服务检索）。 */
export interface DocumentVersionCreateReceipt {
  document_id: string
  version: number
  previous_version: number
  checksum: string
  status: number
}

/**
 * 回滚回执。`status` 恒为 3（已受理、后台重建）：切指针不等于回滚完成——库里的切片
 * 还是上一稿的，终态要轮询知识库树才能看到。
 */
export interface DocumentRollbackReceipt {
  document_id: string
  version: number
  previous_version: number
  status: number
}

/** 取消失败的待生效版本草稿回执：文档恢复为当前在线版本的成功态。 */
export interface DocumentPendingVersionDiscardReceipt {
  document_id: string
  discarded_version: number
  current_version: number
  status: number
}
