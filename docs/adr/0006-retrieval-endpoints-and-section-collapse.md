# 0006. 检索四端点、混合融合与叶子节折叠契约

- 状态：已采纳
- 整合自：原 ADR-0010、ADR-0013、ADR-0032

## 背景

单一的 `/retrieve` 接口难以同时兼顾「极速低成本原句直查」与「高召回复杂多问句拆解」；如果把所有开关塞进请求体，又会导致参数爆炸、权限失控与计量口径混乱。同时，按零散小切片返回经常丢失段落上下文。

## 现行决策

1. **加工方式由四条端点显式表达**
   - `POST /api/v1/rag/retrieve`：原句直查（向量 + BM25 + RRF + 可选重排），零 LLM 调用。
   - `POST /api/v1/rag/rewrite`：LLM 查询改写后执行双路检索与融合。
   - `POST /api/v1/rag/decompose`：极简分解器判定 `direct` 快路径或 `decompose` 多子查询并行检索，返回双视图 `DecomposeData`（按子查询分组的 `sub_results` + 轮转保底去重后的全局 `retrieved_chunks`）。
   - `POST /api/v1/rag/research`：基于 LangGraph 的受控多跳补证与引用块生成（见 [ADR-0001](0001-service-boundary-and-controlled-research.md)）。
   - 后端不再维护「检索档位（tier/profile）」概念，授权与计量完全按实际调用的端点与能力分离。
2. **混合召回与 RRF 融合**
   - 向量召回（pgvector）与关键词召回（Elasticsearch）并行执行，使用 RRF（Reciprocal Rank Fusion）合并候选集，再按密钥策略决定是否走 Cross-Encoder 重排。
   - 检索响应统一遵循三种结局：**命中返回**、**空命中**、**可观测降级**（如改写/重排超时自动降级并在 `metadata.retrieval.degraded_reason` 披露）。
   - 同义词扩展经实测在 ES `minimum_should_match` 门槛下同时拉低 Precision 与 Recall，默认关闭（`SYNONYM_EXPANSION_ENABLED=False`）。
3. **一条检索结果代表一个语义节（Section Collapse）**
   - 命中同一最深语义叶子节的多个相邻切片自动归组折叠为单条结果（按 `(section_id, section_part)` 标识），并在需要时前置父级 `h2` 引言；无标题文档采用 `±1` 滑动窗口补全上下文。
   - 折叠开关归属 `KeyPolicy`，由密钥策略统一控制。

## 取舍与约束

- **可见性过滤**：检索范围仅限请求指定的 `kb_ids`（受 Key 白名单约束），只返回各文档当前生效稿（`current_version`）且匹配当前索引版本（`index_version`）的切片。
- **元数据边界**：响应 `metadata` 携带 `trace_id` 及改写/重排模型与降级信息，不直接塞入完整六段内部耗时明细（耗时明细走观测轨迹查询）。
