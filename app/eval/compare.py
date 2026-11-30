"""评测双 Run 可比性校验、Side-by-Side 指标对比（Δ）与 Markdown 证据报告生成（#232）。"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any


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

    return {
        "dataset_id": dataset_id,
        "dataset_version": dataset_version,
        "corpus_hash": corpus_hash,
        "scoring_basis": scoring_basis,
        "scoring_criterion": scoring_criterion,
        "k": k_val,
        "min_overlap": min_overlap,
    }


def check_comparability(base_run: Any, target_run: Any) -> ComparabilityResult:
    """强制执行可比性校验：评测集 ID/版本、语料哈希与判据口径必须一致。"""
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
    recall_k = _to_float(ranking.get(f"recall_at_{k}", ranking.get("recall_at_k")))
    cp_k = _to_float(set_gate.get(f"cp_at_{k}", set_gate.get("cp_at_k")))
    cr_k = _to_float(set_gate.get(f"cr_at_{k}", set_gate.get("cr_at_k")))

    return {
        "hit_at_1": _to_float(ranking.get("hit_at_1")),
        f"hit_at_{k}": hit_k,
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


def compare_runs(base_run: Any, target_run: Any) -> RunCompareResult:
    """对比两次评测 Run；不可比时阻断 Δ 计算并返回明确原因。"""
    base_id = str(_get_field(base_run, "id") or "")
    target_id = str(_get_field(target_run, "id") or "")
    comp = check_comparability(base_run, target_run)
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


def _fmt_num(value: float | None, *, digits: int = 4) -> str:
    if value is None:
        return "N/A"
    return f"{value:.{digits}f}"


def render_run_report(run: Any) -> str:
    """生成带可比性元数据、逐项指标与逐项 CLI 复现命令的 Markdown 证据报告。"""
    run_id = str(_get_field(run, "id") or "")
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
    details: list[dict[str, Any]] = list(
        (_get_field(run, "summary_metrics") or {}).get("stages_detail") or []
    )

    lines = [
        f"# 评测证据报告：`{run_id}`",
        "",
        "## 可比性元数据",
        "",
        f"- **Run ID**：`{run_id}`",
        f"- **基线标记**：{'是（当前基线）' if is_baseline else '否'}",
        f"- **评测集**：`{dataset_id}`（版本 `{dataset_version}`）",
        f"- **语料内容哈希**：`{corpus_hash}`",
        f"- **统一判据**：`{scoring_basis}`（`k={k}`, `min_overlap={min_overlap}`）",
        f"- **执行阶段**：`{select_arg}`",
        f"- **生成时间（UTC）**：`{datetime.now(timezone.utc).isoformat()}`",
        "",
        "## 阶段指标总览",
        "",
        f"| Stage | 切块策略 | `hit@1` | `hit@{k}` | `MRR` | `R@{k}` | `CP@{k}` | `CR@{k}` | `avg_delivered_chars` | `avg_delivered_tokens` | `P50` (ms) | `P95` (ms) |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]

    for detail in details:
        m = _extract_stage_metrics(detail)
        lines.append(
            f"| `{detail.get('stage')}` | `{detail.get('split_strategy')}` | "
            f"{_fmt_num(m.get('hit_at_1'))} | {_fmt_num(m.get(f'hit_at_{k}'))} | "
            f"{_fmt_num(m.get('mrr'))} | {_fmt_num(m.get(f'recall_at_{k}'))} | "
            f"{_fmt_num(m.get(f'cp_at_{k}'))} | {_fmt_num(m.get(f'cr_at_{k}'))} | "
            f"{_fmt_num(m.get('avg_delivered_chars'), digits=1)} | "
            f"{_fmt_num(m.get('avg_delivered_tokens'), digits=1)} | "
            f"{_fmt_num(m.get('p50_ms'), digits=1)} | {_fmt_num(m.get('p95_ms'), digits=1)} |"
        )

    rep_stage = str(details[-1].get("stage")) if details else (stages[-1] if stages else "stage1")
    base_cmd = (
        f"uv run python -m app.eval run-stage --stage {rep_stage} "
        f"--dataset-id {dataset_id} --top-k {k} --min-overlap {min_overlap}"
    )

    lines.extend(
        [
            "",
            "## 核心指标与逐项 CLI 复现命令",
            "",
            "| 指标 | 口径说明 | 复现 CLI 命令 |",
            "| --- | --- | --- |",
            f"| `hit@1` | 首条即命中金标答案单元的题目占比 | `{base_cmd}` |",
            f"| `hit@{k}` | Top-{k} 内命中至少一个答案单元的题目占比 | `{base_cmd}` |",
            f"| `MRR` | 首个命中位置的倒数均值 | `{base_cmd}` |",
            f"| `R@{k}` | Top-{k} 召回答案单元占标注单元总数比例 | `{base_cmd}` |",
            f"| `CP@{k}` | 集合精确率（返回去重命中片数 / 返回条数） | `{base_cmd}` |",
            f"| `CR@{k}` | 集合召回率（命中答案单元数 / 标注单元数） | `{base_cmd}` |",
            f"| `avg_delivered_chars` | 单次请求交付切片平均总字符数 | `{base_cmd}` |",
            f"| `avg_delivered_tokens` | 单次请求交付切片平均总 Token 数 | `{base_cmd}` |",
            f"| `P50` / `P95` | 端到端检索延迟 50/95 分位（ms） | `{base_cmd}` |",
            "",
            "### 整套阶梯一键复现",
            "",
            "```bash",
            f"uv run python -m app.eval run-ladder --select {select_arg} --dataset-id {dataset_id} --top-k {k} --min-overlap {min_overlap}",
            "```",
            "",
        ]
    )
    return "\n".join(lines)
