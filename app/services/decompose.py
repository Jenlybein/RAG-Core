"""问题分解后检索：把 N 条子查询的内核结果合成**一份**交付单元列表。

第 13 步新增的 `/rag/decompose` 与「改写」的关键差别就在这里：改写是**同一个问题的两种
说法**，两句向量召回可以并成一个池、去重取优；分解是**几个不同的问题**，一个池会让
A 子问题的高分命中把 B 子问题的唯一命中挤掉——而「别漏」正是分解存在的理由。

所以合并按**每条子问题各保底一个名额**，再按轮次填满 ``top_k``；同时在同一轮产出的候选
内部，按「跨子查询共同命中数（共识度）优先、重排分/排序分次之、原始流序号兜底」排序
（#249 / #250），既保底不漏，又避免低置信首子查询长期占据全局第 1 位：

1. 每条子查询的结果先按自己的顺序保序（``sub_results`` 组内顺序不被改写）；
2. 按交付单元身份去重（优先 ``(section_id, section_part)``，没有时退到 ``chunk_id``），
   并预统计每个交付单元跨不同子查询流出现的总次数 ``consensus_count``；
3. 第 1 轮：每条子查询各交出自己的第 1 条（**保底**，不受 ``top_k`` 截断），轮内按
   ``(-consensus_count, -has_rerank_score, -score_val, stream_index)`` 排入全局列表；
4. 之后各轮：每条流跳过已交付项（同时补齐 ``matched_queries``）直到取到下一条未交付候选，
   轮内同样按共识度与分桶置信分排序，直到 ``top_k`` 填满或都没料；
5. 每条结果补 ``matched_queries``：所有把它顶上来的子查询原句。

**保底优先于条数上限**：子问题有 4 条而 ``top_k=2`` 时，返回的是 4 条而不是 2 条。这不是
越界，而是这条端点唯一的存在理由——「别漏」比「别多」重要：把 B 子问题唯一的命中砍掉，
调用方拿到的就是一份看起来完整、其实只有一个子问题被回答了的列表。去重之后如果多条子
问题命中同一个交付单元，条数自然会收敛，所以「保底」不会真的放大结果集，它只是不让某条
子问题的最后一根线索被名额挤掉。

**跨子问题的 ``score`` 仍不作绝对阈值**：合并函数不重算分数，只在「同一轮候选之间」借
``rerank_score``（缺省回落 ``score``）与跨流共识度决定先后顺序，并保留代表片的分列字段。
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any


def _identity_of(row: Mapping[str, Any]) -> str | None:
    """交付单元去重身份键：优先 ``(section_id, section_part)``，缺失 ``section_id`` 时回落 ``chunk_id``。

    超长叶子节在索引期会被切成多段（``section_part=0, 1, ...``），它们共享 ``section_id``
    但属于不同交付单元，必须带入 ``section_part`` 防止多段互吞（#246）。
    """

    section_id = row.get("section_id")
    if isinstance(section_id, str) and section_id:
        raw_part = row.get("section_part")
        part = raw_part if isinstance(raw_part, int) and not isinstance(raw_part, bool) else 0
        return f"{section_id}#{part}"
    chunk_id = row.get("chunk_id")
    if isinstance(chunk_id, str) and chunk_id:
        return chunk_id
    return None


def _as_finite_float(value: Any) -> float | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        as_float = float(value)
        if math.isfinite(as_float):
            return as_float
    return None


def _confidence_score(row: Mapping[str, Any]) -> tuple[int, float]:
    """提取轮内排序置信键 ``(has_rerank_score, value)``。

    存在有限数值 ``rerank_score`` 时返回 ``(1, rerank_score)``，否则存在有限数值 ``score`` 时
    返回 ``(0, score)``，均缺失时返回 ``(0, 0.0)``。将重排分与未重排分隔离在不同分桶中，
    避免降级流的无界 BM25 原始分在同轮内压过正常重排结果。
    """

    rerank = _as_finite_float(row.get("rerank_score"))
    if rerank is not None:
        return (1, rerank)
    score = _as_finite_float(row.get("score"))
    if score is not None:
        return (0, score)
    return (0, 0.0)


@dataclass
class _RoundCandidate:
    identity: str
    row: Mapping[str, Any]
    confidence: tuple[int, float]
    stream_index: int
    queries: list[str]


def merge_sub_query_results(
    results: Sequence[tuple[str, Sequence[Mapping[str, Any]]]],
    *,
    top_k: int,
    backfill_results: Sequence[tuple[str, Sequence[Mapping[str, Any]]]] | None = None,
    min_fill_k: int | None = None,
) -> list[dict[str, Any]]:
    """把 ``[(子查询原句, 该子查询的交付单元列表), ...]`` 合成一份列表。

    纯函数：不碰数据库、不读配置、不调模型。``top_k <= 0`` 或没有任何有身份的行时
    返回空列表。结果条数**通常**不超过 ``top_k``，唯一例外是保底轮：子问题条数多于
    ``top_k`` 时保底优先（理由见模块文档），此时条数 = 各子问题首条去重后的条数。

    当提供 ``backfill_results`` 与 ``min_fill_k`` 时，仅在主池去重后条数仍低于
    ``min(top_k, min_fill_k)``（重叠子查询导致欠发）的情况下，继续从回补池按轮次
    以「共识度 + 分桶置信分」补足至 ``min(top_k, min_fill_k)``；主池已满足时完全不触碰回补池。
    """

    if top_k <= 0:
        return []

    def _build_streams(
        raw_results: Sequence[tuple[str, Sequence[Mapping[str, Any]]]],
    ) -> tuple[list[tuple[str, list[tuple[str, Mapping[str, Any]]]]], dict[str, int]]:
        built_streams: list[tuple[str, list[tuple[str, Mapping[str, Any]]]]] = []
        counts: dict[str, int] = {}
        for query, rows in raw_results:
            stream_rows: list[tuple[str, Mapping[str, Any]]] = []
            seen_in_stream: set[str] = set()
            for row in rows:
                identity = _identity_of(row)
                if identity is None:
                    continue
                stream_rows.append((identity, row))
                if identity not in seen_in_stream:
                    seen_in_stream.add(identity)
                    counts[identity] = counts.get(identity, 0) + 1
            built_streams.append((query, stream_rows))
        return built_streams, counts

    # 每条子查询先按自己的顺序留一个有身份的序列；空身份的行一律丢弃。
    streams, consensus_count = _build_streams(results)

    delivered: dict[str, dict[str, Any]] = {}
    matched: dict[str, list[str]] = {}

    def _commit_round(
        batch: Sequence[tuple[int, str, str, Mapping[str, Any]]],
        *,
        cap: int | None,
        counts: Mapping[str, int],
    ) -> None:
        """提交一轮收集的候选：已交付只补 ``matched_queries``，新候选按共识+置信排序写入。"""

        round_map: dict[str, _RoundCandidate] = {}
        for stream_index, query, identity, row in batch:
            if identity in delivered:
                if query not in matched[identity]:
                    matched[identity].append(query)
                continue
            conf = _confidence_score(row)
            existing = round_map.get(identity)
            if existing is None:
                round_map[identity] = _RoundCandidate(
                    identity=identity,
                    row=row,
                    confidence=conf,
                    stream_index=stream_index,
                    queries=[query],
                )
            else:
                if query not in existing.queries:
                    existing.queries.append(query)
                if conf > existing.confidence:
                    existing.confidence = conf
                    existing.row = row

        ranked = sorted(
            round_map.values(),
            key=lambda cand: (
                -counts.get(cand.identity, 1),
                -cand.confidence[0],
                -cand.confidence[1],
                cand.stream_index,
            ),
        )
        for cand in ranked:
            if cap is not None and len(delivered) >= cap:
                break
            delivered[cand.identity] = dict(cand.row)
            matched[cand.identity] = list(cand.queries)

    def _run_round_robin(
        target_streams: Sequence[tuple[str, list[tuple[str, Mapping[str, Any]]]]],
        cursors: list[int],
        *,
        cap: int,
        counts: Mapping[str, int],
    ) -> None:
        while len(delivered) < cap:
            round_batch: list[tuple[int, str, str, Mapping[str, Any]]] = []
            for index, (query, entries) in enumerate(target_streams):
                cursor = cursors[index]
                while cursor < len(entries):
                    identity, entry_row = entries[cursor]
                    cursor += 1
                    if identity in delivered:
                        if query not in matched[identity]:
                            matched[identity].append(query)
                        continue
                    round_batch.append((index, query, identity, entry_row))
                    break
                cursors[index] = cursor
            if not round_batch:
                break
            _commit_round(round_batch, cap=cap, counts=counts)

    # 每条子查询一个独立指针：轮转时反复从各流的「下一条未消费行」取。
    # 指针不能共用一个全局 cursor——撞到重复行时那条流只推进自己的指针、不占全局名额，
    # 共用 cursor 会让下一条可用行被跳过（实测踩过）。
    cursors = [0 for _ in streams]

    # 第 1 轮：保底。每条子查询交出自己的第 1 条，**不受 top_k 约束**——「每个子问题
    # 至少有一条」是这条端点的承诺，条数上限在这一轮之后才生效。
    round1_batch: list[tuple[int, str, str, Mapping[str, Any]]] = []
    for index, (query, entries) in enumerate(streams):
        if entries:
            identity, entry_row = entries[0]
            round1_batch.append((index, query, identity, entry_row))
            cursors[index] = 1
    _commit_round(round1_batch, cap=None, counts=consensus_count)

    # 之后各轮：每条流跳过已交付项（同时补齐 matched_queries）直到找到本流下一条未交付候选，
    # 轮内按共识+分桶置信排序填满 top_k。
    _run_round_robin(streams, cursors, cap=top_k, counts=consensus_count)

    # 欠发回补：仅当主池去重后仍不足 min_fill_k 时，从回补池继续轮转补足至 min(top_k, min_fill_k)。
    if backfill_results and min_fill_k is not None:
        fill_target = min(top_k, min_fill_k)
        if len(delivered) < fill_target:
            bf_streams, bf_consensus = _build_streams(backfill_results)
            bf_cursors = [0 for _ in bf_streams]
            _run_round_robin(bf_streams, bf_cursors, cap=fill_target, counts=bf_consensus)

    result: list[dict[str, Any]] = []
    for identity, row in delivered.items():
        row["matched_queries"] = list(matched[identity])
        result.append(row)
    return result


__all__ = ["merge_sub_query_results"]
