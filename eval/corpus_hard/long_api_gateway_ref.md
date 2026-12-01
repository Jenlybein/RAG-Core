# 星穹云控平台 OpenAPI 网关鉴权、流控配额与错误码全量参考

> 适用组件：`nebula-apigw`（北向统一接入网关），协同下游 `nebula-iam`、`nebula-ctrl`、`nebula-ingest`、`nebula-search`、`nebula-alert`、`nebula-ota` 及 Redis Sentinel（`6379`/`26379`）、PostgreSQL 16（`5432`）、Elasticsearch 8.15（`9200`）。  
> 适用版本：`v3.4`、`v3.6`、`v3.8`、`v4.0`、`v4.1`、`v4.2`、`v4.3`（当前 GA）；`v3.1` LTS 已于 2025-12-31 终止支持（EOL）。

## 1. OpenAPI 网关架构、接入端点与传输安全规范

星穹云控平台的北向 OpenAPI 网关 `nebula-apigw` 承担所有企业 ERP/MES/SCADA 集成系统、第三方运维平台以及 Web 控制台 BFF 的流量入口职责。网关采用无状态多活集群部署，负责 TLS 终结、多租户身份核验、分布式令牌桶流控、请求签名防篡改、上游健康检查与异常熔断，确保底层核心控制面与数据库免受突发流量和恶意重试冲击。

### 1.1 南北向路由拓扑、监听端口与 TLS 协议基线

#### 1.1.1 外部北向 443/8080 端口与内部控制面 8443 隔离

生产环境严格执行“南北向与控制面物理端口隔离”原则：
- **公网/专线北向 HTTPS（`443`）**：面向所有租户集成应用与控制台浏览器，强制启用 HTTPS（HTTP/1.1 与 HTTP/2），禁止明文访问。
- **内网受限调试/集群内代理端口（`8080`）**：仅绑定在 VPC 内部私有网段或 Service Mesh Sidecar 回环地址，用于同集群微服务调用或内部专线明文卸载后的上游接入，公网安全组严禁放行 `8080`。
- **内部控制面管理端口（`8443`）**：专供 `nebula-ctrl`、`nebula-iam`、`nebula-ota` 之间以及边缘汇聚网关（`NG-510`/`NG-520`）通过 WireGuard（`51820`）隧道访问控制面配置，绝不允许直接暴露于公网 L4 负载均衡。
- **可观测指标端口（`9108`）**：暴露 `/metrics` Prometheus 采集端点，仅允许监控子网 CIDR 拉取。

#### 1.1.2 mTLS 双向认证、TLS 1.3 加密套件与 SNI 多租户路由

自 `v4.0` 起，`nebula-apigw` 在 `443` 端口全面禁用 TLS 1.0/1.1 以及不安全的 CBC 密码套件，仅接受 **TLS 1.2（ECDHE-GCM/ChaCha20）与 TLS 1.3**。对于金融、电网与军工等高合规租户（`tier=enterprise-isolated`），网关支持基于 SNI 域名（如 `mtls.<tenant>.api.nebulacloud.io`）强制开启 mTLS 双向证书认证，要求客户端提供由 `nebula-iam` 租户专属中间 CA 签发的 X.509 客户端证书，并在内存中实时校验 OCSP Stapling 与短周期 CRL 吊销列表（刷新周期 60 秒）。

```nginx
# ==============================================================================
# nebula-apigw 边缘接入层核心配置片段（OpenResty / Envoy 适配参考，v4.1 - v4.3）
# 警告：严禁在生产关闭 TLS 1.2+ 强套件校验，严禁将 8080 端口暴露至公网
# ==============================================================================
upstream nebula_ctrl_backend {
    # 指向内部控制面 8443，采用最小连接数均衡与长连接池复用
    least_conn;
    server ctrl-01.nebula.internal:8443 max_fails=3 fail_timeout=15s;
    server ctrl-02.nebula.internal:8443 max_fails=3 fail_timeout=15s;
    server ctrl-03.nebula.internal:8443 max_fails=3 fail_timeout=15s;
    keepalive 256;
    keepalive_timeout 60s;
}

server {
    listen 443 ssl http2;
    server_name api.nebulacloud.io *.api.nebulacloud.io;

    # 强制使用 TLS 1.2 / 1.3 与前向保密算法套件
    ssl_protocols TLSv1.2 TLSv1.3;
    ssl_ciphers ECDHE-ECDSA-AES256-GCM-SHA384:ECDHE-RSA-AES256-GCM-SHA384:ECDHE-ECDSA-CHACHA20-POLY1305;
    ssl_prefer_server_ciphers on;
    ssl_session_cache shared:NEBULA_SSL:64m;
    ssl_session_timeout 10m;

    # 高安全租户开启可选/强制客户端证书验证，由 Lua/WASM 插件按 SNI 校验租户绑定关系
    ssl_client_certificate /etc/nebula-apigw/certs/tenant-intermediate-ca-bundle.pem;
    ssl_verify_client optional;
    ssl_verify_depth 3;

    # 限制单次请求体最大 10MB（OTA 固件直传走对象存储预签名 URL，不经 apigw 代理）
    client_max_body_size 10m;
    proxy_connect_timeout 3s;
    proxy_read_timeout 15s;
    proxy_send_timeout 10s;

    location /v4/devices/ {
        # 注入追踪头与客户端证书指纹，供下游 nebula-ctrl 做细粒度 RBAC 校验
        proxy_set_header X-Nebula-Request-Id $request_id;
        proxy_set_header X-Client-Cert-Fingerprint $ssl_client_fingerprint;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_http_version 1.1;
        proxy_set_header Connection "";
        proxy_pass https://nebula_ctrl_backend;
    }
}
```

### 1.2 请求公共头、幂等键与链路追踪约定

#### 1.2.1 必选与可选 HTTP 请求头规范

调用方发起任意北向 API 请求时，必须遵守以下头部协议：
- `X-Nebula-Tenant-Id`（必填）：租户全局唯一标识（格式 `tnt_<12位小写字母数字>`），网关会将其与 Token/API Key 归属租户交叉比对，任何不匹配立即以 `403`（`GW-40302`）拦截并写入安全审计事件。
- `X-Nebula-Timestamp`（HMAC 签名模式必填）：UTC Unix 秒级时间戳，允许与网关服务器时钟存在 ±300 秒偏差，超窗直接拒收（`GW-40104`）。
- `X-Nebula-Nonce`（HMAC 签名模式必填）：长度 16–64 字节的随机字符串（推荐 UUIDv4），用于 5 分钟窗口内的防重放校验。
- `X-Request-Id`（推荐）：调用方生成的追踪 ID；若省略，`nebula-apigw` 会自动签发 `req_<ulid>` 并在响应头回传，所有下游 `nebula-ctrl`、`nebula-search` 与 ES `9200` 审计日志均索引该字段。

#### 1.2.2 X-Idempotency-Key 幂等防重放机制与 Redis 缓存窗口

所有产生状态变更的写接口（如 `POST /v4/devices/{id}/commands` 下发设备控制指令、`POST /v4/ota/rollouts` 创建灰度升级波次、`POST /v4/iam/keys/rotate` 轮换密钥）均支持并强烈建议携带 `X-Idempotency-Key`（最长 128 字符）。`nebula-apigw` 将 `(tenant_id, http_method, path, idempotency_key)` 与请求体 SHA-256 摘要存入 Redis Sentinel（`6379`/`26379`），默认保留 **24 小时**：
1. 首次请求正常穿透下游并返回结果，网关原子写入响应状态码与响应体缓存。
2. 同一幂等键且请求体哈希一致的重复请求，直接返回首次缓存响应并附加头 `X-Idempotency-Replayed: true`，绝不二次触发下游 PLC/网关控制指令。
3. 若并发请求在首次请求尚未完成时到达，返回 `409 Conflict`（`GW-40902`）；若复用同一幂等键但修改了请求体参数，返回 `422 Unprocessable Entity`（`GW-42203`）。

---

## 2. 多模态鉴权体系与多维度流控配额

工业物联网北向生态同时涵盖 M2M 自动化脚本、企业 SSO 单点登录控制台、高频采集数据消费服务与跨地域边缘代理节点。`nebula-apigw` 统一封装了 HMAC-SHA256 签名、OAuth2/OIDC JWT 验签与多级 Redis 分布式流控引擎，将安全校验与过载保护前置在流量接入的第一毫秒。

### 2.1 HMAC-SHA256 签名、OAuth2/OIDC 令牌与多级流控配额矩阵

#### 2.1.1 HMAC-SHA256 请求签名规范与 300 秒防重放窗口

面向服务端 M2M 调用（例如客户 MES 系统定时向 `NG-420`、`NG-420 Pro` 下发工艺配方或批量拉取点位状态），推荐使用基于长期 `AccessKeyId` / `SecretAccessKey` 的 **Nebula-HMAC-SHA256（v4 签名规范）**。签名过程严禁在网络中明文传输 `SecretAccessKey`，具体计算步骤如下：
1. **构造规范查询串（CanonicalQueryString）**：将所有 URL Query 参数按参数名 ASCII 升序排列并进行 RFC 3986 百分比编码，以 `&` 拼接。
2. **计算载荷摘要（PayloadHash）**：对原始 HTTP 请求体计算小写十六进制 SHA-256；GET/DELETE 无载荷时使用空串哈希 `e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855`。
3. **构造规范请求（CanonicalRequest）**：按换行符 `\n` 依次拼接 `HTTPMethod`、`CanonicalURI`、`CanonicalQueryString`、`SignedHeaders`（小写排序后以 `;` 分隔，至少包含 `host;x-nebula-nonce;x-nebula-tenant-id;x-nebula-timestamp`）以及 `PayloadHash`。
4. **生成签名串（StringToSign）**：`NEBULA4-HMAC-SHA256\n<X-Nebula-Timestamp>\n<TenantId>\n<SHA256(CanonicalRequest)>`。
5. **派生密钥与签名**：`Signature = Hex(HMAC_SHA256(SecretAccessKey, StringToSign))`，填入头 `Authorization: NEBULA4-HMAC-SHA256 Credential=<AccessKeyId>, SignedHeaders=..., Signature=<Signature>`。

网关验签时先校验 `X-Nebula-Timestamp` 是否落在 ±300 秒窗口内，再用 Redis `SET key 1 EX 310 NX` 原子校验 `(AccessKeyId, Nonce)` 唯一性，彻底封堵截包重放攻击；随后查询本地 60 秒短缓存的密钥元数据并采用常量时间比较函数（Constant-Time Compare）比对签名，抵御时序侧信道探测。

#### 2.1.2 OAuth2 Client Credentials 与短时 JWT（RS256/ES256）验签流转

面向前端控制台、移动端巡检 App 以及短期委派集成，采用标准 OAuth 2.0 / OIDC 令牌模式：
- **令牌签发**：客户端向 `POST /v4/auth/oauth2/token`（由 `nebula-iam` 处理）提交 `client_credentials` 或 `authorization_code + PKCE`，换取有效期为 **15 分钟（900 秒）** 的短时 `access_token`（JWT 格式）与有效期 7 天的可轮换 `refresh_token`。
- **本地无状态验签**：`nebula-apigw` 每 5 分钟从 `nebula-iam` 内网 JWKS 端点拉取最新公钥集（`v4.2+` 默认使用 `ES256` 椭圆曲线签名，兼容 `v3.6`–`v4.1` 的 `RS256`），在网关内存完成签名、过期时间（`exp`）、签发者（`iss`）与受众（`aud`）校验，平均耗时低于 0.35 毫秒，无需每次请求回源 `nebula-iam`。
- **黑名单即时吊销**：当管理员执行紧急会话吊销或用户离职禁权时，`nebula-iam` 将 JWT 的 `jti` 或 `sid` 写入 Redis Sentinel 吊销集合（TTL 与令牌剩余有效期一致）并通过 Pub/Sub 广播至所有 `nebula-apigw` 实例，实现 **3 秒内全局生效** 的强制登出。

#### 2.1.3 令牌桶、漏桶与并发连接数三级流控模型（基于 Redis Sentinel 6379/26379）

为避免单个租户的突发批量查询或死循环脚本拖垮共享云控集群，`nebula-apigw` 实施四层递进流控防线：
1. **全局入口保护（Node-Level Guard）**：每个网关节点内置本地无锁并发计数器，默认单节点上限 25,000 活跃请求、内存水位超过 85% 时优先拒绝低优路由（`priority=low` 的历史导出与聚合搜索），保护控制面写通道。
2. **租户分布式令牌桶（Token Bucket via Redis Lua）**：使用 Redis Sentinel（`6379`/`26379`）执行原子 Lua 脚本实现微秒级令牌补充与扣减，支持短时突发（Burst 容量通常为稳态 QPS 的 2–3 倍）。为降低跨网络 RTT 开销，`v4.2` 引入了“本地批量预借令牌（Local Batch Lease）”模式：当租户 QPS 超过 500 时，每个网关节点每次向 Redis 批量申请 20 个令牌（缓存 200ms），将 Redis 压测负载降低 92% 且配额误差控制在 3% 以内。
3. **重型接口漏桶整形（Leaky Bucket）**：针对消耗 ES 8.15（`9200`）或 PG16（`5432`）大量 I/O 的接口（如全量审计检索 `/v4/audit/search`、历史遥测导出 `/v4/telemetry/export`、批量配置下发 `/v4/devices/batch-config`），强制走固定速率漏桶，不提供大突发额度，防止瞬间打满底层线程池。
4. **单租户在途并发上限（In-Flight Concurrency Cap）**：针对慢接口额外限制同一租户同时在途请求数（In-Flight），避免哪怕 QPS 很低但每个请求耗时 10 秒而占满上游所有 Worker 槽位。

所有通过或被拒的请求均在响应头中返回标准化配额观测信息：`X-RateLimit-Limit`（窗口配额上限）、`X-RateLimit-Remaining`（当前剩余令牌）、`X-RateLimit-Reset`（恢复满桶的 Unix 时间戳），被拒返回 `429 Too Many Requests` 时必带 `Retry-After`（建议退避秒数）。

#### 2.1.4 按租户套餐与硬件规模（NG-410 至 NG-520）划分的动态配额与突发容忍

星穹云控的配额账本不仅取决于租户订阅套餐（标准版、专业版、旗舰版、专属独享集群），还与租户名下已激活的边缘网关硬件规模动态挂钩：例如每新增 1 台 `NG-520`（40 Gbps 汇聚旗舰）或 5 台 `NG-420 Pro`（8GB RAM 增强边缘节点），平台会自动为该租户的“设备控制与影子查询组”动态追加额外基础 QPS 与并发连接配额；而以大量轻量导轨网关 `NG-410`（2GB RAM，固件功能止步 `v4.2`）为主的站点，平台则会对单个 `NG-410` 的南向实时指令频率施加更严格的每设备下发保护上限（默认单台 `NG-410` 不超过 5 次/秒控制下发，避免打爆其双核 ARM64 CPU 与 16GB eMMC 写保护）。

| 租户套餐 / 场景 | 接口路由分组 | 稳态 QPS 上限 | 突发 Burst 桶深 | 单租户在途并发上限 | 超限响应与动态配额升级策略 |
| --- | --- | --- | --- | --- | --- |
| 标准版（Standard） | 设备控制与配置写接口 `/v4/devices/*/commands` | 50 QPS | 100 | 30 | 返回 `429` + `GW-42901`；单台 `NG-410` 子限流 5 QPS |
| 标准版（Standard） | 实时遥测与影子查询 `/v4/devices/*/shadow` | 150 QPS | 300 | 80 | 返回 `429` + `Retry-After`；支持控制台自助购买临时扩容包 |
| 标准版（Standard） | 审计与日志全文检索 `/v4/audit/search`（ES `9200`） | 10 QPS | 15 | 6 | 强制漏桶整形，单次时间跨度限 <= 7 天，防 ES 断路器触发 |
| 专业版（Pro） | 设备控制与配置写接口 `/v4/devices/*/commands` | 300 QPS | 600 | 150 | 每挂载 1 台 `NG-510` 自动追加 +15 QPS，上限 1,200 QPS |
| 专业版（Pro） | 实时遥测与影子查询 `/v4/devices/*/shadow` | 800 QPS | 2,000 | 400 | 启用本地预借令牌模式；支持批量查询单次最多 200 台网关 |
| 专业版（Pro） | 历史遥测批量导出 `/v4/telemetry/export` | 20 QPS | 25 | 12 | 超过 10 万点位强制切异步任务（`202 Accepted`），防阻塞 |
| 旗舰版（Enterprise） | 设备控制与配置写接口 `/v4/devices/*/commands` | 1,500 QPS | 3,500 | 600 | 每挂载 1 台 `NG-520` 自动追加 +40 QPS，保障大厂产线联动 |
| 旗舰版（Enterprise） | 实时遥测与影子查询 `/v4/devices/*/shadow` | 4,000 QPS | 10,000 | 1,500 | 独立 Redis 分片记账；允许按厂区子账号划分二级配额池 |
| 旗舰版（Enterprise） | OTA 灰度编排与固件查询 `/v4/ota/*` | 100 QPS | 200 | 50 | 固件下载经 302 跳转 CDN/对象存储预签名链接，不计网关带宽 |
| 旗舰版（Enterprise） | 审计与日志全文检索 `/v4/audit/search`（ES `9200`） | 80 QPS | 120 | 30 | 绑定 ES 专属热节点查询队列，单次时间跨度限 <= 30 天 |
| 专属集群（Dedicated） | 全局核心北向 API（物理隔离实例） | 10,000+ QPS | 25,000 | 5,000 | 独享 `nebula-apigw` 与 Redis Sentinel，支持自定义 SLA 配额 |
| 全套餐通用安全保护 | 认证与令牌签发 `/v4/auth/oauth2/token` | 20 QPS / IP | 40 / IP | 15 / IP | 连续 10 次鉴权失败触发源 IP 临时封禁 15 分钟（`GW-42905`） |

```yaml
# ==============================================================================
# nebula-apigw 声明式流控、多级配额账本与熔断降级配置（v4.2 - v4.3）
# 注意：所有变更须经 GitOps 审核并由 nebula-operator 灰度同步至边缘接入层
# ==============================================================================
apiVersion: apigw.nebulacloud.io/v1alpha2
kind: RateLimitAndCircuitPolicy
metadata:
  name: prod-northbound-guard
  namespace: nebula-apigw
spec:
  redisBackend:
    # 指向控制面 Redis Sentinel 26379，开启本地预借令牌降低跨 AZ RTT
    sentinelMasterName: "nebula-apigw-ratelimit"
    sentinelEndpoints:
      - "sentinel-01.nebula.internal:26379"
      - "sentinel-02.nebula.internal:26379"
      - "sentinel-03.nebula.internal:26379"
    localLeaseThresholdQps: 500
    localLeaseBatchSize: 20
    localLeaseTtlMs: 200
    # Redis 整体不可达时降级为节点本地保守配额（原配额 40%），严禁放开无限制流量
    failOpenFallbackRatio: 0.40

  routePolicies:
    - routeGroup: "device-control-write"
      pathPrefix: "/v4/devices/"
      methods: ["POST", "PUT", "PATCH"]
      algorithm: "token-bucket"
      perDeviceGuard:
        # 保护双核轻量网关 NG-410 免受高频指令风暴打垮 CPU/eMMC
        NG-410: { maxQps: 5, burst: 10 }
        NG-420: { maxQps: 15, burst: 30 }
        NG-420 Pro: { maxQps: 60, burst: 120 }
        NG-510: { maxQps: 150, burst: 300 }
        NG-520: { maxQps: 400, burst: 800 }
      circuitBreaker:
        errorRateThresholdPercent: 25
        minRequestsInWindow: 100
        windowSeconds: 30
        openDurationSeconds: 20

    - routeGroup: "audit-es-search"
      pathPrefix: "/v4/audit/search"
      methods: ["GET", "POST"]
      algorithm: "leaky-bucket"
      # 强制限制 ES 8.15 慢查询并发，防止级联拖垮网关线程池
      maxInFlightPerTenant: 12
      requestTimeoutMs: 8000
      circuitBreaker:
        p99LatencyThresholdMs: 3000
        errorRateThresholdPercent: 30
        openDurationSeconds: 30
        retryAfterHeaderSeconds: 30
```

### 2.2 IP 白名单、地理围栏与边缘通道代理透传

#### 2.2.1 租户级 CIDR 白名单与动态 WAF 拦截规则

租户安全管理员可在 `nebula-iam` 中为每个 API Key 独立绑定源 IPv4/IPv6 CIDR 白名单（最多 64 条网段）及国家/地区地理围栏。请求进入 `nebula-apigw` 时，白名单校验执行在 HMAC 验签之前：非法来源 IP 直接在毫秒内返回 `403 Forbidden`（`GW-40305`），不消耗后端加密算力，同时将源 IP 与目标 Key ID 写入 `nebula-alert` 安全观测流，以便触发异地撞库告警。

#### 2.2.2 经由 NG-510/NG-520 汇聚网关代理调用北向接口的透传头校验

在半封闭工厂内网中，车间内网 MES 系统常无法直连公网，而是经由机房 `NG-510`/`NG-520` 汇聚网关通过 WireGuard（`51820`）安全隧道代理访问云控 API。此类代理流量必须携带 `X-Nebula-Edge-Proxy-Id` 及由汇聚网关硬件密钥（`NG-520` 由 TPM 2.0 芯片签名）背书的 `X-Nebula-Proxy-Attestation` 头；`nebula-apigw` 会校验该汇聚网关确属当前租户且处于在线可信状态，严禁普通客户端伪造 `X-Forwarded-For` 绕过 IP 白名单策略。

---

## 3. 错误码全量参考、重试退避与故障定位指南

星穹 OpenAPI 坚持**“确定性语义、可机读处置、可一键溯源”**的错误契约设计。调用方程序绝不应解析中文错误描述文本（`message` 字段随时可能优化措辞），而必须严格依据 HTTP 状态码、`code`（格式 `GW-<5位数字>`）与 `retryable` 布尔标记决定自动重试、降级或人工介入。

### 3.1 统一错误响应契约、全量业务错误码矩阵与 SDK 重试规范

#### 3.1.1 RFC 7807 扩展错误响应体结构与 Trace-ID 关联

所有非 `2xx` 响应统一返回 `Content-Type: application/problem+json; charset=utf-8`，顶层字段固定包含：
- `type`：错误类别文档锚点 URI；
- `status`：与 HTTP 响应行一致的整数状态码；
- `code`：星穹全局唯一业务错误码（前两位表示领域：`40` 鉴权权限、`42` 参数与限流、`49` 幂等冲突、`50` 上游/网关异常、`53` 边缘设备与协议不可达）；
- `message`：面向排查人员的可读摘要（遵循请求头 `Accept-Language` 返回中文或英文）；
- `retryable`：布尔值，明确告知 SDK 该错误是否具备幂等重试价值；
- `retry_after_ms`：可选整数，仅在限流或上游熔断时给出精确退避建议；
- `request_id` 与 `trace_id`：贯穿 `nebula-apigw`、`nebula-ctrl`、`nebula-search` 与 ES `9200` 日志的分布式追踪凭证；
- `details`：结构化字段错误数组或上游拒绝原因（生产环境自动脱敏，绝不回显 SQL 语句、内部 IP 或堆栈）。

#### 3.1.2 4xx 客户端鉴权、配额与参数校验类错误排障策略

4xx 错误绝大多数源于调用方配置错误、凭据过期或超出配额，**除 `408`、`409`（进行中幂等锁）与 `429` 外均不可盲目重试**：
1. **签名校验失败（`GW-40102`）**：80% 的现场工单由三类低级错误引发——未对 URL Query 参数按 ASCII 字典序重排、代理网关改写了 `Host` 头导致服务端参与签名的 `host` 与客户端不一致、或使用了换行符 `\r\n` 拼接 `CanonicalRequest`（必须使用纯 LF `\n`）。
2. **时间戳超窗（`GW-40104`）**：调用方服务器未启用 NTP 或容器宿主机发生时钟漂移超过 300 秒。可在响应头 `Date` 中读取云控标准 UTC 时间并校准本地时钟。
3. **跨租户越权拒绝（`GW-40302`）**：Token/API Key 所属租户与路径中的 `device_id` 或请求头 `X-Nebula-Tenant-Id` 不一致。多发生在代维服务商同时管理多个客户工厂、脚本切换凭据未同步刷新租户上下文的场景。
4. **设备能力不匹配（`GW-42208`）**：例如向 `NG-410` 下发 `v4.3` 专属边缘 AI 推理容器任务或 72 小时 NVMe 缓存指令，或者向 `NG-420` 下发 `NG-520` 专属的 25G SFP28/TPM 2.0 配置，网关校验模型能力矩阵后会直接拦截，避免下发到边缘引发异常重启。

#### 3.1.3 5xx 上游控制面、索引与边缘设备下发超时类错误处置

5xx 错误代表平台侧或边缘链路侧异常：
- **`GW-50201` / `GW-50301`（上游不可达或熔断开启）**：通常由下游 `nebula-ctrl`（`8443`）滚动发版抖动、Redis Sentinel（`26379`）主从切换或 `nebula-search`（ES `9200`）触发断路器所致。客户端必须严格遵守响应头 `Retry-After` 退避，切忌在熔断期间持续高频重试加剧雪崩。
- **`GW-50402`（同步控制指令等待边缘确认超时）**：调用 `POST /v4/devices/{id}/commands?sync=true` 时，网关默认等待边缘设备通过 `8883`（MQTT/TLS）或 `9443`（gRPC）回传执行回执最多 **10 秒**。当现场蜂窝网络高延迟或 `NG-420` 正忙于 RS485 总线重试时可能触发超时——注意此时指令**可能已在边缘执行成功**，客户端绝不能直接无保护重发，而应先调用 `GET /v4/devices/{id}/commands/{cmd_id}` 查询最终状态，或从一开始即使用异步模式 + `X-Idempotency-Key`。

#### 3.1.4 指数退避 + 全抖动（Full Jitter）客户端重试算法与熔断红线

所有接入星穹 OpenAPI 的生产客户端 SDK 必须内置以下重试纪律：
1. 仅当 `retryable == true`（涵盖 `429`、`502`、`503`、`504` 以及部分 `409` 进行中锁冲突）且非只读请求已携带 `X-Idempotency-Key` 时，才允许自动重试。
2. 最大重试次数不超过 **4 次**；退避时长优先取响应头 `Retry-After`，若无则采用全抖动指数退避：`sleep = random(0, min(max_cap_ms, base_ms * 2^attempt))`，推荐 `base_ms = 500`、`max_cap_ms = 16000`。
3. 严禁对 `400`、`401`、`403`、`404`、`422` 自动重试；若客户端触发连续 `401`（如密钥已被轮换吊销），应立即暂停定时轮询并向本地监控告警，避免 10 秒内触发 `GW-42905` 源 IP 封禁。

| 错误码 | HTTP 状态码 | 错误常量 | 触发条件与典型根因 | 允许自动重试 | 推荐客户端处置与排障入口 |
| --- | --- | --- | --- | --- | --- |
| `GW-40001` | 400 | `MALFORMED_JSON_BODY` | 请求体 JSON 语法错误或超过 10MB 体积上限 | 否 | 检查序列化编码与 Content-Type，大文件改走预签名直传 |
| `GW-40101` | 401 | `TOKEN_EXPIRED_OR_REVOKED` | JWT 超过 15m 有效期或 `jti` 已被写入 Redis 黑名单 | 否（换票后可） | 使用 `refresh_token` 或 `client_credentials` 重新换票 |
| `GW-40102` | 401 | `HMAC_SIGNATURE_MISMATCH` | HMAC-SHA256 签名不匹配（Query 排序/LF 换行/Host 偏差） | 否 | 启用 SDK 调试模式核对 `CanonicalRequest` 与待签串 |
| `GW-40104` | 401 | `TIMESTAMP_SKEW_EXCEEDED` | `X-Nebula-Timestamp` 与网关服务器偏差超过 ±300 秒 | 否 | 校对本地 NTP 服务并参考响应头 `Date` 校准时钟 |
| `GW-40105` | 401 | `NONCE_REPLAY_DETECTED` | 5 分钟窗口内重复提交同一 `(AccessKeyId, Nonce)` | 否 | 每次重试必须重新生成 UUIDv4 Nonce 并重算签名 |
| `GW-40301` | 403 | `RBAC_PERMISSION_DENIED` | 账号或服务主体缺少目标资源与动作的 RBAC 权限 | 否 | 查阅 `details.missing_permission` 向租户管理员申请授权 |
| `GW-40302` | 403 | `TENANT_ISOLATION_VIOLATION` | Token 所属租户与 `X-Nebula-Tenant-Id` 或目标设备不匹配 | 否 | 检查多租户代理上下文，该事件已自动触发安全审计记录 |
| `GW-40305` | 403 | `IP_OR_MTLS_POLICY_BLOCKED` | 来源 IP 不在 CIDR 白名单，或高安全租户缺失有效 mTLS 证书 | 否 | 核对出口公网 NAT IP 或检查客户端证书链与 CRL 吊销状态 |
| `GW-40402` | 404 | `GATEWAY_DEVICE_NOT_FOUND` | 指定 `device_id` 不存在或已被逻辑软删除/解绑 | 否 | 同步最新设备资产清单，确认未误传历史序列号 |
| `GW-40902` | 409 | `IDEMPOTENCY_IN_PROGRESS` | 同一 `X-Idempotency-Key` 的首次请求仍在下游执行中 | 是（退避 1s） | 等待 1–2 秒后携带相同幂等键重试以获取缓存结果 |
| `GW-42203` | 422 | `IDEMPOTENCY_PAYLOAD_CONFLICT` | 复用了已存在的 `X-Idempotency-Key` 但请求体摘要发生变化 | 否 | 修正业务参数冲突，为新业务操作生成全新幂等键 |
| `GW-42208` | 422 | `HARDWARE_CAPABILITY_UNSUPPORTED` | 下发指令超出机型/固件能力（如向 `NG-410` 下发 NPU 或 v4.3 特性） | 否 | 按设备 `hardware_model` 与 `firmware_version` 做好能力分支 |
| `GW-42901` | 429 | `TENANT_RATE_LIMIT_EXCEEDED` | 租户路由组 QPS/突发令牌桶耗尽或单设备下发频率超限 | 是（按头退避） | 严格遵循 `Retry-After` 秒数退避，必要时升级套餐配额 |
| `GW-42905` | 429 | `AUTH_BRUTEFORCE_IP_BANNED` | 单源 IP 连续 10 次 401 鉴权失败触发 15 分钟自动封禁 | 否（解封前） | 立刻停止错误脚本并修正密钥，等待封禁过期或提单解封 |
| `GW-50301` | 503 | `UPSTREAM_CIRCUIT_OPEN` | 下游 `nebula-ctrl`/`nebula-search` 熔断器打开快速失败 | 是（按头退避） | 执行 Full Jitter 指数退避，查看平台状态页与告警通告 |
| `GW-50402` | 504 | `EDGE_COMMAND_ACK_TIMEOUT` | 同步下发 10s 内未收到边缘网关经 `8883`/`9443` 返回回执 | 否（先查状态） | 先查指令状态接口确认是否已落地，严禁直接重复下发控制 |

```http
HTTP/1.1 429 Too Many Requests
Date: Tue, 12 May 2026 08:42:19 GMT
Content-Type: application/problem+json; charset=utf-8
X-Request-Id: req_01JX8M4K9Q2W7P6R3V5N8B1C4D
X-RateLimit-Limit: 300
X-RateLimit-Remaining: 0
X-RateLimit-Reset: 1778575344
Retry-After: 5

{
  "type": "https://docs.nebulacloud.io/errors/GW-42901",
  "status": 429,
  "code": "GW-42901",
  "message": "Tenant rate limit exceeded for route group 'device-control-write' (Pro tier: 300 QPS).",
  "retryable": true,
  "retry_after_ms": 5000,
  "request_id": "req_01JX8M4K9Q2W7P6R3V5N8B1C4D",
  "trace_id": "4bf92f3577b34da6a3ce929d0e0e4736",
  "details": {
    "tenant_id": "tnt_huadong0082a",
    "route_group": "device-control-write",
    "per_device_throttled": false
  }
}
```

```bash
#!/usr/bin/env bash
# ==============================================================================
# 星穹 OpenAPI v4 HMAC-SHA256 签名调试与幂等下发排障脚本
# 适用场景：快速验证 GW-40102 签名不一致、GW-40104 时钟偏差及 429 限流头
# ==============================================================================
set -euo pipefail

API_HOST="${NEBULA_API_HOST:-api.nebulacloud.io}"
TENANT_ID="${NEBULA_TENANT_ID:?请导出 NEBULA_TENANT_ID}"
ACCESS_KEY="${NEBULA_ACCESS_KEY:?请导出 NEBULA_ACCESS_KEY}"
SECRET_KEY="${NEBULA_SECRET_KEY:?请导出 NEBULA_SECRET_KEY}"
DEVICE_ID="${1:?用法: $0 <DEVICE_ID>}"

METHOD="POST"
URI="/v4/devices/${DEVICE_ID}/commands"
QUERY="sync=false"
TS="$(date -u +%s)"
NONCE="$(cat /proc/sys/kernel/random/uuid 2>/dev/null || uuidgen)"
IDEMP_KEY="diag-${DEVICE_ID}-${TS}"
BODY='{"command":"read_diagnostics","params":{"include_emmc":true,"timeout_sec":8}}'

# 1. 计算请求体 SHA-256 摘要（必须使用无尾部换行的原始字节）
BODY_HASH="$(printf '%s' "${BODY}" | openssl dgst -sha256 | awk '{print $NF}')"

# 2. 构造 CanonicalRequest（严格使用纯 LF 换行，SignedHeaders 按字母序排列）
SIGNED_HEADERS="host;x-nebula-nonce;x-nebula-tenant-id;x-nebula-timestamp"
CANONICAL_HEADERS="host:${API_HOST}\nx-nebula-nonce:${NONCE}\nx-nebula-tenant-id:${TENANT_ID}\nx-nebula-timestamp:${TS}\n"
CANONICAL_REQ="${METHOD}\n${URI}\n${QUERY}\n${CANONICAL_HEADERS}\n${SIGNED_HEADERS}\n${BODY_HASH}"
CANONICAL_HASH="$(printf '%b' "${CANONICAL_REQ}" | openssl dgst -sha256 | awk '{print $NF}')"

# 3. 计算 StringToSign 与 HMAC-SHA256 最终签名
STRING_TO_SIGN="NEBULA4-HMAC-SHA256\n${TS}\n${TENANT_ID}\n${CANONICAL_HASH}"
SIGNATURE="$(printf '%b' "${STRING_TO_SIGN}" | openssl dgst -sha256 -hmac "${SECRET_KEY}" | awk '{print $NF}')"

# 4. 发起带幂等键的 HTTPS 443 请求并打印完整响应头（含 X-RateLimit-* 与 X-Request-Id）
curl -i -sS -X "${METHOD}" "https://${API_HOST}${URI}?${QUERY}" \
  -H "Content-Type: application/json" \
  -H "X-Nebula-Tenant-Id: ${TENANT_ID}" \
  -H "X-Nebula-Timestamp: ${TS}" \
  -H "X-Nebula-Nonce: ${NONCE}" \
  -H "X-Idempotency-Key: ${IDEMP_KEY}" \
  -H "Authorization: NEBULA4-HMAC-SHA256 Credential=${ACCESS_KEY}, SignedHeaders=${SIGNED_HEADERS}, Signature=${SIGNATURE}" \
  -d "${BODY}"
```

---

## 4. API 版本生命周期与 v3.1 至 v4.3 兼容变更清单

为保障工业客户长达 5–8 年的 MES/ERP 系统平滑对接，星穹 OpenAPI 严格遵循语义化主版本路径前缀（`/v3/...` 与 `/v4/...`）和不少于 12 个月的废弃过渡期。

### 4.1 URL 版本演进策略与废弃日落（Sunset）机制

#### 4.1.1 v3.1（EOL）至 v3.8 旧版签名与分页接口迁移

- **`v3.1`（已于 2025-12-31 正式 EOL）**：早期采用 `HMAC-SHA1` 签名与无防重放 Nonce 校验，并支持基于偏移量的 `offset/limit` 深度分页。自 2026-01-01 起，`nebula-apigw` 在生产环境已彻底拒绝 `/v3.1/` 与 `HMAC-SHA1` 请求，返回 `410 Gone`（`GW-41001`）。
- **`v3.4` — `v3.8`**：升级至 `HMAC-SHA256` 与 `RS256` JWT，引入 `Deprecation: true` 与 `Sunset` RFC 8594 标准响应头。针对大租户万级网关列表查询，自 `v3.8` 起逐步用游标分页（`cursor` + `page_size`）替代 `offset`，消除 PG16 `5432` 深分页全表扫描导致的 504 抖动。

#### 4.1.2 v4.0 至 v4.3 新增批量下发、流式导出与 NG-410 能力协商

- **`v4.0`**：全面启用 `/v4/` 路径与 RFC 7807 `application/problem+json` 统一错误契约；上线 `X-Idempotency-Key` 24 小时幂等保护与 `NG-520` TPM 2.0 代理背书校验。
- **`v4.1` — `v4.2`**：引入 `ES256` JWT、本地预借令牌流控模式以及按机型（`NG-410`..`NG-520`）细化的单设备写保护上限；新增 `/v4/telemetry/export` 异步流式导出任务。
- **`v4.3`（当前 GA）**：新增 `/v4/devices/capabilities` 能力协商接口与跨厂区批量指令编排（单次最多 2,000 台网关），自动识别并跳过仅支持至 `v4.2` 功能集的 `NG-410` 节点的新特性字段，返回结构化 `partial_skipped` 摘要而非整体报错。

### 4.2 Prometheus 9108 网关黄金指标与 SLA 监控项

`nebula-apigw` 在内网 `9108` 端口暴露的四大黄金指标是判断北向服务健康度的唯一事实源：`nebula_apigw_requests_total{tenant_id,route_group,status_class}`（吞吐与错误率）、`nebula_apigw_request_duration_seconds_bucket`（网关自身开销与上游耗时拆分直方图）、`nebula_apigw_ratelimit_rejected_total{reason}`（限流拒收细分）以及 `nebula_apigw_circuit_breaker_state`（0 关闭、1 半开、2 熔断打开）。生产 SLA 承诺核心控制与认证路由的网关层额外 P99 延迟低于 **15 毫秒**，月度可用性不低于 **99.95%**。
