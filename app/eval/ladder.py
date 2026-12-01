"""渐进式阶段阶梯（Stage 0 ~ Stage 7）编排与 Markdown 证据报告生成（ADR-0037 / ADR-0038）。"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.eval._helpers import format_delta, format_metric
from app.eval.budget import (
    BudgetEstimate,
    BudgetThresholds,
    CostRates,
    enforce_budget_guardrail,
    estimate_ladder_budget,
)
from app.eval.dataset import EvalDataset, compute_corpus_hash
from app.eval.isolation import EvalIsolationBackend
from app.eval.runner import (
    DecomposeCallable,
    ResearchCallable,
    RetrieveCallable,
    StageRunResult,
    get_stage_spec,
    render_by_type_section,
    render_delivered_comparison_section,
    render_intent_gate_section,
    render_research_metrics_section,
    render_slice_matrix_section,
    render_trap_report_section,
    run_stage,
    stage_result_to_detail_dict,
)

ALL_STAGES: tuple[str, ...] = (
    "stage0",
    "stage1",
    "stage2",
    "stage3",
    "stage4",
    "stage5",
    "stage6",
    "stage7",
)


@dataclass(frozen=True, slots=True)
class LadderRunResult:
    """多阶段渐进式阶梯评测完整结果。"""

    dataset_id: str
    corpus_hash: str
    stages: tuple[str, ...]
    stage_results: tuple[StageRunResult, ...]
    budget_estimate: BudgetEstimate
    comparability: dict[str, Any]
    small2big_delta: dict[str, Any] | None
    report_markdown: str
    output_dir: Path | None = None
    aborted: bool = False
    aborted_stage: str | None = None
    aborted_reason: str | None = None
    fault_provider: str | None = None
    fault_capability: str | None = None
    upstream_code: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "dataset_id": self.dataset_id,
            "corpus_hash": self.corpus_hash,
            "stages": list(self.stages),
            "comparability": self.comparability,
            "small2big_delta": self.small2big_delta,
            "budget_estimate": self.budget_estimate.to_dict(),
            "aborted": self.aborted,
            "aborted_stage": self.aborted_stage,
            "aborted_reason": self.aborted_reason,
            "fault_provider": self.fault_provider,
            "fault_capability": self.fault_capability,
            "upstream_code": self.upstream_code,
            "stages_detail": [stage_result_to_detail_dict(r) for r in self.stage_results],
        }


def _stage_index(stage_key: str) -> int:
    return ALL_STAGES.index(stage_key)


def parse_stage_selection(select: str | Sequence[str] | None) -> tuple[str, ...]:
    """解析 ``--select`` 阶段选择参数，返回按阶梯顺序排列且去重的阶段元组。

    支持：``None`` / ``"all"``、逗号分隔列表（``"stage0,stage2,4"``）、区间（``"0-3"`` / ``"stage2..stage5"``）。
    """
    if select is None:
        return ALL_STAGES
    if isinstance(select, str):
        raw = select.strip()
        if not raw or raw.lower() == "all":
            return ALL_STAGES
        tokens = [part.strip() for part in raw.split(",") if part.strip()]
    else:
        tokens = [str(part).strip() for part in select if str(part).strip()]
        if not tokens or (len(tokens) == 1 and tokens[0].lower() == "all"):
            return ALL_STAGES

    selected: set[str] = set()
    for token in tokens:
        sep = (
            ".."
            if ".." in token
            else ("-" if "-" in token and not token.lower().startswith("stage-") else None)
        )
        if sep is not None:
            start_raw, end_raw = token.split(sep, 1)
            start_idx = _stage_index(get_stage_spec(start_raw).stage)
            end_idx = _stage_index(get_stage_spec(end_raw).stage)
            if start_idx > end_idx:
                raise ValueError(f"无效的阶段区间: {token!r}")
            selected.update(ALL_STAGES[start_idx : end_idx + 1])
        else:
            selected.add(get_stage_spec(token).stage)

    return tuple(s for s in ALL_STAGES if s in selected)


def _metric_delta(new_val: float | None, old_val: float | None) -> float | None:
    if new_val is None or old_val is None:
        return None
    return round(new_val - old_val, 6)


def compute_small2big_delta(stage_results: Sequence[StageRunResult]) -> dict[str, Any] | None:
    """计算 Stage 3（无折叠）与 Stage 4（small2big 父节折叠）的正交收益与上下文膨胀代价。"""
    by_stage = {r.stage: r for r in stage_results}
    s3 = by_stage.get("stage3")
    s4 = by_stage.get("stage4")
    if s3 is None or s4 is None:
        return None

    c3 = s3.summary.avg_delivered_chars
    c4 = s4.summary.avg_delivered_chars
    t3 = s3.summary.avg_delivered_tokens
    t4 = s4.summary.avg_delivered_tokens

    return {
        "hit_at_1_delta": _metric_delta(s4.summary.hit_at_1, s3.summary.hit_at_1),
        "hit_at_k_delta": _metric_delta(s4.summary.hit_at_k, s3.summary.hit_at_k),
        "full_hit_at_k_delta": _metric_delta(s4.summary.full_hit_at_k, s3.summary.full_hit_at_k),
        "mrr_delta": _metric_delta(s4.summary.mrr, s3.summary.mrr),
        "recall_at_k_delta": _metric_delta(s4.summary.recall_at_k, s3.summary.recall_at_k),
        "ndcg_at_k_delta": _metric_delta(s4.summary.ndcg_at_k, s3.summary.ndcg_at_k),
        "cp_at_k_delta": _metric_delta(s4.summary.cp_at_k, s3.summary.cp_at_k),
        "cr_at_k_delta": _metric_delta(s4.summary.cr_at_k, s3.summary.cr_at_k),
        "avg_delivered_chars_stage3": c3,
        "avg_delivered_chars_stage4": c4,
        "avg_delivered_chars_delta": _metric_delta(c4, c3),
        "avg_delivered_chars_ratio": round(c4 / c3, 4) if (c3 and c4 is not None) else None,
        "avg_delivered_tokens_stage3": t3,
        "avg_delivered_tokens_stage4": t4,
        "avg_delivered_tokens_delta": _metric_delta(t4, t3),
        "avg_delivered_tokens_ratio": round(t4 / t3, 4) if (t3 and t4 is not None) else None,
    }


def render_ladder_report(
    *,
    dataset_id: str,
    corpus_hash: str,
    stages: Sequence[str],
    stage_results: Sequence[StageRunResult],
    comparability: Mapping[str, Any],
    small2big_delta: Mapping[str, Any] | None,
) -> str:
    """生成包含可比性元数据、全阶梯指标表、small2big 代价对比与复现命令的 Markdown 证据报告。"""
    k = comparability.get("k", 5)
    min_overlap = comparability.get("min_overlap", 0.3)
    select_arg = ",".join(stages)

    lines = [
        "# 渐进式阶段阶梯评测报告（Stage Ladder）",
        "",
        "## 可比性元数据",
        "",
        f"- **评测集**：`{dataset_id}`",
        f"- **语料内容哈希**：`{corpus_hash}`",
        f"- **统一判据**：跨粒度区间重叠（`k={k}`, `min_overlap={min_overlap}`）",
        f"- **执行阶段**：`{select_arg}`",
        f"- **生成时间（UTC）**：`{datetime.now(timezone.utc).isoformat()}`",
    ]
    aborted_res = next((r for r in stage_results if r.operational.get("aborted")), None)
    if aborted_res is not None:
        ab_op = aborted_res.operational
        lines.extend(
            [
                "",
                "## 熔断中止说明",
                "",
                f"- **状态**：阶段 `{aborted_res.stage}` 触发不可重试上游账务/鉴权致命错熔断（`aborted=True`），已立刻停止后续阶段与剩余题目请求",
                f"- **中止阶段**：`{aborted_res.stage}`",
                f"- **中止原因**：`{ab_op.get('aborted_reason') or '-'}`",
                f"- **故障供应商**：`{ab_op.get('fault_provider') or '-'}`",
                f"- **故障能力位**：`{ab_op.get('fault_capability') or '-'}`",
                f"- **上游错误码**：`{ab_op.get('upstream_code') or '-'}`",
            ]
        )
    lines.extend(
        [
            "",
            "## 阶段对照总表",
            "",
            f"| Stage | 切块策略 | `hit@1` | `hit@{k}` | `full_hit@{k}` | `MRR` | `R@{k}` | `NDCG@{k}` | `CP@{k}` | `CR@{k}` | 平均字符 | 平均Token | `full_hit_per_1k_tokens` | P50 (ms) | P95 (ms) | 降级率 | 模型调用 (E/R/L) | 预估费用 |",
            "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
        ]
    )

    for r in stage_results:
        s = r.summary
        op = r.operational
        calls = op.get("model_calls", {})
        call_str = f"{calls.get('embedding', 0)}/{calls.get('rerank', 0)}/{calls.get('llm', 0)}"
        lines.append(
            f"| `{r.stage}` | `{r.split_strategy}` | {format_metric(s.hit_at_1)} | {format_metric(s.hit_at_k)} | "
            f"{format_metric(s.full_hit_at_k)} | {format_metric(s.mrr)} | {format_metric(s.recall_at_k)} | "
            f"{format_metric(s.ndcg_at_k)} | {format_metric(s.cp_at_k)} | {format_metric(s.cr_at_k)} | "
            f"{format_metric(s.avg_delivered_chars, digits=1)} | {format_metric(s.avg_delivered_tokens, digits=1)} | "
            f"{format_metric(s.full_hit_per_1k_tokens)} | "
            f"{format_metric(op.get('p50_ms'), digits=1)} | {format_metric(op.get('p95_ms'), digits=1)} | "
            f"{format_metric(op.get('degraded_rate'))} | `{call_str}` | `${format_metric(op.get('estimated_cost_usd'), digits=6)}` |"
        )

    stage_slice_pairs = [(r.stage, r.summary.by_slice) for r in stage_results if r.summary.by_slice]
    if stage_slice_pairs:
        lines.append("")
        lines.extend(render_slice_matrix_section(stage_slice_pairs, k=k))

    trap_lines = render_trap_report_section(
        [(r.stage, r.summary.trap_report) for r in stage_results]
    )
    if trap_lines:
        lines.append("")
        lines.extend(trap_lines)

    gate_lines = render_intent_gate_section(
        [
            (r.stage, r.summary.intent_gate_report or r.operational.get("intent_gate_report") or {})
            for r in stage_results
        ]
    )
    if gate_lines:
        lines.append("")
        lines.extend(gate_lines)

    for r in stage_results:
        if r.delivered_summary is not None:
            lines.append("")
            lines.extend(
                render_delivered_comparison_section(
                    summary=r.summary,
                    delivered_summary=r.delivered_summary,
                    delivered_metrics=r.delivered_metrics,
                    stage_label="Stage 7" if r.stage == "stage7" else "Stage 6",
                )
            )
        rm = r.research_metrics or r.operational.get("research_metrics")
        if rm:
            lines.append("")
            lines.extend(render_research_metrics_section(rm))

    if stage_results and stage_results[-1].summary.by_type:
        last_res = stage_results[-1]
        lines.append("")
        lines.extend(
            render_by_type_section(
                last_res.summary.by_type,
                k=k,
                heading=f"## 分题型明细（`{last_res.stage}`）",
            )
        )

    if small2big_delta is not None:
        lines.extend(
            [
                "",
                "## Stage 3 vs Stage 4（small2big 父节折叠收益与膨胀代价）",
                "",
                "| 维度 | 变化量 (Δ) | 倍数 / 备注 |",
                "| --- | --- | --- |",
                f"| `hit@1` | `{format_delta(small2big_delta.get('hit_at_1_delta'))}` | 首条命中变化 |",
                f"| `hit@{k}` | `{format_delta(small2big_delta.get('hit_at_k_delta'))}` | Top-{k} 命中变化 |",
                f"| `full_hit@{k}` | `{format_delta(small2big_delta.get('full_hit_at_k_delta'))}` | 全要点覆盖变化 |",
                f"| `MRR` | `{format_delta(small2big_delta.get('mrr_delta'))}` | 排序倒数变化 |",
                f"| `R@{k}` | `{format_delta(small2big_delta.get('recall_at_k_delta'))}` | 答案单元召回变化 |",
                f"| `NDCG@{k}` | `{format_delta(small2big_delta.get('ndcg_at_k_delta'))}` | 排序折损增益变化 |",
                f"| `avg_delivered_chars` | `{format_delta(small2big_delta.get('avg_delivered_chars_delta'), digits=1)}` | 膨胀倍数 `{format_metric(small2big_delta.get('avg_delivered_chars_ratio'), digits=2)}x` |",
                f"| `avg_delivered_tokens` | `{format_delta(small2big_delta.get('avg_delivered_tokens_delta'), digits=1)}` | 膨胀倍数 `{format_metric(small2big_delta.get('avg_delivered_tokens_ratio'), digits=2)}x` |",
            ]
        )

    lines.extend(
        [
            "",
            "## 复现命令",
            "",
            "### 整套阶梯复现",
            "",
            "```bash",
            f"uv run python -m app.eval run-ladder --select {select_arg} --dataset-id {dataset_id}",
            "```",
            "",
            "### 逐阶段复现",
            "",
            "```bash",
        ]
    )
    for r in stage_results:
        lines.append(
            f"uv run python -m app.eval run-stage --stage {r.stage} --dataset-id {dataset_id}"
        )
    lines.extend(["```", ""])
    return "\n".join(lines)


async def run_ladder(
    dataset: EvalDataset,
    corpus: Mapping[str, str],
    *,
    select: str | Sequence[str] | None = None,
    dataset_id: str = "default",
    tenant_id: str | None = None,
    top_k: int | None = None,
    min_overlap: float = 0.3,
    rebuild: bool = False,
    output_dir: Path | None = None,
    confirm_budget: bool = False,
    avg_sub_queries: int = 3,
    rates: CostRates | None = None,
    thresholds: BudgetThresholds | None = None,
    db: Any | None = None,
    isolation_backend: EvalIsolationBackend | None = None,
    retrieve_fn: RetrieveCallable | None = None,
    decompose_fn: DecomposeCallable | None = None,
    research_fn: ResearchCallable | None = None,
) -> LadderRunResult:
    """按单变量递进顺序执行 Stage 0 ~ Stage 7 阶梯（支持 ``--select`` 子集与预算熔断）。"""
    stages = parse_stage_selection(select)
    budget = estimate_ladder_budget(
        stages,
        question_count=len(dataset.questions),
        avg_sub_queries=avg_sub_queries,
        rates=rates,
        thresholds=thresholds,
    )
    enforce_budget_guardrail(budget, confirmed=confirm_budget)

    resolved_k = top_k if top_k is not None else dataset.k
    corpus_hash = dataset.corpus_hash or compute_corpus_hash(corpus)

    results: list[StageRunResult] = []
    aborted = False
    aborted_stage: str | None = None
    aborted_reason: str | None = None
    fault_provider: str | None = None
    fault_capability: str | None = None
    upstream_code: str | None = None

    for stage_key in stages:
        stage_out = (output_dir / stage_key) if output_dir is not None else None
        res = await run_stage(
            stage_key,
            dataset,
            corpus,
            dataset_id=dataset_id,
            tenant_id=tenant_id,
            top_k=resolved_k,
            min_overlap=min_overlap,
            rebuild=rebuild,
            output_dir=stage_out,
            db=db,
            isolation_backend=isolation_backend,
            retrieve_fn=retrieve_fn,
            decompose_fn=decompose_fn,
            research_fn=research_fn,
        )
        results.append(res)
        if res.operational.get("aborted"):
            aborted = True
            aborted_stage = res.stage
            aborted_reason = res.operational.get("aborted_reason")
            fault_provider = res.operational.get("fault_provider")
            fault_capability = res.operational.get("fault_capability")
            upstream_code = res.operational.get("upstream_code")
            break

    comparability: dict[str, Any] = {
        "dataset_id": dataset_id,
        "corpus_hash": corpus_hash,
        "k": resolved_k,
        "min_overlap": min_overlap,
        "stages": list(stages),
        "all_comparable": True,
    }
    small2big_delta = compute_small2big_delta(results)
    report_md = render_ladder_report(
        dataset_id=dataset_id,
        corpus_hash=corpus_hash,
        stages=stages,
        stage_results=results,
        comparability=comparability,
        small2big_delta=small2big_delta,
    )

    ladder_result = LadderRunResult(
        dataset_id=dataset_id,
        corpus_hash=corpus_hash,
        stages=stages,
        stage_results=tuple(results),
        budget_estimate=budget,
        comparability=comparability,
        small2big_delta=small2big_delta,
        report_markdown=report_md,
        output_dir=output_dir,
        aborted=aborted,
        aborted_stage=aborted_stage,
        aborted_reason=aborted_reason,
        fault_provider=fault_provider,
        fault_capability=fault_capability,
        upstream_code=upstream_code,
    )

    if output_dir is not None:
        output_dir.mkdir(parents=True, exist_ok=True)
        (output_dir / "ladder_summary.json").write_text(
            json.dumps(ladder_result.to_dict(), ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        (output_dir / "report.md").write_text(report_md, encoding="utf-8")

    return ladder_result
