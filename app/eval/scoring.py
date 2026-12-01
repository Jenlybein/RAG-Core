"""跨粒度区间算分内核：纯函数、零 PG/ES/LLM 依赖（ADR-0038）。"""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any

from app.core.exceptions import ErrorCode
from app.utils.tokenizer import token_count

#: 意图门禁拦截（无检索内容）错误码（20033）。
INTENT_GATE_ERROR_CODE: int = int(ErrorCode.QUERY_HAS_NO_CONTENT)

#: 不进主平均的题型（与 scripts/eval_gate.py 保持同一口径，额外纳入 no_content）。
EXCLUDED_QUESTION_TYPES: frozenset[str] = frozenset({"absent", "false_premise", "no_content"})

#: 标准能力分层顺序（用于矩阵报告与汇总稳定排序；与检索返回单元「切片 Chunk」正交）。
STANDARD_SLICES: tuple[str, ...] = (
    "core_regression",
    "rewrite_target",
    "decompose_target",
    "sequential_multihop",
    "negative_guard",
)

#: 按题型的确定性默认能力分层映射；未显式列出的可答题统一落入 ``core_regression``。
SLICE_BY_QUESTION_TYPE: dict[str, str] = {
    # negative_guard
    "absent": "negative_guard",
    "false_premise": "negative_guard",
    "no_content": "negative_guard",
    # rewrite_target
    "colloquial": "rewrite_target",
    "noisy_context": "rewrite_target",
    "symptom_to_term": "rewrite_target",
    "jargon_cross_lang": "rewrite_target",
    "implicit_constraint": "rewrite_target",
    "negation_exclusion": "rewrite_target",
    "noisy_ticket_flood": "rewrite_target",
    "slang_to_term": "rewrite_target",
    "dev_shorthand": "rewrite_target",
    # decompose_target
    "multi_entity_compare": "decompose_target",
    "cross_doc_compound": "decompose_target",
    "multi_symptom_triage": "decompose_target",
    "cross_doc_policy_chain": "decompose_target",
    # sequential_multihop
    "sequential_multihop": "sequential_multihop",
}


def resolve_question_slice(q_type: str, explicit_slice: str = "") -> str:
    """确定性解析题目所属能力分层：显式非空 ``explicit_slice`` 优先，缺省按题型映射至 5 个标准分层。"""
    cleaned = explicit_slice.strip() if isinstance(explicit_slice, str) else ""
    if cleaned:
        return cleaned
    return SLICE_BY_QUESTION_TYPE.get(q_type.strip(), "core_regression")


def order_slices(keys: Iterable[str]) -> list[str]:
    """按标准能力分层顺序（``STANDARD_SLICES``）稳定排序，其余自定义分层按字母序附于末尾。"""
    unique = set(keys)
    return [
        *[sl for sl in STANDARD_SLICES if sl in unique],
        *sorted(sl for sl in unique if sl not in STANDARD_SLICES),
    ]


@dataclass(frozen=True, slots=True)
class CharSpan:
    """文档内左闭右开字符区间 ``[start, end)``。"""

    start: int
    end: int

    def __post_init__(self) -> None:
        if self.start < 0 or self.end <= self.start:
            raise ValueError(f"无效字符区间: [{self.start}, {self.end})")

    @property
    def length(self) -> int:
        return self.end - self.start


@dataclass(frozen=True, slots=True)
class AnswerUnit:
    """评测题目的单个金标答案单元，绑定文档与原文字符区间。"""

    document: str
    start: int
    end: int
    heading_path: str = ""

    @property
    def span(self) -> CharSpan:
        return CharSpan(self.start, self.end)


@dataclass(frozen=True, slots=True)
class RetrievedChunk:
    """检索返回的单个切片及其原文区间信息。"""

    chunk_id: str
    document: str
    text: str
    start: int | None = None
    end: int | None = None
    chunk_type: str = "text"
    parent_span: tuple[int, int] | None = None
    heading_path: str = ""

    def effective_span(self) -> CharSpan | None:
        """返回用于跨粒度判定的原文区间；``table_row`` 继承所属整表区间。"""
        if self.chunk_type == "table_row" and self.parent_span is not None:
            return CharSpan(self.parent_span[0], self.parent_span[1])
        if self.start is not None and self.end is not None:
            return CharSpan(self.start, self.end)
        if self.parent_span is not None:
            return CharSpan(self.parent_span[0], self.parent_span[1])
        return None


@dataclass(frozen=True, slots=True)
class EvalCase:
    """单道评测题及其检索返回切片。"""

    id: str
    type: str
    relevant: tuple[AnswerUnit, ...]
    returned: tuple[RetrievedChunk, ...]
    trap: tuple[AnswerUnit, ...] = ()
    slice: str = ""
    error_code: int | None = None


@dataclass(frozen=True, slots=True)
class CaseScore:
    """单道题的跨粒度算分结果。"""

    id: str
    type: str
    k: int
    hit_at_1: float
    hit_at_k: float
    full_hit_at_k: float
    reciprocal_rank: float
    recall_at_k: float
    cp_at_k: float | None
    cr_at_k: float | None
    cp_denominator: int
    cr_denominator: int
    delivered_chars: int
    delivered_tokens: int
    matched_unit_indices: tuple[int, ...] = ()
    trap_at_1: bool = False
    trap_in_top_k: bool = False
    slice: str = ""
    ndcg_at_k: float = 0.0
    error_code: int | None = None


@dataclass(frozen=True, slots=True)
class ScoreSummary:
    """一组题目的聚合算分结果，同时包含直观排序指标、集合门禁指标与交付上下文体积。"""

    count: int
    total_cases: int
    k: int
    hit_at_1: float | None
    hit_at_k: float | None
    mrr: float | None
    recall_at_k: float | None
    cp_at_k: float | None
    cr_at_k: float | None
    cp_denominator_note: str
    cr_denominator_note: str
    avg_delivered_chars: float | None
    avg_delivered_tokens: float | None
    full_hit_at_k: float | None = None
    ndcg_at_k: float | None = None
    full_hit_per_1k_tokens: float | None = None
    excluded_counts: dict[str, int] = field(default_factory=dict)
    by_type: dict[str, dict[str, Any]] = field(default_factory=dict)
    by_slice: dict[str, dict[str, Any]] = field(default_factory=dict)
    absent_report: dict[str, Any] = field(default_factory=dict)
    trap_report: dict[str, Any] = field(default_factory=dict)
    intent_gate_report: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "count": self.count,
            "total_cases": self.total_cases,
            "k": self.k,
            "ranking": {
                "hit_at_1": self.hit_at_1,
                f"hit_at_{self.k}": self.hit_at_k,
                f"full_hit_at_{self.k}": self.full_hit_at_k,
                "mrr": self.mrr,
                f"recall_at_{self.k}": self.recall_at_k,
                f"ndcg_at_{self.k}": self.ndcg_at_k,
            },
            "set_gate": {
                f"cp_at_{self.k}": self.cp_at_k,
                f"cr_at_{self.k}": self.cr_at_k,
                "cp_denominator_note": self.cp_denominator_note,
                "cr_denominator_note": self.cr_denominator_note,
            },
            "delivered_volume": {
                "avg_delivered_chars": self.avg_delivered_chars,
                "avg_delivered_tokens": self.avg_delivered_tokens,
                "full_hit_per_1k_tokens": self.full_hit_per_1k_tokens,
            },
            "excluded_counts": self.excluded_counts,
            "by_type": self.by_type,
            "by_slice": self.by_slice,
            "absent_report": self.absent_report,
            "trap_report": self.trap_report,
            "intent_gate_report": self.intent_gate_report,
        }


def span_overlap_ratio(a: CharSpan, b: CharSpan) -> float:
    """计算两个区间的重叠系数：``|a ∩ b| / min(|a|, |b|)``。"""
    intersection = max(0, min(a.end, b.end) - max(a.start, b.start))
    if intersection == 0:
        return 0.0
    return intersection / min(a.length, b.length)


def chunk_matches_unit(
    chunk: RetrievedChunk,
    unit: AnswerUnit,
    *,
    min_overlap: float = 0.3,
) -> bool:
    """判定检索切片是否命中金标答案单元。"""
    if chunk.document != unit.document:
        return False
    chunk_span = chunk.effective_span()
    if chunk_span is None:
        return False
    return span_overlap_ratio(chunk_span, unit.span) >= min_overlap


def _dedup_prefix(returned: Sequence[RetrievedChunk], k: int) -> tuple[RetrievedChunk, ...]:
    """取前 k 条并按 ``chunk_id`` 去重保序，避免多路召回重复返回同一片虚高 CP。"""
    seen: set[str] = set()
    unique: list[RetrievedChunk] = []
    for chunk in returned[:k]:
        if chunk.chunk_id in seen:
            continue
        seen.add(chunk.chunk_id)
        unique.append(chunk)
    return tuple(unique)


def score_case(
    case: EvalCase,
    *,
    k: int = 5,
    min_overlap: float = 0.3,
    token_counter: Callable[[str], int] = token_count,
) -> CaseScore:
    """对单道题按跨粒度区间重叠算分。

    ``ndcg_at_k`` 采用去重二元相关性定义（严格落在 ``[0, 1]``）：
    - 顺序遍历去重 Top-k 切片 ``rank = 1..len(prefix)``，每条切片仅对**首次命中**的金标答案单元
      计入增益 ``new_hits / log2(rank + 1)``，同一金标被后续重复/重叠切片再次命中时增益为 0；
    - 理想折损累计增益 ``IDCG@k = sum_{i=1}^{min(rel_count, k)} 1 / log2(i + 1)``；
    - ``NDCG@k = min(1.0, DCG@k / IDCG@k)``（折叠大切片在首位一次覆盖多单元时上界收敛为 ``1.0``，
      无金标或零命中时为 ``0.0``）。
    """
    if k < 1:
        raise ValueError("k 必须大于等于 1")

    prefix = _dedup_prefix(case.returned, k)
    delivered_chars = sum(len(chunk.text) for chunk in prefix)
    delivered_tokens = sum(token_counter(chunk.text) for chunk in prefix)

    matched_units: set[int] = set()
    hit_chunks = 0
    first_hit_rank: int | None = None
    dcg = 0.0

    for rank, chunk in enumerate(prefix, start=1):
        chunk_matched_any = False
        new_hits = 0
        for idx, unit in enumerate(case.relevant):
            if chunk_matches_unit(chunk, unit, min_overlap=min_overlap):
                chunk_matched_any = True
                if idx not in matched_units:
                    matched_units.add(idx)
                    new_hits += 1
        if new_hits > 0:
            dcg += new_hits / math.log2(rank + 1)
        if chunk_matched_any:
            hit_chunks += 1
            if first_hit_rank is None:
                first_hit_rank = rank

    trap_at_1 = False
    trap_in_top_k = False
    if case.trap and prefix:
        trap_at_1 = any(
            chunk_matches_unit(prefix[0], trap_unit, min_overlap=min_overlap)
            for trap_unit in case.trap
        )
        trap_in_top_k = any(
            chunk_matches_unit(chunk, trap_unit, min_overlap=min_overlap)
            for chunk in prefix
            for trap_unit in case.trap
        )

    rel_count = len(case.relevant)
    ret_count = len(prefix)
    hit_at_1 = 1.0 if first_hit_rank == 1 else 0.0
    hit_at_k = 1.0 if first_hit_rank is not None else 0.0
    full_hit_at_k = 1.0 if (rel_count > 0 and len(matched_units) == rel_count) else 0.0
    mrr = 0.0 if first_hit_rank is None else 1.0 / first_hit_rank
    recall_at_k = (len(matched_units) / rel_count) if rel_count else 0.0
    ideal_hits = min(rel_count, k)
    idcg = sum(1.0 / math.log2(i + 1) for i in range(1, ideal_hits + 1)) if ideal_hits else 0.0
    ndcg_at_k = min(1.0, dcg / idcg) if idcg > 0.0 else 0.0
    cp_at_k = (
        (hit_chunks / ret_count) if (rel_count and ret_count) else (None if not ret_count else 0.0)
    )
    cr_at_k = (len(matched_units) / rel_count) if rel_count else None

    return CaseScore(
        id=case.id,
        type=case.type,
        k=k,
        hit_at_1=hit_at_1,
        hit_at_k=hit_at_k,
        full_hit_at_k=full_hit_at_k,
        reciprocal_rank=mrr,
        recall_at_k=recall_at_k,
        cp_at_k=cp_at_k,
        cr_at_k=cr_at_k,
        cp_denominator=ret_count,
        cr_denominator=rel_count,
        delivered_chars=delivered_chars,
        delivered_tokens=delivered_tokens,
        matched_unit_indices=tuple(sorted(matched_units)),
        trap_at_1=trap_at_1,
        trap_in_top_k=trap_in_top_k,
        slice=resolve_question_slice(case.type, case.slice),
        ndcg_at_k=ndcg_at_k,
        error_code=case.error_code,
    )


def _mean(values: Iterable[float | None]) -> float | None:
    items = [float(v) for v in values if v is not None]
    return sum(items) / len(items) if items else None


def _aggregate_group(scores: Sequence[CaseScore]) -> dict[str, Any]:
    if not scores:
        return {
            "count": 0,
            "hit_at_1": None,
            "hit_at_k": None,
            "full_hit_at_k": None,
            "mrr": None,
            "recall_at_k": None,
            "ndcg_at_k": None,
            "cp_at_k": None,
            "cr_at_k": None,
            "avg_delivered_chars": None,
            "avg_delivered_tokens": None,
        }
    return {
        "count": len(scores),
        "hit_at_1": _mean(s.hit_at_1 for s in scores),
        "hit_at_k": _mean(s.hit_at_k for s in scores),
        "full_hit_at_k": _mean(s.full_hit_at_k for s in scores),
        "mrr": _mean(s.reciprocal_rank for s in scores),
        "recall_at_k": _mean(s.recall_at_k for s in scores),
        "ndcg_at_k": _mean(s.ndcg_at_k for s in scores),
        "cp_at_k": _mean(s.cp_at_k for s in scores),
        "cr_at_k": _mean(s.cr_at_k for s in scores),
        "avg_delivered_chars": _mean(s.delivered_chars for s in scores),
        "avg_delivered_tokens": _mean(s.delivered_tokens for s in scores),
    }


def _aggregate_negative_guard_group(scores: Sequence[CaseScore]) -> dict[str, Any]:
    """聚合负向防线分层（``negative_guard``）：排除题无金标故排序指标为 ``None``，保留体积与 ``absent`` 误召率。"""
    absent_in_group = [s for s in scores if s.type == "absent"]
    entry: dict[str, Any] = {
        "count": len(scores),
        "hit_at_1": None,
        "hit_at_k": None,
        "full_hit_at_k": None,
        "mrr": None,
        "recall_at_k": None,
        "ndcg_at_k": None,
        "cp_at_k": None,
        "cr_at_k": None,
        "avg_delivered_chars": _mean(s.delivered_chars for s in scores),
        "avg_delivered_tokens": _mean(s.delivered_tokens for s in scores),
    }
    if absent_in_group:
        entry["absent_false_positive_rate"] = sum(
            1 for s in absent_in_group if s.cp_denominator > 0
        ) / len(absent_in_group)
    return entry


def _summarize_scores(
    cases: Sequence[EvalCase],
    all_scores: Sequence[CaseScore],
    *,
    k: int,
    cp_denominator_note: str,
) -> tuple[ScoreSummary, list[CaseScore]]:
    excluded_counts: Counter[str] = Counter()
    main_scores: list[CaseScore] = []
    absent_scores: list[CaseScore] = []
    trap_candidates: list[CaseScore] = []
    negative_guard_scores: list[CaseScore] = []

    case_by_id = {c.id: c for c in cases}
    for s in all_scores:
        if s.type == "absent":
            absent_scores.append(s)
        slice_name = resolve_question_slice(s.type, s.slice or case_by_id[s.id].slice)
        if s.type in EXCLUDED_QUESTION_TYPES or not case_by_id[s.id].relevant:
            excluded_counts[s.type] += 1
            if slice_name == "negative_guard":
                negative_guard_scores.append(s)
        else:
            main_scores.append(s)
            if case_by_id[s.id].trap:
                trap_candidates.append(s)

    main_agg = _aggregate_group(main_scores)
    grouped: dict[str, list[CaseScore]] = {}
    grouped_slices: dict[str, list[CaseScore]] = {}
    for s in main_scores:
        grouped.setdefault(s.type, []).append(s)
        slice_name = resolve_question_slice(s.type, s.slice or case_by_id[s.id].slice)
        grouped_slices.setdefault(slice_name, []).append(s)
    by_type = {t: _aggregate_group(grouped[t]) for t in sorted(grouped)}
    raw_by_slice: dict[str, dict[str, Any]] = {
        sl: _aggregate_group(scores) for sl, scores in grouped_slices.items()
    }
    if negative_guard_scores and "negative_guard" not in raw_by_slice:
        raw_by_slice["negative_guard"] = _aggregate_negative_guard_group(negative_guard_scores)
    ordered_slice_keys = order_slices(raw_by_slice.keys())
    by_slice = {sl: raw_by_slice[sl] for sl in ordered_slice_keys}

    absent_total = len(absent_scores)
    fp_count = sum(1 for s in absent_scores if s.cp_denominator > 0)
    absent_report = {
        "total": absent_total,
        "empty_count": absent_total - fp_count,
        "false_positive_count": fp_count,
        "false_positive_rate": (fp_count / absent_total) if absent_total else None,
    }

    trap_total = len(trap_candidates)
    trap_1 = sum(1 for s in trap_candidates if s.trap_at_1)
    trap_k = sum(1 for s in trap_candidates if s.trap_in_top_k)
    trap_cases = [
        {
            "id": s.id,
            "type": s.type,
            "trap_at_1": s.trap_at_1,
            "trap_in_top_k": s.trap_in_top_k,
        }
        for s in trap_candidates
        if s.trap_in_top_k
    ]
    trap_report = {
        "total": trap_total,
        "trap_at_1_count": trap_1,
        "trap_in_top_k_count": trap_k,
        "trap_at_1_rate": (trap_1 / trap_total) if trap_total else None,
        "trap_cases": trap_cases,
    }

    no_content_scores = [s for s in all_scores if s.type == "no_content"]
    no_content_total = len(no_content_scores)
    no_content_blocked = sum(1 for s in no_content_scores if s.error_code == INTENT_GATE_ERROR_CODE)
    valid_total = len(main_scores)
    valid_false_refusal = sum(1 for s in main_scores if s.error_code == INTENT_GATE_ERROR_CODE)
    intent_gate_report = {
        "no_content_total": no_content_total,
        "no_content_blocked": no_content_blocked,
        "no_content_block_rate": (
            (no_content_blocked / no_content_total) if no_content_total else None
        ),
        "valid_total": valid_total,
        "valid_false_refusal": valid_false_refusal,
        "valid_false_refusal_rate": ((valid_false_refusal / valid_total) if valid_total else None),
    }

    full_hit_val = main_agg["full_hit_at_k"]
    avg_tokens_val = main_agg["avg_delivered_tokens"]
    full_hit_per_1k_tokens = (
        round(full_hit_val / (avg_tokens_val / 1000.0), 4)
        if (full_hit_val is not None and avg_tokens_val is not None and avg_tokens_val > 0)
        else None
    )

    summary = ScoreSummary(
        count=int(main_agg["count"]),
        total_cases=len(cases),
        k=k,
        hit_at_1=main_agg["hit_at_1"],
        hit_at_k=main_agg["hit_at_k"],
        full_hit_at_k=full_hit_val,
        mrr=main_agg["mrr"],
        recall_at_k=main_agg["recall_at_k"],
        ndcg_at_k=main_agg["ndcg_at_k"],
        cp_at_k=main_agg["cp_at_k"],
        cr_at_k=main_agg["cr_at_k"],
        cp_denominator_note=cp_denominator_note,
        cr_denominator_note="golden_answer_units_count",
        avg_delivered_chars=main_agg["avg_delivered_chars"],
        avg_delivered_tokens=avg_tokens_val,
        full_hit_per_1k_tokens=full_hit_per_1k_tokens,
        excluded_counts=dict(sorted(excluded_counts.items())),
        by_type=by_type,
        by_slice=by_slice,
        absent_report=absent_report,
        trap_report=trap_report,
        intent_gate_report=intent_gate_report,
    )
    return summary, main_scores


def score_cases(
    cases: Sequence[EvalCase],
    *,
    k: int = 5,
    min_overlap: float = 0.3,
    token_counter: Callable[[str], int] = token_count,
) -> ScoreSummary:
    """批量算分并汇总主平均、分题型、``absent`` 误召与 ``trap`` 报告。"""
    all_scores = [
        score_case(case, k=k, min_overlap=min_overlap, token_counter=token_counter)
        for case in cases
    ]
    summary, _main_scores = _summarize_scores(
        cases,
        all_scores,
        k=k,
        cp_denominator_note="unique_returned_chunks_in_top_k",
    )
    return summary


def score_cases_delivered(
    cases: Sequence[EvalCase],
    *,
    min_k: int = 5,
    min_overlap: float = 0.3,
    token_counter: Callable[[str], int] = token_count,
) -> tuple[ScoreSummary, dict[str, Any]]:
    """对完整去重交付列表（不截断至 ``k``）算分，返回 ``(ScoreSummary, delivered_metrics)``。"""
    if min_k < 1:
        raise ValueError("min_k 必须大于等于 1")

    all_scores = [
        score_case(
            case,
            k=max(min_k, len(case.returned)),
            min_overlap=min_overlap,
            token_counter=token_counter,
        )
        for case in cases
    ]
    summary_k = max(min_k, max((s.cp_denominator for s in all_scores), default=min_k))
    summary, main_scores = _summarize_scores(
        cases,
        all_scores,
        k=summary_k,
        cp_denominator_note="unique_returned_chunks_delivered",
    )
    delivered_metrics: dict[str, Any] = {
        "hit_at_delivered": summary.hit_at_k,
        "full_hit_at_delivered": summary.full_hit_at_k,
        "recall_at_delivered": summary.recall_at_k,
        "avg_delivered_chunks": _mean(s.cp_denominator for s in main_scores),
        "avg_delivered_chars": summary.avg_delivered_chars,
        "avg_delivered_tokens": summary.avg_delivered_tokens,
    }
    return summary, delivered_metrics
