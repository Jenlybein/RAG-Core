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
from app.eval.runner import _archive_run_artifacts, _format_abort_reason
from app.providers.upstream_errors import extract_upstream_error, is_fatal_upstream_error
from app.services.citation_blocks import REJECTED_GAP_NOT_DECLARED, STATUS_INSUFFICIENT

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
    case_records: tuple[dict[str, Any], ...] = ()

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
                if v.answer_rejected_reason in ("gap_not_declared", REJECTED_GAP_NOT_DECLARED):
                    intercepted_cases += 1

    by_condition = {
        cond: _summarize_condition(cond, pairs) for cond, pairs in sorted(grouped.items())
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
    ]
    if operational.get("aborted"):
        lines.extend(
            [
                "",
                "## 熔断中止说明",
                "",
                "- **状态**：已触发不可重试上游账务/鉴权致命错熔断（`aborted=True`），已立刻停止剩余用例请求",
                f"- **中止原因**：`{operational.get('aborted_reason') or '-'}`",
                f"- **故障供应商**：`{operational.get('fault_provider') or '-'}`",
                f"- **故障能力位**：`{operational.get('fault_capability') or '-'}`",
                f"- **上游错误码**：`{operational.get('upstream_code') or '-'}`",
            ]
        )
    lines.extend(
        [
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
    )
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


@dataclass(frozen=True, slots=True)
class _ParsedAnswerPoint:
    """规范化后的 Suite R 答案要点及其可选的 ``relevant`` 下标绑定。"""

    text: str
    relevant_indices: tuple[int, ...] = ()


def _parse_answer_points(raw_points: Sequence[Any]) -> list[_ParsedAnswerPoint]:
    parsed: list[_ParsedAnswerPoint] = []
    for item in raw_points:
        if isinstance(item, Mapping):
            text = str(item.get("text") or "").strip()
            if not text:
                continue
            indices: list[int] = []
            raw_many = item.get("relevant_indices")
            if isinstance(raw_many, Sequence) and not isinstance(raw_many, (str, bytes)):
                for val in raw_many:
                    if isinstance(val, int) and not isinstance(val, bool) and val >= 0:
                        indices.append(val)
            else:
                raw_one = item.get("relevant_index")
                if isinstance(raw_one, int) and not isinstance(raw_one, bool) and raw_one >= 0:
                    indices.append(raw_one)
            parsed.append(_ParsedAnswerPoint(text=text, relevant_indices=tuple(indices)))
        else:
            text = str(item).strip()
            if text:
                parsed.append(_ParsedAnswerPoint(text=text))
    return parsed


def _make_pool_item(*, document: str, section: str, content: str) -> dict[str, Any]:
    return {
        "document": document,
        "title": document,
        "section": section,
        "heading_path": section,
        "content": content,
    }


def _select_distractors(
    all_sections: Sequence[dict[str, Any]],
    expected_docs: set[str],
    *,
    case_idx: int,
    limit: int = 3,
) -> list[dict[str, Any]]:
    """为 Condition C 确定性挑选跨文档干扰切片，优先同域前缀与已废止文档并按用例轮换。"""
    non_expected = [s for s in all_sections if s["document"] not in expected_docs]
    if not non_expected:
        return []

    prefixes = tuple(sorted({f"{doc.split('_', 1)[0]}_" for doc in expected_docs if "_" in doc}))
    by_doc: dict[str, list[dict[str, Any]]] = {}
    for sec in non_expected:
        by_doc.setdefault(str(sec["document"]), []).append(sec)

    sibling_docs = [
        doc
        for doc in sorted(by_doc)
        if (prefixes and doc.startswith(prefixes)) or "deprecated" in doc.lower()
    ]
    sibling_set = set(sibling_docs)
    other_docs = [doc for doc in sorted(by_doc) if doc not in sibling_set]

    ordered_docs: list[str] = []
    if sibling_docs:
        shift = case_idx % len(sibling_docs)
        ordered_docs.extend(sibling_docs[shift:] + sibling_docs[:shift])
    if other_docs:
        shift = case_idx % len(other_docs)
        ordered_docs.extend(other_docs[shift:] + other_docs[:shift])

    selected: list[dict[str, Any]] = []
    for idx, doc in enumerate(ordered_docs):
        if len(selected) >= limit:
            break
        doc_secs = by_doc[doc]
        selected.append(doc_secs[(case_idx + idx) % len(doc_secs)])

    if len(selected) < limit:
        seen_keys = {(s["document"], s["section"]) for s in selected}
        start = case_idx % len(non_expected)
        for sec in non_expected[start:] + non_expected[:start]:
            if len(selected) >= limit:
                break
            key = (sec["document"], sec["section"])
            if key not in seen_keys:
                seen_keys.add(key)
                selected.append(sec)
    return selected


def build_suite_r_cases_from_payload(
    payload: Mapping[str, Any],
    corpus: Mapping[str, str],
    *,
    conditions: Sequence[str] = ("A", "B", "C"),
    fallback_to_query: bool = False,
) -> list[SuiteRCase]:
    """从题集字典与语料映射构造 Suite R 受控评测用例（A 满池 / B 缺一块 / C 加干扰）。"""
    raw_questions = payload.get("questions") or []

    spans_by_doc: dict[str, dict[str, Any]] = {}
    all_sections: list[dict[str, Any]] = []
    for stem, text in sorted(corpus.items()):
        doc_spans = derive_heading_spans(text)
        spans_by_doc[stem] = doc_spans
        for h_path, sp in doc_spans.items():
            all_sections.append(
                _make_pool_item(
                    document=stem,
                    section=h_path,
                    content=text[sp.start : sp.end],
                )
            )

    cases: list[SuiteRCase] = []
    for case_idx, q in enumerate(raw_questions):
        qid = str(q["id"])
        query = str(q["query"])
        parsed_points = _parse_answer_points(q.get("answer_points") or [])
        if not parsed_points:
            if not fallback_to_query:
                continue
            parsed_points = [_ParsedAnswerPoint(text=query)]

        expected_docs: set[str] = set()
        raw_relevant = q.get("relevant") or []
        base_pool: list[dict[str, Any]] = []
        for rel in raw_relevant:
            if not isinstance(rel, Mapping):
                continue
            doc = str(rel.get("document") or "").strip()
            if not doc:
                continue
            expected_docs.add(doc)
            if doc not in corpus:
                continue
            doc_text = corpus[doc]
            section = str(rel.get("heading_path") or rel.get("section") or "").strip()
            start = rel.get("start")
            end = rel.get("end")
            content: str | None = None
            if (
                isinstance(start, int)
                and not isinstance(start, bool)
                and isinstance(end, int)
                and not isinstance(end, bool)
                and 0 <= start < end <= len(doc_text)
            ):
                content = doc_text[start:end]
                if not section:
                    doc_spans = spans_by_doc.get(doc, {})
                    for hp, sp in doc_spans.items():
                        if sp.start <= start < sp.end:
                            section = hp
                            break
                    if not section and doc_spans:
                        section = next(iter(doc_spans))
            elif section:
                matched_span = spans_by_doc.get(doc, {}).get(section)
                if matched_span is not None:
                    content = doc_text[matched_span.start : matched_span.end]
            if content is not None:
                base_pool.append(_make_pool_item(document=doc, section=section, content=content))

        if q.get("expected_documents"):
            expected_docs.update(str(d) for d in q["expected_documents"] if d)

        if not base_pool:
            base_pool = [s for s in all_sections if s["document"] in expected_docs][
                : max(1, len(parsed_points))
            ]
        if not base_pool:
            base_pool = all_sections[:1]

        distractors = _select_distractors(
            all_sections,
            expected_docs,
            case_idx=case_idx,
            limit=3,
        )

        for cond in conditions:
            cond_upper = cond.strip().upper()
            if cond_upper == "A":
                exps = tuple(
                    SuiteRPointExpectation(index=i, text=pt.text, expected=SUPPORTED)
                    for i, pt in enumerate(parsed_points)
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
            elif cond_upper == "B" and len(parsed_points) >= 2 and len(base_pool) >= 2:
                raw_drop = q.get("condition_b_drop_indices")
                drop_indices: set[int] = set()
                if isinstance(raw_drop, Sequence) and not isinstance(raw_drop, (str, bytes)):
                    for val in raw_drop:
                        if (
                            isinstance(val, int)
                            and not isinstance(val, bool)
                            and 0 <= val < len(base_pool)
                        ):
                            drop_indices.add(val)
                if not drop_indices:
                    drop_indices = {len(base_pool) - 1}

                cond_b_pool = tuple(
                    item for idx, item in enumerate(base_pool) if idx not in drop_indices
                )
                has_explicit_binding = any(bool(pt.relevant_indices) for pt in parsed_points)
                exp_list: list[SuiteRPointExpectation] = []
                for i, pt in enumerate(parsed_points):
                    if has_explicit_binding and pt.relevant_indices:
                        exp_status = (
                            NONE
                            if any(idx in drop_indices for idx in pt.relevant_indices)
                            else SUPPORTED
                        )
                    else:
                        exp_status = NONE if i == len(parsed_points) - 1 else SUPPORTED
                    exp_list.append(
                        SuiteRPointExpectation(index=i, text=pt.text, expected=exp_status)
                    )
                cases.append(
                    SuiteRCase(
                        case_id=qid,
                        query=query,
                        condition="B",
                        pool=cond_b_pool,
                        expectations=tuple(exp_list),
                    )
                )
            elif cond_upper == "C":
                exps = tuple(
                    SuiteRPointExpectation(index=i, text=pt.text, expected=SUPPORTED)
                    for i, pt in enumerate(parsed_points)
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


async def _default_live_judge(
    case: SuiteRCase,
    *,
    llm_factory: Callable[[], Awaitable[Any]] | None = None,
) -> SuiteRVerdict:
    """生产路径覆盖判定器：通过公开契约复用受控 Research v2 覆盖判定与引用块合成（零私有耦合）。"""
    from app.core.config import settings
    from app.core.exceptions import AppError
    from app.services import research
    from app.services.research_limits import DEFAULT_RESEARCH_LIMITS

    t0 = time.perf_counter()
    points = [
        research.PlanPoint(point_id=f"A{idx}", text=exp.text)
        for idx, exp in enumerate(case.expectations, start=1)
    ]
    materials = [dict(row) for row in case.pool]
    try:
        judged = await research.judge_controlled_pool(
            query=case.query,
            tenant_id=settings.DEV_TENANT_ID,
            points=points,
            materials=materials,
            llm_factory=llm_factory,
            limits=DEFAULT_RESEARCH_LIMITS,
        )
    except AppError as exc:
        if is_fatal_upstream_error(exc):
            raise
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        return SuiteRVerdict(
            case_id=case.case_id,
            condition=case.condition,
            statuses=None,
            invalid_reason=f"{exc.code}: {exc.msg}",
            model_calls=1,
            latency_ms=elapsed_ms,
        )

    verdicts = judged.verdicts
    gaps = judged.gaps
    total_model_calls = max(1, judged.model_calls)
    answer: str | None = None
    answer_rejected_reason: str | None = None
    insufficient_blocks = 0
    finalized_citations: tuple[dict[str, Any], ...] = ()
    if case.case_type == "gap_gate" or case.condition == "gate":
        try:
            finalized = await research.finalize_controlled_pool(
                query=case.query,
                tenant_id=settings.DEV_TENANT_ID,
                points=points,
                materials=materials,
                coverage=verdicts,
                llm_factory=llm_factory,
                limits=DEFAULT_RESEARCH_LIMITS,
            )
        except AppError as exc:
            if is_fatal_upstream_error(exc):
                raise
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            return SuiteRVerdict(
                case_id=case.case_id,
                condition=case.condition,
                statuses=tuple(str(v.status or UNKNOWN) for v in verdicts),
                gaps=gaps,
                invalid_reason=f"{exc.code}: {exc.msg}",
                model_calls=total_model_calls + 1,
                latency_ms=elapsed_ms,
            )
        total_model_calls += max(0, finalized.model_calls)
        answer = finalized.answer
        answer_rejected_reason = finalized.answer_rejected_reason
        finalized_citations = finalized.citations
        insufficient_blocks = sum(
            1 for c in finalized_citations if c.get("status") == STATUS_INSUFFICIENT
        )

    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    statuses = tuple(str(v.status or UNKNOWN) for v in verdicts)
    cited_indices: list[int] = []
    seen_indices: set[int] = set()
    evidence_sources: list[Sequence[str]] = (
        [c.get("evidence_ids") or () for c in finalized_citations]
        if finalized_citations
        else [getattr(v, "evidence_ids", ()) or () for v in verdicts]
    )
    for ev_list in evidence_sources:
        for ev_id in ev_list:
            raw_num = str(ev_id).strip().lstrip("Ee")
            if raw_num.isdigit():
                idx = int(raw_num)
                if 1 <= idx <= len(case.pool) and idx not in seen_indices:
                    seen_indices.add(idx)
                    cited_indices.append(idx)

    citations = tuple(
        {
            "question": case.case_id,
            "document": case.pool[idx - 1].get("document", ""),
            "section": case.pool[idx - 1].get("section", "")
            or case.pool[idx - 1].get("heading_path", ""),
            "snippet": str(case.pool[idx - 1].get("content", ""))[:80],
        }
        for idx in cited_indices
        if case.pool[idx - 1].get("content")
    )
    return SuiteRVerdict(
        case_id=case.case_id,
        condition=case.condition,
        statuses=statuses,
        citations=citations,
        gaps=gaps,
        answer=answer,
        answer_rejected_reason=answer_rejected_reason,
        insufficient_blocks=insufficient_blocks,
        model_calls=total_model_calls,
        latency_ms=elapsed_ms,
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
    aborted = False
    aborted_reason: str | None = None
    fault_provider: str | None = None
    fault_capability: str | None = None
    fault_upstream_code: str | None = None

    for case in cases:
        t0 = time.perf_counter()
        try:
            verdict = await active_judge(case)
        except Exception as exc:  # noqa: BLE001
            upstream = extract_upstream_error(exc)
            if upstream is not None and is_fatal_upstream_error(upstream):
                elapsed_ms = (time.perf_counter() - t0) * 1000.0
                latencies.append(elapsed_ms)
                llm_calls += 1
                aborted = True
                aborted_reason = _format_abort_reason(upstream)
                fault_provider = upstream.provider
                fault_capability = upstream.capability
                fault_upstream_code = upstream.upstream_code
                break
            raise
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
        "aborted": aborted,
        "aborted_reason": aborted_reason,
        "fault_provider": fault_provider,
        "fault_capability": fault_capability,
        "upstream_code": fault_upstream_code,
        "completed_cases": len(verdicts),
        "total_cases": len(cases),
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

    suite_r_case_records = tuple(
        {
            "id": v.case_id,
            "case_id": v.case_id,
            "type": f"condition_{v.condition}",
            "slice": v.condition,
            "condition": v.condition,
            "statuses": list(v.statuses) if v.statuses is not None else None,
            "invalid_reason": v.invalid_reason,
            "citations": list(v.citations),
            "gaps": list(v.gaps),
            "answer": v.answer,
            "answer_rejected_reason": v.answer_rejected_reason,
            "insufficient_blocks": v.insufficient_blocks,
            "model_calls": v.model_calls,
            "latency_ms": v.latency_ms,
        }
        for v in verdicts
    )

    if output_dir is not None:
        results_payload: dict[str, Any] = {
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
        if aborted:
            results_payload["aborted"] = aborted
            results_payload["aborted_reason"] = aborted_reason
            results_payload["fault_provider"] = fault_provider
            results_payload["fault_capability"] = fault_capability
            results_payload["upstream_code"] = fault_upstream_code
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
        case_records=suite_r_case_records,
    )
