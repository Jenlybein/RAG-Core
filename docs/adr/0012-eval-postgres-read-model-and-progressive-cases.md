# 0012. 评测逐题明细 PostgreSQL 持久化与三层渐进式读取

- 状态：已采纳

## 背景

双轨评测（标准阶梯评测与 RAGAS 语义评测）的逐题明细此前全部以大体积 JSON 文件落盘（如 `hard-distractor-v1` 单批 8 阶段共 6.44 MB、`ragas-hard-v1` 单批 4 接口共 11.87 MiB 且顶层 `cases` 重复拷贝 `research`）。每次打开明细抽屉、列表页或运行中 3 秒轮询都会整包解析并传输数 MB JSON（甚至触发 Nginx 临时文件落盘缓冲），前端一次性挂载百余张卡片，且 API 与 Hatchet Worker 强耦合共享 `/app/eval/runs/` 磁盘卷。

## 现行决策

1. **PostgreSQL 作为双轨评测的唯一在线事实源**
   - 保留现有 `eval_runs`，新增三张独立强类型表：`eval_run_cases`、`ragas_eval_runs` 与 `ragas_eval_cases`。遵循仓库既有零外键约定，引用列为裸字符串，删除跑批或单阶段重跑由仓储层在同一事务内显式级联删除子行。双轨拆表而非单张多态宽表，避免稀疏 `NULL` 并为各自指标列建立独立排序/筛选复合索引。
   - 控制台、Hatchet Worker 与 `python -m app.eval` CLI 默认直接写入 PostgreSQL，**停止向磁盘写入 `results.json`、`status.json`、`ladder_summary.json` 与 `report.md`**（解耦 API / Worker 共享卷）；CLI 仅在显式传入 `--export-json` 时导出文件。独立离线基线脚本（`scripts/eval_*.py`）不在本次改造范围内。
   - 标准轨每完成一个阶段即增量更新 `eval_runs.summary_metrics["stages_detail"]` 并批量 upsert `eval_run_cases`；断点续跑、单阶段重跑与双 Run 显著性对比统一改为读库。RAGAS 轨每完成一题即增量 upsert `ragas_eval_cases` 并更新 `ragas_eval_runs.progress`；Markdown 报告存于 `ragas_eval_runs.report_markdown` 或按需渲染。
2. **三层渐进式 API 与视角不变量**
   - **L0 总览与轮询**：`GET /console/eval/side-evidence/{run_id}` 默认 `include_cases=false`（保留 `?include_cases=true` 兼容开关），仅返回状态、进度与汇总。既有 `/console/eval/side-evidence/*` 路径与 `run-side-evidence` 任务名暂不重命名以保持兼容。
   - **L1 列表分页**：`GET /console/eval/runs/{run_id}/cases` 与 `GET /console/eval/side-evidence/{run_id}/cases` 仅查询轻量标量列（绝不读 `detail_json`），提供服务端筛选、排序与分页（默认 `20` 条/页，关键字 `q` 仅匹配题号/题型/题干等轻量列）。
   - **L2/L3 单题展开与题内切视角**：展开单题或题内切换阶段/接口时，按 `(run_id, stage/endpoint, case_id)` 拉取单条 `detail_json`（首次展开附带该题跨视角分数行），前端缓存命中零请求；严禁跨阶段/跨接口静默回退，切换顶部列表视角时清空题内局部覆写并收起已展开卡片。
3. **动态正文回读（零切片原文落库）**
   - 延续 [ADR-0010](0010-observability-data-boundary.md) 的数据最小化边界：`eval_run_cases` 与 `ragas_eval_cases` **不存储语料或切片正文（`excerpt`）**。
   - RAGAS 在 L2 单题接口内联按需回表该题涉及的 `chunk_id`（通常 5–20 条，截断预览）；标准轨在 L2 按需读取该题引用的源文档（含 `.pdf`/`.docx`/`.html`，复用 `app/eval/dataset.py` 同口径 `pdf_ocr_mode="off"` + LF 归一化解析）并以进程内 `(path, mtime_ns, size)` LRU 缓存。
4. **历史数据回填边界**
   - Alembic 迁移保持纯 DDL；历史磁盘跑批通过独立幂等 CLI（`python -m app.eval backfill-db`）一次性手工导入，**在线读接口不做磁盘兜底回退**（未回填旧跑批返回空列表）。

## 备选方案

- **磁盘 JSON + 进程内 `mtime_ns` 缓存**：改造成本更低，但多副本扩展受限于共享卷、无法用 SQL 做组合筛选/排序，且列表页与增量写入仍受大文件整包序列化拖累。
- **单张多态明细表 `eval_case_records`**：表数量更少，但两轨指标正交，只能退回 JSONB 表达式排序或大量稀疏列。
- **读接口懒回填 + Alembic 迁移读盘**：避免手工命令，但会让迁移脚本与在线请求耦合容器本地文件系统路径。

## 后果

- 每次翻页、总览打开与 3 秒轮询的响应体积从 MB 级降至 KB 级，消除 Nginx 临时文件缓冲与前端百卡挂载卡顿。
- 需要执行一次 Alembic `0004` 迁移与 `backfill-db` 回填命令，并同步更新依赖磁盘 `results.json`/`status.json` 的控制面与 CLI 单元测试。
