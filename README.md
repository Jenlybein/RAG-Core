# RAG-Core

[![License](https://img.shields.io/badge/License-Apache%202.0-blue.svg)](LICENSE)
[![Python](https://img.shields.io/badge/Python-3.12%2B-3776AB?logo=python&logoColor=white)](pyproject.toml)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.115-009688?logo=fastapi&logoColor=white)](app/main.py)
[![Vue 3](https://img.shields.io/badge/Console-Vue%203%20%2B%20TS-4FC08D?logo=vuedotjs&logoColor=white)](frontend/)
[![MCP](https://img.shields.io/badge/MCP-FastMCP%203.0-6E56CF)](app/mcp/)

> **「文档进来，切片出去」** —— 面向业务系统与 AI Agent 的生产级多租户 **RAG 检索能力中台**。

RAG-Core 严守检索与生成的边界：它不替业务方拼装最终对话，而是把「高保真多格式解析 → 结构化切块与零停机版本管理 → 混合检索 / 重排 / 受控多跳补证 → 多租户配额与全链路可观测」做成一套可独立部署、可量化评测、同时支持 **HTTP REST / MCP / Web 控制台** 的完整中台底座。

- **在线演示环境**：https://ragcore.gentlybeing.cn/
- **开源协议**：[Apache License 2.0](LICENSE)

---

## 核心特性

### 1. 三端统一接入
| 接入面 | 入口 | 面向场景 |
| :--- | :--- | :--- |
| **HTTP REST API** | `/api/v1/*`（Bearer API Key，统一 `{code, msg, data}` 契约） | 业务后端与工作流集成 |
| **MCP 协议入口** | `/mcp/`（StreamableHTTP JSON-RPC：`rag_retrieve` / `rag_list_knowledge_bases` / `rag_research`） | Claude Desktop、Cursor 及各类 AI Agent |
| **Web 控制台** | 18 页 Vue 3 调试台与管理后台（租户工作台 / 平台管理台，Redis Pub/Sub + SSE 实时推送） | 知识库运维、效果调试、评测与多租户治理 |

### 2. 四端点渐进式检索栈
按复杂度与成本分层提供四条数据面检索入口，全部共用鉴权、白名单、限流与降级契约（[ADR-0010](docs/adr/0010-retrieval-contract.md) / [ADR-0032](docs/adr/0032-four-retrieval-endpoints.md)）：
- **`POST /api/v1/rag/retrieve`**：向量（pgvector）+ 关键词（Elasticsearch 8.17 + IK 分词）双路并池 → RRF (`k=60`) 融合 → Cross-Encoder 重排 → Small-to-Big 父节折叠，零生成模型调用，P95 约 `400ms`。
- **`POST /api/v1/rag/rewrite`**：意图门禁（拦截无信息提问）+ 极简去噪改写 + 原句/改写句双路并池召回。
- **`POST /api/v1/rag/decompose`**：独立规划器将复合/多实体问题拆解为并行子查询，轮内共识置信排序合并。
- **`POST /api/v1/rag/research`**：基于 LangGraph 有界 `StateGraph`（[ADR-0039](docs/adr/0039-langgraph-for-controlled-research.md)）的受控多跳补证，输出带 `[E#]` 可回溯引用角标与诚实缺口声明（`coverage.gaps`）。

### 3. 高保真 Markdown 文档处理链路
全链路坚持以**规范化 Markdown** 为唯一消费载体（零额外 IR 表结构、预览与 Diff 直观可读）：
- **多格式解析与源头去噪**：支持 `.md` / `.pdf` / `.docx` / `.html` / `.txt`；PDF 内置 `pdf-inspector` + 离线 PP-OCRv6，使用不可见标准注释 `<!-- rag:page=N -->` 标记页码（不再用伪标题劈断跨页章节）；DOCX/HTML 自动展开 `colspan` / `rowspan` 合并单元格并剔除 `<nav>/<header>/<footer>/<aside>` 导航外壳；Markdown 内联 HTML `<table>` 自动归一化为 GFM 管道表；TXT/HTML/MD 支持 UTF-8 优先 + GB18030/GBK 自动回退。
- **PDF 跨页规整**：自动清洗多页高频重复页眉/页脚与纯页码行、合并跨页同列数续表并去重表头、柔和拼接跨页未完结断句，同时严格保护围栏代码块原样不动。
- **结构化切块与 Qwen Token 窗口**：`h1/h2/h3` 维护稳定 `section_id` 与 `heading_path`；按 DashScope Qwen 官方词表计长（[ADR-0015](docs/adr/0015-token-window-and-vocab.md)）；超窗切分避开 `$$...$$` 公式块、图片与链接等受保护语法区间；大表格分片自动保留表头与表前说明句，并同步产出 `table_row` 行级检索切片。

### 4. 零停机文档版本与索引版本管理
- **原子切换（`documents.pending_version`）**：更新文档时后台构建新稿索引，期间线上旧稿保持可检，构建成功后单事务原子切换指针；支持随时取消待切版本、查看历史版本预览与行级 Diff（[ADR-0031](docs/adr/0031-document-version-management.md)）。
- **防 TOCTOU 与自动清扫**：切块前对知识库配置（含库级 `chunk_size` / `chunk_overlap` / `section_part_max_chars`）拍下 `settings_hash` 快照；按 `(document_id, doc_version)` 分区保留历史索引版本，后台清扫器在事务提交后异步清理过期产物。

### 5. 多租户三层授权、四本账与全链路观测
- **三层授权**（[ADR-0018](docs/adr/0018-three-layer-authority.md)）：请求只传 `kb_ids` + `query`；密钥配置（`KeyPolicy`）控制白名单、能力位与检索参数；四档套餐（`free / plus / pro / max`）存库热更新并支持 `dry_run` 影响预览。
- **四本账计量与配额**（[ADR-0033](docs/adr/0033-usage-ledger-and-windows.md) / [ADR-0035](docs/adr/0035-capacity-limits-and-chunk-ledger.md)）：独立计量检索、重排、大模型与切块 Token；控制台提供租户/全站多窗口趋势看板。
- **实时同步与可观测**：纯 ASGI 中间件 + Redis Pub/Sub + `GET /console/events` SSE 实时推送文档索引状态；租户 `/traces` 与管理员 `/admin/traces` 双端检索记录搜索、6 阶段耗时瀑布图与多维审计日志；支持 `jsonl` 本地落盘或可选自托管 Langfuse v4 旁路追踪。

### 6. 内置独立评测子系统（Evaluation Studio）
- 支持 `Stage 0 ~ Stage 7` 任意多选组合与 `Suite R` 受控研究专项评测、运行前预算预估门禁、双 Run 显著性对比与报告导出（[ADR-0037](docs/adr/0037-standalone-eval-subsystem.md) / [ADR-0038](docs/adr/0038-cross-granularity-span-overlap.md)）。

---

## 系统架构

```mermaid
flowchart LR
  subgraph Entry["三端接入"]
    HTTP["HTTP REST /api/v1/*"]
    MCP["MCP StreamableHTTP /mcp/"]
    UI["Vue 3 控制台 (18 Pages + SSE)"]
  end

  subgraph Core["FastAPI 应用层 (Pure ASGI)"]
    Auth["三层鉴权 · 限流 · 四本账"]
    Retrieve["检索内核: Hybrid RRF · Rerank · Small2Big"]
    Research["查询加工: Rewrite · Decompose · LangGraph Research"]
    Console["控制面: KB/版本 · 用量 · Traces · 评测 · SSE"]
  end

  subgraph Async["Celery 异步处理"]
    W1["Worker (上传/解析/切块/双写/评测)"]
    W2["Worker-Build (批量重建隔离队列)"]
  end

  subgraph Infra["存储与基础设施"]
    PG["PostgreSQL 16 + pgvector"]
    ES["Elasticsearch 8.17 + IK"]
    RD["Redis 7 (Broker / 限流 / PubSub)"]
  end

  HTTP --> Auth
  MCP --> Auth
  UI --> Console
  Auth --> Retrieve
  Auth --> Research
  Retrieve --> PG
  Retrieve --> ES
  Console --> PG
  Console --> RD
  Console --> W1
  Console --> W2
  W1 --> PG
  W1 --> ES
  W1 --> RD
  W2 --> PG
  W2 --> ES
```

---

## 评测基准表现

在 114 篇企业多格式高干扰压力评测集 **`hard-distractor-v1`**（含 102 篇同域干扰/超长/三跳 `.md` + 4 `.pdf` + 4 `.docx` + 4 `.html`，`k=5`）上的阶梯递进实测：

| Stage | 核心配置（单变量递进） | `hit@1` | `hit@5` | `full_hit@5` | `MRR` | `R@5` | `NDCG@5` | P50 / P95 |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `S0` | 固定窗口 `size(512)` + 向量 | 0.6727 | 0.9364 | 0.4909 | 0.7877 | 0.7411 | 0.6921 | 119.7 / 177.7 ms |
| `S1` | 结构化切块 `structure` + 向量 | 0.7000 | 0.9727 | 0.4818 | 0.8086 | 0.7286 | 0.6875 | 126.8 / 179.8 ms |
| `S2` | `+ Hybrid (BM25 + RRF)` | 0.6909 | 0.9636 | 0.5091 | 0.8089 | 0.7355 | 0.6970 | 127.2 / 171.6 ms |
| `S3` | `+ Qwen3.7 Rerank` | 0.7727 | 0.9727 | 0.5909 | 0.8524 | 0.7979 | 0.7607 | 330.8 / 394.2 ms |
| `S4` | `+ Small-to-Big 父节折叠` | 0.7727 | 0.9727 | 0.5909 | 0.8524 | 0.8009 | 0.7629 | 331.0 / 416.2 ms |
| `S5` | `+ Denoise 改写 + 意图门禁` | 0.7909 | 0.9727 | 0.6000 | 0.8632 | 0.8077 | 0.7726 | 1.74 s / 2.17 s |
| `S6` | `+ 独立规划器 Decompose` | 0.7636 | 0.9818 | 0.6818 | 0.8520 | 0.8514 | 0.7999 | 1.86 s / 2.35 s |
| **`S7`** | **`+ LangGraph 受控 Research`** | **0.7909** | **1.0000** | **0.7636** | **0.8870** | **0.9076** | **0.8526** | **13.12 s / 21.09 s** |

> 注：上表为 `v2` 全阶梯记录（110 道可答题、`min_overlap=0.5`）；在 Spec #287 高保真 Markdown 文档链路重构后，`v3`（117 道可答题）实测 `S3/S4` 的 `full_hit@5` 进一步升至 `0.6068`、`R@5` 达 `0.8085`、`rewrite_target` 分层达 `100%` 满命中。完整评测说明见 [eval/ACCEPTANCE.md](eval/ACCEPTANCE.md)。

---

## 快速开始

### 方式一：Docker Compose 一键启动（推荐）

包含 PostgreSQL (pgvector)、Redis、Elasticsearch (+IK)、自动迁移（单基线 `0001_initial_schema`）、API、双 Celery Worker（预装离线 PP-OCRv6 与 Qwen 分词表）与前端 Nginx 控制台：

```bash
# 1. 复制环境变量并填写模型凭据（MODEL_BASE_URL / MODEL_API_KEY / LLM 等）
cp .env.example .env

# 2. 启动业务最小栈（如需附带 Langfuse v4 观测栈，追加 --profile obs）
docker compose -f deploy/docker-compose.yml up -d --build

# 3. 初始化四档套餐与首个平台管理员账号
docker exec rag-api python scripts/seed_plans.py
docker exec -it rag-api python scripts/create_admin.py --username admin
```

启动完成后访问：
- **Web 控制台**：http://localhost:8080/
- **OpenAPI 文档**：http://localhost:8000/docs
- **MCP 端点**：http://localhost:8000/mcp/

> 更多容器构建、内存估算与观测栈说明见 [deploy/README.md](deploy/README.md)。

### 方式二：本地开发启动

前提：Python `>=3.12`、`uv`、`Node 22 + pnpm`，以及 Docker 中的 PG / Redis / ES。

```bash
# 1. 安装依赖与 Qwen 分词词表（2.56 MB，带 SHA-256 校验，缺失会拒绝启动）
uv sync --all-groups
uv run python scripts/fetch_qwen_vocab.py

# 2. 启动基础设施并执行数据库迁移
docker compose -f deploy/docker-compose.yml up -d postgres redis elasticsearch
uv run alembic upgrade head
uv run python scripts/seed_plans.py
uv run python scripts/create_admin.py --username admin

# 3. 启动后端 API（默认锁定 AUTH_ENABLED=true & RATE_LIMIT_ENABLED=true）
./scripts/dev-api.sh            # Linux / macOS
# powershell -File scripts/dev-api.ps1   # Windows

# 4. 启动前端控制台
cd frontend && pnpm install && pnpm dev
```

---

## 最小调用示例

### HTTP 数据面检索

```bash
curl -sS -X POST http://127.0.0.1:8000/api/v1/rag/retrieve \
  -H "Authorization: Bearer rc_live_<key_id>.<32位hex>" \
  -H "Content-Type: application/json" \
  -d '{"kb_ids":["<kb_id>"],"query":"设备证书过期怎么处理"}'
```

- 切换能力只需更换端点路径：`/api/v1/rag/retrieve`、`/api/v1/rag/rewrite`、`/api/v1/rag/decompose`、`/api/v1/rag/research`。
- 查询当前 Key 租户、套餐与今日余量：`GET /api/v1/auth/me`。

### MCP 工具接入

将 MCP 客户端指向 `POST /mcp/` 并附带 `Authorization: Bearer rc_live_...`，即可发现并调用三个工具：
- `rag_list_knowledge_bases`：列出当前 Key 白名单内的可见知识库；
- `rag_retrieve`：标准检索（`kb_ids` + `query`）；
- `rag_research`：受控多跳补证研究（`kb_ids` + `query`）。

---

## 测试与质量验证

全部离线测试不依赖外部模型或数据库，可在本地与 CI 秒级运行：

```bash
# 后端检查与测试（3,200+ 用例）
uv run ruff check .
uv run ruff format --check app tests
uv run mypy app
uv run pytest -q

# 前端测试与构建（510 用例）
cd frontend
pnpm test --run
pnpm build
```

---

## 仓库目录与文档索引

```text
├── app/                   # FastAPI 路由、业务服务、解析器、切块器、检索/Research 引擎、Celery 任务与评测子系统
├── frontend/              # Vue 3 + TypeScript + Element Plus + ECharts + TanStack Query 控制台（18 页）
├── migrations/            # Alembic 数据库迁移（已压缩为单基线 0001_initial_schema.py）
├── deploy/                # Docker Compose、前后端 Dockerfile、ES+IK 镜像与 Nginx SSE 反代配置
├── eval/                  # 离线评测语料（golden-v1 / hard-distractor-v1）与资产 SHA-256 守卫
├── scripts/               # 运维与评测脚本（seed_plans / create_admin / create_tenant / rollup / purge）
├── docs/                  # 架构文档、技术栈矩阵与 39 篇 ADR 架构决策记录
└── tests/                 # 后端单元与集成回归测试套件
```

### 延伸阅读
- [项目综述](docs/项目综述.md) —— 定位边界、核心问题与竞争力亮点
- [系统架构](docs/架构.md) —— 五层全景、模块职责与降级约定
- [技术栈与版本矩阵](docs/技术栈.md) —— 分层选型、版本锁定原因与环境变量说明
- [设计决策与错误码全表](docs/设计决策.md) —— 关键架构权衡与统一业务错误码
- [领域术语表（GLOSSARY）](GLOSSARY.md) —— 统一正名与禁用词
- [架构决策记录（ADR-0001 ~ ADR-0039）](docs/adr/) —— 完整演进决策脉络
- [Agent 协作约定](AGENTS.md) —— Issue 流程、标签体系与开发规范

---

## License

本项目基于 [Apache License 2.0](LICENSE) 开源。
