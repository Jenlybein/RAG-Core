"""Ticket #258 hard-distractor-v1 题库、Suite R 用例集、独立资产守卫与多数据集验收测试。"""

from __future__ import annotations

import importlib
import json
import re
from collections import Counter
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
import pytest

from app.core.config import settings
from app.core.passwords import hash_password
from app.core.runtime_settings_cache import reset_settings_cache, set_settings_cache
from app.db.session_factory import set_async_session_factory
from app.eval.dataset import (
    compute_corpus_hash,
    load_corpus,
    load_dataset,
    validate_dataset,
)
from app.eval.integrity import (
    check_hard_assets,
    collect_hard_assets,
    compute_asset_sha256,
    render_hard_assets_manifest,
)
from app.eval.registry import get_builtin_dataset, list_builtin_datasets
from app.eval.suite_r import (
    evaluate_citation_traceability,
    load_suite_r_cases,
    run_suite_r,
)
from app.models.account import Account
from app.models.eval_dataset import EvalDataset
from app.models.eval_run import EvalRun
from app.services import eval_dispatch, runtime_settings
from app.services.query_content import has_no_content
from scripts.eval_refs import check_frozen
from tests.fake_db import AsyncRecordingSession, RecordingSession, override_all_db

REPO_ROOT = Path(__file__).resolve().parents[1]
CORPUS_HARD_DIR = REPO_ROOT / "eval" / "corpus_hard"
QUESTIONS_HARD_PATH = REPO_ROOT / "eval" / "questions_hard.json"
SUITE_R_HARD_PATH = REPO_ROOT / "eval" / "suite_r_hard.json"
HARD_MANIFEST_PATH = REPO_ROOT / "eval" / "hard-assets.sha256.json"

EXPECTED_MULTIFORMAT_STEMS: frozenset[str] = frozenset(
    {
        # 4 PDF
        "mf_pdf_hardware_warranty",
        "mf_pdf_datacenter_acceptance",
        "mf_pdf_enterprise_sla_contract",
        "mf_pdf_incident_escalation_matrix",
        # 4 DOCX
        "mf_docx_onboarding_checklist",
        "mf_docx_change_window_policy",
        "mf_docx_billing_reconciliation",
        "mf_docx_security_penetration_sop",
        # 4 HTML
        "mf_html_sdk_error_catalog",
        "mf_html_webhook_retry_spec",
        "mf_html_quota_rate_limits",
        "mf_html_console_audit_events",
    }
)

EXPECTED_LONG_STEMS: frozenset[str] = frozenset(
    {
        "long_alert_runbook",
        "long_api_gateway_ref",
        "long_compliance_baseline",
        "long_deploy_cluster",
        "long_dr_failover_plan",
        "long_edge_upgrade_sop",
        "long_iam_rbac_guide",
        "long_k8s_operator_ops",
        "long_network_ha",
        "long_observability_metrics",
        "long_perf_tuning_manual",
        "long_storage_backup",
    }
)

ORIGINAL_REWRITE_TYPES: frozenset[str] = frozenset(
    {
        "colloquial",
        "jargon_cross_lang",
        "symptom_to_term",
        "noisy_context",
        "implicit_constraint",
    }
)

HARDENED_REWRITE_TYPES: frozenset[str] = frozenset(
    {
        "negation_exclusion",
        "noisy_ticket_flood",
        "slang_to_term",
        "dev_shorthand",
    }
)

REWRITE_TYPES: frozenset[str] = ORIGINAL_REWRITE_TYPES | HARDENED_REWRITE_TYPES

_NEGATION_EXCLUSION_RE = re.compile(r"不要看|不是|排除|别查|别拿|并非")

FORBIDDEN_SLANG_TERMS: tuple[str, ...] = (
    "Prometheus",
    "TSDB",
    "Head Series",
    "活跃时间序列",
    "OOM",
    "Raft",
    "脑裂",
    "Fencing",
    "Witness",
    "NTS",
    "PTP",
    "NTP",
    "JWT",
    "TTL",
    "WireGuard",
    "MTU",
    "MSS",
    "Clamping",
    "PostgreSQL",
    "PG16",
    "MVCC",
    "PgBouncer",
    "Autovacuum",
    "fillfactor",
    "CAB-2025-",
)

DECOMPOSE_TYPES: frozenset[str] = frozenset(
    {
        "cross_doc_compound",
        "multi_entity_compare",
        "multi_symptom_triage",
        "cross_doc_policy_chain",
    }
)

FORBIDDEN_TRAP_GIVEAWAYS: tuple[str, ...] = (
    "现行生效",
    "现行政策",
    "现行规范",
    "现行版",
    "现行规则",
    "2025现行",
    "2025 现行",
    "2025版",
    "2025 版",
)

FORBIDDEN_REWRITE_RAW_IDENTIFIERS: tuple[str, ...] = (
    "Full Jitter",
    "base_ms",
    "cap_ms",
    "KEDA",
    "scaleDown",
    "stabilizationWindowSeconds",
    "PodDeletionCost",
    "RFC 5424",
    "Splunk HEC",
    "Secure Boot",
    "JTAG",
    "WHERE tenant_id",
    "WORM",
    "HMAC-SHA256",
    "GW-40102",
    "53014",
    "NG-E4304",
    "pg_rewind",
    "wal_log_hints",
    "data_checksums",
    "pgbackrest",
    "PersistentKeepalive",
    "traceparent",
    "Break-Glass",
    "prometheus_tsdb_head_series",
    "fencing_lease_ms",
    "min-replicas-to-write",
    "NG-E5202",
    "OTA-5012",
)

_FILENAME_LEAK_RE = re.compile(
    r"\b(?:dist_|hw_|rel_|inc_|min_cab_|pol_|long_|mf_pdf_|mf_docx_|mf_html_)[a-z0-9_]+\b"
    r"|\.(?:md|pdf|docx|html)\b",
    re.IGNORECASE,
)


def test_hard_assets_integrity_guard_passes_and_detects_tampering(tmp_path: Path) -> None:
    """独立资产守卫对文本走 LF 归一化哈希、对二进制走原始字节哈希，并精准检出篡改/缺失/多余文件。"""
    corpus_dir = tmp_path / "eval" / "corpus_hard"
    corpus_dir.mkdir(parents=True)
    md_path = corpus_dir / "doc_a.md"
    md_path.write_bytes(b"# Title\r\n\r\nBody line\r\n")
    pdf_path = corpus_dir / "doc_b.pdf"
    binary_bytes = b"%PDF-1.4\r\n\x00\x01\r\n%%EOF"
    pdf_path.write_bytes(binary_bytes)
    q_path = tmp_path / "eval" / "questions_hard.json"
    q_path.write_text('{"k": 5, "questions": []}\n', encoding="utf-8")
    sr_path = tmp_path / "eval" / "suite_r_hard.json"
    sr_path.write_text('{"questions": []}\n', encoding="utf-8")

    lf_copy = tmp_path / "doc_a_lf.md"
    lf_copy.write_bytes(b"# Title\n\nBody line\n")
    assert compute_asset_sha256(md_path) == compute_asset_sha256(lf_copy)

    raw_pdf_copy = tmp_path / "doc_b_lf.pdf"
    raw_pdf_copy.write_bytes(binary_bytes.replace(b"\r\n", b"\n"))
    assert compute_asset_sha256(pdf_path) != compute_asset_sha256(raw_pdf_copy)

    manifest = render_hard_assets_manifest(root=tmp_path)
    manifest_path = tmp_path / "eval" / "hard-assets.sha256.json"
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    assert len(collect_hard_assets(root=tmp_path)) == 4

    ok_res = check_hard_assets(root=tmp_path, manifest_path=manifest_path)
    assert ok_res.ok is True
    assert ok_res.checked == 4
    assert ok_res.missing == ()
    assert ok_res.changed == ()
    assert ok_res.extra == ()

    md_path.write_bytes(b"# Title\n\nTampered!\n")
    pdf_path.unlink()
    (corpus_dir / "rogue.md").write_text("# Rogue\n", encoding="utf-8")

    bad_res = check_hard_assets(root=tmp_path, manifest_path=manifest_path)
    assert bad_res.ok is False
    assert "eval/corpus_hard/doc_a.md" in bad_res.changed
    assert "eval/corpus_hard/doc_b.pdf" in bad_res.missing
    assert "eval/corpus_hard/rogue.md" in bad_res.extra


def test_questions_hard_structure_distribution_calibration_and_coverage() -> None:
    """校验 v3 137 题精确配比（含改写特攻分层升级）、0 error/warning 校验、anti-leakage/anti-giveaway 守卫与全量多格式及长文档覆盖。"""
    assert QUESTIONS_HARD_PATH.is_file(), f"缺少题库文件: {QUESTIONS_HARD_PATH}"
    payload = json.loads(QUESTIONS_HARD_PATH.read_text(encoding="utf-8"))
    corpus = load_corpus(CORPUS_HARD_DIR)
    expected_hash = compute_corpus_hash(corpus)

    assert payload["k"] == 5
    assert payload.get("version") == "v3"
    assert payload.get("corpus_hash") == expected_hash

    report = validate_dataset(payload, corpus)
    assert report.ok, f"validate_dataset 失败: {report.problems}"
    assert report.warnings == [], f"validate_dataset 存在告警: {report.warnings}"

    dataset = load_dataset(QUESTIONS_HARD_PATH, CORPUS_HARD_DIR)
    assert len(dataset.questions) == 137
    assert dataset.corpus_hash == expected_hash
    qids = [q.id for q in dataset.questions]
    assert len(qids) == len(set(qids)), "存在重复题目 ID"
    assert all(re.fullmatch(r"hq\d{3}", qid) for qid in qids), "题目 ID 须统一遵循 hqNNN 命名"
    # 非 rewrite_target 分层的既有 105 道题 ID（hq026..hq130）保持 100% 稳定不变
    non_rw_ids = [q.id for q in dataset.questions if q.slice != "rewrite_target"]
    assert non_rw_ids == [f"hq{idx:03d}" for idx in range(26, 131)]

    slice_counts = Counter(q.slice for q in dataset.questions)
    assert slice_counts == {
        "rewrite_target": 32,
        "decompose_target": 30,
        "core_regression": 25,
        "negative_guard": 20,
        "sequential_multihop": 30,
    }

    relevant_docs: set[str] = set()
    rewrite_types: Counter[str] = Counter()
    rewrite_targets: set[tuple[str, int, int]] = set()
    decompose_types: Counter[str] = Counter()
    decompose_4plus = 0
    soft_or_dist_traps = 0
    override_traps = 0
    neg_types: Counter[str] = Counter()
    no_content_hard_rule = 0
    no_content_semantic = 0
    three_hop_count = 0

    for q in dataset.questions:
        assert not _FILENAME_LEAK_RE.search(q.query), f"{q.id} 问句疑似泄露内部文件名: {q.query}"
        for unit in q.relevant:
            relevant_docs.add(unit.document)

        if q.slice == "rewrite_target":
            assert q.type in REWRITE_TYPES, f"{q.id} 非法 rewrite_target type={q.type}"
            assert len(q.relevant) == 1, f"{q.id} rewrite_target 必须为单金标"
            rel_u = q.relevant[0]
            target_key = (rel_u.document, rel_u.start, rel_u.end)
            assert target_key not in rewrite_targets, (
                f"{q.id} 与其他 rewrite_target 题目重复命中同一区间 {target_key}"
            )
            rewrite_targets.add(target_key)
            rewrite_types[q.type] += 1
            query_lower = q.query.lower()
            for raw_id in FORBIDDEN_REWRITE_RAW_IDENTIFIERS:
                assert raw_id.lower() not in query_lower, (
                    f"{q.id} rewrite_target 泄露原始参数/错误码标识 {raw_id!r}: {q.query}"
                )
            if q.type == "negation_exclusion":
                assert _NEGATION_EXCLUSION_RE.search(q.query), (
                    f"{q.id} negation_exclusion 缺少显式否定/排除标记: {q.query}"
                )
            elif q.type == "noisy_ticket_flood":
                assert 180 <= len(q.query) <= 260, (
                    f"{q.id} noisy_ticket_flood 长度须在 180..260 字，实际 {len(q.query)}: {q.query}"
                )
            elif q.type == "slang_to_term":
                for term in FORBIDDEN_SLANG_TERMS:
                    assert term.lower() not in query_lower, (
                        f"{q.id} slang_to_term 泄露目标标准术语 {term!r}: {q.query}"
                    )
            elif q.type == "dev_shorthand":
                assert len(q.query) <= 130, (
                    f"{q.id} dev_shorthand 应为精简研发缩写（<=130 字），实际 {len(q.query)}"
                )
                ascii_chars = sum(1 for ch in q.query if ch.isascii() and not ch.isspace())
                non_space = sum(1 for ch in q.query if not ch.isspace())
                assert ascii_chars / max(1, non_space) >= 0.5, (
                    f"{q.id} dev_shorthand 英文/缩写密度不足 50%: {q.query}"
                )
        elif q.slice == "decompose_target":
            assert q.type in DECOMPOSE_TYPES, f"{q.id} 非法 decompose_target type={q.type}"
            assert len(q.relevant) in (3, 4, 5), f"{q.id} decompose_target 须为 3-5 金标单元"
            assert len({u.document for u in q.relevant}) >= 2, (
                f"{q.id} decompose_target 须跨至少 2 篇文档"
            )
            decompose_types[q.type] += 1
            if len(q.relevant) >= 4:
                decompose_4plus += 1
        elif q.slice == "core_regression":
            assert q.type == "adversarial_trap", f"{q.id} core_regression 须为 adversarial_trap"
            assert len(q.relevant) >= 1
            assert len(q.trap) in (1, 2), f"{q.id} adversarial_trap 须有 1-2 条显式 trap 区间"
            rel_keys = {(u.document, u.start, u.end) for u in q.relevant}
            trap_keys = {(u.document, u.start, u.end) for u in q.trap}
            assert rel_keys.isdisjoint(trap_keys), f"{q.id} trap 与 relevant 区间重叠"
            for giveaway in FORBIDDEN_TRAP_GIVEAWAYS:
                assert giveaway not in q.query, (
                    f"{q.id} adversarial_trap 泄露 giveaway 提示词 {giveaway!r}: {q.query}"
                )
            trap_docs = {u.document for u in q.trap}
            rel_docs_q = {u.document for u in q.relevant}
            if any(
                doc.startswith(("dist_soft_legacy_", "dist_mf_", "dist_long_")) for doc in trap_docs
            ):
                soft_or_dist_traps += 1
            if any(doc.endswith("_current") for doc in trap_docs) and any(
                doc.endswith(("_amendment_2025", "_exceptions")) or doc == "pol_sla_gov_edition"
                for doc in rel_docs_q
            ):
                override_traps += 1
        elif q.slice == "negative_guard":
            assert q.type in ("absent", "no_content")
            assert len(q.relevant) == 0
            neg_types[q.type] += 1
            if q.type == "no_content":
                if has_no_content(q.query):
                    no_content_hard_rule += 1
                else:
                    no_content_semantic += 1
        elif q.slice == "sequential_multihop":
            assert q.type == "sequential_multihop"
            distinct_docs = {u.document for u in q.relevant}
            assert len(distinct_docs) >= 2, f"{q.id} sequential_multihop 须跨至少 2 篇文档"
            if len(distinct_docs) >= 3:
                three_hop_count += 1
            assert "CAB-2025-" not in q.query, f"{q.id} 盲多跳泄露 CAB-2025- 编号: {q.query}"
            assert "POL-" not in q.query, f"{q.id} 盲多跳泄露 POL- 编号: {q.query}"
            hop1_doc = q.relevant[0].document
            for unit in q.relevant[1:]:
                if unit.document != hop1_doc:
                    assert unit.document.lower() not in q.query.lower(), (
                        f"{q.id} 盲多跳泄露后续跳文档名 {unit.document!r}: {q.query}"
                    )

    assert rewrite_types == {
        "colloquial": 3,
        "jargon_cross_lang": 2,
        "symptom_to_term": 3,
        "noisy_context": 2,
        "implicit_constraint": 2,
        "negation_exclusion": 5,
        "noisy_ticket_flood": 5,
        "slang_to_term": 5,
        "dev_shorthand": 5,
    }
    retained_originals = sum(rewrite_types[t] for t in ORIGINAL_REWRITE_TYPES)
    hardened_new = sum(rewrite_types[t] for t in HARDENED_REWRITE_TYPES)
    assert retained_originals == 12
    assert hardened_new == 20
    assert decompose_types == {
        "multi_entity_compare": 8,
        "cross_doc_compound": 8,
        "multi_symptom_triage": 7,
        "cross_doc_policy_chain": 7,
    }
    assert decompose_4plus >= 20, f"decompose_target 4-5 单元题目不足 20 题，实际 {decompose_4plus}"
    assert soft_or_dist_traps >= 8, f"soft-legacy/dist_* 对抗题不足 8 题，实际 {soft_or_dist_traps}"
    assert override_traps >= 8, f"例外/修订覆写对抗题不足 8 题，实际 {override_traps}"
    assert neg_types == {"absent": 12, "no_content": 8}
    assert no_content_hard_rule == 3 and no_content_semantic == 5
    assert three_hop_count >= 8, f"sequential_multihop 三跳题目不足 8 题，实际 {three_hop_count}"

    # 12 份原生多格式文档（4 PDF + 4 DOCX + 4 HTML）全部被金标覆盖
    missing_mf = EXPECTED_MULTIFORMAT_STEMS - relevant_docs
    assert not missing_mf, f"以下原生多格式文档未被任何金标题目覆盖: {sorted(missing_mf)}"

    # 12 份超长混排文档 12/12 全部被金标覆盖
    missing_long = EXPECTED_LONG_STEMS - relevant_docs
    assert not missing_long, f"以下 long_* 文档未被任何金标题目覆盖: {sorted(missing_long)}"


@pytest.mark.asyncio
async def test_suite_r_hard_loads_runs_and_achieves_100pct_citation_traceability(
    tmp_path: Path,
) -> None:
    """suite_r_hard.json（v2 25 题 / 75 受控用例）通过离线加载器构造 A/B/C 三条件，dry-run 全指标达标且金标引用 100% 可回溯。"""
    assert SUITE_R_HARD_PATH.is_file(), f"缺少 Suite R 用例集: {SUITE_R_HARD_PATH}"
    raw_payload = json.loads(SUITE_R_HARD_PATH.read_text(encoding="utf-8"))
    raw_questions = raw_payload.get("questions") or []
    assert len(raw_questions) == 25
    assert [str(q["id"]) for q in raw_questions] == [f"sr{idx:03d}" for idx in range(1, 26)]

    cases, corpus = load_suite_r_cases(
        SUITE_R_HARD_PATH, CORPUS_HARD_DIR, conditions=("A", "B", "C")
    )
    assert raw_payload.get("corpus_hash") == compute_corpus_hash(corpus)
    assert len(cases) == 75
    assert Counter(c.condition for c in cases) == {"A": 25, "B": 25, "C": 25}

    cases_by_key = {(c.case_id, c.condition): c for c in cases}
    raw_by_id = {str(q["id"]): q for q in raw_questions}

    # 校验全部 25 题：Condition A 完整包含跳 1 与跳 2/3 且带非空 title/heading_path；
    # Condition B 按显式 relevant_index 精确对齐；Condition C 干扰项在用例间具备多样性。
    distractor_signatures: set[tuple[str, ...]] = set()
    three_hop_sr_count = 0
    for qid, raw_q in raw_by_id.items():
        case_a = cases_by_key[(qid, "A")]
        case_b = cases_by_key[(qid, "B")]
        case_c = cases_by_key[(qid, "C")]

        pool_docs_a = {row["document"] for row in case_a.pool}
        assert set(raw_q["expected_documents"]).issubset(pool_docs_a), (
            f"{qid} Condition A 丢失预期多跳文档: expected={raw_q['expected_documents']} got={pool_docs_a}"
        )
        if len(set(raw_q["expected_documents"])) >= 3:
            three_hop_sr_count += 1
        assert len(case_a.pool) == len(raw_q["relevant"])
        for row in case_a.pool:
            assert row.get("title"), f"{qid} Condition A pool 缺少 title"
            assert row.get("heading_path"), f"{qid} Condition A pool 缺少 heading_path"

        raw_aps = raw_q["answer_points"]
        assert all(isinstance(ap, dict) and "relevant_index" in ap for ap in raw_aps), (
            f"{qid} 每个 answer_point 必须显式标注 relevant_index"
        )
        dropped_idx = len(raw_q["relevant"]) - 1
        assert len(case_b.pool) == len(case_a.pool) - 1
        token_re = re.compile(
            r"[A-Za-z][A-Za-z0-9_.-]*[0-9][A-Za-z0-9_.-]*|\d+(?:,\d{3})*(?:\.\d+)?%?"
        )
        for ap, exp in zip(raw_aps, case_b.expectations, strict=True):
            rel_idx = ap["relevant_index"]
            assert isinstance(rel_idx, int) and 0 <= rel_idx < len(raw_q["relevant"])
            backing = raw_q["relevant"][rel_idx]
            backing_span = corpus[backing["document"]][backing["start"] : backing["end"]]
            missing_tokens = [
                tok for tok in token_re.findall(ap["text"]) if tok not in backing_span
            ]
            assert not missing_tokens, (
                f"{qid} answer_point 含未出现在 relevant[{rel_idx}] 原文中的事实标识: {missing_tokens}"
            )
            expected_status = "none" if rel_idx == dropped_idx else "supported"
            assert exp.expected == expected_status, (
                f"{qid} Condition B 期望与 relevant_index={rel_idx} 不一致: got={exp.expected}"
            )

        distractors_c = case_c.pool[len(case_a.pool) :]
        assert len(distractors_c) == 3
        for row in distractors_c:
            assert row.get("title") and row.get("heading_path")
        distractor_signatures.add(tuple(row["document"] for row in distractors_c))

    assert three_hop_sr_count >= 8, (
        f"suite_r_hard.json 三跳基础用例不足 8 题，实际 {three_hop_sr_count}"
    )
    assert len(distractor_signatures) >= 12, (
        f"Condition C 干扰项缺乏多样性，仅出现 {len(distractor_signatures)} 种组合"
    )

    result = await run_suite_r(
        cases,
        corpus,
        dataset_id="hard-distractor-v1",
        conditions=("A", "B", "C"),
        output_dir=tmp_path / "suite_r_hard_out",
        dry_run=True,
    )
    assert result.summary.false_gap_rate == pytest.approx(0.0)
    assert result.summary.gap_detection_rate == pytest.approx(1.0)
    assert result.summary.noise_robustness_rate == pytest.approx(1.0)
    assert result.summary.citation_traceability_rate == pytest.approx(1.0)

    # 显式 gold_citations（覆盖跳 1 线索到跳 2/3 依据）实现 100% 语料原文回溯
    all_gold_citations: list[dict[str, Any]] = []
    for item in raw_questions:
        cites = item.get("gold_citations") or []
        assert len(cites) >= 2, f"{item['id']} 缺少完整多跳金标引用"
        all_gold_citations.extend(cites)

    trace = evaluate_citation_traceability(all_gold_citations, corpus)
    assert trace.total_citations >= 50
    assert trace.traceability_rate == pytest.approx(1.0), (
        f"存在不可回溯的金标引用: {trace.untraceable}"
    )


def test_real_hard_assets_manifest_and_golden_frozen_guard_both_pass() -> None:
    """真实仓库 hard-assets.sha256.json（116 项）与 golden-v1 frozen-assets（25 项）双双 100% 通过。"""
    from app.eval import cli

    assert HARD_MANIFEST_PATH.is_file(), f"缺少独立资产哈希清单: {HARD_MANIFEST_PATH}"
    hard_check = check_hard_assets(root=REPO_ROOT, manifest_path=HARD_MANIFEST_PATH)
    assert hard_check.ok, f"hard-assets 校验失败: {hard_check.to_dict()}"
    assert hard_check.checked == 116  # 114 corpus_hard + questions_hard.json + suite_r_hard.json

    assert cli.main(["check-hard-assets", "--root", str(REPO_ROOT)]) == 0

    frozen = check_frozen(root=REPO_ROOT)
    assert frozen.ok, f"golden-v1 冻结守卫失败: {frozen}"
    assert frozen.checked == 25


def test_rewrite_system_prompt_has_zero_hard_corpus_or_question_leakage() -> None:
    """反作弊守卫：改写系统提示词不得泄露任何 hard-distractor-v1 语料文件名、专有型号/版本/错误码或新题特例映射。"""
    from app.services.query.rewrite import _SYSTEM_PROMPT

    corpus = load_corpus(CORPUS_HARD_DIR)
    prompt_lower = _SYSTEM_PROMPT.lower()
    for stem in corpus:
        assert stem.lower() not in prompt_lower, f"改写提示词泄露语料文件名: {stem}"
    for forbidden in (
        "星穹",
        "星云",
        "NebulaOS",
        "NebulaCloud",
        "NG-410",
        "NG-420",
        "NG-510",
        "NG-520",
        "v3.3",
        "v3.4",
        "v4.3",
        "CAB-2025",
        "POL-",
        "ALM-",
        "OTA-",
        "NG-E",
        "pg_rewind",
        "pgbackrest",
        "PersistentKeepalive",
        "Head Series",
        "Fencing",
        "Break-Glass",
        "MSS Clamping",
        "SFP28",
        "WireGuard",
        "PgBouncer",
    ):
        assert forbidden.lower() not in prompt_lower, f"改写提示词泄露语料专词/映射: {forbidden}"


def test_registry_and_console_api_expose_both_golden_and_hard_distractor_datasets() -> None:
    """注册表与控制面 HTTP API 同时无误暴露 golden-v1（201 题）与 hard-distractor-v1（137 题）并支持同步与路由。"""
    hard_spec = get_builtin_dataset("hard-distractor-v1")
    assert hard_spec is not None
    assert hard_spec.is_available() is True

    avail_ids = [spec.dataset_id for spec in list_builtin_datasets(only_available=True)]
    assert avail_ids == ["golden-v1", "hard-distractor-v1", "ragas-complex-v1", "ragas-hard-v1"]

    class _MemorySettingsCache:
        def __init__(self) -> None:
            self._data: dict[str, Any] = {}

        def get(self, key: str) -> Any:
            return self._data.get(key)

        def set(self, key: str, value: Any) -> None:
            self._data[key] = value

        def delete(self, key: str) -> None:
            self._data.pop(key, None)

    main = importlib.import_module("app.main")
    console_deps = importlib.import_module("app.api.console_deps")

    saved = settings.model_dump()
    runtime_settings.reset_runtime_state()
    db = RecordingSession(
        rows={
            Account: [
                Account(
                    id="acc-admin",
                    username="admin",
                    password_hash=hash_password("AdminPass123!"),
                    role="admin",
                    tenant_id=None,
                    status="active",
                )
            ],
            EvalDataset: [],
            EvalRun: [],
        }
    )
    cache = _MemorySettingsCache()
    set_settings_cache(cache)
    runtime_settings.set_session_factory(lambda: db)
    set_async_session_factory(lambda: AsyncRecordingSession(rows=db._rows))
    override_all_db(main.app, db)
    main.app.dependency_overrides[console_deps.get_runtime_settings_cache] = lambda: cache

    dispatched: list[dict[str, Any]] = []

    class _FakePublisher:
        async def aio_dispatch(
            self,
            payload: dict[str, Any],
            *,
            priority: Any = None,
        ) -> str:
            run_id = f"hatchet-run-eval-{len(dispatched) + 1}"
            dispatched.append({"payload": dict(payload), "priority": priority, "run_id": run_id})
            return run_id

        async def aio_cancel(self, run_id: str) -> None:
            return None

    eval_dispatch.set_eval_publisher(_FakePublisher())

    try:
        with TestClient(main.app) as client:
            login_resp = client.post(
                "/console/login", json={"username": "admin", "password": "AdminPass123!"}
            )
            assert login_resp.json()["code"] == 0

            list_resp = client.get("/console/eval/datasets").json()
            assert list_resp["code"] == 0
            items_by_id = {item["id"]: item for item in list_resp["data"]["items"]}
            assert set(items_by_id.keys()) >= {"golden-v1", "hard-distractor-v1"}
            assert items_by_id["golden-v1"]["question_count"] == 201
            assert items_by_id["hard-distractor-v1"]["question_count"] == 137
            assert db._rows[EvalDataset] == []

            sync_resp = client.post("/console/eval/datasets/sync").json()
            assert sync_resp["code"] == 0
            assert sync_resp["data"]["synced_count"] == 4
            synced_by_id = {row.id: row for row in db._rows[EvalDataset]}
            assert synced_by_id["golden-v1"].question_count == 201
            assert synced_by_id["hard-distractor-v1"].question_count == 137
            assert synced_by_id["ragas-hard-v1"].question_count == 90

            est_resp = client.post(
                "/console/eval/runs/estimate",
                json={"dataset_id": "hard-distractor-v1", "select": "stage1"},
            ).json()
            assert est_resp["code"] == 0
            assert est_resp["data"]["question_count"] == 137

            run_resp = client.post(
                "/console/eval/runs",
                json={"dataset_id": "hard-distractor-v1", "select": "stage1"},
            ).json()
            assert run_resp["code"] == 0
            assert run_resp["data"]["dataset_id"] == "hard-distractor-v1"
            assert run_resp["data"]["comparability_key"]["dataset_id"] == "hard-distractor-v1"
            assert len(dispatched) == 1
    finally:
        eval_dispatch.set_eval_publisher(None)
        main.app.dependency_overrides.clear()
        runtime_settings.reset_runtime_state()
        runtime_settings.set_session_factory(None)
        set_async_session_factory(None)
        reset_settings_cache()
        for key, value in saved.items():
            setattr(settings, key, value)
