# 0032. 检索拆成四条端点：加工方式由端点表达，授权与计量分离，后端不再有档位

- 状态：已接受（2026-11-16，第 13 步 · spec #184）
- 修订：[ADR-0010](0010-retrieval-contract.md)（请求体/回显）、[ADR-0018](0018-three-layer-authority.md)（三层授权）、[ADR-0026](0026-research-citation-blocks.md) 与 [ADR-0029](0029-scope-down-to-controlled-research.md)（Research 的词表）——这四份的相关段落自本文起失效，见各自文末「第 13 步修订」
- 相关：父 spec #184、票 #185–#195、`GLOSSARY.md`「检索」「授权位」「计量账」「档位」「模型角色」「降级原因」「停止原因」

## 背景

`/rag/retrieve` 这一条端点同时承担了三种互不相干的语义：原句直查、改写后查、以及（通过 Research 端点）分解后查。前两种藏在调用方看不见的密钥配置里——同一个 `query`、同一个库，两把 Key 跑出两种行为，调用方既无法按次选择，也看不出这次会花几次模型调用。

档位系统（`speed/balanced/quality/custom`）同时充当三个角色：质量预设、能力上限的载体、授权口径。`hybrid/rerank` 是质量维度，`query_rewrite/research` 是加工方式，它们被塞进同一组能力开关；想关掉改写要同时理解档位字段、套餐列、配置列三处。

配额只有「检索」和「Research」两本账，回答不了「一次改写、一次分解、一次重排各自花了什么」。语义评测是平台自检工具，却挂在租户面板里。

## 决策

### 1. 四条数据面端点

`POST /rag/retrieve`（原句直查，零模型调用）、`/rag/rewrite`（一次改写，原句与改写句并池取优）、`/rag/decompose`（一次分解 + N 次内核 + 合并）、`/rag/research`（受控 Research）。请求体一律 `kb_ids + query`（ADR-0010 第三修不变）；MCP 四把同形工具。

四条端点共用同一份检索内核（ADR-0028），组合根 `rag_service.retrieve` 收一个 `query_variant` 参数分叉 direct/rewrite；decompose 走独立组合根，复用同份内核装配。**加工方式由端点表达**——这是否决「请求里加 `decompose: true` 开关」的核心理由：那会凿开「请求体只有两字段」的墙。

### 2. 授权与计量分离

授权回答「能不能用」：五个布尔位 `retrieve/rewrite/decompose/research/rerank`，套餐与密钥配置两层都给才放行，否则 `20013`。计量回答「用了多少」：三本账 `retrieve`（内核调用次数，decompose 记 N）/ `rerank`（重排次数）/ `llm`（实际大模型调用次数），每本 Key + 租户两级 × QPS + 日额三格。位为假 → `20013`；额度用尽 → `20014`。新账四格全 0 = 未配额度 → no-op（旧 Key 升级上来不会被误拒）。

否决「按能力开户」（一次 decompose 扣一份虚构单位）：成本表里没有「一次 decompose」这种真实动作。

### 3. 后端取消档位

`profile_chain_of` 直读配置里三项参数 `mode/top_k/rerank`——物理上已落为 `key_policies` 的三列（迁移 `b4f6c1d90e27` 从 `custom_options` 搬迁而来），缺键逐键回落部署缺省；`rerank` 缺键 = 不要。`profile_presets` 表、`profile` / `allowed_profiles` / `custom_options` 列与全部档位模块已物理删除；旧缓存里的 `profile` 名不参与任何判定。所有超限一视同仁：裁剪 + 回显，没有「命名档位越权就拒绝」这一档。档位名退化成前端预设按钮与文档评测里的参数组合别名。

四档套餐（`free / plus / pro / max`，`standard` 改名 `plus`、新增 `max`，各带 `max_top_k` 5/10/15/20）由迁移 `d7e3b8a1f642` 播种，仍是**可编辑的授权数据**。

### 4. 分解检索的合并口径

复用 Research 的 Planner 收敛规则（要点 ≤5、首轮查询 ≤3，分解独立于材料——ADR-0029 决策三），子查询不二次改写。合并按交付单元身份去重，**每条子问题保底 1 条**，剩余名额按子问题顺序轮转填满 `top_k`。每条结果带 `matched_queries`；跨子问题的 `score` 不可比，不许当阈值。

否决「并池取优」（改写用的口径）：改写是同一问题的两种说法，分解是几个不同问题——一个池会让 A 子问题的高分命中挤掉 B 子问题的唯一命中，而「别漏」正是分解存在的理由。

### 5. 单一模型角色与失败即失败

平台不再分 `fast/strong`，只有一个 `default`（`LLM_MODEL`）。改写、分解、Research 四阶段的模型调用失败一律整单 `50003`（客户重试），不再「失败即降级」。Research 的 `stop_reason` 从七条收敛到六条（退役 `degraded`），强模型兜底字段与两条固定串删除，`coverage.unknown` 只剩「补证捞到材料但不回头复判」一种含义。

### 6. 降级与回显词表

降级原因四条：`vector search failed` / `keyword search failed` / `rerank failed` / `rerank quota exhausted`。`query rewrite failed` 退役（词条留作解释历史归属索引行）。`tenant_policy` 回显改报参数本身（plan/mode/top_k/rerank/kb_count/clipped），删 `requested_profile` 与 `rewrite`。黄金哈希据此重采——这是有意的契约变更，检索内容那条红线一条没放宽。

### 7. 语义评测搬进管理员后台

它是平台自检工具（跑固定语料、LLM 裁判），挂在 `/admin/evaluation`，守卫从租户改管理员，跑批身份固定为语料所属租户，归属过滤去掉（管理员看全部）。

## 被否掉的方案

| 方案 | 为何不选 |
| --- | --- |
| 请求里加 `decompose`/`rewrite` 布尔开关 | 凿开「请求体只有 kb_ids + query」的墙；调用方从此能表达「用多好」，那正是 ADR-0010 拿掉的东西 |
| 同一端点按密钥配置切换加工方式 | 调用方无法按次选择，改配置会连累这把 Key 的其它调用 |
| 分解复用改写的并池取优 | 见决策 4：会把一条子问题的唯一命中挤掉 |
| 三本账按端点开户 | 「一次 decompose」不是真实资源动作，成本无法归因 |
| 保留 fast/strong 双角色 + 失败降级 | 与「模型失败即失败」的契约冲突；兜底让调用方误以为拆分真的发生了 |
| 语义评测留在租户面板 | 它跑的是平台固定语料，租户看不到「本租户」这回事（守卫本来就拒管理员） |

## 影响范围

- 四端点 + MCP 四工具 + 前端相应入口；五授权位、三本账、max_top_k 进种子与门禁；档位系统在判定链上消失。
- 一批 ADR 的相关段落失效；GLOSSARY 的相关词条重写；教程对应章节反向修订。
- 归属索引仍「一次调用一行」、trace 仍一份、分列分数契约不变。
- 存储层：`custom_options`（JSONB）是三项参数的**等价载体**，`profile`/`allowed_profiles`/旧能力列与 `profile_presets` 表物理上仍在库里，但**不参与任何判定**（保留只是为了旧缓存/存量数据可读）。物理拆列、删表是后续纯存储改动，不改变本文任何行为语义——本 ADR 的决策落在**行为边界**上，不绑死存储形态。

## 翻案条件

- 出现第五种加工方式且高频组合：再加一条端点，而不是给请求加开关（决策 1 的纪律不变）。
- 计量要跨进程聚合（多副本部署）：三本账的 Redis 桶要换成集中账本——这是实现变化，不是边界变化。
- 需要「一次调用内混用改写与分解」：那要把两条端点合成一条带编排的新能力，需先回答「谁决定组合顺序」，不是简单加参数。

## 自检

1. 加工方式由什么表达？——端点；请求体永远只有 kb_ids + query。
2. 授权位与计量账各答什么？——能不能用 / 用了多少；位假 20013，额度尽 20014。
3. 后端还有档位吗？——没有；三项参数直存，改档位名不改变行为。
4. 分解为什么不能并池取优？——见决策 4。
5. 模型调用失败怎么收场？——整单 50003，客户重试。

## 后续修订（#238 / #241，2026-11-30）：`/rag/rewrite` 快路径、池内 RRF 与双路并行重排

在不改变四条端点边界、请求体形状（`kb_ids + query`）与三本计量账结构的前提下，对 `/rag/rewrite` 的内部召回、重排与计量口径作四点对齐：

1. **`keep / rewrite` 分流快路径**：单次 `default` 模型调用同时判定去留；清晰问句走 `action="keep"` 单句快路径（1 次召回、1 次原句重排），避免对精确查询引入多余延迟与噪声。
2. **池内按名次 RRF 合并（`k=60`）**：当向量或关键词单通道收到多条召回用句时，由按跨查询原始分取 `max` 升级为池内 RRF（`1 / (60 + rank)` 跨批次累加 + 确定性兜底序），彻底消除 BM25 不同查询间原始分尺度偏置；单句路径保持逐字节不变。
3. **双路并行重排取优**：`action="rewrite"` 且开启重排时，对同一完整融合池并发执行原句重排与改写句重排，按同尺度最高分 `max(score_raw, score_rewritten)` 融合排序并保留全部五列分列字段（单路失败由存活路兜底且不标记整单降级，双路均失败回退融合序并标 `rerank failed`）。
4. **如实计量 `rerank` 账**：响应 `metadata.retrieval.rerank` 新增 `calls`（0 / 1 / 2）；门禁层 `rerank` 计量账与 `usage_events.meter_rr` 按实际生效的重排调用次数如实记账（`/rag/retrieve` 与 `keep` 记 1、`rewrite` 双路重排记 2、跳过或全路失败记 0），严守「按真实资源动作记账」纪律。

## 后续修订（#243 / #246，2026-12-01）：`/rag/decompose` 独立极简分解器、`direct | decompose` 分流与三本账对齐

取代决策 4 中「复用 Research 的 Planner（要点 ≤5、首轮查询 ≤3）」与扁平 `top_k` 合并口径：

1. **与 Research 彻底解耦**：`/rag/decompose` 改用独立极简分解器 `app/services/query/decompose.py`（`DecomposePlan` 仅输出 `intent` / `action: "direct" | "decompose"` / `sub_queries` / `reason`），独立超时 `DECOMPOSE_TIMEOUT_MS=8000`；`ResearchPlan` 状态机不受影响。
2. **`direct | decompose` 快路径与双视图**：单一问题走 `action="direct"`（仅 1 次内核 + `options.top_k`，零冗余召回/重排）；真复合问题拆为 `2 ~ decompose_max_sub_queries` 条 10~25 字自包含短句并行执行（每条 `decompose_per_sub_top_k`），收敛后 `<= 1` 条自动折叠回 `direct`。HTTP 与 MCP 统一返回 `DecomposeData`（`sub_results` + 按 `(section_id, section_part)` 轮转去重后的 `retrieved_chunks`）。
3. **三本计量账严格按实记账**：`retrieve` 账记 `len(result.sub_results)`（`direct` 记 `1`、`decompose` 记实际执行的子查询数 `N`），`rerank` 账记实际生效重排次数（与 `metadata.retrieval.rerank.calls` 一致），`llm` 账记 `1`（规划调用）；`no_content` 拒返 `20033` 且零下游调用、零扣账；规划超时或异常拒返 `50003`。

## 后续修订（#249 / #250，2026-12-01）：`/rag/decompose` 轮内共识置信排序、`direct` 单句去噪双路协同与二元对比防拆碎

在不改变四条端点边界、数据库表结构与 `DecomposeData` 顶层返回契约的前提下，对 `/rag/decompose` 作三项系统精修，使其成为 `/rag/rewrite` 单句改写与多子查询并行分解的严格超集：

1. **保底不漏 + 同轮共识与置信度排序**：`merge_sub_query_results` 保留第 1 轮每条子查询各保底 1 条（不受 `top_k` 截断）、后续轮转补满预算与 `(section_id, section_part)` 去重（缺失回落 `chunk_id`）；合并前预统计每个交付单元跨不同子查询流出现的次数 `consensus_count`，在每轮产出的候选批次内部按 `(-consensus_count, -confidence_score, stream_index)` 稳定排序（`confidence_score` 优先取有限数值 `rerank_score`，缺省回落 `score`），同时保持 `sub_results` 各子查询分组内部原序不变。
2. **`direct` 分支零额外 LLM 调用融合单句去噪**：`DecomposePlan` / `DecomposeOutcome` 新增可选 `rewritten_query: str | None = None`。仅当 `action="direct"` 且原句含口语、黑话/缩写或长噪音时输出一条 10~25 字书面 `rewritten_query`（清晰精确句为 `null`；`action="decompose"` 强制忽略并置 `None`；折叠单条去噪子查询回 `direct` 时保留该去噪句为 `rewritten_query`）。当 `direct` 携带非空 `rewritten_query` 时，单次内核调用对称透传 `recall_queries=(query, rewritten_query)` 与 `rerank_queries=(query, rewritten_query)`，直接复用 #238/#241 的单通道池内 RRF 与双路并行重排 `max(score_raw, score_rewritten)` 取优及单路存活兜底；`metadata.retrieval.decomposition` 在非空时透明记录 `rewritten_query`，三本账按实际内核次数（`1`）与实际生效重排次数（`0 / 1 / 2`，与 `metadata.retrieval.rerank.calls` 严格一致）如实记账。
3. **二元对比/区别类通用防拆碎原则**：在分解系统提示词中增补零语料泄露的通用规则——单纯询问两概念/规则的区别、差异、对比或兼容/共用关系时优先走 `direct`（必要时附精炼对比 `rewritten_query`），伴随其他独立子问题需拆解时保留一条联合对比子查询，避免拆碎为孤立单概念句而漏召综合对比节。

## 后续修订（2026-12-01）：`/rag/decompose` 欠发回补与通用拆解纪律精修

基于 `hard-distractor-v1`（84 篇多格式语料、120 题）逐题归因结果，在不增加额外模型调用、不改变 `sub_results` 每组上限与外部契约的前提下，对 `/rag/decompose` 落地四项通用精修：

1. **零成本欠发回补**：`decompose_gate.py` 子查询内部按 `max(decompose_per_sub_top_k, options.top_k)` 拉取候选，`sub_results[i].chunks` 仍严格按 `decompose_per_sub_top_k` 截取；`merge_sub_query_results` 新增可选 `backfill_results` 与 `min_fill_k = min(options.top_k, N * decompose_per_sub_top_k)`，仅当主池去重后条数不足 `min_fill_k`（重叠子查询导致欠发）时从尾部已重排候选按轮次补齐，主池已满足时零稀释。
2. **多实体对比实体轴拆分**：通用提示词明确横向对比 3+ 独立实体/版本时必须按实体/版本拆分，严禁按属性维度把多实体打包塞入同一子查询而互相挤占名额。
3. **收紧同主题单文档直查门禁**：同一主题/政策/故障下的紧邻追问（如时限+费用、根因+处置）优先走 `action="direct"` + 可选 `rewritten_query`，将单文档误拆率由 64% 压降至 12%–20%。
4. **前后关联题保住前置锚点并避免同域碎拆**：前后关联/条件触发型提问保留 1 条定位前置事件/前提条款的子查询，并将同一目标规范内的多条追问合并为 1 条高信噪比子查询。

## 后续修订（#266，2026-12-01）：`/rag/rewrite` 三态分流（`keep | expand | denoise`）

在 #238 / #241 双路池内 RRF 与并发重排架构之上，将 `/rag/rewrite` 动作由二态（`keep / rewrite`）升级为三态（`keep | expand | denoise`），请求体与三本计量账结构不变：

1. **`keep`（原句快路径）**：清晰精确问句沿用 `(原句,)` 单句召回与单次原句重排（`meter_rr=1`），零冗余延迟。
2. **`expand`（双句并集扩展）**：无毒口语、现象转术语或中英缩写问句沿用 `(原句, 改写句)` 两路对称召回（池内 RRF `k=60`）与并发双路重排 `max(score_raw, score_rewritten)`（`meter_rr=2`），兼顾术语补召与原句实体兜底。
3. **`denoise`（去噪替换单句）**：含显式否定/排除实体或高密度无关噪音背景的有毒长句，召回与重排均仅使用剥离噪音与被排除实体后的改写句 `(改写句,)`（单句召回、单次重排、`meter_rr=1`），彻底阻断有毒原句拉偏召回池或把干扰文档顶进重排前排；`metadata.retrieval.query_optimization.action` 如实记录 `keep | expand | denoise`。

## 后续修订（#267 / #269，2026-12-01）：`/rag/research` 有界证据图谱状态机与密钥配置独立预算

在不改变四条端点边界、请求体形状（`kb_ids + query`）、六种 `stop_reason` 词表与外层单一归属索引 / 三本计量账按实记账纪律的前提下，升级 `/rag/research`（HTTP 与 MCP `rag_research` 共同入口）：

1. **`KeyPolicy` 受控 Research 独立预算 + 全局硬上限**：新增 `research_max_points`（默认 5，1~6）、`research_max_first_round_queries`（默认 4，1~5）、`research_max_followup_rounds`（默认 2，0~3）、`research_max_followup_queries`（默认 2，1~4）、`research_max_model_calls`（默认 5，2~7）与 `research_stage_budget_seconds`（默认 90，15~180），经配置期 `20015` 自洽校验与运行时硬上限夹紧后传入状态机并在 `metadata.tenant_policy.research_limits` 回显。
2. **有界证据图谱与 `direct` 快路径**：支持 `direct`（2 次 LLM 调用）/ `parallel` / `multihop`（基于 `depends_on` 与 `extracted_fact` 的 2~3 跳桥接补证），复用法定并发读锁 `_LockedAsyncSession`、`(section_id, section_part)` 跨段去重、轮转共识融合、22,000 字优先级配额渲染与 Tier 1 → Tier 2 支撑优先重排。
3. **无 `KeyContext` 评测组合根**：`research_gate.research_retrieve(..., write_trace=False)` 复用同一份可见性校验、中性 `kb_context`、共享读锁与状态机，供统一阶段阶梯评测（Stage 7）旁路调用且不污染业务归属索引。



