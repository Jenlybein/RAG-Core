"""评测双 Run 可比性校验、指标对比（Δ）与 Markdown 证据报告单元测试（#232）。"""

from __future__ import annotations

from typing import Any

from app.eval.compare import compare_runs, render_run_report


def _make_run(
    run_id: str,
    *,
    dataset_id: str = "ds-v1",
    dataset_version: str = "v1",
    corpus_hash: str = "hash-aaa",
    scoring_basis: str = "span_overlap@k=5,min_overlap=0.3",
    k: int = 5,
    min_overlap: float = 0.3,
    hit_at_1: float = 0.6,
    hit_at_5: float = 0.8,
    mrr: float = 0.7,
    recall_at_5: float = 0.75,
    cp_at_5: float = 0.2,
    cr_at_5: float = 0.75,
    avg_chars: float = 1200.0,
    avg_tokens: float = 300.0,
    p50_ms: float = 100.0,
    p95_ms: float = 200.0,
    by_type: dict[str, Any] | None = None,
    stage: str = "stage3",
    is_baseline: bool = False,
) -> dict[str, Any]:
    return {
        "id": run_id,
        "dataset_id": dataset_id,
        "run_type": "stage",
        "stages": [stage],
        "status": "ok",
        "is_baseline": is_baseline,
        "comparability_key": {
            "dataset_id": dataset_id,
            "dataset_version": dataset_version,
            "corpus_hash": corpus_hash,
            "scoring_basis": scoring_basis,
            "scoring_criterion": "span_overlap",
            "k": k,
            "min_overlap": min_overlap,
        },
        "summary_metrics": {
            "stages_detail": [
                {
                    "stage": stage,
                    "stage_name": f"Stage {stage}",
                    "split_strategy": "structure",
                    "summary": {
                        "count": 10,
                        "total_cases": 10,
                        "k": k,
                        "ranking": {
                            "hit_at_1": hit_at_1,
                            f"hit_at_{k}": hit_at_5,
                            "mrr": mrr,
                            f"recall_at_{k}": recall_at_5,
                        },
                        "set_gate": {
                            f"cp_at_{k}": cp_at_5,
                            f"cr_at_{k}": cr_at_5,
                        },
                        "delivered_volume": {
                            "avg_delivered_chars": avg_chars,
                            "avg_delivered_tokens": avg_tokens,
                        },
                        "by_type": by_type or {},
                    },
                    "operational": {
                        "p50_ms": p50_ms,
                        "p95_ms": p95_ms,
                        "avg_ms": (p50_ms + p95_ms) / 2,
                        "degraded_count": 0,
                        "degraded_rate": 0.0,
                        "model_calls": {"embedding": 10, "rerank": 10, "llm": 0},
                        "estimated_cost_usd": 0.01,
                    },
                }
            ]
        },
    }


def test_compare_runs_blocks_delta_when_incompatible() -> None:
    base = _make_run(
        "run-base", dataset_version="v1", corpus_hash="hash-1", scoring_basis="span_overlap"
    )
    target = _make_run(
        "run-target", dataset_version="v2", corpus_hash="hash-2", scoring_basis="heading_path"
    )

    result = compare_runs(base, target)

    assert result.comparable is False
    assert result.overall_delta is None
    assert result.by_type_delta == {}
    assert result.stage_deltas == []
    assert len(result.reasons) >= 3
    joined = " ".join(result.reasons)
    assert "版本" in joined or "dataset_version" in joined
    assert "语料" in joined or "corpus_hash" in joined
    assert "判据" in joined or "scoring" in joined


def test_compare_runs_computes_overall_by_type_and_stage_deltas() -> None:
    base = _make_run(
        "run-base",
        hit_at_1=0.60,
        hit_at_5=0.80,
        mrr=0.70,
        recall_at_5=0.75,
        cp_at_5=0.20,
        cr_at_5=0.75,
        avg_chars=1200.0,
        avg_tokens=300.0,
        p50_ms=100.0,
        p95_ms=220.0,
        by_type={
            "fact": {
                "count": 6,
                "hit_at_1": 0.5,
                "hit_at_k": 0.8333,
                "mrr": 0.65,
                "recall_at_k": 0.8,
                "cp_at_k": 0.2,
                "cr_at_k": 0.8,
                "avg_delivered_chars": 1000.0,
                "avg_delivered_tokens": 250.0,
            }
        },
    )
    target = _make_run(
        "run-target",
        hit_at_1=0.75,
        hit_at_5=0.90,
        mrr=0.82,
        recall_at_5=0.85,
        cp_at_5=0.24,
        cr_at_5=0.85,
        avg_chars=1800.0,
        avg_tokens=450.0,
        p50_ms=130.0,
        p95_ms=260.0,
        by_type={
            "fact": {
                "count": 6,
                "hit_at_1": 0.6667,
                "hit_at_k": 0.9167,
                "mrr": 0.78,
                "recall_at_k": 0.9,
                "cp_at_k": 0.24,
                "cr_at_k": 0.9,
                "avg_delivered_chars": 1500.0,
                "avg_delivered_tokens": 375.0,
            }
        },
    )

    result = compare_runs(base, target)

    assert result.comparable is True
    assert result.reasons == ()
    assert result.overall_delta is not None
    assert result.overall_delta["hit_at_1"] == 0.15
    assert result.overall_delta["hit_at_5"] == 0.1
    assert result.overall_delta["mrr"] == 0.12
    assert result.overall_delta["recall_at_5"] == 0.1
    assert result.overall_delta["cp_at_5"] == 0.04
    assert result.overall_delta["cr_at_5"] == 0.1
    assert result.overall_delta["p50_ms"] == 30.0
    assert result.overall_delta["p95_ms"] == 40.0
    assert result.overall_delta["avg_delivered_chars"] == 600.0
    assert result.overall_delta["avg_delivered_tokens"] == 150.0

    assert "fact" in result.by_type_delta
    assert result.by_type_delta["fact"]["hit_at_1"] == 0.1667
    assert result.by_type_delta["fact"]["avg_delivered_chars"] == 500.0
    assert len(result.stage_deltas) == 1
    assert result.stage_deltas[0]["stage"] == "stage3"


def test_render_run_report_includes_repro_commands_for_each_metric() -> None:
    run = _make_run("run-20261130", stage="stage4", is_baseline=True)
    md = render_run_report(run)

    assert "run-20261130" in md
    assert "基线" in md
    assert "hash-aaa" in md
    for metric_token in (
        "hit@1",
        "hit@5",
        "full_hit@5",
        "MRR",
        "R@5",
        "CP@5",
        "CR@5",
        "P50",
        "P95",
        "平均字符",
        "平均 Token",
        "full_hit_per_1k_tokens",
    ):
        assert metric_token in md
    assert "阶段指标总览" in md
    assert "`stage4`" in md


def test_compare_runs_blocks_split_strategy_mismatch_for_single_stage() -> None:
    """非跨切块对比时，单阶段 Run 的 split_strategy 不一致必须阻断 Δ 计算。"""
    base = _make_run("run-size", stage="stage0")
    base["summary_metrics"]["stages_detail"][0]["split_strategy"] = "size"
    base["comparability_key"]["split_strategy"] = "size"

    target = _make_run("run-struct", stage="stage1")
    target["summary_metrics"]["stages_detail"][0]["split_strategy"] = "structure"
    target["comparability_key"]["split_strategy"] = "structure"

    blocked = compare_runs(base, target)
    assert blocked.comparable is False
    assert blocked.overall_delta is None
    assert any("split_strategy" in r or "切块策略" in r for r in blocked.reasons)

    # 显式开启跨切块对比时允许在统一 span_overlap 尺子上算 Δ
    allowed = compare_runs(base, target, allow_cross_chunking=True)
    assert allowed.comparable is True
    assert allowed.overall_delta is not None


def test_render_run_report_multi_stage_emits_ladder_and_per_stage_commands() -> None:
    """多阶段阶梯报告应输出 run-ladder 命令，且每个阶段行给出各自 --stage 复现命令。"""
    base_single = _make_run("run-ladder-1", stage="stage0")
    detail0 = base_single["summary_metrics"]["stages_detail"][0]
    detail1 = _make_run("tmp", stage="stage2")["summary_metrics"]["stages_detail"][0]
    ladder_run = {
        **base_single,
        "run_type": "ladder",
        "stages": ["stage0", "stage2"],
        "summary_metrics": {"stages_detail": [detail0, detail1]},
    }

    md = render_run_report(ladder_run)
    assert "阶段指标总览" in md
    assert "相邻阶段收益与代价（Δ）" in md
    assert "`stage0 → stage2`" in md
    assert "python -m app.eval" not in md


def test_render_run_report_reuses_delivered_comparison_section_for_stage6() -> None:
    """含 delivered_metrics 的 Stage 6 报告复用共享对照表渲染函数。"""
    run = _make_run("run-stage6", stage="stage6")
    run["summary_metrics"]["stages_detail"][0]["delivered_metrics"] = {
        "hit_at_delivered": 0.95,
        "full_hit_at_delivered": 0.9,
        "recall_at_delivered": 0.92,
        "avg_top_k_chunks": 4.2,
        "avg_delivered_chunks": 6.5,
        "avg_delivered_chars": 1950.0,
        "avg_delivered_tokens": 480.0,
    }

    md = render_run_report(run)
    for token in (
        "Stage 6 `@k=5` vs `@delivered` 对照表",
        "`hit@delivered`",
        "`full_hit@delivered`",
        "`R@delivered`",
        "0.9500",
        "6.50",
        "480.0",
    ):
        assert token in md


def test_render_run_report_renders_stage7_delivered_and_research_metrics() -> None:
    """含 delivered_metrics 与 research_metrics 的 Stage 7 报告正确渲染 Stage 7 对照表与 Research 质量指标。"""
    run = _make_run("run-stage7", stage="stage7")
    detail = run["summary_metrics"]["stages_detail"][0]
    detail["delivered_metrics"] = {
        "hit_at_delivered": 0.98,
        "full_hit_at_delivered": 0.92,
        "recall_at_delivered": 0.95,
        "avg_top_k_chunks": 4.5,
        "avg_delivered_chunks": 7.2,
        "avg_delivered_chars": 2100.0,
        "avg_delivered_tokens": 520.0,
    }
    detail["research_metrics"] = {
        "citation_traceability_rate": 1.0,
        "total_citations": 12,
        "traceable_citations": 12,
        "answer_accepted_rate": 0.9,
        "answer_accepted_count": 9,
        "answerable_count": 10,
        "absent_gap_honesty_rate": 1.0,
        "absent_gap_honest_count": 4,
        "absent_gap_total": 4,
        "stop_reason_counts": {"evidence_complete": 11, "no_new_evidence": 3},
        "avg_searches": 2.4,
        "avg_followup_rounds": 0.6,
        "avg_model_calls": 3.1,
    }

    md = render_run_report(run)
    for token in (
        "Stage 7 `@k=5` vs `@delivered` 对照表",
        "Stage 7 受控 Research 质量与诚实度指标",
        "citation_traceability_rate",
        "answer_accepted_rate",
        "absent_gap_honesty_rate",
        "evidence_complete",
    ):
        assert token in md


def test_exact_mcnemar_pvalue_and_paired_bootstrap_ci_determinism() -> None:
    """精确 McNemar 检验与固定种子 Paired Bootstrap 95% CI 确定且符合理论真值。"""
    import pytest

    from app.eval.compare import exact_mcnemar_pvalue, paired_bootstrap_ci

    # 精确 McNemar 真值表（二项双侧精确检验）
    assert exact_mcnemar_pvalue(0, 0) == pytest.approx(1.0)
    assert exact_mcnemar_pvalue(3, 3) == pytest.approx(1.0)
    assert exact_mcnemar_pvalue(0, 5) == pytest.approx(2.0 / 32.0)  # 0.0625 -> ns
    assert exact_mcnemar_pvalue(0, 6) == pytest.approx(2.0 / 64.0)  # 0.03125 -> *
    assert exact_mcnemar_pvalue(6, 0) == pytest.approx(2.0 / 64.0)
    assert exact_mcnemar_pvalue(2, 10) == pytest.approx(158.0 / 4096.0)

    # 大样本 n = b + c >= 1024：对数空间求和不触发 OverflowError 且返回合法概率
    p_large = exact_mcnemar_pvalue(600, 500)
    assert 0.0 <= p_large <= 1.0
    assert p_large < 0.01  # z ≈ 3.015，显著不平衡
    assert exact_mcnemar_pvalue(600, 600) == pytest.approx(1.0)
    p_extreme = exact_mcnemar_pvalue(0, 1500)
    assert 0.0 <= p_extreme <= 1.0
    assert p_extreme < 1e-12

    with pytest.raises(ValueError):
        exact_mcnemar_pvalue(-1, 2)

    # Paired Bootstrap：零差异
    zero = paired_bootstrap_ci([0.5, 0.8, 0.2], [0.5, 0.8, 0.2], seed=42, resamples=2000)
    assert zero["delta"] == 0.0
    assert zero["ci_low"] == 0.0
    assert zero["ci_high"] == 0.0
    assert zero["p_value"] == 1.0
    assert zero["significant"] is False
    assert zero["n_pairs"] == 3

    # Paired Bootstrap：强正向提升（显著，且同 seed 两次运行逐字节一致）
    base_strong = [0.2] * 20
    target_strong = [0.8] * 18 + [0.2, 0.2]
    s1 = paired_bootstrap_ci(base_strong, target_strong, seed=42, resamples=2000)
    s2 = paired_bootstrap_ci(base_strong, target_strong, seed=42, resamples=2000)
    assert s1 == s2
    assert s1["delta"] > 0.5
    assert s1["ci_low"] > 0.0
    assert s1["ci_high"] >= s1["ci_low"]
    assert s1["p_value"] < 0.05
    assert s1["significant"] is True
    assert s1["n_pairs"] == 20

    # Paired Bootstrap：弱抖动差异（不显著 ns）
    weak = paired_bootstrap_ci(
        [0.5, 0.5, 0.5, 0.5, 0.5, 0.5],
        [0.6, 0.4, 0.55, 0.45, 0.52, 0.49],
        seed=42,
        resamples=2000,
    )
    assert weak["significant"] is False
    assert weak["p_value"] >= 0.05
    assert weak["ci_low"] <= 0.0 <= weak["ci_high"]

    # 空配对诚实降级
    empty = paired_bootstrap_ci([], [], seed=42, resamples=2000)
    assert empty == {
        "delta": None,
        "ci_low": None,
        "ci_high": None,
        "p_value": None,
        "significant": False,
        "n_pairs": 0,
    }


def test_compare_runs_paired_significance_and_markdown_report(tmp_path) -> None:
    """双 Run 对比按 question_id 对齐共同有效题计算 McNemar 与 Bootstrap 显著性，缺失明细时诚实留空。"""
    import json

    from app.eval.compare import render_compare_report

    base = _make_run("run-s5", stage="stage5")
    target = _make_run("run-s6", stage="stage6")
    base["summary_metrics"]["stages_detail"][0]["summary"]["ranking"]["full_hit_at_5"] = 0.2
    base["summary_metrics"]["stages_detail"][0]["summary"]["ranking"]["ndcg_at_5"] = 0.4
    target["summary_metrics"]["stages_detail"][0]["summary"]["ranking"]["full_hit_at_5"] = 0.9
    target["summary_metrics"]["stages_detail"][0]["summary"]["ranking"]["ndcg_at_5"] = 0.9

    # 1. 无逐题明细时：significance 诚实留空，报告不报错且不出现伪造 p-value
    res_no_cases = compare_runs(base, target)
    assert res_no_cases.comparable is True
    assert res_no_cases.significance == {}
    md_no_cases = render_compare_report(res_no_cases)
    assert "run-s5" in md_no_cases and "run-s6" in md_no_cases
    assert "p=" not in md_no_cases

    # 2. 提供 10 道有效配对题 + 1 道 absent 题（应排除）：target 在 full_hit/ndcg 上显著优于 base，hit_at_1 仅微弱变化 (ns)
    base_cases = []
    target_cases = []
    for i in range(10):
        base_cases.append(
            {
                "id": f"q{i}",
                "type": "cross_doc_compound",
                "k": 5,
                "hit_at_1": 1.0 if i < 6 else 0.0,
                "hit_at_k": 1.0 if i < 8 else 0.0,
                "full_hit_at_k": 1.0 if i < 2 else 0.0,
                "reciprocal_rank": 1.0 if i < 6 else 0.25,
                "recall_at_k": 0.5 if i < 8 else 0.0,
                "ndcg_at_k": 0.4,
                "cr_denominator": 2,
            }
        )
        target_cases.append(
            {
                "id": f"q{i}",
                "type": "cross_doc_compound",
                "k": 5,
                "hit_at_1": 1.0 if i < 7 else 0.0,  # 仅 +1 (b=0, c=1 -> p=1.0 -> ns)
                "hit_at_k": 1.0,  # +2 (b=0, c=2 -> p=0.5 -> ns)
                "full_hit_at_k": 1.0 if i < 9 else 0.0,  # +7 (b=0, c=7 -> p=0.015625 -> *)
                "reciprocal_rank": 1.0 if i < 7 else 0.5,
                "recall_at_k": 1.0 if i < 9 else 0.5,
                "ndcg_at_k": 0.9,
                "cr_denominator": 2,
            }
        )
    # 加入 absent 题与仅一侧存在的题，均不进入有效配对
    base_cases.append({"id": "q_abs", "type": "absent", "hit_at_1": 0.0, "cr_denominator": 0})
    target_cases.append({"id": "q_abs", "type": "absent", "hit_at_1": 0.0, "cr_denominator": 0})
    base_cases.append({"id": "q_only_base", "type": "fact", "hit_at_1": 1.0, "cr_denominator": 1})

    res_sig = compare_runs(base, target, base_cases=base_cases, target_cases=target_cases)
    assert res_sig.comparable is True
    sig = res_sig.significance
    assert sig["hit_at_1"]["test"] == "mcnemar_exact"
    assert sig["hit_at_1"]["n_pairs"] == 10
    assert sig["hit_at_1"]["significant"] is False
    assert sig["hit_at_1"]["marker"] == "ns"

    assert sig["full_hit_at_5"]["test"] == "mcnemar_exact"
    assert sig["full_hit_at_5"]["b"] == 0
    assert sig["full_hit_at_5"]["c"] == 7
    assert sig["full_hit_at_5"]["significant"] is True
    assert sig["full_hit_at_5"]["marker"] == "*"

    assert sig["ndcg_at_5"]["test"] == "paired_bootstrap"
    assert sig["ndcg_at_5"]["n_pairs"] == 10
    assert sig["ndcg_at_5"]["significant"] is True
    assert sig["ndcg_at_5"]["marker"] == "*"
    assert "ci_low" in sig["ndcg_at_5"] and "ci_high" in sig["ndcg_at_5"]

    md_sig = render_compare_report(res_sig)
    assert "*" in md_sig
    assert "ns" in md_sig
    assert "ndcg_at_5" in md_sig or "NDCG@5" in md_sig

    # 3. 支持从磁盘 artifact_path/<stage>/results.json 自动读取逐题明细
    base_dir = tmp_path / "run-s5" / "stage5"
    target_dir = tmp_path / "run-s6" / "stage6"
    base_dir.mkdir(parents=True)
    target_dir.mkdir(parents=True)
    (base_dir / "results.json").write_text(
        json.dumps({"cases": base_cases}, ensure_ascii=False), encoding="utf-8"
    )
    (target_dir / "results.json").write_text(
        json.dumps({"cases": target_cases}, ensure_ascii=False), encoding="utf-8"
    )
    base_disk = {**base, "artifact_path": str(tmp_path / "run-s5")}
    target_disk = {**target, "artifact_path": str(tmp_path / "run-s6")}
    res_disk = compare_runs(base_disk, target_disk)
    assert res_disk.significance == res_sig.significance

    # 4. 有效配对数为 0 时诚实留空
    res_disjoint = compare_runs(
        base,
        target,
        base_cases=[{"id": "qa", "type": "fact", "hit_at_1": 1.0, "cr_denominator": 1}],
        target_cases=[{"id": "qb", "type": "fact", "hit_at_1": 1.0, "cr_denominator": 1}],
    )
    assert res_disjoint.significance == {}

    # 5. 多阶段阶梯对比：common_stages 逐阶段均附带各自的 significance（支持磁盘与显式 stage_cases）
    base_s4 = _make_run("run-ladder-a", stage="stage4")["summary_metrics"]["stages_detail"][0]
    base_s6 = _make_run("run-ladder-a", stage="stage6")["summary_metrics"]["stages_detail"][0]
    target_s4 = _make_run("run-ladder-b", stage="stage4")["summary_metrics"]["stages_detail"][0]
    target_s6 = _make_run("run-ladder-b", stage="stage6")["summary_metrics"]["stages_detail"][0]
    ladder_a = {
        **_make_run("run-ladder-a", stage="stage6"),
        "run_type": "ladder",
        "stages": ["stage4", "stage6"],
        "artifact_path": str(tmp_path / "ladder-a"),
        "summary_metrics": {"stages_detail": [base_s4, base_s6]},
    }
    ladder_b = {
        **_make_run("run-ladder-b", stage="stage6"),
        "run_type": "ladder",
        "stages": ["stage4", "stage6"],
        "artifact_path": str(tmp_path / "ladder-b"),
        "summary_metrics": {"stages_detail": [target_s4, target_s6]},
    }
    for run_name, stg, payload_cases in (
        ("ladder-a", "stage4", base_cases),
        ("ladder-b", "stage4", base_cases),  # stage4 无变化 -> ns
        ("ladder-a", "stage6", base_cases),
        ("ladder-b", "stage6", target_cases),  # stage6 full_hit/ndcg 显著提升 -> *
    ):
        d = tmp_path / run_name / stg
        d.mkdir(parents=True, exist_ok=True)
        (d / "results.json").write_text(
            json.dumps({"stage": stg, "cases": payload_cases}, ensure_ascii=False),
            encoding="utf-8",
        )

    res_ladder = compare_runs(ladder_a, ladder_b)
    assert res_ladder.comparable is True
    by_stg = {item["stage"]: item for item in res_ladder.stage_deltas}
    assert set(by_stg.keys()) == {"stage4", "stage6"}
    assert by_stg["stage4"]["significance"]["full_hit_at_5"]["significant"] is False
    assert by_stg["stage4"]["significance"]["full_hit_at_5"]["p_value"] == 1.0
    assert by_stg["stage6"]["significance"]["full_hit_at_5"]["significant"] is True
    assert by_stg["stage6"]["significance"] == res_ladder.significance

    # 显式传入 base_stage_cases / target_stage_cases（不依赖磁盘）
    ladder_a_mem = {k: v for k, v in ladder_a.items() if k != "artifact_path"}
    ladder_b_mem = {k: v for k, v in ladder_b.items() if k != "artifact_path"}
    res_ladder_mem = compare_runs(
        ladder_a_mem,
        ladder_b_mem,
        base_stage_cases={"stage4": base_cases, "stage6": base_cases},
        target_stage_cases={"stage4": base_cases, "stage6": target_cases},
    )
    by_stg_mem = {item["stage"]: item for item in res_ladder_mem.stage_deltas}
    assert by_stg_mem["stage4"]["significance"] == by_stg["stage4"]["significance"]
    assert by_stg_mem["stage6"]["significance"] == by_stg["stage6"]["significance"]


def test_render_run_report_includes_trap_and_intent_gate_sections() -> None:
    """render_run_report 在 summary 包含 trap_report 与 intent_gate_report 时显式渲染对应章节。"""
    run = _make_run("run-hard-1", stage="stage5")
    stage_summary = run["summary_metrics"]["stages_detail"][0]["summary"]
    stage_summary["trap_report"] = {
        "total": 2,
        "trap_at_1_count": 1,
        "trap_in_top_k_count": 1,
        "trap_at_1_rate": 0.5,
        "trap_cases": [
            {
                "id": "q_trap_1",
                "type": "adversarial_trap",
                "trap_at_1": True,
                "trap_in_top_k": True,
            }
        ],
    }
    stage_summary["intent_gate_report"] = {
        "no_content_total": 4,
        "no_content_blocked": 3,
        "no_content_block_rate": 0.75,
        "valid_total": 10,
        "valid_false_refusal": 0,
        "valid_false_refusal_rate": 0.0,
    }
    md = render_run_report(run)
    for token in (
        "trap_at_1_rate",
        "trap_in_top_k_count",
        "q_trap_1",
        "no_content_block_rate",
        "valid_false_refusal_rate",
    ):
        assert token in md
