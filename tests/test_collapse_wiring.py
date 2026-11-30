"""折叠接线：同一 h2 单元的多个命中只占一个名额，同一张表的多行只占一个名额。

折叠算法本身在 `test_result_collapse.py` 里用纯函数钉死了；这里只钉**接线**——
服务层有没有把该传的东西传给折叠、有没有按 `top_k` 截断、开关有没有生效。
"""

from __future__ import annotations

import asyncio
import importlib
from types import SimpleNamespace
from typing import Any

from app.models.chunk import DEFAULT_DOC_VERSION
from app.services import result_collapse
from app.services.result_collapse import OVERFETCH_FACTOR
from tests.fake_db import AsyncSessionAdapter

TENANT = "tenant-demo"
KB = "kb-1"
DOC = "doc-1"
HEAD_A = "指南 > 上架"
HEAD_B = "指南 > 供电"
UNIT_A = result_collapse.unit_id_of(HEAD_A)
UNIT_B = result_collapse.unit_id_of(HEAD_B)


def _chunk(chunk_id: str, content: str, score: float) -> dict[str, Any]:
    return {
        "document_id": DOC,
        "chunk_id": chunk_id,
        "kb_id": KB,
        "title": "部署实施指南",
        "content": content,
        "score": score,
    }


class _Rows:
    def __init__(self, rows: list[Any]) -> None:
        self._rows = rows

    def all(self) -> list[Any]:
        return self._rows

    def __iter__(self) -> Any:
        return iter(self._rows)


class _Session:
    """按调用顺序回答：meta → 单元行（→ 可选父 h2 引言行 / 可选无标题邻居行）。

    顺序与 `collapse_results` 的调用顺序一致；用队列而不是解析 SQL，是为了让
    「多查了一次」这种回归立刻表现为 AssertionError 而不是静默通过。

    替身行上带 ``doc_version``（#174）：真行上它是一列（``chunks.doc_version``，
    NOT NULL），回查时折叠读的就是这一列——题面里 ``meta`` 里那份 JSONB 副本自
    #172 起已经不可信。替身缺这一列就不再等价于真行。
    """

    def __init__(
        self,
        *,
        metas: dict[str, dict],
        rows: list[tuple],
        parent_rows: list[tuple] | None = None,
        neighbor_rows: list[tuple] | None = None,
    ) -> None:
        self.metas = metas
        self.rows = rows
        self.parent_rows = parent_rows
        self.neighbor_rows = neighbor_rows
        self.calls = 0
        # 按调用顺序记下 SQL 文本：需要断言「这一次查的是什么」时用它。
        self.statements: list[str] = []

    def execute(self, statement: Any) -> Any:
        self.calls += 1
        self.statements.append(str(statement))
        if self.calls == 1:
            return _Rows(
                [
                    SimpleNamespace(
                        id=cid,
                        meta=meta,
                        kb_id=KB,
                        doc_version=meta.get("doc_version") or DEFAULT_DOC_VERSION,
                    )
                    for cid, meta in self.metas.items()
                ]
            )
        if self.calls == 2:
            if not self.rows and self.neighbor_rows is not None:
                return _Rows(self.neighbor_rows)
            return _Rows(self.rows)
        if self.calls == 3 and self.parent_rows is not None:
            return _Rows(self.parent_rows)
        if self.calls == 3 and self.neighbor_rows is not None:
            return _Rows(self.neighbor_rows)
        if self.calls == 4 and self.parent_rows is not None and self.neighbor_rows is not None:
            return _Rows(self.neighbor_rows)
        raise AssertionError(f"折叠路径不该再查第 {self.calls} 次")


def _run(session: _Session, chunks: list[dict], **kwargs) -> list[dict]:
    collapse = importlib.import_module("app.services.retrieval.collapse")
    # 票 #140：折叠是**检索内核**的最后一步，参数全部显式（不再吃一个值对象）——
    # 开关与条数由组合根从 ``RetrievalOptions`` 上读出来再交进去。
    call: dict[str, Any] = {
        "top_k": 5,
        "fold_to_sections": True,
        "expand_table_rows": True,
    }
    call.update(kwargs)

    async def go() -> list[dict]:
        # 第 11 步票 #127：折叠在异步栈上（``await``），会话替身因此包一层异步面。
        return await collapse.collapse_results(
            AsyncSessionAdapter(session),
            tenant_id=TENANT,
            chunks=chunks,
            **call,
        )

    return asyncio.run(go())


def _meta(heading: str, **extra: Any) -> dict:
    base = {"heading_path": heading, "chunk_type": "prose", "page": None, "doc_version": None}
    base.update(extra)
    return base


def _row(
    index: int,
    content: str,
    chunk_id: str,
    heading: str,
    kind: str = "prose",
    table_part: int = 0,
    section_part: int = 0,
) -> tuple:
    # 行形态跟 ``_group_unit_rows`` 对齐：(文档, 路径, 节段号, 序号, 正文, id, 类型, table_part)
    return (DOC, heading, section_part, index, content, chunk_id, kind, table_part)


def test_two_hits_in_one_unit_occupy_one_slot() -> None:
    """同一 h2 命中两片 → 一条结果，内容是整节。"""

    session = _Session(
        metas={
            "c-1": _meta(HEAD_A, page=3, doc_version=1),
            "c-2": _meta(HEAD_A),
        },
        rows=[
            _row(0, "第零片。", "c-0", HEAD_A),
            _row(1, "第一片。", "c-1", HEAD_A),
            _row(2, "第二片。", "c-2", HEAD_A),
        ],
    )
    chunks = [_chunk("c-1", "第一片。", 0.9), _chunk("c-2", "第二片。", 0.8)]

    results = _run(session, chunks)

    assert len(results) == 1
    assert results[0]["chunk_id"] == "c-1", "代表片是分最高的那片"
    assert results[0]["section_id"] == UNIT_A, "身份是节，不是片"
    assert results[0]["expansion"] == "parent", "叶子节段完整交付（#236）"
    assert results[0]["source_chunk_ids"] == ["c-1", "c-2"]
    assert results[0]["content"] == "第零片。\n\n第一片。\n\n第二片。"
    assert results[0]["page"] == 3 and results[0]["doc_version"] == 1
    assert results[0]["heading_path"] == HEAD_A


def test_collapsed_result_has_no_parent_or_table_field() -> None:
    """折叠后 content 就是大块，parent / table_context 是重复数据，不能露出来。"""

    session = _Session(metas={"c-1": _meta(HEAD_A)}, rows=[_row(0, "第一片。", "c-1", HEAD_A)])

    results = _run(session, [_chunk("c-1", "第一片。", 0.9)])

    assert "parent" not in results[0]
    assert "table_context" not in results[0]


def test_single_hit_in_leaf_section_delivers_whole_section_part() -> None:
    """叶子节段内命中一片时完整交付该节段，不丢弃同段其余片（#236）。"""

    session = _Session(
        metas={"c-2": _meta(HEAD_A)},
        rows=[
            _row(0, "第零片。", "c-0", HEAD_A),
            _row(1, "第一片。", "c-1", HEAD_A),
            _row(2, "第二片。", "c-2", HEAD_A),
            _row(3, "第三片。", "c-3", HEAD_A),
            _row(4, "第四片。", "c-4", HEAD_A),
        ],
    )

    results = _run(session, [_chunk("c-2", "第二片。", 0.9)])

    assert results[0]["expansion"] == "parent"
    assert results[0]["content"] == "第零片。\n\n第一片。\n\n第二片。\n\n第三片。\n\n第四片。"


def test_rows_of_one_table_occupy_one_slot() -> None:
    """同一张表的两行 → 一条结果，内容是整表。"""

    session = _Session(
        metas={
            "row-1": _meta(HEAD_A, chunk_type="table_row", table_part=1),
            "row-2": _meta(HEAD_A, chunk_type="table_row", table_part=1),
        },
        rows=[
            _row(0, "| 型号 | 价格 |\n| XR-2100 | 9600 |", "tbl", HEAD_A, "table", 1),
            _row(1, "型号=XR-2100，指导价=9600", "row-1", HEAD_A, "table_row", 1),
            _row(2, "型号=XR-2000，指导价=1280", "row-2", HEAD_A, "table_row", 1),
        ],
    )
    chunks = [
        _chunk("row-1", "型号=XR-2100，指导价=9600", 0.9),
        _chunk("row-2", "型号=XR-2000，指导价=1280", 0.8),
    ]

    results = _run(session, chunks)

    assert len(results) == 1
    assert results[0]["expansion"] == "table"
    assert "XR-2100" in results[0]["content"]
    assert len(results[0]["source_chunk_ids"]) == 2


def test_top_k_truncates_after_collapsing() -> None:
    """先折叠再截断：否则名额还是被同节碎片占着。"""

    head_c = "手册 > 概览"
    session = _Session(
        metas={
            "a-1": _meta(HEAD_A),
            "b-1": _meta(HEAD_B),
            "c-1": _meta(head_c),
        },
        rows=[
            _row(0, "甲。", "a-1", HEAD_A),
            _row(1, "乙。", "b-1", HEAD_B),
            _row(2, "丙。", "c-1", head_c),
        ],
    )
    chunks = [
        _chunk("a-1", "甲。", 0.9),
        _chunk("b-1", "乙。", 0.8),
        _chunk("c-1", "丙。", 0.7),
    ]

    results = _run(session, chunks, top_k=2)

    assert [row["chunk_id"] for row in results] == ["a-1", "b-1"]


def test_collapse_off_returns_the_raw_pieces() -> None:
    """关掉折叠时返回小片本身，不按节归组——留给「只要精确到那一行」的调用方。

    **#144 起这条分支会发两次查询**：meta（补定位字段）与父节自己的正文（父节恢复，
    ADR-0027 决策 7）。两次都**不是**单元行查询——那条用的是章节路径的**前缀匹配**
    （``LIKE``），只有折叠才需要；把父节恢复写成前缀匹配会把命中片自己再拼一遍。
    """

    session = _Session(metas={"c-1": _meta(HEAD_A), "c-2": _meta(HEAD_A)}, rows=[])

    class _TwoReads(_Session):
        def execute(self, statement: Any) -> Any:
            self.calls += 1
            self.statements.append(str(statement))
            sql = str(self.statements[-1])
            assert "LIKE" not in sql, "不折叠时不该查单元行（前缀匹配）"
            if self.calls == 1:
                return _Rows(
                    [
                        SimpleNamespace(
                            id=cid,
                            meta=meta,
                            kb_id=KB,
                            doc_version=meta.get("doc_version") or DEFAULT_DOC_VERSION,
                        )
                        for cid, meta in self.metas.items()
                    ]
                )
            assert self.calls == 2, "不折叠时最多两次读：meta 与父节正文"
            return _Rows([])  # 父节这一跑没有正文：本用例只关心小片原样返回

    chunks = [_chunk("c-1", "第一片。", 0.9), _chunk("c-2", "第二片。", 0.8)]

    results = _run(_TwoReads(metas=session.metas, rows=[]), chunks, fold_to_sections=False)

    assert [row["chunk_id"] for row in results] == ["c-1", "c-2"]
    assert [row["content"] for row in results] == ["第一片。", "第二片。"]
    assert all("section_id" not in row for row in results)


def test_overfetch_factor_is_a_constant_not_a_knob() -> None:
    """over-fetch 因子写死：15 道题的样本量下，可调旋钮必然被调成过拟合值。"""

    assert OVERFETCH_FACTOR == 3


# ─────────────────────────────────────── 叶子节 Small-to-Big 回归（#236）


def test_multi_h3_under_one_h2_never_overwrites_or_leaks_sibling() -> None:
    """同一 h2 下含两个 h3，命中第一个 h3 时必须返回第一个 h3 且绝不混入第二个 h3。"""

    head_h3_1 = "指南 > 上架 > 机架款"
    head_h3_2 = "指南 > 上架 > 壁挂款"
    # 模拟旧 Bug 现场：即便数据库返回行里同时带出两个 h3，装配层也绝不能让后一 h3 覆盖前一 h3。
    session = _Session(
        metas={"h3-1a": _meta(head_h3_1)},
        rows=[
            _row(1, "机架款第一片。", "h3-1a", head_h3_1),
            _row(2, "机架款第二片。", "h3-1b", head_h3_1),
            _row(3, "壁挂款正文。", "h3-2a", head_h3_2),
        ],
        parent_rows=[],
    )

    results = _run(session, [_chunk("h3-1a", "机架款第一片。", 0.95)])

    assert len(results) == 1
    assert results[0]["heading_path"] == head_h3_1
    assert results[0]["section_id"] == result_collapse.unit_id_of(head_h3_1)
    assert "机架款第一片。" in results[0]["content"]
    assert "机架款第二片。" in results[0]["content"]
    assert "壁挂款" not in results[0]["content"]
    # 单元查询必须精确匹配，不得用 LIKE 前缀把兄弟 h3 拉出来。
    assert "LIKE" not in session.statements[1]


def test_rows_with_same_unit_key_accumulate_instead_of_overwriting() -> None:
    """规范化后落入同一 (doc, unit_id, section_part) 的多批行必须按 chunk_index 累积，绝不覆盖。"""

    head_norm = "指南 > 上架 > 机架款"
    head_spaced = "指南  >  上架  >  机架款"
    session = _Session(
        metas={"c-1": _meta(head_norm)},
        rows=[
            _row(2, "第二片。", "c-2", head_spaced),
            _row(0, "第零片。", "c-0", head_norm),
            _row(1, "第一片。", "c-1", head_norm),
        ],
        parent_rows=[],
    )

    results = _run(session, [_chunk("c-1", "第一片。", 0.9)])

    assert results[0]["content"] == "第零片。\n\n第一片。\n\n第二片。"


def test_oversized_h3_multiple_section_parts_stay_independent() -> None:
    """超长 h3 切为多个 section_part 后，分别命中时互不覆盖、均完整交付。"""

    head_h3 = "指南 > 上架 > 机架款"
    session = _Session(
        metas={
            "p0-1": _meta(head_h3, section_part=0),
            "p1-1": _meta(head_h3, section_part=1),
        },
        rows=[
            _row(0, "第零段片一。", "p0-0", head_h3, section_part=0),
            _row(1, "第零段片二。", "p0-1", head_h3, section_part=0),
            _row(2, "第一段片一。", "p1-0", head_h3, section_part=1),
            _row(3, "第一段片二。", "p1-1", head_h3, section_part=1),
        ],
        parent_rows=[],
    )
    chunks = [_chunk("p0-1", "第零段片二。", 0.92), _chunk("p1-1", "第一段片二。", 0.85)]

    results = _run(session, chunks)

    assert len(results) == 2
    assert [r["section_part"] for r in results] == [0, 1]
    assert results[0]["content"] == "第零段片一。\n\n第零段片二。"
    assert results[1]["content"] == "第一段片一。\n\n第一段片二。"


def test_h3_hit_prepends_parent_h2_intro_and_respects_budget_priority() -> None:
    """命中 h3 时自动回查父 h2 引言并前置；超预算时先裁父引言，绝不裁命中片。"""

    head_h2 = "指南 > 上架"
    head_h3 = "指南 > 上架 > 机架款"
    session = _Session(
        metas={"h3-1": _meta(head_h3)},
        rows=[
            _row(1, "机架款命中片。", "h3-1", head_h3),
            _row(2, "机架款同节片。", "h3-2", head_h3),
        ],
        parent_rows=[(DOC, head_h2, 0, "父级上架通用引言。")],
    )

    results = _run(session, [_chunk("h3-1", "机架款命中片。", 0.9)], max_unit_chars=200)

    assert len(results) == 1
    assert results[0]["heading_path"] == head_h3
    assert results[0]["content"] == "父级上架通用引言。\n\n机架款命中片。\n\n机架款同节片。"
    assert results[0]["truncated"] is False

    # 预算收紧到刚好只够本节两片（16 字）：省略父引言，完整保住本节两片且不误报 truncated。
    session_tight = _Session(
        metas={"h3-1": _meta(head_h3)},
        rows=[
            _row(1, "机架款命中片。", "h3-1", head_h3),
            _row(2, "机架款同节片。", "h3-2", head_h3),
        ],
        parent_rows=[(DOC, head_h2, 0, "父级上架通用引言。")],
    )
    tight = _run(session_tight, [_chunk("h3-1", "机架款命中片。", 0.9)], max_unit_chars=16)
    assert tight[0]["content"] == "机架款命中片。\n\n机架款同节片。"
    assert tight[0]["truncated"] is False


def test_parent_h2_intro_statement_and_neighbor_statement_exclude_table_row() -> None:
    """父 h2 引言查询与无标题 ±1 邻居查询都必须排除合成 table_row 投影行。"""
    from sqlalchemy.dialects import postgresql

    from app.repositories import chunk_repository

    pg_dialect = postgresql.dialect()
    parent_sql = str(
        chunk_repository.build_parent_rows_statement(
            tenant_id=TENANT,
            document_ids=[DOC],
            heading_paths=["指南 > 上架"],
        ).compile(dialect=pg_dialect, compile_kwargs={"literal_binds": True})
    )
    neighbor_sql = str(
        chunk_repository.build_neighbor_rows_statement(
            tenant_id=TENANT,
            targets=[(DOC, 1)],
        ).compile(dialect=pg_dialect, compile_kwargs={"literal_binds": True})
    )

    for sql in (parent_sql, neighbor_sql):
        assert "(chunks.metadata ->> 'chunk_type') IS NULL" in sql
        assert "(chunks.metadata ->> 'chunk_type') != 'table_row'" in sql

    # 端到端接线验证：父 h2 引言含表格时（SQL 已排除 table_row），只拼父引言正文与整表，不混入行级片。
    head_h2 = "指南 > 上架"
    head_h3 = "指南 > 上架 > 机架款"
    session = _Session(
        metas={"h3-1": _meta(head_h3)},
        rows=[_row(3, "机架款安装步骤。", "h3-1", head_h3)],
        parent_rows=[
            (DOC, head_h2, 0, "通用上架说明。"),
            (DOC, head_h2, 1, "| 型号 | 配件 |\n| --- | --- |\n| XR-2100 | 导轨 |"),
        ],
    )
    results = _run(session, [_chunk("h3-1", "机架款安装步骤。", 0.9)], max_unit_chars=400)
    assert len(results) == 1
    assert "通用上架说明。" in results[0]["content"]
    assert "| XR-2100 | 导轨 |" in results[0]["content"]
    assert "机架款安装步骤。" in results[0]["content"]
    assert "型号=XR-2100" not in results[0]["content"]


def test_untitled_neighbor_window_boundaries_adjacent_hits_and_table_row_exclusion() -> None:
    """覆盖无标题 ±1 邻居边界：chunk_index=0 / 末片 / 同文档相邻双命中 / table_row 与 bool 排除。"""

    # 1) 文档首片 (chunk_index=0) 与相邻命中 (chunk_index=1) 各自按 ±1 窗口展开
    session_adj = _Session(
        metas={
            "c-0": _meta("", chunk_index=0, split_strategy="size"),
            "c-1": _meta("", chunk_index=1, split_strategy="size"),
        },
        rows=[],
        neighbor_rows=[
            (DOC, 0, "第零片。", "c-0"),
            (DOC, 1, "第一片。", "c-1"),
            (DOC, 2, "第二片。", "c-2"),
        ],
    )
    adj_results = _run(
        session_adj,
        [_chunk("c-0", "第零片。", 0.95), _chunk("c-1", "第一片。", 0.85)],
    )
    assert len(adj_results) == 2
    assert adj_results[0]["content"] == "第零片。\n\n第一片。"
    assert adj_results[1]["content"] == "第零片。\n\n第一片。\n\n第二片。"

    # 2) 文档末片（右侧无邻居）
    session_last = _Session(
        metas={"c-9": _meta("", chunk_index=9, split_strategy="size")},
        rows=[],
        neighbor_rows=[
            (DOC, 8, "第八片。", "c-8"),
            (DOC, 9, "第九片。", "c-9"),
        ],
    )
    last_results = _run(session_last, [_chunk("c-9", "第九片。", 0.9)])
    assert last_results[0]["content"] == "第八片。\n\n第九片。"
    assert last_results[0]["expansion"] == "neighbors"

    # 3) 无标题 table_row 与 bool chunk_index 都不得送入邻居查询（只发 1 次 meta 查询）
    session_skip = _Session(
        metas={
            "row-1": _meta("", chunk_type="table_row", chunk_index=1, table_part=1),
            "bad-idx": _meta("", chunk_index=True),
        },
        rows=[],
    )
    skip_results = _run(
        session_skip,
        [
            _chunk("row-1", "型号=XR-2100", 0.9),
            _chunk("bad-idx", "脏索引片。", 0.8),
        ],
        expand_table_rows=False,
    )
    assert session_skip.calls == 1, "无标题 table_row 与 bool chunk_index 不应触发邻居查询"
    assert [r["content"] for r in skip_results] == ["型号=XR-2100", "脏索引片。"]
    assert all(r["expansion"] == "chunk" for r in skip_results)


def test_untitled_size_chunk_expands_via_plus_minus_one_neighbor_window() -> None:
    """无标题 / size 固定切块在开启折叠时，走 ±1 邻居滑动窗口扩展并受预算限制。"""

    session = _Session(
        metas={"c-2": _meta("", chunk_index=2, split_strategy="size")},
        rows=[],
        neighbor_rows=[
            (DOC, 1, "上一片内容。", "c-1"),
            (DOC, 2, "命中片内容。", "c-2"),
            (DOC, 3, "下一片内容。", "c-3"),
        ],
    )

    results = _run(session, [_chunk("c-2", "命中片内容。", 0.9)])

    assert len(results) == 1
    assert results[0]["expansion"] == "neighbors"
    assert results[0]["section_id"] is None
    assert results[0]["heading_path"] is None
    assert results[0]["content"] == "上一片内容。\n\n命中片内容。\n\n下一片内容。"
    # 邻居查询必须带当前稿与当前代过滤。
    assert "chunks.doc_version = documents.current_version" in session.statements[1]
    assert "chunks.generation = documents.current_index_generation" in session.statements[1]
