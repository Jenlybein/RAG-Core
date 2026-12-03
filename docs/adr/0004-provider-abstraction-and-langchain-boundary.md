# 0004. Provider 六类抽象与 LangChain 使用边界

- 状态：已采纳
- 整合自：原 ADR-0002、ADR-0011

## 背景

RAG 系统中外部依赖众多（向量库、全文检索、Embedding、Rerank、LLM、文档解析器）。如果直接把某个厂商 SDK 或 LangChain 链条写死在业务服务里，换模型、做降级或写单测都会牵一发动全身。

## 现行决策

1. **Provider 按「是否持有独立外部依赖」划分为六类**
   - `embedding/`：向量化模型（如 DashScope / OpenAI 兼容端点）
   - `llm/`：大语言模型（用于查询改写、查询分解、受控 Research）
   - `rerank/`：跨编码器重排端点
   - `vectorstores/`：向量存储（当前实现为 PostgreSQL + pgvector）
   - `keyword_search/`：关键词检索（当前实现为 Elasticsearch）
   - `parsers/`：多格式文档解析与 OCR（PDF / DOCX / HTML / TXT / Markdown）
2. **LangChain 严格限于 LLM 与 Embedding 适配层**
   - 允许使用 LangChain 的 ChatModel / Embeddings 适配器屏蔽不同模型厂商的 HTTP 协议差异。
   - **禁止 LangChain 进入核心检索链路**（召回、RRF 融合、重排、叶子节折叠、预算控制与追踪打点均由纯 Python 显式编排）。

## 取舍与约束

- **可观测性与可控性优先**：纯 Python 检索内核让每段耗时、降级原因、Token 消耗与并发取消都可以精确控制和测试，避免框架黑盒行为干扰排障。
- **工厂装配异步安全**：Provider 实例创建与连接复用需遵守端到端异步约束（见 [ADR-0007](0007-end-to-end-async-and-worker-runtime.md)）。
