# 0038. 跨粒度统一评测判据：答案单元与文本区间重叠

- 状态：已接受（2026-11-30 · 评测体系重构规划）
- 相关：`GLOSSARY.md`「跨粒度区间判据」「交付上下文体积」「直观排序指标」「集合门禁指标」、[ADR-0013](0013-collapse-to-sections.md)、[ADR-0037](0037-standalone-eval-subsystem.md)

## 背景

`eval_runner.py` 现有门禁采用 `(document, heading_path)` 解析标注并映射为固定 `chunk_id` 集合计算 `CP/CR`。这一机制在渐进式阶梯评测中存在两个硬伤：

1. **无法比较固定切块（`size`）与结构化切块（`structure`）**：固定切块不识别标题层级，切片没有 `heading_path`，导致现有运行器在 `split_strategy = "size"` 时第一步标注解析即失败。
2. **无法公平比较 `small2big`（父节折叠）与非折叠切片**：父节折叠会改变返回切片的粒度与数量（将多条同节小片合并或扩展为整节/整表），若仅用固定切块下的 `chunk_id` 精确匹配，折叠后的结果 ID 或边界变化会导致误判；同时，若只看召回提升而不统计返回正文长度，会掩盖父节折叠带来的上下文膨胀代价。

## 决策

### 1. 采用「答案单元 + 文本区间重叠（Span Overlap）」作为跨粒度通用判据

- **金标标注格式**：每道评测题的每个答案单元记录所属文档与原文字符区间 `[start, end)`（由原文锚定文本自动计算并校验，不绑定具体切块方式的 `chunk_id` 或 `heading_path`）。
- **命中判定**：无论被测系统采用 `size` 固定切块、`structure` 结构化切块，还是开启 `collapse`（small2big 父节折叠），只要返回的切片在原文中的字符区间与金标答案单元区间重叠比例达到阈值，即判定为命中该答案单元。
- **表格行级片特例**：`table_row` 切片的正文为「列名=值」拼接串，无法直接在原文匹配字符位置，统一继承所属整表（`table`）的原文字符区间参与判定，避免表格题因切分粒度细化而被误杀或虚高分母。

### 2. 同步输出「直观排序指标」与「集合门禁指标」

在一次评测运行中同时基于上述答案单元命中结果计算两套正交指标：

- **直观排序指标**：`hit@1`、`hit@5`、`MRR`、`R@5`（回答「前 5 条内有没有找对、排得靠不靠前」）。
- **集合门禁指标**：`CP@k`、`CR@k`（显式标注分母定义，专用于版本回归门禁）。

### 3. 强制统计「交付上下文体积」量化 small2big 代价

每次评测运行必须同步统计并展示平均交付字符数（`avg_delivered_chars`）与平均交付 token 数（`avg_delivered_tokens`），使 `Stage 3（无折叠）` 与 `Stage 4（small2big 父节折叠）` 的对比同时呈现「召回/命中收益」与「上下文膨胀代价」。

## 被否掉的方案

| 方案 | 为何不选 |
| --- | --- |
| 继续按 `(document, heading_path)` 映射 `chunk_id` | 无法测 `size` 固定切块，也无法跨切块大小（如 400 vs 512 vs 800）公平对比 |
| 按子串包含（substring match）判定命中 | 当答案句较短或在不同章节重复出现时容易产生假阳性；且表格拼接行无法匹配 |
| 仅看 `R@5` 不统计交付上下文体积 | 会让 `small2big` 显得「零成本提分」，掩盖下游生成模型的 token 成本与噪音稀释风险 |

## 影响范围

- `eval/questions.json` 需补齐并校验每道可回答题的原文区间 `[start, end)`（可基于现有 `heading_path` / 原文锚点脚本批量生成并人工抽检校准）。
- `app/eval/` 算分引擎统一使用区间重叠逻辑，替代 `eval_chunking.py` 与 `eval_runner.py` 各自为政的判定代码。

## 翻案条件

- 若未来引入跨文档合并摘要切片（内容不再对应单一文档连续原文区间），需为该类虚拟切片额外定义引用溯源区间集合的映射规则。

## 后续修订（#243 / #245，2026-12-01）：多要点全覆盖指标 `full_hit@k` 与双预算体积对照

在既有跨粒度区间重叠判据之上，补充两项面向多要点复合题的算分规范：

1. **全要点覆盖率（`full_hit@k`）**：在 `CaseScore` 与 `ScoreSummary` 中新增 `full_hit_at_k`——单题仅当 `len(matched_units) == len(relevant)` 时计 `1.0`，部分命中计 `0.0`；同步进入 `ranking`、`by_type` 与阶段报告，弥补 `hit@k` 无法区分「命中 1/3 单元」与「3/3 全命中」的盲区。
2. **完整交付口径（`@delivered`）与体积配对**：针对 Stage 6（`/rag/decompose`）在 `@k=5` 主阶梯公平预算之外额外对完整去重 `retrieved_chunks` 计算 `R@delivered`、`full_hit@delivered`、`avg_delivered_chunks` 与 `avg_delivered_tokens`，强制将召回增量与交付体积代价并列展示。

## 后续修订（#249 / #251，2026-12-01）：能力分层矩阵、`NDCG@k`、Token 效率与配对显著性检验

为避免单一总均分掩盖不同检索能力的正交分工与小样本分层上的随机抖动，补充四项零第三方统计依赖的确定性规范（注：下文统一称评测题分组 `slice` 为**能力分层（Capability Slice）**，以区别于检索返回单元**切片（Chunk）**，两者不在同一语境混称）：

1. **能力分层分类与矩阵（Stage × Slice）**：评测题支持可选 `slice` 字段，缺省由 `resolve_question_slice(q_type, explicit_slice)` 确定性映射到标准能力分层——`core_regression`（其余可答题）、`rewrite_target`（`colloquial`、`noisy_context`、`symptom_to_term`、`jargon_cross_lang`、`implicit_constraint`、`negation_exclusion`、`noisy_ticket_flood`、`slang_to_term`、`dev_shorthand`）、`decompose_target`（`multi_entity_compare`、`cross_doc_compound`、`multi_symptom_triage`、`cross_doc_policy_chain`）与 `negative_guard`（`absent`、`false_premise`）。`ScoreSummary.by_slice` 按 `order_slices` 稳定顺序聚合全部非空分层（含 `negative_guard`，该分层因无金标答案单元，排序指标置 `None` 并在矩阵中渲染为 `-`，同时保留题数、平均交付体积与适用时的 `absent_false_positive_rate`），单阶段与阶梯 Markdown 报告同步渲染「能力分层矩阵（Stage × Slice）」。
2. **去重二元相关性 `NDCG@k`**：按名次 `rank = 1..len(prefix)` 遍历去重 Top-k 返回切片（Chunk），单条切片仅对其**首次命中**的金标答案单元累加工分 `new_hits / log2(rank + 1)`（同一金标被后续重复/重叠切片再次命中时增益为 `0`），以 `IDCG@k = sum_{i=1}^{min(rel_count, k)} 1 / log2(i + 1)` 归一化并上界收敛至 `1.0`（`NDCG@k = min(1.0, DCG@k / IDCG@k)`；无金标或零命中为 `0.0`），兼顾多金标靠前奖励、折叠单切片同时覆盖多单元与防重复刷分。
3. **Token 效率指标 `full_hit_per_1k_tokens`**：当 `full_hit_at_k is not None` 且 `avg_delivered_tokens > 0` 时计算 `round(full_hit_at_k / (avg_delivered_tokens / 1000.0), 4)`（零全命中时如实返回 `0.0`，无交付 token 时返回 `None`），随 `delivered_volume` 同步归档并在单阶段、阶梯与控制台报告总览表中展示。
4. **双 Run 配对统计显著性检验**：可比双 Run 均具逐题明细时按 `question_id` 内连接对齐共同有效题（排除 `absent` / `false_premise`）：二元指标（`hit@1`、`hit@k`、`full_hit@k`）采用双侧精确 McNemar 检验（`n = b + c <= 1000` 用整数精确 `math.comb / 2^n`，`n > 1000` 切换至 `math.lgamma` 对数空间稳定求和避免大样本溢出）；连续指标（`MRR`、`R@k`、`NDCG@k`）采用固定种子 `random.Random(42)`、2000 次重采样的 Paired Bootstrap 95% 置信区间与双侧 `p-value`，并在顶层对比与逐阶段 `stage_deltas` 中同步产出、在对比报告中标注 `*`（`p < 0.05`）或 `ns`；缺少逐题明细或有效配对为 0 时诚实留空不报错。

## 后续修订（#255，2026-12-01）：`sequential_multihop` 能力分层、`no_content` 意图拦截指标与 `trap_report` 报告呈现

为支撑高干扰多格式评测集中的对抗陷阱、无意图门禁与串行多跳题型，对算分与报告协议补充四项确定性口径：

1. **标准能力分层扩至 5 档（新增 `sequential_multihop`）**：`STANDARD_SLICES` 固定排序为 `core_regression` → `rewrite_target` → `decompose_target` → `sequential_multihop` → `negative_guard`，并将题型 `sequential_multihop` 默认映射至 `sequential_multihop` 能力分层，便于在单阶段与阶梯能力分层矩阵中独立观测单轮并行检索面对串行依赖多跳题的真实天花板。
2. **`no_content` 纳入负向排除题型与校验器**：将 `no_content` 加入 `EXCLUDED_QUESTION_TYPES` 并映射至 `negative_guard` 能力分层，不计入可答题主平均；离线校验器 `validate_dataset` 与 `absent` 同口径要求 `no_content` 题目 `relevant` 为空并计入 `excluded` 统计。
3. **意图门禁指标 `intent_gate_report`**：在 `ScoreSummary` 与 `StageRunResult.operational` 中同步产出 `intent_gate_report`（含 `no_content_total`、`no_content_blocked`、`no_content_block_rate`、`valid_total`、`valid_false_refusal`、`valid_false_refusal_rate`），以错误码 `20033`（`ErrorCode.QUERY_HAS_NO_CONTENT`）为统一判定依据；`run_stage` 将 `no_content` 题目触发的 `20033` 记为预期意图拦截而不计入致命 `error_count`，将有效可答题触发的 `20033` 记为误杀并计入错误数。
4. **报告显式渲染 `trap_report` 与 `intent_gate_report`**：`trap_report` 补齐命中陷阱题例清单 `trap_cases`，单阶段报告（`render_stage_report`）、阶梯报告（`render_ladder_report`）与控制台单 Run 报告（`render_run_report`）在存在陷阱题或无意图/误杀记录时显式渲染对抗陷阱指标表（含 `trap_at_1_rate`、`trap_in_top_k_count`、`trap_cases`）与意图门禁指标表。

