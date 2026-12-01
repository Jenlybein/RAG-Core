# 分布式存储、PostgreSQL/ES 备份恢复与归档治理手册

> 适用范围：星穹云控平台（NebulaCloud `v3.6`～`v4.3` GA）云端分布式存储、PostgreSQL `16`（`5432`）、Elasticsearch `8.15`（`9200`）、Redis Sentinel（`6379`/`26379`）、S3/MinIO 对象存储以及星穹工业网关（`NG-410`～`NG-520`）端侧持久化介质的全生命周期备份、时间点恢复（PITR）与合规归档治理。`v3.1` LTS 已于 `2025-12-31` EOL，旧版 PostgreSQL 13 与 ES 7.17 备份格式须经本文第 3 章工具转换后方可导入。

---

## 1. 全栈数据分层架构与底层存储选型

工业物联网场景下的数据呈现出极端双峰特征：一端是体量小但强一致、零丢失的元数据与安全审计事务（设备证书、租户配额、固件签名记录）；另一端是日增数 TB 的高吞吐遥测时序与操作日志。任何企图用单一存储引擎同时承载这两类数据的方案都会在规模突破 10,000 台网关后遭遇灾难性 IO 退化。

### 1.1 云端块存储、本地 NVMe 与对象存储职责边界

星穹云控强制要求按 IO 延迟敏感度将云端存储划分为三个独立域，并通过 Kubernetes `StorageClass` 硬隔离：

- **极速本地 NVMe 域（`local-nvme-xfs`）**：专供 PostgreSQL `16`（WAL 日志与主数据目录分离挂载）、Elasticsearch `8.15` Hot 节点与 etcd 仲裁集群使用。禁止将高写入 PostgreSQL 放置在延迟 `> 2ms` 的网络共享文件系统（如 NFS 或低配 CephFS）上，否则 `synchronous_commit = on` 会直接拖垮 `nebula-ctrl` 与 `nebula-iam` 事务吞吐。文件系统统一采用 `XFS`（挂载选项 `noatime,nodiratime,logbsize=256k`），NVMe 调度器设为 `none`。
- **分布式纠删码对象存储域（S3 / MinIO `EC:4`）**：承载四类核心资产——① `pgBackRest` 物理基线备份与连续 WAL 归档段；② Elasticsearch `8.15` SLM 快照仓库与可搜索快照（Frozen Tier）；③ `nebula-ota` 固件全量镜像与差分补丁包；④ 超过 180 天的等保合规 Parquet/Zstd 冷归档文件。跨机房部署时开启 S3 Bucket Versioning + Object Lock（WORM 合规模式），防范勒索软件或误操作删除备份。
- **分布式块存储域（Ceph RBD / CSI 3 副本）**：用于承载 Elasticsearch Warm 节点与无状态服务临时溢出队列（如 `nebula-ingest` 的 `spill_to_disk` 突发缓冲），兼顾跨宿主机快速漂移能力与成本效益。

### 1.2 边缘网关端侧介质保护与写放大抑制

云端备份体系无法弥补端侧存储损坏造成的数据断档。星穹全系工业网关采用截然不同的板载存储介质，必须针对性实施写入保护与寿命监控（所有 SMART/eMMC 磨损指标经 `nebula-ctrl` 定期汇总至云端 Prometheus `9108`）：

- **`NG-410`（16GB eMMC）与 `NG-420`（32GB eMMC）**：受限于消费/工业级 eMMC 约 `3,000` 次擦写寿命（P/E Cycle），严禁将高频 debug 日志或每秒刷盘的 SQLite WAL 直接落盘。固件 `v3.8+` 默认采用 `tmpfs` 内存环形缓冲每 `30s` 批量落盘，且为 OTA 双分区预留 `4GB` 只读空间；特别注意 `NG-410` 固件功能冻结于 `v4.2`（`v4.3` 仅合入安全补丁），当其 eMMC 磨损率（`EXT_CSD_DEVICE_LIFE_TIME_EST_TYP_A`）达到 `80%` 时，`nebula-alert` 将自动派发硬件更换工单。
- **`NG-420 Pro`（128GB 工业级 NVMe）**：专为 72 小时断网缓存与 6 TOPS NPU 边缘推理设计，划分独立 `96GB` 数据分区承载 zstd 压缩环形块文件（采用顺序追加写 Sequential Append 彻底消除随机写放大，WA ≤ `1.15`），剩余 `32GB` 承载系统双根分区与推理模型缓存。
- **`NG-510`（2×256GB NVMe RAID1）与 `NG-520`（2×512GB NVMe RAID1 + TPM 2.0）**：采用 Linux `mdadm` 软件或硬件 RAID1 镜像保护，任意单盘故障自动触发降级告警且不停机；`NG-520` 额外启用 LUKS2 + TPM 2.0 硬件密封全盘加密，即便机架硬盘被物理窃取也无法离线解密车间配置与凭证缓存。

---

## 2. PostgreSQL 16 高可用备份与 PITR 恢复体系

PostgreSQL `16`（端口 `5432`）存储星穹云控全部强一致核心业务表，包括 `nebula_devices`（网关资产与密钥指纹）、`nebula_tenants`（租户与配额）、`nebula_ota_jobs`（固件灰度批次状态机）、`nebula_alert_rules`（告警策略定义）与 `nebula_audit_events`（管理面安全审计）。云端高可用（Patroni 流复制）仅防硬件宕机，绝不能防误删表（`DROP TABLE` / 无 `WHERE` 的 `DELETE`）或版本升级脚本异常，必须建立不可篡改的 `pgBackRest` 持续归档与时间点恢复（PITR）防线。

### 2.1 Patroni 流复制、pgBackRest 物理备份与时间点恢复（PITR）

自 `v4.0` 全面切换至 PostgreSQL `16` 起，`nebula-operator` 默认内置 `pgBackRest 2.52+` Sidecar 接管备份任务，彻底废除 `v3.1`/`v3.4` 时代依赖 CronJob 执行 `pg_dump` 逻辑导出导致长事务锁表与 WAL 暴涨的旧做法。

#### 2.1.1 同步流复制参数与 WAL 连续归档架构

为实现同城双活 `RPO = 0`（单 AZ 断电零数据丢失）且不影响写入延迟，Patroni 集群配置 1 主 + 1 同步备（跨 AZ）+ 1 异步备（兼任备份源），关键参数固化如下：
- `wal_level = logical`（同时满足流复制与未来跨大版本在线逻辑升级需求）、`wal_compression = zstd`（PostgreSQL `16` 原生 zstd WAL 压缩可降低 `55%～65%` 归档带宽与对象存储体积）；
- `max_wal_size = 16GB`、`min_wal_size = 4GB`、`checkpoint_timeout = 15min`、`checkpoint_completion_target = 0.9`，平滑刷盘避免每小时整点 IO 尖峰；
- `archive_mode = on` 且 `archive_command = 'pgbackrest --stanza=nebula-pg16 archive-push %p'`，配合 `pgBackRest` 异步归档队列（`archive-async=y`、`process-max=4`），确保即使在 `nebula-ota` 万台网关并发回写状态产生 `120 MB/s` WAL 洪峰时，本地 `pg_wal` 目录也不会积压打满磁盘。

#### 2.1.2 全量、差异与增量备份轮转策略（3-2-1 原则）

生产环境严格执行「**双仓库（Local NFS/MinIO + 异地 S3 WORM）+ 三级频次**」备份矩阵：
1. **每周日 02:00 执行 Full（全量物理备份）**：从异步备库拉取（`backup-standby=y`），对主库零读取压力，保留最近 `4` 份全量基线（覆盖 28 天连续 PITR 能力）；
2. **每日 02:00 执行 Diff（差异备份）**：仅同步自上次全量备份以来变更的数据页块，100GB 数据库平均耗时 `< 4 分钟`，保留 `14` 天；
3. **每 4 小时执行 Incr（增量备份）+ 实时 WAL 流归档**：任意时刻误操作均可精确恢复至 **故障前 1 秒**（受限于 `archive_timeout = 60s`，最极端跨机房全毁场景下异地 RPO ≤ `60s`）；
4. **块级加密与校验**：所有备份集启用 `repo-cipher-type=aes-256-cbc`（密钥由 KMS/Vault 注入，禁止硬编码在 ConfigMap），并在每次备份结束自动执行页面级 SHA-1 校验和验证，提前拦截静默磁盘位翻转（Bit Rot）。

#### 2.1.3 误操作时间点恢复（PITR）标准化操作流程

当发生运维人员误删租户配置或恶意 SQL 注入篡改数据时，**严禁直接在原主库覆盖恢复**，必须按以下六步在隔离恢复实例（Clone Instance）上执行精准 PITR：
1. **锁定故障时间戳**：查询 `nebula_audit_events` 或 `nebula-apigw` 控制面 `8443` 审计日志，精确定位误操作执行前的安全时间点（例如 `2026-11-18 14:22:10+08`）；
2. **拉起独立恢复 Pod**：通过 `nebula-operator` 创建临时只读恢复实例 `pg-nebula-pitr-verify`，挂载相同 `pgBackRest` S3 仓库；
3. **执行指定时间点回放**：运行 `pgbackrest --stanza=nebula-pg16 --type=time --target="2026-11-18 14:22:10+08" --target-action=promote restore`；
4. **数据完整性抽样核验**：核对恢复库中关键表行数、最新设备心跳与 `nebula_ota_jobs` 事务一致性；
5. **精准回灌或切流切换**：若是局部单租户表误删，使用 `pg_dump --table=... --data-only` 导出受影响子集回灌至生产主库（业务零中断）；若是全局 schema 灾难性损坏，则暂停 `nebula-ctrl` 写入，通过 Patroni 将恢复实例提升为新集群主库；
6. **强制触发全量基线**：主库时间线（Timeline ID）递增后，立即触发一次 `pgbackrest --type=full backup`，封存新时间线恢复起点。

#### 2.1.4 备份链路常见故障与自动化自愈机制

- **WAL 归档阻塞导致 `pg_wal` 磁盘暴涨**：最常见于对象存储凭证过期或跨机房网络中断。必须在 `9108` Prometheus 监控中配置两级告警：当 `pg_stat_archiver_failed_count` 连续 3 分钟增长或 `pg_wal` 目录使用率超过 `70%` 时触发 P1 告警；同时在本地挂载 `50GB` 专用 `pg_wal` 卷并预留 `2GB` 应急占位文件，防止主库因磁盘 `100%` 直接 Panic 宕机。
- **复制槽（Replication Slot）滞留引发主库空间耗尽**：当异步备库或逻辑升级订阅端离线超过 `2 小时`，主库将无法回收 WAL。`v4.1+` 强制配置 `max_slot_wal_keep_size = 32GB`，超限后宁可失效异常备库槽位触发重做，也绝不允许拖垮主库在线交易。

| 数据资产类别 | 所属组件与存储引擎 | 标准端口 | 备份方式与频次 | 保留周期（本地 / 异地 WORM） | 目标 RPO / RTO |
| --- | --- | --- | --- | --- | --- |
| 网关资产与数字孪生 | `nebula-ctrl` → PG16 | `5432` | `pgBackRest` 全量(周)+差异(日)+实时 WAL | 28 天 / 180 天（S3 WORM） | 同城 RPO=0 / 异地 ≤60s；RTO ≤15m |
| 租户权限与 PKI 证书表 | `nebula-iam` → PG16 | `5432` | `pgBackRest` 物理同步 + 每小时逻辑密文快照 | 28 天 / 365 天（合规锁定） | RPO=0；RTO ≤10m |
| 离线根 CA 与 HSM 密钥 | `nebula-iam` → KMS/HSM | `8443` | 3-of-5 Shamir 分片离线加密硬件备份 | 20 年（物理保险柜双人保管） | RPO=0；人工恢复 ≤2h |
| 遥测热数据索引 | `nebula-ingest` → ES 8.15 Hot | `9200` | SLM 每 6 小时增量快照至 S3 | 热盘 14 天 / 快照 90 天 | RPO ≤6h（支持端侧 72h 补传）；RTO ≤30m |
| 遥测温/冷与审计日志 | `nebula-search` → ES 8.15 Warm/Cold | `9200` | SLM 每日快照 + Frozen 可搜索快照 | 温盘 76 天 / 冻盘 365 天 | RPO ≤24h；RTO ≤45m |
| 告警历史与工单记录 | `nebula-alert` → PG16 + ES 8.15 | `5432`/`9200` | 随 PG16 PITR 备份 + ES 每日快照 | 90 天在线 / 3 年冷归档 Parquet | RPO=0（PG）；RTO ≤20m |
| 固件镜像与差分包 | `nebula-ota` → S3/MinIO `EC:4` | `8443` | 跨区域对象存储实时异步复制（CRR） | 永久保留 GA 版本，测试版 90 天 | RPO ≤5m；RTO ≤5m |
| 在线会话与限流状态 | `nebula-apigw` → Redis Sentinel | `6379`/`26379` | 备节点每日 RDB 快照（主节点禁 AOF fsync） | 7 天（临时易失态，可由网关重建） | RPO ≤5m；RTO ≤30s |
| 集群 CRD 与声明配置 | `nebula-operator` → etcd | `2379` | 每 4 小时 `etcdctl snapshot save` + GitOps | 30 天（S3 加密归档） | RPO ≤4h（GitOps 零丢失）；RTO ≤15m |
| `NG-420 Pro` 端侧缓存 | 边缘 128GB NVMe 环形块 | `9443` 上送 | 本地顺序追加写 + 联网断点续传至云端 | 端侧循环覆盖 72 小时 | 单网关断网 72h 零丢点 |
| `NG-510`/`NG-520` 配置 | 边缘 NVMe RAID1 + TPM 2.0 | `8443` 同步 | 变更即同步至 `nebula-ctrl` PG16 配置库 | 保留最近 50 个历史版本快照 | 换机零配置自动拉取，RTO ≤10m |

以下为生产环境 `pgBackRest` 仓库配置校验、受控增量备份以及独立沙箱时间点恢复（PITR）执行脚本：

```bash
#!/usr/bin/env bash
set -euo pipefail

# 1. 声明 pgBackRest 核心参数与 PITR 恢复目标时间点（示例恢复至误操作前 5 秒）
STANZA="nebula-pg16"
TARGET_TIME="2026-11-18 14:22:10+08"
RESTORE_DIR="/var/lib/postgresql/16/pitr_sandbox"

# 2. 检查对象存储双仓库连通性与最近一次全量/差异备份校验和状态
pgbackrest --stanza="${STANZA}" info --output=text
pgbackrest --stanza="${STANZA}" check

# 3. 执行日常差异备份（优先从异步备库拉取以隔离主库 IO 负载）
pgbackrest --stanza="${STANZA}" \
  --type=diff \
  --backup-standby=y \
  --process-max=4 \
  --compress-type=zst \
  --compress-level=3 \
  backup

# 4. 误操作应急演练：清理独立沙箱目录并拉取目标时间点前的基线数据与 WAL
rm -rf "${RESTORE_DIR:?}"/*
pgbackrest --stanza="${STANZA}" \
  --pg1-path="${RESTORE_DIR}" \
  --delta \
  --type=time \
  --target="${TARGET_TIME}" \
  --target-action=promote \
  --recovery-option="port=5439" \
  restore

# 5. 以隔离端口 5439 拉起恢复实例，严禁与生产 5432 端口冲突
sudo -u postgres /usr/lib/postgresql/16/bin/pg_ctl -D "${RESTORE_DIR}" -l "${RESTORE_DIR}/pitr.log" start
sleep 5

# 6. 核验关键业务表在目标时间点的记录数与最新审计流水
psql -h 127.0.0.1 -p 5439 -U postgres -d nebula_core -c "
SELECT count(*) AS active_gateways, max(updated_at) AS last_update FROM nebula_devices;
SELECT id, actor, action, created_at FROM nebula_audit_events ORDER BY created_at DESC LIMIT 5;
"
```

### 2.2 大表分区归档与 WAL 膨胀治理

即便有完善的物理备份，若放任 `nebula_audit_events` 与 `nebula_ota_device_logs` 持续增长至单表上亿行，会导致索引膨胀、`AUTOVACUUM` 拖慢甚至事务 ID 回卷（Transaction ID Wraparound）停机风险。
- **按月声明式范围分区**：`v4.0+` 强制使用 PostgreSQL 原生 `PARTITION BY RANGE (created_at)`，由 `nebula-operator` 的内置定时任务提前 3 个月自动创建未来分区；
- **零锁表卸载冷分区**：对于超过 180 天的历史分区，先执行 `ALTER TABLE nebula_audit_events DETACH PARTITION ... CONCURRENTLY`（不阻塞在线写入），导出为 Zstd 压缩 Parquet 上传至 S3 合规归档桶并校验行数与 SHA-256，确认落桶后再执行 `DROP TABLE` 瞬时释放 NVMe 空间，彻底避免执行耗时数小时的 `DELETE` 产生数十 GB 无效 WAL。

---

## 3. Elasticsearch 8.15 索引治理与跨机房快照

Elasticsearch `8.15`（HTTP `9200` / Transport `9300`）承载 `nebula-ingest` 写入的全量工业遥测明细、网关系统日志与安全事件检索（经由 `nebula-search` 暴露查询）。由于写入量远超 PostgreSQL，若缺乏严格的索引生命周期（ILM）与分片规模治理，集群极易在上线 3 个月后陷入「分片爆炸（Oversharding）」「Heap OOM」与「磁盘 95% 洪水水位全集群只读锁定」三大经典瘫痪态。

### 3.1 ILM 热温冷冻生命周期、SLM 快照与索引重建

星穹云控 `v4.2+` 强制采用 **Data Stream（数据流）+ 四层 ILM（Hot → Warm → Cold → Frozen/Delete）+ SLM（Snapshot Lifecycle Management）** 架构，实现写入成本、检索性能与三年审计留存的帕累托最优。

#### 3.1.1 Hot / Warm / Cold / Frozen 四层存储分层参数

每条数据流按租户或业务域拆分（如 `ds-nebula-telemetry`、`ds-nebula-gwlogs`、`ds-nebula-security`），禁止按单台网关创建独立索引：
1. **Hot 层（本地 NVMe，保留 14 天）**：承接 `nebula-ingest` 实时写入与高频看板查询。Rollover 触发条件严格设为 **`max_primary_shard_size: 40gb` 或 `max_age: 1d`**（先到者触发），单主分片大小始终锁定在 `25GB～45GB` 黄金区间；`refresh_interval` 调优至 `5s`（默认 `1s` 会造成大量微段合并开销，调至 `5s` 可提升写入吞吐 `35%`）；副本数 `number_of_replicas = 1` 且跨可用区分布（`cluster.routing.allocation.awareness.attributes: zone`）。
2. **Warm 层（大容量 SSD / Ceph RBD，保留第 15～90 天）**：只读不再写入。进入 Warm 层时自动执行 `forcemerge(max_num_segments: 1)` 合并 Lucene 段释放 20%～30% 堆内存占用，并将索引切为 `best_compression`（DEFLATE/zstd）压缩；对于低频回溯的日志数据流可将副本数降至 `1`（若业务容忍短暂重构）或保持 `1` 配合跨 AZ 感知。
3. **Cold 层（对象存储可搜索快照或高密 HDD，保留第 91～180 天）**：通过 `searchable_snapshot` 挂载 S3 快照，仅在本地节点保留精简索引元数据，存储成本较 Hot NVMe 降低 `78%`，单次查询延迟约 `1.5s～4s`。
4. **Frozen / Delete 层（第 181～1095 天）**：满足等保 2.0 至少 180 天、能源行业 3 年留存要求的审计数据流挂入 Frozen 节点，超期后由 ILM 校验已完成 SLM 最终快照才允许执行 `delete` 阶段。

#### 3.1.2 SLM 自动化增量快照与跨机房容灾恢复

Elasticsearch 副本（Replica）仅解决单节点硬件故障，无法防止误删索引（`DELETE /ds-nebula-*`）或双 AZ 同时断电。`SLM` 利用对象存储的段级去重（Segment-level Incremental Snapshot）实现极低带宽开销的持续备份：
- **高频快照策略**：对核心遥测与安全审计数据流每 `6 小时` 执行一次增量快照，由于 Lucene 段文件不可变，每次仅上传新增与新合并的段文件，平均增量体积不足全量的 `8%`；
- **跨机房异地同步**：主中心 S3 仓库开启对象存储层异步跨区复制（CRR）至异地灾备中心只读桶，备中心 ES 集群以 `readonly: true` 挂载同一仓库，灾难切换时 `10 分钟` 内即可挂载最近可搜索快照恢复历史检索。

#### 3.1.3 分片爆炸整治与无停机 Reindex 迁移规范

在部分从 `v3.1`（ES 7.17）或 `v3.6`（ES 8.6）升级上来的老集群中，常见遗留问题包括「按天建索引但每天仅 200MB 导致单节点承载 1,500+ 小分片」或「Mapping 字段数超过 `1000` 触发 `total_fields.limit` 写入拒绝」。整治必须遵循无停机蓝绿重建规程：
1. 在 `nebula-search` 中始终通过别名或 Data Stream 名查询，严禁硬编码具体物理索引名；
2. 调整新索引模板关闭动态全字段映射（对用户自定义非检索扩展标签启用 `flattened` 类型或 `enabled: false`），将主分片数重新核算为 `ceil(日均主数据量GB / 35)`；
3. 使用 `_reindex?slices=auto&requests_per_second=5000` 限速异步回填历史数据，避免重建抢占在线 `nebula-ingest` 写入线程池（`write` 队列上限默认 `10000`，严禁调过大导致 OOM）。

#### 3.1.4 跨版本升级（ES 7.17 至 ES 8.15）快照兼容陷阱

从 `v3.1`/`v3.4`（Elasticsearch 7.17）升级至 `v4.2`/`v4.3`（Elasticsearch `8.15`）存在不可逆的 Lucene 主版本跨度约束：ES `8.x` 可直接读取 ES `7.x` 创建的索引，但 **ES `7.x` 历史索引若早于 7.17（如 6.x 遗留）则无法在 ES 8.15 启动时加载**。因此在 `v3.8` 跳板阶段，必须先运行 Upgrade Assistant 清理所有 `_type` 遗留映射并对旧索引执行 `_reindex` 重写至 7.17/8.11 格式，再执行 SLM 全量快照验证，随后方可滚动升级至 `8.15`。

| 数据流 / 索引类别 | 写入源组件 | Hot 滚动阈值 | Warm / Cold / Frozen 保留 | 主分片与副本策略 | 历史版本（v3.1～v4.3）结构演进与迁移注意 |
| --- | --- | --- | --- | --- | --- |
| `ds-nebula-telemetry` | `nebula-ingest` | `40GB` 或 `1d` | Warm 76d / Cold 90d / 删 180d | 6 主 1 副（跨 AZ 感知） | `v3.1` 按日固定索引；`v4.0` 起切为 Data Stream + TSDS 时序压缩省空间 62% |
| `ds-nebula-gwlogs` | `nebula-ingest` | `35GB` 或 `1d` | Warm 45d / Frozen 135d / 删 180d | 4 主 1 副 | `v4.1` 起强制 JSON 结构化字段，`raw_msg` 禁用 `doc_values` 降磁盘 28% |
| `ds-nebula-security` | `nebula-iam` / `apigw` | `20GB` 或 `7d` | Warm 90d / Frozen 995d（3年） | 2 主 1 副（WORM 快照） | `v3.8` 新增 `NG-520` TPM 2.0 硬件证明审计字段；满足等保三级强制留存 |
| `ds-nebula-alerts` | `nebula-alert` | `20GB` 或 `7d` | Warm 180d / Frozen 915d | 2 主 1 副 | `v4.2` 新增 `dedup_fingerprint` 字段支撑告警风暴收敛聚合检索 |
| `ds-nebula-ota-audit` | `nebula-ota` | `15GB` 或 `30d` | Warm 365d / Frozen 730d | 1 主 1 副 | 记录 `NG-410`～`NG-520` 差分包校验哈希与回滚原因；`v3.6` 独立建流 |
| `ds-nebula-replay` | `nebula-ingest` | `40GB` 或 `1d` | 与 telemetry 合并归档 90d | 4 主 1 副 | `v4.2` 新增独立通道隔离 `NG-420 Pro` 72h 断网补传乱序时间戳写入 |
| `ds-nebula-netflow` | `NG-510` / `NG-520` | `50GB` 或 `1d` | Warm 30d / 删 60d | 8 主 1 副 | 仅汇聚网关开启 NetFlow/IPFIX 采集；`refresh_interval` 建议放宽至 `15s` |
| `v3.1` 遗留索引 | ES 7.17 | 按天固定索引 | 手工 Curator 脚本清理 | 单节点常超 1,000 小分片 | EOL 版本；须经 `v3.8` 执行 `_reindex` 去 `_type` 映射后才可升至 ES 8.15 |
| `v3.6` 遗留索引 | ES 8.6 | `50GB` 或 `1d` | 仅 Hot/Warm 两层 | 无 Frozen 可搜索快照 | 升级至 `v4.3` ES 8.15 时可直接在线滚动，推荐顺势开启 `best_compression` |
| `v4.0` 索引规范 | ES 8.13 | `40GB` 或 `1d` | Hot/Warm/Cold 三层 | 引入 `flattened` 防字段爆炸 | 解决多租户自定义点位标签超 `1000` 字段触发写入拒绝的历史顽疾 |
| `v4.3` 索引规范 (GA) | ES 8.15 (`9200`) | `40GB` 或 `1d` | Hot/Warm/Cold/Frozen 四层 | 全面开启 TSDS + zstd 编解码 | 相比 `v4.0` 同等 EPS 下磁盘占用再降 `22%`，查询 P95 提速 `30%` |

以下为在 Elasticsearch `8.15`（`9200`）上自动下发四层 ILM 策略与 SLM 增量快照策略的运维脚本：

```bash
#!/usr/bin/env bash
set -euo pipefail

# 1. 定义 ES 8.15 管理端点与认证凭据（仅允许内网堡垒机或 nebula-operator 执行）
ES_URL="https://es-coord.nebula-system.svc:9200"
ES_AUTH="elastic:${ES_ADMIN_PASSWORD}"

# 2. 创建遥测数据流四层 ILM 策略（Hot 40GB/1d 滚动 -> Warm 段合并 -> Cold 可搜索快照 -> 180d 清理）
curl -sfk -u "${ES_AUTH}" -X PUT "${ES_URL}/_ilm/policy/nebula-telemetry-ilm-v43" \
  -H "Content-Type: application/json" -d '{
  "policy": {
    "phases": {
      "hot": {
        "min_age": "0ms",
        "actions": {
          "rollover": { "max_primary_shard_size": "40gb", "max_age": "1d" },
          "set_priority": { "priority": 100 }
        }
      },
      "warm": {
        "min_age": "14d",
        "actions": {
          "forcemerge": { "max_num_segments": 1 },
          "readonly": {},
          "set_priority": { "priority": 50 }
        }
      },
      "cold": {
        "min_age": "90d",
        "actions": {
          "searchable_snapshot": { "snapshot_repository": "nebula-s3-repo" },
          "set_priority": { "priority": 20 }
        }
      },
      "delete": {
        "min_age": "180d",
        "actions": { "delete": { "delete_searchable_snapshot": true } }
      }
    }
  }
}'

# 3. 创建 SLM 每 6 小时自动增量快照策略（保留最近 120 份，最长 30 天）
curl -sfk -u "${ES_AUTH}" -X PUT "${ES_URL}/_slm/policy/nebula-slm-6h" \
  -H "Content-Type: application/json" -d '{
  "schedule": "0 15 0/6 * * ?",
  "name": "<nebula-snap-{now/h}>",
  "repository": "nebula-s3-repo",
  "config": {
    "indices": ["ds-nebula-telemetry", "ds-nebula-security", "ds-nebula-alerts"],
    "include_global_state": true
  },
  "retention": {
    "expire_after": "30d",
    "min_count": 20,
    "max_count": 120
  }
}'

# 4. 立即触发一次基线快照并轮询校验状态，防止配置错误留到夜间才暴露
curl -sfk -u "${ES_AUTH}" -X POST "${ES_URL}/_slm/policy/nebula-slm-6h/_execute"
curl -sfk -u "${ES_AUTH}" "${ES_URL}/_slm/stats?pretty" | grep -E "snapshots_taken|snapshots_failed"
```

---

## 4. Redis Sentinel 持久化、对象存储与密钥托管

除 PG16 与 ES 8.15 外，Redis Sentinel（`6379`/`26379`）与 S3/MinIO 对象存储构成了云控平台的热状态与冷资产底座，任何一环配置失当都会引发隐性数据风险或性能悬崖。

### 4.1 Redis RDB/AOF 权衡与 MinIO/S3 纠删码配置

#### 4.1.1 Redis Sentinel 主备持久化分离与淘汰策略

在星穹云控中，Redis Sentinel（`6379`/`26379`）主要存储三类热数据：① 网关在线状态表（`nebula:presence:*`）；② 租户限流滑动窗口；③ `nebula-alert` 滑动规则中间态与去重指纹。其持久化策略须明确区分主备职责：
- **主节点关闭磁盘 AOF `always` 刷盘，仅在从节点开启 RDB 定时快照（`save 900 1`、`save 300 1000`）**：避免主节点在 10 万台网关重连风暴时因 `BGSAVE` Fork 引发内存页写时复制（Copy-on-Write）延迟飙升；
- **严禁使用 `maxmemory-policy allkeys-lru` 混放告警状态与缓存**：生产强制采用 `volatile-lru` 并为所有临时会话键显式设置 TTL（心跳 TTL = `90s`），对告警沉默规则与分布式锁不设过期淘汰，防止内存紧张时误逐锁键导致告警风暴。

#### 4.1.2 MinIO/S3 纠删码拓扑与 WORM 防勒索锁定

私有化部署 MinIO 集群至少配置 `4 节点 × 4 块 8TB 企业级 HDD/SSD`（总计 16 盘），采用标准 `EC:4` 纠删码（允许同时损坏任意 `4` 块盘或整 `1` 台存储节点不丢数据、读写不中断），并为备份桶启用 `Object Lock (Compliance Mode)` 锁定期 30 天，即使管理员账号泄露也无法提前物理清除备份集。备份加密主密钥统一由 KMS/HSM 托管并按年度轮转，严禁与备份对象存放在同一块存储卷内。

```yaml
# 1. 星穹云控 Redis Sentinel 持久化与内存安全基线（v4.3 生产配置片段）
redis:
  port: 6379
  sentinelPort: 26379
  quorum: 2
  downAfterMilliseconds: 5000
  failoverTimeout: 15000
  # 2. 主节点禁开高频 AOF 避免 Fork 毛刺，由从节点异步落盘 RDB 快照
  masterConfig:
    save: '""'
    appendonly: "no"
    maxmemory: "12gb"
    maxmemory-policy: "volatile-lru"
    repl-backlog-size: "512mb"
    client-output-buffer-limit: "replica 1gb 512mb 60"
  replicaConfig:
    save: '"900 1 300 1000"'
    appendonly: "yes"
    appendfsync: "everysec"
    auto-aof-rewrite-percentage: 100
    auto-aof-rewrite-min-size: "256mb"

# 3. 私有化 MinIO 备份仓库纠删码与 WORM 防勒索锁定策略
objectStorage:
  endpoint: "https://s3-backup.internal.nebulacloud.local:9000"
  erasureSetParity: "EC:4"
  buckets:
    - name: "nebula-pg16-backups"
      versioning: true
      objectLockMode: "COMPLIANCE"
      retainDays: 30
    - name: "nebula-es815-snapshots"
      versioning: true
      objectLockMode: "GOVERNANCE"
      retainDays: 30
    - name: "nebula-compliance-archive"
      versioning: true
      objectLockMode: "COMPLIANCE"
      retainDays: 1095
```

---

## 5. 合规归档治理、容灾演练与恢复验收

「未经验证的备份等同于没有备份」。工业客户在通过等保 2.0 测评或经历真实存储阵列控制器烧毁时，暴露出最多的问题不是「没做备份」，而是「加密密钥丢失」「WAL 断链导致 PITR 失败」或「恢复耗时超出生产窗口 4 倍」。

### 5.1 季度沙箱恢复演练与端到端数据一致性核验

#### 5.1.1 隔离恢复沙箱架构与四项硬性验收指标

星穹云控要求所有生产集群每季度至少执行一次**全自动无感沙箱恢复演练**（在独立隔离命名空间 `nebula-dr-drill` 中拉起全套 PG16 + ES 8.15 恢复实例，不触碰线上任何端口与数据），并输出带数字签名的《容灾恢复验收报告》存档备查。

演练强制验收四项硬指标：
1. **RTO 实测达标**：PostgreSQL `16` 从 S3 仓库恢复 100GB 基线 + 24 小时 WAL 回放总耗时 `≤ 15 分钟`；Elasticsearch `8.15` 挂载最近 SLM 可搜索快照恢复 `nebula-search` 可查状态耗时 `≤ 30 分钟`；
2. **跨库引用一致性**：校验 PG16 中处于活跃状态的 `nebula_devices` 集合与 ES 8.15 最近 1 小时遥测聚合设备集合交叉比对，孤儿设备偏差率 `< 0.1%`；
3. **WORM 不可删验证**：尝试使用普通备份账号执行 `DeleteObject` 删除 30 天锁定期内的归档段，必须返回 `403 AccessDenied`；
4. **演练环境自动销毁**：验收通过并回写指标至 Prometheus `9108`（`nebula_dr_drill_last_success_timestamp`）后自动清理临时 PVC，防止演练沙箱遗留浪费存储配额。

#### 5.1.2 自动化沙箱演练脚本与等保审计存证

以下脚本由运维平台按季度触发，驱动 `nebula-operator` 自动完成隔离恢复、校验和比对与 RTO 计时存证：

```bash
#!/usr/bin/env bash
set -euo pipefail

# 1. 季度容灾沙箱自动演练入口：核验 PG16 PITR、ES 8.15 快照与 S3 WORM 防篡改
DR_NS="nebula-dr-drill"
START_TS="$(date +%s)"
kubectl create namespace "${DR_NS}" --dry-run=client -o yaml | kubectl apply -f -

# 2. 触发 nebula-operator 拉起隔离 PITR 恢复任务（恢复至当前时间前 10 分钟）
TARGET_ISO="$(date -u -d '10 minutes ago' '+%Y-%m-%d %H:%M:%S+00')"
kubectl -n "${DR_NS}" apply -f - <<EOF
apiVersion: cloud.nebulagate.io/v1beta2
kind: NebulaRecoveryDrill
metadata:
  name: dr-drill-$(date +%Y%m%d)
spec:
  sourceCluster: nebula-prod-cn-east
  pgTargetTime: "${TARGET_ISO}"
  esSnapshotPolicy: "nebula-slm-6h"
  verifyWormLock: true
  autoCleanupAfterMinutes: 60
EOF

# 3. 等待沙箱恢复与一致性探针全部就绪（超时上限 30 分钟）
kubectl -n "${DR_NS}" wait --for=condition=Verified nebularecoverydrill/dr-drill-$(date +%Y%m%d) --timeout=30m

# 4. 计算实际 RTO 耗时并向运维审计输出合规摘要
END_TS="$(date +%s)"
RTO_SEC="$((END_TS - START_TS))"
echo "[PASS] Quarterly DR sandbox verified. Measured end-to-end RTO: ${RTO_SEC}s (target <= 1800s)."
kubectl -n "${DR_NS}" get nebularecoverydrill/dr-drill-$(date +%Y%m%d) -o jsonpath='{.status.checksumReport}{"\n"}'
```
