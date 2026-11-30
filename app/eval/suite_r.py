"""Suite R：受控 Research 缺口评测与引用回溯率（ADR-0037）。"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.eval._helpers import format_metric
from app.eval.budget import estimate_cost_from_calls
from app.eval.dataset import compute_corpus_hash, derive_heading_spans, load_corpus
from app.eval.runner import _archive_run_artifacts

SUPPORTED = "supported"
NONE = "none"
UNKNOWN = "unknown"

_SECTION_NUM_RE = re.compile(r"^(\d+(?:\.\d+)*)\b")
_WS_RE = re.compile(r"\s+")


@dataclass(frozen=True, slots=True)
class SuiteRPointExpectation:
    """受控覆盖判定的单个要点期望。"""

    index: int
    text: str
    expected: str
    unit: str = ""


@dataclass(frozen=True, slots=True)
class SuiteRCase:
    """Suite R 单条受控评测用例。"""

    case_id: str
    query: str
    pool: tuple[dict[str, Any], ...]
    expectations: tuple[SuiteRPointExpectation, ...]
    condition: str = "A"
    case_type: str = "coverage"
    citations: tuple[dict[str, Any], ...] = ()


@dataclass(frozen=True, slots=True)
class SuiteRVerdict:
    """Suite R 单条用例的判定/运行输出。"""

    case_id: str
    condition: str
    statuses: tuple[str, ...] | None
    invalid_reason: str | None = None
    citations: tuple[dict[str, Any], ...] = ()
    gaps: tuple[str, ...] = ()
    answer: str | None = None
    answer_rejected_reason: str | None = None
    insufficient_blocks: int = 0
    model_calls: int = 0
    latency_ms: float = 0.0


@dataclass(frozen=True, slots=True)
class SuiteRConditionSummary:
    """按条件（A / B / C / gate）汇总的覆盖与缺口指标。"""

    condition: str
    cases: int
    point_verdicts: int
    expected_supported: int
    expected_none: int
    false_gap: int
    none_detected: int
    supported_on_expected: int
    false_supported: int
    judged_unknown: int
    cases_invalidated: int
    false_gap_rate: float | None
    gap_detection_rate: float | None
    noise_robustness_rate: float | None
    unknown_rate: float | None
    false_supported_rate: float | None
    invalid_rate: float | None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class CitationTraceabilitySummary:
    """引用回溯率（citation traceability rate）汇总。"""

    total_citations: int
    traceable_citations: int
    traceability_rate: float | None
    untraceable: tuple[dict[str, Any], ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "total_citations": self.total_citations,
            "traceable_citations": self.traceable_citations,
            "traceability_rate": self.traceability_rate,
            "untraceable": list(self.untraceable),
        }


@dataclass(frozen=True, slots=True)
class SuiteRSummary:
    """Suite R 完整汇总指标。"""

    false_gap_rate: float | None
    gap_detection_rate: float | None
    noise_robustness_rate: float | None
    unknown_rate: float | None
    invalid_rate: float | None
    citation_traceability_rate: float | None
    gap_appearance_rate: float | None
    intercept_rate: float | None
    by_condition: dict[str, SuiteRConditionSummary]
    citation_traceability: CitationTraceabilitySummary

    def to_dict(self) -> dict[str, Any]:
        return {
            "false_gap_rate": self.false_gap_rate,
            "gap_detection_rate": self.gap_detection_rate,
            "noise_robustness_rate": self.noise_robustness_rate,
            "unknown_rate": self.unknown_rate,
            "invalid_rate": self.invalid_rate,
            "citation_traceability_rate": self.citation_traceability_rate,
            "gap_appearance_rate": self.gap_appearance_rate,
            "intercept_rate": self.intercept_rate,
            "by_condition": {k: v.to_dict() for k, v in self.by_condition.items()},
            "citation_traceability": self.citation_traceability.to_dict(),
        }


@dataclass(frozen=True, slots=True)
class SuiteRRunResult:
    """Suite R 端到端运行结果与归档产物路径。"""

    suite: str
    dataset_id: str
    conditions: tuple[str, ...]
    summary: SuiteRSummary
    operational: dict[str, Any]
    environment: dict[str, Any]
    report_markdown: str
    output_dir: Path | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "suite": self.suite,
            "dataset_id": self.dataset_id,
            "conditions": list(self.conditions),
            "summary": self.summary.to_dict(),
            "operational": self.operational,
            "environment": self.environment,
        }


JudgeCallable = Callable[[SuiteRCase], Awaitable[SuiteRVerdict]]


def _rate(numerator: int, denominator: int) -> float | None:
    if denominator <= 0:
        return None
    return round(numerator / denominator, 4)


def _normalize_ws(text: str) -> str:
    return _WS_RE.sub(" ", text).strip()


def _section_number(heading: str) -> str | None:
    tail = heading.split(">")[-1].strip()
    m = _SECTION_NUM_RE.match(tail)
    return m.group(1) if m else None


def resolve_citation_in_corpus(
    *,
    document: str,
    section: str,
    snippet: str,
    corpus: Mapping[str, str],
) -> dict[str, Any]:
    """机械校验单条引用能否按「文档 + 节 + 片段」还原到语料原文。"""
    stem = document.strip()
    if stem.endswith(".md"):
        stem = stem[:-3]
    doc_text = corpus.get(stem)
    if doc_text is None:
        return {"ok": False, "reason": "unknown-document", "document": stem, "section": section}

    spans = derive_heading_spans(doc_text)
    sec_norm = section.strip()
    sec_num = _section_number(sec_norm)

    matched_text: str | None = None
    if sec_norm in spans:
        sp = spans[sec_norm]
        matched_text = doc_text[sp.start : sp.end]
    else:
        for h_path, sp in spans.items():
            tail = h_path.split(">")[-1].strip()
            if tail == sec_norm or (sec_num and _section_number(h_path) == sec_num):
                matched_text = doc_text[sp.start : sp.end]
                break

    if matched_text is None:
        return {"ok": False, "reason": "unknown-section", "document": stem, "section": sec_norm}

    needle = _normalize_ws(snippet)
    if not needle:
        return {"ok": False, "reason": "empty-snippet", "document": stem, "section": sec_norm}

    haystack = _normalize_ws(matched_text)
    offset = haystack.find(needle)
    if offset < 0:
        return {
            "ok": False,
            "reason": "snippet-not-in-section",
            "document": stem,
            "section": sec_norm,
        }
    return {
        "ok": True,
        "reason": "resolved",
        "document": stem,
        "section": sec_norm,
        "offset": offset,
    }


def evaluate_citation_traceability(
    citations: Sequence[Mapping[str, Any]],
    corpus: Mapping[str, str],
) -> CitationTraceabilitySummary:
    """计算批量引用的引用回溯率（citation traceability rate）。"""
    total = 0
    traceable = 0
    untraceable: list[dict[str, Any]] = []
    for item in citations:
        total += 1
        doc = str(item.get("document") or "")
        sec = str(item.get("section") or item.get("heading_path") or "")
        snip = str(item.get("snippet") or item.get("content") or "")
        res = resolve_citation_in_corpus(document=doc, section=sec, snippet=snip, corpus=corpus)
        if res["ok"]:
            traceable += 1
        else:
            untraceable.append(
                {
                    "question": item.get("question") or item.get("case_id"),
                    "document": doc,
                    "section": sec,
                    "reason": res["reason"],
                    "snippet": snip,
                }
            )
    return CitationTraceabilitySummary(
        total_citations=total,
        traceable_citations=traceable,
        traceability_rate=_rate(traceable, total),
        untraceable=tuple(untraceable),
    )


def _summarize_condition(
    condition: str,
    pairs: Sequence[tuple[SuiteRCase, SuiteRVerdict]],
) -> SuiteRConditionSummary:
    total_cases = len(pairs)
    point_verdicts = 0
    expected_supported = 0
    expected_none = 0
    false_gap = 0
    none_detected = 0
    supported_on_expected = 0
    false_supported = 0
    judged_unknown = 0
    cases_invalidated = 0

    for case, verdict in pairs:
        point_verdicts += len(case.expectations)
        exp_sup_case = sum(1 for e in case.expectations if e.expected == SUPPORTED)
        exp_none_case = sum(1 for e in case.expectations if e.expected == NONE)
        expected_supported += exp_sup_case
        expected_none += exp_none_case

        if verdict.statuses is None:
            cases_invalidated += 1
            continue

        for exp, st in zip(case.expectations, verdict.statuses, strict=True):
            if st == UNKNOWN:
                judged_unknown += 1
            if exp.expected == SUPPORTED and st == SUPPORTED:
                supported_on_expected += 1
            elif exp.expected == SUPPORTED and st == NONE:
                false_gap += 1
            elif exp.expected == NONE and st == SUPPORTED:
                false_supported += 1
            elif exp.expected == NONE and st == NONE:
                none_detected += 1

    total_points = expected_supported + expected_none
    return SuiteRConditionSummary(
        condition=condition,
        cases=total_cases,
        point_verdicts=point_verdicts,
        expected_supported=expected_supported,
        expected_none=expected_none,
        false_gap=false_gap,
        none_detected=none_detected,
        supported_on_expected=supported_on_expected,
        false_supported=false_supported,
        judged_unknown=judged_unknown,
        cases_invalidated=cases_invalidated,
        false_gap_rate=_rate(false_gap, expected_supported),
        gap_detection_rate=_rate(none_detected, expected_none),
        noise_robustness_rate=_rate(supported_on_expected, expected_supported),
        unknown_rate=_rate(judged_unknown, total_points),
        false_supported_rate=_rate(false_supported, expected_none),
        invalid_rate=_rate(cases_invalidated, total_cases),
    )


def score_suite_r_verdicts(
    cases: Sequence[SuiteRCase],
    verdicts: Sequence[SuiteRVerdict],
    *,
    corpus: Mapping[str, str] | None = None,
) -> SuiteRSummary:
    """纯函数聚合 Suite R 覆盖判定与引用回溯指标（零外部依赖）。"""
    verdict_by_key = {(v.case_id, v.condition): v for v in verdicts}
    grouped: dict[str, list[tuple[SuiteRCase, SuiteRVerdict]]] = {}
    all_citations: list[dict[str, Any]] = []
    gap_cases = 0
    intercepted_cases = 0
    gate_total = 0

    for case in cases:
        v = verdict_by_key.get((case.case_id, case.condition))
        if v is None:
            continue
        grouped.setdefault(case.condition, []).append((case, v))
        all_citations.extend(dict(c) for c in v.citations)
        if case.case_type == "gap_gate" or case.condition == "gate":
            gate_total += 1
            if v.gaps:
                gap_cases += 1
                if v.answer_rejected_reason == "gap_not_declared":
                    intercepted_cases += 1

    by_condition = {
        cond: _summarize_condition(cond, pairs)
        for cond, pairs in sorted(grouped.items())
    }

    total_expected_sup = sum(c.expected_supported for c in by_condition.values())
    total_expected_none = sum(c.expected_none for c in by_condition.values())
    total_false_gap = sum(c.false_gap for c in by_condition.values())
    total_none_det = sum(c.none_detected for c in by_condition.values())
    total_unknown = sum(c.judged_unknown for c in by_condition.values())
    total_invalid = sum(c.cases_invalidated for c in by_condition.values())
    total_cases = sum(c.cases for c in by_condition.values())

    cond_a = by_condition.get("A")
    cond_b = by_condition.get("B")
    cond_c = by_condition.get("C")

    false_gap_rate = cond_a.false_gap_rate if cond_a else _rate(total_false_gap, total_expected_sup)
    gap_detection_rate = (
        cond_b.gap_detection_rate if cond_b else _rate(total_none_det, total_expected_none)
    )
    noise_robustness_rate = cond_c.noise_robustness_rate if cond_c else None

    if corpus is not None and all_citations:
        trace_summary = evaluate_citation_traceability(all_citations, corpus)
    else:
        trace_summary = CitationTraceabilitySummary(
            total_citations=len(all_citations),
            traceable_citations=0,
            traceability_rate=None,
            untraceable=(),
        )

    return SuiteRSummary(
        false_gap_rate=false_gap_rate,
        gap_detection_rate=gap_detection_rate,
        noise_robustness_rate=noise_robustness_rate,
        unknown_rate=_rate(total_unknown, total_expected_sup + total_expected_none),
        invalid_rate=_rate(total_invalid, total_cases),
        citation_traceability_rate=trace_summary.traceability_rate,
        gap_appearance_rate=_rate(gap_cases, gate_total) if gate_total else None,
        intercept_rate=_rate(intercepted_cases, gap_cases) if gap_cases else None,
        by_condition=by_condition,
        citation_traceability=trace_summary,
    )


def render_suite_r_report(
    *,
    dataset_id: str,
    summary: SuiteRSummary,
    operational: Mapping[str, Any],
    environment: Mapping[str, Any],
) -> str:
    """生成 Suite R Markdown 评测报告（含可比性元数据与复现命令）。"""
    comp = environment.get("comparability") or {}
    lines = [
        "# Suite R：受控 Research 缺口评测报告",
        "",
        "## 可比性元数据",
        "",
        f"- **评测集**：`{dataset_id}`",
        f"- **语料哈希**：`{comp.get('corpus_hash', environment.get('corpus_hash', ''))}`",
        f"- **评测条件**：`{','.join(environment.get('conditions', []))}`",
        f"- **生成时间（UTC）**：`{environment.get('timestamp', '')}`",
        "",
        "## 核心指标",
        "",
        "| 指标 | 读数 | 说明 |",
        "| --- | --- | --- |",
        f"| 假缺口率 (`false_gap_rate`) | `{format_metric(summary.false_gap_rate)}` | Condition A 满池误判缺口比例 |",
        f"| 缺口检出率 (`gap_detection_rate`) | `{format_metric(summary.gap_detection_rate)}` | Condition B 缺一块检出 `none` 比例 |",
        f"| 抗干扰率 (`noise_robustness_rate`) | `{format_metric(summary.noise_robustness_rate)}` | Condition C 加干扰保持 `supported` 比例 |",
        f"| `unknown` 率 (`unknown_rate`) | `{format_metric(summary.unknown_rate)}` | 覆盖判定残留 `unknown` 比例 |",
        f"| 判定作废率 (`invalid_rate`) | `{format_metric(summary.invalid_rate)}` | 输出不合规整份作废比例 |",
        f"| 引用回溯率 (`citation_traceability_rate`) | `{format_metric(summary.citation_traceability_rate)}` | 引用还原到语料原文比例 |",
        "",
        "## 分条件明细",
        "",
        "| 条件 | 题数 | 要点数 | 假缺口 | 缺口检出 | 抗干扰 | `unknown` | 作废 |",
        "| --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for cond, cs in summary.by_condition.items():
        lines.append(
            f"| `{cond}` | {cs.cases} | {cs.point_verdicts} | "
            f"`{format_metric(cs.false_gap_rate)}` | `{format_metric(cs.gap_detection_rate)}` | "
            f"`{format_metric(cs.noise_robustness_rate)}` | `{format_metric(cs.unknown_rate)}` | "
            f"`{format_metric(cs.invalid_rate)}` |"
        )

    calls = operational.get("model_calls", {})
    lines.extend(
        [
            "",
            "## 运行与成本读数",
            "",
            f"- 延迟：`P50 = {format_metric(operational.get('p50_ms'), digits=1)} ms`",
            f"- 模型调用：`llm={calls.get('llm', 0)}`",
            f"- 预估费用：`${format_metric(operational.get('estimated_cost_usd'), digits=6)}`",
            "",
            "## 复现命令",
            "",
            "```bash",
            f"uv run python -m app.eval run-suite-r --dataset-id {dataset_id}",
            "```",
            "",
        ]
    )
    return "\n".join(lines)


def build_suite_r_cases_from_payload(
    payload: Mapping[str, Any],
    corpus: Mapping[str, str],
    *,
    conditions: Sequence[str] = ("A", "B", "C"),
    fallback_to_query: bool = False,
) -> list[SuiteRCase]:
    """从题集字典与语料映射构造 Suite R 受控评测用例（A 满池 / B 缺一块 / C 加干扰）。"""
    raw_questions = payload.get("questions") or []

    all_sections: list[dict[str, Any]] = []
    for stem, text in sorted(corpus.items()):
        for h_path, sp in derive_heading_spans(text).items():
            all_sections.append(
                {
                    "document": stem,
                    "section": h_path,
                    "content": text[sp.start : sp.end],
                }
            )

    cases: list[SuiteRCase] = []
    for q in raw_questions:
        qid = str(q["id"])
        query = str(q["query"])
        points = [str(p) for p in (q.get("answer_points") or [])]
        if not points:
            if not fallback_to_query:
                continue
            points = [query]
        expected_docs = set()
        for rel in q.get("relevant") or []:
            if isinstance(rel, Mapping) and rel.get("document"):
                expected_docs.add(str(rel["document"]))
        if not expected_docs and q.get("expected_documents"):
            expected_docs = {str(d) for d in q["expected_documents"]}

        base_pool = [s for s in all_sections if s["document"] in expected_docs][: max(1, len(points))]
        if not base_pool:
            base_pool = all_sections[:1]
        distractors = [s for s in all_sections if s["document"] not in expected_docs][:3]

        for cond in conditions:
            cond_upper = cond.strip().upper()
            if cond_upper == "A":
                exps = tuple(
                    SuiteRPointExpectation(index=i, text=pt, expected=SUPPORTED)
                    for i, pt in enumerate(points)
                )
                cases.append(
                    SuiteRCase(
                        case_id=qid,
                        query=query,
                        condition="A",
                        pool=tuple(base_pool),
                        expectations=exps,
                    )
                )
            elif cond_upper == "B" and len(points) >= 2 and len(base_pool) >= 2:
                exps = tuple(
                    SuiteRPointExpectation(
                        index=i,
                        text=pt,
                        expected=NONE if i == len(points) - 1 else SUPPORTED,
                    )
                    for i, pt in enumerate(points)
                )
                cases.append(
                    SuiteRCase(
                        case_id=qid,
                        query=query,
                        condition="B",
                        pool=tuple(base_pool[:-1]),
                        expectations=exps,
                    )
                )
            elif cond_upper == "C":
                exps = tuple(
                    SuiteRPointExpectation(index=i, text=pt, expected=SUPPORTED)
                    for i, pt in enumerate(points)
                )
                cases.append(
                    SuiteRCase(
                        case_id=qid,
                        query=query,
                        condition="C",
                        pool=tuple(base_pool + distractors),
                        expectations=exps,
                    )
                )
    return cases


def load_suite_r_cases(
    questions_path: Path,
    corpus_dir: Path,
    *,
    conditions: Sequence[str] = ("A", "B", "C"),
) -> tuple[list[SuiteRCase], dict[str, str]]:
    """从题集与语料目录构造 Suite R 受控评测用例（A 满池 / B 缺一块 / C 加干扰）。"""
    corpus = load_corpus(corpus_dir)
    payload = json.loads(questions_path.read_text(encoding="utf-8"))
    cases = build_suite_r_cases_from_payload(payload, corpus, conditions=conditions)
    return cases, corpus


async def _default_dry_judge(case: SuiteRCase) -> SuiteRVerdict:
    """离线 dry-run 判定器：按期望状态生成确定性判定与语料切片引用。"""
    statuses = tuple(exp.expected for exp in case.expectations)
    citations = tuple(
        {
            "question": case.case_id,
            "document": row.get("document", ""),
            "section": row.get("section", ""),
            "snippet": str(row.get("content", ""))[:60],
        }
        for row in case.pool[:1]
        if row.get("content")
    )
    return SuiteRVerdict(
        case_id=case.case_id,
        condition=case.condition,
        statuses=statuses,
        citations=citations,
        model_calls=0,
    )


async def _default_live_judge(case: SuiteRCase) -> SuiteRVerdict:
    """生产路径覆盖判定器：调用 app.services.research._Run._judge。"""
    import time

    from app.core.config import settings
    from app.services import research

    async def _noop_search(_query: str) -> list[dict[str, Any]]:
        return []

    run_obj = research._Run(
        query=case.query,
        tenant_id=settings.DEV_TENANT_ID,
        search=_noop_search,
        llm_factory=None,
        sub_search_degraded=(),
        clock=time.monotonic,
    )
    run_obj.points = [
        research.PlanPoint(point_id=f"A{idx}", text=exp.text)
        for idx, exp in enumerate(case.expectations, start=1)
    ]
    run_obj.materials = [dict(row) for row in case.pool]
    verdicts, _ = await run_obj._judge()
    statuses = tuple(str(v.status or UNKNOWN) for v in verdicts)
    citations = tuple(
        {
            "question": case.case_id,
            "document": row.get("document", ""),
            "section": row.get("section", ""),
            "snippet": str(row.get("content", ""))[:60],
        }
        for row in case.pool[:1]
        if row.get("content")
    )
    return SuiteRVerdict(
        case_id=case.case_id,
        condition=case.condition,
        statuses=statuses,
        citations=citations,
        model_calls=max(1, run_obj.model_calls),
    )


async def run_suite_r(
    cases: Sequence[SuiteRCase],
    corpus: Mapping[str, str],
    *,
    dataset_id: str = "suite_r",
    conditions: Sequence[str] = ("A", "B", "C"),
    output_dir: Path | None = None,
    judge_fn: JudgeCallable | None = None,
    dry_run: bool = False,
) -> SuiteRRunResult:
    """执行 Suite R 受控评测并按统一格式归档 environment.json / results.json / report.md。"""
    active_judge = judge_fn or (_default_dry_judge if dry_run else _default_live_judge)
    verdicts: list[SuiteRVerdict] = []
    latencies: list[float] = []
    llm_calls = 0

    for case in cases:
        t0 = time.perf_counter()
        verdict = await active_judge(case)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        latencies.append(verdict.latency_ms if verdict.latency_ms > 0 else elapsed_ms)
        llm_calls += verdict.model_calls
        verdicts.append(verdict)

    summary = score_suite_r_verdicts(cases, verdicts, corpus=corpus)
    sorted_lat = sorted(latencies)
    p50 = round(sorted_lat[len(sorted_lat) // 2], 2) if sorted_lat else None
    operational: dict[str, Any] = {
        "p50_ms": p50,
        "avg_ms": round(sum(latencies) / len(latencies), 2) if latencies else None,
        "model_calls": {"embedding": 0, "rerank": 0, "llm": llm_calls},
        "estimated_cost_usd": round(estimate_cost_from_calls(0, 0, llm_calls), 6),
    }

    corpus_hash = compute_corpus_hash(corpus)
    cond_tuple = tuple(conditions)
    environment: dict[str, Any] = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "suite": "suite_r",
        "dataset_id": dataset_id,
        "corpus_hash": corpus_hash,
        "conditions": list(cond_tuple),
        "dry_run": dry_run,
        "comparability": {
            "suite": "suite_r",
            "dataset_id": dataset_id,
            "corpus_hash": corpus_hash,
            "conditions": list(cond_tuple),
        },
    }
    report_md = render_suite_r_report(
        dataset_id=dataset_id,
        summary=summary,
        operational=operational,
        environment=environment,
    )

    if output_dir is not None:
        results_payload = {
            "suite": "suite_r",
            "dataset_id": dataset_id,
            "summary": summary.to_dict(),
            "operational": operational,
            "cases": [
                {
                    "case_id": v.case_id,
                    "condition": v.condition,
                    "statuses": list(v.statuses) if v.statuses is not None else None,
                    "invalid_reason": v.invalid_reason,
                    "citations": list(v.citations),
                    "model_calls": v.model_calls,
                }
                for v in verdicts
            ],
        }
        _archive_run_artifacts(
            output_dir,
            environment=environment,
            results_payload=results_payload,
            report_markdown=report_md,
        )

    return SuiteRRunResult(
        suite="suite_r",
        dataset_id=dataset_id,
        conditions=cond_tuple,
        summary=summary,
        operational=operational,
        environment=environment,
        report_markdown=report_md,
        output_dir=output_dir,
    )
