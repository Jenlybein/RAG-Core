# 无 Operator 时代 Helm 手动扩缩容与滚动重启记录

> **文档编号**：`DIST-K8S-HELM-V3` ｜ **适用范围**：NebulaCloud v3.x 尚未引入自研 Kubernetes Operator 与声明式 CRD 控制器之前的静态 Helm Chart 手动运维参考记录 ｜ **演进声明**：NebulaCloud v4.0 及以上云原生集群已全面由 `nebula-operator` 接管有状态集群编排、KEDA/HPA 防震荡伸缩与状态机自动自愈，本记录仅作历史 Helm 手工维护备查。

## 一、无 Operator 时代静态 Helm Chart 编排特征

### 1.1 仅依赖原生 Deployment / StatefulSet 模板

在星穹云控早期 v3.2 至 v3.4 容器化迁移阶段，平台尚未开发专用的 `NebulaCluster` 自定义资源定义（CRD）与 Reconcile 调谐控制器，所有云控微服务均打包为一组静态的 `Helm v3` Chart 模板，通过维护一份超过 600 行的 `values-prod.yaml` 配置文件手动渲染原生 Kubernetes `Deployment`、`StatefulSet` 与 `ConfigMap`。由于缺少领域感知的 Operator 控制器，集群无法自动感知边缘网关连接倾斜、数据库主从拓扑角色变化或索引分片未均衡状态，所有扩缩容、配置热重载与故障节点摘除均须由值班工程师手工敲击 `helm` 与 `kubectl` 命令完成。

### 1.2 手动修改副本数引发的配置漂移风险

在纯 Helm 静态管理模式下，若值班人员在夜间应急处置时直接执行 `kubectl scale deployment/nebula-ingest --replicas=6` 临时扩容，但事后忘记同步回写 Git 仓库中的 `values-prod.yaml`，下一次常规发布执行 `helm upgrade` 时就会悄无声息地将副本数瞬间重置回旧值 `2`，从而诱发二次线上过载雪崩。因此，无 Operator 时代严禁混用临时命令行扩容与静态 Helm 升级。

## 二、手工扩缩容、滚动重启与故障处置操作记录表

下表记录了 v3.x 静态 Helm 时代最常用的手工运维命令序列及其人工检查门禁：

| 运维场景 | 静态 Helm / kubectl 手工命令方式 | 人工观察等待间隔 | 典型手工运维风险 | v4.x Operator 替代能力 |
| --- | --- | --- | --- | --- |
| 无状态服务扩容 | 修改 `values.yaml` 后执行 `helm upgrade --reuse-values` | 每增 2 副本观察 5 分钟 | 缺乏突发流量毫秒级响应能力 | HPA + KEDA 基于队列深度自动伸缩 |
| ConfigMap 配置生效 | 手动执行 `kubectl rollout restart deploy/<name>` | 逐服务串行重启等待就绪 | 忘记重启导致新旧配置长期不一致 | Operator 监听配置哈希自动滚动调谐 |
| 有状态 Pod 卡死恢复 | 人工核对 PVC 挂载后手动 `kubectl delete pod` | 等待 3 分钟核查锁释放 | 误删主库 Pod 可能触发脑裂或数据丢失 | 状态机先仲裁摘流再安全重建 |
| Helm 发布失败回退 | 手动执行 `helm rollback nebula-v3 <revision>` | 回退后逐项 curl 探活 | 回退不自动逆转已执行的库表迁移脚本 | 声明式版本门禁与自动熔断回退 |
| 节点维护排空驱逐 | 手动 `kubectl cordon` + `drain --ignore-daemonsets` | 逐台宿主机缓慢迁移 | 缺少拓扑感知可能同时驱逐同组双副本 | PDB + 拓扑反亲和与维护窗口编排 |

### 2.1 手工串行滚动重启作业备忘

当年更新共享安全证书或公共限流参数后，由于原生 Kubernetes 挂载的 `ConfigMap` 变更不会自动触发旧版进程重载，值班工程师必须严格按照「先 `nebula-apigw`、再 `nebula-ctrl`、最后 `nebula-ingest`」的顺序逐个手工执行 `kubectl rollout restart`，并在每次命令后紧盯 `kubectl rollout status` 直至全部新 Pod 进入 `Ready 1/1` 状态且错误日志归零，方可继续下一个组件。整个手工串行滚动周期通常耗费 25 至 40 分钟，且全程高度依赖工程师经验。

## 三、从静态 Helm Chart 迁入 NebulaCloud Operator 的注意事项

### 3.1 接管前的资源标签清理与单向切换

仍在使用静态 Helm v3 维护旧集群的私有化运维团队，在升级至 NebulaCloud v4.x 并部署 `nebula-operator` 时，切忌让旧版 Helm Release 与新版 Operator 同时管理同一组核心工作负载，否则两者会围绕副本数与环境变量陷入无休止的「拉锯覆盖冲突」。标准迁移流程为：先通过 `helm get values` 完整导出历史参数并转换为标准 `NebulaCluster` CRD 清单，在预发环境演练验证声明式调谐无误后，于正式维护窗口卸载旧 Helm Release 托管元数据（保留底层 PVC 数据卷），再由 Operator 正式接管全部生命周期管理与自动自愈状态机。

### 3.2 历史静态 Chart 维护排错备忘录

在尚未完成 Operator 切换的存量旧集群上开展日常维护时，值班工程师应严格遵守三条手工操作纪律，防止常见配置事故：第一，每次执行 `helm upgrade` 前必须先运行 `helm diff upgrade` 比对将要改动的模板差异，严禁在未预览变更范围的情况下盲目覆盖线上配置，防止误删持久卷声明或意外修改服务暴露端口；第二，定期通过 `helm history` 清理超过 10 个版本的陈旧发布 Secret 记录，避免集群配置库中堆积过多冗余元数据导致控制器列表查询超时；第三，当单个有状态节点因宿主机硬件故障长时间卡在终止状态时，必须先确认该宿主机已经彻底断电下线或完成存储卷卸载，再谨慎执行强制摘除命令，绝不可在底层存储锁仍处于活跃写入状态时仓促强删 Pod，以免引发跨节点双写损坏数据卷。

每次手工变更完成后，操作人员还须在内部变更日志中补录本次实际生效的静态参数文件提交编号、各核心服务的最新副本数量及人工校验通过时间，以便下一班值班人员接手时能够快速对照排查是否存在漂移差异。随着老旧容器集群陆续到达年度维保更换节点，建议优先排期整体升级至声明式 Operator 编排体系，从根源上淘汰高风险的手工静态脚本维护模式。
