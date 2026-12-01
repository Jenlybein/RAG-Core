# 0037. 项目内独立评测子系统与渐进式阶段阶梯

- 状态：已接受（2026-11-30 · 评测体系重构规划）
- 相关：`GLOSSARY.md`「渐进式阶段阶梯」「评测隔离空间」「可比性校验」「直观排序指标」「集合门禁指标」、[ADR-0032](0032-four-retrieval-endpoints.md)

## 背景

项目演进过程中沉淀了十余个独立评测脚本（`scripts/eval_*.py`），存在四个核心问题：

1. **指标口径分裂**：`eval_runner.py` 计算集合版 `CP/CR`（如 `CP=0.2220`），`eval_chunking.py` 计算 `hit@1/R@5/MRR`，`eval_t165` 等另算缺口指标，历史文档与教程中还混有未留存脚本的自述口径（如 `61% → 95%`），导致无法给出一条完整可复现的证据链。
2. **配置漂移**：`eval/baseline/` 记录的切块参数为 `structure / 800`，而 `eval/ACCEPTANCE.md` 与生产默认已演进为 `512/50`，导致历史基线与当前代码失去可比性。
3. **缺少渐进式全链路对照**：固定切块 vs 结构化切块、单向量 vs 混合检索、重排、small2big（父节折叠）、查询改写、子问题分解等各阶段数据分散在不同脚本与不同时代，缺少在同一把尺子下的因果对照组。
4. **管理员后台能力残缺**：`/console/eval/side-evidence` 仅能触发 LLM 语义旁证跑批，无法在后台管理评测集、一键触发渐进式阶梯或单阶段实验、查看历史 Run 并做可比性校验对比。

## 决策

### 1. 收口为项目内独立子系统 `app/eval/`

在项目内建立独立评测子系统包 `app/eval/`，统一收口数据集校验、隔离空间索引准备、渐进式阶段调度、指标计算、可比性校验与报告生成：

- **边界隔离**：`app/eval/` 仅通过检索内核/服务契约或 HTTP 入口调用检索能力，不反向侵入业务检索逻辑，也不在业务热路径上引入评测依赖。
- **双端同源**：管理员后台 API（`console_eval.py`）与本地 CLI（`scripts/eval_*.py` 保留薄入口壳子）共用 `app/eval/` 同一套执行引擎，杜绝两套实现漂移。

### 2. 渐进式阶段阶梯（Stage Ladder）作为标准对照协议

将全链路能力拆解为单变量递进的标准阶梯（Stage 0 ~ Stage 7）与独立套件（Suite R）：

- **Stage 0**：固定切块（`size 512/50`，与 Stage 1 严格等窗，单一变量为切块策略）+ 单向量（`vector`）
- **Stage 1**：结构化切块（`structure 512/50`）+ 单向量（`vector`）
- **Stage 2**：结构化切块 + 双路混合检索（`hybrid`，`vector + bm25 + RRF k=60`）
- **Stage 3**：Stage 2 + 重排（`rerank`）
- **Stage 4**：Stage 3 + 父节折叠（`collapse` / small2big）
- **Stage 5**：Stage 4 + 查询改写（`rewrite`）
- **Stage 6**：Stage 5 + 子问题分解（`decompose`）
- **Stage 7**：Stage 4 + 受控 Research 多跳补证（`research`，有界证据图谱状态机与引用块合成）
- **Suite R**：受控 Research 受控静态池覆盖判定与缺口检出独立回归套件（`gap_detection` / `false_gap` / 抗干扰 / 缺口闸）

每阶段同步输出：直观排序指标（`hit@1` / `hit@5` / `MRR` / `R@5`）、集合门禁指标（`CP` / `CR`）、性能与成本读数（`P50` / `P95` 延迟、降级率、模型调用次数与预估费用）以及交付上下文体积（平均字符数 / token 数）。

### 3. 评测隔离空间（Eval Isolation Scope）

为支持同一套题目在 `size` 与 `structure` 等不同切块策略下真实落库对比，在评测专用租户下按「评测集 ID × 切块策略」隔离独立知识库与 ES 索引（如 `rag_chunks_eval_<dataset>_<strategy>`）：

- 索引支持缓存复用与一键重建，互不覆盖，且与业务租户数据彻底隔离。

### 4. 数据库持久化 + 异步执行 + 预算熔断

- **持久化**：新增 `eval_datasets` 与 `eval_runs` 表存储评测集元信息、运行条件快照、状态进度与汇总指标（逐题明细继续归档为 JSON 文件），支撑管理员后台列表查询、任意两次 Run 的可比性校验与 Side-by-Side 对比、以及带复现命令的 Markdown 报告导出。
- **异步与预算**：继续由 Celery Worker 异步执行跑批；触发前预估模型调用次数与费用，超出阈值需管理员显式确认，防止全套阶梯误触引发高额账单。

## 被否掉的方案

| 方案 | 为何不选 |
| --- | --- |
| 保留 `scripts/eval_*.py` 散落脚本，仅用 `subprocess` 聚合 | 指标口径、环境快照与算分逻辑无法统一，后台难以获取结构化进度与可比性元数据 |
| 拆为独立外部仓库/微服务 | 评测需要进程内直调检索内核（排除 HTTP/序列化干扰）并复用切块器与仓储模型，独立仓库会造成双倍维护与版本漂移 |
| 不建数据库表，仅扫描磁盘 JSON | 难以支撑多评测集管理、低分反馈回流、并发跑批状态同步以及后台高并发分页/筛选对比 |

## 影响范围

- 新增 `app/eval/` 子系统包与对应 Alembic 迁移（`eval_datasets`、`eval_runs`）。
- 扩展 `app/api/routes/console_eval.py` 与前端管理员评测页面（`EvaluationPage.vue` 等）。
- 现有 `scripts/eval_*.py` 逐步瘦身为指向 `app/eval/` 的薄 CLI 入口。
- 校准 `eval/questions.json`（137 题）至 `512/50` 生产口径并固化为标准基准集 v1，跑出全套真实数据后再反向校准教程文档口径。

## 翻案条件

- 若未来需要将中台拆分为多语言/独立评测平台团队维护，可将 `app/eval/` 整体剥离为独立包，仅保留 HTTP 契约调用模式。

## 后续修订（#243 / #245 / #246，2026-12-01）：`full_hit@k`、Stage 6 双口径对照与 `write_trace=False`

1. **主阶梯新增 `full_hit@k`**：在 `hit@1 / hit@5 / MRR / R@5` 基础上增加全要点完整覆盖率 `full_hit@k`（单题所有标注 `AnswerUnit` 均被命中记 `1.0`，否则 `0.0`），避免多金标题的「半残召回」被 `hit@k` 掩盖。
2. **Stage 6 `@k=5` vs `@delivered` 双口径对照**：主阶梯表统一对 `retrieved_chunks[:k]`（`k=5`）公平算分；当 `spec.decompose=True` 时额外计算完整去重交付口径 `delivered_summary`（`R@delivered` / `full_hit@delivered` / `avg_delivered_chunks` / `avg_delivered_tokens`），落盘至 `results.json` 并在 `report.md` 渲染对照表，同时逐题归档 `decomposition` 快照。
3. **评测零污染**：Stage 6 跑批固定传入 `write_trace=False`、`decompose_max_sub_queries=4`、`decompose_per_sub_top_k=3`，不向业务 `usage_events` 与观测旁路写入脏数据；评测集 `golden-v1` 在保持既有 171 题与 21 篇冻结语料不变的前提下无作弊追加 30 道多要点复合题（`q172`–`q201`，总计 201 题）。

## 后续修订（#255，2026-12-01）：多内置评测集注册表与原生多格式解析入库评测

1. **只读多内置评测集注册表（`app/eval/registry.py`）**：将硬编码的单一内置集升级为只读注册表 `BUILTIN_DATASETS`，并行登记 `golden-v1`（回归基线，21 篇冻结语料与 201 题及 `corpus_hash` 逐字节不变）与 `hard-distractor-v1`（高干扰多格式压测集，`eval/corpus_hard`、`eval/questions_hard.json`、可选 Suite R 用例 `eval/suite_r_hard.json` 及独立中性企业知识库描述）。磁盘资产尚未就绪时静默不暴露，就绪后自动在管理台、异步任务（`execute_eval_run`）与 CLI（`python -m app.eval`）按 `dataset_id` 路由语料目录与独立隔离空间；自定义数据集按 `config_snapshot` / `validation_stats` 的 `corpus_ref` 路由并平稳回落至 `golden-v1`。
2. **严格遵守 ADR-0024 读路径只读红线**：`GET /console/eval/datasets` 保持绝对只读（不写库，且对未落库的就绪内置集经 `asyncio.to_thread` 合成只读视图）；显式播种/更新内置集统一收口于受异步事务保护的 `POST /console/eval/datasets/sync` 或写路径触发与运维脚本。
3. **原生多格式语料加载（`app/eval/dataset.py`）**：`load_corpus` 扩展支持 `.md` / `.pdf` / `.docx` / `.html` / `.txt`：纯 `.md` 目录继续走零解析直读快路径；含非 `.md` 文件时经生产 `ParserRegistry`（PDF 固定走原生文本层抽取 `ocr_mode="off"`，无需 OCR 依赖）输出归一化 LF Markdown，拒绝同目录同 stem 多格式冲突（`ValueError`），并产出跨环境确定性的 `corpus_hash`。

## 后续修订（#270，2026-12-01）：Stage 7 接入统一渐进式阶段阶梯（Stage 0 ~ Stage 7）与 `Suite R` 对齐

1. **统一 Stage 0 ~ Stage 7 阶梯**：在 `STAGE_SPECS` 与 `ALL_STAGES` 中新增 `stage7`（`Stage 7: 受控 Research 多跳补证`），采用 `structure 512/50`、`hybrid`、`rerank=True`、`fold_to_sections=True`、`expand_table_rows=True`，经独立 `research_fn` 注入位调用 `research_gate.research_retrieve(..., write_trace=False)` 并在进入 LLM 前复用 `ensure_query_has_content` 意图硬闸与 `#265` 上游致命账务/鉴权错熔断。
2. **双口径与受控 Research 质量读数**：Stage 7 与 Stage 6 同口径在跨粒度区间重叠尺子上并行产出主阶梯 `@k=5` 与完整去重材料池 `@delivered` 排序指标，同时聚合输出 `research_metrics`（`citation_traceability_rate`、`answer_accepted_rate`、`absent_gap_honesty_rate`、`stop_reason_counts`、`avg_searches`、`avg_followup_rounds`、`avg_model_calls` 与真实调用/费用）；预算估算器按 `DEFAULT_RESEARCH_LIMITS` 上界（`max_total_searches`、`max_model_calls`）估算 Stage 7 成本，同步透传至 CLI、Celery 任务、管理台 API 与前端评测中心。
3. **`Suite R` 对齐**：保留 `Suite R` 作为受控静态池（A 满池 / B 缺一块 / C 加干扰 / 缺口闸）下的单元回归套件，直接复用受控 Research v2 的 `DEFAULT_RESEARCH_LIMITS`、覆盖判定控制器与校准后引用块合成/缺口闸逻辑，消除双套判定实现漂移。

