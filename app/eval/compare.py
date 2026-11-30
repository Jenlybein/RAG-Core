"""评测双 Run 可比性校验、Side-by-Side 指标对比（Δ）与 Markdown 证据报告生成（#232）。"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from app.eval._helpers import format_metric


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
    stage_deltas: list[dict[str, Any]] = field(default_factory=list)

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
            "stage_deltas": self.stage_deltas,
        }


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
    if base_meta["corpus_hash"] != target_meta["corpus_hash"]:
        reasons.append(
            f"语料内容哈希（corpus_hash）不一致：base={base_meta['corpus_hash']!r} vs target={target_meta['corpus_hash']!r}"
        )
    if not allow_cross_chunking and _is_single_stage_run(base_run) and _is_single_stage_run(target_run):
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
    cp_k = _to_float(set_gate.get(f"cp_at_{k}", set_gate.get("cp_at_k")))
    cr_k = _to_float(set_gate.get(f"cr_at_{k}", set_gate.get("cr_at_k")))

    return {
        "hit_at_1": _to_float(ranking.get("hit_at_1")),
        f"hit_at_{k}": hit_k,
        f"full_hit_at_{k}": full_hit_k,
        "mrr": _to_float(ranking.get("mrr")),
        f"recall_at_{k}": recall_k,
        f"cp_at_{k}": cp_k,
        f"cr_at_{k}": cr_k,
        "p50_ms": _to_float(operational.get("p50_ms")),
        "p95_ms": _to_float(operational.get("p95_ms")),
        "avg_delivered_chars": _to_float(volume.get("avg_delivered_chars")),
        "avg_delivered_tokens": _to_float(volume.get("avg_delivered_tokens")),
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


def _compare_stage_pair(
    base_detail: Mapping[str, Any],
    target_detail: Mapping[str, Any],
) -> tuple[dict[str, float | None], dict[str, float | None], dict[str, float | None], dict[str, dict[str, float | None]]]:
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
            stage_deltas=[],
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
            stage_deltas.append(
                {
                    "stage": stage_key,
                    "base_stage": stage_key,
                    "target_stage": stage_key,
                    "base": b_m,
                    "target": t_m,
                    "delta": o_d,
                    "by_type_delta": bt_d,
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
        stage_deltas=stage_deltas,
    )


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
        f"- **状态**：`{status_val or 'unknown'}`" + (f"（原因：`{error_val}`）" if error_val else ""),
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
            f"| Stage | 切块策略 | `hit@1` | `hit@{k}` | `full_hit@{k}` | `MRR` | `R@{k}` | `CP@{k}` | `CR@{k}` | 平均字符 | 平均 Token | `P50` (ms) | `P95` (ms) | 降级率 |",
            "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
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
            f"{format_metric(m.get(f'cp_at_{k}'))} | {format_metric(m.get(f'cr_at_{k}'))} | "
            f"{format_metric(m.get('avg_delivered_chars'), digits=1)} | "
            f"{format_metric(m.get('avg_delivered_tokens'), digits=1)} | "
            f"{format_metric(m.get('p50_ms'), digits=1)} | {format_metric(m.get('p95_ms'), digits=1)} | "
            f"{format_metric(degraded_rate)} |"
        )

    for detail in details:
        dm = detail.get("delivered_metrics")
        if isinstance(dm, Mapping):
            m = _extract_stage_metrics(detail)
            lines.extend(
                [
                    "",
                    f"## Stage 6 `@k={k}` vs `@delivered` 对照表",
                    "",
                    f"| 指标 | `@k={k}`（主阶梯公平预算） | `@delivered`（完整去重交付） | 完整交付指标名 |",
                    "| --- | --- | --- | --- |",
                    f"| 命中率 (`hit`) | {format_metric(m.get(f'hit_at_{k}'))} | {format_metric(dm.get('hit_at_delivered'))} | `hit@delivered` |",
                    f"| 全要点覆盖率 (`full_hit`) | {format_metric(m.get(f'full_hit_at_{k}'))} | {format_metric(dm.get('full_hit_at_delivered'))} | `full_hit@delivered` |",
                    f"| 答案单元召回率 (`R`) | {format_metric(m.get(f'recall_at_{k}'))} | {format_metric(dm.get('recall_at_delivered'))} | `R@delivered` |",
                    f"| 平均交付切片数 | {format_metric(dm.get('avg_top_k_chunks'), digits=2) if dm.get('avg_top_k_chunks') is not None else f'≤ {k}'} | {format_metric(dm.get('avg_delivered_chunks'), digits=2)} | `avg_delivered_chunks` |",
                    f"| 平均交付字符数 | {format_metric(m.get('avg_delivered_chars'), digits=1)} | {format_metric(dm.get('avg_delivered_chars'), digits=1)} | `avg_delivered_chars` |",
                    f"| 平均交付 Token 数 | {format_metric(m.get('avg_delivered_tokens'), digits=1)} | {format_metric(dm.get('avg_delivered_tokens'), digits=1)} | `avg_delivered_tokens` |",
                ]
            )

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
