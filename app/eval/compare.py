"""评测双 Run 可比性校验、Side-by-Side 指标对比（Δ）与 Markdown 证据报告生成（#232）。"""

from __future__ import annotations

import json
import math
import random
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.eval._helpers import format_delta, format_metric
from app.eval.scoring import EXCLUDED_QUESTION_TYPES, order_slices


@dataclass(frozen=True, slots=True)
class ComparabilityResult:
    """可比性校验结果：不通过时给出明确阻断原因。"""

    comparable: bool
    reasons: tuple[str, ...] = ()
    base_meta: dict[str, Any] = field(default_factory=dict)
    target_meta: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "comparable": self.comparable,
            "reasons": list(self.reasons),
            "base": self.base_meta,
            "target": self.target_meta,
        }


@dataclass(frozen=True, slots=True)
class RunCompareResult:
    """双 Run 对比结果：不可比时强制阻断差值计算。"""

    base_run_id: str
    target_run_id: str
    comparable: bool
    reasons: tuple[str, ...] = ()
    comparability: dict[str, Any] = field(default_factory=dict)
    base_summary: dict[str, Any] | None = None
    target_summary: dict[str, Any] | None = None
    overall_delta: dict[str, float | None] | None = None
    by_type_delta: dict[str, dict[str, float | None]] = field(default_factory=dict)
    by_slice_delta: dict[str, dict[str, float | None]] = field(default_factory=dict)
    stage_deltas: list[dict[str, Any]] = field(default_factory=list)
    significance: dict[str, Any] = field(default_factory=dict)
    regressions: list[dict[str, Any]] = field(default_factory=list)
    improvements: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "base_run_id": self.base_run_id,
            "target_run_id": self.target_run_id,
            "comparable": self.comparable,
            "reasons": list(self.reasons),
            "comparability": self.comparability,
            "base_summary": self.base_summary,
            "target_summary": self.target_summary,
            "overall_delta": self.overall_delta,
            "by_type_delta": self.by_type_delta,
            "by_slice_delta": self.by_slice_delta,
            "stage_deltas": self.stage_deltas,
            "significance": self.significance,
            "regressions": self.regressions,
            "improvements": self.improvements,
        }


def exact_mcnemar_pvalue(b: int, c: int) -> float:
    """双侧精确 McNemar 检验 p-value（二项分布 ``Binomial(b + c, 0.5)`` 精确求和，零第三方依赖）。

    参数 ``b`` 为「base 命中而 target 未命中」题数，``c`` 为「base 未命中而 target 命中」题数。
    当 ``n = b + c <= 1000`` 时采用整数精确比值；当 ``n > 1000`` 时改用 ``math.lgamma``
    对数空间稳定求和，避免大样本 ``int / float`` 转换触发 ``OverflowError``。
    """
    if b < 0 or c < 0:
        raise ValueError(f"McNemar 不一致对计数不可为负: b={b}, c={c}")
    n = b + c
    if n == 0:
        return 1.0
    k = min(b, c)
    if n <= 1000:
        tail_sum = sum(math.comb(n, i) for i in range(k + 1))
        return min(1.0, (2 * tail_sum) / (1 << n))

    log_n_fact = math.lgamma(n + 1)
    log_two_n = n * math.log(2.0)
    log_terms = [
        log_n_fact - math.lgamma(i + 1) - math.lgamma(n - i + 1) - log_two_n for i in range(k + 1)
    ]
    max_log = max(log_terms)
    log_tail = max_log + math.log(sum(math.exp(t - max_log) for t in log_terms))
    log_p = log_tail + math.log(2.0)
    if log_p >= 0.0:
        return 1.0
    return min(1.0, max(0.0, math.exp(log_p)))


def _linear_percentile(sorted_vals: Sequence[float], pct: float) -> float:
    idx = (len(sorted_vals) - 1) * pct
    lo = int(idx)
    hi = min(lo + 1, len(sorted_vals) - 1)
    frac = idx - lo
    return sorted_vals[lo] * (1.0 - frac) + sorted_vals[hi] * frac


def paired_bootstrap_ci(
    base_vals: Sequence[float],
    target_vals: Sequence[float],
    *,
    seed: int = 42,
    resamples: int = 2000,
) -> dict[str, Any]:
    """固定种子 Paired Bootstrap：返回配对均值差的 95% 置信区间与双侧 p-value（零第三方依赖）。"""
    if len(base_vals) != len(target_vals):
        raise ValueError(
            f"Paired Bootstrap 两侧样本长度不一致: {len(base_vals)} vs {len(target_vals)}"
        )
    if resamples < 1:
        raise ValueError("resamples 必须大于等于 1")

    n = len(base_vals)
    if n == 0:
        return {
            "delta": None,
            "ci_low": None,
            "ci_high": None,
            "p_value": None,
            "significant": False,
            "n_pairs": 0,
        }

    diffs = [float(t) - float(b) for b, t in zip(base_vals, target_vals)]
    observed_delta = sum(diffs) / n
    rng = random.Random(seed)
    boot_means: list[float] = []
    for _ in range(resamples):
        total = 0.0
        for _ in range(n):
            total += diffs[rng.randrange(n)]
        boot_means.append(total / n)
    boot_means.sort()

    ci_low = _linear_percentile(boot_means, 0.025)
    ci_high = _linear_percentile(boot_means, 0.975)
    le_zero = sum(1 for m in boot_means if m <= 0.0) / resamples
    ge_zero = sum(1 for m in boot_means if m >= 0.0) / resamples
    p_value = min(1.0, 2.0 * min(le_zero, ge_zero))

    return {
        "delta": round(observed_delta, 6),
        "ci_low": round(ci_low, 6),
        "ci_high": round(ci_high, 6),
        "p_value": round(p_value, 6),
        "significant": p_value < 0.05,
        "n_pairs": n,
    }


def _is_valid_answerable_case(case: Mapping[str, Any]) -> bool:
    qid = str(case.get("id") or "")
    if not qid:
        return False
    q_type = str(case.get("type") or "")
    if q_type in EXCLUDED_QUESTION_TYPES:
        return False
    cr_denom = case.get("cr_denominator")
    if cr_denom is not None and int(cr_denom) == 0:
        return False
    return True


def compute_paired_significance(
    base_cases: Sequence[Mapping[str, Any]] | None,
    target_cases: Sequence[Mapping[str, Any]] | None,
    *,
    k: int = 5,
    seed: int = 42,
    resamples: int = 2000,
) -> dict[str, Any]:
    """按 ``question_id`` 对齐两侧共同有效题，计算二元指标精确 McNemar 与连续指标 Paired Bootstrap 显著性。"""
    if not base_cases or not target_cases:
        return {}

    base_map = {
        str(c["id"]): c
        for c in base_cases
        if isinstance(c, Mapping) and _is_valid_answerable_case(c)
    }
    target_map = {
        str(c["id"]): c
        for c in target_cases
        if isinstance(c, Mapping) and _is_valid_answerable_case(c)
    }
    common_ids = sorted(set(base_map.keys()) & set(target_map.keys()))
    if not common_ids:
        return {}

    result: dict[str, Any] = {}

    binary_specs = (
        ("hit_at_1", "hit_at_1"),
        ("hit_at_k", f"hit_at_{k}"),
        ("full_hit_at_k", f"full_hit_at_{k}"),
    )
    for case_field, metric_key in binary_specs:
        pairs: list[tuple[float, float]] = []
        for qid in common_ids:
            bv = _to_float(base_map[qid].get(case_field))
            tv = _to_float(target_map[qid].get(case_field))
            if bv is not None and tv is not None:
                pairs.append((bv, tv))
        if not pairs:
            continue
        b_cnt = sum(1 for bv, tv in pairs if bv >= 0.5 and tv < 0.5)
        c_cnt = sum(1 for bv, tv in pairs if bv < 0.5 and tv >= 0.5)
        p_val = exact_mcnemar_pvalue(b_cnt, c_cnt)
        sig = p_val < 0.05
        result[metric_key] = {
            "test": "mcnemar_exact",
            "n_pairs": len(pairs),
            "b": b_cnt,
            "c": c_cnt,
            "delta": round(sum(tv - bv for bv, tv in pairs) / len(pairs), 6),
            "p_value": round(p_val, 6),
            "significant": sig,
            "marker": "*" if sig else "ns",
        }

    continuous_specs = (
        ("reciprocal_rank", "mrr"),
        ("recall_at_k", f"recall_at_{k}"),
        ("ndcg_at_k", f"ndcg_at_{k}"),
    )
    for case_field, metric_key in continuous_specs:
        b_vals: list[float] = []
        t_vals: list[float] = []
        for qid in common_ids:
            bv = _to_float(base_map[qid].get(case_field))
            tv = _to_float(target_map[qid].get(case_field))
            if bv is not None and tv is not None:
                b_vals.append(bv)
                t_vals.append(tv)
        if not b_vals:
            continue
        boot = paired_bootstrap_ci(b_vals, t_vals, seed=seed, resamples=resamples)
        result[metric_key] = {
            "test": "paired_bootstrap",
            "seed": seed,
            "resamples": resamples,
            **boot,
            "marker": "*" if boot["significant"] else "ns",
        }

    return result


def compute_case_diffs(
    base_cases: Sequence[Mapping[str, Any]] | None,
    target_cases: Sequence[Mapping[str, Any]] | None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """按题目 ID 对齐两次 Run 的单题结果，分别产出退步题（Regressions）与进步题（Improvements）。"""

    if not base_cases or not target_cases:
        return [], []
    base_map = {str(c.get("id") or ""): c for c in base_cases if c.get("id")}
    target_map = {str(c.get("id") or ""): c for c in target_cases if c.get("id")}
    regressions: list[dict[str, Any]] = []
    improvements: list[dict[str, Any]] = []
    for qid in sorted(set(base_map) & set(target_map)):
        bc = base_map[qid]
        tc = target_map[qid]
        b_hit = _to_float(bc.get("hit_at_k"))
        t_hit = _to_float(tc.get("hit_at_k"))
        b_full = _to_float(bc.get("full_hit_at_k"))
        t_full = _to_float(tc.get("full_hit_at_k"))
        b_mrr = _to_float(bc.get("reciprocal_rank"))
        t_mrr = _to_float(tc.get("reciprocal_rank"))
        delta_hit = (
            round((t_hit or 0.0) - (b_hit or 0.0), 4)
            if (b_hit is not None and t_hit is not None)
            else 0.0
        )
        delta_full = (
            round((t_full or 0.0) - (b_full or 0.0), 4)
            if (b_full is not None and t_full is not None)
            else 0.0
        )
        delta_mrr = (
            round((t_mrr or 0.0) - (b_mrr or 0.0), 4)
            if (b_mrr is not None and t_mrr is not None)
            else 0.0
        )
        primary_delta = (
            delta_full if delta_full != 0.0 else (delta_hit if delta_hit != 0.0 else delta_mrr)
        )
        if abs(primary_delta) < 1e-6:
            continue
        item = {
            "id": qid,
            "query": str(tc.get("query") or bc.get("query") or ""),
            "type": str(tc.get("type") or bc.get("type") or ""),
            "base_hit": b_hit,
            "target_hit": t_hit,
            "base_full_hit": b_full,
            "target_full_hit": t_full,
            "base_mrr": b_mrr,
            "target_mrr": t_mrr,
            "delta_hit": delta_hit,
            "delta_full_hit": delta_full,
            "delta_mrr": delta_mrr,
        }
        if primary_delta < 0:
            regressions.append(item)
        else:
            improvements.append(item)
    regressions.sort(key=lambda r: (r["delta_full_hit"], r["delta_hit"], r["delta_mrr"], r["id"]))
    improvements.sort(
        key=lambda r: (-r["delta_full_hit"], -r["delta_hit"], -r["delta_mrr"], r["id"])
    )
    return regressions, improvements


def _get_field(obj: Any, key: str, default: Any = None) -> Any:
    if isinstance(obj, Mapping):
        return obj.get(key, default)
    return getattr(obj, key, default)


def _extract_comparability_meta(run: Any) -> dict[str, Any]:
    key = dict(_get_field(run, "comparability_key") or {})
    dataset_id = key.get("dataset_id") or _get_field(run, "dataset_id")
    dataset_version = key.get("dataset_version")
    corpus_hash = key.get("corpus_hash")
    k_val = key.get("k")
    min_overlap = key.get("min_overlap")
    scoring_criterion = key.get("scoring_criterion") or "span_overlap"
    scoring_basis = key.get("scoring_basis")
    if not scoring_basis:
        parts = [str(scoring_criterion)]
        if k_val is not None:
            parts.append(f"k={k_val}")
        if min_overlap is not None:
            parts.append(f"min_overlap={min_overlap}")
        scoring_basis = "@".join([parts[0], ",".join(parts[1:])]) if len(parts) > 1 else parts[0]

    details = list((_get_field(run, "summary_metrics") or {}).get("stages_detail") or [])
    split_strategy = key.get("split_strategy")
    if split_strategy is None and details:
        strategies = {str(d.get("split_strategy")) for d in details if d.get("split_strategy")}
        if len(strategies) == 1:
            split_strategy = next(iter(strategies))
        elif len(strategies) > 1:
            split_strategy = "mixed"

    return {
        "dataset_id": dataset_id,
        "dataset_version": dataset_version,
        "dataset_fingerprint": key.get("dataset_fingerprint") or "",
        "corpus_hash": corpus_hash,
        "split_strategy": split_strategy,
        "scoring_basis": scoring_basis,
        "scoring_criterion": scoring_criterion,
        "k": k_val,
        "min_overlap": min_overlap,
    }


def _is_single_stage_run(run: Any) -> bool:
    details = (_get_field(run, "summary_metrics") or {}).get("stages_detail") or []
    if len(details) == 1:
        return True
    if len(details) > 1:
        return False
    stages = _get_field(run, "stages") or ()
    return _get_field(run, "run_type") == "stage" and len(stages) <= 1


def check_comparability(
    base_run: Any,
    target_run: Any,
    *,
    allow_cross_chunking: bool = False,
) -> ComparabilityResult:
    """强制执行可比性校验：评测集 ID/版本、语料哈希、判据口径与（非跨切块单阶段时的）切块策略必须一致。"""
    base_meta = _extract_comparability_meta(base_run)
    target_meta = _extract_comparability_meta(target_run)
    reasons: list[str] = []

    if base_meta["dataset_id"] != target_meta["dataset_id"]:
        reasons.append(
            f"评测集 ID 不一致：base={base_meta['dataset_id']!r} vs target={target_meta['dataset_id']!r}"
        )
    if base_meta["dataset_version"] != target_meta["dataset_version"]:
        reasons.append(
            f"评测集版本（dataset_version）不一致：base={base_meta['dataset_version']!r} vs target={target_meta['dataset_version']!r}"
        )
    b_fp = str(base_meta.get("dataset_fingerprint") or "")
    t_fp = str(target_meta.get("dataset_fingerprint") or "")
    if b_fp and t_fp and b_fp != t_fp:
        reasons.append(
            f"评测集版本指纹（dataset_fingerprint）不一致：base={b_fp!r} vs target={t_fp!r}"
        )
    if base_meta["corpus_hash"] != target_meta["corpus_hash"]:
        reasons.append(
            f"语料内容哈希（corpus_hash）不一致：base={base_meta['corpus_hash']!r} vs target={target_meta['corpus_hash']!r}"
        )
    if (
        not allow_cross_chunking
        and _is_single_stage_run(base_run)
        and _is_single_stage_run(target_run)
    ):
        b_split = base_meta.get("split_strategy")
        t_split = target_meta.get("split_strategy")
        if b_split and t_split and b_split != t_split:
            reasons.append(
                f"切块策略（split_strategy）不一致：base={b_split!r} vs target={t_split!r}"
            )
    if base_meta["scoring_basis"] != target_meta["scoring_basis"]:
        reasons.append(
            f"判据口径（scoring_basis）不一致：base={base_meta['scoring_basis']!r} vs target={target_meta['scoring_basis']!r}"
        )
    elif (
        base_meta["scoring_criterion"] != target_meta["scoring_criterion"]
        or base_meta["k"] != target_meta["k"]
        or base_meta["min_overlap"] != target_meta["min_overlap"]
    ):
        reasons.append("判据参数（scoring_criterion / k / min_overlap）不一致")

    for label, run in (("base", base_run), ("target", target_run)):
        status = _get_field(run, "status")
        if status is not None and status != "ok":
            reasons.append(f"{label} Run 状态为 {status!r}，尚未成功完成")
        summary_metrics = _get_field(run, "summary_metrics") or {}
        if not summary_metrics.get("stages_detail"):
            reasons.append(f"{label} Run 缺少可对比的汇总指标（stages_detail）")

    return ComparabilityResult(
        comparable=len(reasons) == 0,
        reasons=tuple(reasons),
        base_meta=base_meta,
        target_meta=target_meta,
    )


def _to_float(value: Any) -> float | None:
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _delta(target_val: Any, base_val: Any) -> float | None:
    t = _to_float(target_val)
    b = _to_float(base_val)
    if t is None or b is None:
        return None
    return round(t - b, 6)


def _extract_stage_metrics(stage_detail: Mapping[str, Any]) -> dict[str, float | None]:
    summary = stage_detail.get("summary") or {}
    k = int(summary.get("k") or 5)
    ranking = summary.get("ranking") or {}
    set_gate = summary.get("set_gate") or {}
    volume = summary.get("delivered_volume") or {}
    operational = stage_detail.get("operational") or {}

    hit_k = _to_float(ranking.get(f"hit_at_{k}", ranking.get("hit_at_k")))
    full_hit_k = _to_float(ranking.get(f"full_hit_at_{k}", ranking.get("full_hit_at_k")))
    recall_k = _to_float(ranking.get(f"recall_at_{k}", ranking.get("recall_at_k")))
    ndcg_k = _to_float(ranking.get(f"ndcg_at_{k}", ranking.get("ndcg_at_k")))
    cp_k = _to_float(set_gate.get(f"cp_at_{k}", set_gate.get("cp_at_k")))
    cr_k = _to_float(set_gate.get(f"cr_at_{k}", set_gate.get("cr_at_k")))

    return {
        "hit_at_1": _to_float(ranking.get("hit_at_1")),
        f"hit_at_{k}": hit_k,
        f"full_hit_at_{k}": full_hit_k,
        "mrr": _to_float(ranking.get("mrr")),
        f"recall_at_{k}": recall_k,
        f"ndcg_at_{k}": ndcg_k,
        f"cp_at_{k}": cp_k,
        f"cr_at_{k}": cr_k,
        "p50_ms": _to_float(operational.get("p50_ms")),
        "p95_ms": _to_float(operational.get("p95_ms")),
        "avg_delivered_chars": _to_float(volume.get("avg_delivered_chars")),
        "avg_delivered_tokens": _to_float(volume.get("avg_delivered_tokens")),
        "full_hit_per_1k_tokens": _to_float(volume.get("full_hit_per_1k_tokens")),
    }


def _compute_dict_delta(
    base_metrics: Mapping[str, Any],
    target_metrics: Mapping[str, Any],
) -> dict[str, float | None]:
    keys = list(dict.fromkeys([*base_metrics.keys(), *target_metrics.keys()]))
    return {k: _delta(target_metrics.get(k), base_metrics.get(k)) for k in keys if k != "count"}


def _compute_by_type_delta(
    base_detail: Mapping[str, Any],
    target_detail: Mapping[str, Any],
) -> dict[str, dict[str, float | None]]:
    base_by_type = (base_detail.get("summary") or {}).get("by_type") or {}
    target_by_type = (target_detail.get("summary") or {}).get("by_type") or {}
    all_types = sorted(set(base_by_type.keys()) | set(target_by_type.keys()))
    result: dict[str, dict[str, float | None]] = {}
    for q_type in all_types:
        b_item = base_by_type.get(q_type) or {}
        t_item = target_by_type.get(q_type) or {}
        result[q_type] = _compute_dict_delta(b_item, t_item)
    return result


def _compute_by_slice_delta(
    base_detail: Mapping[str, Any],
    target_detail: Mapping[str, Any],
) -> dict[str, dict[str, float | None]]:
    base_by_slice = (base_detail.get("summary") or {}).get("by_slice") or {}
    target_by_slice = (target_detail.get("summary") or {}).get("by_slice") or {}
    ordered = order_slices(set(base_by_slice.keys()) | set(target_by_slice.keys()))
    result: dict[str, dict[str, float | None]] = {}
    for slice_name in ordered:
        b_item = base_by_slice.get(slice_name) or {}
        t_item = target_by_slice.get(slice_name) or {}
        result[slice_name] = _compute_dict_delta(b_item, t_item)
    return result


def _load_stage_cases_from_disk(
    run: Any,
    stage_key: str,
) -> list[dict[str, Any]] | None:
    """尝试从磁盘阶段归档读取逐题明细 ``cases``；不存在或读取失败时返回 ``None``。"""
    run_id = str(_get_field(run, "id") or "")
    artifact_raw = _get_field(run, "artifact_path")
    candidates: list[Path] = []
    if artifact_raw:
        art_path = Path(str(artifact_raw))
        candidates.append(art_path / stage_key / "results.json")
        candidates.append(art_path / "results.json")
    elif run_id:
        from app.services.eval_manifest import REPO_ROOT

        candidates.append(
            REPO_ROOT / "eval" / "runs" / "subsystem" / run_id / stage_key / "results.json"
        )

    for path in candidates:
        if not path.is_file():
            continue
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (ValueError, OSError):
            continue
        payload_stage = payload.get("stage")
        if payload_stage is not None and str(payload_stage) != stage_key:
            continue
        cases = payload.get("cases")
        if isinstance(cases, list):
            return [c for c in cases if isinstance(c, dict)]
    return None


def _resolve_stage_cases(
    run: Any,
    stage_detail: Mapping[str, Any],
    explicit_cases: Sequence[Mapping[str, Any]] | None,
) -> Sequence[Mapping[str, Any]] | None:
    if explicit_cases is not None:
        return explicit_cases
    inline = stage_detail.get("cases")
    if isinstance(inline, Sequence) and not isinstance(inline, (str, bytes)):
        return [c for c in inline if isinstance(c, Mapping)]
    stage_key = str(stage_detail.get("stage") or "")
    if not stage_key:
        return None
    return _load_stage_cases_from_disk(run, stage_key)


def _compare_stage_pair(
    base_detail: Mapping[str, Any],
    target_detail: Mapping[str, Any],
) -> tuple[
    dict[str, float | None],
    dict[str, float | None],
    dict[str, float | None],
    dict[str, dict[str, float | None]],
]:
    base_metrics = _extract_stage_metrics(base_detail)
    target_metrics = _extract_stage_metrics(target_detail)
    overall_delta = _compute_dict_delta(base_metrics, target_metrics)
    by_type_delta = _compute_by_type_delta(base_detail, target_detail)
    return base_metrics, target_metrics, overall_delta, by_type_delta


def compare_runs(
    base_run: Any,
    target_run: Any,
    *,
    allow_cross_chunking: bool = False,
    base_cases: Sequence[Mapping[str, Any]] | None = None,
    target_cases: Sequence[Mapping[str, Any]] | None = None,
    base_stage_cases: Mapping[str, Sequence[Mapping[str, Any]]] | None = None,
    target_stage_cases: Mapping[str, Sequence[Mapping[str, Any]]] | None = None,
    bootstrap_seed: int = 42,
    bootstrap_resamples: int = 2000,
) -> RunCompareResult:
    """对比两次评测 Run；不可比时阻断 Δ 计算并返回明确原因。"""
    base_id = str(_get_field(base_run, "id") or "")
    target_id = str(_get_field(target_run, "id") or "")
    comp = check_comparability(base_run, target_run, allow_cross_chunking=allow_cross_chunking)
    if not comp.comparable:
        return RunCompareResult(
            base_run_id=base_id,
            target_run_id=target_id,
            comparable=False,
            reasons=comp.reasons,
            comparability=comp.to_dict(),
            overall_delta=None,
            by_type_delta={},
            by_slice_delta={},
            stage_deltas=[],
            significance={},
        )

    base_details: list[dict[str, Any]] = list(
        (_get_field(base_run, "summary_metrics") or {}).get("stages_detail") or []
    )
    target_details: list[dict[str, Any]] = list(
        (_get_field(target_run, "summary_metrics") or {}).get("stages_detail") or []
    )

    # 总体对比：取各自最后一个（或唯一）阶段作为代表阶段
    rep_base = base_details[-1]
    rep_target = target_details[-1]
    base_summary, target_summary, overall_delta, by_type_delta = _compare_stage_pair(
        rep_base, rep_target
    )
    by_slice_delta = _compute_by_slice_delta(rep_base, rep_target)
    rep_k = int(
        (rep_target.get("summary") or {}).get("k") or (rep_base.get("summary") or {}).get("k") or 5
    )
    rep_base_stage = str(rep_base.get("stage") or "")
    rep_target_stage = str(rep_target.get("stage") or "")
    rep_base_explicit = (
        base_cases
        if base_cases is not None
        else (base_stage_cases.get(rep_base_stage) if base_stage_cases else None)
    )
    rep_target_explicit = (
        target_cases
        if target_cases is not None
        else (target_stage_cases.get(rep_target_stage) if target_stage_cases else None)
    )
    resolved_base_cases = _resolve_stage_cases(base_run, rep_base, rep_base_explicit)
    resolved_target_cases = _resolve_stage_cases(target_run, rep_target, rep_target_explicit)
    significance = compute_paired_significance(
        resolved_base_cases,
        resolved_target_cases,
        k=rep_k,
        seed=bootstrap_seed,
        resamples=bootstrap_resamples,
    )
    regressions, improvements = compute_case_diffs(resolved_base_cases, resolved_target_cases)

    # 逐阶段对比：优先按 stage 键对齐；若均为单阶段则直接对比该组
    base_by_stage = {str(d.get("stage")): d for d in base_details}
    target_by_stage = {str(d.get("stage")): d for d in target_details}
    common_stages = [s for s in base_by_stage if s in target_by_stage]

    stage_deltas: list[dict[str, Any]] = []
    if common_stages:
        for stage_key in common_stages:
            b_d = base_by_stage[stage_key]
            t_d = target_by_stage[stage_key]
            b_m, t_m, o_d, bt_d = _compare_stage_pair(b_d, t_d)
            if b_d is rep_base and t_d is rep_target:
                stage_sig = significance
            else:
                stage_k = int(
                    (t_d.get("summary") or {}).get("k") or (b_d.get("summary") or {}).get("k") or 5
                )
                s_base_cases = _resolve_stage_cases(
                    base_run,
                    b_d,
                    base_stage_cases.get(stage_key) if base_stage_cases else None,
                )
                s_target_cases = _resolve_stage_cases(
                    target_run,
                    t_d,
                    target_stage_cases.get(stage_key) if target_stage_cases else None,
                )
                stage_sig = compute_paired_significance(
                    s_base_cases,
                    s_target_cases,
                    k=stage_k,
                    seed=bootstrap_seed,
                    resamples=bootstrap_resamples,
                )
            stage_deltas.append(
                {
                    "stage": stage_key,
                    "base_stage": stage_key,
                    "target_stage": stage_key,
                    "base": b_m,
                    "target": t_m,
                    "delta": o_d,
                    "by_type_delta": bt_d,
                    "by_slice_delta": _compute_by_slice_delta(b_d, t_d),
                    "significance": stage_sig,
                }
            )
    elif len(base_details) == 1 and len(target_details) == 1:
        stage_deltas.append(
            {
                "stage": f"{rep_base.get('stage')} -> {rep_target.get('stage')}",
                "base_stage": rep_base.get("stage"),
                "target_stage": rep_target.get("stage"),
                "base": base_summary,
                "target": target_summary,
                "delta": overall_delta,
                "by_type_delta": by_type_delta,
                "by_slice_delta": by_slice_delta,
                "significance": significance,
            }
        )

    return RunCompareResult(
        base_run_id=base_id,
        target_run_id=target_id,
        comparable=True,
        reasons=(),
        comparability=comp.to_dict(),
        base_summary={
            "stage": rep_base.get("stage"),
            "is_baseline": bool(_get_field(base_run, "is_baseline")),
            "metrics": base_summary,
        },
        target_summary={
            "stage": rep_target.get("stage"),
            "is_baseline": bool(_get_field(target_run, "is_baseline")),
            "metrics": target_summary,
        },
        overall_delta=overall_delta,
        by_type_delta=by_type_delta,
        by_slice_delta=by_slice_delta,
        stage_deltas=stage_deltas,
        significance=significance,
        regressions=regressions,
        improvements=improvements,
    )


def render_compare_report(result: RunCompareResult) -> str:
    """将双 Run 对比结果渲染为 Markdown 证据报告；含逐题配对检验时标注 ``*`` / ``ns`` 与 95% CI。"""
    lines = [
        f"# 双 Run 对比报告：`{result.base_run_id}` vs `{result.target_run_id}`",
        "",
    ]
    if not result.comparable:
        lines.extend(["## 可比性校验未通过（已阻断 Δ 计算）", ""])
        for reason in result.reasons:
            lines.append(f"- {reason}")
        lines.append("")
        return "\n".join(lines)

    base_stage = (result.base_summary or {}).get("stage") or "base"
    target_stage = (result.target_summary or {}).get("stage") or "target"
    base_metrics = (result.base_summary or {}).get("metrics") or {}
    target_metrics = (result.target_summary or {}).get("metrics") or {}
    overall_delta = result.overall_delta or {}
    sig = result.significance or {}
    has_sig = bool(sig)

    lines.extend(
        [
            f"- **Base**：`{result.base_run_id}`（`{base_stage}`）",
            f"- **Target**：`{result.target_run_id}`（`{target_stage}`）",
            "",
            "## 核心指标对比（Δ）",
            "",
        ]
    )

    if has_sig:
        lines.extend(
            [
                "| 指标 | Base | Target | Δ | 统计检验（α=0.05） |",
                "| --- | --- | --- | --- | --- |",
            ]
        )
    else:
        lines.extend(
            [
                "| 指标 | Base | Target | Δ |",
                "| --- | --- | --- | --- |",
            ]
        )

    for key in overall_delta:
        digits = (
            1 if key in ("p50_ms", "p95_ms", "avg_delivered_chars", "avg_delivered_tokens") else 4
        )
        b_str = format_metric(base_metrics.get(key), digits=digits)
        t_str = format_metric(target_metrics.get(key), digits=digits)
        d_str = format_delta(overall_delta.get(key), digits=digits)
        if has_sig:
            entry = sig.get(key)
            if isinstance(entry, Mapping) and entry.get("p_value") is not None:
                marker = str(entry.get("marker") or ("*" if entry.get("significant") else "ns"))
                p_str = f"p={float(entry['p_value']):.4f}"
                if entry.get("test") == "paired_bootstrap" and entry.get("ci_low") is not None:
                    sig_cell = (
                        f"95% CI `[{float(entry['ci_low']):+.4f}, {float(entry['ci_high']):+.4f}]`, "
                        f"{p_str} (`{marker}`)"
                    )
                else:
                    sig_cell = f"McNemar {p_str} (`{marker}`)"
            else:
                sig_cell = "-"
            lines.append(f"| `{key}` | {b_str} | {t_str} | `{d_str}` | {sig_cell} |")
        else:
            lines.append(f"| `{key}` | {b_str} | {t_str} | `{d_str}` |")

    if result.by_slice_delta:
        lines.extend(
            [
                "",
                "## 能力分层 Δ 明细",
                "",
                "| 分层 | Δ `hit@1` | Δ `hit@k` | Δ `full_hit@k` | Δ `MRR` | Δ `R@k` | Δ `NDCG@k` |",
                "| --- | --- | --- | --- | --- | --- | --- |",
            ]
        )
        for slice_name, s_delta in result.by_slice_delta.items():
            lines.append(
                f"| `{slice_name}` | `{format_delta(s_delta.get('hit_at_1'), missing='-')}` | "
                f"`{format_delta(s_delta.get('hit_at_k'), missing='-')}` | "
                f"`{format_delta(s_delta.get('full_hit_at_k'), missing='-')}` | "
                f"`{format_delta(s_delta.get('mrr'), missing='-')}` | "
                f"`{format_delta(s_delta.get('recall_at_k'), missing='-')}` | "
                f"`{format_delta(s_delta.get('ndcg_at_k'), missing='-')}` |"
            )

    lines.append("")
    return "\n".join(lines)


def load_stage_details_from_disk(
    run_id: str,
    stages: Sequence[str],
    artifact_path: str | None = None,
) -> list[dict[str, Any]]:
    """从磁盘归档目录读取已完成阶段的汇总指标（用于失败/运行中跑批的部分结果展示）。"""

    from pathlib import Path
    from app.eval.runner import get_stage_spec
    from app.services.eval_manifest import REPO_ROOT

    run_dir = (
        Path(str(artifact_path))
        if artifact_path
        else (REPO_ROOT / "eval" / "runs" / "subsystem" / run_id)
    )
    details: list[dict[str, Any]] = []
    for stage_key in stages:
        res_path = run_dir / stage_key / "results.json"
        if not res_path.is_file():
            continue
        try:
            payload = json.loads(res_path.read_text(encoding="utf-8"))
            spec = get_stage_spec(stage_key)
            detail_entry: dict[str, Any] = {
                "stage": spec.stage,
                "stage_name": spec.name,
                "split_strategy": spec.split_strategy,
                "summary": payload.get("summary") or {},
                "operational": payload.get("operational") or {},
            }
            if payload.get("delivered_summary") is not None:
                detail_entry["delivered_summary"] = payload["delivered_summary"]
            if payload.get("delivered_metrics") is not None:
                detail_entry["delivered_metrics"] = payload["delivered_metrics"]
            if payload.get("research_metrics") is not None:
                detail_entry["research_metrics"] = payload["research_metrics"]
            details.append(detail_entry)
        except (ValueError, OSError):
            continue
    return details


def render_run_report(run: Any) -> str:
    """生成聚焦评测分数、阶段收益与代价的 Markdown 评测报告（支持失败任务部分结果）。"""
    run_id = str(_get_field(run, "id") or "")
    run_type = str(_get_field(run, "run_type") or "")
    meta = _extract_comparability_meta(run)
    dataset_id = str(meta.get("dataset_id") or "default")
    dataset_version = str(meta.get("dataset_version") or "v1")
    corpus_hash = str(meta.get("corpus_hash") or "")
    scoring_basis = str(meta.get("scoring_basis") or "span_overlap")
    k = int(meta.get("k") or 5)
    min_overlap = meta.get("min_overlap", 0.3)
    is_baseline = bool(_get_field(run, "is_baseline"))
    stages: Sequence[str] = tuple(_get_field(run, "stages") or ())
    select_arg = ",".join(stages) if stages else "all"
    summary_metrics = _get_field(run, "summary_metrics") or {}
    details: list[dict[str, Any]] = list(summary_metrics.get("stages_detail") or [])
    status_val = str(_get_field(run, "status") or "")
    error_val = _get_field(run, "error")

    # 失败或中断的跑批可能尚未回写 summary_metrics，尝试从磁盘阶段归档补齐已完成阶段
    if not details and stages:
        artifact_raw = _get_field(run, "artifact_path")
        details = load_stage_details_from_disk(
            run_id, stages, str(artifact_raw) if artifact_raw else None
        )

    lines = [
        f"# 评测效果报告：`{run_id}`",
        "",
        "## 跑批概览与口径",
        "",
        f"- **Run ID**：`{run_id}`",
        f"- **状态**：`{status_val or 'unknown'}`"
        + (f"（原因：`{error_val}`）" if error_val else ""),
        f"- **基线标记**：{'是（当前基线）' if is_baseline else '否'}",
        f"- **评测集**：`{dataset_id}`（版本 `{dataset_version}`）",
        f"- **语料内容哈希**：`{corpus_hash}`",
        f"- **统一判据**：`{scoring_basis}`（`k={k}`, `min_overlap={min_overlap}`）",
        f"- **计划阶段**：`{select_arg}`（已完成 {len(details)} / {max(len(stages), len(details))} 个阶段）",
        f"- **生成时间（UTC）**：`{datetime.now(timezone.utc).isoformat()}`",
        "",
    ]

    if run_type == "suite_r" and not details:
        sr_summary = summary_metrics.get("summary") or {}
        lines.extend(
            [
                "## Suite R 核心指标",
                "",
                "| 指标 | 数值 | 说明 |",
                "| --- | --- | --- |",
                f"| `false_gap_rate` | `{format_metric(sr_summary.get('false_gap_rate'))}` | 假缺口率（越低越好） |",
                f"| `gap_detection_rate` | `{format_metric(sr_summary.get('gap_detection_rate'))}` | 缺口检出率（越高越好） |",
                f"| `noise_robustness_rate` | `{format_metric(sr_summary.get('noise_robustness_rate'))}` | 抗干扰准确率（越高越好） |",
                f"| `unknown_rate` | `{format_metric(sr_summary.get('unknown_rate'))}` | 未知占比 |",
                f"| `invalid_rate` | `{format_metric(sr_summary.get('invalid_rate'))}` | 判定作废率 |",
                f"| `citation_traceability_rate` | `{format_metric(sr_summary.get('citation_traceability_rate'))}` | 引用回溯率 |",
                "",
            ]
        )
        return "\n".join(lines)

    if not details:
        lines.extend(["暂无已完成阶段的评测分数记录。", ""])
        return "\n".join(lines)

    lines.extend(
        [
            "## 阶段指标总览",
            "",
            f"| Stage | 切块策略 | `hit@1` | `hit@{k}` | `full_hit@{k}` | `MRR` | `R@{k}` | `NDCG@{k}` | `CP@{k}` | `CR@{k}` | 平均字符 | 平均 Token | `full_hit_per_1k_tokens` | `P50` (ms) | `P95` (ms) | 降级率 |",
            "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
        ]
    )

    for detail in details:
        m = _extract_stage_metrics(detail)
        stage_id = str(detail.get("stage") or "stage1")
        degraded_rate = (detail.get("operational") or {}).get("degraded_rate")
        lines.append(
            f"| `{stage_id}` | `{detail.get('split_strategy')}` | "
            f"{format_metric(m.get('hit_at_1'))} | {format_metric(m.get(f'hit_at_{k}'))} | "
            f"{format_metric(m.get(f'full_hit_at_{k}'))} | "
            f"{format_metric(m.get('mrr'))} | {format_metric(m.get(f'recall_at_{k}'))} | "
            f"{format_metric(m.get(f'ndcg_at_{k}'))} | "
            f"{format_metric(m.get(f'cp_at_{k}'))} | {format_metric(m.get(f'cr_at_{k}'))} | "
            f"{format_metric(m.get('avg_delivered_chars'), digits=1)} | "
            f"{format_metric(m.get('avg_delivered_tokens'), digits=1)} | "
            f"{format_metric(m.get('full_hit_per_1k_tokens'))} | "
            f"{format_metric(m.get('p50_ms'), digits=1)} | {format_metric(m.get('p95_ms'), digits=1)} | "
            f"{format_metric(degraded_rate)} |"
        )

    from app.eval.runner import (
        render_delivered_comparison_section,
        render_intent_gate_section,
        render_research_metrics_section,
        render_slice_matrix_section,
        render_trap_report_section,
    )

    slice_pairs = [
        (str(detail.get("stage") or "stage1"), (detail.get("summary") or {}).get("by_slice") or {})
        for detail in details
        if isinstance((detail.get("summary") or {}).get("by_slice"), Mapping)
        and (detail.get("summary") or {}).get("by_slice")
    ]
    if slice_pairs:
        lines.append("")
        lines.extend(render_slice_matrix_section(slice_pairs, k=k))

    trap_lines = render_trap_report_section(
        [
            (
                str(detail.get("stage") or "stage1"),
                (detail.get("summary") or {}).get("trap_report") or {},
            )
            for detail in details
        ]
    )
    if trap_lines:
        lines.append("")
        lines.extend(trap_lines)

    gate_lines = render_intent_gate_section(
        [
            (
                str(detail.get("stage") or "stage1"),
                (detail.get("summary") or {}).get("intent_gate_report")
                or (detail.get("operational") or {}).get("intent_gate_report")
                or {},
            )
            for detail in details
        ]
    )
    if gate_lines:
        lines.append("")
        lines.extend(gate_lines)

    for detail in details:
        dm = detail.get("delivered_metrics")
        if isinstance(dm, Mapping):
            m = _extract_stage_metrics(detail)
            lines.append("")
            lines.extend(
                render_delivered_comparison_section(
                    summary=m,
                    delivered_metrics=dm,
                    k=k,
                    stage_label="Stage 7" if detail.get("stage") == "stage7" else "Stage 6",
                )
            )
        rm = detail.get("research_metrics") or (detail.get("operational") or {}).get(
            "research_metrics"
        )
        if isinstance(rm, Mapping) and rm:
            lines.append("")
            lines.extend(render_research_metrics_section(rm))

    if len(details) >= 2:
        lines.extend(
            [
                "",
                "## 相邻阶段收益与代价（Δ）",
                "",
                f"| 阶段跃迁 | Δ `hit@1` | Δ `hit@{k}` | Δ `MRR` | Δ `R@{k}` | Δ 平均 Token | Δ `P95` (ms) |",
                "| --- | --- | --- | --- | --- | --- | --- |",
            ]
        )
        for idx in range(1, len(details)):
            prev_d = details[idx - 1]
            curr_d = details[idx]
            pm = _extract_stage_metrics(prev_d)
            cm = _extract_stage_metrics(curr_d)

            def _fmt_delta(key: str, digits: int = 4) -> str:
                pv = pm.get(key)
                cv = cm.get(key)
                if pv is None or cv is None:
                    return "N/A"
                diff = float(cv) - float(pv)
                sign = "+" if diff > 0 else ""
                return f"{sign}{diff:.{digits}f}"

            lines.append(
                f"| `{prev_d.get('stage')} → {curr_d.get('stage')}` | "
                f"{_fmt_delta('hit_at_1')} | {_fmt_delta(f'hit_at_{k}')} | "
                f"{_fmt_delta('mrr')} | {_fmt_delta(f'recall_at_{k}')} | "
                f"{_fmt_delta('avg_delivered_tokens', 1)} | {_fmt_delta('p95_ms', 1)} |"
            )

    lines.append("")
    return "\n".join(lines)
