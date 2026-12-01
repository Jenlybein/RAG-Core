# 安全基线加固、密钥合规与等保三级检查清单

> 适用平台：星穹云控平台（NebulaCloud `v3.1`–`v4.3`）与星穹工业网关（NebulaGate `NG-410` / `NG-420` / `NG-420 Pro` / `NG-510` / `NG-520`）  
> 文档编号：`NC-SEC-MLPS3-2026-099`  
> 合规依据：GB/T 22239-2019《信息安全技术 网络安全等级保护基本要求》（第三级）、GB/T 39786-2021《信息安全技术 信息系统密码应用基本要求》（密评三级）、IEC 62443-3-3 SL3  
> 密级：内部受控（信息安全部与合规审计委员会审定）

## 1. 星穹工业物联网安全架构与纵深防御模型

星穹工业网关与云控平台（NebulaGate / NebulaCloud）横跨企业 IT 办公网、云端微服务集群与工业 OT 生产控制现场。一旦攻击者突破边缘 RS485/CAN/以太网接入点或云端 OpenAPI（`443`/`8080`）入口，可能造成产线 PLC 恶意停机、固件供应链投毒或大规模工业工艺数据泄漏。为此，平台按照**“零信任身份基石 + 最小权限微隔离 + 硬件级可信根 + 不可篡改审计闭环”**四大原则构建纵深防御体系，全面满足国家网络安全等级保护 2.0 第三级（MLPS 2.0 Level 3）及商用密码应用安全性评估（密评）要求。

### 1.1 五层纵深安全边界与端口最小暴露面

任何生产环境上线前必须遵循“默认全拒绝（Default Deny）”防火墙策略，仅放行经过架构委员会备案的标准业务端口。严禁在公网或不可信厂区网直接暴露 PostgreSQL 16（`5432`）、Elasticsearch 8.15（`9200`）、Redis Sentinel（`6379`/`26379`）或各微服务内部指标接口 Prometheus `/metrics`（`9108`）。

#### 1.1.1 云边端五层安全防御纵深划分

1. **物理与硬件可信根层**：旗舰汇聚网关 `NG-520`（2U 机架 x86_64 16核，32GB ECC，2×512GB NVMe RAID1，双路 300W 热插拔，支持 `v3.8`..`v4.3`）内置独立 **TPM 2.0 安全芯片**，支持 UEFI Secure Boot 与硬件级私钥不可导出保护；边缘计算网关 `NG-420 Pro`（八核 ARM64 + 6 TOPS NPU，8GB RAM，128GB NVMe，支持 `v3.6`..`v4.3`）与汇聚网关 `NG-510`（1U x86_64 8核，16GB ECC，支持 `v3.1`..`v4.3`）支持 TrustZone/OP-TEE 或软件 HSM 加密存储分区；轻量型 `NG-410`（双核 ARM64，2GB RAM，16GB eMMC，-30~65℃，功能固件至 `v4.2`，`v4.3` 仅提供 CVE 安全补丁）与标准型 `NG-420`（四核 ARM64，4GB RAM，32GB eMMC，可选 4G，支持 `v3.1`..`v4.3`）通过出厂烧录的唯一 OTP（One-Time Programmable）根密钥派生设备凭证。
2. **网络微隔离与加密隧道层**：厂区网关至云端 `nebula-ingest` 强制走双向认证 mTLS 1.3（MQTT `8883` / gRPC `9443`）或点对点 WireGuard（UDP `51820`）加密隧道；厂区汇聚侧 `NG-510`/`NG-520` 启用的 BGP（TCP `179`）必须开启 TCP-AO 或 MD5 认证签名，VRRP（IP 协议号 `112`）强制绑定认证密钥与独立管理 VLAN，严防路由劫持与伪造主网关欺骗。
3. **身份鉴别与三权分立层**：云端统一由 `nebula-iam`（控制面 HTTPS `8443`）执行 RBAC + ABAC 细粒度鉴权，严格落实等保三级**“系统管理员 / 安全保密管理员 / 安全审计员”三权分立**原则，三类角色互斥且均强制启用硬件 UKey 或 TOTP 双因素认证（MFA）。
4. **应用与供应链完整性层**：`nebula-ota` 下发的所有网关固件包均须携带双签名（ECDSA P-384 + 国密 SM2 可选）及 SBOM 软件物料清单；云端全部容器镜像均经过 Cosign 验签与 CVE 零高危门禁扫描后方可由 `nebula-operator` 调度上线。
5. **集中审计与态势感知层**：所有管理操作、登录鉴别、权限变更、控制指令下发及固件升级日志经 `nebula-search`（ES `9200`）写入独立的 WORM（一次写入多次读取）防篡改索引，留存周期不少于 `180 天`（金融与关键信息基础设施行业按 `365 天` 配置），并实时对接 `nebula-alert` 触发异常行为阻断。

#### 1.1.2 全型号星穹网关与云端组件安全能力差异基线表

在实施安全加固与等保定级测评时，必须结合现场部署的硬件型号与固件版本（`v3.1`–`v4.3`）核对实际具备的原生安全能力与补偿措施：

| 评估对象 / 硬件型号 | 固件 / 平台版本 | 硬件可信根与启动校验 | 传输加密协议与算法 | 本地敏感数据加密方式 | 远程运维接入限制 | 等保三级达标状态与补偿要求 |
| --- | --- | --- | --- | --- | --- | --- |
| `NG-410` | `v4.2`（`v4.3` 仅安全补丁） | OTP 唯一根密钥 + 签名镜像验签 | TLS 1.3（ECDHE-AES256-GCM） | eMMC `/var/nebula` LUKS2 软加密 | 默认禁用 SSH，仅通过 `8443` 临时隧道 | 达标；禁止用于需硬件 TPM 2.0 的核心区 |
| `NG-420` | `v3.8`–`v4.3` | OTP + ARM TrustZone 签名启动 | TLS 1.3 + WireGuard `51820` | eMMC 凭据区 AES-256-GCM 封装 | 堡垒机 MFA + 限时 30 分钟工单授权 | 达标；4G 链路须强制开启 APN 专网隔离 |
| `NG-420 Pro` | `v3.6`–`v4.3` | ARM TrustZone + OP-TEE 安全世界 | TLS 1.3 / 国密 TLCP（SM2/SM4） | 128GB NVMe 72h 缓存全盘 LUKS2 | 物理串口默认锁定，需物理短接帽解锁 | 达标；NPU 推理模型加载前执行 SHA-256 校验 |
| `NG-510` | `v3.8`–`v4.3` | UEFI Secure Boot + 软件 HSM | TLS 1.3 / TLCP + BGP `179` MD5 | 2×256GB NVMe RAID1 全卷加密 | 独立带外管理口 + IP 白名单 + MFA | 达标；须关闭机箱未用 GE/SFP+ 物理端口 |
| `NG-520` | `v3.8`–`v4.3` | **独立 TPM 2.0** + UEFI Secure Boot | TLS 1.3 / TLCP + 硬件 AES-NI | TPM 2.0 密封密钥 + NVMe RAID1 加密 | 零明文口令，仅支持 TPM 绑定证书登录 | 完全达标（满足密评三级硬件私钥不出片） |
| `NG-420` / `NG-510`（遗留） | `v3.1`（已 EOL 2025-12-31） | 仅基础 SHA-256 镜像校验 | TLS 1.2（无国密、无自动轮换） | 明文配置 + 静态混淆口令 | 遗留固定密钥 SSH 风险高 | **不达标（高危项）**；须限期升级 `v4.2+` 或物理隔离 |
| `nebula-apigw` | `v4.0`–`v4.3` | K8s 只读根文件系统 + Cosign 验签 | HTTPS `443`（禁用 `8080` 公网暴露） | 无本地持久化明文凭据 | 严禁 `kubectl exec`，仅审计接口 | 达标；开启 WAF 规则与动态 JWT 黑名单 |
| `nebula-ctrl` / `nebula-iam` | `v4.0`–`v4.3` | 非 root（UID 10001）+ Seccomp | mTLS 1.3（`8443`）内部全链路 | KMS 信封加密落盘 PG16 | 三权分立 + 4-Eyes 审批流 | 达标；会话超时强制 15 分钟自动登出 |
| `nebula-ingest` | `v4.0`–`v4.3` | 非 root + 只读镜像 | mTLS `8883` / gRPC `9443` | 内存敏感令牌清零保护 | 独立网络策略隔离南向区与管理区 | 达标；启用每设备连接限速防 DDoS 耗尽 |
| `nebula-search`（ES `9200`） | ES `8.15` + `v4.3` | 节点间 Transport mTLS 加密 | HTTPS `9200` + 细粒度索引 RBAC | 磁盘级加密 + WORM 审计索引锁 | 严禁匿名访问，关闭动态脚本执行 | 达标；审计员只读，系统管理员无删改权 |
| PG16（`5432`） | PG `16.4` + `v4.3` | 容器只读二进制 + 卷权限 `0700` | `ssl = on` + `scram-sha-256` + mTLS | TDE/磁盘加密 + 敏感列 `pgcrypto` | 启用 `pgaudit` 全量 DDL/DCL 审计 | 达标；禁止应用账号使用 `SUPERUSER` |
| Redis Sentinel（`6379`/`26379`） | Redis `7.2` + `v4.3` | 禁用高危命令（`FLUSHALL`/`CONFIG`） | TLS 1.3 全链路加密（含哨兵端口） | 禁用 RDB/AOF 明文落盘会话令牌 | Redis 7 ACL 按微服务独立账号鉴权 | 达标；严禁无密码或默认 `default` 账号 |

## 2. 密码应用合规、PKI 证书治理与操作系统基线加固

在等保三级与密评（商用密码应用安全性评估）现场测评中，**密钥硬编码、长期不轮换的“万年证书”、不安全加密算法（TLS 1.0/1.1、SHA-1、ECB 模式）以及容器特权逃逸**是占比超过 70% 的高危不符合项。本节系统规定星穹平台的密钥生命周期、硬件加密集成以及 Linux/Kubernetes 基线加固标准。

### 2.1 全链路密钥生命周期、mTLS PKI 体系与国密/TPM 2.0 集成

星穹平台采用**三级分层信任链 + 信封加密（Envelope Encryption）**架构，严禁在任何代码仓库、ConfigMap、环境变量或未加密磁盘文件中存放明文长期密钥。所有根密钥（KEK）均托管于硬件密码机（HSM）或云 KMS（FIPS 140-3 Level 3 / 国密二级认证），应用与网关仅在内存中持有短期派生的数据加密密钥（DEK）与短期 X.509 身份证书。

#### 2.1.1 三级 PKI 架构、自动化轮换与吊销（OCSP/CRL）

平台内置独立私有 CA 基础设施（对接 HashiCorp Vault PKI 或国密 CFCA/自建密码机），构建三层严格隔离的证书体系：

1. **离线根 CA（Root CA，有效期 15 年）**：采用 ECDSA P-384（国密场景使用 SM2 256-bit），私钥永久存储于物理断网金库内的 HSM 中，仅在签发中级 CA（每 3–5 年）或发布应急根吊销列表时经三名密钥保管员（M-of-N 门限，3/5 拼合）激活。
2. **在线中级 CA（Intermediate CA，有效期 3 年）**：拆分为三大独立信任域——**云端服务域（`nebula-mesh-ca`）**、**边缘设备域（`nebula-edge-ca`）**与**运维人员域（`nebula-ops-ca`）**。三域完全隔离，即使某台现场 `NG-410` 网关物理失窃被拆机提取凭证，攻击者也绝无法伪造云端内部服务证书或运维人员证书。
3. **短期终端实体证书（Leaf Cert）自动化无感轮换**：
   - 云端微服务（`nebula-apigw`、`nebula-ctrl`、`nebula-ingest`、`nebula-search`、`nebula-alert`、`nebula-iam`、`nebula-ota`）间 mTLS 证书由 `cert-manager` 签发，有效期强制设为 **72 小时**，在剩余 24 小时自动续签并通过文件系统热加载生效，全程不重启进程。
   - 边缘网关（`NG-410` 至 `NG-520`）设备证书有效期设定为 **90 天**（`v3.8` 以前老版本为 365 天，需升级消除风险）。当剩余有效期 `< 20 天` 时，网关自动在既有 mTLS（`8883`/`9443`）加密通道内向 `nebula-iam` 发起 EST（RFC 7030）证书续签请求（CSR 私钥始终在网关本地生成，永不离机）；对于配备 TPM 2.0 的 `NG-520`，私钥直接由 TPM 芯片内部生成并绑定至 PCR 0/2/7 启动度量值，从物理层面杜绝私钥克隆。
   - 当现场发现网关被盗或发生入侵告警时，安全保密管理员在 `nebula-iam` 一键吊销对应 `device_sn` 证书，吊销事件通过 Redis Sentinel（`6379`）在 **3 秒内**同步至全集群 `nebula-ingest` 内存黑名单，立即强踢现有 MQTT/gRPC 长连接并拒绝后续 OCSP 校验。

#### 2.1.2 敏感数据信封加密与 `v3.1`–`v4.3` 加密协议演进

所有存入 PostgreSQL 16（`5432`）的第三方集成密钥、Webhook 签名密钥、网关 WireGuard（`51820`）预共享密钥及租户敏感配置，均由 `nebula-ctrl` 在写入数据库前完成应用层信封加密：每次加密调用 KMS 生成随机 256-bit DEK，采用 `AES-256-GCM`（国密合规模式为 `SM4-GCM`）加认证标签（AAD 绑定 `tenant_id + record_id` 防密文跨租户替换攻击），仅将密文、IV 与经 KEK 加密后的 DEK 密文落盘。每 90 天通过 `nebula-iam-cli kms rotate` 执行零停机主密钥版本轮转，支持双版本平滑解密与后台批量重加密（Re-wrap）。

在通信加密基线方面，自 NebulaCloud `v4.0` 起全面**禁用 SSLv3、TLS 1.0、TLS 1.1 以及所有 CBC 模式、RSA 密钥交换、RC4、3DES、MD5/SHA-1 弱算法**，强制开启完美前向保密（PFS）：
- **国际标准模式（默认）**：仅允许 `TLS 1.3`（`TLS_AES_256_GCM_SHA384`、`TLS_CHACHA20_POLY1305_SHA256`），针对尚未下线的旧版 `v3.4`/`v3.6` 设备仅在隔离兼容池有限度放行 `TLS 1.2`（严格限定 `TLS_ECDHE_ECDSA_WITH_AES_256_GCM_SHA384`）。
- **国密双证书合规模式（`v4.1`–`v4.3`）**：面向电力、能源与政务关键信息基础设施客户，启用基于 GM/T 0024 的 TLCP 双证书（签名证书 + 加密证书，算法套件 `ECC_SM4_GCM_SM3`），由 `NG-420 Pro`、`NG-510`、`NG-520` 原生支持，完整通过密评三级通信机密性与完整性测评。

#### 2.1.3 Linux 宿主机与 Kubernetes 安全基线自动化加固脚本

以下脚本面向云端宿主机（Ubuntu 22.04/24.04 LTS 或 Rocky Linux 9）与 x86_64 汇聚网关（`NG-510`/`NG-520`），一次性落盘等保三级要求的账户口令策略、SSH 加固、内核防攻击参数及 `auditd` 审计规则：

```bash
#!/usr/bin/env bash
# ==============================================================================
# 星穹平台 (NebulaCloud v4.3) Linux 宿主机等保三级安全基线一键加固脚本
# 依据: GB/T 22239-2019 第三级 + CIS Benchmark Level 2 (Server)
# 警告: 执行前请确认已配置跳板机 SSH 公钥，脚本将彻底禁用密码与 Root 远程登录！
# ==============================================================================
set -euo pipefail

# 1. 强化口令复杂度、历史复用限制与登录失败锁定策略 (PAM / login.defs)
echo "[HARDEN 1/5] 配置账户口令有效期 (90天) 与最小长度 (12位三类字符)..."
sed -i 's/^PASS_MAX_DAYS.*/PASS_MAX_DAYS   90/' /etc/login.defs
sed -i 's/^PASS_MIN_DAYS.*/PASS_MIN_DAYS   1/' /etc/login.defs
sed -i 's/^PASS_MIN_LEN.*/PASS_MIN_LEN    12/' /etc/login.defs
sed -i 's/^PASS_WARN_AGE.*/PASS_WARN_AGE   14/' /etc/login.defs

cat <<'EOF' > /etc/security/pwquality.conf
# 等保三级强口令基线：至少 12 位，包含大小写字母、数字、特殊字符中至少 3 类
minlen = 12
minclass = 3
maxrepeat = 3
dcredit = -1
ucredit = -1
lcredit = -1
ocredit = -1
enforce_for_root
EOF

# 2. SSH 服务强加固：禁用 Root 登录、禁用密码认证、限定现代强加密套件与空闲超时
echo "[HARDEN 2/5] 加固 OpenSSH 配置并设置 10 分钟无操作强制断开..."
cat <<'EOF' > /etc/ssh/sshd_config.d/99-nebula-mlps3.conf
# 严禁 Root 直接远程登录及空口令登录
PermitRootLogin no
PermitEmptyPasswords no
PasswordAuthentication no
PubkeyAuthentication yes
AuthenticationMethods publickey
MaxAuthTries 3
LoginGraceTime 30
# 空闲会话超时：300秒探测 × 2次 = 10分钟自动踢出，满足等保三级超时退出要求
ClientAliveInterval 300
ClientAliveCountMax 2
AllowTcpForwarding no
X11Forwarding no
Ciphers chacha20-poly1305@openssh.com,aes256-gcm@openssh.com
MACs hmac-sha2-512-etm@openssh.com,hmac-sha2-256-etm@openssh.com
KexAlgorithms curve25519-sha256,ecdh-sha2-nistp384
EOF
sshd -t && systemctl reload sshd

# 3. 内核网络安全加固：防 SYN 洪水、禁源路由、防 ICMP 重定向与 ASLR 全开启
echo "[HARDEN 3/5] 写入内核安全加固参数 (/etc/sysctl.d/98-nebula-sec.conf)..."
cat <<'EOF' > /etc/sysctl.d/98-nebula-sec.conf
# 防御 IP 欺骗、源路由与 ICMP 重定向攻击
net.ipv4.conf.all.rp_filter = 1
net.ipv4.conf.default.rp_filter = 1
net.ipv4.conf.all.accept_source_route = 0
net.ipv4.conf.all.accept_redirects = 0
net.ipv4.conf.all.send_redirects = 0
net.ipv4.icmp_echo_ignore_broadcasts = 1
net.ipv4.tcp_syncookies = 1
# 强制开启全内存地址空间随机化 (ASLR) 并限制非特权用户读取内核符号
kernel.randomize_va_space = 2
kernel.kptr_restrict = 2
kernel.dmesg_restrict = 1
fs.protected_hardlinks = 1
fs.protected_symlinks = 1
EOF
sysctl -p /etc/sysctl.d/98-nebula-sec.conf

# 4. 等保三级强制开启 auditd 关键系统调用与敏感文件变更审计（防删除篡改）
echo "[HARDEN 4/5] 部署 auditd 细粒度审计规则并锁定不可变标志 (-e 2)..."
cat <<'EOF' > /etc/audit/rules.d/99-nebula-mlps3.rules
# 监控账户、权限与 sudoers 变更
-w /etc/passwd -p wa -k identity_change
-w /etc/shadow -p wa -k identity_change
-w /etc/sudoers -p wa -k privilege_escalation
-w /etc/nebula/pki/ -p wa -k pki_key_tamper
# 监控内核模块加载与时间篡改（防止绕过审计时间戳）
-a always,exit -F arch=b64 -S adjtimex,settimeofday -k time_change
-a always,exit -F arch=b64 -S init_module,delete_module -k kernel_module
# 监控审计日志目录本身防篡改
-w /var/log/audit/ -p wa -k audit_log_tamper
-e 2
EOF
augenrules --load

# 5. 设置终端全局空闲超时 TMOUT=600 与核心私钥目录严格权限 (0600/0700)
echo "[HARDEN 5/5] 配置 Shell 会话超时并收敛证书私钥文件权限..."
echo "readonly TMOUT=600; export TMOUT" > /etc/profile.d/nebula-tmout.sh
chmod 0644 /etc/profile.d/nebula-tmout.sh
if [[ -d /etc/nebula/pki ]]; then
  chmod 0700 /etc/nebula/pki
  find /etc/nebula/pki -name "*.key" -exec chmod 0600 {} +
fi
echo "[SUCCESS] Linux 宿主机等保三级基线加固完成！"
```

#### 2.1.4 Kubernetes Pod Security Standards 与零信任 NetworkPolicy 清单

在云端 Kubernetes 集群中，所有业务命名空间强制绑定 **`Pod Security Admission: restricted`** 准入标签，禁止容器以 `root` 运行、禁止挂载宿主机 `/` 或 `/var/run/docker.sock`、强制 `allowPrivilegeEscalation: false`、`readOnlyRootFilesystem: true` 并剥离全部 Linux Capabilities（`drop: ["ALL"]`）。同时通过 Cilium / Calico 下发默认全拒绝的 L3/L4/L7 `NetworkPolicy`，精确限制只有 `nebula-ctrl` 与 `nebula-iam` 可访问 PG16（`5432`），只有 `nebula-search` 与 `nebula-ingest` 可访问 ES 8.15（`9200`）：

```yaml
# ==============================================================================
# 星穹云控平台 (NebulaCloud v4.3) 零信任微隔离 NetworkPolicy 清单
# 策略原则: 默认拒绝一切东西向未授权连接，仅放行明确声明的服务与标准端口
# ==============================================================================
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: default-deny-all-ingress-egress
  namespace: nebula-prod
spec:
  podSelector: {}
  policyTypes: ["Ingress", "Egress"]
---
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: allow-ctrl-iam-to-pg16-5432
  namespace: nebula-prod
spec:
  # 1. 仅作用于 PostgreSQL 16 (5432) 数据库集群 Pod
  podSelector:
    matchLabels:
      app: pg16-cluster
  policyTypes: ["Ingress"]
  ingress:
    # 2. 严格限定仅允许 nebula-ctrl 与 nebula-iam 访问 5432 端口
    - from:
        - podSelector:
            matchExpressions:
              - key: app
                operator: In
                values: ["nebula-ctrl", "nebula-iam"]
      ports:
        - protocol: TCP
          port: 5432
    # 3. 仅允许可观测性命名空间的 Prometheus 采集器抓取 9108 指标端口
    - from:
        - namespaceSelector:
            matchLabels:
              kubernetes.io/metadata.name: nebula-obs
          podSelector:
            matchLabels:
              app: prometheus-scraper
      ports:
        - protocol: TCP
          port: 9108
```

## 3. 等保 2.0 三级逐项合规检查清单与现场测评指引

为帮助客户与交付团队在 1 个工作日内完成等保三级自评与测评机构迎检准备，本节将 GB/T 22239-2019 第三级核心技术要求（安全通信网络、安全区域边界、安全计算环境、安全管理中心）完整映射至星穹平台的具体技术实现、自动化核查命令与客观留证材料。

### 3.1 等保三级核心控制项逐条核查矩阵与整改基线

等保测评实行“高危一票否决制”与量化打分制（总分需 `≥ 80` 分且无严重高危未整改项）。测评现场最常出现失分的区域集中在：**边缘网络非法外联（如 `NG-420` 4G 模组双宿主私接公网）、三权分立未真隔离（系统管理员能删审计日志）、日志留存不足 180 天、以及数据库与缓存明文传输**。

#### 3.1.1 等保 2.0 三级核心检查清单（14 项关键控制点）

| 序号 | 等保三级安全域 | 控制点名称 | 核心测评要求（GB/T 22239-2019） | 星穹平台技术落地点 | 自动化核查方法 / CLI 证据 | 风险等级与整改红线 |
| --- | --- | --- | --- | --- | --- | --- |
| `MLPS-01` | 安全通信网络 | 通信传输机密性与完整性 | 采用密码技术保证通信过程中数据保密性与完整性 | 全链路 mTLS 1.3 / 国密 TLCP（`443`/`8443`/`8883`/`9443`）+ WG `51820` | `nmap --script ssl-enum-ciphers` 确认无 TLS≤1.1 | 高危；零容忍明文 `8080` 暴露 |
| `MLPS-02` | 安全通信网络 | 网络架构冗余与带宽保障 | 关键线路与汇聚设备冗余部署，满足业务高峰需求 | 两地三中心 + `NG-510`/`520` 双电源与 VRRP `112` / BGP `179` 冗余 | 检查 VRRP 主备状态与跨区压测报告 | 中高危；核心汇聚严禁单点部署 |
| `MLPS-03` | 安全区域边界 | 边界访问控制与默认拒绝 | 区域边界按最小权限配置白名单并阻断未授权端口 | 云端 K8s `NetworkPolicy` + 边界防火墙；网关关闭未用物理口 | 导出 Cilium/防火墙规则验证无 `0.0.0.0/0 ANY` | 高危；严禁 `5432`/`9200`/`6379` 暴露 |
| `MLPS-04` | 安全区域边界 | 非法外联与双宿主阻断 | 监测并阻断内部工业终端未经授权私自连接外部互联网 | `NG-420`/`NG-420 Pro` 启用 4G/5G 定向 APN 专网 + 路由表锁定 | `nebula-secctl audit-egress` 核查零非法默认路由 | 高危；现场调试后严禁遗留热点 |
| `MLPS-05` | 安全区域边界 | 入侵防范与恶意代码过滤 | 边界具备 IPS/WAF 能力，抵御常见注入、越权与 DDoS | `nebula-apigw` 内置 WAF 引擎 + 每租户/每设备动态令牌桶限流 | 查看 `nebula-apigw` WAF 拦截日志与规则库更新记录 | 中高危；规则库停更超 30 天扣分 |
| `MLPS-06` | 安全计算环境 | 身份鉴别与双因素（MFA） | 采用两种及以上组合鉴别技术，具备登录失败锁定与超时退出 | `nebula-iam` 强制 TOTP/UKey MFA + 5 次失败锁 15m + 15m 会话超时 | 查询 `nebula-iam` 全局安全策略 JSON 与登录失败记录 | **一票高危**；严禁管理员单口令登录 |
| `MLPS-07` | 安全计算环境 | 访问控制与三权分立 | 严格划分系统管理、安全保密与安全审计三类互斥角色 | `nebula-iam` 内置 `sys_admin` / `sec_admin` / `audit_admin` 互斥约束 | 验证 `sys_admin` 无法修改审计策略或删除审计日志 | **一票高危**；严禁一人兼任双角 |
| `MLPS-08` | 安全计算环境 | 安全审计覆盖与留存 180 天 | 覆盖所有用户与关键行为，审计记录不可篡改且留存 `≥ 180 天` | `auditd` + `pgaudit` + `nebula-search`（ES `9200`）WORM 索引 | 检查 ES ILM 策略 `min_age >= 180d` 与只读锁属性 | **一票高危**；日志不满 6 个月直接扣分 |
| `MLPS-09` | 安全计算环境 | 可信验证与软件完整性 | 基于可信根验证引导程序、系统内核与关键固件完整性 | `NG-520` TPM 2.0 + Secure Boot；`nebula-ota` 双签名固件包校验 | 导出 `tpm2_pcrread` 度量值与 `nebula-ota` 验签审计 | 中高危；禁止关闭固件签名强校验 |
| `MLPS-10` | 安全计算环境 | 数据机密性与备份恢复 | 重要鉴别与业务数据加密存储，具备异地容灾备份与演练记录 | PG16 信封加密 + `NG-420 Pro`/`520` NVMe LUKS2 + 两地三中心 DR | 查验数据库密文字段采样与季度 DR 演练复盘签字报告 | 高危；禁止数据库明文存口令/密钥 |
| `MLPS-11` | 安全计算环境 | 漏洞管理与遗留版本清理 | 及时修复高危 CVE，停服软件不得在未隔离生产网运行 | 镜像 CI 扫描门禁 + 季度安全补丁；清理 `v3.1`（EOL 2025-12-31） | 运行 `nebula-secctl scan-eol` 确认无裸奔 `v3.1` 节点 | 高危；高危 CVE 超 15 天未修扣分 |
| `MLPS-12` | 安全计算环境 | 剩余信息保护 | 鉴别信息所在内存/磁盘释放或设备报废前彻底擦除 | `nebula-iam` 内存令牌零化；网关退网执行 `nebula-gw-cli wipe` | 核验退网擦除工单与容器禁止 CoreDump 配置 | 中危；报废 `NG-420 Pro` 须消磁/擦除 NVMe |
| `MLPS-13` | 安全管理中心 | 集中管控与时钟同步 | 统一安全策略下发、统一告警处置与全网统一授时源 | `nebula-ctrl`（`8443`）+ `nebula-alert`（`9108`）+ 北斗/GPS NTP | 核查全网节点与边缘网关时钟偏移 `< 50 ms` | 中危；时钟漂移导致审计链条无效 |
| `MLPS-14` | 密码应用合规 | 密钥全生命周期管理 | 密钥生成、分发、存储、轮换、销毁全过程合规且硬件保护 | KMS/HSM 托管根密钥 + 72h 微服务证书 / 90d 网关证书自动轮换 | 抽检 Vault/cert-manager 轮换历史与 KMS 审计日志 | 高危；杜绝有效期超 1 年的静态长证书 |

#### 3.1.2 自动化等保自检与数据库合规校验脚本

在正式测评前 14 天，安全团队应执行以下 SQL 与 Shell 联合核查脚本，一键扫描全集群账号越权、弱配置、审计留存天数及已过保的 `v3.1` 遗留设备，并自动生成合规差异报告：

```sql
-- ==============================================================================
-- 星穹云控平台 (NebulaCloud v4.3) 等保三级数据库与权限合规核查 SQL 脚本
-- 执行目标: PostgreSQL 16 (5432) 只读审计副本，由安全审计员 (audit_admin) 运行
-- ==============================================================================

-- 1. 核查三权分立互斥性：检索是否违规存在同时拥有多类特权角色的账号（应返回 0 行）
SELECT u.username, array_agg(r.role_code ORDER BY r.role_code) AS assigned_roles
FROM nebula_iam_users u
JOIN nebula_iam_user_roles ur ON u.id = ur.user_id
JOIN nebula_iam_roles r ON ur.role_id = r.id
WHERE r.role_code IN ('sys_admin', 'sec_admin', 'audit_admin')
GROUP BY u.username
HAVING COUNT(DISTINCT r.role_code) > 1;

-- 2. 核查特权管理员 MFA 启用状态与口令超期（> 90 天未改密或未启 MFA 均属高危项）
SELECT username, mfa_enabled, password_updated_at,
       EXTRACT(DAY FROM (NOW() - password_updated_at)) AS pwd_age_days
FROM nebula_iam_users
WHERE is_privileged = TRUE
  AND status = 'ACTIVE'
  AND (mfa_enabled = FALSE OR password_updated_at < NOW() - INTERVAL '90 days');

-- 3. 核查是否存在超 90 天未轮换证书或仍运行已 EOL (2025-12-31) v3.1 固件的在线网关
SELECT hw_model, firmware_version, COUNT(*) AS risk_device_count,
       MIN(cert_not_after) AS earliest_cert_expiry
FROM nebula_device_inventory
WHERE status = 'ONLINE'
  AND (firmware_version LIKE 'v3.1%' OR cert_not_after > NOW() + INTERVAL '95 days'
       OR cert_not_after < NOW() + INTERVAL '7 days')
GROUP BY hw_model, firmware_version
ORDER BY risk_device_count DESC;

-- 4. 验证 PG16 数据库自身 TLS 加密连接强制策略与 pgaudit 审计扩展加载状态
SELECT name, setting FROM pg_settings
WHERE name IN ('ssl', 'ssl_min_protocol_version', 'password_encryption', 'shared_preload_libraries');
```

#### 3.1.3 边缘工业网关物理与固件防篡改现场巡检规范

相比托管于高等级机房的云端服务器，部署在车间配电柜、轨道沿线或野外变电站的星穹网关面临严峻的物理接触攻击风险。现场交付与季度安全巡检必须落实五项刚性检查：

1. **物理端口封堵与串口锁闭**：核对现场每台 `NG-410`、`NG-420`、`NG-420 Pro`、`NG-510`、`NG-520` 上所有未接入业务线缆的 RJ45、SFP+/SFP28 光口、USB 接口及 Console 调试串口均已在系统侧 `admin-down` 禁用，并加装物理端口锁塞；`NG-520` 机箱开盖微动开关告警接入 `nebula-alert`，非法开箱 3 秒内上报一级物理入侵事件并可按策略自动清除内存缓存会话。
2. **固件防降级回滚（Anti-Rollback）**：自 `v4.0` 起，`NG-420 Pro`、`NG-510` 与 `NG-520` 在引导区写入单调递增的 `security_version` 熔丝计数器，严防攻击者通过本地串口或劫持升级包将设备强行降级回存在已知漏洞的 `v3.1`/`v3.4` 旧版本固件。
3. **工业协议深度白名单过滤**：针对挂接在 `NG-410`/`NG-420` RS485 与 CAN 总线上的底层 PLC，开启固件内置的工业协议功能码白名单——常态仅允许只读采集功能码（如 Modbus FC03/FC04），涉及远程写线圈/寄存器（FC05/FC06/FC16）必须匹配 `nebula-ctrl` 下发的带时间戳与操作员签名的双因素工单令牌，防止边缘失陷后恶意改写产线工艺设定值。
4. **`NG-410` 特殊安全维护策略**：由于 `NG-410` 功能迭代冻结于 `v4.2`，运维团队须在 `nebula-ota` 中为其订阅专属 `v4.3-secpatch` 安全补丁通道，确保 OpenSSL、Linux 内核网络栈与 WireGuard 驱动的高危 CVE 能够按月无损热补丁修复，同时避免将其部署在要求硬件 TPM 2.0 密评三级的涉密核心工段。

#### 3.1.4 第三方测评机构现场迎检证据包与抽测清单

在等保三级与密评正式进场测评前 7 个工作日，安全保密管理员与安全审计员需联合打包《星穹平台合规迎检证据卷宗》，确保测评师在现场核验时可即刻调取以下六类客观证据，避免临时抓包或口头解释导致判定降级：
1. **网络与加密抓包证明**：现场使用 Wireshark 截取 `nebula-apigw`（`443`）、`nebula-ingest`（`8883`/`9443`）与 `NG-520` 之间的交互报文，验证握手版本为 TLS 1.3 或国密 TLCP 且载荷完全密文不可读。
2. **三权分立实操演示**：依次登录 `sys_admin`、`sec_admin`、`audit_admin` 三个独立硬件 UKey 账号，现场演示系统管理员创建租户但无法访问审计删除接口、安全审计员可导出 `nebula-search`（`9200`）WORM 日志但无法修改业务配置。
3. **审计留存与防篡改证明**：调取 ES 8.15 `nebula-audit-*` 最早分片时间（跨度 `≥ 180 天`），并尝试用高权限 Token 调用 `DELETE` 接口验证返回 `403 Forbidden (Index Read-Only WORM Lock)`。
4. **漏洞扫描与基线达标报告**：出具近 30 天内的第三方绿盟/启明漏扫报告（高危漏洞清零）、容器镜像 Cosign 验签记录以及无 `v3.1` EOL 设备在线的资产核查表。

## 4. 安全事件应急响应（CSIRT）与漏洞闭环治理

即使基线加固完备，仍需针对 0-day 漏洞曝光、边缘网关异常外联或内部凭证疑似泄露制定分钟级响应预案。星穹平台建立了**“监测告警 → 一键隔离取证 → 密钥轮转根除 → 复盘回灌基线”**的四阶安全应急闭环。

### 4.1 四级安全事件响应 SLA 与隔离处置流程

#### 4.1.1 事件定级与分钟级止血动作

- **P0 级（紧急：核心密钥泄露 / 疑似供应链投毒 / 大规模网关失控）**：5 分钟内拉响战情室，15 分钟内由 `sec_admin` 在 `nebula-iam` 执行受影响 CA 域或租户令牌全局吊销并触发 KMS 主密钥紧急轮转；通过 `nebula-apigw` 切换至只读保护模式；保留受感染 Pod/节点内存镜像与 `auditd` 日志供司法取证，严禁直接销毁现场。
- **P1 级（高危：单厂区 `NG-510`/`NG-520` 异常扫描或高危 0-day 公开）**：15 分钟内通过 `nebula-ctrl`（`8443`）下发边缘侧隔离防火墙规则，切断横向扫描流量并吊销单机证书；针对公开高危 CVE（CVSS ≥ 8.0），安全团队须在 24 小时内发布 WAF 虚拟补丁规则，72 小时内通过 `nebula-ota` 完成全网灰度安全补丁推送。
- **P2/P3 级（中低危：密码策略漂移 / 端口误暴露 / 非核心组件中危漏洞）**：由每日定时巡检任务自动创建合规整改工单，中危 7 天内、低危 30 天内闭环修复，并与季度绩效考核挂钩。

### 4.2 供应链安全门禁与 CVE 漏洞全生命周期治理

星穹研发与运维流水线针对云端容器镜像（`nebula-apigw` 至 `nebula-operator`）及边缘固件镜像（`NG-410` 至 `NG-520`）执行统一的软件供应链安全门禁：每次构建自动生成 CycloneDX 格式 SBOM 物料清单并使用 Trivy 与 Grype 双引擎扫描 OS 基础层及 Go/Java/C 依赖库；发现 CVSS ≥ 7.0 且已有修复版本的漏洞直接阻断发版，未签名的镜像或固件包被 Kubernetes Kyverno 准入控制器与边缘 `nebula-ota` 验签器双重拒收。

### 4.3 持续合规巡检与迎检审计证据归档规范

合规不是“测评前突击一周、过关后全部还原”的形式主义。星穹平台已将本清单中的 14 项核心控制点编码为自动化策略即代码（Policy-as-Code，基于 OPA Gatekeeper 与 `nebula-secctl`），每日凌晨 `03:00` 对全网所有 Kubernetes 集群、PG16/ES 8.15/Redis 中间件以及在线边缘网关执行一次无感合规巡检。任何违反安全基线的临时变更（如排障期间临时调宽防火墙端口或放开调试接口）若超过 4 小时未自动回收，将立即向安全保密管理员与值班经理升级告警。所有巡检报告、渗透测试复测单、三权分立审批记录及季度容灾演练日志均自动归档至只读 WORM 合规证据库，确保面对监管部门年度等保三级复测与密评抽查时做到**“随时可查、数据真实、链路完整、零高危项”**。
