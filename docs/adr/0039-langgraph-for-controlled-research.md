# 0039. 受控 Research 采用 LangGraph 有界图编排

- 状态：已采纳（2026-12-02）
- 相关：ADR-0011（LangChain 边界）、ADR-0026（引用块）、ADR-0028（检索内核边界）、ADR-0029（受控 Research 有界状态机）、`GLOSSARY.md`「受控 Research」「停止原因」

## 决策

将受控 Research 的顶层状态机编排迁入 **`app/services/research/`** 包，使用 **LangGraph（`langgraph==1.2.20`）无状态内存 `StateGraph`** 显式编排 7 个语义节点（对应 ADR-0029 六大阶段及 `direct_search` 快路径）与条件边；**`/rag/retrieve`、`/rag/rewrite`、`/rag/decompose` 继续严格遵守 ADR-0011 保持零框架**。

```text
START → plan ─┬─ route=direct & 单要点 ──→ direct_search ──→ synthesize → END
              └─ parallel / multihop ────→ initial_search → judge ─┬─ 需补证 ──→ followup → recheck ─┐
                                                                    │              ▲                  │
                                                                    │              └── 仍需继续补证 ───┘
                                                                    └─ 齐备 / 达上限 / 无新证 ────────→ synthesize → END
```

## 为什么

1. **宏观拓扑可读性与模块化**：原单文件 `app/services/research.py` 已增长至 1,938 行，流程分支、状态演进与底层提示词/证据融合混杂。拆包为 `state.py` / `prompts.py` / `evidence.py` / `nodes.py` / `graph.py` 后，用 `StateGraph` 显式声明各语义节点与条件边，配合 `build_research_graph()` 与 `render_research_graph_mermaid()`，全局流转与分支条件一目了然。
2. **零额外性能损耗且严格行为等价**：`langgraph` 已随 `langchain==1.4.9` 存在于锁文件，本决策在 `pyproject.toml` 显式锁定 `langgraph==1.2.20`，并在内存态无 Checkpointer 下运行（节点切换毫秒级，不引入大文本序列化落盘 IO）。对外请求/响应契约、`run_research` / `judge_controlled_pool` / `finalize_controlled_pool` 签名、6 种 `StopReason`、`KeyPolicy` 6 项硬预算上限与错误码（`20033` / `50003`）保持 **100% 行为等价**。
3. **纯粹 State 与只读 Runtime 隔离**：`ResearchState`（`TypedDict`）只承载纯业务状态数据，不混入不可序列化的依赖；检索内核（`search`）、模型工厂（`llm_factory`）、单调时钟（`clock`）、`ResearchLimits` 与 `sub_search_degraded` 通过只读 `ResearchRuntime` 经 `RunnableConfig["configurable"]["runtime"]` 注入，保持全部既有测试的毫秒级离线可测性，并为后续按需演进 SSE 进度流或 Checkpoint 预留干净边界。

## 关键边界约束

| 约束 | 规则 |
|---|---|
| **框架作用域** | 仅允许 `app/services/research/` 包内 `import langgraph`；其余 `app/services/`（含检索内核、改写、分解）禁止引入 `langgraph`，由 `tests/test_langgraph_boundary.py` 自动化守卫。 |
| **停机控制权** | ADR-0029 预算闸与条件边是唯一停机权威（固定 6 种 `StopReason` 不变）；LangGraph 的 `recursion_limit` 仅作防御性安全网（`max(25, limits.max_followup_rounds * 4 + 12)`），永不向调用方暴露 `GraphRecursionError`。 |
| **单轨切换** | 删除原单文件手写状态机循环，不保留 `USE_LANGGRAPH` 双轨开关；`app/services/research/__init__.py` 重导出既有公开及兼容符号。 |
| **禁用大文本落盘** | 本期不启用 Checkpointer；未来若引入持久化 Checkpoint（如 Human-in-the-Loop），必须只落轻量 ID 与元数据，禁止把 22,000 字检索正文直接序列化进检查点。 |

## 考虑过的替代方案

- **保持纯 Python 拆包（不引 LangGraph）**：更轻量，但缺少标准声明式图拓扑、原生 `draw_mermaid()` 与后续 `astream_events` 节点级流式能力；鉴于 `langgraph` 已在依赖树中，采用纯节点模块 + `StateGraph` 顶层编排的综合收益更高。
- **把 `/rag/decompose` 与 `/rag/rewrite` 也迁进 LangGraph**：两者分别是单步与单分支无循环流程（各 ~240 行），套 `StateGraph` 纯属过度封装且扩大框架边界，明确否决。
- **本期同步上线持久化 Checkpointer 与 Human-in-the-Loop**：涉及新状态表、暂停/恢复 API 与前端交互，属于产品能力变更，与本次「100% 行为等价重构」解耦，留作后续独立迭代。

## 后果

- 扩展了 ADR-0011 的框架白名单：`app/services/research/` 成为受控 Research 专属的 LangGraph 编排隔离区；检索内核与其余三条检索端点保持零框架。
- 新增 `tests/test_langgraph_boundary.py` 与图拓扑/Mermaid/递归安全网单测；既有全部 10 份 Research 测试套件必须原样通过。
