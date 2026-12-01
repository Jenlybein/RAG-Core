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

REWRITE_TYPES: frozenset[str] = frozenset(
    {
        "colloquial",
        "jargon_cross_lang",
        "symptom_to_term",
        "noisy_context",
        "implicit_constraint",
    }
)

DECOMPOSE_TYPES: frozenset[str] = frozenset(
    {
        "cross_doc_compound",
        "multi_entity_compare",
        "multi_symptom_triage",
        "cross_doc_policy_chain",
    }
)

_FILENAME_LEAK_RE = re.compile(
    r"\b(?:hw_|rel_|inc_|min_cab_|pol_|long_|mf_pdf_|mf_docx_|mf_html_)[a-z0-9_]+\b"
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
    """校验 120 题精确配比、0 error/warning 校验、corpus_hash 对齐、多格式与长文档覆盖及无文件名泄露。"""
    assert QUESTIONS_HARD_PATH.is_file(), f"缺少题库文件: {QUESTIONS_HARD_PATH}"
    payload = json.loads(QUESTIONS_HARD_PATH.read_text(encoding="utf-8"))
    corpus = load_corpus(CORPUS_HARD_DIR)
    expected_hash = compute_corpus_hash(corpus)

    assert payload["k"] == 5
    assert payload.get("corpus_hash") == expected_hash

    report = validate_dataset(payload, corpus)
    assert report.ok, f"validate_dataset 失败: {report.problems}"
    assert report.warnings == [], f"validate_dataset 存在告警: {report.warnings}"

    dataset = load_dataset(QUESTIONS_HARD_PATH, CORPUS_HARD_DIR)
    assert len(dataset.questions) == 120
    assert dataset.corpus_hash == expected_hash
    assert [q.id for q in dataset.questions] == [f"hq{idx:03d}" for idx in range(1, 121)]

    slice_counts = Counter(q.slice for q in dataset.questions)
    assert slice_counts == {
        "rewrite_target": 25,
        "decompose_target": 30,
        "core_regression": 25,
        "negative_guard": 20,
        "sequential_multihop": 20,
    }

    relevant_docs: set[str] = set()
    neg_types: Counter[str] = Counter()

    for q in dataset.questions:
        assert not _FILENAME_LEAK_RE.search(q.query), f"{q.id} 问句疑似泄露内部文件名: {q.query}"
        for unit in q.relevant:
            relevant_docs.add(unit.document)

        if q.slice == "rewrite_target":
            assert q.type in REWRITE_TYPES, f"{q.id} 非法 rewrite_target type={q.type}"
            assert len(q.relevant) == 1, f"{q.id} rewrite_target 必须为单金标"
        elif q.slice == "decompose_target":
            assert q.type in DECOMPOSE_TYPES, f"{q.id} 非法 decompose_target type={q.type}"
            assert len(q.relevant) in (3, 4), f"{q.id} decompose_target 须为 3-4 金标单元"
            assert len({u.document for u in q.relevant}) >= 2, (
                f"{q.id} decompose_target 须跨至少 2 篇文档"
            )
        elif q.slice == "core_regression":
            assert q.type == "adversarial_trap", f"{q.id} core_regression 须为 adversarial_trap"
            assert len(q.relevant) >= 1
            assert len(q.trap) >= 1, f"{q.id} adversarial_trap 缺少显式 trap 区间"
            rel_keys = {(u.document, u.start, u.end) for u in q.relevant}
            trap_keys = {(u.document, u.start, u.end) for u in q.trap}
            assert rel_keys.isdisjoint(trap_keys), f"{q.id} trap 与 relevant 区间重叠"
        elif q.slice == "negative_guard":
            assert q.type in ("absent", "no_content")
            assert len(q.relevant) == 0
            neg_types[q.type] += 1
        elif q.slice == "sequential_multihop":
            assert q.type == "sequential_multihop"
            assert len(q.relevant) in (2, 3), f"{q.id} sequential_multihop 须为 2-3 金标单元"
            assert len({u.document for u in q.relevant}) >= 2, (
                f"{q.id} sequential_multihop 须跨至少 2 篇文档"
            )

    assert neg_types == {"absent": 12, "no_content": 8}

    # 12 份原生多格式文档（4 PDF + 4 DOCX + 4 HTML）全部被金标覆盖
    missing_mf = EXPECTED_MULTIFORMAT_STEMS - relevant_docs
    assert not missing_mf, f"以下原生多格式文档未被任何金标题目覆盖: {sorted(missing_mf)}"

    # 12 份超长混排文档中至少 8 份被金标覆盖
    covered_long = {doc for doc in relevant_docs if doc.startswith("long_")}
    assert len(covered_long) >= 8, f"long_* 文档覆盖不足 8 篇，实际 {len(covered_long)}"


@pytest.mark.asyncio
async def test_suite_r_hard_loads_runs_and_achieves_100pct_citation_traceability(
    tmp_path: Path,
) -> None:
    """suite_r_hard.json 通过离线加载器构造 A/B/C 三条件用例，dry-run 全指标达标且金标引用 100% 可回溯。"""
    assert SUITE_R_HARD_PATH.is_file(), f"缺少 Suite R 用例集: {SUITE_R_HARD_PATH}"
    raw_payload = json.loads(SUITE_R_HARD_PATH.read_text(encoding="utf-8"))
    raw_questions = raw_payload.get("questions") or []
    assert len(raw_questions) == 20

    cases, corpus = load_suite_r_cases(
        SUITE_R_HARD_PATH, CORPUS_HARD_DIR, conditions=("A", "B", "C")
    )
    assert len(cases) == 60
    assert Counter(c.condition for c in cases) == {"A": 20, "B": 20, "C": 20}

    cases_by_key = {(c.case_id, c.condition): c for c in cases}
    raw_by_id = {str(q["id"]): q for q in raw_questions}

    # 校验全部 20 题：Condition A 完整包含跳 1 与跳 2/3 且带非空 title/heading_path；
    # Condition B 按显式 relevant_index 精确对齐；Condition C 干扰项在用例间具备多样性。
    distractor_signatures: set[tuple[str, ...]] = set()
    for qid, raw_q in raw_by_id.items():
        case_a = cases_by_key[(qid, "A")]
        case_b = cases_by_key[(qid, "B")]
        case_c = cases_by_key[(qid, "C")]

        pool_docs_a = {row["document"] for row in case_a.pool}
        assert set(raw_q["expected_documents"]).issubset(pool_docs_a), (
            f"{qid} Condition A 丢失预期多跳文档: expected={raw_q['expected_documents']} got={pool_docs_a}"
        )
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

    assert len(distractor_signatures) >= 10, (
        f"Condition C 干扰项缺乏多样性，仅出现 {len(distractor_signatures)} 种组合"
    )
    # 核验 sr002 AP[0] 不含对应 span 中不存在的 "640" 事实（NIT N2）
    sr002_ap0 = raw_by_id["sr002"]["answer_points"][0]["text"]
    assert "640" not in sr002_ap0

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

    # 显式 gold_citations（覆盖跳 1 线索到跳 2 依据）实现 100% 语料原文回溯
    all_gold_citations: list[dict[str, Any]] = []
    for item in raw_questions:
        cites = item.get("gold_citations") or []
        assert len(cites) >= 2, f"{item['id']} 缺少完整多跳金标引用"
        all_gold_citations.extend(cites)

    trace = evaluate_citation_traceability(all_gold_citations, corpus)
    assert trace.total_citations >= 40
    assert trace.traceability_rate == pytest.approx(1.0), (
        f"存在不可回溯的金标引用: {trace.untraceable}"
    )


def test_real_hard_assets_manifest_and_golden_frozen_guard_both_pass() -> None:
    """真实仓库 hard-assets.sha256.json（86 项）与 golden-v1 frozen-assets（25 项）双双 100% 通过。"""
    from app.eval import cli

    assert HARD_MANIFEST_PATH.is_file(), f"缺少独立资产哈希清单: {HARD_MANIFEST_PATH}"
    hard_check = check_hard_assets(root=REPO_ROOT, manifest_path=HARD_MANIFEST_PATH)
    assert hard_check.ok, f"hard-assets 校验失败: {hard_check.to_dict()}"
    assert hard_check.checked == 86  # 84 corpus_hard + questions_hard.json + suite_r_hard.json

    assert cli.main(["check-hard-assets", "--root", str(REPO_ROOT)]) == 0

    frozen = check_frozen(root=REPO_ROOT)
    assert frozen.ok, f"golden-v1 冻结守卫失败: {frozen}"
    assert frozen.checked == 25


def test_registry_and_console_api_expose_both_golden_and_hard_distractor_datasets() -> None:
    """注册表与控制面 HTTP API 同时无误暴露 golden-v1（201 题）与 hard-distractor-v1（120 题）并支持同步与路由。"""
    hard_spec = get_builtin_dataset("hard-distractor-v1")
    assert hard_spec is not None
    assert hard_spec.is_available() is True

    avail_ids = [spec.dataset_id for spec in list_builtin_datasets(only_available=True)]
    assert avail_ids == ["golden-v1", "hard-distractor-v1"]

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
        def apply_async(self, *, kwargs: dict[str, Any], task_id: str, **_rest: Any) -> None:
            dispatched.append({"kwargs": kwargs, "task_id": task_id})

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
            assert items_by_id["hard-distractor-v1"]["question_count"] == 120
            assert db._rows[EvalDataset] == []

            sync_resp = client.post("/console/eval/datasets/sync").json()
            assert sync_resp["code"] == 0
            assert sync_resp["data"]["synced_count"] == 2
            synced_by_id = {row.id: row for row in db._rows[EvalDataset]}
            assert synced_by_id["golden-v1"].question_count == 201
            assert synced_by_id["hard-distractor-v1"].question_count == 120

            est_resp = client.post(
                "/console/eval/runs/estimate",
                json={"dataset_id": "hard-distractor-v1", "select": "stage1"},
            ).json()
            assert est_resp["code"] == 0
            assert est_resp["data"]["question_count"] == 120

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
