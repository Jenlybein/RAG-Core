"""app/eval 跨粒度算分内核的纯单元测试（零 PG / ES / LLM 依赖）。"""

from __future__ import annotations

import pytest

from app.eval.scoring import (
    AnswerUnit,
    CharSpan,
    EvalCase,
    RetrievedChunk,
    chunk_matches_unit,
    score_case,
    score_cases,
    span_overlap_ratio,
)


def test_span_overlap_handles_partial_containment_and_disjoint() -> None:
    """区间重叠率按较小区间作分母，兼顾小切片与父节折叠大切片，同时拒绝边界微弱擦边。"""

    golden = CharSpan(100, 500)
    # 小切片完全落在金标区间内 → 1.0
    assert span_overlap_ratio(golden, CharSpan(150, 350)) == pytest.approx(1.0)
    # 父节折叠大切片完全覆盖金标区间 → 1.0
    assert span_overlap_ratio(golden, CharSpan(0, 1200)) == pytest.approx(1.0)
    # 不相交 → 0.0
    assert span_overlap_ratio(golden, CharSpan(500, 700)) == 0.0
    # 相邻切片 overlap 仅擦边 20 字（20 / 400 = 0.05）
    assert span_overlap_ratio(golden, CharSpan(480, 900)) == pytest.approx(0.05)


def test_table_row_inherits_parent_table_span_and_ignores_cross_doc() -> None:
    """table_row 拼接串按所属整表区间判定命中，且跨文档永不误中。"""

    unit = AnswerUnit(document="price_list", start=200, end=600)
    row_hit = RetrievedChunk(
        chunk_id="c-row-1",
        document="price_list",
        text="型号=XR-2000 | 价格=1999",
        chunk_type="table_row",
        parent_span=(220, 580),
    )
    row_other_doc = RetrievedChunk(
        chunk_id="c-row-2",
        document="other_doc",
        text="型号=XR-2000 | 价格=1999",
        chunk_type="table_row",
        parent_span=(220, 580),
    )
    bleed_chunk = RetrievedChunk(
        chunk_id="c-bleed",
        document="price_list",
        text="相邻章节",
        start=580,
        end=900,
    )

    assert chunk_matches_unit(row_hit, unit, min_overlap=0.3) is True
    assert chunk_matches_unit(row_other_doc, unit, min_overlap=0.3) is False
    assert chunk_matches_unit(bleed_chunk, unit, min_overlap=0.3) is False


def test_score_case_ranking_set_gate_and_volume_with_table_rows() -> None:
    """手算真值表：table_row 继承整表区间计分不虚高 CR 分母，同时输出排序、集合门禁与体积。"""

    unit = AnswerUnit(document="price_list", start=100, end=500)
    case = EvalCase(
        id="q_tbl",
        type="table_lookup",
        relevant=(unit,),
        returned=(
            RetrievedChunk(chunk_id="noise1", document="other", text="abcd", start=0, end=100),
            RetrievedChunk(
                chunk_id="row1",
                document="price_list",
                text="a=1",
                chunk_type="table_row",
                parent_span=(120, 480),
            ),
            RetrievedChunk(
                chunk_id="row2",
                document="price_list",
                text="a=2",
                chunk_type="table_row",
                parent_span=(120, 480),
            ),
            RetrievedChunk(chunk_id="noise2", document="other", text="ef", start=100, end=200),
        ),
    )

    res = score_case(case, k=5, token_counter=len)
    # 第 2 条才命中 → hit@1=0, hit@5=1, MRR=0.5, R@5=1/1=1.0
    assert res.hit_at_1 == 0.0
    assert res.hit_at_k == 1.0
    assert res.reciprocal_rank == pytest.approx(0.5)
    assert res.recall_at_k == pytest.approx(1.0)
    # 集合门禁：4 条返回中 2 条命中 → CP=2/4=0.5；1 个金标单元找回 1 个 → CR=1/1=1.0（不被 2 条行级片虚高分母）
    assert res.cp_at_k == pytest.approx(0.5)
    assert res.cp_denominator == 4
    assert res.cr_at_k == pytest.approx(1.0)
    assert res.cr_denominator == 1
    # 交付体积：4 + 3 + 3 + 2 = 12 chars
    assert res.delivered_chars == 12
    assert res.delivered_tokens == 12


def test_score_cases_aggregates_excludes_absent_and_false_premise_and_tracks_traps() -> None:
    """absent 与 false_premise 排除出主平均，单独输出 absent_report 与 trap_report。"""

    u1 = AnswerUnit(document="d1", start=0, end=200)
    trap1 = AnswerUnit(document="d1", start=300, end=500)
    u2_a = AnswerUnit(document="d2", start=0, end=100)
    u2_b = AnswerUnit(document="d2", start=200, end=300)

    cases = [
        EvalCase(
            id="q1",
            type="exact_code",
            relevant=(u1,),
            trap=(trap1,),
            returned=(
                RetrievedChunk(chunk_id="t1", document="d1", text="trap", start=300, end=500),
                RetrievedChunk(chunk_id="g1", document="d1", text="gold", start=0, end=200),
            ),
        ),
        EvalCase(
            id="q2",
            type="cross_section",
            relevant=(u2_a, u2_b),
            returned=(
                RetrievedChunk(chunk_id="g2a", document="d2", text="partA!", start=0, end=100),
            ),
        ),
        EvalCase(
            id="q_abs",
            type="absent",
            relevant=(),
            returned=(
                RetrievedChunk(chunk_id="fp", document="d1", text="wrong", start=0, end=100),
            ),
        ),
        EvalCase(
            id="q_fp",
            type="false_premise",
            relevant=(u1,),
            returned=(),
        ),
    ]

    summary = score_cases(cases, k=5, token_counter=len)
    # 主平均只含 q1, q2（count=2）；absent 与 false_premise 被排除
    assert summary.count == 2
    assert summary.total_cases == 4
    assert summary.excluded_counts == {"absent": 1, "false_premise": 1}
    # q1: hit@1=0, hit@5=1, MRR=0.5, R@5=1.0, CP=0.5, CR=1.0, chars=8
    # q2: hit@1=1, hit@5=1, MRR=1.0, R@5=0.5, CP=1.0, CR=0.5, chars=6
    assert summary.hit_at_1 == pytest.approx(0.5)
    assert summary.hit_at_k == pytest.approx(1.0)
    assert summary.mrr == pytest.approx(0.75)
    assert summary.recall_at_k == pytest.approx(0.75)
    assert summary.cp_at_k == pytest.approx(0.75)
    assert summary.cr_at_k == pytest.approx(0.75)
    assert summary.avg_delivered_chars == pytest.approx(7.0)
    assert summary.avg_delivered_tokens == pytest.approx(7.0)
    assert summary.absent_report["total"] == 1
    assert summary.absent_report["false_positive_count"] == 1
    assert summary.trap_report["trap_at_1_count"] == 1
    assert "exact_code" in summary.by_type
    assert "cross_section" in summary.by_type


def test_full_hit_at_k_distinguishes_full_partial_zero_and_single_unit() -> None:
    """full_hit@k 要求全部金标单元均在 Top-k 命中才计 1.0，揭露多要点半残召回。"""

    u_a = AnswerUnit(document="d1", start=0, end=100)
    u_b = AnswerUnit(document="d1", start=200, end=300)
    u_c = AnswerUnit(document="d2", start=0, end=100)

    c_single_hit = EvalCase(
        id="q_single_hit",
        type="fact",
        relevant=(u_a,),
        returned=(RetrievedChunk(chunk_id="c1", document="d1", text="aaa", start=0, end=100),),
    )
    c_single_miss = EvalCase(
        id="q_single_miss",
        type="fact",
        relevant=(u_a,),
        returned=(RetrievedChunk(chunk_id="c2", document="d1", text="bbb", start=200, end=300),),
    )
    c_multi_full = EvalCase(
        id="q_multi_full",
        type="cross_doc_compound",
        relevant=(u_a, u_b, u_c),
        returned=(
            RetrievedChunk(chunk_id="c1", document="d1", text="aaa", start=0, end=100),
            RetrievedChunk(chunk_id="c2", document="d1", text="bbb", start=200, end=300),
            RetrievedChunk(chunk_id="c3", document="d2", text="ccc", start=0, end=100),
        ),
    )
    c_multi_partial = EvalCase(
        id="q_multi_partial",
        type="cross_doc_compound",
        relevant=(u_a, u_b),
        returned=(RetrievedChunk(chunk_id="c1", document="d1", text="aaa", start=0, end=100),),
    )
    c_multi_zero = EvalCase(
        id="q_multi_zero",
        type="cross_doc_compound",
        relevant=(u_a, u_b),
        returned=(RetrievedChunk(chunk_id="c3", document="d2", text="ccc", start=0, end=100),),
    )

    assert score_case(c_single_hit, k=5, token_counter=len).full_hit_at_k == 1.0
    assert score_case(c_single_miss, k=5, token_counter=len).full_hit_at_k == 0.0

    s_full = score_case(c_multi_full, k=5, token_counter=len)
    assert s_full.hit_at_k == 1.0
    assert s_full.recall_at_k == pytest.approx(1.0)
    assert s_full.full_hit_at_k == 1.0

    s_partial = score_case(c_multi_partial, k=5, token_counter=len)
    assert s_partial.hit_at_k == 1.0
    assert s_partial.recall_at_k == pytest.approx(0.5)
    assert s_partial.full_hit_at_k == 0.0

    s_zero = score_case(c_multi_zero, k=5, token_counter=len)
    assert s_zero.hit_at_k == 0.0
    assert s_zero.recall_at_k == 0.0
    assert s_zero.full_hit_at_k == 0.0

    summary = score_cases(
        [c_single_hit, c_single_miss, c_multi_full, c_multi_partial, c_multi_zero],
        k=5,
        token_counter=len,
    )
    # 5 题中仅 q_single_hit 和 q_multi_full 全命中 → 2/5 = 0.4
    assert summary.full_hit_at_k == pytest.approx(0.4)
    as_dict = summary.to_dict()
    assert as_dict["ranking"]["full_hit_at_5"] == pytest.approx(0.4)
    assert summary.by_type["fact"]["full_hit_at_k"] == pytest.approx(0.5)
    assert summary.by_type["cross_doc_compound"]["full_hit_at_k"] == pytest.approx(1.0 / 3.0)


def test_score_cases_delivered_evaluates_full_deduplicated_returned_list() -> None:
    """@delivered 口径不截断至 k=5，按去重后的完整交付列表如实计算召回、全要点覆盖与交付体积。"""
    from app.eval.scoring import score_cases_delivered

    u1 = AnswerUnit(document="d1", start=0, end=100)
    u2 = AnswerUnit(document="d2", start=0, end=100)
    u3 = AnswerUnit(document="d3", start=0, end=100)

    returned = (
        RetrievedChunk(chunk_id="g1", document="d1", text="aaaa", start=0, end=100),
        RetrievedChunk(chunk_id="n1", document="dx", text="xx", start=0, end=50),
        RetrievedChunk(chunk_id="n2", document="dx", text="xx", start=50, end=100),
        RetrievedChunk(chunk_id="g2", document="d2", text="bbbb", start=0, end=100),
        RetrievedChunk(chunk_id="n3", document="dx", text="xx", start=100, end=150),
        # 第 6 条重复 g1，应去重
        RetrievedChunk(chunk_id="g1", document="d1", text="aaaa", start=0, end=100),
        # 第 7 条（去重后第 6 条）命中第 3 个金标单元
        RetrievedChunk(chunk_id="g3", document="d3", text="cccc", start=0, end=100),
    )
    case = EvalCase(
        id="q_deliv", type="cross_doc_compound", relevant=(u1, u2, u3), returned=returned
    )

    top5 = score_cases([case], k=5, token_counter=len)
    assert top5.recall_at_k == pytest.approx(2.0 / 3.0)
    assert top5.full_hit_at_k == pytest.approx(0.0)

    deliv_summary, deliv_metrics = score_cases_delivered([case], min_k=5, token_counter=len)
    assert deliv_summary.recall_at_k == pytest.approx(1.0)
    assert deliv_summary.full_hit_at_k == pytest.approx(1.0)
    assert deliv_metrics["recall_at_delivered"] == pytest.approx(1.0)
    assert deliv_metrics["full_hit_at_delivered"] == pytest.approx(1.0)
    assert deliv_metrics["avg_delivered_chunks"] == pytest.approx(6.0)
    # 6 条去重切片长度: 4 + 2 + 2 + 4 + 2 + 4 = 18
    assert deliv_metrics["avg_delivered_tokens"] == pytest.approx(18.0)
    assert deliv_metrics["avg_delivered_chars"] == pytest.approx(18.0)


def test_resolve_question_slice_and_by_slice_aggregation() -> None:
    """能力分层映射按显式 slice 优先、缺省按题型确定性回落，并聚合全部 4 个标准分层至 ScoreSummary.by_slice。"""
    from app.eval.runner import render_slice_matrix_section
    from app.eval.scoring import order_slices, resolve_question_slice

    # 4 个标准分层的确定性映射
    assert resolve_question_slice("absent") == "negative_guard"
    assert resolve_question_slice("false_premise") == "negative_guard"
    for t in (
        "colloquial",
        "noisy_context",
        "symptom_to_term",
        "jargon_cross_lang",
        "implicit_constraint",
        "negation_exclusion",
        "noisy_ticket_flood",
        "slang_to_term",
        "dev_shorthand",
    ):
        assert resolve_question_slice(t) == "rewrite_target"
    for t in (
        "multi_entity_compare",
        "cross_doc_compound",
        "multi_symptom_triage",
        "cross_doc_policy_chain",
    ):
        assert resolve_question_slice(t) == "decompose_target"
    for t in (
        "exact_code",
        "model_number",
        "rare_token",
        "table_lookup",
        "noise_robust",
        "negative_scope",
        "counterfactual",
        "synonym",
        "cross_section",
    ):
        assert resolve_question_slice(t) == "core_regression"

    # 显式 slice 优先于题型默认回落；order_slices 保持标准分层顺序并将未知分层附后
    assert resolve_question_slice("exact_code", "rewrite_target") == "rewrite_target"
    assert resolve_question_slice("colloquial", "  decompose_target  ") == "decompose_target"
    assert resolve_question_slice("colloquial", "   ") == "rewrite_target"
    assert order_slices(["custom_b", "negative_guard", "core_regression", "custom_a"]) == [
        "core_regression",
        "negative_guard",
        "custom_a",
        "custom_b",
    ]

    u1 = AnswerUnit(document="d1", start=0, end=100)
    u2 = AnswerUnit(document="d2", start=0, end=100)
    cases = [
        EvalCase(
            id="q_core",
            type="exact_code",
            relevant=(u1,),
            returned=(RetrievedChunk(chunk_id="c1", document="d1", text="aaaa", start=0, end=100),),
        ),
        EvalCase(
            id="q_rewrite_default",
            type="colloquial",
            relevant=(u1,),
            returned=(RetrievedChunk(chunk_id="c1", document="d1", text="aaaa", start=0, end=100),),
        ),
        EvalCase(
            id="q_rewrite_override",
            type="exact_code",
            slice="rewrite_target",
            relevant=(u1,),
            returned=(
                RetrievedChunk(chunk_id="miss", document="d2", text="xxxx", start=0, end=100),
            ),
        ),
        EvalCase(
            id="q_decomp",
            type="cross_doc_compound",
            relevant=(u1, u2),
            returned=(RetrievedChunk(chunk_id="c1", document="d1", text="aaaa", start=0, end=100),),
        ),
        EvalCase(
            id="q_abs",
            type="absent",
            relevant=(),
            returned=(),
        ),
        EvalCase(
            id="q_abs_fp",
            type="absent",
            relevant=(),
            returned=(
                RetrievedChunk(chunk_id="fp1", document="d1", text="xxxxxx", start=0, end=50),
            ),
        ),
    ]

    cs_override = score_case(cases[2], k=5, token_counter=len)
    assert cs_override.slice == "rewrite_target"
    assert score_case(cases[4], k=5, token_counter=len).slice == "negative_guard"

    summary = score_cases(cases, k=5, token_counter=len)
    assert list(summary.by_slice.keys()) == [
        "core_regression",
        "rewrite_target",
        "decompose_target",
        "negative_guard",
    ]
    assert summary.by_slice["core_regression"]["count"] == 1
    assert summary.by_slice["core_regression"]["hit_at_1"] == pytest.approx(1.0)
    assert summary.by_slice["rewrite_target"]["count"] == 2
    assert summary.by_slice["rewrite_target"]["hit_at_1"] == pytest.approx(0.5)
    assert summary.by_slice["decompose_target"]["count"] == 1
    assert summary.by_slice["decompose_target"]["full_hit_at_k"] == pytest.approx(0.0)
    neg = summary.by_slice["negative_guard"]
    assert neg["count"] == 2
    assert neg["hit_at_1"] is None
    assert neg["hit_at_k"] is None
    assert neg["full_hit_at_k"] is None
    assert neg["mrr"] is None
    assert neg["recall_at_k"] is None
    assert neg["ndcg_at_k"] is None
    assert neg["avg_delivered_chars"] == pytest.approx(3.0)
    assert neg["avg_delivered_tokens"] == pytest.approx(3.0)
    assert neg["absent_false_positive_rate"] == pytest.approx(0.5)
    assert summary.to_dict()["by_slice"] == summary.by_slice

    matrix_md = "\n".join(render_slice_matrix_section([("stage4", summary.by_slice)], k=5))
    assert "能力分层矩阵（Stage × Slice）" in matrix_md
    assert "| `stage4` | `negative_guard` | 2 | - | - | - | - | - | - |" in matrix_md


def test_ndcg_at_k_truth_table_and_token_efficiency() -> None:
    """NDCG@k 手算真值表：单金标、多金标靠前/靠后、折叠双覆盖、重复切片不虚增、零命中/空结果与 full_hit_per_1k_tokens。"""
    import math

    u1 = AnswerUnit(document="d1", start=0, end=100)
    u2 = AnswerUnit(document="d1", start=200, end=300)

    def noise(cid: str) -> RetrievedChunk:
        return RetrievedChunk(chunk_id=cid, document="dx", text="x" * 100, start=0, end=50)

    # 1. 单金标排第 1 -> 1.0
    c_single_r1 = EvalCase(
        id="q1",
        type="exact_code",
        relevant=(u1,),
        returned=(RetrievedChunk(chunk_id="g1", document="d1", text="a" * 100, start=0, end=100),),
    )
    assert score_case(c_single_r1, k=5, token_counter=len).ndcg_at_k == pytest.approx(1.0)

    # 2. 单金标排第 2 且第 3 条重复命中同一金标 -> 不得虚增，精确等于 1 / log2(3)
    c_single_dup = EvalCase(
        id="q2",
        type="exact_code",
        relevant=(u1,),
        returned=(
            noise("n1"),
            RetrievedChunk(chunk_id="g1a", document="d1", text="a" * 100, start=0, end=100),
            RetrievedChunk(chunk_id="g1b", document="d1", text="b" * 100, start=10, end=90),
        ),
    )
    assert score_case(c_single_dup, k=5, token_counter=len).ndcg_at_k == pytest.approx(
        1.0 / math.log2(3)
    )

    # 3. 多金标(2 个)排第 1 与第 2 -> 1.0
    c_multi_top = EvalCase(
        id="q3",
        type="cross_doc_compound",
        relevant=(u1, u2),
        returned=(
            RetrievedChunk(chunk_id="g1", document="d1", text="a" * 200, start=0, end=100),
            RetrievedChunk(chunk_id="g2", document="d1", text="b" * 200, start=200, end=300),
        ),
    )
    assert score_case(c_multi_top, k=5, token_counter=len).ndcg_at_k == pytest.approx(1.0)

    # 4. 多金标(2 个)排第 3 与第 5 -> (1/log2(4) + 1/log2(6)) / (1/log2(2) + 1/log2(3))
    c_multi_late = EvalCase(
        id="q4",
        type="cross_doc_compound",
        relevant=(u1, u2),
        returned=(
            noise("n1"),
            noise("n2"),
            RetrievedChunk(chunk_id="g1", document="d1", text="a" * 100, start=0, end=100),
            noise("n3"),
            RetrievedChunk(chunk_id="g2", document="d1", text="b" * 100, start=200, end=300),
        ),
    )
    expected_late = (1.0 / math.log2(4) + 1.0 / math.log2(6)) / (
        1.0 / math.log2(2) + 1.0 / math.log2(3)
    )
    assert score_case(c_multi_late, k=5, token_counter=len).ndcg_at_k == pytest.approx(
        expected_late
    )

    # 5. 折叠单切片在 rank 1 同时覆盖 2 个金标 -> 严格上界 1.0；在 rank 2 -> 严格 < 1.0
    c_folded_r1 = EvalCase(
        id="q5",
        type="cross_doc_compound",
        relevant=(u1, u2),
        returned=(RetrievedChunk(chunk_id="big", document="d1", text="a" * 100, start=0, end=300),),
    )
    assert score_case(c_folded_r1, k=5, token_counter=len).ndcg_at_k == pytest.approx(1.0)

    c_folded_r2 = EvalCase(
        id="q6",
        type="cross_doc_compound",
        relevant=(u1, u2),
        returned=(
            noise("n1"),
            RetrievedChunk(chunk_id="big", document="d1", text="a" * 100, start=0, end=300),
        ),
    )
    expected_folded_r2 = (2.0 / math.log2(3)) / (1.0 / math.log2(2) + 1.0 / math.log2(3))
    assert score_case(c_folded_r2, k=5, token_counter=len).ndcg_at_k == pytest.approx(
        expected_folded_r2
    )

    # 6. 零命中、空返回与 absent -> 0.0
    c_zero = EvalCase(id="q7", type="exact_code", relevant=(u1,), returned=(noise("n1"),))
    c_empty = EvalCase(id="q8", type="exact_code", relevant=(u1,), returned=())
    c_abs = EvalCase(id="q9", type="absent", relevant=(), returned=(noise("n1"),))
    assert score_case(c_zero, k=5, token_counter=len).ndcg_at_k == 0.0
    assert score_case(c_empty, k=5, token_counter=len).ndcg_at_k == 0.0
    assert score_case(c_abs, k=5, token_counter=len).ndcg_at_k == 0.0

    # 7. 聚合与 full_hit_per_1k_tokens
    summary = score_cases([c_single_r1, c_multi_top], k=5, token_counter=len)
    # c_single_r1: tokens=100, full_hit=1.0; c_multi_top: tokens=400, full_hit=1.0
    # avg_tokens = 250.0, full_hit = 1.0 -> full_hit_per_1k_tokens = 1.0 / 0.25 = 4.0
    assert summary.ndcg_at_k == pytest.approx(1.0)
    assert summary.full_hit_per_1k_tokens == pytest.approx(4.0)
    d = summary.to_dict()
    assert d["ranking"]["ndcg_at_5"] == pytest.approx(1.0)
    assert d["delivered_volume"]["full_hit_per_1k_tokens"] == pytest.approx(4.0)
    assert d["by_type"]["exact_code"]["ndcg_at_k"] == pytest.approx(1.0)
    assert d["by_slice"]["decompose_target"]["ndcg_at_k"] == pytest.approx(1.0)

    # full_hit == 0 且 avg_delivered_tokens > 0 时，full_hit_per_1k_tokens 如实为 0.0
    zero_summary = score_cases([c_zero], k=5, token_counter=len)
    assert zero_summary.full_hit_per_1k_tokens == pytest.approx(0.0)
    assert zero_summary.to_dict()["delivered_volume"]["full_hit_per_1k_tokens"] == pytest.approx(
        0.0
    )

    # avg_delivered_tokens == 0 时无定义，返回 None
    empty_summary = score_cases([c_empty], k=5, token_counter=len)
    assert empty_summary.full_hit_per_1k_tokens is None
    assert empty_summary.to_dict()["delivered_volume"]["full_hit_per_1k_tokens"] is None


def test_no_content_exclusion_sequential_multihop_slice_intent_gate_and_trap_cases() -> None:
    """no_content 排除主平均并归入 negative_guard；sequential_multihop 稳定排在 decompose_target 之后；intent_gate_report 与 trap_cases 准确统计。"""
    from app.core.exceptions import ErrorCode
    from app.eval.scoring import (
        EXCLUDED_QUESTION_TYPES,
        STANDARD_SLICES,
        order_slices,
        resolve_question_slice,
    )

    assert "no_content" in EXCLUDED_QUESTION_TYPES
    assert STANDARD_SLICES == (
        "core_regression",
        "rewrite_target",
        "decompose_target",
        "sequential_multihop",
        "negative_guard",
    )
    assert resolve_question_slice("no_content") == "negative_guard"
    assert resolve_question_slice("sequential_multihop") == "sequential_multihop"
    assert order_slices(["negative_guard", "sequential_multihop", "decompose_target"]) == [
        "decompose_target",
        "sequential_multihop",
        "negative_guard",
    ]

    u1 = AnswerUnit(document="d1", start=0, end=100)
    u2 = AnswerUnit(document="d2", start=0, end=100)
    trap1 = AnswerUnit(document="d1", start=200, end=300)

    cases = [
        # 有效题 1（core_regression + trap@1 命中）
        EvalCase(
            id="q_trap",
            type="exact_code",
            relevant=(u1,),
            trap=(trap1,),
            returned=(
                RetrievedChunk(chunk_id="t1", document="d1", text="trap", start=200, end=300),
                RetrievedChunk(chunk_id="g1", document="d1", text="gold", start=0, end=100),
            ),
        ),
        # 有效题 2（sequential_multihop）
        EvalCase(
            id="q_seq",
            type="sequential_multihop",
            relevant=(u1, u2),
            returned=(
                RetrievedChunk(chunk_id="g1", document="d1", text="gold", start=0, end=100),
                RetrievedChunk(chunk_id="g2", document="d2", text="gold2", start=0, end=100),
            ),
        ),
        # 有效题 3（decompose_target，被 20033 误杀）
        EvalCase(
            id="q_false_refusal",
            type="cross_doc_compound",
            relevant=(u1,),
            returned=(),
            error_code=int(ErrorCode.QUERY_HAS_NO_CONTENT),
        ),
        # no_content 题 1（被 20033 正确拦截）
        EvalCase(
            id="q_nc_blocked",
            type="no_content",
            relevant=(),
            returned=(),
            error_code=int(ErrorCode.QUERY_HAS_NO_CONTENT),
        ),
        # no_content 题 2（未被拦截，漏放行）
        EvalCase(
            id="q_nc_leaked",
            type="no_content",
            relevant=(),
            returned=(RetrievedChunk(chunk_id="n1", document="d1", text="noise", start=0, end=50),),
        ),
    ]

    summary = score_cases(cases, k=5, token_counter=len)
    assert summary.count == 3
    assert summary.total_cases == 5
    assert summary.excluded_counts == {"no_content": 2}
    assert list(summary.by_slice.keys()) == [
        "core_regression",
        "decompose_target",
        "sequential_multihop",
        "negative_guard",
    ]
    assert summary.by_slice["sequential_multihop"]["count"] == 1
    assert summary.by_slice["sequential_multihop"]["full_hit_at_k"] == pytest.approx(1.0)
    assert summary.by_slice["negative_guard"]["count"] == 2
    assert summary.by_slice["negative_guard"]["hit_at_1"] is None

    # intent_gate_report 手算真值
    ig = summary.intent_gate_report
    assert ig["no_content_total"] == 2
    assert ig["no_content_blocked"] == 1
    assert ig["no_content_block_rate"] == pytest.approx(0.5)
    assert ig["valid_total"] == 3
    assert ig["valid_false_refusal"] == 1
    assert ig["valid_false_refusal_rate"] == pytest.approx(1.0 / 3.0)

    # trap_report 含 trap_cases
    assert summary.trap_report["total"] == 1
    assert summary.trap_report["trap_at_1_count"] == 1
    assert summary.trap_report["trap_in_top_k_count"] == 1
    assert summary.trap_report["trap_at_1_rate"] == pytest.approx(1.0)
    assert summary.trap_report["trap_cases"] == [
        {"id": "q_trap", "type": "exact_code", "trap_at_1": True, "trap_in_top_k": True}
    ]

    as_dict = summary.to_dict()
    assert as_dict["intent_gate_report"] == ig
    assert as_dict["trap_report"]["trap_cases"] == summary.trap_report["trap_cases"]
