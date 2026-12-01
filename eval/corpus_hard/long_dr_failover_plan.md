# 两地三中心容灾演练与 RPO/RTO 切换执行方案

> 适用平台：星穹云控平台（NebulaCloud `v3.1`–`v4.3`）与星穹工业网关（NebulaGate `NG-410` / `NG-420` / `NG-420 Pro` / `NG-510` / `NG-520`）  
> 文档编号：`NC-DR-SOP-2026-043`  
> 密级：内部受控（运维与架构委员会审定）  
> 适用范围：生产环境同城双活、异地冷/热备灾备切换、季度无损容灾演练及边缘断网续传回切

## 1. 两地三中心总体拓扑与 SLA 指标体系

星穹云控平台（NebulaCloud）承载大规模工业现场网关接入、控制指令下发、时序与全文检索以及告警联动。为满足制造、电力与轨交行业对业务连续性的严格要求，生产集群采用**两地三中心（2 Regions / 3 Availability Centers）**架构部署：主生产中心（AZ-A，华东上海主园区）、同城容灾中心（AZ-B，华东上海嘉定园区，裸纤 RTT ≤ 1.8 ms）以及异地灾备中心（AZ-C，华南深圳园区，专线 RTT ≈ 26 ms）。

### 1.1 中心角色划分与流量调度路径

控制面与数据面在不同故障域下采取分层容灾策略。主生产中心 AZ-A 与同城中心 AZ-B 组成同城双活接入层与准实时数据同步层；异地中心 AZ-C 承担地域级灾难兜底与离线审计归档职责。所有边缘网关（`NG-410` 至 `NG-520`）在注册入网时，通过 `nebula-ctrl`（HTTPS `8443`）下发包含三中心优先级的引导拓扑表，并在本地持久化至少两套独立的 WireGuard（UDP `51820`）或专线回源隧道。

#### 1.1.1 南北向入口与全局负载均衡（GSLB）

外部 OpenAPI（`443`/`8080`）与管理面流量经由 GSLB 智能解析后进入 `nebula-apigw`。在常态下，AZ-A 与 AZ-B 按 `70% : 30%` 权重分担只读查询与 `nebula-search`（Elasticsearch 8.15 `9200`）请求；涉及配置写操作（`nebula-ctrl`、`nebula-iam`、`nebula-ota`）则统一经由内网 VIP 路由至主库所在的 AZ-A。城域网出口层启用 BGP（TCP `179`）Anycast 宣告，单中心链路中断时可在 6 秒内收敛；接入汇聚网关 `NG-510` 与 `NG-520` 在本地变电站或工厂机房侧支持 VRRP（IP 协议号 `112`）主备抢占，保障边缘侧双上联在 1.5 秒内完成网关漂移。

#### 1.1.2 边缘网关长连接与多活收敛策略

边缘侧设备分别通过 MQTT/TLS（`8883`）上报高频遥测并经由 gRPC（`9443`）维持控制通道。不同型号网关受限于硬件资源，其多中心重连退避与本地断网缓存能力存在显著差异：

- `NG-410`（双核 ARM64，2GB RAM，16GB eMMC，2×GE+1×RS485，12W DC 24V，-30~65℃，固件最高支持至 `v4.2`，`v4.3` 仅提供安全补丁）：因 eMMC 耐久度限制，默认关闭全量 WAL 落盘，断网环形缓冲区上限为 4 小时（约 256MB），切中心时要求 `nebula-ingest` 在 180 秒内完成证书会话复用。
- `NG-420`（四核 ARM64，4GB RAM，32GB eMMC，4×GE+2×RS485+1×CAN，可选 4G，支持 `v3.1`..`v4.3`）：支持双路心跳探测与 12 小时断网缓存；当主有线链路中断时自动拉起 4G 模块通过 WireGuard（`51820`）回连 AZ-B。
- `NG-420 Pro`（八核 ARM64 + 6 TOPS NPU，8GB RAM，128GB NVMe，4×GE+2×2.5G SFP+双 5G/LTE，双路 DC 24V 35W，支持 `v3.6`..`v4.3`）：内置 72 小时工业级 NVMe 断网缓存，可在异地切换期间继续在本地执行 NPU 异常推理并缓存结构化告警。
- `NG-510`（1U 机架 x86_64 8核，16GB ECC，2×256GB NVMe RAID1，8×GE+4×10G SFP+，12 Gbps 吞吐，双路 150W 冗余，支持 `v3.1`..`v4.3`）与 `NG-520`（2U 机架 x86_64 16核，32GB ECC，2×512GB NVMe RAID1+TPM 2.0，8×GE+8×10G SFP++2×25G SFP28，40 Gbps 吞吐，双路 300W 热插拔，支持 `v3.8`..`v4.3`）：部署于厂区核心汇聚机房，支持 BGP（`179`）多宿直连与 VRRP（IP proto `112`）毫秒级倒换，并在本地以 Raft 组缓存下挂数百台子网关的控制指令队列。

### 1.2 分级故障域 RPO/RTO 目标矩阵

为避免演练验收标准模糊，星穹平台按组件状态类型（强一致元数据、流式遥测、倒排索引、内存会话、固件制品）定义精确的 RPO 与 RTO 契约。注意：`v3.1`（LTS 已于 2025-12-31 EOL）集群不再纳入自动仲裁白名单，须先升级至 `v3.8` 及以上或当前 GA 版本 `v4.3` 方可启用一键异地编排。

| 组件 / 数据层 | 服务端口与协议 | 故障场景分级 | 同城切换 RPO | 同城切换 RTO | 异地切换 RPO | 异地切换 RTO | 核心同步机制与一致性保障 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `nebula-ctrl` 元数据（PG16） | TCP `5432` / HTTPS `8443` | 机房级 / 地域级 | `0 s`（强同步） | `≤ 45 s` | `≤ 15 s` | `≤ 12 min` | 同城 `synchronous_commit=remote_apply`，异地异步流复制+WAL 归档 |
| `nebula-iam` 认证鉴权库（PG16） | TCP `5432` / HTTPS `8443` | 机房级 / 地域级 | `0 s` | `≤ 30 s` | `≤ 10 s` | `≤ 8 min` | 同城 Patroni 强同步，异地按 5 秒窗口增量刷盘+只读降级缓存 |
| `nebula-apigw` 路由与限流态 | HTTPS `443` / `8080` | 单节点 / 机房级 | `0 s`（无状态） | `≤ 15 s` | `0 s` | `≤ 3 min` | CRD 声明式同步至三中心，GSLB + BGP `179` 自动摘除 |
| `nebula-ingest` 边缘接入层 | MQTT `8883` / gRPC `9443` | 机房级 / 地域级 | `≤ 2 s` | `≤ 60 s` | `≤ 30 s` | `≤ 10 min` | 客户端退避重连 + 边缘 NVMe/eMMC 断点续传补齐 |
| `nebula-search` 检索引擎（ES 8.15） | HTTP/TLS `9200` | 机房级 / 地域级 | `≤ 5 s` | `≤ 90 s` | `≤ 60 s` | `≤ 18 min` | 同城 CCR 跨集群实时复制，异地 1 分钟增量快照+CCR 追平 |
| `nebula-alert` 规则与抑制态 | HTTPS `8443` / Metrics `9108` | 机房级 / 地域级 | `≤ 3 s` | `≤ 45 s` | `≤ 30 s` | `≤ 8 min` | 规则存 PG16，告警抑制窗口存 Redis Sentinel（`6379`/`26379`） |
| Redis Sentinel 会话与缓存 | TCP `6379` / `26379` | 机房级 / 地域级 | `≤ 1 s` | `≤ 25 s` | `≤ 30 s` | `≤ 5 min` | 同城 3 节点主从 + 3 仲裁哨兵，异地独立集群按需预热 |
| `nebula-ota` 固件与签名仓库 | HTTPS `8443` / S3 | 机房级 / 地域级 | `0 s`（双写校验） | `≤ 60 s` | `≤ 5 min` | `≤ 15 min` | 对象存储跨区双向复制 + SHA-256 与 TPM 2.0 验签清单同步 |
| `nebula-operator` 编排控制器 | Metrics `9108` / K8s API | 机房级 / 地域级 | `0 s` | `≤ 40 s` | `≤ 60 s` | `≤ 10 min` | 基于 Kubernetes Lease 选主，异地默认 `Standby` 经触发转 `Active` |
| 边缘汇聚 `NG-510`/`NG-520` 网关组 | VRRP `112` / BGP `179` / WG `51820` | 厂区上联断纤 | `0 s`（本地缓存） | `≤ 1.5 s` | `0 s` | `≤ 15 s` | VRRP 主备抢占 + WireGuard 备用隧道自动切换至 AZ-B/AZ-C |

## 2. 有状态数据层同步与防脑裂机制

两地三中心切换成败的核心在于**杜绝脑裂（Split-Brain）**与**保证提交边界可回溯**。本节详细阐述 PostgreSQL 16、Elasticsearch 8.15、Redis Sentinel 与控制面仲裁器在同城与异地链路抖动时的状态机流转、参数基线及人工干预门槛。

### 2.1 PostgreSQL 16 跨中心流复制与仲裁选主深度设计

星穹平台的配置元数据、租户权限、网关数字孪生目录及告警规则统一存储在 PostgreSQL 16（端口 `5432`）集群中。主中心 AZ-A 部署 1 主 1 从，同城中心 AZ-B 部署 1 个同步从库与 1 个异步只读从库，异地中心 AZ-C 部署 1 个级联异步灾备库，另在独立第三仲裁点（阿里云/自建独立 VPC 轻量仲裁机房）部署 1 个 etcd 见证节点，构成 `2 + 2 + 1` 的 5 节点 etcd 共识环。此设计使得任一单中心（AZ-A 或 AZ-B）整体断电或光纤挖断时，剩余存活节点仍持有 `3/5` 多数派法定票数，无需人工强行破环即可触发 Patroni 自动提升。

#### 2.1.1 同城强同步与降级防阻塞（Dynamic Synchronous Standby）

在标准模式下，PG16 主库配置 `synchronous_commit = remote_apply` 且 `synchronous_standby_names = 'FIRST 1 (pg_azb_sync1, pg_aza_sync2)'`。这一写法兼具数据零丢失与高可用双重优势：正常运行时，同城 AZ-B 的 `pg_azb_sync1` 优先确认事务回放，确保 AZ-A 整体毁灭时 RPO 严格等于 `0`；一旦同城裸纤发生瞬时中断导致 `pg_azb_sync1` 失联，Patroni 在 `loop_wait = 5s` 探测窗口后不会导致主库写入永久挂起，而是由同园区 `pg_aza_sync2` 顶替同步确认位，同时向 `nebula-alert`（`9108` 采集指标 `pg_replication_sync_degraded == 1`）触发 P1 级告警。

需要注意的是，若在 `v3.6` 之前旧版集群中直接配置了单一静态同步备库，跨机房光缆中断会造成 `nebula-ctrl`（`8443`）全部设备心跳写入阻塞并在 30 秒内拖垮连接池。自 NebulaCloud `v4.0` 起，平台内置的 `nebula-operator` 会自动巡检 Patroni `synchronous_mode_strict` 标记：在两地三中心生产拓扑中强制设为 `false`，并配合 `maximum_lag_on_failover: 1048576`（1 MB）与 `maximum_lag_on_syncnode: 65536`（64 KB）限制，既防止主库假死，又阻止滞后过大的从库被错误提升。此外，在每次季度演练前，必须核查 `wal_keep_size = 32GB` 以及 `max_slot_wal_keep_size = 64GB`，防止异地 AZ-C 灾备库在长时演练期间因主库回收 WAL 段而被迫全量 `pg_basebackup` 重建。

在 `v4.2` 与 `v4.3` 版本中，PG16 进一步启用了逻辑复制槽同步（`sync_replication_slots = on`）与增量备份校验（`pg_verifybackup`）。当主库从 AZ-A 切往 AZ-B 后，下游 `nebula-search` 的 CDC 增量同步管道无需重置位点，可直接在新主库上续读逻辑复制槽，将切换后的元数据索引追平时间从 `v3.8` 的 6 分钟压缩至 25 秒以内。对于仍运行 `v3.4` 或 `v3.6` 的遗留现场分控节点，则必须在切换后手工执行 `nebula-ctrl-cli cdc resync --since-lsn` 补齐缺失事件。

#### 2.1.2 异地灾备提升与 STONITH 栅栏隔离

当华东地区发生双中心不可用的地域级灾难，或执行年度异地真切演练时，异地中心 AZ-C 无法依赖 etcd 多数派自动选主（AZ-C 本身仅持有 0 或 1 票仲裁权）。此时必须执行**显式人工授权的带外栅栏隔离（STONITH）**流程：首先由灾备总指挥在带外管理网（OOB）或云侧安全组切断 AZ-A 与 AZ-B 的出口 BGP（`179`）宣告，并将两中心的 `nebula-apigw` 与 `nebula-ingest` 入口全部置为维护拒绝态，确保旧主库不再接收任何新写入；其次校验 AZ-C 级联备库的最新 WAL 重放时间戳 `pg_last_xact_replay_timestamp()` 与对象存储 WAL 归档目录的最新分片，确认 RPO 偏差在业务容忍阈值（`≤ 15 s`）内；最后执行 Patroni 强制提升命令将 AZ-C 设为新独立主集群，并自动生成新的 PostgreSQL Timeline（例如从 `TLI=4` 递增至 `TLI=5`）。

为避免旧主中心恢复供电后因残留进程向共享存储或边缘网关反向同步导致数据污染，NebulaCloud `v4.1+` 引入了**纪元令牌（Cluster Epoch Fence Token）**机制。每次跨地域提升时，`nebula-ctrl` 会将单调递增的 `cluster_epoch` 写入新主库并随 gRPC（`9443`）与 MQTT（`8883`）控制报文下发至所有网关。旧中心哪怕意外复活，其持有的旧 `cluster_epoch` 也会被边缘 `NG-420 Pro`、`NG-510`、`NG-520` 乃至 `NG-410`（`v4.2` 及以上固件）直接拒绝，从而在通信协议层面彻底封堵双主脑裂。

#### 2.1.3 PG16 容灾核心配置与 Patroni 仲裁清单

以下为 NebulaCloud `v4.3` 标准生产环境 Patroni 与 PostgreSQL 16 跨中心容灾配置片段，实际部署时由 `nebula-operator` 渲染注入并受 GitOps 审计追踪：

```yaml
# ==============================================================================
# NebulaCloud v4.3 PostgreSQL 16 两地三中心 Patroni 容灾配置模板
# 严禁在生产演练外手工将 synchronous_mode_strict 设为 true
# ==============================================================================
scope: nebula-pg16-prod
namespace: /nebula-dr/
name: pg-aza-node01

# 1. 三中心 5 节点 etcd 共识仲裁配置（AZ-A:2 + AZ-B:2 + Witness:1）
etcd3:
  hosts:
    - 10.10.1.11:2379
    - 10.10.1.12:2379
    - 10.20.1.11:2379
    - 10.20.1.12:2379
    - 10.99.1.10:2379
  protocol: https
  cacert: /etc/nebula/pki/etcd-ca.crt
  cert: /etc/nebula/pki/etcd-client.crt
  key: /etc/nebula/pki/etcd-client.key

# 2. 动态全局容灾策略与防脑裂 TTL 参数
bootstrap:
  dcs:
    ttl: 20
    loop_wait: 5
    retry_timeout: 10
    maximum_lag_on_failover: 1048576
    maximum_lag_on_syncnode: 65536
    synchronous_mode: true
    synchronous_mode_strict: false
    synchronous_node_count: 1
    postgresql:
      use_pg_rewind: true
      use_slots: true
      parameters:
        # 3. 强同步与 WAL 归档留存基线（支持异地 4 小时断链免重建）
        wal_level: logical
        synchronous_commit: remote_apply
        max_wal_senders: 16
        max_replication_slots: 16
        wal_keep_size: 32GB
        max_slot_wal_keep_size: 64GB
        archive_mode: "on"
        archive_timeout: 15s
        archive_command: "pgbackrest --stanza=nebula-prod archive-push %p"
        hot_standby_feedback: "on"
        # 4. 避免长查询阻塞同城备库 WAL 回放导致 RPO 漂移
        max_standby_streaming_delay: 15s
        max_standby_archive_delay: 30s
        sync_replication_slots: "on"

# 5. 本节点标签：用于限制异地节点在自动选主期不参与无授权抢占
tags:
  nofailover: false
  noloadbalance: false
  clonefrom: false
  nosync: false
  zone: az-a
```

#### 2.1.4 `pg_rewind` 快速回切与时间线冲突处理

容灾切换后的回切阶段是生产事故高发区。当原主中心 AZ-A 修复并重新接入内网后，由于故障瞬间主库可能存在已写入本地 WAL 但尚未传至 AZ-B 的孤立脏页，直接以流复制挂载会触发 `requested WAL segment has already been removed` 或时间线分叉报错。因此回切前置必须启用 `data_checksums = on` 与 `wal_log_hints = on`，并通过 `pg_rewind` 自动比对新旧时间线分叉点回滚差异块。

若在异地真切场景下 AZ-C 已独立运行超过 12 小时且写入量超过 80 GB，则不再建议使用 `pg_rewind`，而应通过专线拉取 AZ-C 的 `pgbackrest` 增量基线在 AZ-A 重建为级联同步从库，待延迟收敛至 `< 512 KB` 后执行计划内平滑切换（Switchover）。整个平滑切换过程中，`nebula-ctrl` 的连接池（PgBouncer）执行 `PAUSE` 挂起新事务 3–5 秒，业务侧仅表现为瞬时延迟毛刺而无任何报错断开。

在实际回切操作中，DBA 需按严格顺序核查 PgBouncer 与 Patroni 状态联动：首先通过 `psql -p 6432 pgbouncer -c "SHOW POOLS"` 确认 `cl_waiting` 归零且无超长未提交事务卡住快照；其次通过 Patroni REST API（`8008/patroni`）确认目标新主库 `timeline` 与 `xlog.replayed_location` 已完全追平；随后触发 `PAUSE nebula_ctrl_db`、`patronictl switchover`、`RELOAD` 更新连接池指向新主 VIP，并立刻执行 `RESUME nebula_ctrl_db`。若出现 `pg_rewind` 因旧主缺失历史 WAL 段报错退出，应直接配置 `restore_command` 指向同城对象存储 `pgbackrest archive-get %f "%p"` 自动补齐分叉点前的增量日志，切勿手工清理 `pg_wal` 目录或强行调用 `pg_resetwal` 破坏事务一致性。

### 2.2 Elasticsearch 8.15 跨集群复制（CCR）与 Redis Sentinel 容灾

除关系型元数据外，星穹平台的高并发设备日志、事件审计与全文检索由 `nebula-search` 驱动的 Elasticsearch 8.15（端口 `9200`）集群承载；实时会话令牌、限流计数器与告警收敛静默窗则存储在 Redis Sentinel（数据端口 `6379`，哨兵端口 `26379`）集群中。这两类中间件的同步语义与故障恢复策略与 PG16 存在本质区别，必须独立建表并严密监控追平位点。

#### 2.2.1 Elasticsearch 8.15 同城双活与异地 CCR 追平

Elasticsearch 8.15 严禁跨广域网（RTT > 10 ms）拉通单一集群，否则极易因 Zen2 选主抖动引发全集群 Red 状态。因此星穹平台在三个中心分别部署独立的 ES 8.15 集群（`es-aza`、`es-azb`、`es-azc`），并采用以下双轨同步机制：

1. **同城准实时 CCR（Cross-Cluster Replication）**：`es-azb` 对核心索引模式 `nebula-audit-*`、`nebula-event-*`、`nebula-cmdlog-*` 建立 Auto-Follow 策略，`read_poll_timeout` 设为 `100ms`，`max_read_request_operation_count` 设为 `5120`。常态下同城复制延迟稳定在 1.5–4.0 秒之间。
2. **异地分级同步与 SLM 快照**：对安全合规要求高的 `nebula-audit-*` 与 `nebula-alert-*` 启用至 `es-azc` 的异步 CCR；对体量巨大的高频遥测索引 `nebula-telemetry-*`（日增 1.8 TB）则不走跨城 CCR，而是每 15 分钟通过 SLM 增量快照同步至异地 S3 对象存储，并在切换至 AZ-C 时优先挂载最近 24 小时热索引，其余历史数据以 Searchable Snapshots（Frozen Tier）按需检索，避免异地专线被海量段合并流量打满。
3. **Follower 提升与反向跟随**：当 AZ-A 故障并切换至 AZ-B 时，自动化脚本调用 `_ccr/pause_follow` 与 `_ccr/unfollow` 将 `es-azb` 的只读跟随索引即时转为可写主索引，同时更新 `nebula-search` 别名指向。回切前需在 `es-aza` 重建反方向跟随策略，待 `total_synced_operations` 差值归零后再执行写入倒换。

#### 2.2.2 Redis Sentinel 跨园区防抖动与冷启动雪崩防护

Redis 集群在 AZ-A 与 AZ-B 之间组成同城主从，并在三园区（AZ-A:2、AZ-B:2、Witness:1）共部署 5 个 Sentinel 实例（端口 `26379`），法定人数 `quorum = 3`，`down-after-milliseconds = 8000`，`failover-timeout = 30000`。为防止同城短时抖动导致主库在孤岛侧继续写入，Redis 主库强制配置 `min-replicas-to-write 1` 与 `min-replicas-max-lag 5`。当主库发现同城从库断连超过 5 秒时，主动拒绝写请求并由 `nebula-apigw` 降级至本地只读 JWT 公钥校验，确保网关认证与控制面鉴权不因缓存写拒绝而全局雪崩。

对于异地中心 AZ-C，平台不跨越 26 ms 广域网做 Redis 主从复制，而是部署独立的冷备 Redis Sentinel 集群。在异地切换流程的 T+2 分钟阶段，由 `nebula-ctrl` 的预热器任务从已提升的 AZ-C PG16 新主库批量装载活跃网关白名单、租户配额与当前生效告警静默规则至 AZ-C Redis，整个预热过程针对 50 万台在线网关规模耗时约 45 秒，彻底规避异地冷启动瞬间数据库被缓存穿透打死的经典故障。

#### 2.2.3 跨中心网络与中间件故障模式处置表

| 故障模式编号 | 故障现象与触发告警 | 影响组件范围 | 自动处置动作 | 人工介入条件 | 恢复验证指标 |
| --- | --- | --- | --- | --- | --- |
| `DR-NET-01` | AZ-A 与 AZ-B 城域裸纤中断 > 5s | PG16 / Redis / ES CCR | PG 降级本地同步备库；ES 暂停 CCR | 断纤超 10 分钟评估切单中心 | `pg_stat_replication` 恢复 `sync` |
| `DR-NET-02` | 华东至华南专线抖动丢包 > 5% | AZ-C PG16 / SLM 快照 | PG WAL 切至 S3 归档补偿；限速快照 | 持续 30 分钟启动备用 WireGuard `51820` | AZ-C `replay_lag < 15s` |
| `DR-DB-01` | AZ-A PG16 主库 OOM 或磁盘只读 | `nebula-ctrl` / `nebula-iam` | Patroni 20s 内提升 AZ-B 同步备库 | 提升失败或新主库连接池满 | `pg_is_in_recovery() == false` |
| `DR-DB-02` | 双中心意外出现双 PG 主库（脑裂） | 全控制面元数据 | 边缘网关校验 `cluster_epoch` 拒旧主 | 立即 STONITH 隔离旧主并导出脏写 | 全网仅 1 个主库且 TLI 统一 |
| `DR-ES-01` | `es-azb` CCR 跟随索引进入 `paused` | `nebula-search` 日志检索 | `nebula-operator` 尝试自动续传 3 次 | 3 次失败后检查堆内存与段合并队列 | `_ccr/stats` 无 `fatal_exception` |
| `DR-ES-02` | 异地切换后 `es-azc` 热节点磁盘 > 85% | `nebula-search` 写入 | ILM 自动触发 `shrink` 与冷层转移 | 手动调低遥测副本数从 1 降至 0 | `cluster.status == green/yellow` |
| `DR-RD-01` | Redis 主库触发 `NOREPLICAS` 写拒绝 | `nebula-apigw` / `nebula-alert` | 网关切本地 JWT 公钥验签降级模式 | 排查同城网络或人工调整从库拓扑 | `INFO replication` `connected_slaves>=1` |
| `DR-RD-02` | 异地切换后缓存空洞引起 PG QPS 飙升 | `nebula-ctrl` / PG16 | 启动单飞（Singleflight）限流与预热 | 临时将 API 非关键查询限流 50% | Redis 命中率 `> 92%`，PG CPU `< 60%` |
| `DR-EDGE-01` | 10 万台网关同时重连引发 TLS 握手风暴 | `nebula-ingest` (`8883`/`9443`) | 网关按 `SN` 哈希执行 5–120s 抖动退避 | 临时扩容 `nebula-ingest` 副本至 200% | TLS 握手耗时 P99 `< 350 ms` |
| `DR-EDGE-02` | `NG-410` 断网超 4h 触发环形缓冲覆写 | 边缘历史遥测完整性 | 上报 `EDGE_BUFFER_OVERFLOW` 告警事件 | 现场巡检补采或标记合规审计缺口 | 增量游标 `seq_id` 连续无断层 |
| `DR-GW-01` | 厂区 `NG-520` 双机 VRRP `112` 抢占振荡 | 厂区汇聚千台子设备 | 启用 `preempt_delay 30s` 抑制抖动 | 检查上联 25G SFP28 光模块收发光 | VRRP 状态稳定 `MASTER/BACKUP` |
| `DR-OTA-01` | 切换期间正在进行的批次灰度升级中断 | `nebula-ota` / 目标网关 | 控制器自动挂起未下发批次；已下发走回滚 | 切换完成后由运维确认是否续推 | 无网关停留在 `OTA_HALF_APPLIED` |

## 3. 容灾切换标准作业程序（SOP）与自动化演练脚本

为将人为误操作概率降至最低，星穹平台所有切换动作必须遵循**“四阶段状态机：冻结与决策 → 数据层提升与隔离 → 接入层引流与边缘重连 → 业务冒烟与审计封存”**。本章节给出面向真实生产故障与季度实战演练的完整可执行步骤、CLI 命令、校验门禁及回退边界。

### 3.1 同城单中心故障切换（AZ-A → AZ-B）全流程编排

同城单中心切换的目标是在 **45 秒内恢复控制面写能力、60 秒内完成边缘接入重连、90 秒内恢复全文检索与告警闭环**，且核心元数据 RPO 严格为 `0`。在日常演练中，我们采用“蓝绿注入 + 流量真实切流”模式，严禁仅在测试集群走过场。演练窗口通常选在业务低峰期的周六 `02:00–04:30`，并提前 72 小时通过 `nebula-ctrl` 向所有受影响的 `NG-410` 至 `NG-520` 下发演练演习通告标记（抑制误触发客户侧一级工单）。

#### 3.1.1 切换前健康基线核查与冻结门禁（T-30m 至 T-0）

任何切换启动前必须通过自动化预检工具 `nebula-drctl precheck` 的全部 14 项强制门禁，只要存在任意 1 项 `BLOCKER` 级别失败（除真实灾难紧急兜底模式外），脚本立即中止并输出阻塞原因：

1. **版本与固件兼容性校验**：确认核心控制面组件全部运行在 `v4.0`–`v4.3` 同一主版本线上；检查在线网关列表中是否存在已过保的 `v3.1`（EOL 2025-12-31）设备——若存在，自动将其隔离至兼容代理池，避免新协议握手失败。
2. **数据同步零积压核查**：验证 PG16 同城同步备库 `replay_lsn == sent_lsn` 且 `sync_state == 'sync'`；验证 ES 8.15 `es-azb` 所有核心跟随索引 `lag_ops < 1000`；验证 Redis Sentinel `master_link_status == up` 且主从偏移量差值 `< 256 KB`。
3. **变更与 OTA 冻结**：调用 `nebula-ota` 接口锁定全部进行中的固件灰度批次（尤其是针对 `NG-410` eMMC 刷写与 `NG-520` TPM 2.0 固件升级任务），防止切换期间发生固件半写入变砖；同时锁定 `nebula-operator` 的常规版本滚动发布窗口。
4. **容量水位确认**：核实 AZ-B 计算节点 CPU 预留冗余 `≥ 45%`、内存预留 `≥ 40%`，且 AZ-B 侧 BGP（`179`）公网与专线出口带宽峰值承载能力覆盖 AZ-A+AZ-B 总流量的 `130%`（防止边缘重连风暴与断网缓存补传叠加撑爆出口）。

#### 3.1.2 核心数据面提升与接入层切流执行（T+0 至 T+90s）

在 T+0 时刻演练总指挥签发动态 MFA 令牌后，编排引擎按严格依赖顺序执行切换。首先将 AZ-A 的 `nebula-apigw`（`443`/`8080`）健康探针置为 `503 Drain`，通知 GSLB 与上联路由器通过 BGP `179` 撤回 AZ-A 路由前缀（保留管理带外链路用于观测）；其次对 AZ-A 的 PgBouncer 执行写流量暂停，待在途事务在 3 秒内排空后调用 Patroni API 将 AZ-B 的 `pg-azb-sync1` 提升为新主库，同时递增 `cluster_epoch`；紧接着并行执行 ES 8.15 的 CCR `unfollow` 提升与 Redis Sentinel 手动 `SENTINEL FAILOVER nebula-redis`（若原主仍在 AZ-A）；随后唤醒 AZ-B 的 `nebula-operator` 与 `nebula-alert` 主控副本，使其接管 Kubernetes Lease 锁与 Prometheus `9108` 告警评估任务；最后向 `nebula-ingest`（`8883`/`9443`）下发优雅断开（GOAWAY / MQTT DISCONNECT `0x8B` Server Moved），携带 AZ-B 接入域名与随机抖动退避窗口（`5s–90s`），引导海量边缘网关平滑迁移。

对于现场部署的 `NG-510` 与 `NG-520` 汇聚网关，切换期间可通过内置 `nebula-gw-cli dr status` 观察上联隧道收敛过程：设备收到 `0x8B` 或 gRPC `GOAWAY` 后，优先复用已预建的 AZ-B 备用 WireGuard（`51820`）隧道发送会话恢复包，期间下挂 RS485/CAN 现场采集链路（如 `NG-420`、`NG-420 Pro`）完全感知不到中断，毫秒级测点数据写入本地 NVMe 队列并在 10 秒内以批量压缩帧追平至 AZ-B `nebula-ingest`。

#### 3.1.3 自动化切换执行与验证脚本（Bash）

以下为星穹平台生产环境标准同城/异地切换编排脚本节选，内置防误触锁、带外栅栏检查、PG/ES/Redis 联合切换及切换后自动冒烟验证：

```bash
#!/usr/bin/env bash
# ==============================================================================
# 星穹云控平台 (NebulaCloud v4.3) 两地三中心自动化容灾切换主控脚本
# 用法: ./nebula-dr-switch.sh --mode [intra-city|cross-region] --target az-b --ticket DR-2026Q2-01
# 注意: 脚本内所有危险操作均需提前注入 MFA 签发的一次性 DR_AUTH_TOKEN
# ==============================================================================
set -euo pipefail

MODE="${1:-intra-city}"
TARGET_AZ="${2:-az-b}"
TICKET_ID="${3:-DR-DRYRUN}"
LOG_FILE="/var/log/nebula-dr/switch_${TICKET_ID}_$(date +%Y%m%d_%H%M%S).log"

exec > >(tee -a "${LOG_FILE}") 2>&1

# 1. 校验权限令牌与演练工单合法性，防止误触发生产切换
if [[ -z "${DR_AUTH_TOKEN:-}" ]]; then
  echo "[FATAL] 缺少 DR_AUTH_TOKEN，拒绝执行容灾切换！" >&2
  exit 10
fi

echo "[INFO] 开始执行容灾切换: MODE=${MODE}, TARGET=${TARGET_AZ}, TICKET=${TICKET_ID}"

# 2. 冻结 OTA 灰度批次与 Operator 常规发布队列
nebula-ota-cli batch freeze-all --reason "DR_SWITCH_${TICKET_ID}" --endpoint "https://ctrl-vip.nebula.internal:8443"
kubectl --context "k8s-${TARGET_AZ}" annotate nebulacluster/prod \
  nebula.io/maintenance-freeze="true" \
  nebula.io/dr-ticket="${TICKET_ID}" --overwrite

# 3. 校验 PostgreSQL 16 目标节点同步滞后量，严格阻断超 RPO 阈值提升
PG_LAG_BYTES=$(patronictl -c /etc/patroni/dr-ctl.yml list -f json \
  | jq -r ".[] | select(.Member | startswith(\"pg-${TARGET_AZ}\")) | .\"Lag in MB\" // 0" \
  | head -n1)
echo "[INFO] 目标中心 ${TARGET_AZ} PG16 当前同步滞后: ${PG_LAG_BYTES} MB"

if [[ "${MODE}" == "intra-city" ]] && (( $(echo "${PG_LAG_BYTES} > 1" | bc -l) )); then
  echo "[FATAL] 同城切换要求滞后 <= 1MB，当前滞后 ${PG_LAG_BYTES}MB，中止切换！" >&2
  exit 20
fi

# 4. 摘除源中心 BGP 179 入口路由并排空 API 网关在途请求
echo "[STEP 1/5] 排空源中心 nebula-apigw (443/8080) 并撤销 BGP 宣告..."
nebula-netctl bgp withdraw --zone az-a --asn 65101 --neighbor 10.10.0.1 --port 179
sleep 5

# 5. 执行有状态层三联提升：PG16 -> Redis Sentinel -> Elasticsearch 8.15 CCR
echo "[STEP 2/5] 提升目标中心 ${TARGET_AZ} PostgreSQL 16 (5432) 为主库..."
if [[ "${MODE}" == "intra-city" ]]; then
  patronictl -c /etc/patroni/dr-ctl.yml switchover \
    --candidate "pg-${TARGET_AZ}-sync1" --scheduled now --force
else
  # 异地模式先执行带外 STONITH 栅栏阻断旧中心回写
  nebula-oobctl fence --zones az-a,az-b --confirm "${DR_AUTH_TOKEN}"
  patronictl -c /etc/patroni/dr-ctl.yml failover --candidate "pg-${TARGET_AZ}-dr1" --force
fi

echo "[STEP 3/5] 切换 Redis Sentinel (26379) 并同步更新 ES 8.15 (9200) CCR 状态..."
redis-cli -h "sentinel.${TARGET_AZ}.nebula.internal" -p 26379 SENTINEL failover nebula-redis-prod
for idx in nebula-audit-write nebula-event-write nebula-cmdlog-write; do
  curl -fsS -X POST "https://es.${TARGET_AZ}.nebula.internal:9200/${idx}/_ccr/pause_follow" \
    --cacert /etc/nebula/pki/es-ca.crt -u "${ES_DR_CRED}"
  curl -fsS -X POST "https://es.${TARGET_AZ}.nebula.internal:9200/${idx}/_ccr/unfollow" \
    --cacert /etc/nebula/pki/es-ca.crt -u "${ES_DR_CRED}"
done

# 6. 递增集群纪元令牌并通知边缘网关 (8883/9443) 优雅迁移至目标中心
echo "[STEP 4/5] 刷新 cluster_epoch 并触发边缘网关退避迁移..."
NEW_EPOCH=$(nebula-ctrl-cli cluster bump-epoch --target "${TARGET_AZ}" --port 8443)
echo "[INFO] 新集群防脑裂纪元号: ${NEW_EPOCH}"
nebula-ingest-cli drain --source-zone az-a --redirect "ingest-${TARGET_AZ}.nebula.cloud:8883" \
  --jitter-min 5s --jitter-max 90s

# 7. 执行端到端业务冒烟验证（含控制指令下发、检索写入与告警探针）
echo "[STEP 5/5] 执行全链路冒烟校验与 Prometheus 9108 指标核对..."
nebula-drctl smoke-test --target "${TARGET_AZ}" \
  --check-ctrl-port 8443 \
  --check-mqtt-port 8883 \
  --check-grpc-port 9443 \
  --check-search-port 9200 \
  --check-metrics-port 9108 \
  --timeout 60s

echo "[SUCCESS] 容灾切换完成，全链路冒烟通过！详见审计日志: ${LOG_FILE}"
```

#### 3.1.4 异地灾备真切（华东双中心 → 华南 AZ-C）特殊差异点

与同城切换相比，跨地域切换至华南 AZ-C 涉及三项关键增量动作：第一，**DNS TTL 与 WireGuard 隧道抢占**。由于华南中心出口运营商线路与华东不同，GSLB 解析生效受限于各级递归 DNS 缓存（尽管生产域名 TTL 已压低至 30 秒，仍存在约 8% 的政企内网 DNS 强制覆写 TTL 为 300 秒）。为此，边缘网关固件 `v3.8+` 内置了 **IP 拨测兜底清单**：当主域名连续 3 次 TLS 握手超时，网关绕过本地 DNS 直接通过预设的 AZ-C 固定 WireGuard（`51820`）入口建立加密通道。

第二，**非关键业务主动降级（Graceful Shedding）**。异地中心 AZ-C 常态按主生产 `60%` 算力配置（热备计算节点按需通过云厂商裸金属/K8s Cluster Autoscaler 在 8 分钟内扩容至 `100%`）。在异地切换最初的 10 分钟窗口内，`nebula-apigw` 自动激活 `DR_SHEDDING_L2` 策略：优先保障设备心跳、远程急停控制指令、一级安全告警与审计落盘；临时将历史大屏报表导出、全量固件定时巡检与非核心标签全文聚合降级为异步排队，确保核心控制链路 P99 延迟维持在 200 ms 以下。

第三，**跨地域时钟偏移与证书吊销列表（CRL）校验**。异地中心独立部署两台北斗/GPS 授时 NTP 服务器，切换脚本会强制校验 AZ-C 所有节点与 `NG-520` 汇聚网关的时钟偏差 `< 50 ms`，防止 JWT 短期令牌（5 分钟有效期）或 mTLS 双向证书因时钟漂移被批量误杀。

### 3.2 演练验收指标与自动化冒烟验证清单

演练结束后 30 分钟内，指挥组必须拉取 Prometheus（各组件 `/metrics` 端口 `9108`）与 `nebula-drctl` 报告，对照以下量化基线逐条签字确认，任何单指标未达标均判定该次演练为“有条件通过”并生成限期 14 天闭环的 P1 改进单：

- **控制面写入可用性**：从下发切换指令至 AZ-B `nebula-ctrl`（`8443`）成功完成第一笔网关配置变更事务并落盘，实测耗时 `≤ 45 s`（异地 `≤ 12 min`）。
- **边缘重连收敛率**：50 万台在线网关（按生产实际分布混合 `NG-410`/`NG-420`/`NG-420 Pro`/`NG-510`/`NG-520`）在退避窗口结束后 3 分钟内，在线率恢复至切换前的 `≥ 99.85%`，且零设备出现永久死锁需现场断电重启。
- **断网续传数据零丢失**：切换前向 100 台金丝雀测试网关（覆盖全部 5 种型号）注入连续递增序列号测试载荷，切换完成 5 分钟后在 `nebula-search`（`9200`）中统计，除 `NG-410` 超过 4 小时极端演练场景外，其余型号测点完整率必须达到 `100.00%`。
- **告警闭环无静默漏报**：切换完成后 2 分钟内向金丝雀网关注入模拟过温故障（`72℃` 触发阈值），`nebula-alert` 必须在 15 秒内成功触发告警并通过 Webhook 与短信通道送达值班台。

## 4. 回切流程、版本差异兼容与应急回退预案

容灾切换不是演练的终点，安全无损地**回切（Failback）**至原主中心 AZ-A 往往比正向切换更具风险。若未妥善处理脏数据清理、反向复制追平与边缘固件版本差异，极易造成“二次业务中断”。

### 4.1 计划内无损回切（Failback）四步法

原中心故障排除并经基础设施团队连续 24 小时稳定性烤机后，方可安排回切窗口：

1. **旧中心净网隔离恢复**：在保持旧中心南北向 BGP（`179`）与 GSLB 权重为 `0` 的前提下，逐层拉起旧中心 K8s 节点与存储卷。确认 `nebula-operator` 以 `Standby` 模式启动，严禁自动接管生产租约。
2. **数据层反向追平**：在 AZ-A PG16 上执行 `pg_rewind`（若差异小）或 `pgbackrest` 增量重做，将其以同步从库身份挂载至当前主库（AZ-B 或 AZ-C）；在 `es-aza` 上配置针对当前活跃 ES 集群的反向 CCR 跟随策略；在 AZ-A Redis 重建从节点同步。持续观察至少 2 小时，确保所有复制槽无堆积、无 I/O 等待尖峰。
3. **金丝雀回流灰度**：先将 1% 内部测试网关与只读 OpenAPI（`443`）查询流量切回 AZ-A，验证延迟与错误率完全正常后，再按正常同城平滑切换（Switchover）步骤将写主库切回 AZ-A，并恢复 `70% : 30%` 同城双活权重。
4. **解冻与基线归档**：调用 `nebula-ota-cli batch resume-all` 解除固件升级冻结，更新 `nebula-drctl` 演练审计台账并将全部日志、Prometheus 快照及 PG16 时间线变更记录归档至 WORM 不可篡改存储，保留周期不少于 3 年。

### 4.2 跨版本（`v3.1`–`v4.3`）容灾能力矩阵与遗留集群处理

企业现场常存在多版本混跑现象，运维团队在制定切换计划前必须依据实际版本调整参数与人工补救脚本：

```sql
-- ==============================================================================
-- 演练前在 PG16 (5432) 只读从库执行：盘点各版本固件网关分布与断网缓存风险
-- ==============================================================================
-- 1. 按网关型号与固件版本统计在线规模，识别 v3.1 EOL 高风险设备
SELECT
    hw_model,
    firmware_version,
    COUNT(*) AS online_count,
    ROUND(AVG(local_buffer_free_mb)::numeric, 1) AS avg_buf_free_mb,
    SUM(CASE WHEN wg_backup_enabled THEN 1 ELSE 0 END) AS wg_ready_count
FROM nebula_device_inventory
WHERE status = 'ONLINE'
GROUP BY hw_model, firmware_version
ORDER BY hw_model, firmware_version;

-- 2. 筛选出未开启 WireGuard (51820) 备用隧道的 NG-420 Pro / NG-510 / NG-520 关键汇聚节点
SELECT device_sn, hw_model, site_code, last_heartbeat_at
FROM nebula_device_inventory
WHERE hw_model IN ('NG-420 Pro', 'NG-510', 'NG-520')
  AND (wg_backup_enabled = FALSE OR vrrp_peer_sn IS NULL)
  AND status = 'ONLINE';
```

针对不同软件版本的关键容灾差异说明如下：

- **`v3.1`（LTS，已于 2025-12-31 EOL）**：不支持 `cluster_epoch` 防脑裂令牌与 MQTT `0x8B` 优雅迁移指令。若集群中仍有未下线的 `NG-420` 或 `NG-510` 运行 `v3.1`，切换期间需等待其默认 TCP Keepalive（180 秒）超时后由客户端重新发起 DNS 解析，RTO 会拉长至 4–5 分钟；须排期强制升级至 `v4.2` 或 `v4.3`。
- **`v3.4` / `v3.6`**：引入了基础双中心引导列表与 `NG-420 Pro` 72 小时 NVMe 缓存，但尚未支持 PG16 逻辑复制槽自动同步，切换后需额外执行约 5 分钟的 `nebula-search` 增量索引对齐。
- **`v3.8` / `v4.0`**：全面支持 `NG-520` TPM 2.0 硬件密钥迁移校验、Patroni 动态同步降级与 IP 拨测兜底清单；但在极端大规模（>30 万台）网关同时重连时仍建议手动调大 `nebula-ingest` 并发握手队列。
- **`v4.1` / `v4.2` / `v4.3`（当前 GA）**：原生集成 `cluster_epoch` 协议级防脑裂、PG16 `sync_replication_slots`、`nebula-drctl` 一键编排与分片抖动退避重连，完全满足本方案全部同城 45 秒 / 异地 12 分钟 RTO 指标。需特别提醒，`NG-410` 功能固件终止于 `v4.2`，`v4.3` 仅为其提供 CVE 安全补丁，因此 `NG-410` 仍保持 4 小时 eMMC 缓存上限，不得将其纳入超过 4 小时的无网孤岛演练组。

## 5. 演练组织职责、沟通升级路径与复盘改进机制

大型两地三中心演练涉及网络、DBA、Kubernetes 平台、边缘固件与安全审计五大专业组，实行**“单点总指挥（IC）+ 双人复核（Four-Eyes）”**治理纪律。任何涉及 STONITH 栅栏切断、PG16 强制 Failover 或 BGP 路由撤销的高危指令，均需由执行人发起并在指挥大厅经第二复核人核对环境上下文（防止误操作非演练集群）后方可输入 MFA 令牌。

### 5.1 应急熔断与演练中止红线

在计划内季度演练（非真实生产灾难）执行期间，一旦触发下列任一红线，总指挥必须在 60 秒内下达 `ABORT` 指令并切换至预置回滚预案：

1. 切换指令发出超过 90 秒后，目标中心 PG16 仍未完成 `READ-WRITE` 状态切换，且原中心 AZ-A 仍保持健康完整；
2. 边缘网关大面积（`> 5%`）出现 mTLS 证书链验签失败或时钟偏移报错，导致重连死循环；
3. 目标中心核心计算集群出现节点连续 `NotReady` 或底层分布式存储 IO 延迟持续超过 `50 ms`（超过 30 秒）；
4. 客户侧产线 SCADA 监控通过带外专线反馈关键 PLC 远程控制指令丢失或超时超过 10 秒。

### 5.2 季度实战演练年度排期与持续成熟度评估

星穹平台执行“季度滚动、逐级加压”的演练节奏：Q1 执行非工作时间同城组件级故障注入（单杀 PG 主库 / Redis 主库 / ES 主节点）；Q2 执行同城整机房断网双活切流（AZ-A → AZ-B）；Q3 执行异地 AZ-C 只读演练与离线快照全量恢复校验；Q4 执行年度全链路异地真切与回切演练（华东 → 华南 → 华东）。每次演练后 3 个工作日内输出《容灾演练复盘报告》，围绕实际测得 RPO、实测 RTO、自动化覆盖率与人工干预次数四项 KPI 持续迭代脚本，确保在真实极端灾难发生时，星穹工业网关与云控平台能够按预期稳健接管、从容恢复。
