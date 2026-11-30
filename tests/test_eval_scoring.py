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
