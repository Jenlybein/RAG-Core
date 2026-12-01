"""第 13 步 · T5：`/rag/decompose` 的合并规则（纯函数缝）。

分解检索把 N 条子查询各自的内核结果合成**一份**列表。规则来自 spec：

* 按交付单元身份去重（优先 ``section_id``，没有时退到 ``chunk_id``）；
* **每条子问题保底 1 条**：一个子问题的唯一命中不许被另一个子问题的更强势命中挤掉；
* 剩余名额按子问题顺序**轮转**填满 ``top_k``；
* 每条结果带 ``matched_queries``（哪几条子问题把它顶上来的）；
* 跨子问题的 ``score`` 在契约上不可比，合并函数不重算分数，只保留代表片那条的分列字段。

真值来自 worked example（手工排好的输入与期望顺序），不从被测函数反推。
"""

from __future__ import annotations

import pytest

from app.services.decompose import merge_sub_query_results


def _row(key: str, *, score: float = 0.9, section: str | None = None) -> dict:
    return {
        "document_id": f"doc-{key}",
        "chunk_id": f"chunk-{key}",
        "kb_id": "kb-a",
        "title": "退款政策",
        "content": f"{key} 的正文。",
        "score": score,
        "section_id": section if section is not None else f"section-{key}",
        "heading_path": f"退款 > {key}",
        "vector_score": score,
        "vector_rank": 1,
    }


def test_each_sub_query_gets_a_guaranteed_slot_even_when_one_is_dominant() -> None:
    """A 有 3 条高分命中、B 只有 1 条低分命中：B 不许被挤光。"""

    a = [_row(f"a{i}", score=0.99 - i * 0.01) for i in range(3)]
    b = [_row("b0", score=0.10)]

    merged = merge_sub_query_results([("查询A", a), ("查询B", b)], top_k=4)

    keys = [row["chunk_id"] for row in merged]
    assert "chunk-b0" in keys, "B 的唯一命中必须保住一个名额"
    assert len(merged) == 4


def test_remaining_slots_are_filled_by_round_robin() -> None:
    """两份各 3 条、top_k=5：先各保底 1 条，再按 A→B→A→B 轮转补齐。"""

    a = [_row(f"a{i}", score=0.9 - i * 0.01) for i in range(3)]
    b = [_row(f"b{i}", score=0.7 - i * 0.01) for i in range(3)]

    merged = merge_sub_query_results([("查询A", a), ("查询B", b)], top_k=5)

    # 保底：A 的 a0、B 的 b0；轮转补：a1 / b1 / a2（第 5 个名额）。
    assert [row["chunk_id"] for row in merged] == [
        "chunk-a0",
        "chunk-b0",
        "chunk-a1",
        "chunk-b1",
        "chunk-a2",
    ]


def test_duplicate_units_are_delivered_once_and_record_every_matched_query() -> None:
    """同一节被两条子查询命中 → 只交付一次，``matched_queries`` 记下两条。"""

    shared = dict(_row("shared"))
    only_b = _row("b")

    merged = merge_sub_query_results(
        [("查询A", [shared]), ("查询B", [dict(shared), only_b])], top_k=5
    )

    assert [row["chunk_id"] for row in merged] == ["chunk-shared", "chunk-b"]
    assert merged[0]["matched_queries"] == ["查询A", "查询B"]
    assert merged[1]["matched_queries"] == ["查询B"]


def test_top_k_is_never_exceeded_and_no_invented_rows() -> None:
    """两条子查询各 3 条、top_k=2 → 恰好 2 条；不够时不补空行。"""

    a = [_row(f"a{i}") for i in range(3)]
    b = [_row(f"b{i}") for i in range(3)]

    assert len(merge_sub_query_results([("查询A", a), ("查询B", b)], top_k=2)) == 2
    assert len(merge_sub_query_results([("查询A", a), ("查询B", b)], top_k=99)) == 6
    assert merge_sub_query_results([("查询A", [])], top_k=5) == []


def test_a_single_sub_query_keeps_its_own_order() -> None:
    """N=1 时退化为「保序截断 top_k」，与 /rag/retrieve 的结果顺序一致。"""

    rows = [_row(f"a{i}", score=0.9 - i * 0.01) for i in range(4)]

    merged = merge_sub_query_results([("查询A", rows)], top_k=3)

    assert [row["chunk_id"] for row in merged] == ["chunk-a0", "chunk-a1", "chunk-a2"]


def test_a_row_without_an_identity_is_dropped_rather_than_guessed() -> None:
    """没有 section_id 也没有 chunk_id 的行一律丢弃（沿用 Research 的 material_key 口径）。"""

    rows = [{"content": "没有身份"}, _row("ok")]

    merged = merge_sub_query_results([("查询A", rows)], top_k=5)

    assert [row["chunk_id"] for row in merged] == ["chunk-ok"]


@pytest.mark.parametrize("top_k", [0, -1])
def test_a_non_positive_top_k_yields_nothing(top_k: int) -> None:
    assert merge_sub_query_results([("查询A", [_row("a")])], top_k=top_k) == []


def test_a_duplicate_in_a_later_round_does_not_starve_the_remaining_rows() -> None:
    """轮转中途撞到重复行时，当轮跳过它推进到下一条未交付行，不浪费该流本轮名额。"""

    shared = dict(_row("shared"))
    a = [shared, dict(shared), _row("a2"), _row("a3")]  # 第 2 条是重复的
    b = [_row("b0"), _row("b1")]

    merged = merge_sub_query_results([("查询A", a), ("查询B", b)], top_k=4)

    # 第 1 轮保底：A 的 shared、B 的 b0；
    # 第 2 轮：A 跳过已交付的 rows[1]=shared 推进到 rows[2]=a2，与 B 的 rows[1]=b1 同轮竞争，
    # 两者同分按原流序号依次交付 a2、b1，重复行不会把该流拖晚一轮或饿死后续行。
    assert [row["chunk_id"] for row in merged] == [
        "chunk-shared",
        "chunk-b0",
        "chunk-a2",
        "chunk-b1",
    ]


def test_different_section_parts_of_same_section_are_not_deduplicated() -> None:
    """同一超长叶子节切出的多段（同 ``section_id``、不同 ``section_part``）不得互吞（#246）。"""

    part0 = {**_row("p0", section="sec-long"), "section_part": 0}
    part1 = {**_row("p1", section="sec-long"), "section_part": 1}
    part0_dup = {**_row("p0-dup", section="sec-long")}  # 省略 section_part 等价于 0

    merged = merge_sub_query_results(
        [("查询A", [part0]), ("查询B", [part1, part0_dup])],
        top_k=6,
    )

    assert [(row["chunk_id"], row.get("section_part", 0)) for row in merged] == [
        ("chunk-p0", 0),
        ("chunk-p1", 1),
    ]
    assert merged[0]["matched_queries"] == ["查询A", "查询B"]
    assert merged[1]["matched_queries"] == ["查询B"]


def test_missing_section_id_falls_back_to_chunk_id_identity() -> None:
    """无 ``section_id``（如无标题文档）回落到 ``chunk_id`` 去重。"""

    a0 = {**_row("x", section=""), "section_id": None}
    b0 = {**_row("x", section=""), "section_id": None}
    b1 = {**_row("y", section=""), "section_id": None}

    merged = merge_sub_query_results([("查询A", [a0]), ("查询B", [b0, b1])], top_k=6)

    assert [row["chunk_id"] for row in merged] == ["chunk-x", "chunk-y"]
    assert merged[0]["matched_queries"] == ["查询A", "查询B"]
    assert merged[1]["matched_queries"] == ["查询B"]


def test_intra_round_orders_by_consensus_then_confidence_then_stream_index() -> None:
    """同轮内高共识 > 高重排分/排序分 > 原流序号，同时保持第 1 轮每流保底 1 条。"""

    # shared 同时出现在流 0（第 2 位）与流 1（第 1 位）→ 共识度=2；
    # a0 只在流 0，且重排分偏低（0.40）；c0 只在流 2，但重排分极高（0.96）。
    # 第 1 轮保底拿到 {a0(c=1, rr=0.40, idx=0), shared(c=2, rr=0.75, idx=1), c0(c=1, rr=0.96, idx=2)}，
    # 同轮排序后应为 shared → c0 → a0（高共识最先、高置信次之、低分流 0 保底仍在第 1 轮）。
    a = [
        {**_row("a0", score=0.40), "rerank_score": 0.40},
        {**_row("shared", score=0.70), "rerank_score": 0.70},
    ]
    b = [
        {**_row("shared", score=0.75), "rerank_score": 0.75},
        {**_row("b1", score=0.50), "rerank_score": 0.50},
    ]
    c = [
        {**_row("c0", score=0.96), "rerank_score": 0.96},
        {**_row("c1", score=0.88), "rerank_score": 0.88},
    ]

    merged = merge_sub_query_results([("查询A", a), ("查询B", b), ("查询C", c)], top_k=6)

    assert [row["chunk_id"] for row in merged] == [
        "chunk-shared",
        "chunk-c0",
        "chunk-a0",
        "chunk-c1",
        "chunk-b1",
    ]
    assert set(merged[0]["matched_queries"]) == {"查询A", "查询B"}


def test_duplicate_within_same_stream_does_not_inflate_consensus() -> None:
    """同一条子查询流内部重复出现同一交付单元，不计为跨流共识。"""

    a0_first = {**_row("a0", score=0.30), "rerank_score": 0.30}
    a0_dup_same_stream = {**_row("a0", score=0.30), "rerank_score": 0.30}
    b0 = {**_row("b0", score=0.90), "rerank_score": 0.90}

    merged = merge_sub_query_results(
        [("查询A", [a0_first, a0_dup_same_stream]), ("查询B", [b0])],
        top_k=4,
    )

    # 两者跨流共识度均为 1，按置信分 b0(0.90) 排在 a0(0.30) 前。
    assert [row["chunk_id"] for row in merged] == ["chunk-b0", "chunk-a0"]


def test_confidence_prefers_numeric_rerank_score_including_zero_over_score() -> None:
    """置信分优先取数值 ``rerank_score``（含 ``0.0``），不得回落到 ``score``。"""

    # a0 的 score 很高但 rerank_score=0.0（合法数值），不得回落到 score=0.99；
    # b0 的 score 较低但 rerank_score=0.50 > 0.0，同为已重排分桶时 b0 应排在 a0 之前。
    a = [{**_row("a0", score=0.99), "rerank_score": 0.0}]
    b = [{**_row("b0", score=0.10), "rerank_score": 0.50}]

    merged = merge_sub_query_results([("查询A", a), ("查询B", b)], top_k=4)

    assert [row["chunk_id"] for row in merged] == ["chunk-b0", "chunk-a0"]


def test_round2_skips_already_delivered_and_lets_next_undelivered_compete_in_same_round() -> None:
    """第 2 轮跳过已交付项（同时补齐 matched_queries），让该流下一条未交付高分候选在同轮参与竞争。"""

    # 第 1 轮保底交付 a0(0.80) 与 b0(0.85)；
    # 第 2 轮：流 A 下一条是低分 a1(0.40)；流 B 第 2 条是已交付的 a0（跳过并补齐查询B到 matched_queries），
    # 推进到第 3 条高分未交付 b2(0.95) 与 a1(0.40) 在第 2 轮正面竞争；top_k=3 时应选出 b2。
    a = [
        {**_row("a0", score=0.80), "rerank_score": 0.80},
        {**_row("a1", score=0.40), "rerank_score": 0.40},
    ]
    b = [
        {**_row("b0", score=0.85), "rerank_score": 0.85},
        {**_row("a0", score=0.70), "rerank_score": 0.70},
        {**_row("b2", score=0.95), "rerank_score": 0.95},
    ]

    merged = merge_sub_query_results([("查询A", a), ("查询B", b)], top_k=3)

    assert [row["chunk_id"] for row in merged] == ["chunk-a0", "chunk-b0", "chunk-b2"]
    assert merged[0]["matched_queries"] == ["查询A", "查询B"]


def test_reranked_chunk_outranks_unreranked_degraded_bm25_raw_score_in_same_round() -> None:
    """同轮内具 ``rerank_score`` 的正常流候选高于无界未重排降级分（如 BM25 ``score=18.5``）。"""

    degraded_bm25 = [_row("bm25_raw", score=18.5)]  # 降级未重排：无 rerank_score，无界原始分
    reranked_qwen = [{**_row("reranked", score=0.03), "rerank_score": 0.92}]

    merged = merge_sub_query_results(
        [("降级子查询", degraded_bm25), ("正常子查询", reranked_qwen)],
        top_k=4,
    )

    assert [row["chunk_id"] for row in merged] == ["chunk-reranked", "chunk-bm25_raw"]


def test_round_1_guarantee_still_exceeds_top_k_when_more_streams_than_top_k() -> None:
    """子查询条数大于 ``top_k`` 时第 1 轮保底仍全数交付，且按置信分排序。"""

    merged = merge_sub_query_results(
        [
            ("查询A", [_row("a0", score=0.20)]),
            ("查询B", [_row("b0", score=0.95)]),
            ("查询C", [_row("c0", score=0.60)]),
        ],
        top_k=2,
    )

    assert [row["chunk_id"] for row in merged] == ["chunk-b0", "chunk-c0", "chunk-a0"]


def test_later_round_budget_cut_keeps_highest_confidence_candidate_in_round() -> None:
    """第 2 轮起剩余配额小于本轮批次数时，优先保留本轮排序靠前的候选。"""

    a = [_row("a0", score=0.90), _row("a1", score=0.30)]
    b = [_row("b0", score=0.80), _row("b1", score=0.85)]

    # top_k=3：第 1 轮取 a0、b0；第 2 轮剩 1 个名额，在 {a1(0.30), b1(0.85)} 中取 b1。
    merged = merge_sub_query_results([("查询A", a), ("查询B", b)], top_k=3)

    assert [row["chunk_id"] for row in merged] == ["chunk-a0", "chunk-b0", "chunk-b1"]


def test_same_round_duplicate_preserves_stream_order_for_matched_queries() -> None:
    """同轮两条流命中同一节时，即使流 1 分更高，``matched_queries`` 仍保持子查询顺序。"""

    shared_a = {**_row("shared", score=0.70), "rerank_score": 0.70}
    shared_b = {**_row("shared", score=0.95), "rerank_score": 0.95}

    merged = merge_sub_query_results(
        [("查询A", [shared_a]), ("查询B", [shared_b])],
        top_k=4,
    )

    assert [row["chunk_id"] for row in merged] == ["chunk-shared"]
    assert merged[0]["matched_queries"] == ["查询A", "查询B"]
    assert merged[0]["rerank_score"] == 0.95


def test_backfill_fills_under_delivered_slots_up_to_min_fill_k() -> None:
    """主池高度重叠导致去重后不足 ``min_fill_k`` 时，从 ``backfill_results`` 轮转补齐到 ``min_fill_k``。"""

    shared1 = {**_row("s1", score=0.95), "rerank_score": 0.95}
    shared2 = {**_row("s2", score=0.90), "rerank_score": 0.90}
    shared3 = {**_row("s3", score=0.85), "rerank_score": 0.85}

    primary = [
        ("查询A", [dict(shared1), dict(shared2), dict(shared3)]),
        ("查询B", [dict(shared1), dict(shared2), dict(shared3)]),
    ]
    backfill = [
        (
            "查询A",
            [
                dict(shared1),  # 已交付，跳过并保持去重
                {**_row("a4", score=0.72), "rerank_score": 0.72},
                {**_row("a5", score=0.60), "rerank_score": 0.60},
            ],
        ),
        (
            "查询B",
            [
                {**_row("b4", score=0.80), "rerank_score": 0.80},
                {**_row("b5", score=0.65), "rerank_score": 0.65},
            ],
        ),
    ]

    merged = merge_sub_query_results(
        primary,
        top_k=6,
        backfill_results=backfill,
        min_fill_k=5,
    )

    assert [row["chunk_id"] for row in merged] == [
        "chunk-s1",
        "chunk-s2",
        "chunk-s3",
        "chunk-b4",
        "chunk-a4",
    ]
    assert merged[0]["matched_queries"] == ["查询A", "查询B"]
    assert merged[3]["matched_queries"] == ["查询B"]
    assert merged[4]["matched_queries"] == ["查询A"]


def test_backfill_does_not_trigger_when_primary_already_meets_min_fill_k() -> None:
    """主池去重后已满足 ``min_fill_k`` 时，不得引入回补池里的尾部噪声切片。"""

    primary = [
        ("查询A", [_row("a0", score=0.95), _row("a1", score=0.85), _row("a2", score=0.75)]),
        ("查询B", [_row("b0", score=0.92), _row("b1", score=0.82)]),
    ]
    backfill = [
        ("查询A", [_row("tail_a", score=0.99)]),
        ("查询B", [_row("tail_b", score=0.99)]),
    ]

    merged = merge_sub_query_results(
        primary,
        top_k=6,
        backfill_results=backfill,
        min_fill_k=5,
    )

    assert len(merged) == 5
    assert "chunk-tail_a" not in [row["chunk_id"] for row in merged]
    assert "chunk-tail_b" not in [row["chunk_id"] for row in merged]
