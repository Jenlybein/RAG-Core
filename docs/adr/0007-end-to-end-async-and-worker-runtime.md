# 0007. 端到端异步架构与单 Hatchet Worker 运行时

- 状态：已采纳
- 整合自：原 ADR-0009、ADR-0022、ADR-0023、ADR-0024（并在 Spec #293 中由 Hatchet 原生异步单 Worker 取代早期同步任务框架与常驻线程循环桥接）

## 背景

早期系统曾混用同步 ORM 会话、线程池与同步外壳任务框架（配合每进程后台线程常驻事件循环桥接与双 Worker 容器隔离批量重建），带来四类痛点：全局 FIFO 队列缺乏按租户公平调度（吵闹邻居）、双 Worker 容器造成内存与 PostgreSQL 连接池冗余、同步外壳包异步内核的工程维护成本，以及清扫器依赖自建守护线程而非原生定时调度。

## 现行决策

1. **端到端异步：一套会话、原生 `asyncio` 全栈**
   - API 进程（FastAPI + 纯 ASGI 中间件，不用 `BaseHTTPMiddleware`）、数据面检索、控制面读写、观测打点、Redis（`redis.asyncio`）、Hatchet 任务投递与 Provider 工厂装配全面采用原生异步栈（`AsyncSession` + `psycopg` 异步驱动 + `httpx.AsyncClient`）。
   - 删除同步数据库会话、自建检索执行池与后台线程事件循环桥接，全链路禁止同步阻塞 I/O 进入事件循环。
2. **单一 Hatchet 原生异步 Worker（`rag-worker`）**
   - 全系统仅部署唯一一个 Hatchet Worker 容器（入口 `python -m app.hatchet_app`），统一承载四类后台任务：`index-document`（文档索引）、`run-eval`（阶梯评测）、`run-side-evidence`（语义旁证）与 `index-sweeper`（原生 `on_crons` 定时清扫器）。
   - **按租户公平轮询与快慢优先级合一**：`index-document` 声明基于 `input.tenant_id` 的 `GROUP_ROUND_ROBIN` 并发策略（单租户并发上限 `TENANT_MAX_CONCURRENT_INDEX`，单 Worker 总槽位 `WORKER_SLOTS`）；日常上传、文档更新与单篇重建以 `HIGH` 优先级派发，全库批量重建与清扫器重投以 `LOW` 优先级派发，彻底取消独立构建 Worker 容器。
   - **启动校验与确定性停机**：Worker 启动前 Fail-Fast 校验 Qwen 分词词表与有效 Hatchet 凭据（支持 `HATCHET_CLIENT_TOKEN` 或 `HATCHET_CLIENT_TOKEN_FILE`）；通过 Hatchet 原生 `lifespan` 在排空在途任务后确定性释放 `async_engine` 与进程级 `httpx.AsyncClient`。
3. **重排端点与客户端单例复用**
   - 重排端点配置统一由运行时模型配置接管；由于 API 与 Worker 进程内均仅存在单一事件循环，HTTP 客户端收敛为进程级单例连接池复用。
4. **OCR 运行时约束**
   - PDF 扫描页 OCR 使用 `pdf-inspector`（1.25.2），受底层本地依赖限制仅在 Linux 容器环境运行；本地开发或无 OCR 环境通过配置显式降级或跳过。

## 取舍与约束

- **引擎独立库**：自托管 `hatchet-lite` 复用现有 PostgreSQL 实例的独立 `hatchet` 数据库（由 `deploy/init/03-hatchet-db.sql` 自动建库），与业务库 `rag_db` 隔离；Docker Compose 通过一次性 `hatchet-setup` 自动生成并共享客户端 Token。
- **驱动选择**：选用 `psycopg` 异步驱动统一同步迁移工具（Alembic）与异步运行时，换取更低维护成本；后续若真实数据库往返成为瓶颈，可独立评估切换 `asyncpg`。
- **SSE 实时同步**：控制台任务进度通过 Redis Pub/Sub + 纯 ASGI SSE 推送，避免 `BaseHTTPMiddleware` 对长连接流式响应的缓冲破坏。
