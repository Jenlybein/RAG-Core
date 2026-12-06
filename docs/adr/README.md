# 架构决策记录（ADR）

本目录记录 RAG-Core 现行生效的核心架构决策。所有条目均已按主题整合为**现行快照**（历史上被取代或否决的过程决策已清理，如需追溯演进史可查阅 Git 历史）。

| 编号 | 决策主题 | 状态 | 核心结论 |
|---|---|---|---|
| [ADR-0001](0001-service-boundary-and-controlled-research.md) | 中台边界与受控 Research 编排 | 已采纳 | 检索接口不生成答案；`/rag/research` 为唯一生成出口，基于 LangGraph 有界图输出引用块，不建轻量图谱 |
| [ADR-0002](0002-dual-entry-error-contract.md) | 双入口错误契约 | 已采纳 | HTTP 与 MCP 共享 `BusinessCode` 分段错误码，业务错误统一 HTTP 200 信封返回 |
| [ADR-0003](0003-auth-policy-and-key-lifecycle.md) | 身份、三层授权与 API Key 生命周期 | 已采纳 | Key 即身份且仅存 scrypt 哈希；套餐/KeyPolicy/请求三层授权；无文档 ACL；轮换 24h 过渡窗 |
| [ADR-0004](0004-provider-abstraction-and-langchain-boundary.md) | Provider 六类抽象与 LangChain 边界 | 已采纳 | 按外部依赖分六类 Provider；LangChain 仅用于 LLM/Embedding 适配，不进入检索链路 |
| [ADR-0005](0005-document-parsing-and-chunking-admission.md) | 高保真 Markdown 解析管线与切块准入 | 已采纳 | 全格式统一规整为高保真 Markdown 开放结构化切块；按 Qwen 官方词表计长且启动即校验 |
| [ADR-0006](0006-retrieval-endpoints-and-section-collapse.md) | 检索四端点、混合融合与叶子节折叠 | 已采纳 | 四条端点显式表达加工方式；pgvector + ES RRF 融合 + 重排；结果按最深叶子节折叠 |
| [ADR-0007](0007-end-to-end-async-and-worker-runtime.md) | 端到端异步架构与单 Hatchet Worker 运行时 | 已采纳 | 全链路异步会话 + 纯 ASGI 中间件；Hatchet 单 Worker 按租户公平轮询与原生 Cron 清扫；OCR 限 Linux 容器 |
| [ADR-0008](0008-document-and-index-versioning.md) | 文档版本与索引版本正交设计及收敛 | 已采纳 | `doc_version` × `index_version` 正交；`pending_version` 原子切换；按篇四态收敛重建 |
| [ADR-0009](0009-plans-capacity-and-usage-ledgers.md) | 套餐存库、容量上限与四本用量账 | 已采纳 | 套餐存库热更新 + `dry_run` 预览；检索/重排/大模型/切块四本独立账；先判后记账 |
| [ADR-0010](0010-observability-data-boundary.md) | 可观测性数据边界 | 已采纳 | 业务库归属索引不存问句与切片原文；观测全旁路 Fail-Open |
| [ADR-0011](0011-eval-subsystem-and-span-overlap.md) | 独立评测子系统与跨粒度区间重叠判据 | 已采纳 | 评测租户物理隔离 + 阶梯评测；以文本区间重叠（Span Overlap）与 Token 效率统一横向对比 |
| [ADR-0012](0012-eval-postgres-read-model-and-progressive-cases.md) | 评测逐题明细 PostgreSQL 持久化与三层渐进式读取 | 已采纳 | 双轨拆表直写 PG（停写控制台/CLI 默认 `results.json`）；L0/L1/L2 三层按需读取；正文片段动态回读不落库 |
