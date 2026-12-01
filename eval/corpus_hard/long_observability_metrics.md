# 全链路监控指标字典、Prometheus 采集与日志规范

> 适用范围：星穹云控平台（NebulaCloud `v3.8`～`v4.3` GA）八大微服务、基础中间件（PostgreSQL `16`、Elasticsearch `8.15`、Redis Sentinel）以及星穹工业网关全系硬件（`NG-410`、`NG-420`、`NG-420 Pro`、`NG-510`、`NG-520`）的指标采集、PromQL 告警编排、结构化日志与分布式追踪落地规范。`v3.1` LTS 已于 `2025-12-31` EOL，旧版非标准 `/stats` 与 `9090` 业务暴露端口均已废弃。

---

## 1. 全链路可观测性架构与统一采集协议

工业物联网云控平台的排障难点在于「故障横跨物理现场与云端多层组件」：一台现场 `NG-420 Pro` 遥测曲线断档，根因可能是 5G 基站信号劣化、WireGuard `51820` MTU 黑洞、`nebula-apigw` TLS 握手超时、`nebula-ingest` 内存队列背压，也可能是下游 Elasticsearch `8.15` 分片只读锁定。唯有建立统一的指标字典、结构化日志契约与 TraceID 透传体系，才能在 3 分钟内精准定界故障归属。

### 1.1 Metrics、Logs、Traces 三支柱协同拓扑

星穹云控采用「**指标发现异常 → 链路定界耗时段 → 日志定位根因堆栈**」的三段联动架构，三类信号通过 `tenant_id`、`device_id`、`gateway_model` 与 `trace_id` 四个规范关联键打通：

#### 1.1.1 云端 Prometheus 联邦与 VictoriaMetrics/Thanos 长期存储

生产集群采用 Prometheus Operator（`ServiceMonitor` / `PodMonitor`）在每个可用区独立部署 HA 双实例 Prometheus（无共享状态，各自完整抓取），通过 `remote_write` 将降采样后的时序数据双写至长期存储后端（Thanos 或 VictoriaMetrics 集群，保留 13 个月以支撑年度产能与能耗同比分析）。严禁将业务 Elasticsearch `8.15` 用于存放高频 15s 抓取的 Prometheus 原始时序点，避免监控自身流量反噬遥测检索集群。

#### 1.1.2 边缘网关轻量遥测聚合与弱网采样抑制

面对数万台分布在偏远现场的工业网关，云端 Prometheus 严禁直接跨广域网主动 Pull 抓取每台网关的 `9108` 端口（会引发防火墙策略爆炸与 4G 流量剧增）。标准模式为：
- **`NG-510` / `NG-520` 机架汇聚网关**：在车间局域网内作为本地边缘采集代理，每 `30s` 抓取自身与所辖终端的本地 `/metrics`，压缩打包后复用边缘 gRPC `9443` 通道批量推送至云端 `nebula-ingest` 监控旁路；
- **`NG-410` / `NG-420` / `NG-420 Pro` 现场网关**：通过内置轻量 `nebula-agent` 每 `60s` 随控制面心跳携带核心硬件健康摘要（CPU 温度、内存使用率、eMMC/NVMe 磨损度、4G/5G RSRP、断网缓存积压字节数），由云端 `nebula-ctrl` 统一聚合导出为标准化指标，供 Prometheus 拉取。

### 1.2 统一 `/metrics`（9108）端口规范与抓取周期分层

自 `v4.1` 起，星穹云控全栈服务强制将 Prometheus 暴露端点统一收敛至 **`http://<pod_ip>:9108/metrics`**（独立于外部业务端口 `443`/`8080`/`8443`/`8883`/`9443`，严禁通过公网 Ingress 暴露 `9108`）。抓取周期按变更敏感度分三档：
- **高频层（`15s`）**：`nebula-apigw`、`nebula-ingest`、`nebula-ctrl`、`nebula-alert`、Redis Sentinel（`6379`/`26379`）；
- **中频层（`30s`）**：`nebula-search`、`nebula-iam`、`nebula-ota`、`nebula-operator`、PostgreSQL `16`（`5432` Exporter）、Elasticsearch `8.15`（`9200` Exporter）；
- **低频层（`60s`）**：证书到期倒计时、备份归档校验（`pgBackRest` / SLM）、磁盘 SMART 磨损与跨版本固件分布统计。

---

## 2. 全链路监控指标字典与高基数治理

指标命名严格遵循 Prometheus 官方最佳实践与星穹前缀规范：`nebula_<component>_<subsystem>_<name>_<unit>`。计数器一律以 `_total` 结尾，直方图桶严格控制数量（单指标 `≤ 12` 个桶），严禁使用 `Summary` 在服务端计算分位数（无法跨多副本聚合）。

### 2.1 云控八大微服务与中间件核心指标字典

本节固化 `v4.3` 生产环境必须纳管的核心指标基线、健康参考值及 P2/P1 告警红线。所有运维大盘（Grafana Dashboard）与自动化扩缩容（KEDA）均以本字典为唯一事实来源（Single Source of Truth）。

#### 2.1.1 接入与控制面指标（nebula-apigw / nebula-ctrl / nebula-iam）

- **`nebula-apigw`**：核心关注三类指标——① 外部 OpenAPI（`443`/`8080`）与控制面（`8443`）的 HTTP 状态码分布及延迟直方图 `nebula_apigw_request_duration_seconds_bucket`；② 活跃 TLS 连接数与 TLS 1.3 握手耗时 `nebula_apigw_tls_handshake_duration_seconds_bucket`（若 P99 突然由 `18ms` 跃升至 `> 120ms`，往往预示大批网关重连或 Session Resumption 票据失效）；③ 租户限流拒绝计数 `nebula_apigw_ratelimit_rejected_total`。
- **`nebula-ctrl`**：聚焦网关生命周期与配置事务——`nebula_ctrl_gateways_online`（按 `gateway_model` 与 `az` 聚合）、`nebula_ctrl_heartbeat_timeout_total`（突发上升预示专线抖动或 Redis Sentinel 阻塞）、以及边缘 gRPC `9443` 双向流下发配置确认延迟 `nebula_ctrl_config_ack_duration_seconds`。
- **`nebula-iam`**：重点观测设备证书签发与验签延迟 `nebula_iam_mtls_verify_duration_seconds`、`NG-520` 专属 TPM 2.0 硬件证明失败数 `nebula_iam_tpm_attestation_failures_total`、以及即将在 30 天内过期的证书计数 `nebula_iam_certs_expiring_soon`。

#### 2.1.2 数据摄取、检索与告警指标（nebula-ingest / nebula-search / nebula-alert）

- **`nebula-ingest`**：作为整个数据平面的咽喉，必须同时监控吞吐、队列背压与补传隔离三项关键指标：`nebula_ingest_events_total{protocol="grpc|mqtt",traffic_class="realtime|replay"}`、`nebula_ingest_queue_depth_ratio`（KEDA 弹性扩容直接驱动源，健康态 `< 0.40`，扩容阈值 `0.65`，危险红线 `0.85`）以及端到端落盘延迟 `nebula_ingest_e2e_lag_seconds`。若 `traffic_class="realtime"` 延迟飙升而 `replay` 吞吐居高不下，说明 `NG-420 Pro` 断网补传限流配额（`replayQuotaRatio`）设置过高。
- **`nebula-search`**：监测面向 `ES 8.15`（`9200`）的查询耗时 `nebula_search_query_duration_seconds`、慢查询熔断拦截次数 `nebula_search_circuit_breaker_tripped_total` 与缓存命中率。
- **`nebula-alert`**：不仅要监控发出的业务告警数量，更要监控告警引擎自身的存活性与积压度：`nebula_alert_rule_eval_duration_seconds`（单周期评估耗时必须 `< 评估周期的 50%`）、`nebula_alert_dispatch_failed_total`（短信/Webhook 通道故障）及告警风暴收敛比 `nebula_alert_dedup_suppressed_total`。

#### 2.1.3 固件分发、编排与端侧硬件指标（nebula-ota / nebula-operator / NG-410~NG-520）

- **`nebula-ota`**：监控灰度批次成功率 `nebula_ota_job_failure_ratio`（超过 `0.02` 即 `2%` 触发自动熔断）、出口下载总带宽 `nebula_ota_egress_bytes_per_second` 及针对 `NG-410` 16GB eMMC 的分片重传率。
- **`nebula-operator`**：监控控制循环调谐错误率 `nebula_operator_reconcile_errors_total` 与 Patroni/ES 滚动升级卡滞时间。
- **端侧硬件健康指标（由 `nebula-ctrl` 汇聚暴露于 `9108`）**：
  - `nebula_edge_storage_wear_percent{model="NG-410|NG-420|NG-420Pro|NG-510|NG-520"}`：追踪 `NG-410`/`NG-420` 的 eMMC 磨损度与 `NG-420 Pro`/`NG-510`/`NG-520` 的 NVMe 寿命；
  - `nebula_edge_temperature_celsius`：监控宽温设备运行环境（`NG-410` 工业极限 `-30~65℃`，机架网关 `NG-510`/`NG-520` 机房红线 `55℃`）；
  - `nebula_edge_nvme_cache_backlog_bytes{model="NG-420Pro"}`：追踪 `NG-420 Pro` 128GB NVMe 72 小时断网缓存积压量；
  - `nebula_edge_psu_redundant_healthy{model="NG-420Pro|NG-510|NG-520"}`：监测双路直流 24V 或双路 150W/300W 冗余电源单路掉电状态。

#### 2.1.4 高基数标签治理与指标版本演进（v3.1 至 v4.3）

**高基数爆炸（High Cardinality Explosion）是压垮 Prometheus 内存的第一杀手**。在管理 10 万台以上工业网关的集群中，严禁将以下字段作为 Prometheus `label` 写入高频指标：
1. **禁止 `device_id` / `serial_number` / `client_ip` 进入高频请求或直方图指标**：一旦 10 万台设备 × 12 个直方图桶 = `120 万` 活跃时间序列，单组件即可耗尽 32GB Prometheus 内存！单设备明细排错必须走 `ds-nebula-gwlogs` 结构化日志或 `nebula-ctrl` 点查 API，Prometheus 指标维度最高仅允许聚合到 `tenant_id`（建议 ≤ 500 租户）、`gateway_model`（固定 5 个枚举值）、`firmware_minor`（如 `v4.2`/`v4.3`）与 `az`；
2. **版本演进差异**：`v3.1`（已 EOL 2025-12-31）与 `v3.4` 曾错误暴露带 `device_id` 标签的 `nebula_mqtt_rx_bytes` 导致大规模部署频繁 OOM；`v3.8` 引入指标白名单裁剪；`v4.1` 统一将所有抓取端口收口至 `9108`；`v4.3` 在 `nebula-ingest` 新增原生 Exemplar（示例样本）支持，允许从延迟直方图尖峰直接一键跳转到对应 `trace_id`。

| 指标名称（均暴露于 `:9108/metrics`） | 指标类型 | 合法低基数标签 | 所属组件 / 对象 | 稳态健康基线 | P2 预警 / P1 紧急阈值 |
| --- | --- | --- | --- | --- | --- |
| `nebula_apigw_request_duration_seconds` | Histogram | `port`,`route`,`code` | `nebula-apigw` (`443`/`8443`) | P99 `< 60ms` | P2 `> 120ms` / P1 `> 300ms` (5m) |
| `nebula_apigw_tls_active_connections` | Gauge | `az`,`protocol` | `nebula-apigw` (`8883`/`9443`) | `< 10,000`/Pod | P2 `> 12,000` / P1 `> 14,500` |
| `nebula_ctrl_gateways_online` | Gauge | `az`,`gateway_model` | `nebula-ctrl` (`9443`) | 波动 `< 1%` | P2 5m 突降 `> 5%` / P1 突降 `> 15%` |
| `nebula_ingest_events_total` | Counter | `protocol`,`traffic_class` | `nebula-ingest` (`8883`/`9443`) | 稳态平稳增长 | P2 突降 `> 30%` / P1 连续 `2m` 归零 |
| `nebula_ingest_queue_depth_ratio` | Gauge | `pod`,`az` | `nebula-ingest` | `< 0.40` | P2 `> 0.65` (触发扩容) / P1 `> 0.85` |
| `nebula_ingest_e2e_lag_seconds` | Histogram | `traffic_class` | `nebula-ingest` → ES | `realtime` P99 `< 0.25s` | P2 `> 1.0s` / P1 `> 5.0s` |
| `nebula_search_query_duration_seconds` | Histogram | `index_tier`,`status` | `nebula-search` → ES | Hot P95 `< 0.5s` | P2 `> 2.0s` / P1 `> 6.0s` |
| `nebula_alert_rule_eval_duration_seconds` | Histogram | `shard_id` | `nebula-alert` | P99 `< 2.0s` | P2 `> 5.0s` / P1 `> 12.0s` |
| `nebula_iam_tpm_attestation_failures_total` | Counter | `tenant_id`,`reason` | `nebula-iam` (`NG-520`) | `0` | P2 `> 3/5m` / P1 `> 20/5m` |
| `nebula_ota_job_failure_ratio` | Gauge | `gateway_model`,`target_ver` | `nebula-ota` (`8443`) | `< 0.005` | P2 `> 0.01` / P1 `> 0.02` (自动熔断) |
| `nebula_edge_storage_wear_percent` | Gauge | `gateway_model`,`site` | 边缘 eMMC / NVMe | `< 60%` | P2 `> 75%` / P1 `> 85%` (`NG-410` 重点) |
| `nebula_edge_nvme_cache_backlog_bytes` | Gauge | `site`,`tenant_id` | `NG-420 Pro` (128GB NVMe) | `0 B` | P2 `> 30GB` / P1 `> 80GB` (近 72h 上限) |
| `pg_replication_lag_bytes` | Gauge | `replica`,`az` | PostgreSQL `16` (`5432`) | `< 1 MB` | P2 `> 32 MB` / P1 `> 128 MB` |
| `es_thread_pool_write_rejected_total` | Counter | `node`,`tier` | Elasticsearch `8.15` (`9200`) | `0` | P2 `> 0/5m` / P1 `> 50/5m` |

以下为生产集群通过 `ServiceMonitor` 统一抓取 `:9108/metrics` 并执行高基数安全防线（自动剥离违规 `device_id` 标签与超限丢弃保护）的清单配置：

```yaml
# 1. 星穹云控核心工作负载统一 Prometheus ServiceMonitor（强制收敛至 9108 端口）
apiVersion: monitoring.coreos.com/v1
kind: ServiceMonitor
metadata:
  name: nebula-core-services-9108
  namespace: monitoring
  labels:
    release: prometheus-stack
spec:
  namespaceSelector:
    matchNames:
      - nebula-system
  selector:
    matchLabels:
      nebula.io/metrics-scrape: "enabled"
  # 2. 单目标样本数硬封顶，防止第三方插件或版本 bug 引发 Prometheus OOM
  sampleLimit: 15000
  targetLimit: 200
  endpoints:
    - port: metrics
      targetPort: 9108
      path: /metrics
      interval: 15s
      scrapeTimeout: 10s
      # 3. 开启 OpenMetrics 协议以支持 v4.3 Exemplar（指标毛刺直跳 TraceID）
      honorLabels: false
      relabelings:
        - sourceLabels: [__meta_kubernetes_pod_node_name]
          targetLabel: node
        - sourceLabels: [__meta_kubernetes_pod_label_topology_kubernetes_io_zone]
          targetLabel: az
      metricRelabelings:
        # 4. 强制拦截违规注入的高基数标签（如老版本遗留的 device_id 或 client_ip）
        - action: labeldrop
          regex: "^(device_id|client_ip|pod_template_hash|request_uuid)$"
        # 5. 丢弃仅供本地调试的 Go 内存明细 bucket，节省 22% TSDB 存储空间
        - sourceLabels: [__name__]
          regex: "^go_gc_heap_tiny_allocs_by_size_.*$"
          action: drop
```

---

## 3. SLO 体系、PromQL 告警规则与风暴收敛

监控大盘再华丽，如果值班工程师每天收到 400 条无意义的瞬时抖动短信，最终必然陷入「告警疲劳」而漏掉真正的 P1 生产事故。星穹云控全面采用 **基于 SLO 多窗口错误预算燃烧率（Multi-Window Burn Rate）** 替代大量脆弱的静态单点阈值告警，并通过拓扑抑制规则实现「根因一条告警、衍生百条自动静默」。

### 3.1 多级告警规则、SLI/SLO 错误预算与降噪收敛

告警分级严格定义响应 SLA：
- **P1（致命级，电话 + 短信 + 企微/钉钉强提醒，5 分钟响应）**：正在影响真实工业生产控制或造成数据不可逆丢失（如双活可用区级失联、PG16 主库只读、ES 8.15 写入拒绝持续上升、15% 以上网关集体掉线）；
- **P2（高危预警，IM + 工单自动派发，30 分钟响应）**：尚未影响在线业务但冗余已降级或资源逼近红线（如 `NG-520` 单路电源故障、单台 `NG-410` eMMC 磨损达 78%、PG16 归档失败、单 AZ 副本不足）；
- **P3（巡检提示，次日工作时间处理）**：证书剩余 25 天到期、低频查询慢日志增多、非核心测试租户限流触发。

#### 3.1.1 四大黄金信号与核心业务 SLO/错误预算核算

星穹云控为对外承诺 `99.95%` SLA 的标准多可用区双活集群设立三项核心业务 SLI/SLO（按 30 天滚动窗口计算，允许总错误预算为 `0.05%`，即 `21.6 分钟`）：
1. **控制面可用性 SLO（`99.95%`）**：`nebula-apigw` `8443`/`443` 非 5xx 合法响应占比 ≥ `99.95%`，且 P99 延迟 ≤ `120ms`；
2. **边缘遥测摄取成功率 SLO（`99.98%`）**：`nebula-ingest` 在 `8883`/`9443` 成功持久化（无背压丢弃且端到端延迟 `< 1s`）的实时帧占比 ≥ `99.98%`；
3. **告警引擎及时性 SLO（`99.90%`）**：`nebula-alert` 从收到越限遥测到完成外部通道派发的端到端延迟 `≤ 5s` 的比例 ≥ `99.90%`。

当 5 分钟短窗与 1 小时中窗的错误预算燃烧率同时超过 `14.4×`（意味着按当前故障速率，将在 2 天内烧光全月错误预算）时，立即触发 P1 级电话告警；仅燃烧率达到 `6×`（5 天烧光）持续 30 分钟时触发 P2 预警，有效过滤掉持续 10 秒的瞬时毛刺。

#### 3.1.2 告警风暴抑制（Inhibition）、分组收敛与静默窗

工业现场常见级联雪崩场景：某变电站主光纤被施工挖断 → 1 台 `NG-520` 汇聚网关离线 → 其下挂 120 台子设备同时触发离线告警 + 60 条遥测中断告警。若不做收敛，值班手机将在 10 秒内收到 181 条短信。
- **拓扑抑制（Inhibition）**：在 `Alertmanager` 与 `nebula-alert` 中配置层级抑制规则——当某 `site` 的汇聚网关（`gateway_model=~"NG-510|NG-520"`）或整个 `az` 触发 `GatewaySiteDown`（P1）时，自动抑制同 `site` 下所有 `NG-410`/`NG-420` 离线告警与单点遥测超时告警；
- **数据库根因抑制**：当 `PostgreSQLDown` 或 `ElasticsearchClusterRed`（P1）触发时，自动抑制由此衍生的 `nebula-ctrl` 5xx 与 `nebula-search` 超时告警，避免排障视线被表象淹没；
- **聚合分组（Group By）**：按 `[alertname, az, site, severity]` 聚合，设置 `group_wait: 30s`、`group_interval: 5m`、`repeat_interval: 2h`。

#### 3.1.3 边缘弱网与 NG-420 Pro 补传期间的动态告警阈值

对于通过 4G/5G 蜂窝接入的 `NG-420` / `NG-420 Pro` 站点，运营商夜间基站维护常引起 `15s～30s` 短暂断连。若沿用有线专线的 `30s` 离线阈值会产生大量夜间误报：
- 蜂窝网关的 `GatewayOffline` 持续判定时间（`for`）独立设为 **`3m`**（有线专线 `NG-510`/`NG-520` 仍保持严格的 **`45s`**）；
- 当 `NG-420 Pro` 从长达数小时的断网中恢复并启动 128GB NVMe 历史补传（`traffic_class="replay"`）时，`nebula-ingest` CPU 与磁盘写吞吐会合法攀升至 75% 左右；因此 CPU/队列告警规则必须区分 `realtime` 与 `replay` 延迟，只要实时通道 `P99 < 250ms`，补传期间不触发误报。

#### 3.1.4 Alertmanager 与 nebula-alert 双链路互备架构

监控基础设施本身也存在单点故障风险（例如云控集群所在机房断网导致业务和内部告警同时沉默）。星穹要求部署**带外死人开关（Dead Man's Switch / Watchdog）**：Prometheus 每分钟向 Alertmanager 持续发送一条 `Watchdog` 常亮告警，Alertmanager 每 5 分钟将其推送至位于独立外部云或另一物理机房的轻量心跳接收器；一旦外部接收器连续 `10 分钟` 未收到 `Watchdog` 心跳，立即独立拨打 SRE 值班负责人电话，确保「监控瘫痪本身绝不会静默」。

| 告警规则名称 | 严重级别 | 判定持续时间 (`for`) | 触发条件摘要（PromQL 核心逻辑） | 自动抑制对象 | 标准化应急处置动作（Runbook） |
| --- | --- | --- | --- | --- | --- |
| `NebulaApiGwBurnRateCritical` | P1 | `2m` | 5m 与 1h 错误预算燃烧率同时 `> 14.4×` | 抑制同 AZ `P2` 延迟告警 | 检查 `nebula-apigw` Pod 日志、上游 LB 健康与 `nebula-iam` 延迟 |
| `NebulaIngestRealtimeLagHigh` | P1 | `3m` | `realtime` P99 延迟 `> 5s` 或队列水位 `> 0.85` | 无 | 查 ES `8.15` 写入拒绝数；临时降 `replayQuotaRatio` 至 `0.1` |
| `NebulaGatewaysMassOffline` | P1 | `2m` | 5m 内同 AZ 在线网关数突降 `> 15%` | 抑制该 AZ 单站点离线告警 | 查骨干专线 BGP `179`、边界防火墙 conntrack 与 `8883`/`9443` 端口 |
| `NebulaPg16SyncLagCritical` | P1 | `2m` | `pg_replication_lag_bytes > 128MB` | 抑制 `nebula-operator` 升级阻塞告警 | 禁止强切主库；查跨 AZ 丢包、磁盘 IO 与 `pg_stat_activity` 长事务 |
| `NebulaPg16WalArchiveFailed` | P1 | `5m` | `rate(pg_stat_archiver_failed_count[5m]) > 0` | 无 | 核查 `pgBackRest` S3 凭证与网络，防 `pg_wal` 写满触发主库宕机 |
| `NebulaEs815WriteRejected` | P1 | `3m` | `increase(es_thread_pool_write_rejected_total[5m]) > 50` | 抑制 `nebula-search` 慢查询告警 | 查 ES 磁盘 `85%` 水位与 JVM GC；确认 ILM Rollover 是否停滞 |
| `NebulaEs815DiskWatermarkHigh` | P2 | `10m` | 任意 Hot/Warm 节点磁盘使用率 `> 82%` | 无 | 提前扩容 PVC 或将旧索引加速迁移至 Cold 可搜索快照 |
| `NebulaRedisSentinelQuorumLost` | P1 | `1m` | 存活哨兵数 `< 2`（端口 `26379` 失联） | 抑制会话缓存抖动告警 | 立即拉起受损 AZ 哨兵 Pod，防主节点宕机时无法自动选主 |
| `NebulaOtaBatchFailureSpike` | P2 | `2m` | `nebula_ota_job_failure_ratio > 0.02` | 无 | 确认 `nebula-ota` 已自动熔断批次；排查 `NG-410` 空间或签名哈希 |
| `NebulaEdgeStorageWearHigh` | P2 | `30m` | `nebula_edge_storage_wear_percent > 80` | 无 | 自动建单安排现场备件更换（重点关注 `NG-410` 16GB eMMC） |
| `NebulaEdgePsuRedundancyLost` | P2 | `5m` | `nebula_edge_psu_redundant_healthy == 0` | 无 | `NG-420 Pro`/`NG-510`/`NG-520` 双路冗余电源单路掉电，派人查供电 |

以下为部署在 Kubernetes 中的 `PrometheusRule` 生产核心告警规则清单（包含多窗口 SLO 燃烧率、数据面背压及端侧硬件保护规则）：

```yaml
# 1. 星穹云控 v4.3 生产级 PrometheusRule 告警规则清单
apiVersion: monitoring.coreos.com/v1
kind: PrometheusRule
metadata:
  name: nebula-cloud-core-alerts
  namespace: monitoring
  labels:
    release: prometheus-stack
spec:
  groups:
    - name: nebula.slo.and.ingest
      interval: 30s
      rules:
        # 2. 基于多窗口错误预算燃烧率（14.4x）检测控制面 8443/443 P1 级故障
        - alert: NebulaApiGwBurnRateCritical
          expr: |
            (
              sum(rate(nebula_apigw_requests_total{code=~"5.."}[5m]))
              /
              clamp_min(sum(rate(nebula_apigw_requests_total[5m])), 1)
            ) > (14.4 * 0.0005)
            and
            (
              sum(rate(nebula_apigw_requests_total{code=~"5.."}[1h]))
              /
              clamp_min(sum(rate(nebula_apigw_requests_total[1h])), 1)
            ) > (14.4 * 0.0005)
          for: 2m
          labels:
            severity: P1
            component: nebula-apigw
          annotations:
            summary: "nebula-apigw 5xx 错误预算燃烧率超 14.4x"
            description: "当前 5m/1h 错误率同时突破 SLO 红线，请立即核查 8443/443 上游状态与最近变更。"

        # 3. 隔离实时通道延迟与 NG-420 Pro 补传通道，确保实时遥测 P99 不被积压拖垮
        - alert: NebulaIngestRealtimeLagHigh
          expr: |
            histogram_quantile(0.99,
              sum by (le, az) (rate(nebula_ingest_e2e_lag_seconds_bucket{traffic_class="realtime"}[5m]))
            ) > 5
            or
            avg by (az) (nebula_ingest_queue_depth_ratio) > 0.85
          for: 3m
          labels:
            severity: P1
            component: nebula-ingest
          annotations:
            summary: "可用区 {{ $labels.az }} 实时遥测摄取延迟或队列水位越限"
            description: "请检查下游 ES 8.15 写入状态并视情将 replayQuotaRatio 临时下调至 0.10。"

    - name: nebula.datastores.and.edge
      interval: 30s
      rules:
        # 4. PostgreSQL 16 同步流复制滞后超 128MB（阻断 Operator 安全切主）
        - alert: NebulaPg16SyncLagCritical
          expr: pg_replication_lag_bytes{job="pg16-exporter"} > 134217728
          for: 2m
          labels:
            severity: P1
            component: postgresql16
          annotations:
            summary: "PG16 备库 {{ $labels.replica }} 流复制延迟超过 128MB"
            description: "当前延迟 {{ $value | humanize1024 }}B，严禁手工强切主库，请排查跨 AZ 链路与磁盘 IO。"

        # 5. Elasticsearch 8.15 写入拒绝监控（防止静默丢弃遥测点位）
        - alert: NebulaEs815WriteRejected
          expr: increase(es_thread_pool_write_rejected_total[5m]) > 50
          for: 3m
          labels:
            severity: P1
            component: elasticsearch815
          annotations:
            summary: "ES 8.15 节点 {{ $labels.node }} 出现持续写入拒绝"
            description: "过去 5 分钟拒绝批量写入 {{ $value }} 次，请核查磁盘水位线与 Hot 节点 CPU/GC。"

        # 6. 端侧硬件寿命预警：重点守护 NG-410 16GB eMMC 与 NG-420 Pro 72h 缓存盘
        - alert: NebulaEdgeStorageWearHigh
          expr: nebula_edge_storage_wear_percent > 80
          for: 30m
          labels:
            severity: P2
            component: edge-hardware
          annotations:
            summary: "站点 {{ $labels.site }} 型号 {{ $labels.gateway_model }} 存储介质磨损达 {{ $value }}%"
            description: "请安排备件更换并在换机前确认配置已同步至 nebula-ctrl。"
```

---

## 4. 结构化日志规范、脱敏合规与链路追踪

在百万级 QPS 与数万台工业网关并发环境下，传统的非结构化文本日志（如 `fmt.Printf` 拼接字符串）既无法在 `nebula-search` 中精确聚合，又极易在排查认证异常时意外泄露 JWT Token、数据库密码或 WireGuard 私钥。星穹云控 `v4.0+` 强制所有云端服务与边缘网关遵循统一 JSON 日志 Schema。

### 4.1 JSON 结构化日志 Schema 与敏感字段强制脱敏

所有工作负载统一将单行 JSON 日志输出至 `stdout`（云端 Pod）或受限大小的 `journald` / 环形日志（边缘网关），禁止在容器内部挂载主机目录写散落日志文件。日志采集代理（Vector / Fluent Bit）在将日志投递至 Elasticsearch `8.15`（`ds-nebula-gwlogs` / `ds-nebula-security`）之前，执行强制字段校验与合规脱敏。

#### 4.1.1 必填字段字典与日志级别使用红线

每条合法生产日志必须包含以下 9 个顶层标准字段：
- `ts`（RFC3339 纳秒 UTC 时间戳，精确到毫秒以上，杜绝本地时区混排导致跨区排序错乱）；
- `level`（严格限定 `INFO` / `WARN` / `ERROR` / `FATAL`，生产默认 `INFO`，仅允许通过 `nebula-ctrl` 动态配置在单 Pod 或单台网关上临时开启 `15 分钟` 自动回落的 `DEBUG` 窗口，严禁全集群常开 `DEBUG`）；
- `service`（如 `nebula-apigw`、`nebula-ingest`）、`version`（如 `v4.3.2`）、`az`；
- `trace_id`（32 位十六进制 W3C Trace Context）与 `span_id`（16 位十六进制）；
- `tenant_id` 与 `device_id`（非设备上下文留空字符串，注意：在日志中保留 `device_id` 用于精确点查，而在 Prometheus 指标中禁止出现！）；
- `err_code`（星穹统一错误码如 `NGW-4031` 证书吊销、`NGW-5042` ES 写入超时）与 `msg`（简短语义描述）。

#### 4.1.2 零信任日志脱敏规则（密钥、Token 与 PII 拦截）

采集代理在落盘前必须执行正则与字段名双重脱敏，防止安全事故：
- 凡匹配键名 `password`、`secret`、`token`、`authorization`、`private_key`、`preshared_key`、`x_api_key` 的字段值，全部就地替换为 `[REDACTED]`；
- 对自由文本字段 `msg` 扫描并掩码 Bearer JWT（`eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+`）、PEM 私钥块（`-----BEGIN .* PRIVATE KEY-----`）以及中国大陆 11 位手机号（保留前 3 后 4 位，如 `138****9012`）；
- 严禁在 `ERROR` 日志中直接序列化整包二进制工业协议报文（如 Modbus/IEC-104 原始字节流），仅允许输出前 `64 字节` 的十六进制摘要与帧校验和，防止单条 2MB 超大日志拖垮日志采集通道。

```yaml
# 1. Vector 边缘与云端日志结构化解析、脱敏与 ES 8.15 投递配置（/etc/vector/nebula-logs.yaml）
sources:
  k8s_nebula_logs:
    type: kubernetes_logs
    extra_namespace_label_selector: "kubernetes.io/metadata.name=nebula-system"

transforms:
  # 2. 解析标准 JSON 并强制校验必填追踪与错误码字段
  parse_and_redact:
    type: remap
    inputs: ["k8s_nebula_logs"]
    source: |
      . = merge(., parse_json!(.message))
      # 3. 拦截并掩码敏感凭据、JWT Bearer Token 与 PEM 私钥片段
      if exists(.msg) {
        .msg = replace(string!(.msg), r'Bearer\s+eyJ[A-Za-z0-9_\-\.]+', "Bearer [REDACTED_JWT]")
        .msg = replace(string!(.msg), r'-----BEGIN [A-Z ]+PRIVATE KEY-----[\s\S]*?-----END [A-Z ]+PRIVATE KEY-----', "[REDACTED_PEM]")
        .msg = replace(string!(.msg), r'\b(1[3-9]\d)\d{4}(\d{4})\b', "$$1****$$2")
        # 4. 截断超长报文防 ES 8.15 单文档膨胀（硬上限 8KB）
        if length(string!(.msg)) > 8192 {
          .msg = slice!(string!(.msg), 0, 8192) + "...[TRUNCATED]"
        }
      }
      del(.password); del(.private_key); del(.preshared_key); del(.authorization)

sinks:
  # 5. 分流写入 Elasticsearch 8.15 数据流，使用批量压缩提升写入效率
  es815_gwlogs:
    type: elasticsearch
    inputs: ["parse_and_redact"]
    endpoints: ["https://es-hot.nebula-system.svc:9200"]
    mode: data_stream
    data_stream:
      type: logs
      dataset: nebula.gwlogs
      namespace: prod
    compression: gzip
    batch:
      max_bytes: 5242880
      timeout_secs: 5
    tls:
      verify_certificate: true
      ca_file: "/etc/nebula-pki/root-ca.crt"
```

### 4.2 OpenTelemetry TraceID 跨边缘与云端透传

为解决「控制指令在 `nebula-apigw` 下发成功，但现场 `NG-520` 10 秒后才生效」这类跨网段耗时定位难题，`v4.1+` 全链路接入 W3C `traceparent` 规范，通过 OpenTelemetry Collector 实施尾部采样（Tail-based Sampling）。

#### 4.2.1 头部采样与尾部异常 100% 留存策略

在 `100,000 EPS` 生产集群中，若对遥测写入全量 100% 采样追踪，Trace 存储开销将超过业务本体。标准采样策略由 OTel Collector 网关层执行：
- **常规成功请求**：按 `1%` 头部确定性采样（保留稳态基线分布）；
- **异常与长尾请求 100% 强制留存**：凡响应状态码为 `5xx`、gRPC 非 `OK`、单跳耗时 `> 500ms`、或属于高危控制指令（`nebula-ota` 固件触发、`nebula-iam` 证书吊销、远程跳闸控制）的整条调用链，均在尾部采样器中 `100%` 完整保留并关联至 Prometheus Exemplar；
- **边缘透传边界**：HTTP OpenAPI（`443`/`8443`）与边缘 gRPC（`9443`）天然携带 `traceparent` Metadata；MQTT `8883`（MQTT 5.0 User Properties）自 `v4.0` 起同样支持透传 `traceparent`（仅对停留在 MQTT 3.1.1 的老旧 `NG-410` 在 `nebula-ingest` 接入入口自动补签新 `trace_id`）。

---

## 5. 可观测性平台自监控与常见排错指南

监控系统自身是高吞吐有状态系统，常见运维事故包括「某次业务版本上线多打了一个高基数 label，2 小时后把 Prometheus 打到 OOM CrashLoopBackOff，紧接着全网告警失明」。必须对监控栈自身建立硬配额和常规巡检脚本。

### 5.1 Prometheus TSDB 膨胀治理与采集排障脚本

#### 5.1.1 活跃时间序列（Head Series）基线核算与 OOM 防线

按 Prometheus 工程经验，每 `100 万` 条活跃时间序列（`prometheus_tsdb_head_series`）在开启 WAL 压缩下约占用 `8～10 GB` 常驻内存。生产 HA Prometheus 实例（每副本 `32 GB` 内存上限）应将活跃序列安全警戒线划在 **`2,000,000`**（200 万条），并设置自监控告警：一旦 1 小时内 `prometheus_tsdb_head_series` 突增超过 `20%`，立即触发 P2 告警并锁定刚发布的新版本镜像。

#### 5.1.2 高基数指标溯源与 `:9108` 采集排障脚本

当发现 Prometheus 内存异常爬升、某组件在大盘中无数据或目标状态显示 `context deadline exceeded` 时，可直接运行以下标准化诊断脚本，30 秒内定位 Top 10 序列消耗元凶与端口连通性异常：

```bash
#!/usr/bin/env bash
set -euo pipefail

# 1. 指定 Prometheus 查询入口与待排查目标命名空间
PROM_URL="http://prometheus-operated.monitoring.svc:9090"
NS="nebula-system"

# 2. 查询当前活跃时间序列总数与 Top 10 高基数指标名称（快速揪出标签爆炸元凶）
echo "=== [1] Prometheus TSDB Head Series & Top 10 High-Cardinality Metrics ==="
curl -sf "${PROM_URL}/api/v1/status/tsdb" | jq '{
  headSeries: .data.headStats.numSeries,
  topMetricsBySeries: (.data.seriesCountByMetricName[:10]),
  topLabelPairs: (.data.labelValueCountByLabelName[:10])
}'

# 3. 检索当前抓取状态非 UP（down / timeout / sample_limit_exceeded）的星穹服务目标
echo "=== [2] Unhealthy Scrape Targets (port 9108) ==="
curl -sf "${PROM_URL}/api/v1/targets?state=active" | jq -r '
  .data.activeTargets[]
  | select(.health != "up")
  | "\(.labels.namespace)/\(.labels.job) | \(.scrapeUrl) | \(.health) | \(.lastError)"
'

# 4. 抽检核心服务 :9108/metrics 响应耗时与是否违规泄露 device_id 标签
echo "=== [3] Live Probe :9108 Latency & Forbidden Label Audit ==="
for dep in nebula-apigw nebula-ctrl nebula-ingest nebula-alert nebula-ota; do
  POD="$(kubectl -n "${NS}" get pods -l "app.kubernetes.io/name=${dep}" -o jsonpath='{.items[0].metadata.name}')"
  METRICS_OUT="$(kubectl -n "${NS}" exec "${POD}" -- curl -sf -w '\nTIME_TOTAL:%{time_total}' http://127.0.0.1:9108/metrics)"
  LATENCY="$(echo "${METRICS_OUT}" | tail -n1)"
  LEAK_CNT="$(echo "${METRICS_OUT}" | grep -c 'device_id=' || true)"
  echo "[PROBE] ${dep} (${POD}) -> ${LATENCY} | forbidden_device_id_lines=${LEAK_CNT}"
done
```
