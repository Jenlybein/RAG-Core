# 工业网关多链路冗余、BGP/VRRP 容灾与跨机房组网指南

> 适用范围：星穹工业网关（NebulaGate `NG-410`、`NG-420`、`NG-420 Pro`、`NG-510`、`NG-520`）与星穹云控平台（NebulaCloud `v3.6`～`v4.3` GA）之间的多链路接入、VRRP 主备高可用、BGP 动态路由收敛、WireGuard 加密专网及跨机房双活互联工程实施。`v3.1` LTS 已于 `2025-12-31` EOL，旧版 Quagga 路由栈不再维护。

---

## 1. 工业现场高可用网络拓扑与硬件链路能力

工业现场网络同时面临物理链路脆弱（厂区施工挖断光缆、无线基站拥塞）、供电波动与严苛温湿度环境（`-30~65℃`）三重挑战。构建端到端零感知容灾网络的前提，是按网关硬件定位匹配恰当的冗余协议，而非在资源受限的导轨网关上强行运行全表 BGP。

### 1.1 网关端口矩阵与多链路冗余架构

星穹工业网关全系按部署层级分为**现场接入层**与**机架汇聚层**，两层在物理接口、电源冗余与路由协议栈上存在显著分界：

- **现场接入层（`NG-410` / `NG-420` / `NG-420 Pro`）**：`NG-410`（2×GE + 1×RS485，2GB RAM，12W DC 24V）仅支持双口主备链路切换与静态策略路由，固件演进至 `v4.2` 封顶（`v4.3` 仅合入安全补丁），不建议开启 BGP 进程；`NG-420`（4×GE + 2×RS485 + 1×CAN，4GB RAM，可选 4G，18W DC 24V）支持有线 WAN + 4G 蜂窝双链路主备与 VRRP v3 双机热备；`NG-420 Pro`（4×GE + 2×2.5G SFP + 双 5G/LTE，8GB RAM，128GB NVMe 72h 断网缓存，35W 双路 DC 24V，支持 `v3.6..v4.3`）具备四路并发上联能力（2×光口专线 + 双运营商 5G/LTE），可同时承接边缘推理结果回传与链路劣化时的本地缓存降级。
- **机架汇聚层（`NG-510` / `NG-520`）**：`NG-510`（1U x86_64 8 核，16GB ECC，8×GE + 4×10G SFP+，12 Gbps 吞吐，双路 150W 冗余）与 `NG-520`（2U x86_64 16 核，32GB ECC，8×GE + 8×10G SFP+ + 2×25G SFP28，40 Gbps 吞吐，双路 300W 热插拔 + TPM 2.0，支持 `v3.8..v4.3`）面向车间核心与跨机房边界出口，原生内置 FRRouting（FRR）完整协议栈，支持 eBGP/iBGP（TCP `179`）、BFD 毫秒级探测、ECMP 多路径等价负载与硬件卸载加解密。

所有接入与汇聚链路最终指向云控平台 `nebula-apigw`（OpenAPI `443`/`8080`，控制面 HTTPS `8443`）与 `nebula-ingest` / `nebula-ctrl`（MQTT/TLS `8883`，边缘 gRPC `9443`），底层广域加密承载统一使用 WireGuard（UDP `51820`）。

### 1.2 网关侧 VRRP 主备切换与多 WAN 故障探测

在厂区 OT 子网中，下游 PLC、DCS 与串口服务器通常仅支持配置单一静态默认网关地址（例如 `10.88.10.1/24`），不具备动态路由能力。通过在两台同型号星穹网关间部署 VRRP v3 并联动多维度上联健康探测，可在主网关断电、光模块劣化或云端 `9443` 隧道不可达时于秒级完成业务无感接管。

#### 1.2.1 VRRP v3（IP 协议号 112）主备抢占、追踪权重与脑裂防护

VRRP 协议直接封装在 IP 报文内（IP 协议号 `112`，组播目的地址 `224.0.0.18`），不经过 TCP/UDP。生产部署必须遵守四条刚性规则：
1. **显式配置非抢占或延迟抢占**：推荐在 `NG-420`/`NG-420 Pro` 工业现场启用 `nopreempt`（或 `preempt_delay 180`），避免主网关闪断反复重启时导致下游 Modbus/TCP 与 OPC-UA 长连接在两台网关间来回撕裂。
2. **动态权重扣减（Track Interface / Script）**：主节点基线优先级设为 `150`，备节点设为 `100`。当主节点任意核心上联口 Down 或上联探测失败时，触发 `weight -60`，使其有效优先级跌至 `90 < 100`，立即释放 VIP 给备节点；当仅单条次要链路（如 5G 备线）故障时仅扣减 `weight -15`（仍保持 `135 > 100`），仅上报告警不触发倒换。
3. **心跳专口与脑裂仲裁**：接入交换机必须在 VRRP 心跳 VLAN 中关闭 `IGMP Snooping` 丢弃未注册组播行为，或在 `v4.0+` 固件中改用 `unicast_peer` 单播心跳模式绕过交换机二层组播过滤；同时要求在两台 `NG-510`/`NG-520` 之间拉设独立直连心跳线（Dedicated Keepalive Link），杜绝因汇聚交换机单点拥塞诱发「双主脑裂（Split-Brain）」导致 ARP 表震荡。
4. **免费 ARP（Gratuitous ARP）速率控制**：主备切换瞬间，新 Master 需连续发送 `5` 帧 Gratuitous ARP（间隔 `200ms`），确保老旧工控交换机迅速刷新 MAC 地址表。

#### 1.2.2 链路健康探针（BFD/ICMP/gRPC 9443）与防抖切换阈值

仅依靠网卡物理层 `LINK_UP` 判断链路健康是工业组网中最常见的盲区——运营商光猫上游断纤或防火墙策略误拦截时，网关网口灯依然常亮，但业务流量已完全黑洞。星穹网关 `v3.8+` 内置三层复合健康探测器 `nebula-linkmon`：
- **L3 连通性探针**：每 `1s` 向双目标（运营商网关 + 云端核心探测 VIP）发送 ICMP/UDP Echo，单点丢包不判定故障，必须双目标同时连续失败才记为 1 次失败；
- **L4/L7 业务探针**：每 `3s` 对 `nebula-ctrl` 的 `9443` gRPC 健康端点（`/grpc.health.v1.Health/Check`）及 `nebula-apigw` 的 `8443` `/healthz` 发起轻量 TLS 探测，防止「能 Ping 通但业务端口被中间防火墙阻断」的假活状态；
- **非对称滞回阈值（Hysteresis）**：**快切慢回**——连续 `3` 次探测失败（约 `3s～9s`）即刻判定链路 Down 并触发切换；链路恢复时必须连续 `10` 次探测成功且 RTT `< 150ms`、丢包率 `< 1%`（持续约 `30s`），才允许重新纳入活跃选路池，彻底消除弱网抖动引起的路由乒乓。

#### 1.2.3 双 5G/LTE 蜂窝备份与 `NG-420 Pro` 断网缓存联动策略

对于偏远油气井、输电铁塔与无人值守泵站，有线光纤常不可靠。`NG-420 Pro` 配备双独立 5G/LTE 模组（建议插入不同运营商 SIM 卡，如移动 + 电信），并配置三级优先级路由表：
- **Tier-1（Metric 10）**：`sfp0` 工业专线光纤（直连或承载 WireGuard `51820`）；
- **Tier-2（Metric 50）**：`wwan0` 主 5G 蜂窝链路，常驻拨号保活（低频心跳每 30s 约 120 字节），光纤中断后 `< 1.5s` 接管流量，同时自动开启策略降载（暂停非关键诊断日志与视频抓拍，仅保留实时遥测与告警经 `9443` 回传）；
- **Tier-3（Metric 100）**：`wwan1` 备 5G/LTE 链路，当双卡均因极端电磁干扰或基站断电离线时，`NG-420 Pro` 自动转入**离线缓存模式**，将采集点位与 NPU 推理告警经 zstd 压缩写入本地 `128GB NVMe` 环形日志（最长支撑 `72h`），待任意上联恢复且稳定 60 秒后，打标 `x-nebula-traffic-class: replay` 按云端 `nebula-ingest` 协商速率有序补传。

#### 1.2.4 汇聚网关（NG-510/NG-520）LACP 链路聚合与 MLAG 接入

在车间汇聚机房，单台 `NG-510`（4×10G SFP+）或 `NG-520`（8×10G SFP+ + 2×25G SFP28）必须通过 IEEE `802.3ad` 动态 LACP（`mode=4`，`lacp_rate=fast` 1s 协商周期，`xmit_hash_policy=layer3+4`）跨接至两台组成 MLAG / 堆叠的接入交换机。严禁将所有上联光口插在同一台物理交换机上。启用 `layer3+4` 哈希后，多条并发的 MQTT `8883`、gRPC `9443` 与 WireGuard `51820` 流可均匀分摊至双 10G/25G 成员口，避免单流哈希倾斜导致单口打满丢包。

| 网关型号 | 物理网络接口配置 | 支持最高固件版本 | VRRP v3 / LACP 能力 | BGP (179) / BFD 能力 | 典型冗余架构与实测切换耗时（RTO） |
| --- | --- | --- | --- | --- | --- |
| `NG-410` | 2×GE + 1×RS485 | `v4.2`（`v4.3` 仅安全补丁） | 双口主备；无 LACP；轻载 VRRP（单组） | 不支持（2GB RAM 禁用 FRR） | 有线双口主备切换；RTO `3s～5s` |
| `NG-420` | 4×GE + 2×RS485 + 1×CAN + 可选 4G | `v3.1`～`v4.3` | VRRP v3（最多 4 组）；静态链路聚合 | 轻量静态/RIP；仅 `v4.0+` 支持 Stub BGP | 双有线 + 4G 三链路 + 双机 VRRP；RTO `2s～4s` |
| `NG-420 Pro` | 4×GE + 2×2.5G SFP + 双 5G/LTE | `v3.6`～`v4.3` | VRRP v3（最多 8 组）+ 802.3ad LACP | 支持 eBGP Stub + 轻量 BFD（`300ms`） | 双光纤 + 双 5G + 72h NVMe 缓存；RTO `1.5s～3s` |
| `NG-510` | 8×GE + 4×10G SFP+（12 Gbps） | `v3.1`～`v4.3` | VRRP v3（最多 32 组）+ 10G LACP/MLAG | 完整 FRR eBGP/iBGP + BFD（`100ms`） | 双机 Active-Active ECMP + VRRP；RTO `< 800ms` |
| `NG-520` | 8×GE + 8×10G SFP+ + 2×25G SFP28（40 Gbps） | `v3.8`～`v4.3` | VRRP v3（最多 64 组）+ 25G LACP/MLAG | 完整 FRR BGP + 硬件卸载 BFD（`50ms`） | 跨机房 BGP ECMP + TPM 2.0 隧道；RTO `< 300ms` |
| `v3.1` 协议栈 | 旧版 netplan + Quagga | 已 EOL (`2025-12-31`) | 仅 VRRP v2（仅 IPv4 组播） | Quagga 无优雅重启；不支持 BFD | 故障收敛 `15s～45s`，存在会话中断风险 |
| `v3.6` 协议栈 | Keepalived 2.2 + FRR 7.5 | 仅安全修复 | 新增 VRRP v3 单播心跳与双 5G 权重联动 | FRR 基础 eBGP + 软件 BFD | 支持 `NG-420 Pro` 多 WAN 策略切换 |
| `v3.8` 协议栈 | Keepalived 2.2 + FRR 8.4 | 过渡 LTS | 引入 `nebula-linkmon` 复合探测框架 | 新增 `NG-520` 25G 接口与 ECMP 支持 | 支持 `8443`/`9443` 应用层健康探针联动 |
| `v4.0` 协议栈 | Keepalived 2.3 + FRR 9.0 | 维护中 | VRRP 切换自动触发 gRPC `9443` 快速重连 | 强制开启 BGP Graceful Restart | 结合 `9443` 多路复用降低重连握手峰值 |
| `v4.2` 协议栈 | Keepalived 2.3 + FRR 9.1 | 稳定维护 | 支持 WireGuard `51820` 双隧道权重扣减 | 支持 BGP Community 灰度切流标签 | `NG-410` 最终功能版，双口主备优化至 3s |
| `v4.3` (GA) | Keepalived 2.3 + FRR 10.0 | 当前推荐 GA | eBPF XDP 快速转发与零丢包 ARP 通告 | 支持 RPKI/ROA 校验与 `50ms` 硬件 BFD | 跨机房全双活毫秒级收敛与自动黑洞隔离 |

以下为部署在 `NG-420 Pro` 主节点上的 VRRP v3 单播心跳与复合健康探测生产配置示例（`/etc/keepalived/keepalived.conf`）：

```conf
# 1. 全局配置：指定本机唯一 Router ID 并启用 VRRP v3 协议（IP 协议号 112）
global_defs {
    router_id NG420PRO_SITE04_PRIMARY
    vrrp_version 3
    vrrp_garp_master_repeat 5
    vrrp_garp_master_refresh 60
    enable_script_security
    script_user nebulanet
}

# 2. 定义云端 gRPC 9443 与核心网关复合探针（连续 3 次失败触发扣权，连续 10 次成功恢复）
vrrp_script chk_nebula_uplink {
    script "/usr/local/bin/nebula-linkmon --probe-grpc edge.prod.nebulacloud.local:9443 --probe-icmp 10.250.0.1 --timeout 2s"
    interval 3
    timeout 2
    fall 3
    rise 10
    weight -60
}

# 3. 定义 5G 备链状态检测（仅扣减 15 分用于状态感知，不直接引发主备倒换）
vrrp_script chk_5g_backup {
    script "/usr/local/bin/nebula-linkmon --check-iface wwan0 --min-rsrp -108"
    interval 10
    fall 3
    rise 5
    weight -15
}

# 4. OT 车间侧虚拟网关实例（采用单播心跳避免工业交换机 IGMP Snooping 丢弃组播）
vrrp_instance VI_OT_PLANT_04 {
    state BACKUP
    nopreempt
    interface eth0.100
    virtual_router_id 42
    priority 150
    advert_int 0.5
    # 5. 使用直连心跳口发送单播 VRRP 通告，彻底隔离业务拥塞防脑裂
    unicast_src_ip 169.254.42.1
    unicast_peer {
        169.254.42.2
    }
    virtual_ipaddress {
        10.88.10.1/24 dev eth0.100
    }
    track_interface {
        sfp0 weight -40
    }
    track_script {
        chk_nebula_uplink
        chk_5g_backup
    }
    # 6. 主备状态变更钩子：同步刷新连接跟踪与通知 nebula-ctrl 迁移边缘会话
    notify_master "/usr/local/bin/nebula-ha-hook.sh master VI_OT_PLANT_04"
    notify_backup "/usr/local/bin/nebula-ha-hook.sh backup VI_OT_PLANT_04"
}
```

---

## 2. 园区与云端 BGP 动态路由与 ECMP 负载均衡

当园区内汇聚网关（`NG-510`/`NG-520`）需要对接双专线、双运营商或跨两个云控数据中心（DC-East / DC-West）时，静态路由与 VRRP 均无法感知远端机房内部微服务集群的真实存活性。星穹架构在汇聚层与云控接入层（`nebula-apigw` MetalLB/Cilium BGP Speaker）全面采用 BGP（TCP `179`）实现端到端动态路由编排。

### 2.1 eBGP/iBGP（TCP 179）对等体规划与路由策略

BGP 不仅是路径可达性协议，更是星穹云控实现「灰度引流、机房逃生与多线负载均衡」的控制平面。在生产设计中，所有 BGP 会话必须强制开启 TCP-MD5（或 `v4.2+` 支持的 TCP-AO）认证与 `ttl-security hops 1`（GTSM 保护，防止外部伪造 BGP Reset 报文）。

#### 2.1.1 私有 ASN 编号规划与 BGP Graceful Restart（优雅重启）

为避免跨多园区并购或异地扩容出现 AS 号冲突，星穹云控统一采用 RFC 6996 32 位私有 ASN 分段规范：
- **云控核心数据中心**：`4200010001`（主中心 DC-East）、`4200010002`（备中心 DC-West）、`4200010099`（全局 Anycast 业务宣告段，承载 `nebula-apigw` `443`/`8443` 与 `nebula-ingest` `8883`/`9443` 虚地址）；
- **区域汇聚节点（`NG-510`/`NG-520`）**：按省份代码 + 园区序号分配 `4201000001`～`4209999999`，同一园区内双台 `NG-520` 共用相同私有 ASN，彼此之间建立 iBGP 会话同步本地路由与策略社区标签；
- **BGP Graceful Restart（RFC 4724）**：在 `NG-510`/`NG-520` 执行 `v4.2 → v4.3` 固件原地热升级或 FRR 进程重启时，启用 `bgp graceful-restart`（`restart-time 120`，`stalepath-time 360`），转发平面（内核 FIB / eBPF 路由表）保持既有转发表项不撤回，确保 40 Gbps 生产遥测流在控制进程重启的 8～12 秒内零丢包。

#### 2.1.2 基于 Local-Pref、MED 与 AS-Path Prepend 的主备选路控制

跨双专线接入双机房时，最容易出现**非对称路由（去程走专线 A 到 DC-East，回程走专线 B 回园区）**，导致边界有状态防火墙因缺少 TCP SYN 状态而直接丢弃回包。必须通过以下对称属性严格锁定出入方向路径：
- **出方向选路（园区 → 云控）**：在双台 `NG-520` 的入向 `route-map` 中，对主中心 DC-East 宣告的路由赋予 `local-preference 200`，对备中心 DC-West 赋予 `local-preference 150`；若同机房双专线需做等价负载，则保持两专线 `local-preference` 一致并开启 `maximum-paths 4` 实现四路径 ECMP。
- **入方向选路（云控 → 园区）**：园区 `NG-520` 向备用专线宣告本园区 OT 聚合网段时，通过出向 `route-map` 附加 `as-path prepend 4201000101 4201000101` 并携带 `metric (MED) 200`（主专线 MED 为 `50`），引导云控中心回程流量严格沿主专线返回。
- **社区标签一键逃生（BGP Community Drain）**：云控端预定义标准社区 `65000:999`（Graceful Shutdown，RFC 8326）。当运维团队计划对 DC-East 执行机房供电演练时，仅需在 `nebula-operator` 中开启维护开关，DC-East 边界路由即对全部宣告前缀打上 `65000:999`；园区所有 `NG-510`/`NG-520` 匹配该社区后自动将 DC-East 的 `local-preference` 降至 `10`，全网流量在 3 秒内平滑无损切换至 DC-West。

#### 2.1.3 BFD 联动毫秒级收敛与路由震荡抑制（Route Flap Damping）

标准 BGP 默认 `keepalive 60s / holdtime 180s` 根本无法满足工业自动化控制要求；即便将 BGP 自身定时器压缩至 `3s / 9s`，大量对等体会话也会显著抬高 CPU 中断开销。最佳实践是**保持 BGP 定时器在温和值（`10s / 30s`），而将链路保活全面委托给 BFD（Bidirectional Forwarding Detection，UDP `3784`/`4784`）**：
- 在同城光纤直连或低抖动专线场景下，`NG-520` 配置 BFD `detect-multiplier 3`、`transmit-interval 100ms`、`receive-interval 100ms`（硬件卸载场景可压至 `50ms`），断纤后 `150ms～300ms` 内即通知 BGP 撤销失效下一跳；
- 在跨省长途运营商 MPLS 专线或 WireGuard 叠加隧道（`51820`）上，切忌盲目配置 `50ms` BFD，否则正常网络微秒/毫秒级抖动就会引发高频误断！跨省专线应放宽至 `transmit-interval 300ms / multiplier 5`（检测周期 `1.5s`）；
- 同时启用轻度路由震荡抑制（`bgp dampening 15 750 2000 60`），防止某条接触不良的光模块在一分钟内反复 Up/Down 引发全网 BGP Update 风暴。

#### 2.1.4 跨版本 BGP 协议栈演进（v3.1 至 v4.3 FRR 升级差异）

从 `v3.1` 迁移至 `v4.3` 的客户须特别核查 BGP 配置语法兼容性：`v3.1` 与 `v3.4` 基于 Quagga，默认允许未配置 `route-map` 的 eBGP 邻居直接收发全量前缀；自 `v3.8` 升级至 FRR 8.4 起，默认启用 RFC 8212 安全规则（`bgp ebgp-requires-policy`），**任何未显式绑定入向与出向 `route-map` 的 eBGP 对等体将只建连（Established）却拒绝收发任何路由**！因此在从旧版本升级前，必须先补齐精确的 `ip prefix-list` 与 `route-map`，禁止仅靠放开 `no bgp ebgp-requires-policy` 蒙混过关。`v4.3` 新增的 FRR 10.0 进一步支持基于 `nebula-ctrl` 下发的动态黑洞路由（RTBH），可在遭遇厂区僵尸主机 DDoS 攻击时 5 秒内自动丢弃异常源 IP 流量。

| 容灾机制 / 协议层 | 协议与端口 | 核心定时器 / 阈值参数 | 推荐生产取值 | 收敛时间目标 | 典型误配风险与防护要点 |
| --- | --- | --- | --- | --- | --- |
| 同城专线 eBGP + BFD | TCP `179` + UDP `3784` | `keepalive/hold` + BFD `tx/rx/mult` | BGP `10s/30s`；BFD `100ms×3` | `≤ 300ms` | 禁配 `no bgp ebgp-requires-policy`；强制 TCP-MD5 认证 |
| 跨省专线 eBGP + BFD | TCP `179` + UDP `3784` | BFD `tx/rx/mult` + Dampening | BFD `300ms×5`；半衰期 `15m` | `≤ 1.5s` | 切勿套用 `50ms` BFD，避免长途抖动触发假断连 |
| WireGuard 叠加 BGP | UDP `51820` + TCP `179` | `PersistentKeepalive` + BFD | WG `25s`；BFD `500ms×4` | `≤ 2.0s` | 必须限制 MTU `1380` 与 MSS `1340` 防大包黑洞 |
| BGP 优雅重启（GR） | TCP `179` (Cap 64) | `restart-time` / `stalepath-time` | `120s` / `360s` | `0ms`（数据面不中断） | 需两端同时协商支持；升级前确认内核 FIB 保活开启 |
| BGP 社区逃生切流 | Community `65000:999` | `local-preference` 降权值 | 正常 `200`，维护降为 `10` | `≤ 3.0s` | 必须在全网 `NG-510`/`NG-520` 预置统一入向策略 |
| VRRP v3 主备切换 | IP Proto `112` | `advert_int` / `weight` / `fall/rise` | `0.5s`；扣权 `-60`；`3/10` | `1.5s～3.0s` | 优先单播心跳 + 直连心跳线，严禁默认抢占反复震荡 |
| LACP 端口聚合 | IEEE `802.3ad` | `lacp_rate` / `xmit_hash_policy` | `fast (1s)` / `layer3+4` | `≤ 3.0s` | 成员光口必须跨两台 MLAG 交换机，禁止单交换机绑口 |
| 云端边缘 gRPC 保活 | TCP `9443` (HTTP/2) | `keepalive_time` / `timeout` | `20s` / `10s` | `≤ 10s` | 配合 `nebula-apigw` Anycast BGP，断链后全抖动重连 |
| 云端 MQTT/TLS 保活 | TCP `8883` | `keepalive` / Session Resumption | `45s` / PSK 2h 有效 | `≤ 15s` | 针对 4G 弱网 `NG-420` 适当放宽至 `60s` 减少心跳流量 |
| 控制面健康联动探针 | HTTPS `8443` `/healthz` | 探测间隔 / 失败判定次数 | `3s` 间隔，连续 `3` 次失败 | `≤ 9.0s` | 与 L3 ICMP 联合判定，杜绝「链路通但服务死」假活 |

以下为部署在 `NG-520` 核心汇聚网关上的 FRRouting（`/etc/frr/frr.conf`）双中心 eBGP + BFD + 社区逃生生产配置：

```conf
# 1. 基础路由器标识与全局安全收敛参数（NebulaGate NG-520 v4.3 / FRR 10.0）
frr version 10.0.1
frr defaults traditional
hostname NG520-CORE-EAST-01
log syslog informational
service integrated-vtysh-config

# 2. 定义 BFD 模板：同城专线 100ms 毫秒级探测，跨省备份链路 300ms 抗抖动
bfd
 profile BFD_METRO_FAST
  detect-multiplier 3
  transmit-interval 100
  receive-interval 100
 exit
 profile BFD_WAN_STABLE
  detect-multiplier 5
  transmit-interval 300
  receive-interval 300
 exit
exit

# 3. 定义允许宣告与接收的前缀白名单（严防路由泄漏污染骨干网）
ip prefix-list PL_PLANT_EXPORT seq 10 permit 10.88.0.0/16
ip prefix-list PL_CLOUD_IMPORT seq 10 permit 10.250.0.0/16 le 24
ip prefix-list PL_CLOUD_IMPORT seq 20 permit 10.251.0.0/16 le 24

# 4. 匹配云控维护逃生社区标签 65000:999（Graceful Shutdown）
bgp community-list standard CL_GRACEFUL_DRAIN permit 65000:999

# 5. 入向选路策略：优先接收主中心路由；若收到逃生标签则立即降权至 10
route-map RM_DC_EAST_IN permit 5
 match ip address prefix-list PL_CLOUD_IMPORT
 match community CL_GRACEFUL_DRAIN
 set local-preference 10
exit
route-map RM_DC_EAST_IN permit 10
 match ip address prefix-list PL_CLOUD_IMPORT
 set local-preference 200
exit

route-map RM_DC_WEST_IN permit 10
 match ip address prefix-list PL_CLOUD_IMPORT
 set local-preference 150
exit

# 6. 出向选路策略：主专线低 MED，备专线附加 AS-Path Prepend 保证回程对称
route-map RM_DC_EAST_OUT permit 10
 match ip address prefix-list PL_PLANT_EXPORT
 set metric 50
exit
route-map RM_DC_WEST_OUT permit 10
 match ip address prefix-list PL_PLANT_EXPORT
 set metric 200
 set as-path prepend 4201000101 4201000101
exit

# 7. BGP 核心进程：开启优雅重启、ECMP 四路径负载与强制策略校验
router bgp 4201000101
 bgp router-id 10.88.255.1
 bgp log-neighbor-changes
 bgp ebgp-requires-policy
 bgp graceful-restart
 bgp graceful-restart restart-time 120
 bgp graceful-restart stalepath-time 360
 timers bgp 10 30
 neighbor 172.16.10.1 remote-as 4200010001
 neighbor 172.16.10.1 description DC-EAST-PRIMARY-25G
 neighbor 172.16.10.1 password NebulaBGP#2026East
 neighbor 172.16.10.1 ttl-security hops 1
 neighbor 172.16.10.1 bfd profile BFD_METRO_FAST
 neighbor 172.16.20.1 remote-as 4200010002
 neighbor 172.16.20.1 description DC-WEST-STANDBY-10G
 neighbor 172.16.20.1 password NebulaBGP#2026West
 neighbor 172.16.20.1 ttl-security hops 1
 neighbor 172.16.20.1 bfd profile BFD_WAN_STABLE
 address-family ipv4 unicast
  network 10.88.0.0/16
  maximum-paths 4
  bgp dampening 15 750 2000 60
  neighbor 172.16.10.1 route-map RM_DC_EAST_IN in
  neighbor 172.16.10.1 route-map RM_DC_EAST_OUT out
  neighbor 172.16.20.1 route-map RM_DC_WEST_IN in
  neighbor 172.16.20.1 route-map RM_DC_WEST_OUT out
 exit-address-family
exit
```

---

## 3. WireGuard 加密专网与跨机房三层互联

在无法拉设运营商物理专线的分布式光伏、充电站及移动作业车场景，星穹工业网关通过内置内核态 WireGuard（UDP `51820`）在公网或 4G/5G 运营商私网之上构建零信任加密叠加网络（Overlay），替代传统配置繁琐、NAT 穿透差且重协商易断流的 IPsec IKEv2。

### 3.1 WireGuard（UDP 51820）Mesh 隧道与 MTU/MSS 精调

WireGuard 的密钥交换采用 Noise_IKpsk2 协议，每 2 分钟自动无缝轮转对称会话密钥且完全不中断数据转发。`NG-520` 开启 TPM 2.0 硬件密封后，WireGuard 私钥永不以明文落盘。

#### 3.1.1 跨 NAT/CGNAT 工业现场穿透与 PersistentKeepalive 调优

绝大多数工业 4G/5G 物联网卡位于运营商多层 CGNAT 之后，UDP 会话映射表通常在 `30s～60s` 无报文后即被运营商网关静默回收，导致云端 `nebula-ctrl` 无法主动向网关下发配置或 SSH 远程运维指令。
- 必须在边缘网关（`NG-410`/`NG-420`/`NG-420 Pro`）的 Peer 段强制设置 `PersistentKeepalive = 25`（秒），以极低流量开销维持 NAT 映射常驻；云端汇聚网关侧保持 `PersistentKeepalive = 0`（被动响应）；
- 推荐为每台网关配置双 WireGuard 隧道接口（`wg0` 指向 DC-East 公网入口 `51820`，`wg1` 指向 DC-West 公网入口 `51820`），上层运行 BGP 或策略路由监控双隧道时延。

#### 3.1.2 1420/1380 字节 MTU 分片核算与 TCP MSS Clamping

生产中超过 40% 的「能 Ping 通、TLS 握手卡死或 `nebula-ota` 大包下载超时」故障源于外层封装后的路径 MTU 黑洞（PMTUD 被公网防火墙丢弃 ICMP Fragmentation Needed 报文）。精确核算公式为：
- IPv4 公网标准以太网 MTU = `1500 B`，WireGuard 外层开销（20B IPv4 + 8B UDP + 32B WG 头与 Poly1305 标签）= `60 B`，理论最大 `1440 B`；
- 若线路经过 PPPoE 拨号（额外 `-8 B`）、5G GTP-U 封装或 VLAN/QinQ 隧道（额外 `-20~40 B`），将 `wg0` 接口 MTU 统一收敛至 **`1380 B`** 是工业全场景最稳妥的工程基线；
- 同时必须在出隧道方向对所有 TCP SYN 报文强制执行 **MSS Clamping = `1340 B`**（`MTU - 40 B`），确保 MQTT `8883`、gRPC `9443` 与 HTTPS `8443` 的 TLS 证书链分片绝不触发底层 IP 分片。

```ini
# 1. NG-420 Pro 边缘网关 WireGuard 主隧道配置（/etc/wireguard/wg0.conf）
[Interface]
# 2. 私钥由 nebula-iam 自动化下发并受限 0600 权限；MTU 收敛至 1380 避开 5G/PPPoE 分片黑洞
PrivateKey = <MANAGED_BY_NEBULA_IAM_SEALED_KEY>
Address = 10.240.12.88/30
ListenPort = 51820
MTU = 1380
# 3. 隧道启动时自动注入 nftables TCP MSS Clamping（1340 字节）保护 TLS 1.3 大证书握手
PostUp = nft add table inet nebula_wg; nft add chain inet nebula_wg mangle_fwd '{ type filter hook forward priority mangle; policy accept; }'; nft add rule inet nebula_wg mangle_fwd oifname "wg0" tcp flags syn tcp option maxseg size set 1340
PostDown = nft delete table inet nebula_wg

[Peer]
# 4. 对端为云控中心 DC-East WireGuard 汇聚网关，放行控制面与遥测网段
PublicKey = 7mK9pL2vR4xN8qW1zC5bF6tY3hJ0dA8sE9uG2iO4wP0=
PresharedKey = <ROTATED_EVERY_30D_BY_NEBULA_CTRL>
Endpoint = wg-east.prod.nebulacloud.local:51820
AllowedIPs = 10.240.12.89/32, 10.250.0.0/16
# 5. 每 25 秒保活穿透运营商 5G CGNAT，确保云端随时可主动下发控制指令
PersistentKeepalive = 25
```

### 3.2 跨机房双活流量调度与 `nebula-apigw` Anycast 接入

在同城双活（DC-East / DC-West）架构下，两个机房的 `nebula-apigw` 与 `nebula-ingest` 集群通过 Cilium BGP Control Plane 向各自核心交换机宣告相同的业务 VIP 前缀（例如 `10.250.100.0/24`），由园区路由器或骨干网依就近原则（最低 IGP Cost / 最短 AS-Path）完成智能引流。

#### 3.2.1 主备机房控制面（8443）与边缘面（8883/9443）路由隔离

为防止大规模遥测流量洪峰或某租户的异常重连挤压管理后台与数据库同步通道，跨机房互联必须实行逻辑三平面隔离（通过 VRF 或独立 VLAN + BGP Route Target 隔离）：
- **边缘数据 VRF（`VRF-EDGE`）**：承载所有网关 `8883` MQTT/TLS 与 `9443` gRPC 上行数据，允许跨机房 Anycast 双活分担；
- **管理控制 VRF（`VRF-MGMT`）**：专供运维人员访问 `8443` 控制面、`9108` Prometheus 指标采集与堡垒机，严禁与边缘终端直通；
- **数据同步 VRF（`VRF-REPL`）**：专供跨机房 PostgreSQL `16`（`5432`）同步流复制、Redis Sentinel（`6379`/`26379`）与 Elasticsearch `8.15`（`9200`/`9300`）跨集群复制（CCR）使用，须分配独立物理保障带宽（QoS 最高优先级队列），避免任何业务突发抢占数据库心跳导致脑裂。

---

## 4. 安全边界隔离、防火墙策略与 QoS 流量整形

工业控制系统同时满足等保 2.0 三级与 IEC 62443 分区分域要求。高可用绝不能以放宽防火墙规则（如 `permit ip any any`）为代价，所有容灾切换路径在投产前必须逐条完成对称白名单验证。

### 4.1 工业控制面与 OT 现场网络分段策略

网关作为 IT 云控网与 OT 工业现场网的唯一合法边界，默认开启内核态 `rp_filter = 2`（宽松反向路径校验，适配多 WAN 策略路由与非对称 ECMP 探测，注意切勿在多上联网关上设为严格模式 `rp_filter = 1` 否则会导致备线回包被内核丢弃！）。

#### 4.1.1 东西向微隔离与标准端口白名单校验

- 严禁不同车间 OT 子网通过汇聚网关（`NG-510`/`NG-520`）随意互访，跨车间通信须显式配置白名单并记录会话审计日志送至 `nebula-search`；
- 网关对云端仅放行明确端口：OpenAPI `443`、MQTT/TLS `8883`、边缘 gRPC `9443`、WireGuard `51820/UDP` 与对端 BGP `179`（仅限核心汇聚网关）；任何试图从网关主动发起对云端 PostgreSQL `5432`、Elasticsearch `9200` 或 Redis `6379` 的探测报文，均由边缘防火墙直接阻断并向 `nebula-alert` 触发高危入侵告警。

#### 4.1.2 拥塞时告警/控制流优先队列（DSCP EF/AF41）

当厂区主光纤断开、业务被迫回落至单条 4G/5G 链路（可用上行带宽可能骤降至 `5～15 Mbps`）时，若不启用分级 QoS 整形，`nebula-ota` 固件包下载或 `NG-420 Pro` 历史缓存补传将迅速塞满上行队列，把紧急跳闸告警延迟拖长至数十秒。网关侧通过 `tc` HTB + FQ-CoDel 队列纪律按 DSCP 标记执行四级调度：
1. **最高优先级（DSCP `EF` / 46，保证带宽 20%）**：BGP `179`、BFD `3784`、VRRP `112` 与紧急设备告警帧；
2. **高优先级（DSCP `AF41` / 34，保证带宽 35%）**：`nebula-ctrl` 控制指令（`9443`）与实时遥测主通道；
3. **中优先级（DSCP `AF21` / 18，保证带宽 30%）**：常规周期上报与监控指标抓取（`9108`）；
4. **低优先级（DSCP `CS1` / 8，限顶 15%，拥塞可丢弃）**：`NG-420 Pro` 断网补传（`x-nebula-traffic-class: replay`）与 `nebula-ota` 固件后台预下载。

---

## 5. 网络容灾故障模式库与现场排错手册

在跨机房与多链路组网中，故障往往表现为「间歇性超时」而非「完全不通」。运维工程师应遵循**物理层/LACP → 邻居协议（VRRP/BGP/BFD）→ 隧道 MTU/MSS → 防火墙与连接跟踪**的四段式排查顺序，严禁在未保留现场快照的情况下盲目重启网关设备。

### 5.1 典型路由环路、VRRP 双主与隧道黑洞定位

#### 5.1.1 非对称路由引发有状态防火墙丢包排查

- **典型现象**：启用双专线后，车间终端执行 `ping 10.250.10.5` 100% 畅通，但连接 `nebula-ctrl` `9443` 或 `nebula-apigw` `8443` 时在 TCP 三次握手完成后（`SYN-ACK` 阶段）持续超时重传。
- **根因定位**：去程走主专线穿过防火墙 A，而云端回程因缺少 `as-path prepend` 或 MED 误配经由备专线穿过防火墙 B；防火墙 B 未见到首包 `SYN`，判定该 `SYN-ACK` 为非法半开会话并静默丢弃。
- **快速修复**：在 `NG-520` 上执行 `vtysh -c "show bgp ipv4 unicast 10.250.0.0/16"` 与云端核心核对双向选路，确认 `Local-Pref` 与 `AS-Path Prepend` 严格对称；同时检查多 WAN 网关 `sysctl net.ipv4.conf.all.rp_filter` 是否被误设为 `1`（应改为 `2`）。

#### 5.1.2 故障抓包与一键路由快照脚本

当现场发生 VRRP 脑裂、BGP 邻居反复 `Idle/Active` 震荡或 WireGuard 隧道大包丢弃时，应第一时间运行标准化诊断脚本收集控制面与数据面快照，供云控值班架构师离线复盘：

```bash
#!/usr/bin/env bash
set -euo pipefail

# 1. 创建带时间戳的故障取证目录，禁止在未留痕前重启路由进程
STAMP="$(date +%Y%m%d_%H%M%S)"
OUT_DIR="/var/log/nebula-netdiag-${STAMP}"
mkdir -p "${OUT_DIR}"

# 2. 导出 FRR BGP 邻居状态、BFD 会话与内核路由表（仅 NG-510/NG-520 执行）
if command -v vtysh >/dev/null 2>&1; then
  vtysh -c "show bgp summary" > "${OUT_DIR}/bgp_summary.txt"
  vtysh -c "show bfd peers brief" > "${OUT_DIR}/bfd_peers.txt"
  vtysh -c "show ip route summary" > "${OUT_DIR}/route_summary.txt"
fi
ip -d addr show > "${OUT_DIR}/ip_addr.txt"
ip route show table all > "${OUT_DIR}/ip_routes_all.txt"

# 3. 核查 VRRP 角色状态、多 WAN 反向路径校验参数与 WireGuard 握手时间戳
systemctl status keepalived --no-pager > "${OUT_DIR}/keepalived_status.txt" || true
sysctl net.ipv4.conf.all.rp_filter net.netfilter.nf_conntrack_count > "${OUT_DIR}/sysctl_net.txt"
wg show all dump > "${OUT_DIR}/wg_dump.txt" 2>/dev/null || true

# 4. 执行路径 MTU 探测（测试 1352 字节负载 + 28 字节 ICMP 头 = 1380 不分片）
ping -c 5 -M do -s 1352 10.250.0.1 > "${OUT_DIR}/pmtu_1380_test.txt" 2>&1 || true

# 5. 并发抓包 15 秒捕获 VRRP(112)、BGP(179)、WireGuard(51820) 与 gRPC(9443) 握手异常
timeout 15 tcpdump -i any -nn -w "${OUT_DIR}/control_plane.pcap" \
  "proto 112 or tcp port 179 or udp port 51820 or tcp port 9443" || true

tar -czf "${OUT_DIR}.tar.gz" -C /var/log "nebula-netdiag-${STAMP}"
echo "[DONE] Network diagnostic bundle archived: ${OUT_DIR}.tar.gz"
```
