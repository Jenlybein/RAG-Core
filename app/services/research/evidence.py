"""受控 Research 的输出收敛校验、DAG 依赖规整与证据池融合运算。

本模块完全无 IO、无 LLM、无框架依赖，全部为确定性纯函数：
* 规划与覆盖判定的越界防护（:func:`_coerce_plan`、:func:`_coerce_coverage`）；
* 跨查询轮转共识 + 重排分去重融合（:func:`material_key`、:func:`merge_batches`）；
* 多跳解锁定向补证筛选与复查单调合并（:func:`targeted_followup`、:func:`merge_rejudge_verdicts`）；
* 支撑优先材料重排 Tier 1 → Tier 2 及 ``E1..En`` 同步重映射（:func:`compact_materials_by_support`）。
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from typing import Any

import structlog
from pydantic import BaseModel

from app.services.citation_blocks import evidence_id
from app.services.query_intent import INTENT_NO_CONTENT, INTENT_SEARCH
from app.services.research.state import (
    ROUTE_DIRECT,
    ROUTE_MULTIHOP,
    ROUTE_PARALLEL,
    SUPPORT_NONE,
    SUPPORT_SUPPORTED,
    SUPPORT_UNKNOWN,
    PlanPoint,
    PlanQuery,
    PointVerdict,
    ResearchPlan,
    _gap_point_ids,
    _IllegalOutput,
)
from app.services.research_limits import MAX_FIRST_ROUND_QUERIES, MAX_FOLLOWUP_QUERIES, MAX_POINTS
from app.services.trace_identity import tenant_fingerprint

logger = structlog.get_logger(__name__)


# ─────────────────────────────────────────────────────────── 输出收敛（越界防护）


def _as_int(value: Any) -> int | None:
    """只认真正的整数：``bool`` 是 ``int`` 的子类，得单独挡掉。"""

    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _field(raw: Any, name: str) -> Any:
    """从 ``BaseModel`` 或 ``dict`` 里取一个字段（两条形状都收，调用方不必分叉）。"""

    if isinstance(raw, dict):
        return raw.get(name)
    return getattr(raw, name, None)


def _normalize(text: str) -> str:
    """去重用的规范化：只收空白差异，不改字。"""

    return " ".join(text.split())


def _parse_dep_index(value: Any, *, total: int, self_index: int) -> int | None:
    """将 ``depends_on`` 里的单个依赖（``1`` / ``"A1"`` / ``"1"``）解析成 1-based 序号。"""

    idx: int | None = None
    if isinstance(value, int) and not isinstance(value, bool):
        idx = value
    elif isinstance(value, str):
        cleaned = value.strip().upper()
        if cleaned.startswith("A") and cleaned[1:].isdigit():
            idx = int(cleaned[1:])
        elif cleaned.isdigit():
            idx = int(cleaned)
    if idx is None or idx == self_index or not 1 <= idx <= total:
        return None
    return idx


def _break_cycles(deps_by_idx: dict[int, list[int]]) -> dict[int, tuple[str, ...]]:
    """保证依赖图为无环 DAG：用 DFS 剔除任何回边，确保至少存在 1 个无依赖根要点。"""

    state: dict[int, int] = {idx: 0 for idx in deps_by_idx}
    cleaned: dict[int, list[int]] = {idx: [] for idx in deps_by_idx}

    def _dfs(node: int) -> None:
        state[node] = 1
        for dep in deps_by_idx[node]:
            if state[dep] == 1:
                continue
            cleaned[node].append(dep)
            if state[dep] == 0:
                _dfs(dep)
        state[node] = 2

    for node in sorted(deps_by_idx):
        if state[node] == 0:
            _dfs(node)

    return {
        node: tuple(f"A{dep}" for dep in dict.fromkeys(cleaned[node])) for node in sorted(cleaned)
    }


def _coerce_points(raw: Any, *, max_points: int = MAX_POINTS) -> list[PlanPoint]:
    """要点：支持旧版 ``list[str]`` 与新版 ``list[{text, depends_on}]``，规范化为无环 DAG。"""

    items = _field(raw, "points")
    if not isinstance(items, list):
        raise _IllegalOutput("points is not a list")

    raw_entries: list[tuple[str, Sequence[Any]]] = []
    for item in items:
        if isinstance(item, BaseModel):
            item = item.model_dump()
        if isinstance(item, dict):
            text = item.get("text")
            raw_deps = item.get("depends_on")
            deps: Sequence[Any] = raw_deps if isinstance(raw_deps, list) else ()
        else:
            text = item
            deps = ()
        if not isinstance(text, str) or not text.strip():
            raise _IllegalOutput("a point is not a non-empty text")
        raw_entries.append((text.strip(), deps))
    if not raw_entries:
        raise _IllegalOutput("no usable point")

    kept = raw_entries[:max_points]
    total = len(kept)
    deps_by_idx: dict[int, list[int]] = {}
    for index, (_text, raw_deps) in enumerate(kept, start=1):
        parsed = [
            dep_idx
            for dep_val in raw_deps
            if (dep_idx := _parse_dep_index(dep_val, total=total, self_index=index)) is not None
        ]
        deps_by_idx[index] = parsed

    dag_deps = _break_cycles(deps_by_idx)
    return [
        PlanPoint(point_id=f"A{index}", text=text, depends_on=dag_deps[index])
        for index, (text, _deps) in enumerate(kept, start=1)
    ]


def _coerce_query_items(raw: Any) -> list[tuple[int, str]]:
    """把 ``queries`` 收成「(要点序号, 查询文本)」，结构不对就抛。"""

    items = _field(raw, "queries")
    if items is None:
        raise _IllegalOutput("no queries field")
    if not isinstance(items, list):
        raise _IllegalOutput("queries is not a list")

    pairs: list[tuple[int, str]] = []
    for item in items:
        if isinstance(item, BaseModel):
            item = item.model_dump()
        if not isinstance(item, dict):
            raise _IllegalOutput("a query entry is not an object")
        point = _as_int(item.get("point"))
        if point is None:
            raise _IllegalOutput("a query has no point number")
        text = item.get("query")
        if not isinstance(text, str) or not text.strip():
            raise _IllegalOutput("a query is empty")
        pairs.append((point, text.strip()))
    return pairs


def _bound_queries(
    pairs: Sequence[tuple[int, str]],
    *,
    points: Sequence[PlanPoint],
    round_no: int,
    limit: int | None = None,
) -> list[PlanQuery]:
    """按要点清单判越界、去重、截断到上限，产出**绑定好的**查询。"""

    cap = (
        limit
        if limit is not None
        else (MAX_FIRST_ROUND_QUERIES if round_no == 1 else MAX_FOLLOWUP_QUERIES)
    )
    seen: set[str] = set()
    bound: list[PlanQuery] = []
    for point, text in pairs:
        if not 1 <= point <= len(points):
            raise _IllegalOutput("a query points at a point that does not exist")
        key = _normalize(text)
        if key in seen:
            continue
        seen.add(key)
        bound.append(PlanQuery(point_id=points[point - 1].point_id, query=text, round=round_no))
    if len(bound) > cap:
        logger.warning("research queries over the cap", wanted=len(bound), kept=cap, round=round_no)
        bound = bound[:cap]
    return bound


def _ensure_every_point_queried(
    pairs: Sequence[tuple[int, str]],
    *,
    points: Sequence[PlanPoint],
    target_indices: Sequence[int] | None = None,
) -> list[tuple[int, str]]:
    """每个目标要点（缺省为全部要点，DAG 模式下为无依赖根要点）都要有一条绑定它的检索查询；缺的用要点正文补上。"""

    if not pairs:
        return []
    targets = (
        list(target_indices) if target_indices is not None else list(range(1, len(points) + 1))
    )
    queried = {point for point, _text in pairs}
    filled = list(pairs)
    for index in targets:
        if index not in queried:
            filled.append((index, points[index - 1].text))
    return filled


def _plan_route(raw: Any) -> str:
    """提取规划路由；旧版替身缺省未填时统一回落 ``parallel``。"""

    value = _field(raw, "route")
    if isinstance(value, str):
        cleaned = value.strip().lower()
        if cleaned in (ROUTE_DIRECT, ROUTE_PARALLEL, ROUTE_MULTIHOP):
            return cleaned
    return ROUTE_PARALLEL


def _plan_rewritten_query(raw: Any) -> str | None:
    value = _field(raw, "rewritten_query")
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _plan_intent(raw: Any) -> tuple[str, str | None]:
    """从规划输出里取意图判定 ``(intent, reason)``；取不到就是 ``("search", None)``。

    与 :func:`_coerce_plan` 分开的唯一理由：规划失败（``_IllegalOutput``）走 ``50003``，
    而「问题里没有内容」走 ``20033``，不能混在同一个 ``try`` 里。
    """

    if isinstance(raw, ResearchPlan):
        return raw.intent, raw.reason
    if isinstance(raw, BaseModel):
        payload: Mapping[str, Any] = raw.model_dump()
    elif isinstance(raw, Mapping):
        payload = raw
    else:
        return INTENT_SEARCH, None
    intent = payload.get("intent")
    reason = payload.get("reason")
    if intent == INTENT_NO_CONTENT:
        return INTENT_NO_CONTENT, reason if isinstance(reason, str) else None
    return INTENT_SEARCH, None


def _coerce_plan(
    raw: Any,
    *,
    max_points: int = MAX_POINTS,
    max_first_round_queries: int = MAX_FIRST_ROUND_QUERIES,
) -> tuple[str, list[PlanPoint], list[PlanQuery]]:
    """规划输出 → (路由, 要点清单, 首轮查询)。任一处不合法都抛 :class:`_IllegalOutput`。"""

    points = _coerce_points(raw, max_points=max_points)
    route = _plan_route(raw)
    rewritten_query = _plan_rewritten_query(raw)

    raw_queries_field = _field(raw, "queries")
    if route == ROUTE_DIRECT and len(points) == 1:
        pairs: list[tuple[int, str]] = (
            _coerce_query_items(raw) if raw_queries_field is not None else []
        )
        for point_idx, _text in pairs:
            if not 1 <= point_idx <= len(points):
                raise _IllegalOutput("a query points at a point that does not exist")
        if rewritten_query is not None:
            queries = [PlanQuery(point_id=points[0].point_id, query=rewritten_query, round=1)]
        else:
            queries = _bound_queries(pairs, points=points, round_no=1, limit=1)
        if not queries:
            raise _IllegalOutput("a plan without queries")
        return ROUTE_DIRECT, points, queries

    has_dependencies = any(bool(point.depends_on) for point in points)
    if route == ROUTE_DIRECT and len(points) > 1:
        route = ROUTE_MULTIHOP if has_dependencies else ROUTE_PARALLEL

    raw_pairs = _coerce_query_items(raw)
    for point_idx, _text in raw_pairs:
        if not 1 <= point_idx <= len(points):
            raise _IllegalOutput("a query points at a point that does not exist")

    if has_dependencies:
        root_indices = [idx for idx, point in enumerate(points, start=1) if not point.depends_on]
        root_set = set(root_indices)
        root_pairs = [(p, q) for p, q in raw_pairs if p in root_set]
        if raw_pairs and not root_pairs:
            root_pairs = [(idx, points[idx - 1].text) for idx in root_indices]
        pairs = _ensure_every_point_queried(root_pairs, points=points, target_indices=root_indices)
    else:
        pairs = _ensure_every_point_queried(raw_pairs, points=points)

    queries = _bound_queries(pairs, points=points, round_no=1, limit=max_first_round_queries)
    if not queries:
        raise _IllegalOutput("a plan without queries")
    return route, points, queries


def _coerce_judged_queries(raw: Any) -> list[tuple[int, str]]:
    """判定里的补证查询：字段缺省等于「没有补证查询」。"""

    if _field(raw, "queries") is None:
        return []
    return _coerce_query_items(raw)


def _material_orders(value: Any) -> list[int]:
    """判定里的材料序号列表：只认真正的整数（``bool`` 单独挡掉）。"""

    if value is None:
        return []
    if not isinstance(value, list):
        raise _IllegalOutput("materials is not a list")
    orders: list[int] = []
    for item in value:
        order = _as_int(item)
        if order is None:
            raise _IllegalOutput("a material order is not an integer")
        orders.append(order)
    return orders


def _coerce_coverage(
    raw: Any, *, points: Sequence[PlanPoint], material_count: int
) -> list[PointVerdict]:
    """覆盖判定输出 → 逐要点结论（按要点顺序）。不合法就抛 :class:`_IllegalOutput`。"""

    items = _field(raw, "points")
    if items is None:
        raise _IllegalOutput("no coverage verdicts")
    if not isinstance(items, list):
        raise _IllegalOutput("coverage verdicts is not a list")

    seen: dict[int, PointVerdict] = {}
    for item in items:
        if isinstance(item, BaseModel):
            item = item.model_dump()
        if not isinstance(item, dict):
            raise _IllegalOutput("a verdict is not an object")
        order = _as_int(item.get("point"))
        if order is None or not 1 <= order <= len(points):
            raise _IllegalOutput("a verdict points at a point that does not exist")
        if order in seen:
            raise _IllegalOutput("a point has two verdicts")
        status = item.get("status")
        if status not in (SUPPORT_SUPPORTED, SUPPORT_NONE):
            raise _IllegalOutput("a verdict has an unknown status")
        orders = _material_orders(item.get("materials"))
        if any(not 1 <= index <= material_count for index in orders):
            raise _IllegalOutput("a verdict points beyond the material pool")
        if status == SUPPORT_SUPPORTED and not orders:
            raise _IllegalOutput("a supported verdict without materials")
        if status == SUPPORT_NONE and orders:
            raise _IllegalOutput("a none verdict carrying materials")
        raw_fact = item.get("extracted_fact")
        extracted_fact = (
            raw_fact.strip()
            if status == SUPPORT_SUPPORTED and isinstance(raw_fact, str) and raw_fact.strip()
            else None
        )
        seen[order] = PointVerdict(
            point_id=points[order - 1].point_id,
            status=status,
            evidence_ids=tuple(evidence_id(index) for index in sorted(set(orders))),
            extracted_fact=extracted_fact,
        )

    if len(seen) != len(points):
        raise _IllegalOutput("a point without a verdict")
    return [seen[index] for index in range(1, len(points) + 1)]


# ─────────────────────────────────────────────────────────── 材料去重与证据池融合


def _confidence_score(row: Mapping[str, Any]) -> tuple[int, float]:
    """提取轮内融合与 Tier 1 排序置信键 ``(has_rerank_score, value)``。"""

    for bucket, field in ((1, "rerank_score"), (0, "score")):
        value = row.get(field)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            as_float = float(value)
            if math.isfinite(as_float):
                return (bucket, as_float)
    return (0, 0.0)


def material_key(row: Mapping[str, Any]) -> str:
    """一条材料的身份：优先 ``(section_id, section_part)``，无 ``section_id`` 时退化到 ``chunk_id``。

    超长叶子节在索引期会拆成多段（``section_part=0, 1, ...``），共享同一个 ``section_id``；
    带入 ``section_part`` 后，首轮与补证轮命中同一节的不同段不会互相吞掉（#269）。
    """

    section_id = row.get("section_id")
    if isinstance(section_id, str) and section_id:
        raw_part = row.get("section_part")
        part = raw_part if isinstance(raw_part, int) and not isinstance(raw_part, bool) else 0
        return f"{section_id}#{part}"
    chunk_id = row.get("chunk_id")
    if isinstance(chunk_id, str) and chunk_id:
        return chunk_id
    return ""


def merge_batches(
    *,
    materials: Sequence[dict[str, Any]],
    delivered_keys: Sequence[str],
    material_rounds: Sequence[int],
    batches: Sequence[Sequence[Mapping[str, Any]]],
    round_no: int,
) -> tuple[list[dict[str, Any]], list[str], list[int], list[int]]:
    """按「跨流共识度 → 重排分/排序分 → 流序号」在每个轮转名次层内排序并去重并入材料池。"""

    next_materials = list(materials)
    next_delivered_list = list(delivered_keys)
    delivered_set = set(next_delivered_list)
    next_rounds = list(material_rounds)
    added = [0 for _ in batches]
    if not batches:
        return next_materials, next_delivered_list, next_rounds, added

    streams: list[list[tuple[str, Mapping[str, Any]]]] = []
    consensus_count: dict[str, int] = {}
    for batch in batches:
        stream_rows: list[tuple[str, Mapping[str, Any]]] = []
        seen_in_stream: set[str] = set()
        for row in batch:
            key = material_key(row)
            if not key:
                continue
            stream_rows.append((key, row))
            if key not in seen_in_stream:
                seen_in_stream.add(key)
                consensus_count[key] = consensus_count.get(key, 0) + 1
        streams.append(stream_rows)

    cursors = [0 for _ in streams]
    while True:
        round_candidates: dict[str, tuple[int, tuple[int, float], Mapping[str, Any]]] = {}
        for stream_idx, entries in enumerate(streams):
            cursor = cursors[stream_idx]
            while cursor < len(entries):
                key, row = entries[cursor]
                cursor += 1
                if key in delivered_set:
                    continue
                conf = _confidence_score(row)
                existing = round_candidates.get(key)
                if existing is None or conf > existing[1]:
                    round_candidates[key] = (
                        stream_idx if existing is None else existing[0],
                        conf,
                        row,
                    )
                break
            cursors[stream_idx] = cursor

        if not round_candidates:
            break

        ranked = sorted(
            round_candidates.items(),
            key=lambda item: (
                -consensus_count.get(item[0], 1),
                -item[1][1][0],
                -item[1][1][1],
                item[1][0],
            ),
        )
        for key, (stream_idx, _conf, row) in ranked:
            if key in delivered_set:
                continue
            delivered_set.add(key)
            next_delivered_list.append(key)
            next_materials.append(dict(row))
            next_rounds.append(round_no)
            added[stream_idx] += 1

    return next_materials, next_delivered_list, next_rounds, added


def latest_round_material_indices(
    *, latest_round: int, material_rounds: Sequence[int], material_count: int
) -> list[int]:
    """最新一轮新捞回材料的 1-based 池序号（首轮无历史轮次时不额外重排）。"""

    if latest_round <= 1 or len(material_rounds) != material_count:
        return []
    return [idx for idx, r in enumerate(material_rounds, start=1) if r == latest_round]


def supported_material_indices(
    *, coverage: Sequence[PointVerdict], material_count: int
) -> list[int]:
    """已被历史判定确认为支撑证据的 1-based 池序号。"""

    indices: list[int] = []
    seen: set[int] = set()
    for verdict in coverage:
        if verdict.status != SUPPORT_SUPPORTED:
            continue
        for eid in verdict.evidence_ids:
            if eid.startswith("E") and eid[1:].isdigit():
                idx = int(eid[1:])
                if 1 <= idx <= material_count and idx not in seen:
                    seen.add(idx)
                    indices.append(idx)
    return indices


def is_point_unlocked(point: PlanPoint, supported_ids: set[str]) -> bool:
    return all(dep in supported_ids for dep in point.depends_on)


def targeted_followup(
    *,
    points: Sequence[PlanPoint],
    coverage: Sequence[PointVerdict],
    proposed: Sequence[PlanQuery],
    round_no: int,
    tenant_id: str,
) -> list[PlanQuery]:
    """补证查询：只留绑在缺口要点上的，优先已解锁的下游依赖要点，缺查询的已解锁要点以要点文本兜底。"""

    gaps = _gap_point_ids(coverage)
    gap_ids = set(gaps)
    supported_ids = {item.point_id for item in coverage if item.status == SUPPORT_SUPPORTED}
    point_by_id = {point.point_id: point for point in points}

    filtered = [
        PlanQuery(point_id=item.point_id, query=item.query, round=round_no)
        for item in proposed
        if item.point_id in gap_ids
    ]
    if len(filtered) != len(proposed):
        logger.warning(
            "research followup retargeted",
            tenant=tenant_fingerprint(tenant_id),
            dropped=len(proposed) - len(filtered),
        )

    unlocked_kept = [
        item for item in filtered if is_point_unlocked(point_by_id[item.point_id], supported_ids)
    ]
    blocked_kept = [
        item
        for item in filtered
        if not is_point_unlocked(point_by_id[item.point_id], supported_ids)
    ]
    kept = unlocked_kept + blocked_kept

    seen = {_normalize(item.query) for item in kept}
    queried = {item.point_id for item in kept}
    unlocked_gaps = [pid for pid in gaps if is_point_unlocked(point_by_id[pid], supported_ids)]
    fallback_targets = unlocked_gaps if unlocked_gaps else list(gaps)
    for point_id in fallback_targets:
        if point_id in queried:
            continue
        text = point_by_id[point_id].text
        key = _normalize(text)
        if key in seen:
            continue
        seen.add(key)
        kept.append(PlanQuery(point_id=point_id, query=text, round=round_no))
    return kept


def fresh_queries(
    candidates: Sequence[PlanQuery], executed_queries: Sequence[PlanQuery]
) -> list[PlanQuery]:
    """去掉已经跑过的查询（首轮 + 已发生的补证），一条都不重跑。"""

    done = {_normalize(item.query) for item in executed_queries}
    return [item for item in candidates if _normalize(item.query) not in done]


def settle_after_followup(
    coverage: Sequence[PointVerdict], added: Sequence[int]
) -> list[PointVerdict]:
    """补证之后只要捞回任何新材料（``sum(added) > 0``），把全部 ``none`` 要点标记为 ``unknown`` 以供全量重判。"""

    if not sum(added):
        return list(coverage)
    return [
        PointVerdict(
            item.point_id,
            SUPPORT_UNKNOWN,
            item.evidence_ids,
            item.extracted_fact,
        )
        if item.status == SUPPORT_NONE
        else item
        for item in coverage
    ]


def merge_rejudge_verdicts(
    prior: Sequence[PointVerdict], fresh: Sequence[PointVerdict]
) -> list[PointVerdict]:
    """复查单调合并：已经 ``supported`` 的要点保住原判与桥接事实，``unknown`` 要点落成新判定。"""

    second = {item.point_id: item for item in fresh}
    merged: list[PointVerdict] = []
    for item in prior:
        if item.status == SUPPORT_UNKNOWN:
            merged.append(second.get(item.point_id, item))
        elif item.status == SUPPORT_SUPPORTED:
            updated = second.get(item.point_id)
            fact = item.extracted_fact or (updated.extracted_fact if updated is not None else None)
            merged.append(
                PointVerdict(
                    point_id=item.point_id,
                    status=item.status,
                    evidence_ids=item.evidence_ids,
                    extracted_fact=fact,
                )
            )
        else:
            merged.append(item)
    return merged


def compact_materials_by_support(
    *,
    materials: Sequence[dict[str, Any]],
    material_rounds: Sequence[int],
    coverage: Sequence[PointVerdict],
) -> tuple[list[dict[str, Any]], list[int], list[PointVerdict], int]:
    """支撑优先材料重排（Tier 1 跨要点轮转 → Tier 2），并同步重映射 ``coverage[].evidence_ids``。

    Tier 1 采用「跨要点轮转 + 跨要点支撑共识度优先 + 同层置信分降序」：第 1 层每个已支撑要点各取
    1 条核心证据，同层内与要点内均优先排入同时支撑多个要点的核心材料（纯内存计数，零额外重排调用），
    再按置信分降序排列，既防止单要点霸屏挤掉多跳后续证据，又防止边缘单要点局部高分压过主问题核心证据。
    """

    support_count: dict[int, int] = {}
    per_point_raw: list[list[int]] = []
    for verdict in coverage:
        if verdict.status != SUPPORT_SUPPORTED:
            continue
        point_indices: list[int] = []
        seen_in_point: set[int] = set()
        for eid in verdict.evidence_ids:
            if eid.startswith("E") and eid[1:].isdigit():
                old_idx = int(eid[1:]) - 1
                if 0 <= old_idx < len(materials) and old_idx not in seen_in_point:
                    seen_in_point.add(old_idx)
                    point_indices.append(old_idx)
                    support_count[old_idx] = support_count.get(old_idx, 0) + 1
        if point_indices:
            per_point_raw.append(point_indices)

    per_point_candidates: list[list[int]] = []
    for point_indices in per_point_raw:
        point_indices.sort(
            key=lambda i: (
                -support_count.get(i, 1),
                -_confidence_score(materials[i])[0],
                -_confidence_score(materials[i])[1],
                i,
            )
        )
        per_point_candidates.append(point_indices)

    tier1_indices: list[int] = []
    tier1_seen: set[int] = set()
    cursors = [0 for _ in per_point_candidates]
    while True:
        layer: list[tuple[int, int]] = []
        layer_seen: set[int] = set()
        for point_order, candidates in enumerate(per_point_candidates):
            cursor = cursors[point_order]
            while cursor < len(candidates) and candidates[cursor] in tier1_seen:
                cursor += 1
            if cursor < len(candidates):
                idx = candidates[cursor]
                cursor += 1
                if idx not in layer_seen:
                    layer_seen.add(idx)
                    layer.append((point_order, idx))
            cursors[point_order] = cursor
        if not layer:
            break
        layer.sort(
            key=lambda item: (
                -support_count.get(item[1], 1),
                -_confidence_score(materials[item[1]])[0],
                -_confidence_score(materials[item[1]])[1],
                item[0],
                item[1],
            )
        )
        for _point_order, idx in layer:
            tier1_seen.add(idx)
            tier1_indices.append(idx)

    tier2_indices = [idx for idx in range(len(materials)) if idx not in tier1_seen]
    new_order = tier1_indices + tier2_indices
    tier1_count = len(tier1_indices)

    if new_order == list(range(len(materials))):
        return list(materials), list(material_rounds), list(coverage), tier1_count

    next_materials = [materials[idx] for idx in new_order]
    next_rounds = (
        [material_rounds[idx] for idx in new_order]
        if len(material_rounds) == len(new_order)
        else list(material_rounds)
    )

    old_to_new_1based = {old_idx + 1: new_pos + 1 for new_pos, old_idx in enumerate(new_order)}
    remapped: list[PointVerdict] = []
    for verdict in coverage:
        if not verdict.evidence_ids:
            remapped.append(verdict)
            continue
        new_orders = sorted(
            {
                old_to_new_1based[int(eid[1:])]
                for eid in verdict.evidence_ids
                if eid.startswith("E") and eid[1:].isdigit() and int(eid[1:]) in old_to_new_1based
            }
        )
        remapped.append(
            PointVerdict(
                point_id=verdict.point_id,
                status=verdict.status,
                evidence_ids=tuple(evidence_id(order) for order in new_orders),
                extracted_fact=verdict.extracted_fact,
            )
        )
    return next_materials, next_rounds, remapped, tier1_count
