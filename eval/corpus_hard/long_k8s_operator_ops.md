# Kubernetes Operator 运维、弹性伸缩与故障自愈手册

> 适用平台：星穹云控平台（NebulaCloud `v3.1`–`v4.3`）与 `nebula-operator` 编排控制器（Kubernetes `1.27`–`1.31`）  
> 文档编号：`NC-K8S-OPS-2026-112`  
> 适用对象：云原生平台工程师、K8s 集群管理员、SRE 自动化运维团队  
> 覆盖范围：CRD 全生命周期管理、多维弹性伸缩（HPA/VPA/KEDA）、PDB 与拓扑防雪崩、故障自愈状态机及灰度升级

## 1. NebulaCloud 云原生架构与 Operator 设计原理

星穹云控平台（NebulaCloud）在云端与大型园区私有云环境中全面运行于 Kubernetes 之上，由专用控制器 **`nebula-operator`** 统一接管 `nebula-apigw`、`nebula-ctrl`、`nebula-ingest`、`nebula-search`、`nebula-alert`、`nebula-iam`、`nebula-ota` 七大业务服务以及底层 PostgreSQL 16（`5432`）、Elasticsearch 8.15（`9200`）、Redis Sentinel（`6379`/`26379`）的声明式编排。与传统 Helm 静态渲染不同，`nebula-operator` 基于 Controller-Runtime 实现了持续调谐循环（Reconciliation Loop），能够实时感知节点失联、边缘重连洪峰、证书临期及版本漂移，自动执行闭环修复，将大规模云控集群的人工干预率降低 85% 以上。

### 1.1 控制器架构与核心 CRD 资源模型

`nebula-operator` 以双副本 Active-Standby 模式部署在 `nebula-system` 命名空间中，通过 Kubernetes `coordination.k8s.io/v1` Lease 对象完成毫秒级选主，并对外暴露标准 Prometheus `/metrics`（端口 `9108`）与健康探针 `/healthz`（`8081`）。自 `v4.0` 起，控制器引入了**分片调谐器（Sharded Reconciler）**与**准入校验 Webhook（Validating/Mutating Webhook）**，在资源提交至 API Server 阶段即拦截非法端口冲突、越界内存配额及不兼容固件版本声明。

#### 1.1.1 核心 CRD 对象与依赖拓扑

平台共定义 5 类核心自定义资源（API Group：`platform.nebula.io/v1alpha3`，兼容 `v1alpha2` 转换 Webhook），彼此按严格有向无环图（DAG）顺序调谐：

- **`NebulaCluster`**：顶层集群根对象，声明版本（`v3.8`–`v4.3`）、跨可用区拓扑（单区/同城双活/两地三中心）、全局 TLS PKI 签发源及有状态存储类（StorageClass）。
- **`NebulaEdgePool`**：面向南向边缘接入的专属资源池对象，精细编排 `nebula-ingest`（MQTT/TLS `8883`、gRPC `9443`）的连接配额、BGP（`179`）LoadBalancer 宣告策略以及按网关型号（`NG-410` / `NG-420` / `NG-420 Pro` / `NG-510` / `NG-520`）隔离的流量池标签。
- **`NebulaDataTier`**：封装 PG16（`5432`）、ES 8.15（`9200`）与 Redis Sentinel（`6379`/`26379`）的副本数、冷热分层磁盘规格、自动快照策略及跨中心同步开关。
- **`NebulaUpgradePlan`**：声明式灰度发布与滚动升级计划，控制控制面无损滚动节奏与 `nebula-ota` 边缘固件分批推送窗口，支持遇错自动熔断回滚。
- **`NebulaHealPolicy`**：定义故障自愈规则、熔断冷却时间（Cooldown）、自动驱逐配额上限及人工审批门禁，防止极端雪崩期自愈控制器产生“越修越坏”的正反馈震荡。

#### 1.1.2 核心微服务端口、探针与资源基线矩阵

运维人员在排障与容量规划时，必须严格参照下表核对各微服务容器的端口映射、健康探针阈值、最小副本数与防中断预算（PDB）：

| 组件名称 | 暴露端口与协议 | 最小副本数（生产） | 探针类型与失败阈值 | PDB 策略（`minAvailable`） | CPU / 内存 Request-Limit 基线 | 拓扑反亲和与调度约束 |
| --- | --- | --- | --- | --- | --- | --- |
| `nebula-apigw` | HTTPS `443` / HTTP `8080` / Metrics `9108` | `3`（跨 3 AZ） | HTTP `/readyz` 3s×3 | `67%`（至少留 2 副本） | `2C/4Gi` – `8C/12Gi` | 强制跨区 `topologySpreadConstraints` |
| `nebula-ctrl` | HTTPS `8443` / Metrics `9108` | `3`（跨 3 AZ） | HTTPS `/healthz` 5s×3 | `minAvailable: 2` | `2C/4Gi` – `8C/16Gi` | 禁止与 ES Data 同宿主机混部 |
| `nebula-ingest` | MQTT `8883` / gRPC `9443` / Metrics `9108` | `6`（按池分片） | gRPC Health 5s×3 | `maxUnavailable: 1` | `4C/8Gi` – `16C/32Gi` | 绑定高网速网卡节点 + NUMA 亲和 |
| `nebula-search` | HTTP/TLS `9200`（后端 ES） / `9108` | `3`（查询代理） | HTTP `/readyz` 5s×3 | `minAvailable: 2` | `2C/4Gi` – `8C/16Gi` | 优先调度至与 ES Coordinating 同区 |
| `nebula-alert` | HTTPS `8443` / Metrics `9108` | `3`（分片高可用） | HTTP `/healthz` 5s×3 | `minAvailable: 2` | `1C/2Gi` – `4C/8Gi` | 强制跨节点反亲和，防止告警单点 |
| `nebula-iam` | HTTPS `8443` / Metrics `9108` | `3` | HTTP `/readyz` 3s×3 | `minAvailable: 2` | `1C/2Gi` – `4C/8Gi` | 绑定机密安全节点污点 `tier=security` |
| `nebula-ota` | HTTPS `8443` / Metrics `9108` | `2` | HTTP `/healthz` 10s×3 | `minAvailable: 1` | `1C/2Gi` – `4C/8Gi` | 挂载高带宽对象存储网关侧节点 |
| `nebula-operator` | Metrics `9108` / Webhook `9443` | `2`（Lease 选主） | HTTP `/healthz` 10s×3 | `minAvailable: 1` | `500m/1Gi` – `2C/4Gi` | 独占控制面污点节点，优先最高 QoS |
| `pg16-cluster` | TCP `5432` / Patroni `8008` | `3`（1 主 2 从） | Patroni HTTP 5s×3 | `minAvailable: 2` | `8C/32Gi` – `16C/64Gi` | Local NVMe PV + 强跨区反亲和 |
| `es815-hot` | HTTP/TLS `9200` / Transport `9300` | `6`（Hot 数据层） | HTTP `/_cluster/health` | `maxUnavailable: 1` | `8C/64Gi` – `16C/64Gi` | 独占 NVMe 节点 + `memory_lock=true` |
| `redis-sentinel` | TCP `6379` / Sentinel `26379` | `3` Data + `5` Sentinel | `redis-cli ping` 5s×3 | `minAvailable: 2` | `2C/8Gi` – `4C/16Gi` | 严格分散于 3 个物理故障域 |
| `nebula-wg-relay` | WireGuard UDP `51820` / BGP `179` | `4`（边缘隧道中继） | UDP 探活 + BGP 会话 | `minAvailable: 3` | `2C/4Gi` – `8C/8Gi` | `hostNetwork: true`，承接 `NG-410`..`520` |

## 2. 声明式 CRD 编排规范与生产级 Manifest 实践

在大型生产集群中，手工修改 Deployment 或 StatefulSet 极易导致配置漂移并在下次 Operator 调谐时被覆盖。星穹平台强制实行**“一切变更走 CRD + GitOps 审计”**原则，同时通过状态子资源（`.status.conditions`）向监控大盘与值班台精确暴露每个调谐阶段的健康状态。

### 2.1 `NebulaCluster` 与 `NebulaEdgePool` 深度编排及生命周期调谐

`nebula-operator` 内部维护了一套确定性有限状态机（FSM），将集群生命周期划分为 `Initializing` → `BootstrappingData` → `Running` → `Upgrading` → `Healing` → `Degraded` 六大主态。理解状态机流转、Finalizer 保护机制以及边缘连接池分片策略，是运维工程师排查卡死调谐与避免误删有状态卷的关键。

#### 2.1.1 调谐循环并发控制、指数退避与 Finalizer 安全锁

早期 `v3.6` 版本的 Operator 在单集群管理超过 200 个租户命名空间时，偶发因单一异常 StatefulSet 反复报错导致工作队列（Workqueue）饥饿，拖慢其他健康服务的伸缩响应。自 `v4.0` 起，`nebula-operator` 引入三项稳定性增强：

1. **按资源类型隔离独立 Workqueue 与并发度**：有状态数据层（`NebulaDataTier`）强制串行调谐（`MaxConcurrentReconciles = 1`），防止同时触发 PG16 与 ES 8.15 滚动重启；无状态接入与业务层（`NebulaEdgePool`、`nebula-apigw`）开启 8 并发调谐，且采用带抖动的指数退避队列（`BaseDelay = 200ms`，`MaxDelay = 120s`），彻底杜绝异常对象刷爆 kube-apiserver。
2. **多级 Finalizer 防误删保护**：所有 `NebulaCluster` 与 `NebulaDataTier` 对象在创建瞬间自动注入 `finalizers.platform.nebula.io/pvc-protection` 与 `finalizers.platform.nebula.io/dr-guard`。若运维人员误执行 `kubectl delete nebulacluster prod`，控制器会立即阻断删除并校验对象是否带有显式注解 `nebula.io/confirm-destroy-token`；在未完成 PG16 最终逻辑备份与 `nebula-ota` 活跃固件批次排空前，底层 PVC 与 KMS 密钥引用绝不会被垃圾回收器（GC）级联清理。
3. **版本演进与遗留网关兼容隔离**：针对仍存在已 EOL（2025-12-31）的 `v3.1` 遗留 `NG-420`/`NG-510` 现场网关或最高仅支持 `v4.2` 功能固件的 `NG-410` 网关，`NebulaEdgePool` 允许通过 `deviceSelector` 定义独立兼容池。兼容池自动降级 TLS 密码套件白名单至兼容基线并关闭 gRPC HTTP/2 多路复用帧压缩，同时将主连接池（承接 `v3.8`–`v4.3` 的 `NG-420 Pro`、`NG-510`、`NG-520`）锁定在 TLS 1.3 + Protobuf/zstd 高性能通道，实现新旧网关流量物理隔离与互不干扰。

#### 2.1.2 生产级 `NebulaCluster` 与 `NebulaEdgePool` 完整 CRD 清单

以下 YAML 展示了 NebulaCloud `v4.3` 在三可用区生产集群中的标准 `NebulaCluster` 与 `NebulaEdgePool` 声明规范（包含 PDB、拓扑分布、有状态层与边缘网关分池配置）：

```yaml
# ==============================================================================
# 星穹云控平台 (NebulaCloud v4.3) 生产环境核心 CRD 声明模板
# 提交前须经准入 Webhook 校验，严禁直接 kubectl edit 底层 StatefulSet
# ==============================================================================
apiVersion: platform.nebula.io/v1alpha3
kind: NebulaCluster
metadata:
  name: nebula-prod-east
  namespace: nebula-prod
  annotations:
    # 1. 开启 GitOps 漂移自动纠偏与变更审计记录
    nebula.io/drift-remediation: "enforce"
    nebula.io/change-ticket: "CHG-2026-0419"
spec:
  version: "v4.3.2"
  topologyMode: "multi-az-active"
  zones: ["az-a", "az-b", "az-c"]

  # 2. 控制面组件统一声明（端口 8443/443/8080 与 Prometheus 9108）
  controlPlane:
    apigw:
      replicas: 4
      ports: { https: 443, http: 8080, metrics: 9108 }
      pdbMinAvailable: "75%"
    ctrl:
      replicas: 3
      ports: { https: 8443, metrics: 9108 }
      pdbMinAvailable: 2
    alert:
      replicas: 3
      evaluationInterval: "5s"
      pdbMinAvailable: 2
    iam:
      replicas: 3
      mfaEnforced: true
      pdbMinAvailable: 2
    ota:
      replicas: 2
      # 限制单批固件下发并发度，避免边缘 NG-410/420 链路拥塞
      maxConcurrentRollouts: 500

  # 3. 有状态数据层声明（PG16 5432 / ES 8.15 9200 / Redis Sentinel 6379/26379）
  dataTier:
    postgres:
      version: "16.4"
      port: 5432
      replicas: 3
      storageClassName: "local-nvme-raid1"
      storageSize: "1Ti"
      synchronousStandbyCount: 1
    elasticsearch:
      version: "8.15.2"
      port: 9200
      hotReplicas: 6
      warmReplicas: 4
      jvmHeap: "30g"
      gcAlgorithm: "ZGCGenerational"
    redisSentinel:
      port: 6379
      sentinelPort: 26379
      dataReplicas: 3
      sentinelReplicas: 5
---
apiVersion: platform.nebula.io/v1alpha3
kind: NebulaEdgePool
metadata:
  name: edge-pool-high-throughput
  namespace: nebula-prod
spec:
  clusterRef: "nebula-prod-east"
  # 4. 承接 NG-420 Pro / NG-510 / NG-520 高吞吐边缘网关连接池
  targetHardwareModels:
    - "NG-420 Pro"
    - "NG-510"
    - "NG-520"
  supportedFirmwareRange: ">=v3.8.0 <=v4.3.99"
  ingress:
    mqttTlsPort: 8883
    grpcPort: 9443
    wireguardPort: 51820
    bgpAsn: 65101
    bgpPort: 179
  # 5. 边缘长连接优雅排空与防雷群退避参数
  drainPolicy:
    gracePeriodSeconds: 180
    redirectJitterMinSeconds: 5
    redirectJitterMaxSeconds: 90
  resources:
    requests:
      cpu: "4"
      memory: "8Gi"
    limits:
      cpu: "16"
      memory: "32Gi"
```

#### 2.1.3 声明式灰度升级（`NebulaUpgradePlan`）与零中断滚动策略

云端组件与有状态中间件的升级是 K8s 运维中最高频的变更场景。`nebula-operator` 严禁对全集群执行一次性并行升级，而是按严格分层顺序推进：**先升 CRD Schema 与 Operator 自身 → 再升只读组件（`nebula-search`、`nebula-alert`）→ 再升控制面（`nebula-iam`、`nebula-ctrl`、`nebula-apigw`）→ 最后按分片批次滚动接入面（`nebula-ingest`）与有状态层（PG16 先升备库再 Switchover 切主升旧主）**。

在滚动 `nebula-ingest` 期间，每个 Pod 在收到 `SIGTERM` 后由 `preStop` Hook 执行长达 150 秒的优雅排空：首先将 `/readyz` 置为失败使 K8s EndpointSlice 与 BGP（`179`）停止向其分配新连接；随后按每秒 `1,500` 条速率分批向在线网关发送 MQTT `0x8B`（Server Moved）或 gRPC `GOAWAY` 帧，触发现场 `NG-420 Pro`、`NG-510`、`NG-520` 平滑重连至已完成升级的新版本 Pod；待在途 TCP 连接归零后容器再正常退出。实测 20 万台在线网关全集群从 `v4.2` 滚动升级至 `v4.3` 耗时约 18 分钟，期间无单条工业遥测丢数，控制面 `8443` 接口成功率维持在 `99.999%`。

#### 2.1.4 常见 Operator 调谐卡死与状态异常排查命令

当发现 `NebulaCluster` 长期停留在 `Upgrading` 或 `Reconciling` 状态时，运维人员应按以下顺序快速提取事件链、控制器日志与 Webhook 拒绝记录：

```bash
# ==============================================================================
# NebulaCloud Operator 调谐异常与资源卡死快速定位命令集
# ==============================================================================
# 1. 查看集群顶层状态机、Condition 报错原因及最新调谐代次 (observedGeneration)
kubectl -n nebula-prod get nebulacluster nebula-prod-east -o custom-columns=\
NAME:.metadata.name,PHASE:.status.phase,VER:.spec.version,GEN:.metadata.generation,OBS_GEN:.status.observedGeneration
kubectl -n nebula-prod describe nebulacluster nebula-prod-east | tail -n 40

# 2. 检索 nebula-operator 主控副本调谐错误日志（过滤特定 reconcileID）
LEADER_POD=$(kubectl -n nebula-system get lease nebula-operator-lock -o jsonpath='{.spec.holderIdentity}')
kubectl -n nebula-system logs "${LEADER_POD}" --since=15m | grep -E "ERROR|reconcile_failed|pdb_blocked"

# 3. 检查是否因 PDB 配额耗尽或 PVC 绑定失败阻塞了滚动驱逐
kubectl -n nebula-prod get pdb -o wide
kubectl -n nebula-prod get events --sort-by='.lastTimestamp' --field-selector type=Warning | tail -n 20

# 4. 查询 Operator 自身 Prometheus 9108 暴露的调谐队列深度与错误计数
kubectl -n nebula-system exec "${LEADER_POD}" -- \
  wget -qO- http://127.0.0.1:9108/metrics | grep -E "^controller_runtime_reconcile_errors_total|^workqueue_depth"
```

## 3. 多维弹性伸缩体系（HPA / VPA / KEDA）与防震荡治理

工业物联网负载并非平滑正弦曲线，而是兼具**可预测班次周期（如工厂早 8 点开机峰值）**与**不可预测突发洪峰（如区域雷击断电后 15 万台网关 2 分钟内集体上线重连、或突发产线异常触发海量 `nebula-alert` 联动与大屏全文检索）**。单一依赖传统 CPU 利用率 HPA 存在严重滞后——当 `nebula-ingest` 的连接数或内存已逼近危险水位时，CPU 可能尚不足 50%，导致扩容为时已晚直接引发 OOMKilled。

### 3.1 基于自定义业务指标的 KEDA + HPA 协同伸缩实战

星穹平台 `v4.1+` 构建了**“边缘连接数 + 队列积压 + 检索延迟 + CPU/内存四维联合驱动”**的弹性伸缩体系，并针对“快扩慢缩、禁止 HPA 与 VPA 冲突”制定了严格的工程红线，彻底消除扩缩容乒乓振荡（Flapping）。

#### 3.1.1 按组件负载特征定制多维伸缩指标

不同微服务瓶颈维度迥异，严禁一刀切套用 `CPU > 70%` 模板：

1. **`nebula-ingest`（MQTT `8883` / gRPC `9443`）**：以 Prometheus（`9108`）暴露的 `nebula_ingest_active_connections`（单 Pod 目标阈值 `85,000` 连接）与 `nebula_ingest_tls_handshake_queue_depth`（目标 `< 800`）作为 KEDA `ScaledObject` 主驱动指标，叠加 CPU `65%` 与内存 `75%` 兜底。当检测到区域重连风暴导致握手队列在 15 秒内突增超过 `2,000` 时，触发**激进扩容策略**（60 秒内直接扩容 `100%` 副本或至少 `+4` 个 Pod），确保 45 秒内新副本就绪分担 TLS 握手算力。
2. **`nebula-search`（代理层）与 `nebula-apigw`（`443`/`8080`）**：以 `histogram_quantile(0.95, rate(nebula_apigw_request_duration_seconds_bucket[1m]))` 延迟指标与每秒请求数（RPS）联合驱动；同时配合 KEDA `cron` 触发器在每个工作日 `07:45` 提前 15 分钟将最小副本预热至日间水位，避免早高峰冷启动抖动。
3. **`nebula-alert` 与 `nebula-ctrl`（`8443`）**：以内部待评估事件队列积压 `nebula_alert_eval_lag_seconds`（阈值 `> 3s`）及 PG16 PgBouncer 等待队列长度作为触发源；严禁对 `nebula-ctrl` 无限盲目扩容，最大副本上限须与 PG16 连接池配额联动计算（`maxReplicas × perPodMaxConns ≤ 0.8 × pgbouncer_max_client_conn`），防止应用层扩容反手打爆数据库。
4. **有状态层（PG16 / ES 8.15 / Redis Sentinel）**：**严禁启用 HPA 自动水平扩缩**。有状态层通过 VPA `Off`（仅生成推荐值）模式每周输出资源画像，并由 `nebula-operator` 在维护窗结合磁盘水位（PVC 使用率 `> 78%` 时自动调用 CSI `VolumeExpansion` 在线扩容存储卷）执行计划内垂直或分片扩容。

#### 3.1.2 缩容防震荡窗口与连接排空保护

盲目快速缩容对长连接服务是灾难性的：若重连洪峰刚过 3 分钟 HPA 就缩掉一半 `nebula-ingest` Pod，被驱逐 Pod 上的 8 万台在线网关被迫再次全网重连，瞬间重新把残留 Pod 的握手队列打满，再次触发紧急扩容，形成死循环振荡。

星穹平台通过三道防线根治缩容震荡：第一，在 `behavior.scaleDown` 中强制设置 `stabilizationWindowSeconds: 900`（15 分钟冷却观测窗），且每 5 分钟最多缩容 `10%` 或 `1` 个 Pod；第二，为 `nebula-ingest` 开启 Kubernetes `PodDeletionCost` 动态注解——`nebula-operator` 每 30 秒根据各 Pod 实时在线连接数写入 `controller.kubernetes.io/pod-deletion-cost`，引导 ReplicaSet 缩容时**永远优先销毁连接数最少的 Pod**；第三，任何缩容必须严格遵守 PDB（`maxUnavailable: 1`），且只有当被选中的 Pod 完成 150 秒优雅迁移排空后才释放配额。

#### 3.1.3 KEDA `ScaledObject` 与防震荡策略生产配置清单

以下为 `nebula-ingest` 与 `nebula-apigw` 的生产级 KEDA 弹性伸缩清单（对接 Prometheus `9108` 聚合指标与早高峰定时预热）：

```yaml
# ==============================================================================
# 星穹平台 (NebulaCloud v4.3) nebula-ingest 多维弹性伸缩 KEDA 配置
# 特性: 边缘长连接数 + TLS 握手队列 + 早高峰预热 + 15 分钟缩容冷却防震荡
# ==============================================================================
apiVersion: keda.sh/v1alpha1
kind: ScaledObject
metadata:
  name: nebula-ingest-autoscaler
  namespace: nebula-prod
spec:
  scaleTargetRef:
    apiVersion: apps/v1
    kind: Deployment
    name: nebula-ingest-high-throughput
  pollingInterval: 10
  cooldownPeriod: 900
  minReplicaCount: 6
  maxReplicaCount: 36
  fallback:
    # 1. Prometheus 临时失联时保持 12 副本安全兜底，绝不误缩至最小副本
    failureThreshold: 3
    replicas: 12
  advanced:
    horizontalPodAutoscalerConfig:
      behavior:
        # 2. 激进扩容：60 秒内允许翻倍，应对十万级网关区域重连风暴
        scaleUp:
          stabilizationWindowSeconds: 15
          selectPolicy: Max
          policies:
            - type: Percent
              value: 100
              periodSeconds: 60
            - type: Pods
              value: 4
              periodSeconds: 60
        # 3. 温和缩容：15 分钟稳定窗，每 5 分钟至多缩 1 个 Pod 配合优雅排空
        scaleDown:
          stabilizationWindowSeconds: 900
          selectPolicy: Min
          policies:
            - type: Pods
              value: 1
              periodSeconds: 300
  triggers:
    # 4. 触发器一：按单 Pod 活跃 MQTT(8883)+gRPC(9443) 边缘连接数伸缩
    - type: prometheus
      metadata:
        serverAddress: http://prometheus-operated.nebula-obs.svc:9090
        metricName: nebula_ingest_conns_per_pod
        threshold: "85000"
        query: |
          sum(nebula_ingest_active_connections{pool="high-throughput"})
          / count(up{job="nebula-ingest",pool="high-throughput"} == 1)
    # 5. 触发器二：TLS 握手积压队列预警（提前感知重连风暴）
    - type: prometheus
      metadata:
        serverAddress: http://prometheus-operated.nebula-obs.svc:9090
        metricName: nebula_ingest_tls_queue
        threshold: "800"
        query: |
          max(nebula_ingest_tls_handshake_queue_depth{pool="high-throughput"})
    # 6. 触发器三：工作日早班开机潮提前 15 分钟预热至 12 副本
    - type: cron
      metadata:
        timezone: Asia/Shanghai
        start: "45 7 * * 1-5"
        end: "30 9 * * 1-5"
        desiredReplicas: "12"
```

#### 3.1.4 节点层弹性（Cluster Autoscaler / Karpenter）与资源预留缓冲

当 Pod 层 HPA 触发翻倍扩容但底层物理/虚拟节点池已无足够未分配 CPU 或内存时，新 Pod 将陷入 `Pending` 错失最佳抗洪时机。为此星穹集群在每个可用区部署**低优先级占位缓冲 Pod（Pause Overprovisioning Pods）**，其 `PriorityClass` 设为 `-10`，常驻占据约 15% 的节点空闲算力。一旦高优先级业务 `nebula-ingest`（`PriorityClass = 10000`）需要紧急扩容，kube-scheduler 在 2 秒内即可抢占驱逐占位 Pod 使业务容器立即拉起运行；而被驱逐的占位 Pod 变为 `Pending` 后异步触发 Cluster Autoscaler 或 Karpenter 在 90 秒内向云厂商申请新计算节点补足安全缓冲。该“弹夹式预留”模式将突发扩容端到端就绪时间从 140 秒压缩至 **18 秒**。

此外，在混合使用 VPA 与 HPA 时必须严格遵守**“同维度互斥铁律”**：严禁对已经绑定 CPU/内存维度 HPA 的 Deployment 同时启用 VPA `Auto` 或 `Recreate` 模式，否则 HPA 扩容后单 Pod 负载下降会诱导 VPA 自动缩减该 Pod 的 CPU/Memory Request，而 Request 变小又会推高百分比利用率导致 HPA 二次误扩容，形成不可收敛的级联振荡。星穹平台的标准落地范式是：对于无状态弹性服务（`nebula-apigw`、`nebula-ingest`、`nebula-search`），一律由 KEDA 自定义业务指标（连接数、握手队列、P95 延迟）驱动水平副本数，VPA 仅以 `updateMode: "Off"` 运行用于每周容量画像审计；仅在季度发布窗口由架构师结合 VPA P99 推荐值通过 GitOps 更新 `NebulaEdgePool` CRD 中的标准规格模板，并在 Prometheus（`9108`）验证指标采集链路端到端延迟 `< 5 秒`，避免过时指标导致错误伸缩决策。

## 4. 故障自愈状态机、熔断边界与运维处置手册

自愈系统的核心价值在于**“毫秒级止血常见单点故障，同时在未知级联雪崩时果断熔断交还人工”**。`nebula-operator` 内置的自愈引擎（Self-Healing Engine）深度融合 Node Problem Detector（NPD）、Prometheus Alertmanager 与 Kubernetes 驱逐 API，对 12 类高频生产异常提供分级自动闭环。

### 4.1 分级故障自愈策略矩阵与熔断红线

| 故障编号 | 故障特征与观测信号 | 检测窗口 | 自愈动作编排 | 单小时最大触发频次 | 熔断与升级人工条件 |
| --- | --- | --- | --- | --- | --- |
| `HEAL-01` | 无状态 Pod 连续 OOMKilled（Exit 137） | `2 次 / 5m` | 自动保存 `/tmp/heapdump` 至 S3 + 临时上调 Limit `25%` 并重启 | `2 次` | 扩容后仍 OOM 或超节点上限，冻结自愈报 P1 |
| `HEAL-02` | `nebula-ingest` 线程死锁（进程活但 `/readyz` 连续超时） | `30 s` | 触发 `SIGQUIT` 采集 goroutine 堆栈 + 摘除流量优雅重建 | `3 次` | 同池超过 25% Pod 同时死锁，触发全局熔断 |
| `HEAL-03` | K8s Worker 节点进入 `NotReady` / 网卡链路中断 | `40 s` | 标记 `NoExecute` 污点 + 跳过长优雅期快速重建无状态 Pod | `2 节点` | 同时失联节点 `≥ 20%`，判定网络分区禁止驱逐 |
| `HEAL-04` | 本地 NVMe 磁盘只读或 SMART 坏道激增（NPD 告警） | `15 s` | 自动 Cordon 隔离节点 + 排空无状态 Pod + 通知 PG/ES 迁移副本 | `2 节点` | 涉及 PG16 主库或 ES 唯一分片节点时转人工复核 |
| `HEAL-05` | `nebula-search` ES 8.15 磁盘使用率触达 `85%` 水位线 | `60 s` | 自动调用 CSI 在线扩容 PVC `+30%` 并刷新 ILM 提前迁 Warm 层 | `1 次 / 卷` | 存储后端配额不足或扩容失败，立即切换只读保护 |
| `HEAL-06` | PG16 `5432` 长事务锁表阻塞 `nebula-ctrl` 写入 `> 30s` | `30 s` | 自动采集 `pg_stat_activity` 现场并终止空闲 `idle in transaction` 会话 | `5 次` | 阻塞源为活跃 DDL 或核心迁移事务时严禁强杀 |
| `HEAL-07` | Redis Sentinel 发生单从库同步断裂滞后 `> 100MB` | `45 s` | 重启异常从库容器并监控全量 RDB 同步速率，限制主库带宽影响 | `2 次` | 连续 2 次同步失败自动降级该从库不参与只读路由 |
| `HEAL-08` | mTLS 内部服务证书距到期 `< 7 天` 未自动轮换 | `5 min` | 强制触发 `cert-manager` 重签并通过热加载信号刷新进程证书 | `2 次` | 签发 CA 不可达或验签失败立即触发 P0 人工介入 |
| `HEAL-09` | `nebula-apigw` 上游某单副本 5xx 错误率 `> 15%` | `20 s` | 局部异常熔断（Outlier Detection）将该 Pod 踢出负载均衡 60 秒 | `4 次` | 超过半数后端均 5xx，停止剔除防止全员摘光 |
| `HEAL-10` | `nebula-alert` 告警评估协程卡顿导致 `eval_lag > 15s` | `30 s` | 自动水平扩容 1 副本并按租户哈希重新分片（Rebalance）评估任务 | `2 次` | 扩容后仍积压，自动降级低优先级 P3 规则评估 |
| `HEAL-11` | `nebula-wg-relay`（`51820`）单节点 BGP `179` 会话翻动 | `20 s` | 降低本节点 BGP MED 优先级将边缘网关流量平滑疏导至同区兄弟节点 | `3 次` | 同区全部中继节点 BGP 异常时切同城备用中心 |
| `HEAL-12` | `nebula-ota` 下发某型号（如 `NG-410`）失败率 `> 5%` | `60 s` | 立即冻结该批次 OTA 推送任务，向受影响设备下发自动回滚分区指令 | `1 次 / 批次` | 必须由固件研发与 SRE 双签解锁方可恢复批次 |

### 4.2 自愈防雪崩熔断器（Healing Circuit Breaker）机制

云原生运维最危险的事故之一是“自动化好心办坏事”：例如底层宿主机网络交换机短暂闪断 45 秒，若控制器无节制地将半数节点上的 Pod 全部驱逐并在剩余节点疯抢重建，会瞬间引发大规模磁盘 I/O 风暴与控制面 API 过载。

因此 `NebulaHealPolicy` 强制内嵌**三层熔断保险丝**：
1. **全局爆炸半径上限（Blast Radius Cap）**：任何 10 分钟窗口内，自愈引擎对单个微服务累计重建的 Pod 数量不得超过该服务总副本数的 `25%`，对集群节点的累计驱逐数不得超过总节点数的 `15%`。一旦触顶，自动进入 `HEAL_CIRCUIT_OPEN` 状态，停止一切自动销毁动作并向值班台推送附带完整根因快照的 P0 告警。
2. **PDB 强约束不可逾越**：除已确认为硬件彻底断电失联的死节点（需带外 IPMI/云 API 二次确认）外，所有自愈驱逐均须经过 Kubernetes Eviction API 并尊重 PDB，绝不允许使用裸 `kubectl delete pod --force --grace-period=0` 造成有状态数据脑裂。
3. **自愈动作全量审计与一键静默**：当值班 SRE 介入开展重大变更或跨中心容灾演练时，可执行 `nebula-opsctl heal pause --duration 2h --reason "DR_DRILL"` 一键挂起自动修复回路，防止人工排障操作与控制器自愈产生拉锯对抗。

### 4.3 节点维护、平滑排空与自愈巡检脚本

```bash
#!/usr/bin/env bash
# ==============================================================================
# 星穹云控平台 K8s Worker 节点安全维护排空与健康复检脚本
# 功能: 校验 PDB 余量 -> 优雅排空边缘长连接 -> 核对有状态副本安全 -> 执行维护
# ==============================================================================
set -euo pipefail

NODE_NAME="${1:?请指定待维护的 K8s 节点名称，例如: worker-aza-04}"
REASON="${2:-SCHEDULED_KERNEL_PATCH}"

# 1. 检查节点上是否存在 PG16 主库或 ES 8.15 仅存主分片，防止误排空导致写中断
echo "[CHECK 1/4] 核查节点 ${NODE_NAME} 上的有状态高危角色..."
if kubectl -n nebula-prod get pods --field-selector "spec.nodeName=${NODE_NAME}" \
  -l "role=master,app=pg16-cluster" --no-headers | grep -q .; then
  echo "[BLOCK] 节点 ${NODE_NAME} 当前承载 PG16 主库！请先执行 patronictl switchover 切主后再维护。" >&2
  exit 11
fi

# 2. 校验同命名空间全部 PDB 是否仍有可中断预算 (ALLOWED DISRUPTIONS >= 1)
echo "[CHECK 2/4] 校验生产命名空间 PDB 预算余量..."
ZERO_PDB=$(kubectl -n nebula-prod get pdb -o json \
  | jq -r '.items[] | select(.status.disruptionsAllowed == 0) | .metadata.name')
if [[ -n "${ZERO_PDB}" ]]; then
  echo "[BLOCK] 以下 PDB 当前可用中断预算为 0，禁止排空节点: ${ZERO_PDB}" >&2
  exit 12
fi

# 3. 标记节点不可调度并触发尊重 PDB 与优雅退避周期 (180s) 的安全驱逐
echo "[STEP 3/4] 正在隔离并平滑排空节点 ${NODE_NAME} (Reason: ${REASON})..."
kubectl annotate node "${NODE_NAME}" nebula.io/maintenance-reason="${REASON}" --overwrite
kubectl cordon "${NODE_NAME}"
kubectl drain "${NODE_NAME}" \
  --ignore-daemonsets \
  --delete-emptydir-data \
  --grace-period=180 \
  --timeout=600s

# 4. 核对关键边缘接入池与控制面 9108 指标是否维持稳态
echo "[STEP 4/4] 排空完成，验证集群核心 Pod 就绪状态与告警静默..."
kubectl -n nebula-prod get pods -l "app.kubernetes.io/part-of=nebula-cloud" \
  --field-selector "status.phase!=Running"
echo "[SUCCESS] 节点 ${NODE_NAME} 已安全进入维护状态，可执行内核补丁或硬件更换。"
```

## 5. 可观测性大盘与 Operator 自身高可用演练

### 5.1 Operator 黄金观测指标与混沌自愈演练

“谁来监控监控者，谁来运维编排器？”是云原生平台落地的最后一块拼图。星穹平台为 `nebula-operator` 建立了独立于业务控制面的观测与巡检闭环：Prometheus 联邦集群直接抓取 `nebula-operator`（`9108`）暴露的四大黄金指标——`workqueue_depth`（积压队列深度，持续 `> 50` 告警）、`controller_runtime_reconcile_time_seconds`（单次调谐 P99 耗时，持续 `> 5s` 告警）、`nebula_operator_heal_actions_total`（自愈动作触发率，突增告警）以及 `nebula_operator_lease_transitions_total`（选主切换次数，1 小时内 `> 2 次` 立即排查 etcd 延迟）。

每逢单月维护窗口，平台团队都会执行一次轻量级“混沌自愈验证”：在预发布与金丝雀生产池中注入单 Pod 进程 `SIGKILL`、模拟单可用区 30% 突发流量脉冲与证书临期预警，验证 `NebulaHealPolicy` 能在 60 秒内精准止血且不越过熔断红线。此外，针对尚未从 `v3.1`（已 EOL）或 `v3.4` 升级至 Operator 声明式管理的遗留集群，平台提供 `nebula-opsctl adopt` 零停机纳管工具，可将既有 Helm 部署的 Deployment 与 StatefulSet 平滑转换为标准 `NebulaCluster` CRD，纳入全自动弹性伸缩与自愈护航体系。
