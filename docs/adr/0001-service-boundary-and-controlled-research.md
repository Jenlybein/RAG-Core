# 0001. 中台边界与受控 Research 编排

- 状态：已采纳
- 整合自：原 ADR-0001、ADR-0026、ADR-0039

## 背景

RAG 中台同时服务多个业务应用（客服、研发助手、内部知识库等）。不同业务对回答口吻、合规措辞、Prompt 模板与模型选型差异极大。如果中台直接充当聊天机器人输出最终答案，就会与业务层强耦合；但对于需要跨多篇文档拼装事实的复杂问题，仅做单轮检索又难以直接交付可用证据。

## 现行决策

1. **检索出口永不生成答案**
   - `/api/v1/rag/retrieve`、`/api/v1/rag/rewrite`、`/api/v1/rag/decompose` 及其对应 MCP 工具只返回结构化切片与元数据，不替调用方拼装面向终端用户的最终回答。
2. **唯一生成出口：受控 Research（`/api/v1/rag/research` / `rag_research`）**
   - 允许生成**受控引用块（Citation Blocks）**，每条断言必须绑定证据编号 `[E#]` 并标记 `supported` / `insufficient`；若缺失关键证据，必须在 `coverage.gaps` 中显式声明，严禁编造。
   - 顶层 `answer` 仅作为引用块的渲染字符串；引用校验未通过时回退为 `null`，不返回无依据文本。
3. **编排引擎采用 LangGraph 有界 `StateGraph`**
   - 受控 Research 的「规划 → 并行检索 → 缺口门禁 → 补证循环 → 证据综合 → 引用校验」状态机基于 `langgraph.graph.StateGraph` 实现。
   - 严格有界：单次研究受最大迭代轮次与调用预算限制，不开放无界 ReAct Agent 循环。
   - 明确**不建轻量知识图谱**，多跳补证通过子问题规划与多轮检索完成。

## 取舍与约束

- **不做的事**：不提供 `/chat` 聊天接口、不维护多轮对话历史、不在中台维护业务 Prompt 模板。
- **兼容性边界**：LangGraph 仅限于 `app/services/research/` 内部编排，不向外部暴露 LangGraph 原生数据结构。
