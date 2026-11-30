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
