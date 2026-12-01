# 星穹工业网关与云控平台值班告警分级响应与百项典型故障排障手册

> 适用范围：星穹云控平台（NebulaCloud）核心组件 `nebula-apigw`、`nebula-ctrl`、`nebula-ingest`、`nebula-search`、`nebula-alert`、`nebula-iam`、`nebula-ota`、`nebula-operator`，以及全系工业边缘网关 `NG-410`、`NG-420`、`NG-420 Pro`、`NG-510`、`NG-520`。  
> 适用固件与平台版本：`v3.4`、`v3.6`、`v3.8`、`v4.0`、`v4.1`、`v4.2`、`v4.3`（当前 GA）；`v3.1` LTS 已于 2025-12-31 终止支持（EOL），本手册仅在兼容迁移章节保留其历史指标映射。

## 1. 告警分级标准、值班 SLA 与通知升级机制

星穹云控平台的告警中枢 `nebula-alert` 统一承接云端微服务、底层数据库/中间件（PostgreSQL 16 `5432`、Elasticsearch 8.15 `9200`、Redis Sentinel `6379`/`26379`）以及数万台边缘网关通过 `9108` Prometheus `/metrics` 端点和 `8883` MQTT/TLS 心跳通道上报的异常事件。为避免告警风暴拖垮一线 SRE 响应效率，所有告警必须严格按照业务影响面、数据丢失风险与恢复窗口划归 P0—P3 四个等级，并绑定不可跳过的升级时钟。

### 1.1 P0 至 P3 四级告警定级准则与升级 SLA 矩阵

#### 1.1.1 P0 灾难级与 P1 严重级触发红线

**P0（灾难级 / Sev-0）**仅在以下任一条件成立时自动触发或由值班指挥官（Incident Commander, IC）手动提级：
1. 云控入口 `nebula-apigw`（`443`/`8080`）或控制面 `nebula-ctrl`（`8443`）出现跨可用区不可用，持续超过 60 秒且全局请求错误率超过 15%。
2. 边缘接入链路 `8883`（MQTT/TLS）或 `9443`（gRPC 边缘通道）发生区域级雪崩断连，在线网关离线比例 3 分钟内突破 20% 或单租户核心工厂产线（标签 `tier=mission-critical`）全部失联。
3. 持久化层发生不可逆数据丢失风险：PG16（`5432`）主从同步中断且主库磁盘剩余低于 5%、ES 8.15（`9200`）核心时序索引状态为 `RED` 超过 5 分钟，或 `nebula-iam` 根密钥/租户隔离校验失效导致越权风险。
4. 批量 OTA 升级（`nebula-ota`）造成超过 50 台工业网关（含任意 2 台以上 `NG-510`/`NG-520` 汇聚网关）引导失败或反复重启。

**P1（严重级 / Sev-1）**指局部高危故障或冗余丧失，但尚有兜底链路维持基本业务：例如双活汇聚网关 `NG-520` 单机 VRRP（IP 协议号 `112`）倒换成功、备机单点承载；或 `nebula-ingest` 消费延迟超过 180 秒但边缘端 `NG-420 Pro` 72 小时 NVMe 本地断网缓存仍在安全水位内；或单可用区 `nebula-search` 集群进入 `YELLOW` 且持续未恢复超过 15 分钟。P1 故障若在 30 分钟内未得到有效遏制，系统将自动向二线架构师与值班经理升级。

#### 1.1.2 P2 警告级与 P3 提示级抑制策略

**P2（警告级 / Sev-2）**面向容量逼近阈值、硬件预测性退化与非关键接口抖动，例如 `NG-410` eMMC 磨损度达到 80%、`NG-420` 4G 模组 RSRP 长期低于 -110 dBm、`NG-510` 10G SFP+ 光模块接收光功率逼近 -14 dBm，或 `nebula-apigw` 单租户触及 429 流控配额上限超过 5 分钟。P2 告警在夜间维护窗口（01:00–05:00）默认路由至值班工单队列与飞书/钉钉/Slack 异步频道，不触发电话语音外呼；但若同一资产在 2 小时内重复触发 P2 超过 6 次，将通过 `nebula-alert` 的 `flapping_escalate` 规则自动合并为一条 P1 告警。

**P3（提示级 / Sev-3）**用于记录可自愈瞬态异常与审计通知，如单次 WireGuard（`51820`）密钥重协商耗时偏高、单台 `NG-420` 发生瞬时电源电压跌落（24V 跌至 20.5V 后 2 秒恢复）、或 `v3.1` 历史遗留网关尝试握手被 `v4.3` 控制面拒绝。P3 仅写入观测日志与每日早报摘要，严禁配置短信或电话通道。

#### 1.1.3 跨班次交接与 On-Call 升级时钟

值班体系采用主备双轨（Primary / Secondary On-Call）与组件责任人（Component Owner）三层结构。每条 P0/P1 告警在 `nebula-alert` 中都会启动独立的状态机时钟：`FIRING -> ACKED -> MITIGATED -> RESOLVED`。若 Primary 在规定 MTTA 内未在移动端或 Web 控制台点击 `ACK`，告警引擎会自动拨打 Secondary 电话；二次超时则穿透至领域 Tech Lead 与 SRE 总监，同时在作战室自动拉起战情频道并挂载最近 15 分钟的指标快照与拓扑影响图。

| 告警级别 | 业务影响定义 | 确认时限（MTTA） | 止血/缓解时限（MTTM） | 根治恢复时限（MTTR） | 通知渠道与自动升级路径 |
| --- | --- | --- | --- | --- | --- |
| P0-全网瘫痪 | 全局控制面 `8443` 或网关接入 `8883`/`9443` 不可用 | 3 分钟 | 15 分钟 | 60 分钟 | 语音电话+短信+战情室；3m 升 Secondary，8m 升总监与 VP |
| P0-数据危机 | PG16 `5432` 写入停滞/磁盘满、ES `9200` Red 丢分片 | 3 分钟 | 10 分钟 | 45 分钟 | 语音电话+DBA 直连；5m 强制拉起容灾切换评审 |
| P0-安全越权 | `nebula-iam` 租户隔离穿透、mTLS 校验异常或密钥泄露 | 2 分钟 | 10 分钟 | 30 分钟 | 安全应急专线+语音电话；立即触发网关只读冻结预案 |
| P1-核心降级 | `nebula-ingest` 积压超 3 分钟或单 AZ 节点失联 | 5 分钟 | 30 分钟 | 120 分钟 | 语音电话+IM 高优卡片；10m 升 Secondary，20m 升组件 Owner |
| P1-汇聚单点 | `NG-510`/`NG-520` VRRP 倒换或 BGP `179` 邻居全断 | 5 分钟 | 20 分钟 | 90 分钟 | 语音电话+网络值班群；同步通知客户现场弱电工程师 |
| P1-批量离线 | 单工厂或单集群边缘网关离线率达 10%–20% | 5 分钟 | 25 分钟 | 120 分钟 | 语音电话+工单；自动关联 `nebula-ota` 最近 2h 变更记录 |
| P2-硬件预警 | `NG-410`/`NG-420` eMMC 寿命 >80% 或 `NG-520` 单电源失电 | 30 分钟 | 4 小时 | 24 小时 | IM 频道+邮件+工单；工作时间 2h 未处理升组长 |
| P2-缓存水位 | `NG-420 Pro` 断网缓存占用超 70%（约 50h 容量） | 15 分钟 | 2 小时 | 8 小时 | IM 频道+短信；超过 85% 自动提级为 P1 语音外呼 |
| P2-索引性能 | ES 8.15 `9200` 查询 P99 > 2.5s 或 `nebula-search` GC 频繁 | 30 分钟 | 2 小时 | 12 小时 | IM 频道+性能看板；连续 3 个周期未降级则转 P1 |
| P2-配额流控 | `nebula-apigw` 租户触发 429 限流或连接数超 85% | 30 分钟 | 2 小时 | 24 小时 | IM 频道+租户运营群；确认是否攻击或业务扩容 |
| P3-链路瞬断 | 单台网关 WireGuard `51820` 或 4G/5G 切换瞬时抖动 | 次日巡检 | 自动自愈 | 72 小时 | 仅写事件流与日报；2h 内超过 6 次触发 Flapping 升 P2 |
| P3-版本合规 | EOL 固件 `v3.1` 上线尝试或证书剩余不足 45 天 | 次日巡检 | 计划变更 | 14 天 | 每日巡检摘要+客户 CSM 通知邮件；不触发即时打扰 |

### 1.2 告警收敛、静默窗口与抑制规则配置

为防止底层网络闪断（例如汇聚机房 BGP `179` 邻居震荡）导致下游 3,000 台 `NG-410`/`NG-420` 同时上报“离线”与“采集超时”，`nebula-alert` 在 `v4.0` 及以上版本内置了基于拓扑父子关系的抑制引擎（Topology Inhibition Engine）。当父级 `NG-510`/`NG-520` 触发 `ALM-3001`（汇聚网关离线）或 `ALM-3102`（上联口 Link Down）时，所有挂接在该汇聚节点下的子级导轨网关离线告警会被自动抑制，并仅在战情卡片上汇总受影响设备总数。

```yaml
# nebula-alert 生产级路由、拓扑抑制与静默窗口配置（适用于 v4.1 - v4.3）
# 注意：修改后必须执行 `nebula-alertctl config validate --strict` 校验后再热加载
global:
  resolve_timeout: 5m
  http_timeout: 10s
  # 启用边缘拓扑抑制，防止汇聚网关断电引发千级子网关告警风暴
  topology_inhibition_enabled: true
  topology_sync_interval: 30s

route:
  receiver: "sre-im-default"
  group_by: ["tenant_id", "cluster", "alert_code", "gateway_model"]
  group_wait: 20s
  group_interval: 3m
  repeat_interval: 4h
  routes:
    # P0 告警零延迟直通电话语音与战情机器人，禁用夜间静默
    - matchers: ['severity="P0"']
      receiver: "sre-voice-p0"
      group_wait: 5s
      repeat_interval: 15m
      continue: true
    # P1 告警按组件分发至对应 Owner 组，20 分钟未确认自动升级
    - matchers: ['severity="P1"', 'component=~"nebula-ctrl|nebula-ingest|nebula-apigw"']
      receiver: "sre-core-platform"
      group_wait: 15s
      repeat_interval: 30m
    # 边缘硬件 P2 告警在维护窗口内自动合并，避免深夜误叫醒
    - matchers: ['severity="P2"', 'category="edge-hardware"']
      receiver: "edge-ops-ticket"
      mute_time_intervals: ["nightly-maintenance-window"]

inhibit_rules:
  # 汇聚网关（NG-510/NG-520）失联时，抑制其下挂 NG-410/NG-420/NG-420 Pro 的离线告警
  - source_matchers: ['alert_code=~"ALM-3001|ALM-3102"', 'gateway_model=~"NG-510|NG-520"']
    target_matchers: ['alert_code=~"ALM-3002|ALM-3201"']
    equal: ["tenant_id", "site_id", "uplink_aggregator_id"]
  # 云端 PG16 主库只读或不可达时，抑制依赖写入的上游 5xx 次生告警
  - source_matchers: ['alert_code="ALM-1001"']
    target_matchers: ['alert_code=~"ALM-1102|ALM-1204"']
    equal: ["cluster", "region"]

time_intervals:
  - name: "nightly-maintenance-window"
    time_intervals:
      - times:
          - start_time: "01:00"
            end_time: "05:00"
```

---

## 2. 云控核心组件故障诊断与应急处置

云控平台采用控制面与数据面物理分离架构：控制面负责设备认证、配置下发、OTA 调度与元数据持久化（`nebula-ctrl`、`nebula-iam`、`nebula-ota`、`nebula-operator` + PG16 `5432` + Redis Sentinel `6379`/`26379`）；数据面负责高并发工业遥测接入、规则引擎流转与全文/时序检索（`nebula-apigw`、`nebula-ingest`、`nebula-search` + ES 8.15 `9200`）。排障必须遵循**“先止血保接入，再定位留现场，最后根治防复发”**的三步铁律。

### 2.1 数据摄取、控制面与索引集群高发故障排障

#### 2.1.1 nebula-ingest 消费积压与 PG16 WAL 膨胀

**典型症状**：监控面板显示 `nebula_ingest_lag_messages` 在 3 分钟内攀升至 50 万条以上，告警码 `ALM-1101`（P1）触发；同时 `nebula-ctrl` 写入设备影子状态变慢，PG16（`5432`）主库 `pg_wal` 目录使用率突破 75%，触发 `ALM-1003`。

**根因机理**：在工业现场大规模恢复供电或断网重连后，上千台 `NG-420 Pro`（单台最多携带 72 小时 NVMe 历史缓存）会同时通过 `8883`（MQTT/TLS）和 `9443`（gRPC 批量回补通道）向 `nebula-ingest` 倾倒历史点位。如果 `nebula-ingest` 未启用“实时流与历史回补流双队列隔离”（`v4.1` 引入的 `backfill_lane_enabled=true`），回补流量会占满工作线程池并放大 PG16 的高频 `UPSERT` 事务；若此时某个物理复制槽（Replication Slot）对应的只读副本挂死，PG16 无法回收旧 WAL 段，最终引发主库磁盘写满进入只读保护（`ALM-1001`）。

**标准处置流程**：
1. **首分钟限流隔离**：立即通过 `nebula-ctrl` 下发背压指令，将历史回补速率限制在实时流带宽的 20% 以内，确保产线实时告警与控制指令不延迟。
2. **检查 PG16 复制槽与长事务**：登录 PG16 主库查询 `pg_replication_slots` 中 `active = false` 且 `retained_wal_bytes > 10GB` 的僵尸槽，以及超过 5 分钟未提交的 `idle in transaction` 会话。
3. **动态扩缩容与批量合并**：将 `nebula-ingest` 副本数由默认 6 扩容至 12，并临时将 `batch_flush_interval_ms` 从 `200` 调大至 `1000`、`batch_max_rows` 从 `500` 调至 `2000`，以牺牲不足 1 秒的落库实时性换取 3.5 倍的 PG16 写入吞吐。
4. **验证水位回落**：确认 `pg_wal` 磁盘占用回落至 40% 以下、消费延迟持续下降且无死锁日志后，再分批释放边缘端回补限速。

#### 2.1.2 nebula-ctrl 控制面 8443 端口连接耗尽与 Redis Sentinel 脑裂

**典型症状**：运维控制台打开缓慢或返回 `504 Gateway Timeout`，边缘网关定时拉取配置与心跳保活失败（`ALM-1201`），`nebula-ctrl` 实例在 `8443` 端口出现大量 `CLOSE_WAIT` 或 TLS 握手超时；同时监控出现 `ALM-1008`（Redis Sentinel `26379` 投票数不足或主从角色频繁漂移）。

**根因机理**：`nebula-ctrl` 强依赖 Redis Sentinel（`6379`/`26379`）维护网关在线会话表、分布式租约锁和下发指令去重表。当宿主机出现内核 `nf_conntrack` 表满或机房跨 AZ 光纤出现单向丢包（丢包率 8%–15%）时，Redis Sentinel 哨兵集群可能发生误判主切，导致短时间内存在“旧主未降级、新主已接受写入”的微脑裂窗口。此时 `nebula-ctrl` 的连接池持续等待超时（默认 `read_timeout=3s`），线程全部挂死在锁获取路径上，迅速耗尽 `8443` 端口的 gRPC/HTTPS Worker 并发槽位。

**标准处置流程**：
1. **核查 Redis 拓扑一致性**：在三个哨兵节点（`26379`）分别执行 `SENTINEL get-master-addr-by-name nebula-ctrl-redis`，确认返回的主节点 IP 完全一致；检查 `min-replicas-to-write 1` 与 `min-replicas-max-lag 5` 是否生效，防止孤立旧主继续接写。
2. **切断故障连接池并隔离异常实例**：对出现 `CLOSE_WAIT > 2000` 的 `nebula-ctrl` Pod 执行优雅摘流（通过 `nebula-operator` 标记 `drain=true`），避免直接 `kill -9` 导致进行中的配置事务半提交。
3. **释放内核连接跟踪瓶颈**：检查 `sysctl net.netfilter.nf_conntrack_count` 与 `nf_conntrack_max`，若使用率超 85%，立即热调上限至 `1048576` 并缩短 `nf_conntrack_tcp_timeout_time_wait` 至 `30`。
4. **重建在线状态视图**：Redis 恢复稳定后，在 `nebula-ctrl` 触发轻量级状态对账任务（`reconcile-online-sessions --rate-limit 2000/s`），利用网关下一个 30 秒心跳周期平滑恢复全量会话缓存，切忌触发全网网关同时断线重连。

#### 2.1.3 nebula-search ES 8.15 集群 Yellow/Red 与分片未分配处置

**典型症状**：控制台设备日志检索、历史告警全文检索和审计日志导出超时，触发 `ALM-1301`（ES `9200` 集群状态 `RED`）或 `ALM-1302`（`YELLOW` 持续超 15 分钟）；`nebula-search` 日志大量抛出 `es_rejected_execution_exception` 或 `circuit_breaking_exception`。

**根因机理**：星穹平台在 `v4.0` 之后将设备遥测事件与审计日志统一写入 Elasticsearch 8.15（端口 `9200`），默认采用按天滚动的 ILM 策略（热节点保留 7 天 NVMe、温节点保留 30 天、冷节点转对象存储快照）。引发集群变红的前三大原因依次为：第一，边缘某类 Modbus/OPC-UA 设备固件异常产生高基数动态字段，引发 Mapping 爆炸（单索引字段突破默认 1000 上限）并打爆 JVM Old Gen 触发父断路器（Parent Circuit Breaker，阈值 95%）；第二，单数据节点磁盘达到 Flood Stage 水位（95%），ES 强制将全集群相关索引置为 `read_only_allow_delete: true`；第三，ILM 滚动策略配置错误导致单个分片体积超过 80GB，节点重启后分片恢复超时卡死在 `INITIALIZING`。

**标准处置流程**：
1. **先读集群解释接口**：在 ES 协调节点调用 `_cluster/allocation/explain?pretty`，精准定位未分配分片的真实拒绝原因（磁盘水位、版本不匹配、节点属性标签不符还是段文件损坏）。
2. **解除 Flood Stage 写保护**：若因磁盘满触发只读，先紧急清理超过保留期的历史冷索引或临时下调低优调试日志索引的副本数（`number_of_replicas: 0`）释放空间，待所有数据节点磁盘使用率降至 82% 以下后，再批量清除 `index.blocks.read_only_allow_delete`。
3. **遏制字段爆炸与热点写入**：对于异常租户触发的 Mapping 膨胀，立即在 `nebula-ingest` 侧开启该租户的 `strict_schema_drop` 开关，阻断非法动态字段继续灌入 `9200`，并执行 `POST _ilm/move` 手动强制 rollover 切出干净的新索引。
4. **慎用丢数据强制重分配**：仅当主分片底层物理盘彻底损毁且确认无副本时，在得到值班指挥官与数据安全负责人书面批准后，方可执行 `_cluster/reroute` 的 `allocate_empty_primary` 止血，并在事后通过对象存储快照回补。

#### 2.1.4 nebula-apigw 上游 502/504 级联雪崩熔断与降级

**典型症状**：外部客户 ERP/MES 系统调用星穹 OpenAPI（`443`/`8080`）大面积收到 `502 Bad Gateway`、`503 Service Unavailable` 或 `504 Gateway Timeout`，触发 `ALM-1401`（P0/P1）；网关自身 CPU 并不高，但上游连接等待队列飙升。

**根因机理**：`nebula-apigw` 统一代理所有外部北向 API 与控制台 BFF 请求。一旦下游 `nebula-search` 或 `nebula-ctrl` 响应变慢（例如慢查询 RT 从 80ms 恶化至 12s），若外部调用方未配置指数退避重试而在超时后立即疯狂重试，会在 20 秒内把 `nebula-apigw` 的上游连接池和内存缓冲区全部打穿，进而把原本只影响“历史日志查询”的局部故障放大成“设备控制、鉴权登录、实时告警全部不可用”的全局雪崩。

**标准处置流程**：
1. **启用分级舱壁隔离与快速熔断**：通过 `nebula-apigw` 管理面下发紧急熔断策略，对慢路径（如 `/v4/audit/search`、`/v4/telemetry/export`）开启半开熔断（错误率 > 30% 或 P99 > 3s 即在 100ms 内快速返回 `503` + `Retry-After: 30`），保护核心控制面路由 `/v4/devices/*/commands` 与 `/v4/auth/token`。
2. **识别并压制异常重试源**：按 `X-Nebula-Tenant-Id` 与 `X-Api-Key-Id` 聚合最近 60 秒 5xx/429 Top 10 调用方，对不合规的高频重试客户端临时下发更严格的令牌桶突发上限（Burst 降至正常的 20%）。
3. **保护健康检查探针**：确认 `nebula-operator` 对 `nebula-apigw` 的存活探针（Liveness Probe）未绑定下游依赖，防止下游慢导致 Kubernetes 误杀健康的网关 Pod，造成连接重建风暴。

| 告警码 | 级别 | 所属组件/端口 | 触发阈值（持续时间） | 首分钟止血动作 | 根因定位核心命令 |
| --- | --- | --- | --- | --- | --- |
| `ALM-1001` | P0 | PG16 / `5432` | 主库不可写或磁盘使用率 > 95%（30s） | 冻结非关键写入，切只读降级并通知 DBA | `psql -p 5432 -c "SELECT * FROM pg_stat_replication;"` |
| `ALM-1003` | P1 | PG16 / `5432` | `pg_wal` 占用 > 75% 或复制延迟 > 30s（2m） | 检查并清理失效复制槽，限流历史回补 | `psql -p 5432 -c "SELECT slot_name,active,pg_wal_lsn_diff(pg_current_wal_lsn(),restart_lsn) FROM pg_replication_slots;"` |
| `ALM-1008` | P0 | Redis Sentinel / `26379` | 哨兵仲裁失联或 5 分钟内主切 >= 2 次 | 锁定写入口防止脑裂，核对三节点主 IP | `redis-cli -p 26379 SENTINEL masters` |
| `ALM-1101` | P1 | `nebula-ingest` / `9108` | 消费积压 > 500,000 条或延迟 > 180s（3m） | 开启回补通道 20% 背压限流并扩容至 12 副本 | `nebula-ctl ingest status --lag-breakdown` |
| `ALM-1102` | P1 | `nebula-ingest` / `8883` | MQTT/TLS 握手失败率 > 10%（2m） | 校验服务端证书链与 CRL 缓存是否过期 | `openssl s_client -connect mqtt.nebula.local:8883 -brief` |
| `ALM-1201` | P0 | `nebula-ctrl` / `8443` | `8443` 接口 5xx > 15% 或 P99 > 5s（60s） | 摘除 `CLOSE_WAIT` 异常 Pod，检查 Redis 锁 | `ss -antp state close-wait '( sport = :8443 )' \| wc -l` |
| `ALM-1204` | P1 | `nebula-ctrl` / `9443` | 边缘 gRPC 双向流异常断开率 > 15%（2m） | 放宽 Keepalive 宽限期，检查中间 L4 负载均衡 | `nebula-ctl ctrl grpc-streams --top-errors 20` |
| `ALM-1301` | P0 | ES 8.15 / `9200` | 集群健康状态 `RED`（持续 3 分钟） | 停止批量导数任务，排查主分片未分配原因 | `curl -sk https://es-coord:9200/_cluster/allocation/explain?pretty` |
| `ALM-1302` | P1 | ES 8.15 / `9200` | 集群健康状态 `YELLOW`（持续 15 分钟） | 检查数据节点磁盘水位与节点重启日志 | `curl -sk https://es-coord:9200/_cat/shards?v&h=index,shard,prirep,state,unassigned.reason` |
| `ALM-1305` | P2 | `nebula-search` / `9200` | 查询 P99 > 2.5s 或断路器拒绝数 > 50/m | 临时关闭非核心聚合查询并强制 rollover 索引 | `curl -sk https://es-coord:9200/_nodes/stats/breaker?pretty` |
| `ALM-1401` | P0 | `nebula-apigw` / `443` | 北向 OpenAPI 502/504 占比 > 10%（60s） | 开启慢路径熔断（503 + Retry-After），保控制面 | `nebula-apigwctl circuit-breaker status --all` |
| `ALM-1501` | P0 | `nebula-iam` / `8443` | 令牌签发失败 > 5% 或跨租户校验告警 | 立即切入只读鉴权模式，暂停密钥轮换任务 | `nebula-iamctl audit verify-isolation --window 10m` |
| `ALM-1601` | P0 | `nebula-ota` / `8443` | 灰度批次失败率 > 3% 或设备回滚超时 | 触发一键熔断暂停全部在途 OTA 升级波次 | `nebula-otactl rollout pause --all --reason "ALM-1601"` |
| `ALM-1701` | P1 | `nebula-operator` / `9108` | 控制循环卡死超 5 分钟或 CRD 对账失败 | 检查 APIServer 限流与 Operator Leader 租约 | `kubectl -n nebula-sys logs deploy/nebula-operator --tail=200` |

```bash
#!/usr/bin/env bash
# ==============================================================================
# 星穹云控平台 P0/P1 值班首分钟现场取证与一键止血脚本（v4.1 - v4.3）
# 警告：仅限授权 SRE 在 Bastion 跳板机执行，严禁跳过 --dry-run 直接清槽
# ==============================================================================
set -euo pipefail

INCIDENT_ID="${1:?用法: $0 <INCIDENT_ID> [mitigate|collect]}"
MODE="${2:-collect}"
OUT_DIR="/var/log/nebula-incident/${INCIDENT_ID}_$(date +%Y%m%dT%H%M%S)"
mkdir -p "${OUT_DIR}"

# 1. 采集控制面 8443 与边缘 gRPC 9443 端口连接态分布，防止恢复后丢失现场
echo "[INFO] 采集 8443/9443/8883 端口套接字状态..."
ss -ant '( sport = :8443 or sport = :9443 or sport = :8883 )' \
  | awk 'NR>1 {cnt[$1]++} END {for (s in cnt) print s, cnt[s]}' \
  > "${OUT_DIR}/socket_states.txt"

# 2. 检查 Redis Sentinel 26379 主节点一致性，排除脑裂风险
echo "[INFO] 校验 Redis Sentinel 26379 仲裁视图..."
for host in sentinel-01 sentinel-02 sentinel-03; do
  echo "=== ${host} ===" >> "${OUT_DIR}/redis_sentinel.txt"
  redis-cli -h "${host}" -p 26379 --raw SENTINEL get-master-addr-by-name nebula-ctrl-redis \
    >> "${OUT_DIR}/redis_sentinel.txt" 2>&1 || true
done

# 3. 采集 PG16 5432 复制槽滞留与长事务快照
echo "[INFO] 采集 PG16 5432 复制槽与锁等待..."
psql "host=pg-primary.nebula.internal port=5432 dbname=nebulacloud user=sre_ro sslmode=require" \
  -c "SELECT slot_name, active, pg_size_pretty(pg_wal_lsn_diff(pg_current_wal_lsn(), restart_lsn)) AS wal_lag FROM pg_replication_slots;" \
  -c "SELECT pid, state, now()-xact_start AS duration, left(query, 120) FROM pg_stat_activity WHERE state <> 'idle' ORDER BY duration DESC LIMIT 20;" \
  > "${OUT_DIR}/pg16_diag.txt"

# 4. 采集 ES 8.15 9200 集群健康与未分配分片说明
echo "[INFO] 采集 Elasticsearch 8.15 健康与分片状态..."
curl -sk -u "${ES_RO_USER}:${ES_RO_PASS}" "https://es-coord.nebula.internal:9200/_cluster/health?pretty" \
  > "${OUT_DIR}/es_health.json"
curl -sk -u "${ES_RO_USER}:${ES_RO_PASS}" "https://es-coord.nebula.internal:9200/_cluster/allocation/explain?pretty" \
  > "${OUT_DIR}/es_explain.json" || true

# 5. 若处于止血模式，则对历史回补通道限流并保护北向控制面 API
if [[ "${MODE}" == "mitigate" ]]; then
  echo "[WARN] 执行止血策略：限流历史回补 + 开启慢查询路由熔断..."
  nebula-ctl ingest backfill-limit --ratio 0.20 --ttl 30m
  nebula-apigwctl circuit-breaker force-open --route "/v4/audit/search" --retry-after 30
  nebula-otactl rollout pause --all --reason "incident-${INCIDENT_ID}"
fi

echo "[DONE] 取证完成，归档路径: ${OUT_DIR}"
```

### 2.2 告警引擎自身失联与双活仲裁排障

#### 2.2.1 nebula-alert 死信队列与 Webhook 回调超时

当 `nebula-alert` 自身无法将通知送达外部电话网关或工单系统时，外部“看门狗（Dead Man's Switch）”探针每 60 秒校验一次 `nebula_alert_watchdog_heartbeat` 指标；一旦连续 3 个周期未收到心跳，独立部署在异地云账号的外部监护服务会直接拨打 SRE 总监电话。若排查发现 `nebula-alert` 内部死信队列（DLQ）堆积，通常是下游客户自建 Webhook 响应超过 `http_timeout: 10s` 占满协程所致。值班人员应立即执行 `nebula-alertctl receiver isolate --id <slow_webhook>` 将慢接收器隔离至低优异步池，恢复主告警通道投递延迟至 2 秒以内。

#### 2.2.2 Prometheus 9108 指标抓取中断与高基数雪崩

所有云端组件及边缘网关均在 `9108` 端口暴露 `/metrics`。常见隐患是某次研发发版错误将 `device_serial` 或 `request_uuid` 写入指标标签，造成单实例时间序列数在 10 分钟内从 5 万暴涨至 300 万，导致采集端 OOM（`ALM-1802`）。应急止血是在 Prometheus 抓取配置中启用 `metric_relabel_configs` 临时丢弃高基数指标（`action: drop`），同时将单次 `sample_limit` 严格锁死在 `150000`，避免单组件异常拖垮整个监控集群。

---

## 3. 边缘网关硬件、链路与协议类故障处置

边缘侧硬件部署环境横跨高温高湿车间、室外变电站与高速轨道沿线，网络条件涵盖光纤、企业内网、4G/5G 蜂窝与卫星专网。不同型号网关在算力、存储介质、电源冗余与固件支持范围上存在显著差异，排障时切忌“一刀切”。

### 3.1 NG-410 至 NG-520 全系列机型硬件告警与现场排障

#### 3.1.1 NG-410 / NG-420 导轨网关 eMMC 寿命耗尽、RS485 总线冲突与宽温降频

**机型边界提醒**：`NG-410`（双核 ARM64、2GB RAM、16GB eMMC、2×GE + 1×RS485、12W DC 24V、-30~65℃）固件功能演进至 `v4.2` 止步，`v4.3` 仅提供安全补丁，不支持需要大内存的边缘 AI 推理或全量本地时间序列索引；`NG-420`（四核 ARM64、4GB RAM、32GB eMMC、4×GE + 2×RS485 + 1×CAN、可选 4G、18W DC 24V）支持 `v3.1` 至 `v4.3` 全系固件。

1. **eMMC 寿命耗尽与只读文件系统（`ALM-3011`）**：工业现场若将高频 100ms 采样日志直接落盘至 `NG-410` 的 16GB eMMC，极易在 18 个月内耗尽擦写周期（`EXT_CSD_LIFE_TIME_EST_TYP_A >= 0x09`，即磨损 >= 90%）。一旦内核检测到坏块暴增会将 `/var/lib/nebula` 强制重挂载为只读（`ro`），表现为配置下发失败但心跳仍在线。**应急止血**：通过云控将 `edge_log_mode` 切换为 `ram-ring-64m`（纯内存环形缓冲），关闭本地 debug 日志落盘，并立即触发备件 RMA 更换流程。对于 `NG-420`，还应检查是否误开启了本应只在 `NG-420 Pro` NVMe 上开启的 72 小时全量本地缓存。
2. **RS485 总线冲突与 CRC 校验暴增（`ALM-3204`）**：表现为下游 PLC/电表点位大面积显示 `NaN` 或超时。常见原因包括：末端未接 120Ω 终端电阻引发信号反射、A/B 差分线接反、现场变频器电磁干扰导致共模电压漂移，或误配置了过高的轮询频率导致帧间间隔小于 3.5 个字符时间（T3.5）。**现场排查**：使用网关内置 `nebula-diag rs485-sniffer --port /dev/ttyRS485-0 --duration 15s` 抓取原始帧；若 `framing_err` 与 `crc_err` 占比同时超过 5%，要求现场电工核查屏蔽层单端接地与波特率一致性，并在云端将轮询超时由 200ms 放宽至 500ms、重试次数设为 2 次。
3. **宽温降频与内存 OOM（`ALM-3015`）**：`NG-410` 在密闭电控柜夏季环境温度接近 65℃ 时，SoC 结温突破 90℃ 会触发自动降频保护（CPU 频率由 1.6GHz 降至 800MHz），导致 TLS 重连耗时拉长。切勿通过修改内核温控阈值关闭降频，而应通过云端临时关闭非核心边缘计算脚本、将上报周期从 1s 放宽至 5s，并通知现场加装导轨散热风扇或改善柜内风道。

#### 3.1.2 NG-420 Pro NPU 过热限流、双 5G 切换抖动与 72h 断网缓存溢出

`NG-420 Pro`（八核 ARM64 + 6 TOPS NPU、8GB RAM、128GB NVMe、4×GE + 2×2.5G SFP + 双 5G/LTE、断网缓存 72h、35W 双路 DC 24V，支持 `v3.6`–`v4.3`）广泛部署于矿山、港口和无人值守风电场，是边缘侧最复杂的计算节点。

1. **6 TOPS NPU 过热限流与推理超时（`ALM-3022`）**：当设备同时运行 4 路以上视觉缺陷检测模型且机箱风道积灰时，NPU 芯片温度超过 88℃ 会触发频率折半，推理帧率从 30 FPS 骤降至 8 FPS，引发视频告警滞后。处置步骤：首先通过 `nebula-edgectl npu status` 核查风扇转速与芯片温度；其次通过云端策略将非关键摄像头通道的推理精度从 FP16 降级为 INT8 量化模型，或将抽帧率减半以迅速降温 10–15℃；最后生成现场清灰维保工单。
2. **双 5G/LTE 模组频繁乒乓切换（`ALM-3108`）**：双卡双待场景下，若运营商 A 与运营商 B 信号强度同时在 -105 dBm 附近波动，且错误设置了过短的故障切换探测间隔（如 3 秒），会导致 `nebula-agent` 每分钟在两张卡之间切换 5–8 次，令上层 MQTT/TLS（`8883`）与 WireGuard（`51820`）连接不断中断重建。**标准调优**：将主备切换迟滞窗口（Hysteresis）设为“连续 3 次探测失败（间隔 10 秒）才切备卡，主卡恢复稳定满 300 秒且 RSRP 优于备卡 8 dB 以上才回切”，并开启 `v4.2` 支持的 WireGuard 多路径平滑漫游。
3. **72 小时 NVMe 断网缓存逼近溢出（`ALM-3031`）**：`NG-420 Pro` 预留 96GB NVMe 空间作为断网环形缓存（按标准 2,000 点位/秒测算可支撑 72 小时无损续传）。若现场光缆挖断超过 50 小时（水位超 70%，触发 P2）或 61 小时（水位超 85%，升级 P1），必须在溢出覆盖最老数据前介入：通过临时 4G/5G 备用链路或现场维护笔记本接入本地 `GE1` 管理口，先下发“低优调试点位丢弃策略（保留核心生产与安全联锁点位）”，将剩余缓存续航由 11 小时延长至 36 小时以上；如完全无公网条件，则由现场工程师使用 `nebula-edgectl cache export --encrypt --usb /mnt/usb0` 离线导出加密包并人工回传云端。

#### 3.1.3 NG-510 / NG-520 汇聚网关 NVMe RAID1 降级、10G/25G 光模块告警与 TPM 2.0 异常

`NG-510`（1U x86_64 8核、16GB ECC、2×256GB NVMe RAID1、8×GE + 4×10G SFP+、12 Gbps 吞吐、双路 150W 冗余，支持 `v3.1`–`v4.3`）与 `NG-520`（2U x86_64 16核、32GB ECC、2×512GB NVMe RAID1 + TPM 2.0、8×GE + 8×10G SFP+ + 2×25G SFP28、40 Gbps 吞吐、双路 300W 热插拔，支持 `v3.8`–`v4.3`）位于工厂核心机房，承载数百台下级导轨网关汇聚与东西向加密转发。

1. **NVMe RAID1 阵列降级（`ALM-3041`）**：`mdadm` 检测到其中一块 NVMe 盘掉线或 SMART 介质错误计数递增（`media_errors > 0`）。虽然单盘仍可维持业务不中断，但此时已丧失存储冗余且若另一块同批次盘随后故障将导致整机配置与边缘缓存全损。处置时先在 `NG-520` 前面板确认故障槽位红灯，核对热插拔状态，在线更换同规格企业级 NVMe 后执行 `nebula-edgectl raid rebuild --slot 1 --throttle-mbps 200` 限速重建，防止重建 I/O 打满影响 40 Gbps 线速转发与边缘日志落盘。
2. **10G SFP+ / 25G SFP28 光模块 DOM 告警与 BGP/VRRP 震荡（`ALM-3102` / `ALM-3115`）**：机房光纤尾纤弯折或光模块老化会导致接收光功率（Rx Power）跌破 -14 dBm，引发 CRC 错包上升，进而引起与核心交换机之间的 BGP（TCP `179`）Keepalive 超时翻动，或双机热备 VRRP（IP 协议号 `112`）频繁抢占。排障必须先看 `ethtool -m sfp28-0` 的光功率与温度读数，再检查 `vtysh -c "show bgp summary"` 的 `Up/Down` 计数与 BFD 状态；在物理光纤更换前，务必在备机开启 VRRP 非抢占模式（`nopreempt`）避免流量来回乒乓切换导致车间产线闪断。
3. **NG-520 TPM 2.0 硬件安全芯片度量异常（`ALM-3055`，仅 `NG-520` 支持）**：`NG-520` 在 `v4.0+` 启用了基于 TPM 2.0 PCR 寄存器的安全启动与 mTLS 私钥硬件托管。若现场人员未经报备更换主板 BIOS 设置、插拔未签名 PCIe 卡或升级非官方引导程序，开机后 PCR7/PCR14 度量值与云端 `nebula-iam` 基线不符，网关会被自动限制在“受限隔离态”（仅允许维护口 `8443` 证书诊断，拒绝加入生产转发面）。排障严禁在生产关闭 TPM 校验，必须由现场核实无物理篡改后，通过安全管理员双人审批在 `nebula-iam` 下发一次性证明重注册令牌（Attestation Reset Token）。

#### 3.1.4 MQTT/TLS 8883、gRPC 9443 与 WireGuard 51820 隧道断链排查

边缘到云端的三条生命线各司其职，排障时需按“底层网络 -> 隧道加密 -> 传输层 TLS -> 应用层鉴权”自底向上剥离：
- **WireGuard（UDP `51820`）**：常见于工业专线穿透 NAT 网关时 UDP 会话老化过快（某些企业防火墙默认 UDP NAT 超时仅 30 秒）。必须在网关配置 `PersistentKeepalive = 25` 并检查 MTU 是否超过路径极限（推荐隧道接口 MTU 设为 `1380`，防止分片被运营商丢弃引发大包黑洞——表现为 `ping` 小包通但 gRPC/HTTPS 挂死）。
- **MQTT/TLS（TCP `8883`）**：当大面积网关报 `TLS alert 42 (bad certificate)` 或 `certificate has expired`，先检查网关本地系统时钟（NTP 未同步且 RTC 纽扣电池耗尽会导致时钟回退到 `1970-01-01`，使合法证书被判“尚未生效”）；其次检查 `nebula-iam` 颁发的中间 CA 证书是否已随 `v4.2` 轮换但旧固件未拉取信任锚。
- **gRPC 边缘通道（TCP `9443`）**：主要用于 `NG-420 Pro`/`NG-510`/`NG-520` 的高吞吐批量遥测与文件流传输。若中间透明代理或防火墙未放行 HTTP/2 长连接空闲保活帧，会频繁触发 `RST_STREAM (ENHANCE_YOUR_CALM)` 或 `GOAWAY`。需核对 `grpc_keepalive_time_ms`（云端默认 `30000`）与网关侧下限（不低于 `20000`），避免客户端保活过密被 `nebula-ctrl` 主动踢断。

| 网关型号 | 监控指标项 | Warn（P2）阈值 | Crit（P1/P0）阈值 | 网关本地自动保护动作 | 适用固件版本 |
| --- | --- | --- | --- | --- | --- |
| `NG-410` | eMMC 擦写寿命（Wear Level） | >= 80% | >= 90% 或只读挂载 | 切换 `ram-ring-64m` 日志模式，暂停本地落盘 | `v3.4`–`v4.2`（`v4.3` 补丁） |
| `NG-410` | SoC 结温 / 内存占用 | >= 82℃ / 85% | >= 92℃ / 95% | 自动降频至 800MHz，拉长非核心采样周期 5 倍 | `v3.4`–`v4.2` |
| `NG-420` | RS485 CRC 错误率 | >= 2%（5m） | >= 8%（2m） | 切换慢速重试队列，隔离异常从站地址防止阻塞总线 | `v3.1`–`v4.3` |
| `NG-420` | 4G 模组 RSRP / 掉线频次 | < -105 dBm | < -118 dBm 或 3 次/10m | 触发模组软复位，启用 300s 迟滞防乒乓切换 | `v3.4`–`v4.3` |
| `NG-420 Pro` | 6 TOPS NPU 温度 | >= 80℃ | >= 88℃ | 推理模型自动降级 INT8 并抽帧 50%，风扇提速至 100% | `v3.6`–`v4.3` |
| `NG-420 Pro` | 72h NVMe 断网缓存水位 | >= 70%（约 50h） | >= 85%（约 61h） | 自动丢弃 `priority=low` 调试点位，保安全联锁数据 | `v3.6`–`v4.3` |
| `NG-420 Pro` | 双路 DC 24V 输入电源 | 单路跌至 < 19V | 单路失电或双路 < 18V | 立即上报硬件掉电 Trap，锁定 NVMe 写屏障防坏块 | `v3.6`–`v4.3` |
| `NG-510` | 2×256GB NVMe RAID1 状态 | 备盘 SMART 预警 | 阵列 `degraded` 单盘运行 | 限制后台快照与日志压缩 I/O，点亮前面板琥珀告警灯 | `v3.1`–`v4.3` |
| `NG-510` | 10G SFP+ 光模块 Rx 光功率 | < -12 dBm | < -15 dBm 或 LOS 丢光 | 触发上联链路聚合（LACP）剔除与 BGP BFD 快速倒换 | `v3.4`–`v4.3` |
| `NG-520` | 25G SFP28 吞吐 / 丢包率 | >= 32 Gbps（80%） | >= 38 Gbps 或丢包 > 0.1% | 激活 QoS 抢占，优先保障 `8443`/`8883` 控制与告警流量 | `v3.8`–`v4.3` |
| `NG-520` | 双路 300W 热插拔电源 | 单模块温度 > 70℃ | 单电源失电或风扇停转 | 点亮 PSU 故障 LED，维持单电源满载并触发 P2/P1 工单 | `v3.8`–`v4.3` |
| `NG-520` | TPM 2.0 PCR 度量校验 | 签名证书 < 30 天 | PCR 不匹配 / 芯片无响应 | 进入隔离诊断态，拒绝转发生产数据，锁定硬件私钥 | `v4.0`–`v4.3` |

```bash
#!/usr/bin/env bash
# ==============================================================================
# 星穹边缘网关本地串口 / SSH 紧急诊断与支持包采集脚本
# 适用机型：NG-410 / NG-420 / NG-420 Pro / NG-510 / NG-520 (v3.8 - v4.3)
# 注意：本脚本纯只读，不会重启任何转发进程或清空断网缓存
# ==============================================================================
set -euo pipefail

MODEL="$(nebula-edgectl info --field hardware_model)"
FW_VER="$(nebula-edgectl info --field firmware_version)"
BUNDLE="/tmp/nebula_diag_${MODEL}_$(date +%Y%m%d_%H%M%S).log"

{
  echo "### [1] 基础身份与时钟同步检查（防证书假过期）"
  echo "Model=${MODEL} Firmware=${FW_VER} Hostname=$(hostname)"
  timedatectl status || date -u

  echo "### [2] 存储介质健康度（eMMC / NVMe RAID1）"
  if [[ "${MODEL}" == "NG-410" || "${MODEL}" == "NG-420" ]]; then
    # 检查 eMMC 生命周期寄存器，0x09 以上代表磨损超过 90%
    mmc extcsd read /dev/mmcblk0 | grep -E "LIFE_TIME_EST|PRE_EOL_INFO" || true
  else
    # NG-420 Pro / NG-510 / NG-520 检查 NVMe SMART 与 mdadm RAID1 状态
    nvme smart-log /dev/nvme0n1 | grep -E "critical_warning|temperature|percentage_used|media_errors" || true
    cat /proc/mdstat || true
  fi

  echo "### [3] 隧道与上联链路连通性（WireGuard 51820 / MQTT 8883 / gRPC 9443）"
  wg show all dump || true
  # 测试路径 MTU 是否存在 1380 字节分片黑洞
  ping -c 3 -M do -s 1352 cloud-gw.nebula.internal || echo "[WARN] 探测到 MTU 黑洞或上联不通"
  nc -zv -w 3 cloud-gw.nebula.internal 8443 8883 9443 || true

  echo "### [4] 汇聚与增强机型专属硬件状态（NPU / 光模块 / TPM 2.0）"
  if [[ "${MODEL}" == "NG-420 Pro" ]]; then
    nebula-edgectl npu status || true
    nebula-edgectl cache status || true
  elif [[ "${MODEL}" == "NG-510" || "${MODEL}" == "NG-520" ]]; then
    for iface in sfp0 sfp1 sfp28-0 sfp28-1; do
      ip link show "${iface}" >/dev/null 2>&1 && ethtool -m "${iface}" 2>/dev/null | grep -E "Laser|Receiver|Temp" || true
    done
    # 严禁在排障脚本中重置 TPM，仅读取只读 PCR0/PCR7 摘要
    [[ "${MODEL}" == "NG-520" ]] && nebula-edgectl tpm status --readonly || true
  fi
} > "${BUNDLE}" 2>&1

echo "诊断包已生成: ${BUNDLE}"
```

---

## 4. 版本演进差异与事后复盘（Postmortem）闭环

由于大型工业客户常存在多代网关并存（老车间部署 `NG-420`/`NG-510` 运行 `v3.6`/`v3.8`，新建智慧工厂部署 `NG-420 Pro`/`NG-520` 运行 `v4.2`/`v4.3`），值班工程师必须清晰掌握不同版本的指标命名与告警语义差异，避免按新版本文档误判旧版本行为。

### 4.1 v3.1 至 v4.3 告警体系与指标口径变更清单

#### 4.1.1 v3.1/v3.4 至 v3.8 指标迁移与废弃告警

- **`v3.1`（已于 2025-12-31 EOL）至 `v3.4`**：早期版本使用扁平告警码（如 `ERR_DISK_FULL`），未区分 eMMC 与 NVMe 磨损指标，且 Prometheus 端口曾混用 `9100` 与 `9108`。自 `v3.6` 起统一收敛至 `9108` 端口并引入四段式标准告警码 `ALM-XXXX`。若现场仍有 `v3.1` 遗留设备接入 `v4.3` 云控，系统会抛出 `ALM-3901`（P3 合规告警），须引导客户评估硬件替换或升级路径（注意 `NG-410` 仅支持至 `v4.2` 功能版本）。
- **`v3.6` 至 `v3.8`**：正式支持 `NG-420 Pro` 与 `NG-520` 硬件遥测，新增双 5G 切换计数指标 `nebula_modem_handover_total` 与 25G 光模块 DOM 指标 `nebula_sfp_rx_power_dbm`；同时废弃旧版基于固定 60 秒轮询的心跳超时逻辑，改为可按站点网络质量分档配置的动态心跳窗口。

#### 4.1.2 v4.0 至 v4.3 新增边缘预测性告警与 AIOps 降噪

- **`v4.0`**：全面切换至 PostgreSQL 16 与 Elasticsearch 8.15 底座；引入拓扑父子抑制引擎与 `NG-520` TPM 2.0 度量告警 `ALM-3055`。
- **`v4.1` — `v4.2`**：`nebula-ingest` 引入实时/回补双队列隔离与背压告警 `ALM-1101`；边缘侧上线 eMMC 剩余寿命线性预测模型（提前 30 天发出 P2 更换建议）以及 WireGuard 多路径漫游防抖统计。
- **`v4.3`（当前 GA）**：新增跨组件因果根因推荐（自动将 PG16 复制延迟、ES 断路器与 `nebula-apigw` 504 归并为单一根因事件卡），并将 `NG-420 Pro` 72 小时缓存水位预测精确到小时级。特别提醒：`NG-410` 不具备 `v4.3` 完整特性集，仅接收 `v4.3-sec` 安全补丁，因此不会上报预测性 AIOps 本地指标。

### 4.2 故障复盘模板与行动项追踪规范

所有 P0 故障必须在恢复后 24 小时内（P1 为 48 小时内）完成无指责复盘（Blameless Postmortem）并归档至星穹故障知识库。复盘结论必须转化为可验证的工程行动项（Action Items），包括但不限于：新增自动化告警规则、补齐混沌工程演练用例、修正默认参数或更新本排障手册。

```json
{
  "postmortem_id": "PM-2026-0418-01",
  "severity": "P0",
  "title": "华东二区供电恢复引发 NG-420 Pro 批量回补导致 nebula-ingest 积压与 PG16 WAL 预警",
  "affected_components": ["nebula-ingest", "nebula-ctrl", "pg16-primary"],
  "affected_models": ["NG-420 Pro", "NG-510"],
  "platform_version": "v4.2.3",
  "timeline_utc": {
    "detected_at": "2026-04-18T02:14:05Z",
    "acked_at": "2026-04-18T02:16:20Z",
    "mitigated_at": "2026-04-18T02:27:40Z",
    "resolved_at": "2026-04-18T03:05:12Z"
  },
  "metrics": {
    "mtta_seconds": 135,
    "mttm_seconds": 815,
    "mttr_seconds": 3067,
    "peak_ingest_lag_messages": 1482000,
    "data_loss_records": 0
  },
  "root_cause_summary": "某客户园区停电 18 小时后复电，620 台 NG-420 Pro 同时回补 NVMe 本地缓存，因回补通道配额未显式开启硬上限，导致 PG16 写入放大及失效只读副本复制槽截留 42GB WAL。",
  "action_items": [
    {
      "id": "AI-101",
      "owner": "ingest-team",
      "due_date": "2026-04-25",
      "description": "在 v4.3 默认配置中强制开启 backfill_lane_enabled=true 且默认回补上限 25%"
    },
    {
      "id": "AI-102",
      "owner": "dba-team",
      "due_date": "2026-04-23",
      "description": "为 PG16 配置 max_slot_wal_keep_size = 20GB 并新增复制槽失活 15 分钟自动 P1 告警"
    }
  ]
}
```
