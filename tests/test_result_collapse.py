"""折叠纯函数的行为契约。

这层没有 IO，所以每个场景都能用手写数据钉死。改折叠规则时会立刻有一条测试红。

**单元由完整叶子节 `heading_path` 与 `section_part` 决定**（ADR-0013 叶子节修订）——
不再强行按 `h2` 前两段归组，避免同一 `h2` 下多个 `h3` 兄弟子节互相覆盖或混入无关噪音。
"""

from __future__ import annotations

import pytest

from app.services.result_collapse import (
    EXPANSION_CHUNK,
    EXPANSION_NEIGHBORS,
    EXPANSION_PARENT,
    EXPANSION_TABLE,
    Hit,
    collapse,
    UNIT_CHUNK,
    UNIT_SECTION,
    UNIT_TABLE,
    UnitKey,
    parent_intro_path_of,
    unit_id_of,
    unit_key,
    unit_path_of,
)

DOC = "doc-1"
HEAD_A = "指南 > 上架"
HEAD_B = "指南 > 供电"
HEAD_C = "手册 > 概览"
UNIT_A = unit_id_of(HEAD_A)
UNIT_B = unit_id_of(HEAD_B)
UNIT_C = unit_id_of(HEAD_C)


def _hit(
    chunk_id: str,
    score: float,
    *,
    chunk_type: str = "prose",
    heading: str = HEAD_A,
    section_id: str = "s" * 8,
    table_part: int = 0,
    section_part: int = 0,
    content: str | None = None,
    document_id: str = DOC,
) -> Hit:
    return Hit(
        chunk_id=chunk_id,
        document_id=document_id,
        score=score,
        content=content if content is not None else f"{chunk_id} 的正文。",
        chunk_type=chunk_type,
        section_id=section_id,
        parent_section_id="h1" * 4,
        table_part=table_part,
        section_part=section_part,
        heading_path=heading,
    )


def _rows(*triples: tuple[int, str, str]) -> tuple[tuple[int, str, str], ...]:
    return tuple(triples)


def test_three_pieces_of_one_unit_collapse_into_one_result() -> None:
    """同一个 h2 单元的三个片只占一个名额，代表片是分最高的那片。"""

    hits = [_hit("c-1", 0.9), _hit("c-2", 0.7), _hit("c-3", 0.5)]

    units = collapse(
        hits,
        sections={
            UnitKey(UNIT_SECTION, DOC, UNIT_A): _rows(
                (0, "第一片。", "c-1"),
            )
        },
    )

    assert len(units) == 1
    assert units[0].chunk_id == "c-1"
    assert units[0].score == 0.9
    assert units[0].section_id == UNIT_A
    assert units[0].source_chunk_ids == ("c-1", "c-2", "c-3")


def test_two_h3_sections_of_one_h2_are_separate_units() -> None:
    """同一 h2 下的两个 h3 各自成独立交付单元，绝不互相覆盖或混入兄弟子节。"""

    head_h3_a = "指南 > 上架 > 机架款"
    head_h3_b = "指南 > 上架 > 壁挂款"
    uid_a = unit_id_of(head_h3_a)
    uid_b = unit_id_of(head_h3_b)
    hits = [
        _hit("a-1", 0.9, heading=head_h3_a),
        _hit("a-2", 0.8, heading=head_h3_b),
        _hit("b-1", 0.7, heading=HEAD_B),
    ]
    sections = {
        UnitKey(UNIT_SECTION, DOC, uid_a): _rows((0, "机架款安装说明。", "a-1")),
        UnitKey(UNIT_SECTION, DOC, uid_b): _rows((1, "壁挂款安装说明。", "a-2")),
        UnitKey(UNIT_SECTION, DOC, UNIT_B): _rows((2, "供电说明。", "b-1")),
    }

    units = collapse(hits, sections=sections)

    assert [unit.section_id for unit in units] == [uid_a, uid_b, UNIT_B]
    assert [unit.heading_path for unit in units] == [head_h3_a, head_h3_b, HEAD_B]
    assert "机架款安装说明" in units[0].content
    assert "壁挂款" not in units[0].content


def test_two_h2_sections_of_one_document_are_separate_units() -> None:
    """同一篇文档里的两个 h2 是**两个**单元，不能被并成一个。"""

    hits = [_hit("a-1", 0.9, heading=HEAD_A), _hit("b-1", 0.8, heading=HEAD_B)]

    units = collapse(hits)

    assert len(units) == 2


def test_h3_and_its_parent_h2_are_separate_units() -> None:
    """h3 子节与父 h2 引言正文是不同叶子路径，各自成单元。"""

    hits = [
        _hit("deep", 0.9, heading="指南 > 上架 > 机架款"),
        _hit("flat", 0.8, heading="指南 > 上架"),
    ]

    assert unit_key(hits[0]) != unit_key(hits[1])


def test_multiple_pieces_of_one_unit_deliver_whole_section_part() -> None:
    """同一叶子节段命中多片时完整交付该节段（索引期已按 section_part 封顶）。"""

    rows = _rows(
        (0, "第零片。", "c-0"),
        (1, "第一片。", "c-1"),
        (2, "第二片。", "c-2"),
        (3, "第三片。", "c-3"),
        (4, "第四片。", "c-4"),
    )
    hits = [_hit("c-1", 0.9), _hit("c-3", 0.8)]

    units = collapse(hits, sections={UnitKey(UNIT_SECTION, DOC, UNIT_A): rows})

    assert units[0].expansion == EXPANSION_PARENT
    assert units[0].content == "第零片。\n\n第一片。\n\n第二片。\n\n第三片。\n\n第四片。"
    assert units[0].truncated is False


def test_single_hit_in_leaf_section_delivers_whole_section_part() -> None:
    """叶子节段内命中一片时交付整段上下文（不再因 ±1 窗口丢掉本段其余片）。"""

    rows = _rows(
        (0, "第零片。", "c-0"),
        (1, "第一片。", "c-1"),
        (2, "第二片。", "c-2"),
        (3, "第三片。", "c-3"),
    )
    hits = [_hit("c-1", 0.9)]

    units = collapse(hits, sections={UnitKey(UNIT_SECTION, DOC, UNIT_A): rows})

    assert units[0].expansion == EXPANSION_PARENT
    assert units[0].content == "第零片。\n\n第一片。\n\n第二片。\n\n第三片。"
    assert units[0].truncated is False


def test_rows_of_one_table_collapse_into_one_unit() -> None:
    """同一张表的 4 个行级片折叠成 1 个单元，内容取整表。"""

    table_key = UnitKey(UNIT_TABLE, DOC, UNIT_A, "1")
    hits = [
        _hit("row-1", 0.95, chunk_type="table_row", table_part=1),
        _hit("row-2", 0.93, chunk_type="table_row", table_part=1),
        _hit("row-3", 0.9, chunk_type="table_row", table_part=1),
        _hit("row-4", 0.88, chunk_type="table_row", table_part=1),
    ]

    units = collapse(hits, tables={table_key: "| 型号 | 价格 |\n| XR-2100 | 9600 |"})

    assert len(units) == 1
    assert units[0].expansion == EXPANSION_TABLE
    assert units[0].is_table
    assert "XR-2100" in units[0].content
    assert units[0].chunk_id == "row-1"
    assert len(units[0].source_chunk_ids) == 4


def test_two_different_tables_stay_separate() -> None:
    """不同 table_part 是两张表，不能被并成一个名额。"""

    hits = [
        _hit("row-a", 0.9, chunk_type="table_row", table_part=1),
        _hit("row-b", 0.8, chunk_type="table_row", table_part=2),
    ]
    tables = {
        UnitKey(UNIT_TABLE, DOC, UNIT_A, "1"): "表一",
        UnitKey(UNIT_TABLE, DOC, UNIT_A, "2"): "表二",
    }

    units = collapse(hits, tables=tables)

    assert len(units) == 2
    assert [unit.content for unit in units] == ["表一", "表二"]


def test_hits_across_two_units_each_get_their_own_window() -> None:
    """跨两个单元时各自成单元，但**不再**「每一节都给整节」（第 16 步 #207）。

    跨节的「多节上下文」已经靠返回多条结果实现了；再让每节各自膨胀一次，
    只会让总字数随命中分散程度线性放大。
    """

    hits = [
        _hit("a-1", 0.9, heading=HEAD_A),
        _hit("b-1", 0.85, heading=HEAD_B),
    ]
    sections = {
        UnitKey(UNIT_SECTION, DOC, UNIT_A): _rows(
            (0, "甲节第零片。", "a-0"), (1, "甲节第一片。", "a-1")
        ),
        UnitKey(UNIT_SECTION, DOC, UNIT_B): _rows((2, "乙节正文。", "b-1")),
    }

    units = collapse(hits, sections=sections)

    assert len(units) == 2
    assert all(unit.expansion == EXPANSION_PARENT for unit in units)
    assert units[0].content == "甲节第零片。\n\n甲节第一片。"
    assert units[1].content == "乙节正文。"


def test_chunk_without_heading_stands_alone() -> None:
    """无标题文档没有章节，每片各自成单元——不造一个假单元。"""

    hits = [_hit("c-1", 0.9, heading=""), _hit("c-2", 0.8, heading="")]

    units = collapse(hits)

    assert len(units) == 2
    assert [unit.chunk_id for unit in units] == ["c-1", "c-2"]


def test_collapsed_order_follows_first_appearance() -> None:
    """折叠后的顺序沿用调用方排好的次序，不重新排序。"""

    hits = [
        _hit("b-1", 0.9, heading=HEAD_B),
        _hit("a-1", 0.8, heading=HEAD_A),
        _hit("b-2", 0.7, heading=HEAD_B),
    ]
    sections = {
        UnitKey(UNIT_SECTION, DOC, UNIT_B): _rows((0, "乙一。", "b-1"), (1, "乙二。", "b-2")),
        UnitKey(UNIT_SECTION, DOC, UNIT_A): _rows((2, "甲一。", "a-1")),
    }

    units = collapse(hits, sections=sections)

    assert [unit.chunk_id for unit in units] == ["b-1", "a-1"]


def test_mixed_table_rows_and_section_pieces() -> None:
    """同表多行与同节多片同时出现时，各自折成一个名额，且互不吞并。"""

    hits = [
        _hit("row-1", 0.95, chunk_type="table_row", table_part=1),
        _hit("row-2", 0.9, chunk_type="table_row", table_part=1),
        _hit("p-1", 0.8),
        _hit("p-2", 0.7),
    ]
    tables = {UnitKey(UNIT_TABLE, DOC, UNIT_A, "1"): "整表"}
    sections = {
        UnitKey(UNIT_SECTION, DOC, UNIT_A): _rows((0, "正文一。", "p-1"), (1, "正文二。", "p-2"))
    }

    units = collapse(hits, sections=sections, tables=tables)

    assert len(units) == 2
    assert units[0].is_table and units[0].content == "整表"
    assert not units[1].is_table and units[1].content == "正文一。\n\n正文二。"


def test_missing_content_falls_back_to_the_hits_themselves() -> None:
    """取不到同节内容时用命中片自身拼；绝不返回空内容。"""

    hits = [_hit("c-1", 0.9, content="只有我这一片。")]

    units = collapse(hits, sections={})

    assert units[0].content == "只有我这一片。"
    assert units[0].expansion == EXPANSION_CHUNK


def test_top_k_truncates_after_collapsing() -> None:
    """截断发生在折叠之后——先折再数，否则名额还是被同节碎片占着。"""

    hits = [
        _hit("a-1", 0.9, heading=HEAD_A),
        _hit("b-1", 0.8, heading=HEAD_B),
        _hit("c-1", 0.7, heading=HEAD_C),
    ]

    assert len(collapse(hits, top_k=2)) == 2


def test_merge_table_rows_off_keeps_each_row() -> None:
    """关掉合并时行级片各自成单元，但身份仍是它所属的节，不是 chunk id。"""

    hits = [
        _hit("row-1", 0.9, chunk_type="table_row", table_part=1, section_id="s-1"),
        _hit("row-2", 0.8, chunk_type="table_row", table_part=1, section_id="s-1"),
    ]

    units = collapse(hits, merge_table_rows=False)

    assert len(units) == 2
    assert all(unit.section_id == "s-1" for unit in units), "身份不能回落成 chunk id"


def test_empty_input_yields_nothing() -> None:
    assert collapse([]) == []


@pytest.mark.parametrize(
    ("hit", "expected"),
    [
        (_hit("c-1", 0.9), UnitKey(UNIT_SECTION, DOC, UNIT_A)),
        (
            _hit("row-1", 0.9, chunk_type="table_row", table_part=3),
            UnitKey(UNIT_TABLE, DOC, UNIT_A, "3"),
        ),
        (_hit("c-2", 0.9, heading=""), UnitKey(UNIT_CHUNK, DOC, "c-2")),
    ],
)
def test_unit_key_rules(hit: Hit, expected: tuple) -> None:
    assert unit_key(hit) == expected


@pytest.mark.parametrize(
    ("heading", "expected"),
    [
        ("指南 > 上架", "指南 > 上架"),
        ("指南 > 上架 > 机架款", "指南 > 上架 > 机架款"),
        ("指南 > 上架 > 供电 > 空开", "指南 > 上架 > 供电 > 空开"),
        ("  指南  >  上架  >  机架款  ", "指南 > 上架 > 机架款"),
        ("只管一章", "只管一章"),
        ("", ""),
    ],
)
def test_unit_path_of_preserves_full_leaf_path(heading: str, expected: str) -> None:
    assert unit_path_of(heading) == expected


@pytest.mark.parametrize(
    ("heading", "expected"),
    [
        ("指南 > 上架 > 机架款", "指南 > 上架"),
        # 即使历史索引遗留 4 段路径，也纵深防御只指向父 h2（前两段）
        ("指南 > 上架 > 供电 > 空开", "指南 > 上架"),
        ("指南 > 上架", None),
        ("只管一章", None),
        ("", None),
    ],
)
def test_parent_intro_path_of_only_returns_non_h1_parent(
    heading: str, expected: str | None
) -> None:
    assert parent_intro_path_of(heading) == expected


# ─────────────────────────────────────────── 硬上限（第 16 步 #207）


def test_the_content_is_capped_and_flagged() -> None:
    """超过 ``max_unit_chars`` 时从两端收缩，并置 ``truncated``。

    没有这条闸门时，一节命中多片就返回整节，实测上万字——而整条链路上没有任何上限。
    """

    rows = _rows(
        *(
            (index, f"第{index}片，每片四十个字符的字样占位字。" * 2, f"c-{index}")
            for index in range(8)
        )
    )
    hits = [_hit("c-3", 0.9)]

    units = collapse(hits, sections={UnitKey(UNIT_SECTION, DOC, UNIT_A): rows}, max_unit_chars=80)

    assert len(units[0].content) <= 80
    assert units[0].truncated is True, "裁过就要说出来，否则调用方会把片段当全文"
    assert "c-3" in units[0].source_chunk_ids, "命中片仍是这条的身份"


def test_a_single_oversized_piece_is_hard_truncated() -> None:
    """一片就比预算长时硬截：这是唯一允许「断在半句」的情况。"""

    rows = _rows((0, "很长的正文。" * 200, "c-0"))
    hits = [_hit("c-0", 0.9)]

    units = collapse(hits, sections={UnitKey(UNIT_SECTION, DOC, UNIT_A): rows}, max_unit_chars=100)

    assert len(units[0].content) == 100
    assert units[0].truncated is True


def test_a_table_that_is_too_long_is_capped_too() -> None:
    """整表单元也受同一个上限：它就是另一条 ``content`` 的来源。"""

    rows = [_hit("row-1", 0.9, chunk_type="table_row", table_part=1)]
    tables = {UnitKey(UNIT_TABLE, DOC, UNIT_A, "1"): "表格正文。" * 300}

    units = collapse(rows, tables=tables, max_unit_chars=80)

    assert len(units[0].content) <= 80
    assert units[0].truncated is True


def test_a_hit_that_is_not_in_the_rows_falls_back_to_the_whole_unit() -> None:
    """命中片的 id 在节内找不到（索引刚更新过、行已换稿）时退回整节。

    这是唯一还保留「整节」形态的地方：此时没有位置可以算覆盖区间，与其造一个
    假窗口，不如把这一节原样交出去——并且它同样受上限管（``truncated`` 会说）。
    """

    rows = _rows((0, "第零片。", "c-0"), (1, "第一片。", "c-1"))
    hits = [_hit("c-9", 0.9)]

    units = collapse(hits, sections={UnitKey(UNIT_SECTION, DOC, UNIT_A): rows})

    assert units[0].expansion == EXPANSION_PARENT
    assert units[0].content == "第零片。\n\n第一片。"


def test_two_parts_of_one_section_are_two_units() -> None:
    """同一个 h2 的两个**节段**是两个单元，不并回一条（第 16 步 #207）。

    这是切段的意义所在：切了却在折叠时并回去，等于没切，响应照样上万字。
    """

    hits = [
        _hit("a-1", 0.9, heading=HEAD_A, section_part=0),
        _hit("a-9", 0.8, heading=HEAD_A, section_part=1),
    ]
    key0 = UnitKey(UNIT_SECTION, DOC, UNIT_A, "", 0)
    key1 = UnitKey(UNIT_SECTION, DOC, UNIT_A, "", 1)
    sections = {
        key0: _rows((0, "第一段正文。", "a-1")),
        key1: _rows((5, "第二段正文。", "a-9")),
    }

    units = collapse(hits, sections=sections)

    assert len(units) == 2, "两段各占一个名额"
    assert [unit.section_part for unit in units] == [0, 1]
    assert units[0].content == "第一段正文。"
    assert units[1].content == "第二段正文。"


# ─────────────────────────────────────── 叶子节父 h2 引言与无标题 ±1 滑动窗口（#236）


def test_parent_h2_intro_is_prepended_when_within_budget() -> None:
    """命中 h3 且预算充足时，父 h2 引言正文拼在叶子节正文之前。"""

    head_h3 = "指南 > 上架 > 机架款"
    key = UnitKey(UNIT_SECTION, DOC, unit_id_of(head_h3))
    hits = [_hit("h3-1", 0.9, heading=head_h3)]
    sections = {key: _rows((1, "机架款需要双人抬装。", "h3-1"))}
    parent_intros = {key: "本节介绍设备上架前的通用准备。"}

    units = collapse(hits, sections=sections, parent_intros=parent_intros, max_unit_chars=200)

    assert len(units) == 1
    assert units[0].heading_path == head_h3
    assert units[0].content == "本节介绍设备上架前的通用准备。\n\n机架款需要双人抬装。"
    assert units[0].truncated is False


def test_parent_h2_intro_is_trimmed_before_section_chunks() -> None:
    """超预算时严格按「命中片 > 本节其余片 > 父 h2 引言」收缩：先裁/舍弃父引言。"""

    head_h3 = "指南 > 上架 > 机架款"
    key = UnitKey(UNIT_SECTION, DOC, unit_id_of(head_h3))
    hits = [_hit("h3-1", 0.9, heading=head_h3)]
    # 命中片 10 字 + 兄弟片 10 字 + "\n\n"(2) = 22 字；父引言 30 字。
    sections = {
        key: _rows(
            (1, "机架款命中片内容一。", "h3-1"),
            (2, "机架款同节兄弟片二。", "h3-2"),
        )
    }
    parent_intros = {key: "父引言很长" * 6}

    # 预算 24 字：刚好容纳整节（22 字），不够放父引言 + 分隔符 → 完整保住本节两片，省略父引言，
    # 且叶子节正文完整交付，不误报 truncated。
    units = collapse(hits, sections=sections, parent_intros=parent_intros, max_unit_chars=24)

    assert len(units[0].content) <= 24
    assert "机架款命中片内容一。" in units[0].content
    assert "机架款同节兄弟片二。" in units[0].content
    assert "父引言" not in units[0].content
    assert units[0].truncated is False

    # 预算 30 字：剩余 6 字（< 16 最小可读长度）→ 不拼接残缺父引言碎片，叶子节完整交付且 truncated=False。
    units_tiny_gap = collapse(
        hits, sections=sections, parent_intros=parent_intros, max_unit_chars=30
    )
    assert units_tiny_gap[0].content == "机架款命中片内容一。\n\n机架款同节兄弟片二。"
    assert units_tiny_gap[0].truncated is False

    # 预算 44 字：本节 22 字 + 分隔符 2 字，剩余 20 字（>= 16）→ 拼接父引言前缀，叶子节仍完整故 truncated=False。
    units_partial = collapse(
        hits, sections=sections, parent_intros=parent_intros, max_unit_chars=44
    )
    assert len(units_partial[0].content) <= 44
    assert units_partial[0].content.endswith("机架款命中片内容一。\n\n机架款同节兄弟片二。")
    assert units_partial[0].content.startswith("父引言")
    assert units_partial[0].truncated is False

    # 预算 15 字：连本节兄弟片都装不下 → 优先保住命中片，裁掉同节兄弟片与父引言，此时叶子节被裁故 truncated=True。
    units_tight = collapse(hits, sections=sections, parent_intros=parent_intros, max_unit_chars=15)
    assert units_tight[0].content == "机架款命中片内容一。"
    assert units_tight[0].truncated is True


def test_tiny_parent_intro_stub_is_skipped_without_marking_intact_leaf_truncated() -> None:
    """父引言含标题行且剩余预算仅够残缺标记（如 '## '）时直接跳过，绝不拼残片且不误置 truncated。"""

    head_h3 = "指南 > 上架 > 机架款"
    key = UnitKey(UNIT_SECTION, DOC, unit_id_of(head_h3))
    leaf_text = "机架款安装步骤正文说明。"  # 12 字
    hits = [_hit("h3-1", 0.9, heading=head_h3, content=leaf_text)]
    sections = {key: _rows((1, leaf_text, "h3-1"))}
    parent_intros = {key: "## 上架通用准备\n\n本节介绍安装前必备工具与接地检查规范。"}

    # 剩余预算 = 18 - 12 - 2 = 4 字（若不拦截会拼出 "## 上"）
    units = collapse(hits, sections=sections, parent_intros=parent_intros, max_unit_chars=18)

    assert len(units) == 1
    assert units[0].content == leaf_text
    assert "## " not in units[0].content
    assert units[0].truncated is False


def test_untitled_chunk_expands_with_plus_minus_one_neighbors_within_budget() -> None:
    """无标题 / size 固定切块在开启折叠时，以命中片 ±1 滑动窗口扩展并受预算约束。"""

    hits = [_hit("c-2", 0.9, heading="", section_id="")]
    key = UnitKey(UNIT_CHUNK, DOC, "c-2")
    sections = {
        key: _rows(
            (1, "前一片正文。", "c-1"),
            (2, "命中片正文。", "c-2"),
            (3, "后一片正文。", "c-3"),
        )
    }

    units = collapse(hits, sections=sections, max_unit_chars=200)

    assert len(units) == 1
    assert units[0].expansion == EXPANSION_NEIGHBORS
    assert units[0].section_id == ""
    assert units[0].content == "前一片正文。\n\n命中片正文。\n\n后一片正文。"
    assert units[0].truncated is False

    # 预算只够保住命中片时，裁掉两侧邻居。
    units_capped = collapse(hits, sections=sections, max_unit_chars=8)
    assert units_capped[0].content == "命中片正文。"
    assert units_capped[0].truncated is True
