# RAG-Core 领域术语表（GLOSSARY）

本术语表定义 RAG-Core 的统一领域词汇（Ubiquitous Language），用于对齐代码命名、API 契约与文档表述。每个词条只描述**现行生效**的口径。

---

## 边界

**检索（retrieve）**
中台对外的一组核心能力，四条数据面端点共用同一套检索内核：`/rag/retrieve`（原句直查，零 LLM 调用）、`/rag/rewrite`（改写后双路召回）、`/rag/decompose`（拆解为多子查询并行检索，交付双视图 `DecomposeData`）、`/rag/research`（受控多跳补证，生成引用块）。输入统一为 `kb_ids` + `query`，常规端点只返回切片，不替业务侧生成面向终端用户的回答（[ADR-0006](docs/adr/0006-retrieval-endpoints-and-section-collapse.md)）。
_Avoid_：「问答」「对话」「chat」。

**问题分解双视图（DecomposeData）**
`/rag/decompose`（及 MCP `rag_decompose`）的结构化响应契约：同时包含 `action`（`direct` 单问题直查快路径或 `decompose` 多子查询并行路径）、按子查询分组的 `sub_results`（上限由 `KeyPolicy.decompose_per_sub_top_k` 控制），以及按 `(section_id, section_part)` 轮转保底去重后的全局 `retrieved_chunks`（保留 `matched_queries`）。

**授权位（capability bit）**
套餐与密钥策略中控制单项能力开关的布尔位，共五位：检索、改写、分解、研究、重排。

**计量账（meter）**
独立记录与限流的消耗账本，共四本：**检索账**（内核调用次数）、**重排账**（重排实际发生次数）、**大模型账**（LLM 实际调用次数）、**切块账**（索引入库消耗的 Token，仅租户级）。被拒绝的请求绝不记账（[ADR-0009](docs/adr/0009-plans-capacity-and-usage-ledgers.md)）。

**生成答案**
业务租户的职责：基于中台返回的切片组织面向终端用户的回答。中台不做此事；唯一例外是 `/rag/research` 生成的**引用块**（带 `[E#]` 证据编号与 `supported`/`insufficient` 标记），校验未通过时 `answer` 回退为 `null`（[ADR-0001](docs/adr/0001-service-boundary-and-controlled-research.md)）。

---

## 身份与权限

**租户（Tenant）**
中台的隔离边界与计费主体，所有业务表按 `tenant_id` 行级隔离。

**账号（Account）与管理员（Admin）**
登录 Web 控制台的主体。普通租户账号仅可操作本租户工作台；`admin` 角色可访问平台管理台（租户、套餐、模型、全站观测、评测中心、审计）。

**套餐（Plan）**
授予租户的配额与能力上限档位（`free` / `plus` / `pro` / `max`），持久化存库并支持管理员热更新与 `dry_run` 影响预览（[ADR-0009](docs/adr/0009-plans-capacity-and-usage-ledgers.md)）。

**API Key 与 Key 哈希**
数据面（HTTP 与 MCP）的唯一应用身份凭证，格式为 `rc_live_<key_id>.<secret>`。服务端仅存 `scrypt` 哈希与脱敏后缀，明文仅在签发或重新生成时展示一次（[ADR-0003](docs/adr/0003-auth-policy-and-key-lifecycle.md)）。
_Avoid_：`app_id`、明文回显。

**重新生成（regenerate）与过渡密钥**
对同一把 API Key 更换凭证，保留原 ID、策略与用量归属；旧凭证默认保留 **24 小时只读过渡窗**（可随时手动吊销），保障线上无缝轮换。

**密钥配置（KeyPolicy）**
归属租户、可被 API Key 引用的策略对象，包含数据范围（`allowed_kb_ids`）、能力授权位、检索参数（`top_k`、折叠开关、重排开关、`decompose_per_sub_top_k`）与 Key 级日配额。保存时执行**自洽校验**（不允许突破租户套餐上限或启用未授权能力）。

**配额两级**
调用次数配额分**租户级**（套餐上限）与 **Key 级**（`KeyPolicy` 子配额）两级校验；切块 Token 账仅租户级。

---

## 知识与文档

**知识库（KnowledgeBase）**
文档的逻辑容器，持有切块配置（`split_strategy`、`chunk_size`、`chunk_overlap`、`section_part_max_chars`）。容量受套餐静态上限（`max_kb`、`max_documents_per_kb`、`max_tokens_per_kb`）约束。

**文档（Document）与四态**
知识库内的源文件及生命周期载体，状态收敛为四态：`queued`（排队中）、`indexing`（处理中）、`success`（已完成）、`failed`（失败），配合租约时间（`index_claimed_at`）防止卡死与并发重复消费。

**文档版本（`doc_version`）与版本记录（`document_versions`）**
记录单篇文档正文修订历史的稿次轴（`v1, v2...`）。`documents.current_version` 指向线上当前生效稿，`documents.pending_version` 指向后台正在构建的待切稿；构建成功后单事务原子切换，期间线上旧稿保持可检（[ADR-0008](docs/adr/0008-document-and-index-versioning.md)）。

**索引版本（`index_version`）**
按单文档粒度单调递增的索引构建版本号（代码列 `chunks.generation` / `documents.current_index_generation`），与 `doc_version` 严格正交。回滚文档只切回旧稿号，索引版本照常递增、永不回退。
_Avoid_：「索引代」「库级版本」。

**设置指纹（`settings_hash`）**
切块前对知识库切块配置拍下的哈希快照。全库重建时据此筛选配置落后的文档按篇投递，防止配置并发修改引发 TOCTOU 漂移。

**高保真 Markdown 管线**
所有支持格式（`.md` / `.pdf` / `.docx` / `.html` / `.txt`）在解析层统一规整为规范化 Markdown，全格式开放 `structure` 结构化切块（含 PDF `<!-- rag:page=N -->` 页锚、跨页续表/断句修复、HTML/DOCX `colspan`/`rowspan` 表格展开与 GB18030/GBK 编码回退，见 [ADR-0005](docs/adr/0005-document-parsing-and-chunking-admission.md)）。

**切片（Chunk）、章节路径（`heading_path`）与块类型（`chunk_type`）**
切块产出的最小检索单元，携带 `section_id`、`heading_path`、`page_start`/`page_end` 与 `chunk_type`（正文 / 表格 / `table_row` 行级辅助切片）。

**检索文本（`retrieval_text`）与切片原文（`chunk content`）**
`retrieval_text` 是喂给 Embedding 与 ES 的带上下文拼接串（形如 `文档：X 章节：Y 正文：Z`）；`chunk content` 是展示给调用方的原始切片正文，两者分离避免标题重复污染阅读。

**重解析（reparse）、重建（reindex）与清扫器（index sweeper）**
- **重解析**：从源文件重新解析 Markdown 再切块建索引（`?reparse=true`）。
- **重建**：基于当前稿已解析正文按最新切块配置重切建索引；全库重建为按篇投递（单次上限 300 篇）。
- **清扫器**：基于 Hatchet 原生定时任务（`index-sweeper`）与 Redis 节流锁驱动的后台周期任务，自动清理过期历史索引版本切片、恢复卡死租约、汇总用量并按保留窗口清理历史稿（`app/tasks/index_sweeper.py`、`app/services/generation_sweep.py`、`app/services/retention.py`）。

**实时事件同步（SSE）**
Worker 在文档索引状态变化时向 Redis Pub/Sub 发布事件，API 侧通过 `GET /console/events` 纯 ASGI SSE 实时推送至控制台。

---

## 检索管道

**查询优化与改写（rewrite）**
在 `/rag/rewrite` 中通过意图门禁拦截纯噪声输入（返回 `20033`），再生成规范化改写句，与原句共同构成**召回用句（recall queries）**进入双路检索。

**混合检索（Hybrid Retrieval）与 RRF 融合**
并行执行 pgvector 向量召回与 Elasticsearch BM25 关键词召回，使用 RRF（`score = Σ 1/(k + rank)`，默认 `k=60`）合并为**融合池（fusion pool）**，消除两路分数量纲差异。

**重排（Rerank）**
使用独立 Cross-Encoder 重排端点对融合候选精排；重排失败或额度耗尽时自动降级回 RRF 融合序。

**降级原因（degraded_reason）**
响应契约中允许发出的固定英文原因串，**只有四个**（由 `tests/test_degraded_reason_vocabulary.py` 强制守卫与源码一致）：
- `vector search failed`：向量检索通道失败，降级为纯关键词
- `keyword search failed`：关键词检索通道失败，降级为纯向量
- `rerank failed`：重排服务异常或超时，降级回 RRF 融合序
- `rerank quota exhausted`：重排日额度用尽，跳过重排
_Avoid_：随意新增未登记的自由文本降级串；历史退役的 `query rewrite failed` 不再由现行代码发出。

**诚实空（honest empty）与空结果原因（`empty_reason`）**
知识库内无匹配切片时如实返回空列表与原因，绝不强行凑低分无关结果。

**叶子节折叠（Section Collapse）与交付单元**
命中同一最深语义叶子节的多个相邻切片归组折叠为单条结果（按 `(section_id, section_part)` 标识），必要时前置父级 `h2` 引言；无标题文档采用 `±1` 滑动窗口恢复上下文（[ADR-0006](docs/adr/0006-retrieval-endpoints-and-section-collapse.md)）。

---

## 架构分层

**数据面与控制面**
- **数据面**：`/api/v1/rag/*` 与 `/mcp/`，由 API Key 鉴权，面向业务系统与 AI Agent。
- **控制面**：`/console/*`，由会话 Cookie + RBAC 鉴权，面向 Web 控制台。

**端到端异步与单 Hatchet Worker 运行时**
API 与唯一 `rag-worker` 进程全链路使用异步会话与原生 `asyncio`（不用 `BaseHTTPMiddleware`）；后台任务由 Hatchet 调度，按 `tenant_id` 执行 `GROUP_ROUND_ROBIN` 公平轮询，以 `HIGH`/`LOW` 优先级区分日常上传与批量重建，并以原生定时任务驱动清扫器（[ADR-0007](docs/adr/0007-end-to-end-async-and-worker-runtime.md)）。

**Provider（六类）**
`app/providers/` 按外部依赖划分的六类抽象：Embedding、VectorStore、KeywordSearch、LLM、Rerank、DocumentParser（[ADR-0004](docs/adr/0004-provider-abstraction-and-langchain-boundary.md)）。

---

## 模型与配置

**模型配置（ModelConfig）与模型角色（model role）**
控制台管理的模型端点配置，按角色区分（LLM / Embedding / Rerank），`available` 标记端点连通与启用状态。

**运行时配置覆盖层（`runtime_settings`）与配置三档**
系统配置按生效方式分为三档：`locked`（只读/启动锁定）、`restart`（需重启生效）、`hot`（数据库覆盖热更新）。套餐与配置修改前均支持**影响预览（impact preview / `dry_run`）**。

---

## 受控 Research

**受控 Research**
`/api/v1/rag/research`（MCP `rag_research`）提供的有界多跳补证能力，基于 LangGraph `StateGraph` 实现：规划 → 并行检索 → 缺口门禁 → 补证循环 → 证据综合 → 引用校验（[ADR-0001](docs/adr/0001-service-boundary-and-controlled-research.md)）。

**引用块（citation block）与覆盖判定（`coverage`）**
Research 输出的结构化断言单元，每条绑定证据编号 `[E#]` 与 `supported`/`insufficient` 状态；`coverage.gaps` 如实列出未能补齐的证据缺口，`stop_reason` 记录终止原因（证据已覆盖 / 达到最大轮次 / 预算耗尽）。

---

## 观测与评测

**归属索引（`retrieval_traces`）与观测旁路**
PostgreSQL 中的检索轨迹索引表，只记录 `trace_id`、归属、端点、命中文档版本、六段耗时与降级原因，**不落盘问句与切片原文**；所有外部追踪（JSONL / Langfuse）均旁路 Fail-Open（[ADR-0010](docs/adr/0010-observability-data-boundary.md)）。

**span 阶段**
检索链路的六段标准计时名称（用于瀑布图与观测聚合）：查询优化、向量召回、关键词召回、融合、重排、组装。

**双轨评测：标准阶梯评测与 RAGAS 语义评测**
评测中心的两条互补评测轨道：**标准阶梯评测**（`eval_runs`，离线检索指标 + Span Overlap）衡量检索切块、融合、重排与多跳召回的确定性表现；**RAGAS 语义评测**（`/admin/evaluation/ragas`，四维 LLM 裁判）衡量上下文精确率、召回率、忠实度与回答相关性。
_Avoid_：「旁证」「旁路证据」（仅保留在既有 `/console/eval/side-evidence/*` 路径与 `run-side-evidence` 任务名中作历史兼容标识）。

**列表视角与单题对照视角**
评测题目明细中的两层视角：**列表视角**是抽屉顶部选定的阶段或接口，决定当前列表的筛选、排序与卡片头指标口径；**单题对照视角**是在某张已展开卡片内部临时切换的其他阶段或接口。切换列表视角时清空所有单题对照覆写并收起已展开卡片，两者不得静默混用。

**动态正文回读（Excerpt Read-Back）**
评测明细不持久化源文档或切片正文，仅在展开单题时按需从只读评测语料（含 `.pdf`/`.docx`/`.html` 原生解析缓存）或评测知识库 `chunks` 表即时截取预览（[ADR-0012](docs/adr/0012-eval-postgres-read-model-and-progressive-cases.md)）。

**评测隔离空间与可比性校验**
`app/eval/` 在专用评测租户下按「评测集 × 切块策略」隔离知识库与索引；对比两次 Run 的指标差值（Δ）前强制执行**可比性校验**（评测集版本、语料 SHA-256、判据口径一致，见 [ADR-0011](docs/adr/0011-eval-subsystem-and-span-overlap.md)）。

**渐进式阶段阶梯（Stage 0 ~ Stage 7）与 Suite R**
Evaluation Studio 的评测编排维度：`Stage 0 ~ Stage 7` 逐级叠加检索能力组件，`Suite R` 专项评测受控 Research 的引用回溯率与缺口诚实度。

**跨粒度区间判据（Span Overlap）与 Token 效率**
基于源文档字符区间重叠度衡量答案单元覆盖率（替代绑定 `chunk_id` 的旧判据），配合 `full_hit@k / (avg_delivered_tokens / 1000)` 衡量上下文体积代价，防止靠塞入过长正文虚增召回。

---

## 用量

**用量事件（`usage_events`）与直方图桶（latency bucket）**
每次成功调用落盘的计量明细与按时间窗聚合的延迟分布桶，支撑租户工作台与平台管理台的多窗口趋势看板。

**每日切块额度（`chunk_daily_tokens`）**
第四本账的租户级单日索引 Token 上限，按 UTC 零点（本地 08:00）重置，与单库静态容量上限（`max_tokens_per_kb`）相互独立。
