# 星穹云控高可用集群部署与容量规划全册

> 适用范围：星穹云控平台（NebulaCloud）`v3.6` 至 `v4.3`（当前 GA）生产集群规划、部署、扩容与跨版本升级；覆盖星穹工业网关（NebulaGate）全系型号 `NG-410`、`NG-420`、`NG-420 Pro`、`NG-510`、`NG-520` 接入场景。`v3.1` LTS 已于 `2025-12-31` 正式 EOL，本文仅保留其迁移至 `v3.8+` 的前置兼容说明。

---

## 1. 集群拓扑架构与部署形态选型

星穹云控平台采用控制面、接入面、数据面与运维编排面四层解耦设计，所有核心微服务均支持无状态水平扩展或主备自动故障转移。在进入硬件采购与 Kubernetes 节点池规划之前，架构师必须明确网关规模、遥测上报频次、断网补传峰值以及可用区容灾等级四个核心输入变量。

### 1.1 控制面与数据面组件解耦架构

NebulaCloud `v4.x` 由八个核心工作负载组件与三类基础数据中间件构成，各组件之间严格遵循最小权限 mTLS 通信与标准端口约定，禁止在生产环境中复用控制面端口承载高频遥测数据流：

- **接入与控制核心**：`nebula-apigw` 统一承接外部 OpenAPI（`443`/`8080`）与控制面管理通道（HTTPS `8443`），并执行 JWT/mTLS 验签与租户级令牌桶限流；`nebula-ctrl` 维护网关数字孪生状态机、配置下发事务与心跳保活，通过边缘 gRPC 端口 `9443` 与网关建立双向流；`nebula-iam` 负责多租户 RBAC、设备 X.509 证书签发与密钥吊销列表（CRL/OCSP）分发。
- **数据摄取与检索告警**：`nebula-ingest` 终结工业现场 MQTT/TLS（`8883`）与边缘批量 gRPC（`9443`）遥测上报流，完成协议解包、时序指标写放大抑制与冷热分流；`nebula-search` 对接 Elasticsearch `8.15`（`9200`）提供全文日志检索、设备事件聚合与合规审计回溯；`nebula-alert` 基于滑动时间窗评估设备离线、阈值越限与链路抖动规则，并调用 Webhook/短信/工单渠道派发告警。
- **固件运维与集群编排**：`nebula-ota` 管理增量差分固件包分发、签名校验与灰度批次推进，尤其针对 `NG-410` 的 16GB eMMC 窄存储空间执行分片校验；`nebula-operator` 运行在 Kubernetes 控制集群中，以声明式 CRD（`NebulaCluster`、`NebulaTenantQuota`）驱动全生命周期部署、证书自动轮转与零中断滚动升级。
- **基础数据中间件**：PostgreSQL `16`（`5432`，Patroni 流复制高可用）存储设备资产、拓扑配置与审计事务；Elasticsearch `8.15`（`9200`）承载遥测明细索引与结构化事件；Redis Sentinel（`6379`/`26379`）缓存网关在线会话、限流计数器与规则评估热状态。所有服务统一暴露 Prometheus 指标采集端点 `/metrics`（端口 `9108`）。

在版本演进层面，`v3.1` 与 `v3.4` 时期控制面与 OTA 下载逻辑曾耦合在单体 `nebula-ctrl` 进程内，导致大规模固件推送期间控制面 `8443` 响应延迟飙升。自 `v3.6` 起拆出独立 `nebula-ota`；`v3.8` 引入 `nebula-operator` 接管有状态中间件编排；`v4.0` 将边缘协议栈全面切换至 HTTP/2 + gRPC `9443` 多路复用；`v4.2` 新增分片背压协商头；`v4.3` 进一步优化 `nebula-ingest` 零拷贝反序列化，使单核 EPS 处理能力较 `v4.0` 提升 38%。

### 1.2 三档高可用部署形态与硬件基线

根据工业客户现场规模、机房条件与 SLA 目标（99.9% / 99.95% / 99.99%），星穹云控提供三档经过全链路压测认证的标准部署形态。严禁在生产环境使用单节点 Docker Compose 部署，亦不建议将 PostgreSQL `16`、Elasticsearch `8.15` 与 `nebula-ingest` 混部在同一块消费级 SATA SSD 上，避免 WAL 刷盘与 Lucene 段合并相互抢占 IOPS 引发级联超时。

#### 1.2.1 轻量边缘三节点形态（1,000～10,000 网关）

轻量边缘三节点形态面向单一智慧园区、风电场或中小型工厂私有化部署，目标 SLA 为 `99.9%`（年不可用时间不超过 8.76 小时），支持单节点宕机零人工干预恢复。基础设施采用 3 台同构物理服务器或独立宿主机上的虚机（每节点推荐 16 vCPU、64GB ECC RAM、2×960GB 企业级 NVMe RAID1），运行 Kubernetes `v1.29+`（三 Master 兼 Worker 融合部署，通过污点隔离系统组件与业务 Pod）。

在此形态下，`nebula-apigw`、`nebula-ctrl`、`nebula-ingest` 与 `nebula-iam` 各部署 2 副本并配置硬反亲和（`podAntiAffinity`）；PostgreSQL `16` 采用 1 主 2 备 Patroni 集群，开启 `synchronous_commit = on` 与 `synchronous_standby_names = 'ANY 1 (*)'` 以保证 RTO ≤ 30s、RPO = 0；Elasticsearch `8.15` 采用 3 节点混合 Master/Data 角色（堆内存固定 `16GB`，严禁超过 `31GB` 指针压缩拐点）；Redis Sentinel 采用 1 主 2 从加 3 哨兵进程，单分片内存上限 `8GB`。该形态适合以 `NG-410`、`NG-420` 为主的低频采集场景（平均上报间隔 ≥ 5 秒）。

#### 1.2.2 标准多可用区双活形态（10,000～100,000 网关）

标准多可用区双活形态是能源集团、轨道交通与大型制造企业的主流选择，目标 SLA 为 `99.95%`（年不可用时间不超过 4.38 小时），可容忍整个机房或单个可用区（AZ）完全断电与光缆中断。推荐部署在同城 3 个可用区（AZ-A、AZ-B 承载业务流量，AZ-C 仅作为轻量仲裁区运行 etcd、Patroni 仲裁与 ES Voting-only Master），AZ 间往返时延（RTT）必须严格控制在 `≤ 3ms`，骨干互联带宽不低于 `2×25Gbps`。

工作节点池按负载特征拆分为四个专属节点组：
1. **接入网关池（edge-ingress-pool）**：专跑 `nebula-apigw` 与 `nebula-ingest`，配置高网络 PPS 网卡（支持 SR-IOV 或 DPDK/Cilium eBPF 加速），单节点 32 vCPU / 64GB RAM，承接 `8883` MQTT/TLS 与 `9443` gRPC 长连接。
2. **控制逻辑池（ctrl-core-pool）**：专跑 `nebula-ctrl`、`nebula-iam`、`nebula-alert`、`nebula-ota`、`nebula-search` 与 `nebula-operator`，单节点 16 vCPU / 64GB RAM。
3. **关系与缓存池（stateful-db-pool）**：运行 PostgreSQL `16`（独立本地 NVMe，顺序写 ≥ 3,000 MB/s，随机写 ≥ 80,000 IOPS）与 Redis Sentinel 集群，禁止调度无状态计算 Pod。
4. **搜索存储池（es-hot-warm-pool）**：Elasticsearch `8.15` 实行角色彻底分离——3 个独立 Master 节点（4 vCPU / 16GB RAM）、至少 6 个 Hot Data 节点（NVMe，单节点 32 vCPU / 128GB RAM / 3.84TB NVMe）与 4 个 Warm Data 节点（HDD/大容量 SATA SSD）。

#### 1.2.3 超大园区多区域联邦形态（100,000～500,000 网关）

当接入网关规模突破 10 万台，或存在大量 `NG-510`/`NG-520` 机架汇聚网关以及 `NG-420 Pro` 边缘 AI 推理网关（每秒产生上百条结构化告警与高频波形特征）时，单一 Kubernetes 集群的 etcd 写压力、Ingress 连接跟踪表（conntrack）与跨机房同步带宽将成为瓶颈。超大园区采用「全球控制面 + 区域接入面（Cell）」的联邦架构：

- 每个区域 Cell 独立部署完整的 `nebula-apigw`、`nebula-ingest`、`nebula-ctrl`、`nebula-search`、区域 PostgreSQL 分片与区域 Elasticsearch 集群，单个 Cell 严格封顶在 `80,000` 台等效标准网关或 `180,000 EPS` 写入速率，以控制爆炸半径。
- 全球控制面通过 `nebula-iam` 统一签发跨区设备凭证，并由 `nebula-operator` 的 `MultiClusterFederation` 控制器将租户路由表推送到全局 GSLB 与各区域 `nebula-apigw`。网关在首次注册时通过 `443` OpenAPI 获取就近 Cell 的 `8883`/`9443` 接入端点，主区域故障时由边缘网关本地故障转移策略在 45 秒内重连至备用区域 Cell。

#### 1.2.4 网关型号接入配额与云端资源折算系数

不同型号的星穹工业网关因接口密度、本地 NPU 推理与吞吐能力差异巨大，在容量规划时不能简单按「台数」线性估算，必须引入**标准网关当量（SGU，Standard Gateway Unit）**，以一台 `NG-420`（上报周期 1s、20 个点位、无视频/波形流）作为 `1.0 SGU` 基准：

- **`NG-410`（DIN 导轨轻量工业网关）**：双核 ARM64、2GB RAM、16GB eMMC、2×GE + 1×RS485、12W DC 24V、-30~65℃，固件最高支持至 `v4.2`（`v4.3` 仅提供安全补丁，不开放新边缘流式压缩特性）。因受限于 eMMC 寿命与 2GB 内存，单台仅承载少量串口子设备，折算系数为 `0.4 SGU`；但在 `nebula-ota` 升级规划中，必须将其单批次并发上限设为全群的 5% 并启用断点续传，防止 16GB eMMC 写满导致回滚失败。
- **`NG-420`（标准工业物联网网关）**：四核 ARM64、4GB RAM、32GB eMMC、4×GE + 2×RS485 + 1×CAN、可选 4G、18W DC 24V，全版本支持 `v3.1..v4.3`。折算系数为 `1.0 SGU`，4G 弱网接入时需为 `nebula-apigw` 预留额外 15% TLS 握手 CPU 余量。
- **`NG-420 Pro`（增强边缘计算网关）**：八核 ARM64 + 6 TOPS NPU、8GB RAM、128GB NVMe、4×GE + 2×2.5G SFP + 双 5G/LTE、断网缓存 72h、35W 双路 DC 24V，支持 `v3.6..v4.3`。日常稳态折算系数为 `2.5 SGU`，但考虑到 72 小时 128GB NVMe 断网缓存恢复重放时的突发回传，必须在 `nebula-ingest` 容量规划中按 `6.0 SGU` 峰值系数预留弹性缓冲。
- **`NG-510`（1U 机架汇聚网关）**：x86_64 8 核、16GB ECC、2×256GB NVMe RAID1、8×GE + 4×10G SFP+、12 Gbps 吞吐、双路 150W 冗余电源，支持 `v3.1..v4.3`。通常作为车间级汇聚节点代理 50～200 台 PLC/传感器，单台折算系数为 `12.0 SGU`，强制走 gRPC `9443` 批量帧压缩通道。
- **`NG-520`（2U 机架旗舰汇聚网关）**：x86_64 16 核、32GB ECC、2×512GB NVMe RAID1 + TPM 2.0、8×GE + 8×10G SFP+ + 2×25G SFP28、40 Gbps 吞吐、双路 300W 热插拔电源，支持 `v3.8..v4.3`。单台可汇聚整条产线或变电站主站数据，折算系数为 `30.0 SGU`，且启用 TPM 2.0 硬件背书密钥与 `nebula-iam` 执行双向硬件证明（Attestation）。

| 组件 / 中间件名称 | 所属平面 | 标准端口与协议 | 轻量三节点推荐规格（每副本） | 标准双活推荐规格（每副本） | 高可用机制与关键状态约束 |
| --- | --- | --- | --- | --- | --- |
| `nebula-apigw` | 接入面 | `443`/`8080` OpenAPI, `8443` HTTPS, `9108` Metrics | 2 副本 × (2C / 4GB) | 6 副本 × (4C / 8GB) | 无状态双活 + L4 VIP/BGP ECMP，开启会话票据同步 |
| `nebula-ctrl` | 控制面 | `9443` gRPC, `8443` 内部 RPC, `9108` Metrics | 2 副本 × (2C / 4GB) | 4 副本 × (4C / 8GB) | 无状态 + Redis 分布式租约锁，单 Pod 承载 ≤ 15,000 长连接 |
| `nebula-ingest` | 数据摄取面 | `8883` MQTT/TLS, `9443` gRPC, `9108` Metrics | 2 副本 × (4C / 8GB) | 8 副本 × (8C / 16GB) | 无状态水平扩展，按租户哈希路由，支持 KEDA 背压扩容 |
| `nebula-search` | 数据查询面 | `8080` 内部 HTTP, `9108` Metrics | 2 副本 × (2C / 4GB) | 4 副本 × (4C / 8GB) | 无状态查询代理，自动熔断跨度 > 30 天的全表通配检索 |
| `nebula-alert` | 规则告警面 | `8080` 内部 HTTP, `9108` Metrics | 2 副本 × (2C / 4GB) | 4 副本 × (4C / 8GB) | 一致性哈希分片执行规则，主备心跳 3s 接管防漏报 |
| `nebula-iam` | 安全认证面 | `8443` 内部 HTTPS, `9108` Metrics | 2 副本 × (2C / 4GB) | 4 副本 × (4C / 8GB) | 无状态验签 + 本地短时公钥缓存，依赖 PG16 写主库 |
| `nebula-ota` | 运维分发面 | `8443` HTTPS, `9108` Metrics | 2 副本 × (2C / 4GB) | 4 副本 × (4C / 8GB) | 无状态 + S3/MinIO 对象存储直签下载，限速令牌桶共享 |
| `nebula-operator` | 编排管理面 | `9443` Webhook, `9108` Metrics | 2 副本 × (1C / 2GB) | 2 副本 × (2C / 4GB) | K8s Lease 选主（Active-Standby），严禁跨集群复用实例 |
| `PostgreSQL 16` | 元数据与事务 | `5432` TCP, `9108` Exporter | 3 节点 × (4C / 16GB / 200GB NVMe) | 3 节点 × (16C / 64GB / 1TB NVMe) | Patroni + etcd 选主，同城同步流复制确保 RPO = 0 |
| `Elasticsearch 8.15` | 日志与遥测检索 | `9200` HTTP, `9300` Transport, `9108` Exporter | 3 节点 × (8C / 32GB / 1TB NVMe) | 3 Master + 6 Hot(32C/128GB) + 4 Warm | 跨 AZ 分片感知（Shard Allocation Awareness），副本数 ≥ 1 |
| `Redis Sentinel` | 会话与热状态 | `6379` Redis, `26379` Sentinel, `9108` Exporter | 3 节点 × (2C / 8GB) | 6 节点分片 × (4C / 16GB) + 3 哨兵 | 哨兵法定人数 Quorum = 2，主从切换时间 ≤ 10 秒 |
| `etcd`（仲裁集群） | 共识与选主 | `2379` Client, `2380` Peer | 复用 K8s 控制面（独立磁盘） | 独立 3 节点跨三 AZ × (4C / 8GB / NVMe) | fsync 延迟必须 < 10ms，跨 AZ 严禁超过 5 节点避免写入退化 |

在标准多可用区双活形态下，通过 `nebula-operator` 下发的 `NebulaCluster` 声明式配置应将拓扑约束、协议端口与版本门禁一次固化，避免手工修改 Deployment 导致漂移：

```yaml
# 1. 星穹云控 v4.3 标准多可用区双活集群声明式配置清单
apiVersion: cloud.nebulagate.io/v1beta2
kind: NebulaCluster
metadata:
  name: nebula-prod-cn-east
  namespace: nebula-system
spec:
  # 2. 锁定生产 GA 版本，禁止自动跨次版本滚动升级
  version: "v4.3.2"
  topology:
    mode: multi-az-active-active
    zones:
      - az-east-1a
      - az-east-1b
    arbiterZone: az-east-1c
  security:
    # 3. 生产环境强制开启 TLS 1.3 与网关 mTLS 双向认证
    tlsMinVersion: "TLSv1.3"
    mtlsRequired: true
    tpmAttestationModels:
      - "NG-520"
    certRotationWindowDays: 30
  components:
    apigw:
      replicas: 6
      ports:
        openApiTls: 443
        openApiHttp: 8080
        controlHttps: 8443
        metrics: 9108
      # 4. 强制三可用区反亲和调度，避免单机房故障导致接入全断
      topologySpreadConstraints:
        - maxSkew: 1
          topologyKey: topology.kubernetes.io/zone
          whenUnsatisfiable: DoNotSchedule
    ingest:
      replicas: 8
      ports:
        mqttTls: 8883
        edgeGrpc: 9443
        metrics: 9108
      # 5. v4.3 新增 gRPC 边缘长连接背压与 NG-420 Pro 补传限流阈值
      backpressure:
        maxInflightFramesPerConn: 256
        replayQuotaRatio: 0.35
        queueHighWatermarkPct: 80
    ctrl:
      replicas: 4
      edgeGrpcPort: 9443
      heartbeatTimeoutSeconds: 45
    ota:
      replicas: 4
      maxConcurrentDownloads: 500
      # 6. 针对 NG-410 16GB eMMC 窄存储限制并发批次与块校验大小
      modelPolicies:
        NG-410:
          maxBatchRatio: 0.05
          chunkSizeKB: 256
          allowMajorUpgradeAbove: "v4.2"
  datastores:
    postgresql:
      version: "16.4"
      port: 5432
      syncStandbyCount: 1
    elasticsearch:
      version: "8.15.2"
      port: 9200
      shardAwarenessAttr: "zone"
    redisSentinel:
      port: 6379
      sentinelPort: 26379
      quorum: 2
```

---

## 2. 容量规划模型与数学估算公式

精确的容量规划能够避免「前期盲目堆砌硬件造成预算浪费」或「网关批量上线后突发 OOM 与磁盘写满」。所有估算必须同时覆盖**稳态负载**与**故障重连峰值**两个工况，并对核心资源施加不少于 `30%` 的安全冗余系数（`K_safe = 1.3`），同时确保在单 AZ 失效（`N - 1` 可用区降级）时剩余资源利用率不超过 `85%`。

### 2.1 连接数、吞吐量与存储容量精算公式

首先将规划接入的各型号网关折算为总标准网关当量 `SGU_total`：

$$\mathrm{SGU}_{\text{total}} = 0.4 \cdot N_{\text{410}} + 1.0 \cdot N_{\text{420}} + 2.5 \cdot N_{\text{420Pro}} + 12.0 \cdot N_{\text{510}} + 30.0 \cdot N_{\text{520}}$$

基于总当量与平均点位采样频次，各项核心资源按以下经过实测校准的工程公式核算：

1. **接入长连接与内存开销（`nebula-apigw` + `nebula-ingest` + `nebula-ctrl`）**：
   每台活跃网关维持 1 条控制面 gRPC（`9443`）长连接与 1 条遥测通道（MQTT/TLS `8883` 或复用 gRPC `9443`）。在 `v4.3` 下，每条 TLS 1.3 长连接在用户态与内核态（socket 缓冲区 `rmem`/`wmem`）合计占用约 `48 KB` 内存。因此接入层基线内存（GB）为：
   $$M_{\text{conn}}(\text{GB}) = \frac{2 \times N_{\text{gateway}} \times 48\,\text{KB}}{1024^2} \times 1.3 + M_{\text{pod\_base}}$$
   其中单副本基础常驻内存 `M_pod_base` 对 `nebula-ingest` 取 `1.2 GB`，单副本长连接硬上限建议控制在 `15,000` 条以内，以防单 Pod 重启触发过大重连尖峰。

2. **遥测写入吞吐（EPS）与 `nebula-ingest` CPU 核心数**：
   设第 $i$ 类网关台数为 $N_i$、每台平均上报帧率（条/秒）为 $f_i$，稳态总事件速率为 $\mathrm{EPS}_{\text{steady}} = \sum (N_i \cdot f_i)$。实测在 `v4.3` 开启 zstd 压缩与 Protobuf 批量帧下，`nebula-ingest` 每 1 vCPU 在 `70%` 目标利用率下可稳定处理 `3,200 EPS`（若客户端全部为未压缩 JSON over MQTT `8883`，该系数下降至 `1,900 EPS/vCPU`）。因此所需总 vCPU 核心数为：
   $$C_{\text{ingest}} = \left\lceil \frac{\mathrm{EPS}_{\text{steady}} \times K_{\text{burst}}}{\mathrm{EPS}_{\text{per\_core}}} \times \frac{Z}{Z - 1} \right\rceil$$
   其中 $Z$ 为承接业务流量的可用区数量（双活取 $Z = 2$，因此容灾乘数 $\frac{Z}{Z-1} = 2.0$），$K_{\text{burst}}$ 对常规场景取 `1.5`，若集群内 `NG-420 Pro` 占比超过 20% 则取 `2.2`。

3. **Elasticsearch `8.15` 热/温数据日增量与磁盘总量**：
   单条遥测明细事件平均原始 JSON 大小约 `680 B`，在 ES `8.15` 开启 `best_compression` 编解码与禁用非必要 `_source` 冗余字段后，索引膨胀系数约 `0.72`（含倒排索引与 doc_values）；含 1 份副本（`number_of_replicas = 1`）并预留 20% 水位安全线（防止触发 `cluster.routing.allocation.disk.watermark.low = 85%`）后，保留 $D$ 天所需的净存储空间（TB）为：
   $$S_{\text{ES}}(\text{TB}) = \frac{\mathrm{EPS}_{\text{steady}} \times 86400 \times 680 \times 0.72 \times 2 \times D}{1024^4 \times 0.80}$$
   单分片（Shard）大小严格控制在 `25 GB ～ 45 GB` 区间，单数据节点分片总数不超过 `20 × Heap_GB`（31GB 堆内存上限约 600 分片）。

4. **PostgreSQL `16` 连接池、TPS 与磁盘估算**：
   每台网关平均每分钟产生约 `0.25` 次元数据状态更新或审计记录（心跳保活已于 `v3.8+` 卸载至 Redis Sentinel，严禁直接写 PG），故稳态写 TPS 约为 `N_gateway × 0.0042`；结合批量配置下发与 OTA 进度回写，PG 主库应按 `10 × 稳态 TPS` 规划 IOPS。WAL 归档与 7 天 PITR 本地保留空间建议不少于数据本体的 `2.5` 倍。

**算例校准**：某能源客户计划接入 `6,000` 台 `NG-410`、`8,000` 台 `NG-420`、`1,500` 台 `NG-420 Pro`、`120` 台 `NG-510` 与 `20` 台 `NG-520`（共 `15,640` 台物理网关）。折算总当量为 `0.4×6000 + 1.0×8000 + 2.5×1500 + 12×120 + 30×20 = 16,190 SGU`。按平均稳态 `28,000 EPS`（Protobuf/gRPC 占比 70%，均值 `2,800 EPS/vCPU`）、双活容灾（`Z=2`）、`K_burst=1.5` 计算：`C_ingest = ceil((28000 × 1.5 / 2800) × 2) = 30 vCPU`，即分配 `4` 副本 × `8 vCPU`（跨两 AZ 各 2 副本，留 1 副本冗余推荐 6 副本）。Elasticsearch 日净存储（含副本与 80% 水位线）约为 `28000 × 86400 × 680 × 0.72 × 2 / (1024^4 × 0.8) = 2.69 TB/天`，若热数据存 14 天、温数据存 76 天，则需热存储 `38 TB`、温存储 `205 TB`。

### 2.2 网关断网重连风暴与突发缓冲规划

工业现场专线抖动或运营商基站切换会导致数千台网关在同一 10 秒窗口内集体离线并随即发起重连。如果不做分级防护，TLS 1.3 全握手（ECDHE-X25519 + ECDSA 验签）会在 5 秒内打满 `nebula-apigw` 与 `nebula-iam` 的 CPU，导致正常在线网关也被心跳超时误踢，形成「雪崩重连死循环」。

云端与网关侧必须联合配置三道缓冲防线：
1. **指数退避加全抖动（Full Jitter）**：`v4.0+` 网关固件默认开启 `reconnect_backoff = min(60s, 2^attempt) * rand(0.5, 1.0)`；针对仍停留在 `v3.6`/`v3.8` 的老旧 `NG-420` 节点，必须在云端 `nebula-apigw` 启用 `ConnectionRateLimit = 800 conn/s per pod` 与 TLS Session Resumption（PSK 票据有效期 2 小时），使 85% 以上的闪断重连跳过完整公钥验签。
2. **`NG-420 Pro` 72 小时 NVMe 缓存补传隔离**：单台 `NG-420 Pro` 满载断网 72 小时最多可积压 `128GB` 压缩缓存（有效空间按 80% 即 ~100GB）。当网络恢复时，若放任其全速回传，千台设备可瞬间灌爆 `nebula-ingest`。在 `v4.2+` 中，边缘网关上报历史补传帧时必须携带 gRPC Metadata `x-nebula-traffic-class: replay`，`nebula-ingest` 按配置中的 `replayQuotaRatio: 0.35` 对补传流量实施独立配额限速，确保实时遥测与紧急告警（`x-nebula-traffic-class: realtime`）始终优先占用至少 65% 的处理槽位。
3. **Redis Sentinel 会话平滑重建**：重连高峰期间设备上线事件写放大明显，需在 `nebula-ctrl` 中启用 `presence_batch_flush_ms = 200`，将单条 `HSET` 合并为管道批量提交，把 Redis 峰值 QPS 压低 70% 以上。

---

## 3. Kubernetes 与裸金属生产部署流程

生产部署严禁跳过宿主机基线核验直接拉起 Helm Chart。大量上线后出现的偶发 `502 Bad Gateway`、MQTT 幽灵断连或 ES 节点脱离集群，根因均在于 Linux `nf_conntrack` 溢出、`vm.max_map_count` 不足或时钟漂移超过 50ms。

### 3.1 宿主机内核调优、证书体系与分步初始化

本节给出从裸金属操作系统加固、内部 PKI 证书链生成、`nebula-operator` 离线部署到跨版本升级的完整生产作业规程。所有命令均已在 Rocky Linux 9.4 / Ubuntu 22.04 LTS + Kubernetes `v1.29`～`v1.31` 环境中通过 7×24 小时 20 万连接烤机验证。

#### 3.1.1 Linux 内核网络栈与文件句柄参数调优

在接入网关池（`edge-ingress-pool`）与数据存储池（`stateful-db-pool`、`es-hot-warm-pool`）上必须固化以下内核参数，并通过 `sysctl --system` 生效：
- **连接跟踪与端口复用**：将 `net.netfilter.nf_conntrack_max` 调至 `1048576`（同步调整 `nf_conntrack_buckets = 262144`），避免 `nebula-apigw` 与 `nebula-ingest` 在 `8883`/`9443` 承载 10 万级长连接时出现 `nf_conntrack: table full, dropping packet` 静默丢包；将 `net.ipv4.ip_local_port_range` 设为 `10240 65000`，同时开启 `net.ipv4.tcp_tw_reuse = 1`。
- **TCP 队列与长连接保活**：设置 `net.core.somaxconn = 32768`、`net.ipv4.tcp_max_syn_backlog = 32768`、`net.core.netdev_max_backlog = 32768` 抵御断网重连 SYN 洪峰；为防止中间防火墙提前回收空闲工业网关连接，配置 `net.ipv4.tcp_keepalive_time = 120`、`net.ipv4.tcp_keepalive_intvl = 15`、`net.ipv4.tcp_keepalive_probes = 4`。
- **内存与存储子系统**：Elasticsearch `8.15` 节点强制要求 `vm.max_map_count = 262144` 与 `vm.swappiness = 1`（彻底关闭操作系统 swap 分区，防止 JVM GC 停顿放大）；PostgreSQL `16` 节点建议设置 `vm.dirty_background_ratio = 5`、`vm.dirty_ratio = 15` 并关闭透明大页（Transparent Huge Pages = `never`），避免后台大页整理引发毫秒级毛刺。所有宿主机 `LimitNOFILE` 与 `fs.file-max` 均不得低于 `1048576`。

#### 3.1.2 内部 PKI 根证书、mTLS 轮转与端口防火墙矩阵

星穹云控采用三级 PKI 架构：**离线根 CA（Root CA，有效期 20 年，存放于 HSM 或离线加密盘）→ 在线中级 CA（Intermediate CA，有效期 5 年，由 `nebula-iam` 托管于 KMS）→ 终端实体证书（服务端 365 天，网关客户端 180 天，自动提前 30 天续签）**。

防火墙与安全组必须实行「默认拒绝 + 最小白名单」策略：
- **DMZ / 边缘接入区放行**：仅向工业网关网段开放 `443/TCP`（首次注册与 OpenAPI）、`8883/TCP`（MQTT/TLS 遥测）与 `9443/TCP`（gRPC 边缘通道）；若网关经由 WireGuard 专网回传，则仅在边界路由器放行 `51820/UDP`。
- **运维管理区放行**：仅向堡垒机与监控平台网段开放 `8443/TCP`（控制面 HTTPS 管理后台）、`8080/TCP`（内部 OpenAPI 调试，生产外网禁开）以及 `9108/TCP`（Prometheus `/metrics` 拉取）。
- **数据平面严格内网隔离**：PostgreSQL `5432`、Elasticsearch `9200`/`9300`、Redis `6379`/`26379` 仅允许同集群业务命名空间（`nebula-system`）通过 Kubernetes `NetworkPolicy` 互访，严禁暴露 NodePort 或公网 LB。

#### 3.1.3 Helm / nebula-operator 离线包安装与分阶段就绪检查

工业客户内网通常处于完全物理隔离状态。部署前须在跳板机校验离线资产包（`nebulacloud-bundle-v4.3.2-linux-amd64.tar.gz`）的 SHA-256 摘要，随后将镜像推送至私有 Harbor 仓库，并严格按「① 基础 CRD 与 Operator → ② 密钥与 PKI Secret → ③ 中间件（PG16 / Redis Sentinel / ES 8.15）→ ④ 核心业务组件」四阶段推进。严禁一次性并发拉起全部 Pod，以免 `nebula-ctrl` 在 PG16 尚未完成 Schema 迁移前进入 CrashLoopBackOff 耗尽重试配额。

#### 3.1.4 多版本跨代升级路径（v3.1 EOL 至 v4.3 GA）

星穹云控不支持跨越大版本直接原地升级，升级前必须核对网关固件兼容矩阵并执行强制版本跃迁路径：
- **`v3.1`（已于 2025-12-31 EOL）→ `v3.8` → `v4.0` → `v4.3`**：严禁从 `v3.1` 直接升至 `v4.x`。`v3.1` 使用旧版 PG13 与 ES 7.17 且无 `nebula-operator`，必须先升级至 `v3.8` 完成 Operator 纳管与数据表重构，再跃迁至 `v4.0` 启用 gRPC `9443` 协议与 PG16 逻辑复制切换，最后平滑滚动至 `v4.3`。
- **`v3.4` / `v3.6` → `v3.8` → `v4.1` → `v4.3`**：若集群仍存在大量 `NG-410` 网关，需特别注意 `NG-410` 固件功能演进终止于 `v4.2`（`v4.3` 仅下发 CVE 安全补丁），云端升至 `v4.3` 后须在 `nebula-ctrl` 保持 `legacy_proto_compat: "v4.2"` 开启，确保 `NG-410` 正常接入与接收安全补丁。
- **`v4.0` / `v4.1` / `v4.2` → `v4.3`**：支持通过 `nebula-operator` 原地零中断滚动升级，平均耗时 18～35 分钟，升级期间网关保持长连接不断或由双活实例在 5 秒内无缝重连。

| 平台版本 | 生命周期状态 | 依赖数据库与搜索引擎 | 核心架构与端口变更 | 网关硬件型号支持范围 | 升级前置约束与风险提示 |
| --- | --- | --- | --- | --- | --- |
| `v3.1` (LTS) | 已 EOL (`2025-12-31`) | PG 13 / ES 7.17 / Redis 6.2 | 单体 `nebula-ctrl` 含 OTA；仅 MQTT `8883` | `NG-410`, `NG-420`, `NG-510` | 禁止直升 `v4.x`；必须先迁移至 `v3.8` 并完成 PG 逻辑导出 |
| `v3.4` | 停止标准维护 | PG 14 / ES 7.17 / Redis 6.2 | 引入租户配额表；开放 `8080` 内部 OpenAPI | `NG-410`, `NG-420`, `NG-510` | 升级前须清理 `audit_log` 超过 180 天的未分区大表 |
| `v3.6` | 仅安全修复 | PG 14 / ES 8.6 / Redis 7.0 | 独立拆分 `nebula-ota`；首次支持 `NG-420 Pro` | `NG-410`, `NG-420`, `NG-420 Pro`, `NG-510` | 需提前为 `nebula-ota` 配置独立 S3/MinIO 存储桶 |
| `v3.8` | 过渡 LTS（必经跳板） | PG 15 / ES 8.11 / Redis 7.0 | 引入 `nebula-operator`；心跳卸载至 Redis；支持 `NG-520` | `NG-410`～`NG-520` 全系 | 跨代升级的法定中转版本，自动将 Helm Release 转为 CRD |
| `v4.0` | 维护中 | PG 16 (`5432`) / ES 8.13 / Redis 7.2 | 边缘全面启用 gRPC `9443`；强制 TLS 1.2+ | `NG-410`～`NG-520` 全系 | 须确保边界防火墙放行 `9443/TCP`，否则 `NG-510/520` 无法切流 |
| `v4.1` | 维护中 | PG 16 (`5432`) / ES 8.14 / Redis 7.2 | 增强 `nebula-alert` 一致性哈希分片；新增 `9108` 统一指标 | `NG-410`～`NG-520` 全系 | 升级后 Prometheus 采集端口由旧 `9090` 统一收敛至 `9108` |
| `v4.2` | 稳定维护 | PG 16 (`5432`) / ES 8.15 (`9200`) / Redis 7.2 | 新增 `x-nebula-traffic-class: replay` 补传限流；`NG-410` 功能终版 | `NG-410`～`NG-520` 全系 | `NG-410` 固件锁定在 `v4.2.x`，升级策略须排除功能大包 |
| `v4.3` (GA) | 当前推荐 GA | PG 16 (`5432`) / ES 8.15 (`9200`) / Redis 7.2 | `nebula-ingest` 零拷贝提速 38%；强制 TLS 1.3；TPM 2.0 证明 | `NG-420`～`NG-520` 全功能；`NG-410` 仅安全补丁 | 需开启 `legacy_proto_compat: v4.2` 兼容现网 `NG-410` |
| `NG-410` 固件约束 | 功能冻结于 `v4.2` | 端侧 SQLite 轻量缓冲 | 2C ARM64 / 2GB RAM / 16GB eMMC 窄资源约束 | 仅限 DIN 导轨轻量接入 | 严禁下发 `> 48MB` 全量镜像，必须走差分 OTA 分片 |
| `NG-420 Pro` 约束 | 活跃支持至 `v4.3` | 端侧 128GB NVMe 72h 缓存 | 8C ARM64 + 6 TOPS NPU / 双 5G/LTE | 边缘推理与高可靠回传 | 云端必须启用 `replayQuotaRatio ≤ 0.35` 防补传雪崩 |
| `NG-520` 约束 | 活跃支持至 `v4.3` | 2×512GB NVMe RAID1 + TPM 2.0 | 16C x86_64 / 32GB ECC / 40Gbps 吞吐 | 大型园区核心汇聚 | 接入 `v4.3` 集群须预先在 `nebula-iam` 导入 EK 公钥白名单 |

以下为生产环境宿主机内核加固、离线镜像装载与 `nebula-operator` 分阶段部署的标准执行脚本：

```bash
#!/usr/bin/env bash
set -euo pipefail

# 1. 配置宿主机内核网络与内存参数（接入池与存储池通用基线）
cat <<'EOF' | sudo tee /etc/sysctl.d/99-nebulacloud-prod.conf
# 提升连接跟踪与监听队列上限，应对 10 万级 MQTT/gRPC 断网重连风暴
net.netfilter.nf_conntrack_max = 1048576
net.core.somaxconn = 32768
net.ipv4.tcp_max_syn_backlog = 32768
net.core.netdev_max_backlog = 32768
net.ipv4.ip_local_port_range = 10240 65000
net.ipv4.tcp_tw_reuse = 1
net.ipv4.tcp_keepalive_time = 120
net.ipv4.tcp_keepalive_intvl = 15
net.ipv4.tcp_keepalive_probes = 4
# 满足 Elasticsearch 8.15 mmap 要求并禁止 Swap 引发 GC 抖动
vm.max_map_count = 262144
vm.swappiness = 1
fs.file-max = 1048576
EOF
sudo sysctl --system
sudo swapoff -a

# 2. 校验离线安装包完整性并推送镜像至私有 Harbor 仓库
BUNDLE_FILE="/opt/packages/nebulacloud-bundle-v4.3.2-linux-amd64.tar.gz"
REGISTRY="registry.internal.nebulacloud.local:5000"
sha256sum -c "${BUNDLE_FILE}.sha256"
tar -xzf "${BUNDLE_FILE}" -C /opt/nebulacloud-v4.3.2
/opt/nebulacloud-v4.3.2/bin/nebula-img-sync --dir /opt/nebulacloud-v4.3.2/images --target "${REGISTRY}/nebula"

# 3. 阶段一：创建命名空间、导入中级 CA 证书并安装 nebula-operator
kubectl create namespace nebula-system --dry-run=client -o yaml | kubectl apply -f -
kubectl -n nebula-system create secret tls nebula-intermediate-ca \
  --cert=/etc/nebula-pki/intermediate-ca.crt \
  --key=/etc/nebula-pki/intermediate-ca.key \
  --dry-run=client -o yaml | kubectl apply -f -

helm upgrade --install nebula-operator /opt/nebulacloud-v4.3.2/charts/nebula-operator \
  --namespace nebula-system \
  --set image.repository="${REGISTRY}/nebula/nebula-operator" \
  --set image.tag="v4.3.2" \
  --set replicaCount=2 \
  --wait --timeout 5m

# 4. 阶段二：下发 NebulaCluster CR 并按序等待中间件与控制面就绪
kubectl apply -f /opt/nebulacloud-v4.3.2/manifests/nebula-prod-cn-east.yaml
kubectl -n nebula-system wait --for=condition=DatastoresReady nebulacluster/nebula-prod-cn-east --timeout=15m
kubectl -n nebula-system wait --for=condition=Ready nebulacluster/nebula-prod-cn-east --timeout=10m

# 5. 阶段三：验证核心端口与 Prometheus 9108 指标端点健康状态
for svc in nebula-apigw nebula-ctrl nebula-ingest nebula-iam nebula-ota; do
  kubectl -n nebula-system exec deploy/"${svc}" -- curl -sf http://127.0.0.1:9108/metrics | grep -q "nebula_build_info"
  echo "[OK] ${svc} metrics endpoint :9108 verified."
done
```

---

## 4. 弹性扩缩容、反亲和调度与限流保护

静态部署基线只能保障常规稳态运行；在季度检修、产线集中复工或大面积电网波动期间，遥测吞吐与告警计算量可能在 3 分钟内暴涨 3 倍以上。星穹云控通过指标驱动弹性伸缩（KEDA + HPA）、中断预算保护（PDB）与多租户分级限流三层机制，确保集群在极端冲击下保持「优雅降级而非雪崩崩溃」。

### 4.1 HPA/KEDA 指标驱动扩缩容与 PDB 保护

传统的仅依赖 CPU 利用率的 Kubernetes HPA 在物联网长连接场景下存在明显滞后：当大量 MQTT/gRPC 帧涌入内存队列但尚未触发满核加密运算时，延迟已开始飙升。因此 `v4.1+` 统一接入 Prometheus `9108` 采集的业务黄金指标，由 KEDA 执行前置触发扩容。

#### 4.1.1 nebula-apigw 与 nebula-ingest 动态扩容阈值

- **`nebula-apigw`**：以 `CPU 利用率 ≥ 65%` 或 `单 Pod 活跃 TLS 连接数 ≥ 12,000` 或 `控制面 8443 P99 延迟 ≥ 150ms` 任一条件触发扩容；扩容步长采用激进策略（每 60 秒允许增加 50% 副本或至少 2 个副本），缩容冷却窗口强制设为 `600 秒`（10 分钟）且每次仅缩减 1 个副本，并在缩容前执行 `preStop` 优雅排空（发送 HTTP/2 `GOAWAY` 帧，等待 `45 秒` 让网关平滑迁移连接）。
- **`nebula-ingest`**：以 `nebula_ingest_queue_depth_ratio ≥ 0.65`（内部环形缓冲区水位超过 65%）或 `单 Pod 处理速率 ≥ 22,000 EPS` 为核心扩容信号；当 `NG-420 Pro` 集群进入断网补传阶段导致 `replay` 队列积压超过 30 秒时，自动拉起临时弹性副本，最大副本数受限于接入节点池剩余可调度核数与下游 ES 8.15 批量写入并发上限（防止上游扩太大反过来压垮 ES 线程池）。

#### 4.1.2 有状态组件垂直扩容与零中断滚动策略

PostgreSQL `16`、Elasticsearch `8.15` 与 Redis Sentinel 严禁配置自动水平缩容。所有无状态业务与有状态节点均必须配置 `PodDisruptionBudget`（PDB），保证在 Kubernetes 节点排空（`kubectl drain`）或宿主内核打补丁时：
- `nebula-apigw`、`nebula-ingest`、`nebula-ctrl` 至少保持 `minAvailable: 66%`；
- PostgreSQL `16` 与 Redis Sentinel 保持 `maxUnavailable: 1`，且 `nebula-operator` 在检测到主库所在节点被标记 `Unschedulable` 时，先触发 Patroni `switchover` 将主角色切至同步备库，待流复制位点追平后再驱逐原主 Pod；
- Elasticsearch `8.15` 滚动重启前，Operator 自动将 `cluster.routing.allocation.enable` 临时置为 `primaries`，避免短暂重启触发 TB 级分片跨节点无效搬迁。

```yaml
# 1. nebula-ingest 基于业务队列水位与 EPS 的 KEDA 弹性伸缩策略
apiVersion: keda.sh/v1alpha1
kind: ScaledObject
metadata:
  name: nebula-ingest-scaler
  namespace: nebula-system
spec:
  scaleTargetRef:
    name: nebula-ingest
  pollingInterval: 15
  cooldownPeriod: 600
  minReplicaCount: 8
  maxReplicaCount: 24
  advanced:
    horizontalPodAutoscalerConfig:
      behavior:
        # 2. 扩容敏捷，缩容保守，防止重连抖动引起副本乒乓振荡
        scaleUp:
          stabilizationWindowSeconds: 30
          policies:
            - type: Percent
              value: 50
              periodSeconds: 60
        scaleDown:
          stabilizationWindowSeconds: 600
          policies:
            - type: Pods
              value: 1
              periodSeconds: 180
  triggers:
    - type: prometheus
      metadata:
        serverAddress: http://prometheus-operated.monitoring.svc:9090
        metricName: nebula_ingest_queue_depth_ratio
        # 3. 采集 :9108 暴露的队列水位，超过 65% 即刻前置扩容
        query: avg(nebula_ingest_queue_depth_ratio{namespace="nebula-system"})
        threshold: "0.65"
    - type: prometheus
      metadata:
        serverAddress: http://prometheus-operated.monitoring.svc:9090
        metricName: nebula_ingest_eps_per_pod
        query: avg(rate(nebula_ingest_events_total{namespace="nebula-system"}[1m]))
        threshold: "22000"
---
# 4. 关键接入组件中断预算保护，防止滚动维护同时驱逐过多副本
apiVersion: policy/v1
kind: PodDisruptionBudget
metadata:
  name: nebula-ingest-pdb
  namespace: nebula-system
spec:
  minAvailable: "66%"
  selector:
    matchLabels:
      app.kubernetes.io/name: nebula-ingest
```

### 4.2 多租户配额隔离与过载熔断机制

在多厂区或多事业部共享同一套 NebulaCloud 集群时，单个租户的错误脚本（例如循环调用 OpenAPI 批量下发配置或将某台 `NG-510` 采样周期误改为 `10ms`）可能挤占全局资源。平台通过 `NebulaTenantQuota` CRD 强制实施租户级资源围栏。

#### 4.2.1 租户级连接数与写入速率配额

每个租户在 `nebula-iam` 与 `nebula-apigw` 中均绑定四项硬配额：最大在线网关数（`max_devices`）、OpenAPI `443` 突发请求率（默认 `200 req/s`，突发桶 `400`）、遥测写入配额（`max_eps`，超限后优先丢弃低优先级诊断遥测并向客户端返回 gRPC `RESOURCE_EXHAUSTED` + `Retry-After` 退避头）、以及单租户 ES 每日索引上限。配额状态通过 Redis Sentinel 集群中的滑动窗口 Lua 脚本原子扣减，单次判定耗时 `< 0.8ms`。

#### 4.2.2 边缘 OTA 并发下载带宽整形（nebula-ota）

固件发布往往是生产集群带宽突增的最大诱因。以 `NG-520` 为例，单份全量固件镜像约 `420 MB`；若同时向 1,000 台机架网关推送，出口带宽将瞬间冲破 40 Gbps。`nebula-ota` 强制执行三层整形：
1. **差分优先**：`v3.8+` 默认生成 bsdiff/zstd 增量补丁包，体积压缩至全量包的 `12%～18%`；
2. **分批灰度门禁**：强制遵循 `1%（金丝雀，观察 30 分钟）→ 10% → 30% → 100%` 四段推进，若任意批次固件启动失败率或健康回传超时率超过 `2%`，`nebula-ota` 自动熔断暂停任务并触发 P1 告警；
3. **机房出口总带宽封顶**：全局下载速率默认限制在机房上联带宽的 `30%` 以内，避免 OTA 流量抢占 `8883`/`9443` 实时告警链路。

---

## 5. 集群上线验收、故障演练与应急回滚

任何新建或完成跨版本升级的生产集群，在正式切入真实工业网关流量之前，必须通过全链路合成压测与三项破坏性高可用演练，并留存完整的 Prometheus 指标快照与应急回滚验证记录。

### 5.1 混沌压测验收指标与典型故障处置

验收使用官方压测器 `nebula-bench` 模拟真实混合比例的 `NG-410`/`NG-420`/`NG-420 Pro`/`NG-510`/`NG-520` 设备行为，持续加压 4 小时稳态 + 30 分钟 2 倍断网重连脉冲。通过标准如下：`8443` 控制面 P99 ≤ `120ms`、`9443` 边缘 gRPC 写入端到端延迟 P99 ≤ `250ms`、消息零丢失（丢包率 = `0`）、`nebula-alert` 告警触发端到端延迟 ≤ `5s`、PostgreSQL `16` 主备复制延迟 ≤ `10MB`、Elasticsearch `8.15` 写入拒绝数（`rejected`）为 `0`。

#### 5.1.1 单可用区断电与控制面主节点切换验收

双活集群上线前必须现场执行两项真实断网/断电破坏测试：
- **演练 A（PostgreSQL 主库与 Redis 主节点所在 AZ 整区断电）**：直接断开 AZ-A 物理交换机上联口或隔离整区节点。验收指标：Patroni 在 `≤ 25s` 内将 AZ-B 同步备库提升为新主（`RPO = 0`，事务零回滚丢失）；Redis Sentinel 在 `≤ 10s` 内完成主从切换；在线网关在 `45s` 内全部迁移至 AZ-B 的 `nebula-apigw`/`nebula-ingest`，告警引擎持续出警不中断。
- **演练 B（大规模 `NG-420 Pro` 断网补传冲击）**：人为阻断 2,000 台模拟 `NG-420 Pro` 节点 2 小时后恢复链路，核验 `nebula-ingest` 的 `replayQuotaRatio = 0.35` 生效，实时通道 P99 延迟增幅不超过 `20%`，KEDA 在 90 秒内自动拉起扩容副本并于补传完成后 10 分钟平稳缩容。

#### 5.1.2 常见部署故障模式与根因排查清单

1. **现象：`nebula-ingest` 频繁 OOMKilled（Exit Code 137），但均值流量不高**
   - **根因**：下游 Elasticsearch `8.15` 出现 GC 长停顿或磁盘触发 `85%` 只读水位，导致 `nebula-ingest` 内存批量刷盘缓冲区持续膨胀。
   - **处置**：立即检查 ES `_cat/allocation?v` 与 `_nodes/stats/thread_pool`；临时降低 `replayQuotaRatio` 至 `0.10`，启用 `nebula-ingest` 本地磁盘溢出队列（`spill_to_disk: true`），待 ES 扩容或清理旧索引解除只读锁后自动排空。
2. **现象：`NG-410` 网关升级云端至 `v4.3` 后集体无法重连，报错 `TLS handshake alert: protocol_version`**
   - **根因**：`v4.3` 默认启用 `tlsMinVersion: TLSv1.3`，而部分未升至 `v4.2.5` 的老批次 `NG-410` 仅支持 TLS 1.2 密码套件。
   - **处置**：在 `NebulaCluster` CR 中为老网关专属监听端口开启过渡兼容策略，或分批通过 `nebula-ota` 将 `NG-410` 升级至 `v4.2.8` 后再切回强制 TLS 1.3。
3. **现象：跨 AZ 升级期间 `nebula-operator` 卡在 `WaitingForPatroniSync`**
   - **根因**：AZ 间链路出现丢包导致同步备库流复制滞后超过 `128MB`，Operator 安全门禁拒绝强行切主。
   - **处置**：严禁手动删除 Pod 强切；先排查跨 AZ 链路 MTU 与丢包，确认 `pg_stat_replication` 中 `replay_lag` 降至 1 秒内后，Operator 将自动恢复升级流程。

```bash
#!/usr/bin/env bash
set -euo pipefail

# 1. 启动混合型号压测（15,000 台等效网关，持续 30 分钟，开启 30% 断网补传流量）
nebula-bench run \
  --target-grpc "edge.prod.nebulacloud.local:9443" \
  --target-mqtt "mqtt.prod.nebulacloud.local:8883" \
  --profile "NG-410:6000,NG-420:7000,NG-420Pro:1500,NG-510:120,NG-520:20" \
  --duration 30m \
  --replay-injection-ratio 0.30 \
  --metrics-listen ":9108"

# 2. 检查 Patroni 主备同步与 ES 8.15 集群健康及写入拒绝数
kubectl -n nebula-system exec pg-nebula-0 -- patronictl list
kubectl -n nebula-system exec es-hot-0 -- curl -sk -u "elastic:${ES_PASS}" \
  "https://127.0.0.1:9200/_cluster/health?pretty"
kubectl -n nebula-system exec es-hot-0 -- curl -sk -u "elastic:${ES_PASS}" \
  "https://127.0.0.1:9200/_cat/thread_pool/write?v&h=node_name,active,queue,rejected"

# 3. 若升级验收未达标，触发 nebula-operator 受控回滚至上一个已验证快照版本
kubectl -n nebula-system patch nebulacluster nebula-prod-cn-east \
  --type merge -p '{"spec":{"version":"v4.2.6","rollbackMode":"controlled"}}'

# 4. 实时观测回滚状态并确认控制面 8443 与网关长连接恢复
kubectl -n nebula-system rollout status deploy/nebula-apigw --timeout=5m
kubectl -n nebula-system rollout status deploy/nebula-ctrl --timeout=5m
kubectl -n nebula-system get nebulacluster nebula-prod-cn-east -o jsonpath='{.status.phase}{"\n"}'
```
