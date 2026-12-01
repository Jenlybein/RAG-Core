"""hard-distractor-v1 v2 升级 Step 1：30 篇高干扰同域文档与三跳桥接语料离线验收测试。"""

from __future__ import annotations

import re
from pathlib import Path

from app.eval.dataset import compute_corpus_hash, derive_heading_spans, load_corpus
from app.utils.markdown_splitter import MarkdownStructuredSplitter
from scripts.eval_refs import check_frozen

REPO_ROOT = Path(__file__).resolve().parents[1]
CORPUS_HARD_DIR = REPO_ROOT / "eval" / "corpus_hard"

EXPECTED_GROUP_A_MF_DISTRACTORS: tuple[str, ...] = (
    "dist_mf_warranty_partner_oem.md",
    "dist_mf_acceptance_outdoor_pole.md",
    "dist_mf_sla_smb_edition.md",
    "dist_mf_escalation_dev_sandbox.md",
    "dist_mf_onboarding_saas_lite.md",
    "dist_mf_change_window_nonprod.md",
    "dist_mf_billing_partner_rebate.md",
    "dist_mf_security_code_scan_sop.md",
    "dist_mf_sdk_v3_legacy_errors.md",
    "dist_mf_webhook_v1_md5_spec.md",
    "dist_mf_quota_edge_local_api.md",
    "dist_mf_audit_v1_syslog_legacy.md",
)

EXPECTED_GROUP_B_LONG_DISTRACTORS: tuple[str, ...] = (
    "dist_long_deploy_single_node.md",
    "dist_long_network_v3_ospf.md",
    "dist_long_storage_v3_sqlite_cold.md",
    "dist_long_observability_v3_graphite.md",
    "dist_long_alert_l1_triage_faq.md",
    "dist_long_apigw_v3_basic_auth.md",
    "dist_long_iam_v3_local_users.md",
    "dist_long_edge_upgrade_usb_offline.md",
    "dist_long_dr_single_az_cold_standby.md",
    "dist_long_perf_small_tenant_profile.md",
    "dist_long_k8s_helm_v3_manual_ops.md",
    "dist_long_compliance_iso27001_draft.md",
)

EXPECTED_SOFT_LEGACY_FILES: tuple[str, ...] = (
    "dist_soft_legacy_refund_sop.md",
    "dist_soft_legacy_sla_handbook.md",
    "dist_soft_legacy_change_guide.md",
)

EXPECTED_BRIDGE_FILES: tuple[str, ...] = (
    "dist_bridge_customer_tier_map.md",
    "dist_bridge_batch_recall_2025.md",
    "dist_bridge_region_compliance_matrix.md",
)

EXPECTED_GROUP_C_FILES: tuple[str, ...] = (
    *EXPECTED_SOFT_LEGACY_FILES,
    *EXPECTED_BRIDGE_FILES,
)

EXPECTED_V2_DISTRACTOR_FILES: frozenset[str] = frozenset(
    (
        *EXPECTED_GROUP_A_MF_DISTRACTORS,
        *EXPECTED_GROUP_B_LONG_DISTRACTORS,
        *EXPECTED_GROUP_C_FILES,
    )
)

EXPECTED_V2_DISTRACTOR_STEMS: frozenset[str] = frozenset(
    Path(name).stem for name in EXPECTED_V2_DISTRACTOR_FILES
)

_EMPTY_HEADING_RE = re.compile(r"^\s{0,3}#{1,6}\s*$")
_H1_RE = re.compile(r"^#\s+.+", re.MULTILINE)
_H2_RE = re.compile(r"^##\s+.+", re.MULTILINE)
_H3_RE = re.compile(r"^###\s+.+", re.MULTILINE)
_CJK_RE = re.compile(r"[\u4e00-\u9fff]")


def test_v2_corpus_has_exact_30_dist_files_and_114_total_files_without_collisions() -> None:
    """eval/corpus_hard 下必须严格包含 30 篇 dist_*.md，总文件数 114 且零 stem 冲突。"""
    assert len(EXPECTED_V2_DISTRACTOR_FILES) == 30
    assert CORPUS_HARD_DIR.is_dir(), f"语料目录不存在: {CORPUS_HARD_DIR}"

    all_files = sorted(p for p in CORPUS_HARD_DIR.iterdir() if p.is_file())
    assert len(all_files) == 114, f"eval/corpus_hard 总文件数应为 114，实际 {len(all_files)}"

    actual_dist = {p.name for p in all_files if p.name.startswith("dist_")}
    assert actual_dist == EXPECTED_V2_DISTRACTOR_FILES

    stems = [p.stem for p in all_files]
    assert len(stems) == len(set(stems)), "eval/corpus_hard 存在同 stem 文件名冲突"

    corpus_first = load_corpus(CORPUS_HARD_DIR)
    corpus_second = load_corpus(CORPUS_HARD_DIR)
    assert len(corpus_first) == 114
    assert EXPECTED_V2_DISTRACTOR_STEMS.issubset(corpus_first.keys())
    h1 = compute_corpus_hash(corpus_first)
    assert h1 == compute_corpus_hash(corpus_second)
    assert len(h1) == 12


def test_v2_distractor_docs_meet_length_lf_headings_spans_and_splitter_requirements() -> None:
    """30 篇新增文档须全部为 LF 换行、1400-2800 汉字、完整标题层次、合法 span 与结构化切块。"""
    corpus = load_corpus(CORPUS_HARD_DIR)

    for filename in sorted(EXPECTED_V2_DISTRACTOR_FILES):
        path = CORPUS_HARD_DIR / filename
        raw = path.read_bytes()
        assert b"\r" not in raw, f"{filename} 必须使用 LF 换行符"

        stem = path.stem
        text = corpus[stem]
        cjk_count = len(_CJK_RE.findall(text))
        assert 1400 <= cjk_count <= 2800, (
            f"{filename}: 汉字数应在 1400–2800 之间，实际 {cjk_count}（总字符 {len(text)}）"
        )

        assert _H1_RE.search(text), f"{filename}: 缺少 # 一级标题"
        assert len(_H2_RE.findall(text)) >= 3, f"{filename}: 至少应包含 3 个 ## 二级标题"
        assert len(_H3_RE.findall(text)) >= 2, f"{filename}: 至少应包含 2 个 ### 三级标题"

        for lineno, line in enumerate(text.splitlines(), start=1):
            assert not _EMPTY_HEADING_RE.match(line), f"{filename}:{lineno} 存在空标题"

        spans = derive_heading_spans(text)
        assert len(spans) >= 4, f"{filename}: derive_heading_spans 数量不足 ({len(spans)})"
        for heading_path, span in spans.items():
            assert heading_path.strip(), f"{filename}: 存在空白 heading_path"
            assert 0 <= span.start < span.end <= len(text), f"{filename}: 区间越界 {heading_path}"

        splitter = MarkdownStructuredSplitter(document_id=stem)
        pieces = splitter.split(text)
        assert len(pieces) >= 3, f"{filename}: 结构化切块数量不足 ({len(pieces)})"
        for piece in pieces:
            assert piece.text.strip(), f"{filename}: 存在空白切片"
            assert str(piece.metadata.get("heading_path") or "").strip(), (
                f"{filename}: 切片缺少 heading_path"
            )
            assert str(piece.metadata.get("section_id") or "").strip(), (
                f"{filename}: 切片缺少 section_id"
            )


def test_soft_legacy_traps_hide_deprecation_from_h1_title_but_retain_body_notice() -> None:
    """3 篇软弃用陷阱文档的 H1 标题严禁出现「已废止」，但正文须包含 2025 现行口径替代提示。"""
    expected_h1_titles = {
        "dist_soft_legacy_refund_sop.md": "# 星穹售后退换货客服标准作业指引（内部操作手册）",
        "dist_soft_legacy_sla_handbook.md": "# 星穹云控服务可用性保障与客户赔付操作手册",
        "dist_soft_legacy_change_guide.md": "# 星穹运维团队生产发布排期与应急变更执行指南",
    }
    for filename, expected_h1 in expected_h1_titles.items():
        text = (CORPUS_HARD_DIR / filename).read_text(encoding="utf-8")
        first_h1 = next(line.strip() for line in text.splitlines() if line.startswith("# "))
        assert first_h1 == expected_h1, f"{filename}: H1 标题不匹配 ({first_h1!r})"
        assert "已废止" not in first_h1, f"{filename}: H1 标题不应暴露「已废止」"
        assert "2025" in text, f"{filename}: 正文须包含 2025 现行规则切换/适用说明"


def test_three_hop_bridge_docs_expose_required_entity_links_without_hop3_numeric_leaks() -> None:
    """3 篇三跳桥接文档须覆盖全部项目/批次/治理轨道映射，且不直接泄露第三跳最终数值。"""
    customer_map = (CORPUS_HARD_DIR / "dist_bridge_customer_tier_map.md").read_text(
        encoding="utf-8"
    )
    for token in (
        "PRJ-EAST-GRID-07",
        "PRJ-SOUTH-CHEM-12",
        "PRJ-NORTH-FIN-03",
        "PRJ-WEST-MINE-19",
        "PRJ-AUTO-MES-09",
        "BATCH-2025Q2-PRO",
        "CONTRACT-GOV-SLA-2025",
        "pol_sla_gov_edition",
        "INC-2025-01",
        "NG-420 Pro",
        "BATCH-2025Q1-HW43",
        "INC-2025-08",
        "INC-2025-04",
        "NG-520",
        "PKG-MLPS3-2025",
        "pol_security_audit_addendum",
        "mf_html_console_audit_events",
        "INC-2025-05",
        "NG-410",
        "BATCH-2022Q4-410",
        "INC-2025-07",
        "NG-510",
        "INC-2025-06",
        "INC-2025-09",
    ):
        assert token in customer_map, f"dist_bridge_customer_tier_map 缺少桥接锚点 {token}"

    batch_recall = (CORPUS_HARD_DIR / "dist_bridge_batch_recall_2025.md").read_text(
        encoding="utf-8"
    )
    for token in (
        "BATCH-2025Q1-HW43",
        "NG-E4304",
        "NG-E4307",
        "CAB-2025-04",
        "CAB-2025-08",
        "mf_pdf_hardware_warranty",
        "BATCH-2025Q2-PRO",
        "mf_pdf_datacenter_acceptance",
        "CAB-2025-01",
        "BATCH-2022Q4-410",
        "v3.4 LTS",
        "INC-2025-07",
        "CAB-2025-07",
        "pol_refund_exceptions",
        "BATCH-2025Q3-CORE",
        "INC-2025-05",
        "CAB-2025-05",
        "pol_sla_amendment_2025",
    ):
        assert token in batch_recall, f"dist_bridge_batch_recall_2025 缺少桥接锚点 {token}"

    region_matrix = (CORPUS_HARD_DIR / "dist_bridge_region_compliance_matrix.md").read_text(
        encoding="utf-8"
    )
    for token in (
        "TRK-FIN-01",
        "TRK-GOV-02",
        "TRK-IND-03",
        "TRK-TEN-04",
        "PKG-MLPS3-2025",
        "pol_security_audit_addendum",
        "mf_docx_security_penetration_sop",
        "mf_html_console_audit_events",
        "CONTRACT-GOV-SLA-2025",
        "pol_sla_gov_edition",
        "pol_change_exceptions",
        "pol_billing_exceptions",
        "INC-2025-02",
        "INC-2025-08",
        "CAB-2025-02",
        "POL-CHG-2025-A1",
        "pol_change_amendment_2025",
        "INC-2025-09",
        "CAB-2025-09",
        "pol_billing_amendment_2025",
        "pol_refund_amendment_2025",
    ):
        assert token in region_matrix, f"dist_bridge_region_compliance_matrix 缺少桥接锚点 {token}"

    # 桥接文档严禁直接泄露第三跳核心数值，迫使多跳检索真正追踪目标政策/CAB/多格式文档
    forbidden_hop3_leaks = (
        "99.995%",
        "2.16 分钟",
        "1500",
        "180 秒",
        "45 分钟",
        "2% → 10% → 30% → 100%",
        "-11.0 dBm",
        "T+45",
        "365 天",
        "15% 补偿",
    )
    for fname, content in (
        ("dist_bridge_customer_tier_map.md", customer_map),
        ("dist_bridge_batch_recall_2025.md", batch_recall),
        ("dist_bridge_region_compliance_matrix.md", region_matrix),
    ):
        for leak in forbidden_hop3_leaks:
            assert leak not in content, f"{fname} 不应直接泄露第三跳终值 {leak!r}"


def test_golden_v1_frozen_assets_untouched_after_v2_corpus_expansion() -> None:
    """新增 30 篇 v2 干扰语料不得影响 golden-v1 冻结资产守卫。"""
    result = check_frozen(root=REPO_ROOT)
    assert result.ok, (
        f"冻结资产发生变化: missing={result.missing}, "
        f"changed={result.changed}, extra={result.extra}"
    )
