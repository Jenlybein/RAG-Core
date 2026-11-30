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
