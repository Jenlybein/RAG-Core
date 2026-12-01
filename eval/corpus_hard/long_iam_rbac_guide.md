# 星穹云控平台多租户身份认证、RBAC 权限矩阵与密钥轮换实施手册

> 适用组件：`nebula-iam`（统一身份认证与授权中心），协同 `nebula-apigw`（`443`/`8080`）、`nebula-ctrl`（`8443`/`9443`）、`nebula-ingest`（`8883`）、`nebula-ota`、`nebula-alert`、`nebula-search` 及底层 PostgreSQL 16（`5432`）、Redis Sentinel（`6379`/`26379`）、Elasticsearch 8.15（`9200`）。  
> 适用机型与版本：全系工业边缘网关 `NG-410`、`NG-420`、`NG-420 Pro`、`NG-510`、`NG-520`；平台与固件版本 `v3.4`–`v4.3`（当前 GA），`v3.1` LTS 已于 2025-12-31 终止支持（EOL）。

## 1. 多租户隔离架构与统一身份认证（SSO / MFA / mTLS）

在星穹云控平台（NebulaCloud）的多租户 SaaS 与集团私有化混合部署场景下，数十家制造集团、数百座工厂及数万台工业边缘网关共享同一套云控编排底座。身份认证与权限隔离的任何微小缺陷，都可能导致跨厂区误控产线 PLC、窃取工艺配方或大面积离线。`nebula-iam` 坚持**零信任（Zero Trust）、最小权限（Least Privilege）、职责分离（SoD）与默认拒绝（Default Deny）**四大安全基线。

### 1.1 租户、组织、厂区与网关资产四级隔离模型

#### 1.1.1 PG16 行级安全（RLS）与 ES 8.15 租户索引路由隔离

星穹平台的资产边界按四级树形层级严格划分：**平台全局（Platform） -> 租户（Tenant，`tnt_*`） -> 组织/事业部（Org，`org_*`） -> 厂区/站点（Site，`site_*`） -> 边缘网关与子设备（Device，`gw_*`）**。
- **元数据层纵深防御（PG16 `5432`）**：自 `v4.0` 起，除应用层 ORM 强制携带 `tenant_id` 外，PG16 核心业务表（`devices`、`ota_rollouts`、`iam_bindings`、`api_keys`）全面开启数据库原生 **Row-Level Security（RLS）** 策略。每个请求事务开启时，连接池必须先执行 `SET LOCAL app.current_tenant_id = '<tenant_id>'`，即使微服务代码出现漏写 `WHERE tenant_id = ?` 的缺陷，PG16 引擎也会在内核层拦截跨租户读写。
- **日志与检索层隔离（ES 8.15 `9200`）**：标准版与专业版租户采用带 `tenant_id` 强制过滤别名（Filtered Alias）与自定义路由键（`_routing = tenant_id`）；旗舰版与专属集群租户则分配独立物理索引前缀 `nebula-audit-<tenant_id>-*`，彻底杜绝相邻租户查询负载互相干扰或索引级信息泄露。

#### 1.1.2 边缘网关设备身份根（X.509 / NG-520 TPM 2.0 硬件托管）

每一台出厂的星穹网关均具备唯一的硬件身份根，接入 `8883`（MQTT/TLS）和 `9443`（gRPC）时严禁使用静态共享口令：
- **`NG-410` / `NG-420` / `NG-420 Pro` / `NG-510`**：出厂烧录不可导出的一次性引导证书（Bootstrap Birth Certificate），首次通电连接 `nebula-iam` 的 `8443` 注册端点完成租户认领（Claim）后，立即换发由租户专属中间 CA 签发、有效期 90 天的运行时 X.509 设备证书，私钥存放于受文件系统 ACL 与 dm-crypt 加密分区保护的 `/var/lib/nebula/pki/` 目录。
- **`NG-520`（旗舰 2U 汇聚网关，`v3.8+` 支持，`v4.0+` 强制）**：依托主板内置的 **TPM 2.0 硬件安全芯片**，运行时 ECDSA P-256 设备私钥直接在 TPM 芯片内部生成并永久锁定（Non-Exportable Key），TLS 握手与代理背书签名均由芯片硬件完成；同时将固件启动链 PCR0/PCR7 度量摘要随心跳上报 `nebula-iam`，防止物理拆机窃取硬盘离线伪造汇聚节点。

### 1.2 企业联邦认证（OIDC / SAML 2.0）与强制 MFA 基线

#### 1.2.1 OIDC/SAML 2.0 属性映射与 JIT 账号生命周期同步

大中型工业客户应关闭本地静态密码登录，全面接入企业身份提供商（如 Azure AD / Entra ID、Okta、Keycloak、飞书或企业微信 IdP）。`nebula-iam` 支持同时为每个租户绑定主备两套 OIDC 1.0 或 SAML 2.0 联邦配置，并支持 **SCIM 2.0 自动离职同步**：员工在企业 HR 系统离职或调岗后 60 秒内，SCIM 推送将自动冻结其在星穹平台的账号，并把其所有在途 JWT 会话 `sid` 写入 Redis Sentinel（`6379`/`26379`）黑名单，3 秒内切断控制台与 API 访问。

#### 1.2.2 WebAuthn/FIDO2 硬件密钥与高危操作二次步进认证（Step-Up MFA）

所有具备写权限的运维与管理员账号必须强制绑定多因素认证（优先推荐 WebAuthn/FIDO2 物理安全密钥，其次为 TOTP 动态口令，禁止使用纯短信验证码作为唯一二因素）。对于以下五类高危操作，即便当前会话已通过初始 MFA，`nebula-iam` 仍会强制要求 5 分钟内刚完成的 **Step-Up MFA 二次认证**：
1. 发起覆盖超过 100 台网关或包含任意 `NG-510`/`NG-520` 汇聚节点的 OTA 灰度升级；
2. 修改租户级 IP 白名单、关闭强制 mTLS 开关或更改联邦 IdP 配置；
3. 创建、轮换或吊销租户主 API Key 与中间 CA 签名密钥；
4. 下发工业网关远程 SSH 紧急维护临时通道（有效上限 30 分钟）；
5. 审批临时提权（Break-Glass）工单或导出全量安全审计日志。

```yaml
# ==============================================================================
# nebula-iam 多租户联邦认证、Step-Up MFA 与会话安全基线配置（v4.1 - v4.3）
# 警告：严禁在生产环境将 enforce_mfa_for_writers 或 pg_rls_strict 设为 false
# ==============================================================================
tenant_security_policy:
  tenant_id: "tnt_huadong0082a"
  isolation_mode: "strict-rls-and-dedicated-alias"
  pg_rls_strict: true

  federation:
    protocol: "oidc"
    issuer_url: "https://idp.corp-manufacturing.example/realms/ot-ops"
    client_id: "nebulacloud-prod-console"
    # 客户端密钥通过 KMS 密文引用注入，禁止明文写入 Git 仓库
    client_secret_kms_ref: "kms://cn-east/nebula-iam/oidc-secret-v3"
    jit_provisioning: true
    scim_deprovision_revoke_sessions: true
    # 将企业 IdP 分组映射为星穹 RBAC 内置或自定义角色
    group_role_mapping:
      "OT-SRE-Admins": ["tenant_security_admin", "fleet_ops_lead"]
      "Plant-A-Engineers": ["site_operator@site_suzhou_01"]
      "Corp-Internal-Audit": ["security_auditor"]

  mfa_policy:
    enforce_mfa_for_writers: true
    allowed_factors: ["webauthn", "totp"]
    disallow_sms_as_sole_factor: true
    step_up_ttl_seconds: 300
    step_up_required_actions:
      - "ota:rollout:create_large_batch"
      - "iam:key:rotate"
      - "iam:policy:write"
      - "device:ssh_tunnel:open"

  session_limits:
    access_token_ttl_seconds: 900
    refresh_token_ttl_seconds: 604800
    idle_timeout_seconds: 1800
    max_concurrent_sessions_per_user: 3
```

---

## 2. RBAC 与 ABAC 混合授权体系及全量权限矩阵

单纯的粗粒度角色（如“管理员/只读”）无法满足跨地域多工厂的安全合规要求——例如苏州厂区的现场工程师应当可以重启苏州车间的 `NG-410`/`NG-420` 并调整 Modbus 采集点表，但绝不能触碰宁波厂区的设备，更不能擅自修改机房 `NG-520` 汇聚网关的 BGP `179` 路由或查看审计密钥。`nebula-iam` 采用 **RBAC（基于角色的访问控制）+ Scope（组织/厂区作用域）+ ABAC（基于标签、机型、时间窗的条件属性）** 的三层混合鉴权引擎。

### 2.1 内置角色定义、厂区作用域隔离与全量 RBAC 权限矩阵

#### 2.1.1 权限原子语法（domain:resource:action）与显式拒绝优先原则（Deny-Overrides）

所有授权判断最终归结为三元组权限字符串 `<domain>:<resource>:<action>`，例如 `device:command:execute`、`ota:rollout:approve`、`iam:key:revoke`、`alert:silence:create`、`audit:log:export`。策略求值引擎遵循严格的三条铁律：
1. **默认拒绝（Implicit Deny）**：若主体绑定的所有策略均未命中 `Allow`，请求直接以 `403 Forbidden`（`GW-40301`）拒绝。
2. **显式拒绝最高优先（Explicit Deny Overrides Allow）**：只要任一组织级防线策略（Guardrail Policy）或角色策略命中了 `Deny`，即便用户同时拥有超级管理员角色，该操作也必定被拦截。例如集团安全部可对所有非机房运维角色下发全局 `Deny` 规则，彻底锁死 `NG-510`/`NG-520` 的固件降级权限。
3. **作用域交集原则**：主体角色权限与其被授予的 `scope`（如 `site:site_suzhou_01`）取交集生效；访问超出作用域的任意网关均按“资源不可见或越权”拒止。

#### 2.1.2 平台级、租户级、厂区级与服务主体（Service Account）四类主体模型

- **平台运维主体（Platform SRE）**：仅管理云端底座（`nebula-operator`、PG16、ES 8.15、Redis Sentinel），**默认无权查看或操控任何客户租户的业务点位与网关控制通道**；如需协助客户排障，必须由客户租户管理员在控制台签发有时效的受托支持工单令牌。
- **租户治理主体**：强制推行“三员分立”——租户超级管理员（`tenant_owner`）、安全与 IAM 管理员（`tenant_security_admin`）及独立审计员（`security_auditor`）。其中 `security_auditor` 具备全租户只读与审计日志导出权，但绝对禁止任何写操作，且 `tenant_owner` 无法删改或关闭已落盘的审计事件。
- **厂区一线主体**：包括车队/厂区运维负责人（`fleet_ops_lead`）、现场工程师（`site_operator`）与只读巡检员（`site_viewer`），权限严格锚定在指定 `site_id` 列表内。
- **机器服务主体（Service Account / Workload Identity）**：专供外部 MES/ERP 系统、CI/CD 流水线与边缘自动化脚本使用。服务主体禁止绑定控制台交互登录权限，必须采用精确到单个接口组的最小权限策略，并强制绑定 API Key 过期时间与源 IP 白名单。

#### 2.1.3 结合设备标签与硬件机型（NG-410 至 NG-520）的 ABAC 条件约束

在 `v4.0+` 中，每条策略均可附加 `condition` 条件块，在运行时动态校验以下上下文属性：
- `device.hardware_model`：区分轻量导轨网关（`NG-410`、`NG-420`）、边缘 AI 节点（`NG-420 Pro`）与核心汇聚机架设备（`NG-510`、`NG-520`），避免现场电工误操作机房核心汇聚节点。
- `device.tags.tier`：区分 `mission-critical`（核心联锁产线）、`standard`（常规监测）与 `lab`（测试台架），对核心产线强制要求双人审批与维护窗限制。
- `request.time_window_utc` 与 `request.mfa_verified`：限定批量 OTA 升级或远程重启仅允许在工厂停线检修时段（如周日 01:00–05:00）且完成 Step-Up MFA 后执行。
- `request.source_ip` 与 `request.mtls_verified`：对敏感写操作要求来源 IP 属于企业办公专线网段或通过 mTLS 认证。

#### 2.1.4 临时提权（JIT Break-Glass）双人审批与自动回收机制

面对深夜 P0 产线故障，现场工程师可能临时需要超出日常角色范围的权限（例如临时获得 `NG-510` 汇聚网关的配置回滚权或开启 30 分钟紧急 SSH 隧道）。严禁将高危角色长期静态赋予一线人员，而应通过 `nebula-iam` 的 **JIT Break-Glass（及时破窗提权）** 流程：
1. 申请人提交关联告警单号（如 `INC-20260512-09`）、目标设备列表与提权时长（上限 2 小时）；
2. 系统自动路由至值班指挥官或 `tenant_security_admin` 进行双人审批（审批人不可与申请人为同一人，必须完成 Step-Up MFA）；
3. 审批通过后，`nebula-iam` 签发绑定单次工单上下文的短期提权凭证，所有操作在审计日志中打上 `break_glass=true` 高亮标记；
4. 到达有效期后权限在 3 秒内自动回收，并强制关闭已开启的临时 SSH 隧道，同时在次日生成专项合规复核清单发送给 `security_auditor`。

| 角色标识（Role ID） | 适用主体 | 网关查询与控制下发 | OTA 灰度与回滚 | IAM 与密钥管理 | 告警规则与静默 | 审计检索与默认作用域 |
| --- | --- | --- | --- | --- | --- | --- |
| `tenant_owner` | 租户主责负责人 | 全租户读写（受护栏约束） | 创建/审批/暂停/回滚 | 任命安全员；不可删审计 | 全租户读写 | 全租户只读；限本租户 |
| `tenant_security_admin` | 安全与合规管理员 | 仅只读资产与证书态 | 无（职责分离） | 全量角色/SSO/密钥/白名单 | 安全告警读写 | 全租户只读；限本租户 |
| `security_auditor` | 独立内审/外审员 | 仅只读资产与拓扑 | 仅只读发布历史 | 仅只读策略与密钥元数据 | 仅只读告警历史 | 全租户审计导出；零写权 |
| `fleet_ops_lead` | 集团车队运维主管 | 全租户或指定 Org 读写 | 创建波次、暂停与回滚 | 无 | 告警规则与静默读写 | 仅查操作日志；Org/全租户 |
| `ota_release_approver` | 变更发布审批官 | 仅只读设备版本态 | 审批/熔断/紧急回滚 | 无 | 仅只读发布期告警 | 仅查 OTA 审计；全租户 |
| `site_operator` | 厂区一线工程师 | 指定 Site 导轨网关读写 | 仅限 `lab`/单台预检 | 无 | 指定 Site 静默 <= 2h | 仅查本 Site 日志；限 Site |
| `site_aggregator_admin` | 机房核心网络专家 | `NG-510`/`NG-520` 读写 | 汇聚节点独立波次 | 仅限所辖汇聚证书续期 | 网络与 BGP/VRRP 告警 | 仅查所辖机房；需 MFA |
| `site_viewer` | 生产监控大屏/巡检员 | 指定 Site 只读影子/点位 | 仅只读 | 无 | 仅只读与确认（ACK） | 无审计导出权；限 Site |
| `sre_oncall_responder` | 值班告警响应工程师 | 只读+紧急只读诊断命令 | 一键全局暂停（Pause） | 无 | ACK/升级/静默/收敛 | 仅查近 7 天排障日志 |
| `svc_mes_controller` | 外部 MES 服务主体 | 绑定标签设备写指令 | 无 | 不可自建密钥 | 无 | 无；强制 IP 白名单+HMAC |
| `svc_telemetry_reader` | BI/数据湖消费服务 | 仅只读遥测与导出接口 | 无 | 无 | 仅只读告警事件流 | 无；强制漏桶配额限制 |
| `break_glass_temp` | 临时破窗提权主体 | 工单指定设备受限写 | 工单指定回滚动作 | 禁止修改任何 IAM 策略 | 仅限关联故障静默 | 全程录像与高亮审计；<=2h |

```json
{
  "policy_version": "2026-01",
  "policy_id": "pol_suzhou_rail_gateway_ops",
  "description": "允许苏州厂区一线工程师管理本厂区导轨网关，但显式禁止操控 NG-510/NG-520 汇聚节点及非维护窗重启",
  "statements": [
    {
      "sid": "AllowRailGatewayOperationsInSite",
      "effect": "Allow",
      "actions": [
        "device:shadow:read",
        "device:config:write",
        "device:command:execute",
        "alert:silence:create"
      ],
      "resources": [
        "nrn:nebula:tnt_huadong0082a:site/site_suzhou_01:device/*"
      ],
      "conditions": {
        "StringIn": {
          "device.hardware_model": ["NG-410", "NG-420", "NG-420 Pro"]
        },
        "NumericLessThanEquals": {
          "alert.silence_duration_minutes": 120
        }
      }
    },
    {
      "sid": "ExplicitDenyCoreAggregatorsAndProdRebootOutsideWindow",
      "effect": "Deny",
      "actions": [
        "device:config:write",
        "device:command:reboot",
        "ota:rollout:create"
      ],
      "resources": [
        "nrn:nebula:tnt_huadong0082a:*:device/*"
      ],
      "conditions": {
        "StringIn": {
          "device.hardware_model": ["NG-510", "NG-520"]
        }
      }
    },
    {
      "sid": "RequireStepUpMfaForCriticalLineCommands",
      "effect": "Deny",
      "actions": ["device:command:execute"],
      "resources": ["nrn:nebula:tnt_huadong0082a:site/site_suzhou_01:device/*"],
      "conditions": {
        "StringEquals": { "device.tags.tier": "mission-critical" },
        "Bool": { "request.step_up_mfa_verified": false }
      }
    }
  ]
}
```

### 2.2 代维服务商跨租户受托访问与权限边界防穿透

#### 2.2.1 受托访问令牌（Delegated AssumeRole）有效期与只读降级

当工业客户委托第三方系统集成商（SI）或星穹原厂专家协助排障时，严禁共享客户管理员账号或长期导出 API Key。客户应在控制台配置“外部受托主体信任策略”，指定被委托方租户 ID、最大授权角色（默认仅限 `site_viewer` 或只读诊断权限）以及单次授权有效期（最长 7 天）。受托方换取的短期 STS 令牌最长有效 **30 分钟**，且随时可被客户侧一键撤销。

#### 2.2.2 越权访问实时告警（ALM-1501）与会话强制吊销

`nebula-iam` 与 `nebula-apigw` 对所有跨租户异常探测（如携带租户 A 凭据频繁遍历租户 B 的 `device_id`，触发 `GW-40302` 超过 5 次/分钟）会实时推送 P0 安全事件 `ALM-1501` 至 `nebula-alert`，并自动执行三步联动阻断：写入 Redis Sentinel 会话与 Key 冻结集合、通知 `nebula-apigw` 在 3 秒内拒绝该主体的后续所有请求、保存最近 15 分钟完整请求头与源 IP 快照供安全团队溯源。

---

## 3. 密钥、证书全生命周期管理与零停机轮换 SOP

工业产线往往 7×24 小时连续运行，任何粗暴的“直接覆盖旧密钥再通知业务方修改配置”的轮换方式，都会在瞬间造成 MES 系统断连或数千台边缘网关同时掉线。星穹平台对全栈 10 余类密钥与证书资产统一执行**“双轨重叠（Dual-Active Overlap）-> 灰度切流 -> 零残留观测 -> 安全吊销”**的四阶段零停机轮换准则。

### 3.1 API Key、JWT 签名密钥、mTLS 证书与数据库主密钥零停机双轨轮换实施

#### 3.1.1 租户 API Key 与服务主体密钥双活灰度轮换（Dual-Key Overlap）

每个服务主体（如 `svc_mes_controller`）在 `nebula-iam` 中允许同时激活最多 **2 对 API Key**（Primary 与 Secondary）。标准 90 天定期轮换流程如下：
1. **阶段一（签发副密钥）**：安全管理员或自动化密钥管家（Vault/KMS）调用 `POST /v4/iam/service-accounts/{id}/keys` 创建 `key_v2`（状态 `ACTIVE`），此时 `key_v1` 仍保持 `ACTIVE`，业务流量零中断。
2. **阶段二（业务侧滚动切换）**：将 `key_v2` 注入客户 MES 集群或 CI 密文库并逐节点滚动重启消费进程。
3. **阶段三（零流量观测期）**：通过 `nebula-iamctl key usage --key-id <key_v1> --window 24h` 观察旧密钥 `key_v1` 的调用计数；确认连续 24 小时 QPS 归零后，先将其切换为 `DEPRECATED`（允许放行但向响应头注入 `X-Nebula-Key-Deprecated: true` 并记入告警日报）保留 48 小时安全垫。
4. **阶段四（安全吊销与清理）**：确认无任何长尾脚本依赖后，执行吊销（`REVOKED`）；若属密钥泄露应急场景，则跳过观测期直接吊销，Redis Sentinel 广播后 3 秒内全网失效。

#### 3.1.2 JWKS（RS256/ES256）非对称签名密钥自动滚动与平滑过渡

`nebula-iam` 签发 OAuth2 JWT 所用的非对称私钥每 **30 天** 自动轮换一次（`v4.2+` 默认使用 `ES256` P-256 曲线），平滑过渡依赖标准的 `kid`（Key ID）多公钥共存机制：
- **T - 24h（预发布公钥）**：生成新密钥对 `kid_new`，将其公钥提前加入 `/v4/auth/.well-known/jwks.json` 公钥集（此时新公钥仅用于验签，不参与签发），确保所有 `nebula-apigw` 实例（5 分钟轮询周期）与下游缓存 100% 同步新公钥。
- **T = 0（切换签发指针）**：`nebula-iam` 将活跃签发密钥切换为 `kid_new`，此后新颁发的短时 JWT（有效期 15 分钟）全部携带 `kid_new`，而尚未过期的旧 JWT 仍可通过 JWKS 中保留的 `kid_old` 公钥正常验签。
- **T + 24h（摘除旧公钥）**：旧令牌已全部自然过期，自动将 `kid_old` 从 JWKS 移除并安全销毁旧私钥句柄。

#### 3.1.3 边缘网关 mTLS 8883/9443 与 WireGuard 51820 密钥分波次轮换（含 NG-410/NG-520 差异）

边缘网关设备证书（默认有效期 90 天）与 WireGuard 隧道静态私钥（默认每 180 天轮换）严禁在同一分钟内全网并发刷新，否则数万台设备的 TLS 重新握手与 CSR 签发会瞬间打满 `nebula-iam` 与 `nebula-ctrl` CPU。平台内置基于设备 ID 哈希散列的 **30 天提前自动续期窗口**（证书剩余 30 天时随机分散在 14 天内自动发起静默 CSR 续签）：
- **常规机型（`NG-420`、`NG-420 Pro`、`NG-510`）**：通过 `8443` 控制通道采用双槽位证书原子替换——新证书落盘并经本地 `openssl verify` 校验链完整后，先在备用连接测试 `8883`/`9443` 握手成功，再平滑切走旧连接。
- **轻量机型（`NG-410`）**：由于其仅配备 2GB RAM、16GB eMMC 且固件功能止步 `v4.2`（`v4.3` 仅接收安全补丁），在签发 CSR 时强制采用轻量级 **ECDSA P-256**（严禁下发 RSA-4096 导致双核 ARM64 握手超时），并禁止开启频繁的本地临时密钥写盘以保护 eMMC 寿命。
- **旗舰汇聚机型（`NG-520`）**：续签前先在 TPM 2.0 硬件芯片的备用持久化句柄槽位（`0x81010002`）生成新密钥对并提交带 PCR 引证的 CSR；新证书激活且 VRRP（IP 协议号 `112`）双机状态稳定后，再擦除旧句柄（`0x81010001`），全程私钥永不离开硬件安全芯片。
- **WireGuard（`51820`）零断流轮换**：`nebula-ctrl` 先在云端聚合网关上为同一设备临时添加第二组 Peer 公钥配置（双 Peer 并存 10 分钟），再通知边缘网关切换新私钥并触发握手，确认新隧道通畅后再移除旧 Peer 公钥。

#### 3.1.4 PG16 5432 透明数据加密（KEK/DEK 信封加密）与应急泄露熔断吊销

PG16（`5432`）中存储的客户第三方 Webhook 密钥、OIDC Client Secret、Modbus 私有密钥等敏感字段，均采用两级信封加密（Envelope Encryption）：外层密钥加密密钥（KEK）托管在硬件 HSM / 云 KMS 中，每 **365 天** 轮换一次；内层数据加密密钥（DEK，AES-256-GCM）按租户独立生成，每 **180 天** 轮换一次。轮换 KEK 时仅需离线批处理任务对少量加密的 DEK 密文执行“解包-重加密”（Re-Wrap），无需重写海量业务密文表，全程对 `5432` 在线查询零锁表影响。

一旦发生代码仓库误提交明文 API Key 或高危安全事件（P0），值班安全员必须立即执行应急熔断吊销：在 2 分钟内吊销泄露凭据、强制失效关联会话、冻结异常源 IP，并拉取 ES 8.15（`9200`）中该密钥过去 72 小时的全量访问审计轨迹核查是否发生越权读取。

| 凭据 / 密钥资产类别 | 推荐算法与密钥长度 | 默认有效期 | 双轨重叠宽限期 | 自动化轮换触发机制 | 泄露应急吊销时限与生效方式 |
| --- | --- | --- | --- | --- | --- |
| 租户 M2M API Key | 256-bit CSPRNG + HMAC-SHA256 | 90 天（最长 180 天） | 7 天（双 Key 并存） | 到期前 14 天发工单；支持 Vault 自动拉取 | <= 3 秒；写 Redis Sentinel 黑名单广播 |
| OAuth2 Access JWT | ES256（P-256）/ 兼容 RS256 | 15 分钟（900s） | 无（短时自动换票） | 客户端凭 Refresh Token 无感续票 | <= 3 秒；吊销 `jti`/`sid` 写入 Redis |
| JWKS 平台签发私钥 | ECDSA P-256（`v4.2+` 默认） | 30 天 | 48 小时（前 24h+后 24h） | `nebula-iam` 定时任务全自动滚动 | <= 5 分钟；强制刷新网关 JWKS 并作废旧 `kid` |
| 边缘设备运行时 mTLS 证书 | ECDSA P-256 X.509v3 | 90 天 | 14 天（提前 30 天散列） | 网关定时经 `8443` 静默 CSR 自动续签 | <= 60 秒；写 OCSP/短周期 CRL 断开 `8883`/`9443` |
| `NG-520` TPM 2.0 硬件私钥 | TPM2 ECDSA P-256（不可导出） | 180 天 | 双槽位句柄原子切换 | 随证书周期自动切换 TPM 持久化槽位 | <= 60 秒；吊销证书并要求双人审批重证明 |
| 租户专属中间 CA 证书 | ECDSA P-384 | 3 年 | 180 天（双 CA 信任链） | 人工审批触发交叉签名平滑过渡 | P0 应急；需分波次全量重签下游边缘设备 |
| WireGuard `51820` 隧道私钥 | Curve25519（Noise_IKpsk2） | 180 天 | 10 分钟（双 Peer 并存） | `nebula-ctrl` 分厂区夜间窗口编排轮换 | <= 10 秒；云端即刻摘除故障 Peer 公钥 |
| PG16 `5432` 数据库账号口令 | 32 字节高熵口令 + SCRAM-SHA-256 | 90 天 | 24 小时（蓝绿双角色） | `nebula-operator` 滚动更新 Secret 与连接池 | <= 30 秒；`ALTER ROLE ... NOLOGIN` + 踢会话 |
| ES 8.15 `9200` 内部服务令牌 | mTLS + 256-bit Bearer Token | 90 天 | 24 小时 | `nebula-operator` 自动重载不重启集群 | <= 30 秒；调用 ES `_security/api_key` 撤销 |
| 信封加密 KEK / 租户 DEK | AES-256-GCM（HSM 托管 KEK） | KEK 365 天 / DEK 180 天 | 多版本 `key_ver` 共存 | 后台低优协程异步 Re-Wrap，零锁表 | 应急触发 KMS 禁用旧版本并加速重加密 |
| JIT Break-Glass 临时凭证 | 短时签名 Token（绑定工单 ID） | 30 分钟–2 小时 | 不允许重叠续期 | 到期由 `nebula-iam` 定时任务自动回收 | <= 3 秒；安全员随时一键提前终止提权 |

```bash
#!/usr/bin/env bash
# ==============================================================================
# 星穹云控平台服务主体 API Key 零停机双轨轮换与紧急吊销 SOP 脚本（v4.1 - v4.3）
# 安全红线：严禁将新生成的 Secret 打印至标准日志或明文写入共享文件
# ==============================================================================
set -euo pipefail

ACTION="${1:?用法: $0 <rotate|verify-drain|revoke-emergency> <TENANT_ID> <SA_ID> [OLD_KEY_ID]}"
TENANT_ID="${2:?缺少 TENANT_ID}"
SA_ID="${3:?缺少 Service Account ID}"
OLD_KEY_ID="${4:-}"

# 1. 前置校验当前操作员已完成 Step-Up MFA 且具备 tenant_security_admin 角色
nebula-iamctl whoami --require-step-up-mfa --tenant "${TENANT_ID}" >/dev/null

case "${ACTION}" in
  rotate)
    # 阶段一：创建副密钥（Secondary），保持旧密钥 ACTIVE 实现零停机双轨共存
    echo "[STEP 1] 为服务主体 ${SA_ID} 签发双轨新密钥并直接写入本地 KMS/Vault..."
    NEW_KEY_JSON="$(nebula-iamctl key create \
      --tenant "${TENANT_ID}" \
      --service-account "${SA_ID}" \
      --ttl-days 90 \
      --output json)"
    NEW_KEY_ID="$(printf '%s' "${NEW_KEY_JSON}" | jq -r '.key_id')"
    # 将密文管道直传至 Vault，避免 SecretAccessKey 落盘或出现在命令历史中
    printf '%s' "${NEW_KEY_JSON}" | vault kv put "secret/nebula/${TENANT_ID}/${SA_ID}/pending" - >/dev/null
    echo "[OK] 新密钥 ${NEW_KEY_ID} 已激活并安全入库，请触发业务方滚动加载配置。"
    ;;

  verify-drain)
    # 阶段二：检查旧密钥最近 24 小时调用量是否完全归零，归零后先降级为 DEPRECATED
    : "${OLD_KEY_ID:?verify-drain 模式必须传入 OLD_KEY_ID}"
    HITS="$(nebula-iamctl key usage --tenant "${TENANT_ID}" --key-id "${OLD_KEY_ID}" --window 24h --field total_requests)"
    echo "[INFO] 旧密钥 ${OLD_KEY_ID} 过去 24h 调用量: ${HITS}"
    if [[ "${HITS}" -eq 0 ]]; then
      nebula-iamctl key deprecate --tenant "${TENANT_ID}" --key-id "${OLD_KEY_ID}" --grace-hours 48
      echo "[OK] 旧密钥已标记为 DEPRECATED，将在 48h 宽限期后自动进入吊销队列。"
    else
      echo "[BLOCK] 旧密钥仍有活跃流量，禁止吊销！请检查 ES 9200 审计日志定位残留客户端 IP。"
      exit 2
    fi
    ;;

  revoke-emergency)
    # 应急泄露熔断：立即全局吊销并经 Redis Sentinel 26379 在 3 秒内广播全网阻断
    : "${OLD_KEY_ID:?revoke-emergency 模式必须传入 OLD_KEY_ID}"
    echo "[CRITICAL] 执行 P0 紧急吊销密钥 ${OLD_KEY_ID} 并冻结关联活跃会话..."
    nebula-iamctl key revoke --tenant "${TENANT_ID}" --key-id "${OLD_KEY_ID}" --immediate --reason "emergency-compromise"
    nebula-iamctl session revoke-by-key --tenant "${TENANT_ID}" --key-id "${OLD_KEY_ID}"
    # 立即导出过去 72h 该密钥的审计访问轨迹供安全团队溯源
    nebula-iamctl audit export --tenant "${TENANT_ID}" --key-id "${OLD_KEY_ID}" --last 72h \
      --out "/var/audit/compromise_${OLD_KEY_ID}_$(date +%Y%m%dT%H%M%S).jsonl"
    echo "[DONE] 应急阻断已完成，请在 30 分钟内完成根因核查与新密钥补发。"
    ;;
esac
```

### 3.2 合规审计日志（ES 8.15）与不可篡改哈希链留存

#### 3.2.1 必录 IAM 审计事件清单与 365 天冷热分层归档

所有身份与授权事件均异步可靠投递至 Elasticsearch 8.15（`9200`）审计集群，涵盖：登录成败、MFA 挑战与绕过尝试、角色/策略增删改、API Key 创建/降级/吊销、JIT Break-Glass 申请与审批、跨租户 `GW-40302` 拒绝以及边缘网关证书签发与 TPM 度量失败。审计索引热层保留 30 天（毫秒级检索）、温层保留 90 天、冷层压缩归档至开启 WORM（一次写入多次读取）对象锁的归档存储保留不少于 **365 天**，每小时生成一个跨分片 SHA-256 哈希链锚点用于等保 2.0 三级与 ISO 27001 完整度校验。

#### 3.2.2 审计日志脱敏红线与独立只读审计员职责分离

审计管道内置强制正则与字段级脱敏引擎，严禁将 `Authorization` 头、`SecretAccessKey`、OIDC `client_secret`、PG16 密码或 mTLS 私钥原文写入任何日志字段（仅记录前 6 位 Key ID 前缀与 SHA-256 指纹）。同时，`nebula-iam` 在底层强制约束：`tenant_owner` 与 `tenant_security_admin` 均不具备删除审计索引或暂停审计采集的权限，确保高权限内部人员的操作全程受 `security_auditor` 独立监督。

---

## 4. v3.1 至 v4.3 IAM 安全架构演进与升级注意事项

### 4.1 从旧版静态密码与单密钥到零信任架构的演进

#### 4.1.1 v3.1（EOL）至 v3.8 权限模型与签名算法迁移清单

- **`v3.1`（已于 2025-12-31 EOL）至 `v3.4`**：早期仅支持 4 种静态粗粒度角色且无厂区 Scope 隔离，服务账号仅允许单一密钥（轮换存在 1–5 分钟业务闪断窗口）。升级至 `v4.x` 前，必须通过 `nebula-iamctl migrate-roles --dry-run` 将旧角色拆分为标准三员分立与厂区作用域绑定。
- **`v3.6` — `v3.8`**：引入双轨 API Key 轮换、OIDC/SAML 2.0 联邦认证与 SCIM 离职联动；新增对 `NG-420 Pro` 与 `NG-520` 设备证书体系的底层支持。

#### 4.1.2 v4.0 至 v4.3 TPM 2.0 硬件证明、ES256 切换与 NG-410 补丁边界

- **`v4.0` — `v4.1`**：全面落地 PostgreSQL 16 行级安全（RLS）、ABAC 条件策略引擎、JIT Break-Glass 双人审批以及 `NG-520` TPM 2.0 硬件私钥托管与 PCR 启动度量校验。
- **`v4.2` — `v4.3`（当前 GA）**：JWT 默认签名算法由 `RS256` 平滑切换至更高性能的 `ES256`；新增代维服务商受托访问令牌（Delegated AssumeRole）与 WireGuard `51820` 双 Peer 零断流轮换。需特别注意：`NG-410` 功能固件停留在 `v4.2`（`v4.3` 仅提供 CVE 安全补丁与根/中间 CA 信任链更新），其身份认证仍使用轻量级文件系统加密保护的 ECDSA P-256 证书，不支持 TPM 2.0 硬件证明，规划 ABAC 策略时切勿将 `device.tpm_attested == true` 误应用于包含 `NG-410` 的常规车间分组。
