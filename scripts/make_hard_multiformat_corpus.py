"""确定性生成 hard-distractor-v1 原生多格式语料子集（4 PDF + 4 DOCX + 4 HTML）。

说明：
- 4 份 `.pdf` 使用 reportlab 嵌入系统 TrueType 中文字体（自带 ToUnicode 映射），
  确保 `PdfParser(ocr_mode="off")` 零 OCR 原生抽取多页标题层级与 Markdown 表格；
- 4 份 `.docx` 仅用 Python 标准库 `zipfile` 构造完整合法 OOXML（含 `[Content_Types].xml`、
  `_rels/.rels`、`word/_rels/document.xml.rels`、`word/styles.xml`、`word/document.xml`），
  支持 `Heading1`~`Heading3`、段落、列表与 `<w:tbl>` 表格，可被 `DocxParser`（mammoth）无损还原；
- 4 份 `.html` 为语义化 UTF-8 HTML5，包含 `<h1>`~`<h3>`、嵌套列表、`<table>`（含 `<thead>`/`<tbody>`）
  与 `<pre><code>` 代码块，可被 `HtmlParser`（BeautifulSoup + markdownify）稳定归一化。

不新增任何生产依赖，全部 12 份资产可通过下述命令确定性复现：

    uv run --with reportlab python scripts/make_hard_multiformat_corpus.py
"""

from __future__ import annotations

import argparse
import pathlib
import zipfile
from collections.abc import Sequence
from dataclasses import dataclass
from xml.sax.saxutils import escape as xml_escape

DEFAULT_OUT_DIR = pathlib.Path(__file__).resolve().parent.parent / "eval" / "corpus_hard"

# 候选 TrueType 中文字体：(路径, ttc 子字体序号)。禁止退回无 ToUnicode 的 STSong-Light。
FONT_CANDIDATES: tuple[tuple[str, int | None], ...] = (
    ("C:/Windows/Fonts/simhei.ttf", None),
    ("C:/Windows/Fonts/Deng.ttf", None),
    ("/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc", 0),
    ("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc", 0),
    ("/System/Library/Fonts/PingFang.ttc", 0),
)

_FIXED_ZIP_TIME: tuple[int, int, int, int, int, int] = (2026, 1, 1, 0, 0, 0)


# ---------------------------------------------------------------------------
# 1. PDF 生成（4 份，原生中文字体层，零 OCR）
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class PdfSectionBlock:
    heading: str
    paragraphs: tuple[str, ...] = ()
    table_rows: tuple[tuple[str, ...], ...] = ()
    col_widths: tuple[int, ...] = ()
    after_table_paragraphs: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class PdfDocSpec:
    filename: str
    title: str
    subtitle: str
    pages: tuple[tuple[PdfSectionBlock, ...], ...]


PDF_SPECS: tuple[PdfDocSpec, ...] = (
    PdfDocSpec(
        filename="mf_pdf_hardware_warranty.pdf",
        title="星穹硬件质保、RMA 返修与备件先行政策",
        subtitle=(
            "本政策适用于星穹科技（NebulaGate）全系工业网关产品（NG-410、NG-420、NG-420 Pro、"
            "NG-510、NG-520）及随箱原装电源附件，现行版本对应云控平台 v4.3 商务交付体系，"
            "自 2026 年 1 月 1 日起对全部在保及续保合同生效。"
        ),
        pages=(
            (
                PdfSectionBlock(
                    heading="质保周期与覆盖范围",
                    paragraphs=(
                        "所有星穹硬件设备均按出厂序列号（SN）及 NebulaCloud 平台首次激活日期两者较晚者"
                        "起算质保期，最长不超过出厂发货日后 90 个自然日。新品签收 30 个自然日内若出现"
                        "非人为硬件故障（DOA，开箱即损），客户凭序列号与现场故障照片可申请 48 小时内"
                        "直发全新同型号整机更换，往返物流与保价费用全部由星穹售后中心承担。",
                        "原装外置电源适配器、DIN 导轨卡扣、19 英寸机架导轨及可插拔光模块享受 12 个月"
                        "随附质保；NG-510 与 NG-520 的热插拔冗余电源模块与内置风扇托盘享受与主机同等"
                        "质保周期。购买 Care+ 延保服务的客户须在标准质保到期前至少 30 个自然日完成续约"
                        "下单，逾期脱保设备需支付每台 450 元复检费并通过远程硬件自检后方可重新纳保。",
                        "下列情形明确不在免费质保范围内：第一，误接非标电压电源，例如向仅支持 24V DC "
                        "输入的 NG-410 或 NG-420 端子接入 48V 工业母线导致主板防反接保险与电源芯片烧毁；"
                        "第二，未安装防雷浪涌保护器或机柜接地电阻超标导致网口 PHY 芯片雷击击穿；"
                        "第三，私自拆封机身防篡改易碎贴、擅自刷写未经星穹公钥签名的第三方固件镜像。",
                    ),
                ),
            ),
            (
                PdfSectionBlock(
                    heading="机型质保与备件先行对照表",
                    paragraphs=(
                        "不同系列工业网关对应差异化的标准质保期限、延保上限与备件先行（Advance "
                        "Replacement）服务资格。客户可在 NebulaCloud 管理台「资产台账 > 维保合约」"
                        "页面核验单台设备的当前履约等级与剩余维保天数。",
                    ),
                    table_rows=(
                        ("型号", "标准质保", "延保上限", "备件先行资格", "RMA周转"),
                        ("NG-410", "24个月", "36个月", "仅标准返修", "10工作日"),
                        ("NG-420", "36个月", "60个月", "银牌及以上", "7工作日"),
                        ("NG-420 Pro", "36个月", "60个月", "金牌48h发货", "5工作日"),
                        ("NG-510", "36个月", "60个月", "标配24h先行", "3工作日"),
                        ("NG-520", "60个月", "84个月", "标配4h同城达", "2工作日"),
                    ),
                    col_widths=(88, 76, 76, 125, 90),
                    after_table_paragraphs=(
                        "申请备件先行服务时，客户须在工单系统提交格式为 RMA-YYYYMMDD-XXXX 的返修单，"
                        "并同步上传 nebula-cli diag export 导出的硬件健康快照。备件签收后 15 个自然日内，"
                        "客户必须将故障旧件装入防静电袋寄回星穹华东或华南备件中心；逾期未寄回且未获"
                        "商务延期批准的，系统将于第 20 个自然日按该型号官方挂牌价的 85% 自动生成补扣账单。",
                    ),
                ),
            ),
            (
                PdfSectionBlock(
                    heading="过保维修收费与数据安全销毁",
                    paragraphs=(
                        "对于已超出质保期或被工程师判定为人为损坏的设备，星穹维修中心执行「检测费 + "
                        "定额部件费」透明报价机制。单台设备开箱检测费为 380 元，若客户确认接受报价"
                        "并实施维修，该检测费全额减免；若客户放弃维修选择原件退回或委托环保报废，则"
                        "检测费不予退还。NG-410 因已于固件 v4.2 进入维护期（v4.3 起仅推送安全补丁），"
                        "其备件与有偿维修服务保证延续至 2027 年 12 月 31 日（EOS 后满 5 年）。",
                    ),
                    table_rows=(
                        ("故障部件类别", "适用机型", "定额维修费", "修复后质保", "数据销毁标准"),
                        ("电源板/DC模块", "NG-410/420", "420元", "90自然日", "不涉及存储"),
                        ("4G/5G通信模组", "NG-420 Pro", "980元", "180自然日", "清空SIM配置"),
                        ("主控主板更换", "NG-510", "3600元", "180自然日", "保留原NVMe盘"),
                        ("双NVMe硬盘组", "NG-510/520", "1850元", "180自然日", "NIST 800-88"),
                        ("TPM安全主板", "NG-520", "6800元", "365自然日", "销毁旧TPM根钥"),
                    ),
                    col_widths=(105, 88, 82, 85, 95),
                    after_table_paragraphs=(
                        "政企与金融客户返修 NG-510 或 NG-520 汇聚网关时，可勾选「硬盘不返厂（Keep Your "
                        "Drive）」增值条款，由客户现场拆除 NVMe 固态盘后再寄回机箱；若整机寄回，星穹"
                        "维修中心将在拆检前执行 NIST SP 800-88 Purge 级覆写擦除，并在 RMA 结单时签发"
                        "带数字签名的《存储介质数据清除证明》，同时严禁将已升至 v4.x 的 NG-520 TPM 主板"
                        "降级回刷至 v3.8 以下旧版引导程序。",
                    ),
                ),
            ),
        ),
    ),
    PdfDocSpec(
        filename="mf_pdf_datacenter_acceptance.pdf",
        title="机房上架与边缘网关交付验收标准",
        subtitle=(
            "本标准用于规范星穹工业网关（NG-410 至 NG-520）在数据中心机房、园区弱电间及工业现场"
            "控制柜中的物理上架、供电接地、光链路验收、持续拷机及 NebulaCloud 资产绑定流程，"
            "是工程交付团队与客户签署最终验收单（UAT）的唯一量化依据。"
        ),
        pages=(
            (
                PdfSectionBlock(
                    heading="机房环境与物理安装要求",
                    paragraphs=(
                        "设备进场前须核验安装环境的温湿度、风道组织与供电冗余条件。机架式汇聚网关 "
                        "NG-510（1U）与 NG-520（2U）必须安装于标准 19 英寸通风机柜内，采用配套滑轨"
                        "双侧承重固定，严禁仅靠前端挂耳悬空受力；设备正前方与后方均须保持不少于 1U "
                        "垂直风道或冷热通道隔离，进风口温度严格控制在 15℃ 至 35℃ 之间，相对湿度保持"
                        "在 30% 至 70% 无凝露区间。",
                        "导轨式边缘网关 NG-410、NG-420 与 NG-420 Pro 须垂直卡扣在标准 DIN-35 工业导轨上，"
                        "禁止水平倒置安装以免内部热管散热失效。NG-420 Pro 满载功耗达 35W，安装于密闭"
                        "金属配电柜时必须保证上下各留 80 毫米、左右各留 50 毫米净空，且柜内须加装温控"
                        "排风扇确保夏季内部环境温度不超过 60℃。",
                        "机房核心机柜保护接地电阻必须实测小于等于 1.0 欧姆，工业现场弱电控制柜接地电阻"
                        "不得高于 4.0 欧姆。NG-510 与 NG-520 双路电源必须分别接入来自独立 UPS 或市电母线"
                        "的 A 路与 B 路 PDU 插座，验收阶段须执行单路断电拔插演练以验证零丢包无缝切换。",
                    ),
                ),
            ),
            (
                PdfSectionBlock(
                    heading="各机型交付验收量化指标表",
                    paragraphs=(
                        "工程交付人员须使用标准以太网测试仪（RFC 2544）与串口调试终端对每一批次交付"
                        "设备执行上电拷机与满载吞吐摸底，任意单项指标低于下表基线即判定为不合格。",
                    ),
                    table_rows=(
                        ("型号", "功耗上限", "散热净空要求", "必测吞吐基线", "连续拷机"),
                        ("NG-410", "12W单路", "四周>=35mm", "850 Mbps", "12小时"),
                        ("NG-420", "18W单路", "四周>=40mm", "1.8 Gbps", "24小时"),
                        ("NG-420 Pro", "35W双DC", "上下80左右50mm", "4.2 Gbps", "24小时"),
                        ("NG-510", "150W双路", "前后1U冷热通道", "11.2 Gbps", "48小时"),
                        ("NG-520", "300W双路", "前后1U冷热通道", "38.0 Gbps", "72小时"),
                    ),
                    col_widths=(82, 78, 110, 95, 75),
                    after_table_paragraphs=(
                        "光口验收方面，所有接入 NG-510 与 NG-520 的 10G SFP+ 多模短距模块（10G-SR）实测"
                        "收光功率须位于 -1.0 dBm 至 -9.0 dBm 区间，单模长距模块（10G-LR）收光功率须位于 "
                        "-3.0 dBm 至 -11.0 dBm 区间；端口连通性测试必须验证至 NebulaCloud 控制面端口 "
                        "8443（HTTPS）、8883（MQTT over TLS）与 9443（gRPC）均可达且时钟 NTP 偏差小于 20 毫秒，"
                        "双机 VRRP 倒换实测中断时长不得超过 3 秒。",
                    ),
                ),
            ),
            (
                PdfSectionBlock(
                    heading="验收缺陷分级与签核归档",
                    paragraphs=(
                        "验收测试期间发现的所有硬件、布线或平台纳管异常均需登记至《交付遗留问题台账》"
                        "并按影响程度划分三级缺陷。满足「零阻断缺陷、严重缺陷不超过 2 项且具备 7 日内"
                        "整改承诺、一般缺陷不超过 5 项」方可签署阶段性初验单；全部严重缺陷闭环复测"
                        "通过后方可触发终验放款。",
                    ),
                    table_rows=(
                        ("缺陷级别", "判定条件示例", "初验放行门禁", "闭环整改时限", "复测责任人"),
                        (
                            "P0阻断",
                            "端口宕机/无法注册",
                            "严禁放行(0项)",
                            "24小时内解决",
                            "项目交付经理",
                        ),
                        (
                            "P1严重",
                            "单路冗余告警异常",
                            "最多2项附方案",
                            "7自然日闭环",
                            "现场高级工程师",
                        ),
                        ("P2一般", "线缆标签格式缺失", "最多5项", "15自然日闭环", "施工督导"),
                        (
                            "资产台账",
                            "SN与TPM证明绑定",
                            "100%录入平台",
                            "上线前完成",
                            "客户运维代表",
                        ),
                    ),
                    col_widths=(72, 120, 96, 86, 86),
                    after_table_paragraphs=(
                        "全部设备完成上线注册后，须在 NebulaCloud 控制面核验每台设备的固件版本（推荐 "
                        "v4.3 GA，NG-410 为 v4.2 最新安全补丁版）、机柜 U 位坐标与上联交换机端口映射；"
                        "针对 NG-520（v3.8 及以上版本），还必须完成 TPM 2.0 硬件远程证明校验。签字盖章"
                        "后的《终验报告》电子扫描件及完整设备台账须在客户与星穹双侧留存至少 5 年。",
                    ),
                ),
            ),
        ),
    ),
    PdfDocSpec(
        filename="mf_pdf_enterprise_sla_contract.pdf",
        title="企业版云控平台 SLA 商务合同附件与赔付阶梯",
        subtitle=(
            "本附件作为《星穹云控平台（NebulaCloud）企业订阅主服务协议》不可分割的组成部分，"
            "明确约定云控核心服务月度可用性计算口径、不同订阅版本的服务抵扣赔付阶梯、"
            "RPO/RTO 容灾承诺以及免责边界。"
        ),
        pages=(
            (
                PdfSectionBlock(
                    heading="服务可用性定义与统计口径",
                    paragraphs=(
                        "星穹云控平台按自然月统计核心托管服务的可用性百分比，计算公式为：月度可用性 = "
                        "（当月总分钟数 - 有效不可用分钟数）/ 当月总分钟数 × 100%。监控探针部署于华北、"
                        "华东与华南三个独立运营商骨干节点，每 60 秒向核心链路（nebula-apigw OpenAPI 网关、"
                        "nebula-ctrl 控制面注册接口与 nebula-ingest 遥测接入端点）发起一次健康拨测。",
                        "当且仅当三个独立探针中至少两个连续 3 分钟返回 HTTP 5xx 服务端错误或连接超时，"
                        "且排除客户侧网络故障与计划维护窗口后，相关时段方计入「有效不可用分钟数」。"
                        "单次持续不足 1 分钟的瞬时抖动或单区域网络闪断不计入不可用累计。",
                        "平台计划内变更与底层架构升级窗口原则上安排于每周二或周四 02:00 至 05:00（UTC+8），"
                        "且必须提前至少 72 小时通过管理台公告与订阅邮件通知客户，单季度累计计划维护"
                        "停服时间不超过 4 小时；经提前通知的计划维护时段不计入违约统计。",
                    ),
                ),
            ),
            (
                PdfSectionBlock(
                    heading="月度可用性承诺与服务抵扣赔付阶梯",
                    paragraphs=(
                        "不同订阅档位享受对应的月度可用性指标（SLO）与违约服务抵扣比例。所有赔付均"
                        "以当月受影响服务的月度订阅净额（不含硬件采购款与一次性实施费）为基数核算。",
                    ),
                    table_rows=(
                        ("订阅版本", "月度可用性", "一档违约抵扣", "二档违约抵扣", "单月上限"),
                        ("标准企业版", "99.90%", "<99.90%赔10%", "<99.00%赔25%", "30%"),
                        ("金融政企版", "99.95%", "<99.95%赔15%", "<99.00%赔35%", "50%"),
                        ("两地三中心版", "99.99%", "<99.99%赔20%", "<99.50%赔50%", "80%"),
                        ("边缘托管包", "99.95%", "<99.95%赔10%", "<99.00%赔30%", "40%"),
                        ("私有化维保", "99.90%", "超时按次扣5%", "连续超时扣20%", "30%"),
                    ),
                    col_widths=(92, 76, 108, 108, 65),
                    after_table_paragraphs=(
                        "若客户认为当月发生 SLA 违约，须在受影响计费月结束后的 30 个自然日内通过 NebulaCloud "
                        "计费工单中心提交书面索赔申请，并附带受影响起止时间（UTC）、失败请求 Request-ID "
                        "样本及网关断连日志。星穹运营团队将在 10 个工作日内核验拨测证据；核验通过后的"
                        "服务抵扣券将在下一计费周期自动冲抵平台服务费，抵扣券不可折现、不可跨主体转让，"
                        "自发放之日起 12 个月内有效。",
                    ),
                ),
            ),
            (
                PdfSectionBlock(
                    heading="容灾指标承诺与免责条款边界",
                    paragraphs=(
                        "在启用 NebulaCloud v4.3 自动仲裁与异地副本复制架构的前提下，平台对高等级订阅"
                        "客户提供明确的灾难恢复指标：专属两地三中心版承诺数据恢复点目标 RPO 小于等于 "
                        "30 秒、业务恢复时间目标 RTO 小于等于 15 分钟；金融政企版承诺 RPO 小于等于 5 分钟、"
                        "RTO 小于等于 30 分钟；标准企业版执行同城双活备份，承诺 RPO 小于等于 15 分钟、"
                        "RTO 小于等于 60 分钟。",
                    ),
                    table_rows=(
                        ("免责情形类别", "具体判定边界", "责任归属", "客户自保建议"),
                        (
                            "运营商光缆中断",
                            "星穹PoP机房外骨干中断",
                            "运营商/免责",
                            "启用NG-510多链路BGP",
                        ),
                        (
                            "客户错误配置",
                            "误配RBAC/防火墙/限流",
                            "客户自行承担",
                            "启用变更双人复核",
                        ),
                        ("超期EOL固件", "v3.1于2025年底停服后", "不享SLA赔付", "升级至v4.2或v4.3"),
                        ("超额DDoS攻击", "峰值超合同50Gbps清洗", "触发降级免责", "增购高防清洗包"),
                        ("不可抗力事件", "地震/市政断电/战事", "双方互免违约", "启用异地冷备归档"),
                    ),
                    col_widths=(96, 138, 92, 128),
                    after_table_paragraphs=(
                        "特别提示：针对仍在运行已终止标准支持版本（如固件 v3.1 或 OpenAPI v2 遗留接口）"
                        "的边缘节点，星穹仅提供尽力而为（Best-Effort）的连通性协助，其引发的采集延迟或"
                        "控制面超时不计入 SLA 赔付基数。任意单份主合同年度累计 SLA 抵扣总额上限不超过"
                        "客户过去 12 个月实际支付云控平台年费总额的 20%。",
                    ),
                ),
            ),
        ),
    ),
    PdfDocSpec(
        filename="mf_pdf_incident_escalation_matrix.pdf",
        title="重大生产故障升级矩阵与值班联络手册",
        subtitle=(
            "本手册定义星穹云控平台（NebulaCloud）与工业网关生产环境的故障定级准则、值班响应"
            "时限、逐级升级路径、值班指挥官（IC）权责及事后无责复盘（Postmortem）闭环规范，"
            "适用于所有 SRE、核心研发、技术支持与客户成功值班人员。"
        ),
        pages=(
            (
                PdfSectionBlock(
                    heading="生产故障定级标准（P0 至 P3）",
                    paragraphs=(
                        "生产故障依据业务影响半径、受影响租户占比与数据完整性风险划分为 P0、P1、P2、P3 "
                        "四个等级。凡同时命中多项定级条件时，一律按「就高原则」定级并在告警确认后立即"
                        "拉起对应作战频道。",
                        "P0 级（灾难级）：全网控制面（nebula-ctrl / nebula-apigw）完全不可用超过 5 分钟，"
                        "或全网超过 20% 付费租户（含任一金融政企版客户）大面积网关失联，或发生经核实的"
                        "多租户越权访问、密钥泄露及不可逆数据损坏事件。",
                        "P1 级（严重级）：单一可用区核心模块降级导致超过 500 台网关断连持续 10 分钟以上，"
                        "或混合检索服务（nebula-search）错误率持续高于 5%，或计费/告警引擎中断影响实时"
                        "生产监控。P2 级（一般级）：单租户非核心功能异常、OTA 灰度批次失败率超过 3% 触发"
                        "自动暂停。P3 级（提示级）：管理台统计报表延迟或单节点低危巡检告警，不影响业务面。",
                    ),
                ),
            ),
            (
                PdfSectionBlock(
                    heading="故障响应时限与逐级升级矩阵",
                    paragraphs=(
                        "值班告警平台（nebula-alert）在触发告警后自动启动响应倒计时。若当前值班人员"
                        "未在规定时间内点击 Ack 接单，或故障在自动升级阈值内仍未实现止血缓解，系统将"
                        "强制通过语音电话与短信向更高一级主管自动升级。",
                    ),
                    table_rows=(
                        ("级别", "首次响应", "进展通报频次", "自动升级时限", "最高升级角色"),
                        ("P0", "5分钟内", "每15分钟一次", "15分钟未缓解", "CTO与法务合规官"),
                        ("P1", "15分钟内", "每30分钟一次", "30分钟未缓解", "工程副总裁(VP)"),
                        ("P2", "30分钟内", "每2小时一次", "2小时未定位", "SRE部门经理"),
                        ("P3", "4工作时", "每日汇总一次", "24小时未闭环", "值班模块主管"),
                    ),
                    col_widths=(55, 76, 102, 102, 120),
                    after_table_paragraphs=(
                        "一旦升级至 P0 或 P1 级别，作战室必须立刻明确三类角色：值班指挥官（IC）、"
                        "对外沟通官（Comms Lead）与时间线记录员（Scribe）。其中 IC 拥有故障期间最高现场"
                        "决策权，可直接授权紧急流量摘除、中止全网 OTA 灰度任务（nebula-ota halt）或执行"
                        "两地三中心主备切换；非经 IC 书面指令，任何工程师不得在生产集群私自执行破坏性变更。",
                    ),
                ),
            ),
            (
                PdfSectionBlock(
                    heading="专业值班队列与事后复盘闭环",
                    paragraphs=(
                        "星穹生产值班实行「主值班 + 备值班」双人 7×24 轮值制，每周一 10:00（UTC+8）完成"
                        "交接班与遗留告警巡检。跨模块疑难故障由 IC 按下表直接拉通对应领域队列。",
                    ),
                    table_rows=(
                        (
                            "值班队列标识",
                            "负责核心组件",
                            "主升级通道",
                            "交接班时间",
                            "备岗接管时限",
                        ),
                        (
                            "oncall-ctrl",
                            "apigw/ctrl/ota",
                            "电话+语音机器人",
                            "周一10:00",
                            "3分钟无应答转备",
                        ),
                        (
                            "oncall-ingest",
                            "ingest/search",
                            "电话+即时作战群",
                            "周一10:00",
                            "5分钟无应答转备",
                        ),
                        (
                            "oncall-net-edge",
                            "NG-410至520网络",
                            "专线值班热线",
                            "周一10:00",
                            "5分钟无应答转备",
                        ),
                        (
                            "oncall-sec-iam",
                            "iam/密钥/审计",
                            "安全应急总机",
                            "周一10:00",
                            "3分钟无应答转备",
                        ),
                        (
                            "oncall-dba",
                            "PG16/ES8/Redis",
                            "DBA值班告警组",
                            "周一10:00",
                            "5分钟无应答转备",
                        ),
                    ),
                    col_widths=(98, 98, 98, 72, 95),
                    after_table_paragraphs=(
                        "所有 P0 与 P1 故障均须执行无责文化复盘（Blameless Postmortem）：故障恢复后 24 小时"
                        "内由主责模块 Owner 提交复盘初稿（含精确至分钟的时间线、根因 5-Why 分析与受影响"
                        "租户清单），72 小时内召开跨部门复盘评审会，所有高优改进措施（CAPA）须纳入缺陷"
                        "追踪系统并在 14 个自然日内闭环验证，严禁以「提醒操作人员注意」作为最终整改措施。",
                    ),
                ),
            ),
        ),
    ),
)


def _register_cjk_font() -> str:
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont

    if "NebulaCJK" in pdfmetrics.getRegisteredFontNames():
        return "NebulaCJK"
    for path, index in FONT_CANDIDATES:
        if not pathlib.Path(path).exists():
            continue
        kwargs = {} if index is None else {"subfontIndex": index}
        pdfmetrics.registerFont(TTFont("NebulaCJK", path, **kwargs))
        return "NebulaCJK"
    raise SystemExit(
        "找不到可用的中文 TrueType 字体；请在 FONT_CANDIDATES 中补充系统字体路径。"
        "不要退回 STSong-Light——它缺少 ToUnicode，原生解析无法抽取中文。"
    )


def build_pdfs(out_dir: pathlib.Path) -> list[pathlib.Path]:
    from reportlab import rl_config
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.platypus import (
        PageBreak,
        Paragraph,
        SimpleDocTemplate,
        Spacer,
        Table,
        TableStyle,
    )

    rl_config.invariant = 1
    font = _register_cjk_font()

    h1_style = ParagraphStyle("h1", fontName=font, fontSize=22, leading=28, spaceAfter=10)
    h2_style = ParagraphStyle("h2", fontName=font, fontSize=15, leading=20, spaceAfter=8)
    body_style = ParagraphStyle("body", fontName=font, fontSize=10, leading=16, spaceAfter=8)

    created: list[pathlib.Path] = []
    for spec in PDF_SPECS:
        out_path = out_dir / spec.filename
        doc = SimpleDocTemplate(
            str(out_path),
            pagesize=A4,
            title=spec.title,
            leftMargin=48,
            rightMargin=48,
            topMargin=52,
            bottomMargin=52,
        )
        story: list[object] = [
            Paragraph(spec.title, h1_style),
            Paragraph(spec.subtitle, body_style),
        ]
        for page_idx, sections in enumerate(spec.pages):
            if page_idx > 0:
                story.append(PageBreak())
            for section in sections:
                story.append(Paragraph(section.heading, h2_style))
                for para in section.paragraphs:
                    story.append(Paragraph(para, body_style))
                if section.table_rows:
                    table = Table(
                        [list(r) for r in section.table_rows],
                        colWidths=list(section.col_widths),
                    )
                    table.setStyle(
                        TableStyle(
                            [
                                ("FONTNAME", (0, 0), (-1, -1), font),
                                ("FONTSIZE", (0, 0), (-1, -1), 9.5),
                                ("GRID", (0, 0), (-1, -1), 0.8, colors.black),
                                ("BACKGROUND", (0, 0), (-1, 0), colors.whitesmoke),
                                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                                ("TOPPADDING", (0, 0), (-1, -1), 5),
                                ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
                            ]
                        )
                    )
                    story.append(table)
                    story.append(Spacer(1, 10))
                for para in section.after_table_paragraphs:
                    story.append(Paragraph(para, body_style))
        doc.build(story)
        created.append(out_path)
    return created


# ---------------------------------------------------------------------------
# 2. DOCX 生成（4 份，标准 OOXML，仅依赖 Python 标准库 zipfile）
# ---------------------------------------------------------------------------

_DOCX_CONTENT_TYPES = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
    '<Default Extension="rels" '
    'ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
    '<Default Extension="xml" ContentType="application/xml"/>'
    '<Override PartName="/word/document.xml" '
    'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
    '<Override PartName="/word/styles.xml" '
    'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>'
    "</Types>"
)

_DOCX_ROOT_RELS = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
    '<Relationship Id="rId1" '
    'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
    'Target="word/document.xml"/>'
    "</Relationships>"
)

_DOCX_DOC_RELS = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
    '<Relationship Id="rId1" '
    'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" '
    'Target="styles.xml"/>'
    "</Relationships>"
)

_DOCX_STYLES_XML = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    '<w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
    '<w:style w:type="paragraph" w:default="1" w:styleId="Normal">'
    '<w:name w:val="Normal"/>'
    "</w:style>"
    '<w:style w:type="paragraph" w:styleId="Heading1">'
    '<w:name w:val="heading 1"/><w:basedOn w:val="Normal"/><w:pPr><w:outlineLvl w:val="0"/></w:pPr>'
    "</w:style>"
    '<w:style w:type="paragraph" w:styleId="Heading2">'
    '<w:name w:val="heading 2"/><w:basedOn w:val="Normal"/><w:pPr><w:outlineLvl w:val="1"/></w:pPr>'
    "</w:style>"
    '<w:style w:type="paragraph" w:styleId="Heading3">'
    '<w:name w:val="heading 3"/><w:basedOn w:val="Normal"/><w:pPr><w:outlineLvl w:val="2"/></w:pPr>'
    "</w:style>"
    "</w:styles>"
)


def _w_para(text: str, style: str | None = None) -> str:
    ppr = f'<w:pPr><w:pStyle w:val="{style}"/></w:pPr>' if style else ""
    return f"<w:p>{ppr}<w:r><w:t>{xml_escape(text)}</w:t></w:r></w:p>"


def _w_table(rows: Sequence[Sequence[str]]) -> str:
    tr_xml: list[str] = []
    for idx, row in enumerate(rows):
        tr_pr = "<w:trPr><w:tblHeader/></w:trPr>" if idx == 0 else ""
        cells = "".join(
            f"<w:tc><w:p><w:r><w:t>{xml_escape(cell)}</w:t></w:r></w:p></w:tc>" for cell in row
        )
        tr_xml.append(f"<w:tr>{tr_pr}{cells}</w:tr>")
    return (
        "<w:tbl><w:tblPr><w:tblBorders>"
        '<w:top w:val="single" w:sz="4"/><w:bottom w:val="single" w:sz="4"/>'
        '<w:left w:val="single" w:sz="4"/><w:right w:val="single" w:sz="4"/>'
        '<w:insideH w:val="single" w:sz="4"/><w:insideV w:val="single" w:sz="4"/>'
        "</w:tblBorders></w:tblPr>" + "".join(tr_xml) + "</w:tbl>"
    )


@dataclass(frozen=True, slots=True)
class DocxBlock:
    kind: str  # "h1" | "h2" | "h3" | "p" | "table"
    text: str = ""
    rows: tuple[tuple[str, ...], ...] = ()


@dataclass(frozen=True, slots=True)
class DocxSpec:
    filename: str
    blocks: tuple[DocxBlock, ...]


DOCX_SPECS: tuple[DocxSpec, ...] = (
    DocxSpec(
        filename="mf_docx_onboarding_checklist.docx",
        blocks=(
            DocxBlock("h1", "政企客户上线实施检查清单与里程碑签核规范"),
            DocxBlock(
                "p",
                "本规范适用于星穹云控平台（NebulaCloud v4.0 至 v4.3）企业版、金融政企版及"
                "专属两地三中心版客户的端到端实施交付，覆盖租户初始化、样板站联调、压测安全评估、"
                "批量割接与稳态转维六大里程碑。",
            ),
            DocxBlock("h2", "一、上线前准备与租户隔离基线"),
            DocxBlock("h3", "1.1 租户命名空间与身份源对接"),
            DocxBlock(
                "p",
                "项目立项后 2 个工作日内由交付架构师在 nebula-iam 中创建独立租户 ID（格式 "
                "ent-<行业代码>-<4位序号>），默认强制启用逻辑与索引双隔离（独立 PostgreSQL schema "
                "与 Elasticsearch 索引前缀）。政企客户须在 M1 阶段完成企业 OIDC/SAML 2.0 单点登录"
                "联调，并关闭本地弱口令管理员登录通道，管理台访问源 IP 白名单不得配置 0.0.0.0/0。",
            ),
            DocxBlock("h3", "1.2 边缘网络与端口白名单核验"),
            DocxBlock(
                "p",
                "上线前客户网络团队须放通边缘网关至云控接入点的双向策略：HTTPS 控制面 TCP 8443、"
                "MQTT over TLS TCP 8883、gRPC 批量采集 TCP 9443，以及 NG-510/NG-520 专线互联所需的 "
                "BGP TCP 179 或 WireGuard UDP 51820。若现场位于多层 NAT 之后，必须开启网关侧长连接"
                "心跳保活（默认 30 秒）并确认上游防火墙会话空闲超时不低于 120 秒。",
            ),
            DocxBlock("h2", "二、实施里程碑检查清单与签核矩阵"),
            DocxBlock(
                "p",
                "每一里程碑均设置硬性退出门禁（Exit Gate），上一里程碑未获签核批准前严禁进入"
                "下一阶段；特殊豁免须由客户项目总监与星穹交付总监双签书面备忘录。",
            ),
            DocxBlock(
                "table",
                rows=(
                    ("里程碑", "阶段名称", "核心交付物", "强制验收门禁", "签核角色", "标准周期"),
                    (
                        "M0",
                        "立项与架构冻结",
                        "《网络拓扑与机型清单》",
                        "确认NG-410至520配比",
                        "双方项目经理",
                        "T+3工作日",
                    ),
                    (
                        "M1",
                        "租户与控制面交付",
                        "《租户初始化验收单》",
                        "OIDC与RBAC双人复核通过",
                        "客户安全+交付架构师",
                        "T+7工作日",
                    ),
                    (
                        "M2",
                        "样板站联调验收",
                        "《样板站72h烤机报告》",
                        "NG-420 Pro/510零丢包",
                        "客户运维+现场工程师",
                        "T+14工作日",
                    ),
                    (
                        "M3",
                        "性能与安全评估",
                        "《压测及漏洞清零报告》",
                        "P99<350ms且无中高危漏洞",
                        "安全合规官+SRE代表",
                        "T+20工作日",
                    ),
                    (
                        "M4",
                        "分批割接上线",
                        "《分批割接与回退预案》",
                        "首日灰度<=10%节点稳定",
                        "客户总监+星穹交付总监",
                        "T+28工作日",
                    ),
                    (
                        "M5",
                        "稳态监控与转维",
                        "《移交运维手册与值班表》",
                        "连续14天无P0/P1告警",
                        "客户运维总监+CSM",
                        "T+42工作日",
                    ),
                    (
                        "M6",
                        "年度复盘与优化",
                        "《年度容量与SLA履约报告》",
                        "SLA达标且备件台账一致",
                        "客户成功经理",
                        "上线满1年",
                    ),
                    (
                        "M7",
                        "扩容与版本升级",
                        "《大版本升级兼容性报告》",
                        "剔除EOL v3.1并演练回滚",
                        "双方架构师",
                        "按需触发",
                    ),
                ),
            ),
            DocxBlock("h2", "三、样板站验证与批量割接约束"),
            DocxBlock("h3", "3.1 样板站 72 小时稳定运行要求"),
            DocxBlock(
                "p",
                "任何超过 50 台工业网关的批量交付项目都必须先选定 2 至 5 台涵盖核心型号（如 "
                "NG-420 Pro 边缘采集 + NG-510 汇聚）的样板站。样板站须在真实工业负载下连续运行满 "
                "72 小时，期间遥测上报丢包率必须为 0%，断网重连补传完整性达到 100%，且模拟单链路"
                "断开时 VRRP/多链路切换耗时不超过 3 秒。",
            ),
            DocxBlock("h3", "3.2 回退开关保留期与转维交接"),
            DocxBlock(
                "p",
                "M4 割接期间严禁一次性全量切流，须按 10% → 30% → 60% → 100% 四批递增，每批之间"
                "至少间隔 24 小时观察窗。旧系统旁路回退开关在全量割接完成后仍须保留 14 个自然日。"
                "进入 M5 转维阶段后，交付团队须向客户运维团队交付不少于 8 学时的实操培训（涵盖 "
                "nebula-ota 灰度回滚、告警分派与应急排障）并完成全量设备 SN 与资产台账双向核对。",
            ),
        ),
    ),
    DocxSpec(
        filename="mf_docx_change_window_policy.docx",
        blocks=(
            DocxBlock("h1", "生产变更窗口审批与封网期管控制度"),
            DocxBlock(
                "p",
                "为降低配置错误、固件缺陷与底层依赖升级引发的生产事故，星穹云控平台（NebulaCloud）"
                "所有涉及控制面服务、数据库结构、网络路由及边缘网关批量下发的生产变更均须遵守本制度。",
            ),
            DocxBlock("h2", "一、生产变更分级定义"),
            DocxBlock("h3", "1.1 四级变更划分准则"),
            DocxBlock(
                "p",
                "生产变更按潜在爆炸半径与回滚复杂度分为四类：标准变更（预审批低风险操作，如单租户"
                "只读配额微调、新增监控看板）；常规变更（无停服预期的微服务小版本发布、索引参数调优）；"
                "高危变更（涉及数据库 DDL 变更、BGP/防火墙核心策略改动、超过 500 台网关的固件 OTA "
                "大版本升级、两地三中心主备切换）；紧急变更（针对正在发生的 P0/P1 生产故障或 CVSS "
                ">= 9.0 危急漏洞的应急止血与热修复）。",
            ),
            DocxBlock("h2", "二、变更时间窗口与审批权限矩阵"),
            DocxBlock(
                "p",
                "除紧急变更外，所有常规与高危变更均须在规定维护窗口内执行，并提前在变更管理系统"
                "（CAB Portal）提交完整的回滚脚本与验证指标清单；未附可验证回滚方案的工单自动驳回。",
            ),
            DocxBlock(
                "table",
                rows=(
                    (
                        "变更级别",
                        "典型变更示例",
                        "允许执行窗口(UTC+8)",
                        "提前提单时限",
                        "必经审批链",
                        "回滚验证要求",
                    ),
                    (
                        "标准变更",
                        "单租户配额上调/白名单",
                        "工作日10:00-18:00",
                        "提前2小时",
                        "预审批模板自动放行",
                        "配置快照一键还原",
                    ),
                    (
                        "常规发布",
                        "微服务无状态补丁升级",
                        "周二/周四 02:00-05:00",
                        "提前24小时",
                        "模块Owner+SRE值班",
                        "金丝雀10%观察15分",
                    ),
                    (
                        "高危DDL",
                        "PostgreSQL表结构/索引",
                        "周四 02:00-05:00",
                        "提前72小时",
                        "DBA总监+SRE总监",
                        "演练库实测双写兼容",
                    ),
                    (
                        "高危网络",
                        "核心BGP/WAF/防火墙变更",
                        "周二 02:00-05:00",
                        "提前72小时",
                        "网络架构师+SRE总监",
                        "带外控制台回退就绪",
                    ),
                    (
                        "批量OTA",
                        ">500台网关升v4.3",
                        "周二/周四 01:00-05:00",
                        "提前5工作日",
                        "交付总监+客户运维",
                        "5%灰度失败率<1%",
                    ),
                    (
                        "容灾演练",
                        "两地三中心流量切换",
                        "周六 01:00-04:00",
                        "提前7工作日",
                        "SRE总监+工程VP",
                        "切回演练全程录像",
                    ),
                    (
                        "紧急变更",
                        "P0故障止血/危急CVE",
                        "7x24随时触发",
                        "事后24h补单",
                        "值班IC口头授权",
                        "24h内补齐复盘记录",
                    ),
                    (
                        "封网破冰",
                        "封网期内高危破冰变更",
                        "仅限特批窗口",
                        "提前48小时",
                        "SRE总监+CTO双签",
                        "现场全员待命护航",
                    ),
                ),
            ),
            DocxBlock("h2", "三、封网期（Freeze Window）管控制度"),
            DocxBlock("h3", "3.1 法定节假日与重保封网时间线"),
            DocxBlock(
                "p",
                "平台每年固定执行四类封网期：法定长假（春节、国庆、五一）自放假前 48 小时起至"
                "收假后首个工作日 12:00 止；客户年度重保期与工业大促高峰按商务排期提前 15 天锁网；"
                "季度结算日（每季末最后 2 个自然日及次月前 2 个自然日）冻结计费与账务相关服务发布。"
                "封网期间严禁执行任何常规变更、高危 DDL 与批量网关固件升级，仅允许 P0/P1 故障止血"
                "或经 SRE 总监与 CTO 双签批准的紧急安全破冰补丁。",
            ),
            DocxBlock("h2", "四、变更熔断指标与强制回滚"),
            DocxBlock("h3", "4.1 自动熔断红线"),
            DocxBlock(
                "p",
                "所有通过 CI/CD 与 nebula-ota 执行的发布任务均绑定实时观测门禁：若发布后 15 分钟内"
                "出现 OpenAPI 5xx 错误率高于 0.5%、核心检索接口 P99 延迟较基线增幅超过 40% 且持续 "
                "3 分钟、或边缘网关掉线率瞬时攀升超过 1.5%，发布管道将立即触发自动熔断并回滚至"
                "上一稳定版本，禁止工程师绕过熔断强行继续推进批次。",
            ),
        ),
    ),
    DocxSpec(
        filename="mf_docx_billing_reconciliation.docx",
        blocks=(
            DocxBlock("h1", "月度计费对账、调账工单与开票操作规程"),
            DocxBlock(
                "p",
                "本规程规范星穹云控平台（NebulaCloud）订阅制与按量计费混合模式的月度账单生成、"
                "用量核对、差异调账审批、SLA 抵扣冲抵以及数电增值税专用发票开具与红冲流程。",
            ),
            DocxBlock("h2", "一、计费维度与月度出账时序"),
            DocxBlock("h3", "1.1 核心计量因子"),
            DocxBlock(
                "p",
                "云控平台按五大计量因子聚合租户月度用量：在线纳管网关数（按日峰值取月均，区分 "
                "NG-410/420 边缘节点与 NG-510/520 汇聚节点单价）、日均遥测消息条数（百万条计费）、"
                "混合检索热存与冷归档存储空间（按日均 GB 折算）、跨地域专线同步出站流量（GB），"
                "以及专属安全增值包（如高防 50 Gbps 清洗与等保 WORM 审计锁）。",
            ),
            DocxBlock("h3", "1.2 预账单核验与正式锁账"),
            DocxBlock(
                "p",
                "每自然月 1 日 02:00（UTC+8）计费引擎自动跑批生成上月《预对账单》并推送至客户"
                "财务联系人邮箱与管理台「费用中心」。客户拥有 2 个自然日自助核对窗口；若无异议，"
                "系统于每月 3 日 18:00 锁定正式账单并进入回款账期（标准企业版月结 15 天，政企"
                "框架协议按合同约定执行月结 30 天或季结）。",
            ),
            DocxBlock("h2", "二、对账差异分类与调账审批矩阵"),
            DocxBlock(
                "p",
                "当客户自统计用量与云控计费明细存在偏差时，须通过费用中心发起调账工单并附带"
                "导出原始计量日志。系统按差异成因与涉及金额自动路由至不同审批层级。",
            ),
            DocxBlock(
                "table",
                rows=(
                    (
                        "差异类别",
                        "典型成因",
                        "自动容差阈值",
                        "调账工单类型",
                        "审批层级",
                        "入账周期",
                    ),
                    (
                        "计量时钟漂移",
                        "跨午夜切日统计偏差",
                        "<=0.1%或<=500元",
                        "BILL-ADJ-MINOR",
                        "计费运营专员",
                        "当月实时",
                    ),
                    (
                        "重复上报去重",
                        "断网补传未带幂等键",
                        "单次<=5000元",
                        "BILL-ADJ-DEDUP",
                        "运营主管+技术核验",
                        "3工作日内",
                    ),
                    (
                        "SLA违约抵扣",
                        "经核验的月度可用性不足",
                        "按合同阶梯核算",
                        "BILL-SLA-CREDIT",
                        "SRE总监+商务总监",
                        "次月账单冲抵",
                    ),
                    (
                        "误开通回退",
                        "客户48h内误购增值包",
                        "单次<=20000元",
                        "BILL-ADJ-REFUND",
                        "客户成功总监+财务",
                        "5工作日内",
                    ),
                    (
                        "大额争议调账",
                        "计费规则争议>20000元",
                        "无容差全量复核",
                        "BILL-ADJ-MAJOR",
                        "财务总监+商务VP",
                        "10工作日内",
                    ),
                    (
                        "硬件RMA补扣",
                        "备件先行超15日未退旧件",
                        "按挂牌价85%扣费",
                        "BILL-RMA-CHARGE",
                        "售后经理自动触发",
                        "并入当月账单",
                    ),
                    (
                        "合同阶梯返利",
                        "年度节点数达阶梯门槛",
                        "按年框协议结算",
                        "BILL-REBATE-YR",
                        "大客户财务+法务",
                        "次年Q1冲抵",
                    ),
                    (
                        "坏账与逾期",
                        "超账期30日未回款冻结",
                        "滞纳金日万分之三",
                        "BILL-OVERDUE",
                        "风控法务+财务总监",
                        "T+31日生效",
                    ),
                ),
            ),
            DocxBlock("h2", "三、SLA 抵扣冲抵规则与开票红冲"),
            DocxBlock("h3", "3.1 抵扣券冲抵顺序"),
            DocxBlock(
                "p",
                "已批准的 SLA 服务抵扣券仅可用于冲抵后续计费周期的云控平台软件订阅费与按量"
                "资源费，严禁用于冲抵硬件设备采购尾款、上门实施差旅费及法定增值税款。若单月"
                "账单金额小于可用抵扣券余额，剩余额度自动结转至下月继续冲抵直至 12 个月有效期届满。",
            ),
            DocxBlock("h3", "3.2 数电发票开具与跨月红冲"),
            DocxBlock(
                "p",
                "客户确认正式账单并提交开票抬头后，财务系统在 T+3 个工作日内开具全电增值税专用"
                "发票（软件服务类税率 6%，工业网关硬件销售类税率 13%，混合合同严格拆分票面明细）。"
                "如因客户抬头变更或争议调账需要红冲已开具发票，当月开票可由财务专员当日作废重开；"
                "跨月红冲须由客户在电子税务局确认《红字发票信息确认单》，并经星穹财务经理与税务"
                "专员双重审核通过后 5 个工作日内重开蓝字发票。",
            ),
        ),
    ),
    DocxSpec(
        filename="mf_docx_security_penetration_sop.docx",
        blocks=(
            DocxBlock("h1", "年度渗透测试授权、漏洞定级与修复时限规范"),
            DocxBlock(
                "p",
                "本规范确立星穹云控平台（NebulaCloud）与工业网关产品线（NG-410 至 NG-520）开展"
                "年度第三方渗透测试、客户合规红队演练、CVSS v3.1 漏洞定级以及闭环修复时限（SLA）"
                "的强制性安全治理要求。",
            ),
            DocxBlock("h2", "一、渗透测试授权范围与操作红线"),
            DocxBlock("h3", "1.1 事前书面授权与测试窗口"),
            DocxBlock(
                "p",
                "任何内部安全团队、第三方测评机构或政企客户委托的渗透测试均须在测试启动前至少 "
                "5 个工作日向星穹安全响应中心（Nebula-SRC）提交《渗透测试授权确认函》，明确列明"
                "测试起止时间、目标域名、指定测试租户 ID、测试方固定出口 IP 列表及 7×24 应急熔断"
                "联系人。未经书面授权的扫描与攻击行为将被 WAF 与 IDS 视为恶意入侵直接封禁并追责。",
            ),
            DocxBlock("h3", "1.2 绝对禁止触碰的红线行为"),
            DocxBlock(
                "p",
                "测试期间严格遵守四项红线：第一，严禁针对多租户共享集群发起拒绝服务（DoS/DDoS）"
                "或超过 200 QPS 的高频暴力压测；第二，一旦通过漏洞获得跨租户读取权限，须立即停止"
                "横向移动与批量拖库，仅截取不超过 3 条脱敏验证证据并第一时间通知应急联系人；"
                "第三，严禁针对客户在运工业产线的真实网关执行重启、刷机或串口写入操作；第四，"
                "严禁对星穹员工实施钓鱼邮件或社会工程学攻击。",
            ),
            DocxBlock("h2", "二、CVSS v3.1 漏洞定级与修复 SLA 矩阵"),
            DocxBlock(
                "p",
                "所有确认复现的平台与固件漏洞统一采用 CVSS v3.1 基础分结合资产暴露面进行最终定级，"
                "触发对应的临时缓解与彻底修复上线倒计时。",
            ),
            DocxBlock(
                "table",
                rows=(
                    (
                        "漏洞等级",
                        "CVSS v3.1分值",
                        "SRC确认时限",
                        "临时缓解/WAF规则",
                        "彻底修复上线",
                        "逾期升级机制",
                    ),
                    (
                        "危急 Critical",
                        "9.0 - 10.0",
                        "2小时内",
                        "4小时内生效",
                        "24小时内热修",
                        "直报CTO与安全官",
                    ),
                    (
                        "高危 High",
                        "7.0 - 8.9",
                        "8小时内",
                        "24小时内生效",
                        "7自然日内发布",
                        "升级至研发VP",
                    ),
                    (
                        "中危 Medium",
                        "4.0 - 6.9",
                        "24小时内",
                        "72小时评估补偿",
                        "30自然日内发布",
                        "升级至安全经理",
                    ),
                    (
                        "低危 Low",
                        "0.1 - 3.9",
                        "3工作日内",
                        "按需纳入基线",
                        "90自然日/下大版",
                        "季度安全评审追踪",
                    ),
                    (
                        "边缘危急CVE",
                        "网关远程RCE",
                        "2小时内",
                        "立即封禁暴露端口",
                        "48小时发v4.x补丁",
                        "触发全网安全通告",
                    ),
                    (
                        "EOL维护补丁",
                        "NG-410 v4.2危急",
                        "4小时内",
                        "下发ACL隔离规则",
                        "72小时发安全补丁",
                        "安全响应总监审批",
                    ),
                    (
                        "第三方组件",
                        "OpenSSL/PG/ES高危",
                        "12小时内",
                        "虚拟补丁或降级禁用",
                        "14自然日内升级",
                        "基础架构总监跟进",
                    ),
                    (
                        "合规配置项",
                        "弱加密/审计缺失",
                        "24小时内",
                        "配置中心强制纠偏",
                        "7自然日内闭环",
                        "等保合规官核查",
                    ),
                ),
            ),
            DocxBlock("h2", "三、工业网关固件安全与合规归档"),
            DocxBlock("h3", "3.1 边缘固件安全专项检查"),
            DocxBlock(
                "p",
                "年度渗透测试须包含实机硬件拆检与固件逆向专项，覆盖 NG-420 Pro、NG-510 与 NG-520："
                "核验安全启动链（Secure Boot）是否强制校验 RSA-4096 或国密 SM2 签名镜像、量产设备"
                "主板的 JTAG 与 UART 调试引脚是否已完成硬件熔断或强口令锁定、以及本地离线缓存分区"
                "是否启用 AES-256-GCM 或 SM4 加密落盘。",
            ),
            DocxBlock("h3", "3.2 复测验收与等保三年留存"),
            DocxBlock(
                "p",
                "危急与高危漏洞修复上线后，必须由原测试机构或独立安全工程师在 5 个工作日内完成"
                "原攻击向量复测并出具《漏洞复测闭环确认书》。完整的年度渗透测试报告、授权确认函、"
                "修复工单记录与复测证明须在加密档案库中至少留存 3 年，作为国家信息安全等级保护"
                "三级（MLPS 2.0）年度测评与政企客户安全尽调的必备审计证据。",
            ),
        ),
    ),
)


def _write_docx(spec: DocxSpec, out_path: pathlib.Path) -> None:
    body_parts: list[str] = []
    for block in spec.blocks:
        if block.kind == "h1":
            body_parts.append(_w_para(block.text, "Heading1"))
        elif block.kind == "h2":
            body_parts.append(_w_para(block.text, "Heading2"))
        elif block.kind == "h3":
            body_parts.append(_w_para(block.text, "Heading3"))
        elif block.kind == "p":
            body_parts.append(_w_para(block.text))
        elif block.kind == "table":
            body_parts.append(_w_table(block.rows))
        else:
            raise ValueError(f"未知块类型: {block.kind}")

    document_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        "<w:body>" + "".join(body_parts) + "</w:body></w:document>"
    )

    entries = (
        ("[Content_Types].xml", _DOCX_CONTENT_TYPES),
        ("_rels/.rels", _DOCX_ROOT_RELS),
        ("word/_rels/document.xml.rels", _DOCX_DOC_RELS),
        ("word/styles.xml", _DOCX_STYLES_XML),
        ("word/document.xml", document_xml),
    )

    with zipfile.ZipFile(out_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, content in entries:
            info = zipfile.ZipInfo(name, date_time=_FIXED_ZIP_TIME)
            info.create_system = 0
            info.compress_type = zipfile.ZIP_DEFLATED
            zf.writestr(info, content.encode("utf-8"))


def build_docxs(out_dir: pathlib.Path) -> list[pathlib.Path]:
    created: list[pathlib.Path] = []
    for spec in DOCX_SPECS:
        out_path = out_dir / spec.filename
        _write_docx(spec, out_path)
        created.append(out_path)
    return created


# ---------------------------------------------------------------------------
# 3. HTML 生成（4 份，语义化 UTF-8 HTML5）
# ---------------------------------------------------------------------------

HTML_FILES: dict[str, str] = {
    "mf_html_sdk_error_catalog.html": """<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8" />
  <title>NebulaCloud SDK 错误码目录与重试退避指引</title>
  <style>body { font-family: sans-serif; }</style>
</head>
<body>
  <h1>NebulaCloud SDK 错误码目录与重试退避指引</h1>
  <p>本规范适用于星穹云控平台（NebulaCloud v4.0–v4.3）官方 Python、Go 与 Java SDK，覆盖 OpenAPI 网关（nebula-apigw）与边缘控制面（nebula-ctrl）返回的 5 位数字业务错误码、是否允许自动重试、幂等键约束以及全抖动指数退避实现细则。</p>

  <h2>一、错误码分段编码规范</h2>
  <p>所有同步接口在异常时均返回统一 JSON 信封，包含 <code>code</code>、<code>message</code>、<code>request_id</code> 与 <code>retryable</code> 字段，按首位与次位划分为四个错误域：</p>
  <ul>
    <li><strong>40xxx 客户端鉴权与参数域</strong>：请求签名错误、Token 过期、租户冻结或资源不存在，除 <code>40102</code>（刷新凭证后重放）与 <code>40904</code>（重新拉取版本号合并）外严禁盲目重试。</li>
    <li><strong>42xxx 频控与配额保护域</strong>：触发租户令牌桶突发上限或日调用配额耗尽，必须读取响应头 <code>Retry-After</code> 并执行退避降速。</li>
    <li><strong>50xxx 云控服务端瞬态域</strong>：控制面过载、索引重建切换或下游 RPC 超时，属于可安全重试错误，写接口须携带 <code>X-Idempotency-Key</code>。</li>
    <li><strong>53xxx 边缘网关通道域</strong>：指向具体工业网关（NG-410 至 NG-520）的离线、隧道断开或固件校验失败异常。</li>
  </ul>

  <h2>二、全量 SDK 核心错误码与重试策略表</h2>
  <table>
    <thead>
      <tr>
        <th>错误码</th>
        <th>错误标识</th>
        <th>HTTP状态</th>
        <th>所属模块</th>
        <th>允许自动重试</th>
        <th>推荐处理与排障动作</th>
      </tr>
    </thead>
    <tbody>
      <tr><td>40001</td><td>InvalidSignature</td><td>401</td><td>nebula-apigw</td><td>否</td><td>核对HMAC-SHA256签名串与客户端NTP时钟偏差(须&lt;300s)</td></tr>
      <tr><td>40102</td><td>TokenExpired</td><td>401</td><td>nebula-iam</td><td>刷新后1次</td><td>调用/v4/auth/refresh换取新JWT后重放原请求</td></tr>
      <tr><td>40305</td><td>TenantFrozen</td><td>403</td><td>nebula-iam</td><td>否</td><td>租户因逾期超30天或合规风控被冻结，联系商务与SRE核查</td></tr>
      <tr><td>40410</td><td>DeviceNotFound</td><td>404</td><td>nebula-ctrl</td><td>否</td><td>核验网关SN与当前Tenant-ID归属关系，确认未解绑或迁区</td></tr>
      <tr><td>40904</td><td>ConfigVersionConflict</td><td>409</td><td>nebula-ctrl</td><td>合并后重试</td><td>乐观锁版本号冲突，重新GET最新revision再执行PATCH</td></tr>
      <tr><td>42901</td><td>QpsBurstExceeded</td><td>429</td><td>nebula-apigw</td><td>是(按退避)</td><td>严格遵循Retry-After响应头并开启SDK令牌桶限速</td></tr>
      <tr><td>42902</td><td>DailyQuotaExhausted</td><td>429</td><td>nebula-apigw</td><td>否(次日重置)</td><td>当日配额耗尽，仅允许降级批处理或申请临时配额扩容</td></tr>
      <tr><td>50011</td><td>ControlPlaneOverload</td><td>503</td><td>nebula-ctrl</td><td>是(最多5次)</td><td>控制面触发自适应过载保护，按Full Jitter指数退避</td></tr>
      <tr><td>50302</td><td>SearchIndexRebuilding</td><td>503</td><td>nebula-search</td><td>是(最多3次)</td><td>索引蓝绿代际切换中，间隔1s-3s后重试检索请求</td></tr>
      <tr><td>50408</td><td>EdgeRpcTimeout</td><td>504</td><td>nebula-ctrl</td><td>是(带幂等键)</td><td>边缘指令15s未回执，携带原X-Idempotency-Key安全重发</td></tr>
      <tr><td>53001</td><td>GatewayOffline</td><td>502</td><td>nebula-ingest</td><td>否(改异步)</td><td>目标NG系列网关离线，改投离线指令队列(最长缓存72h)</td></tr>
      <tr><td>53014</td><td>FirmwareHashMismatch</td><td>422</td><td>nebula-ota</td><td>否</td><td>固件SHA-256摘要或SM2签名不匹配，禁止重试并核查镜像源</td></tr>
    </tbody>
  </table>

  <h2>三、指数退避、全抖动与幂等键实现规范</h2>
  <h3>3.1 Full Jitter 退避参数基线</h3>
  <p>为避免大规模网关重连或控制面抖动引发「惊群重试风暴」，所有官方与自研客户端必须采用带全抖动（Full Jitter）的截断指数退避策略，严禁使用固定间隔死循环重试：</p>
  <ol>
    <li>基础参数基线：<code>base_ms = 200</code>、<code>cap_ms = 15000</code>、<code>max_attempts = 5</code>。</li>
    <li>若响应头包含 <code>Retry-After</code>，以 <code>max(retry_after_ms, jitter_delay_ms)</code> 作为实际等待时长。</li>
    <li>写操作幂等保障：
      <ul>
        <li>所有 <code>POST</code>/<code>PUT</code>/<code>PATCH</code> 控制指令须注入 UUIDv4 格式的 <code>X-Idempotency-Key</code>。</li>
        <li>服务端幂等缓存 TTL 为 24 小时；相同键携带不同请求体将直接返回 <code>40904</code> 拒绝。</li>
      </ul>
    </li>
  </ol>

  <h3>3.2 参考退避实现片段</h3>
  <pre><code class="language-python">import random

def compute_backoff_ms(attempt: int, base_ms: int = 200, cap_ms: int = 15000) -> int:
    # Full Jitter: 在 [0, min(cap, base * 2^attempt)] 内均匀随机取样
    ceiling = min(cap_ms, base_ms * (2 ** max(0, attempt)))
    return random.randint(0, ceiling)
</code></pre>
</body>
</html>
""",
    "mf_html_webhook_retry_spec.html": """<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8" />
  <title>Webhook 事件推送签名验签与死信重试规范</title>
</head>
<body>
  <h1>Webhook 事件推送签名验签与死信重试规范</h1>
  <p>星穹云控平台（NebulaCloud v4.0–v4.3）通过 Webhook 向企业外部工单系统、自建运维中台与 SIEM 安全中心实时推送设备上下线、告警触发、OTA 批次完成及审计高危事件。本规范定义请求头格式、HMAC-SHA256 验签算法、双密钥平滑轮换、重试阶梯以及死信队列（DLQ）重放规则。</p>

  <h2>一、推送请求头与防重放时间窗</h2>
  <p>每一次 Webhook HTTPS POST 推送均强制使用 TLS 1.2 及以上协议，并在 HTTP Header 中附带以下元数据：</p>
  <ul>
    <li><code>X-Nebula-Event-Id</code>：全局唯一事件 ID（如 <code>evt_01J9X7K2M8</code>），消费端须基于该字段实现去重幂等。</li>
    <li><code>X-Nebula-Timestamp</code>：推送发起时的 Unix 秒级时间戳；消费端必须校验与本机 UTC 时间偏差在 <strong>±300 秒</strong>以内，超窗直接拒绝以抵御重放攻击。</li>
    <li><code>X-Nebula-Signature</code>：签名列表，格式为 <code>v1=&lt;hex_hmac&gt;</code>；双密钥轮换宽限期内同时输出主备两段签名（以逗号分隔）。</li>
    <li><code>X-Nebula-Delivery-Attempt</code>：当前投递序号，从 <code>1</code> 开始递增至最大 <code>8</code>。</li>
  </ul>

  <h2>二、HMAC-SHA256 验签规范与双密钥平滑轮换</h2>
  <h3>2.1 签名原文拼接规则</h3>
  <p>签名原文由时间戳、事件 ID 与原始 UTF-8 HTTP 请求体（未经 JSON 反序列化重排）以英文句点连接而成，即 <code>{timestamp}.{event_id}.{raw_body}</code>。消费端严禁使用普通字符串 <code>==</code> 比较摘要，必须使用常数时间比较函数（如 Python <code>hmac.compare_digest</code>）以防止计时侧信道攻击。</p>
  <pre><code class="language-python">import hashlib, hmac

def verify_nebula_webhook(secret: str, ts: str, event_id: str, raw_body: bytes, sig_header: str) -> bool:
    payload = f"{ts}.{event_id}.".encode("utf-8") + raw_body
    expected = hmac.new(secret.encode("utf-8"), payload, hashlib.sha256).hexdigest()
    candidates = [item.split("=", 1)[1].strip() for item in sig_header.split(",") if item.strip().startswith("v1=")]
    return any(hmac.compare_digest(expected, cand) for cand in candidates)
</code></pre>

  <h3>2.2 双密钥 48 小时零停机轮换</h3>
  <p>在管理台触发 Webhook Signing Secret 轮换后，旧密钥自动进入 <strong>48 小时双签宽限期</strong>：云控推送器同时使用新旧两个密钥计算 <code>v1=</code> 摘要并写入 <code>X-Nebula-Signature</code>，待客户消费端完成配置更新并确认全部使用新密钥验签通过后，旧密钥于第 48 小时自动失效销毁。</p>

  <h2>三、重试退避阶梯与死信队列（DLQ）策略</h2>
  <p>消费端必须在 <strong>5 秒</strong>内返回 HTTP <code>200</code>–<code>299</code> 状态码（推荐先入本地队列再异步处理）；任意超时、网络重置或非 2xx 响应均触发指数阶梯重试，总计 8 次投递跨越约 10 小时 21 分钟。</p>
  <table>
    <thead>
      <tr>
        <th>投递序号</th>
        <th>距上次失败间隔</th>
        <th>累计耗时</th>
        <th>超时阈值</th>
        <th>失败后流转动作</th>
      </tr>
    </thead>
    <tbody>
      <tr><td>第1次</td><td>0秒(实时触发)</td><td>0秒</td><td>5秒</td><td>记录错误码，排入第2次重试</td></tr>
      <tr><td>第2次</td><td>15秒</td><td>15秒</td><td>5秒</td><td>排入第3次重试</td></tr>
      <tr><td>第3次</td><td>60秒</td><td>1分15秒</td><td>5秒</td><td>排入第4次重试</td></tr>
      <tr><td>第4次</td><td>5分钟</td><td>6分15秒</td><td>5秒</td><td>排入第5次重试</td></tr>
      <tr><td>第5次</td><td>15分钟</td><td>21分15秒</td><td>5秒</td><td>发送通道异常预警邮件</td></tr>
      <tr><td>第6次</td><td>1小时</td><td>1时21分</td><td>5秒</td><td>排入第7次重试</td></tr>
      <tr><td>第7次</td><td>3小时</td><td>4时21分</td><td>5秒</td><td>排入第8次终审重试</td></tr>
      <tr><td>第8次</td><td>6小时</td><td>10时21分</td><td>5秒</td><td>转入死信队列(DLQ)保留14天</td></tr>
      <tr><td>熔断保护</td><td>连续50次失败</td><td>动态触发</td><td>暂停15分钟</td><td>触发webhook.endpoint.circuit_open告警</td></tr>
    </tbody>
  </table>

  <h2>四、消费端常见排障与安全约束</h2>
  <ul>
    <li><strong>禁止跟随重定向</strong>：推送器显式禁用 HTTP <code>301</code>/<code>302</code>/<code>307</code> 自动重定向，避免签名与敏感业务负载泄露至非预期目标。</li>
    <li><strong>响应体截断上限</strong>：消费端返回的确认响应体不得超过 64 KB，超出部分将被截断丢弃。</li>
    <li><strong>死信队列批量重放</strong>：
      <ol>
        <li>DLQ 中的失败事件默认保留 <strong>14 个自然日</strong>，支持在管理台按事件类型或时间窗口勾选重放。</li>
        <li>重放事件沿用原始 <code>X-Nebula-Event-Id</code> 但刷新 <code>X-Nebula-Timestamp</code> 与签名，消费端须依赖事件 ID 幂等去重。</li>
      </ol>
    </li>
  </ul>
</body>
</html>
""",
    "mf_html_quota_rate_limits.html": """<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8" />
  <title>租户 API 频控配额、突发桶与超限降级说明</title>
</head>
<body>
  <h1>租户 API 频控配额、突发桶与超限降级说明</h1>
  <p>为保障多租户共享与专属集群在高并发突发场景下的稳定性，星穹云控平台 OpenAPI 网关（nebula-apigw）与边缘采集层（nebula-ingest）采用「全局 WAF → 租户令牌桶 → API Key 并发槽 → 下游模块熔断」四层频控架构。本说明列出各订阅版本配额基线、突发桶（Burst）规则及超限降级指引。</p>

  <h2>一、多层令牌桶限流架构</h2>
  <ol>
    <li><strong>第一层（全局边缘 WAF）</strong>：按源 IP 与 TLS 指纹拦截恶意扫描与超额 DDoS 流量，单 IP 默认硬上限 2,000 QPS。</li>
    <li><strong>第二层（租户级分布式令牌桶）</strong>：基于 Redis Lua 原子脚本维护稳态速率（QPS）与突发容量（Burst），允许短时毛刺平滑吸收而不立刻报 429。</li>
    <li><strong>第三层（API Key 并发槽）</strong>：单个 API Key 默认最多占用所属租户总配额的 60%，防止单一自动化脚本饿死同租户下其他核心业务。</li>
    <li><strong>第四层（下游服务保护）</strong>：当 PostgreSQL 连接池使用率超过 85% 或 ES 检索队列积压超 500 时，按租户 SLA 等级优先保障金融政企版与专属版核心写链路。</li>
  </ol>

  <h2>二、订阅等级频控配额与突发桶基线表</h2>
  <table>
    <thead>
      <tr>
        <th>接口分类与订阅版本</th>
        <th>稳态速率(QPS)</th>
        <th>突发桶(Burst)</th>
        <th>日调用上限</th>
        <th>并发连接槽</th>
        <th>超限处理行为</th>
      </tr>
    </thead>
    <tbody>
      <tr><td>标准企业版-控制面写接口</td><td>30</td><td>90</td><td>500,000</td><td>20</td><td>返回42901+Retry-After</td></tr>
      <tr><td>金融政企版-控制面写接口</td><td>120</td><td>360</td><td>3,000,000</td><td>80</td><td>返回42901+优先排队2s</td></tr>
      <tr><td>两地三中心版-控制面写接口</td><td>300</td><td>900</td><td>10,000,000</td><td>200</td><td>独立配额池不共享争抢</td></tr>
      <tr><td>标准企业版-混合检索查询</td><td>20</td><td>60</td><td>300,000</td><td>15</td><td>返回42901并建议缓存热查询</td></tr>
      <tr><td>金融政企版-混合检索查询</td><td>80</td><td>240</td><td>2,000,000</td><td>60</td><td>自动降级关闭重排保留BM25+向量</td></tr>
      <tr><td>两地三中心版-混合检索查询</td><td>200</td><td>600</td><td>6,000,000</td><td>150</td><td>专属检索节点隔离执行</td></tr>
      <tr><td>边缘遥测批量上报(单批次500条)</td><td>150</td><td>450</td><td>8,000,000</td><td>120</td><td>网关本地NVMe/eMMC缓存续传</td></tr>
      <tr><td>OTA固件批次下发任务</td><td>5</td><td>15</td><td>2,000</td><td>5</td><td>按网关分组串行编排防带宽打满</td></tr>
      <tr><td>管理台异步报表导出</td><td>2</td><td>4</td><td>200</td><td>2</td><td>超限进入异步队列排队执行</td></tr>
      <tr><td>审计日志SIEM批量拉取</td><td>10</td><td>30</td><td>100,000</td><td>10</td><td>推荐使用Syslog/Kafka主动推流</td></tr>
    </tbody>
  </table>

  <h2>三、超限响应头与客户端优雅降级规范</h2>
  <h3>3.1 标准频控响应头与 429 报文</h3>
  <p>每次 API 响应（含正常 200 与超限 429）均透传四个频控观测头：<code>X-RateLimit-Limit</code>（当前窗口稳态上限）、<code>X-RateLimit-Remaining</code>（桶内剩余令牌）、<code>X-RateLimit-Reset</code>（桶回满的 Unix 秒级时间戳）以及超限时必带的 <code>Retry-After</code>（建议等待秒数）。</p>
  <pre><code class="language-json">{
  "code": 42901,
  "message": "Tenant rate limit exceeded for route /v4/search/hybrid",
  "request_id": "req_01J9Y2A9F0",
  "retryable": true,
  "retry_after_seconds": 3,
  "quota_scope": "tenant:ent-mfg-0042"
}
</code></pre>

  <h3>3.2 推荐客户端降级策略</h3>
  <ul>
    <li><strong>批量合并写入</strong>：单条遥测上报改为每 5 秒或每 500 条打包一次 <code>/v4/ingest/batch</code>，可将控制面 QPS 消耗降低 95% 以上。</li>
    <li><strong>边缘本地降采样</strong>：NG-420 Pro 与 NG-510 在收到 <code>42901</code> 持续超过 60 秒时，自动启用边缘规则引擎将非告警类高频传感器采样从 1Hz 降至 0.2Hz，并将明细暂存本地缓存。</li>
    <li><strong>临时配额扩容</strong>：大促或迁移割接前 24 小时可申请最长 72 小时的 2 倍临时突发配额包，审批通过后无需重启客户端即时生效。</li>
  </ul>
</body>
</html>
""",
    "mf_html_console_audit_events.html": """<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8" />
  <title>管理台审计事件类型字典与 SIEM 投递格式</title>
</head>
<body>
  <h1>管理台审计事件类型字典与 SIEM 投递格式</h1>
  <p>星穹云控平台（NebulaCloud v4.0–v4.3）审计子系统全量记录租户控制台操作、OpenAPI 写调用、RBAC 权限变更、密钥轮换、网关远程维护会话及容灾切换动作，满足等保三级（MLPS 2.0）与金融行业不可篡改留痕合规要求。</p>

  <h2>一、审计采集范围与不可篡改留存策略</h2>
  <ul>
    <li><strong>标准企业版</strong>：审计事件热存 180 天（支持管理台毫秒级检索），冷归档至对象存储留存 3 年。</li>
    <li><strong>金融政企版与等保三级合规包</strong>：强制开启对象存储 WORM（Write-Once-Read-Many）不可篡改锁定 180 天，冷归档留存延长至 <strong>5 年</strong>，并按小时生成 SHA-256 哈希链摘要供第三方司法与合规验真。</li>
    <li><strong>脱敏与隐私红线</strong>：审计载荷自动掩码所有 Bearer Token、API Secret、数据库口令及 Webhook 签名密钥，仅记录密钥指纹前 8 位（<code>key_fingerprint</code>）。</li>
  </ul>

  <h2>二、核心审计事件类型字典表</h2>
  <table>
    <thead>
      <tr>
        <th>事件类型(event_type)</th>
        <th>归属模块</th>
        <th>风险等级</th>
        <th>必选核心字段</th>
        <th>实时安全告警</th>
        <th>等保合规映射</th>
      </tr>
    </thead>
    <tbody>
      <tr><td>iam.user.login_failed</td><td>nebula-iam</td><td>中危</td><td>actor_id, src_ip, reason</td><td>5分钟超5次触发</td><td>身份鉴别-防暴力破解</td></tr>
      <tr><td>iam.role.policy_updated</td><td>nebula-iam</td><td>高危</td><td>role_id, diff_before, diff_after</td><td>立即告警</td><td>访问控制-权限变更留痕</td></tr>
      <tr><td>iam.apikey.rotated</td><td>nebula-iam</td><td>高危</td><td>key_id, old_fp, new_fp, grace_h</td><td>通知安全管理员</td><td>密钥生命周期管理</td></tr>
      <tr><td>iam.mfa.disabled</td><td>nebula-iam</td><td>危急</td><td>target_user, approver_id</td><td>立即电话告警</td><td>强双因素认证保护</td></tr>
      <tr><td>device.firmware.rollback</td><td>nebula-ota</td><td>高危</td><td>batch_id, from_ver, to_ver, count</td><td>立即告警</td><td>边缘变更可追溯</td></tr>
      <tr><td>device.ssh.session_opened</td><td>nebula-ctrl</td><td>危急</td><td>device_sn, operator, ticket_id</td><td>立即告警+录屏</td><td>特权运维审计</td></tr>
      <tr><td>device.config.pushed</td><td>nebula-ctrl</td><td>中危</td><td>device_sn, revision, checksum</td><td>高危参数触发</td><td>配置基线一致性</td></tr>
      <tr><td>tenant.quota.override</td><td>nebula-apigw</td><td>中危</td><td>tenant_id, route, ttl_hours</td><td>通知SRE队列</td><td>资源配额治理</td></tr>
      <tr><td>webhook.secret.rotated</td><td>nebula-alert</td><td>高危</td><td>endpoint_id, grace_window_h</td><td>立即告警</td><td>外部集成凭据轮换</td></tr>
      <tr><td>audit.export.downloaded</td><td>nebula-iam</td><td>高危</td><td>export_range, row_count, sha256</td><td>立即告警</td><td>敏感日志外发监控</td></tr>
      <tr><td>dr.failover.triggered</td><td>nebula-ctrl</td><td>危急</td><td>from_az, to_az, ic_user, rto_s</td><td>全员作战通告</td><td>灾难恢复演练留痕</td></tr>
      <tr><td>billing.adjustment.approved</td><td>nebula-billing</td><td>高危</td><td>ticket_id, amount_cny, approver</td><td>通知财务审计</td><td>账务调账双人复核</td></tr>
    </tbody>
  </table>

  <h2>三、SIEM 外部投递协议与标准 JSON 信封格式</h2>
  <h3>3.1 支持的 SIEM 集成通道</h3>
  <ol>
    <li><strong>Syslog over TLS（RFC 5424）</strong>：支持 CEF 扩展格式，强制双向 mTLS 证书校验，端到端延迟小于 3 秒。</li>
    <li><strong>Splunk HEC / OpenSearch Sink</strong>：支持批量压缩 JSON 推送（单批 200 条或 5 秒刷新），失败自动退避并本地缓存 24 小时。</li>
    <li><strong>Kafka SASL_SSL / S3 Parquet 归档</strong>：面向日均审计量超 500 万条的大型政企租户，按 <code>dt=YYYY-MM-DD/hr=HH</code> 分区落地。</li>
  </ol>

  <h3>3.2 标准审计事件 JSON 信封样例</h3>
  <pre><code class="language-json">{
  "schema_version": "audit.v2",
  "event_id": "aud_01J9Z4P8R2",
  "event_type": "device.ssh.session_opened",
  "occurred_at": "2026-08-18T06:14:22Z",
  "tenant_id": "ent-energy-0019",
  "severity": "CRITICAL",
  "actor": {
    "user_id": "u_sre_108",
    "auth_method": "oidc+webauthn",
    "src_ip": "10.240.18.66"
  },
  "target": {
    "resource_type": "gateway",
    "device_sn": "NG520-202604-08812",
    "firmware_version": "v4.3.1"
  },
  "context": {
    "ticket_id": "CHG-20260818-041",
    "session_recording_uri": "s3://nebula-audit-worm/rec/aud_01J9Z4P8R2.cast.enc",
    "hash_chain_prev": "7f3c9b12a0e4"
  }
}
</code></pre>
</body>
</html>
""",
}


def build_htmls(out_dir: pathlib.Path) -> list[pathlib.Path]:
    created: list[pathlib.Path] = []
    for filename, content in HTML_FILES.items():
        out_path = out_dir / filename
        out_path.write_text(content.replace("\r\n", "\n"), encoding="utf-8", newline="\n")
        created.append(out_path)
    return created


def generate_all(out_dir: pathlib.Path, *, kinds: set[str] | None = None) -> list[pathlib.Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    selected = kinds or {"pdf", "docx", "html"}
    created: list[pathlib.Path] = []
    if "pdf" in selected:
        created.extend(build_pdfs(out_dir))
    if "docx" in selected:
        created.extend(build_docxs(out_dir))
    if "html" in selected:
        created.extend(build_htmls(out_dir))
    return created


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="确定性生成 hard-distractor-v1 原生多格式语料（4 PDF + 4 DOCX + 4 HTML）"
    )
    parser.add_argument(
        "--output-dir",
        type=pathlib.Path,
        default=DEFAULT_OUT_DIR,
        help="输出目录（默认 eval/corpus_hard）",
    )
    parser.add_argument(
        "--only",
        type=str,
        default="pdf,docx,html",
        help="逗号分隔生成类型（默认 pdf,docx,html）",
    )
    args = parser.parse_args(argv)
    kinds = {item.strip().lower() for item in args.only.split(",") if item.strip()}
    created = generate_all(args.output_dir, kinds=kinds)
    for path in created:
        print(f"已生成 {path.name} ({path.stat().st_size} bytes)")
    print(f"共生成 {len(created)} 份多格式语料至 {args.output_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
