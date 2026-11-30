"""单阶段评测执行器（Stage 0 / Stage 1）：隔离空间准备、检索契约调用、算分与归档。"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.core.config import settings
from app.eval.dataset import EvalDataset, compute_corpus_hash, derive_heading_spans
from app.eval.isolation import (
    EvalIsolationBackend,
    PreparedEvalScope,
    PostgresElasticsearchIsolationBackend,
    build_eval_scope,
    pinned_eval_index,
    prepare_eval_scope,
)
from app.eval.scoring import (
    CaseScore,
    CharSpan,
    EvalCase,
    RetrievedChunk,
    ScoreSummary,
    score_case,
    score_cases,
)
from app.models.knowledge_base import DEFAULT_CHUNK_SIZE, SPLIT_SIZE, SPLIT_STRUCTURE
from app.services.result_collapse import MAX_UNIT_CHARS_DEFAULT
from app.services.retrieval_options import MODE_VECTOR, RetrievalOptions


@dataclass(frozen=True, slots=True)
class StageSpec:
    """渐进式阶段阶梯的单阶段配置规格（ADR-0037）。"""

    stage: str
    name: str
    split_strategy: str
    chunk_size: int
    chunk_overlap: int
    mode: str = MODE_VECTOR
    fold_to_sections: bool = False
    expand_table_rows: bool = False
    rerank: bool = False
    query_variant: str = "direct"


STAGE_SPECS: dict[str, StageSpec] = {
    "stage0": StageSpec(
        stage="stage0",
        name="Stage 0: 固定切块 + 单向量",
        split_strategy=SPLIT_SIZE,
        chunk_size=800,
        chunk_overlap=100,
        mode=MODE_VECTOR,
        fold_to_sections=False,
        expand_table_rows=False,
        rerank=False,
        query_variant="direct",
    ),
    "stage1": StageSpec(
        stage="stage1",
        name="Stage 1: 结构化切块 + 单向量",
        split_strategy=SPLIT_STRUCTURE,
        chunk_size=DEFAULT_CHUNK_SIZE,
        chunk_overlap=50,
        mode=MODE_VECTOR,
        fold_to_sections=False,
        expand_table_rows=False,
        rerank=False,
        query_variant="direct",
    ),
}


def get_stage_spec(stage: str) -> StageSpec:
    """解析阶段标识（目前支持 ``stage0`` / ``stage1``）。"""
    key = stage.strip().lower()
    if key in ("0", "stage0", "stage-0", "stage_0"):
        key = "stage0"
    elif key in ("1", "stage1", "stage-1", "stage_1"):
        key = "stage1"
    if key not in STAGE_SPECS:
        raise ValueError(f"不支持的评测阶段 {stage!r}，当前仅支持: {', '.join(sorted(STAGE_SPECS))}")
    return STAGE_SPECS[key]


RetrieveCallable = Callable[..., Awaitable[dict[str, Any]]]


@dataclass(frozen=True, slots=True)
class StageRunResult:
    """单阶段跑批完整结果。"""

    stage: str
    stage_name: str
    dataset_id: str
    split_strategy: str
    prepared_scope: PreparedEvalScope
    summary: ScoreSummary
    case_scores: tuple[CaseScore, ...]
    operational: dict[str, Any]
    environment: dict[str, Any]
    output_dir: Path | None = None


_TABLE_SEP_RE = re.compile(r"^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)+\|?\s*$")


def _find_table_spans(text: str, region_start: int = 0, region_end: int | None = None) -> list[tuple[int, int]]:
    """在指定文本区间内找出所有 Markdown 表格块的绝对字符区间 ``[start, end)``。"""
    end_limit = len(text) if region_end is None else region_end
    sub = text[region_start:end_limit]
    lines = sub.splitlines(keepends=True)
    spans: list[tuple[int, int]] = []
    pos = region_start
    block_start: int | None = None
    block_end: int | None = None

    for line in lines:
        stripped = line.strip()
        is_table_line = stripped.startswith("|") and ("|" in stripped[1:] or _TABLE_SEP_RE.match(stripped) is not None)
        if is_table_line:
            if block_start is None:
                block_start = pos
            block_end = pos + len(line.rstrip("\r\n"))
        else:
            if block_start is not None and block_end is not None and block_end > block_start:
                spans.append((block_start, block_end))
            block_start = None
            block_end = None
        pos += len(line)

    if block_start is not None and block_end is not None and block_end > block_start:
        spans.append((block_start, block_end))
    return spans


def _pick_table_span_for_row(
    doc_text: str,
    row_text: str,
    *,
    region_start: int,
    region_end: int,
) -> tuple[int, int] | None:
    """为 ``table_row`` 匹配所属整表的字符区间；若同节有多个表则按列名/单元格文本择优。"""
    tables = _find_table_spans(doc_text, region_start, region_end)
    if not tables:
        return None
    if len(tables) == 1:
        return tables[0]
    tokens = [part.split("=", 1)[-1].strip() for part in row_text.split("|") if part.strip()]
    best_span = tables[0]
    best_hits = -1
    for s, e in tables:
        block = doc_text[s:e]
        hits = sum(1 for tok in tokens if tok and tok in block)
        if hits > best_hits:
            best_hits = hits
            best_span = (s, e)
    return best_span


def _locate_text_span(
    doc_text: str,
    chunk_text: str,
    *,
    region: CharSpan | None = None,
) -> tuple[int, int] | None:
    """在文档原文中定位切片字符区间；优先在所属章节区间内查找以消歧重复段落。"""
    needle = chunk_text.strip()
    if not needle:
        return None

    if region is not None:
        idx = doc_text.find(needle, region.start, region.end)
        if idx >= 0:
            return (idx, idx + len(needle))

    idx = doc_text.find(needle)
    if idx >= 0:
        return (idx, idx + len(needle))

    # 折叠或截断场景下尝试首行定位
    first_line = next((ln.strip() for ln in needle.splitlines() if ln.strip()), "")
    if first_line:
        start_from = region.start if region is not None else 0
        end_to = region.end if region is not None else len(doc_text)
        idx = doc_text.find(first_line, start_from, end_to)
        if idx < 0 and region is not None:
            idx = doc_text.find(first_line)
        if idx >= 0:
            approx_end = min(len(doc_text), idx + len(needle))
            if approx_end > idx:
                return (idx, approx_end)
    return None


def convert_retrieved_chunks(
    raw_chunks: Sequence[Mapping[str, Any]],
    *,
    corpus: Mapping[str, str],
    doc_id_to_stem: Mapping[str, str],
    heading_spans_cache: dict[str, dict[str, CharSpan]] | None = None,
) -> tuple[RetrievedChunk, ...]:
    """将检索返回字典列表转换为带原文字符区间的 ``RetrievedChunk`` 元组。

    - 普通切片直接在语料原文中锚定 ``[start, end)``；
    - ``table_row`` 切片继承所属整表（或所属章节）的 ``parent_span``。
    """
    cache = heading_spans_cache if heading_spans_cache is not None else {}
    converted: list[RetrievedChunk] = []

    for raw in raw_chunks:
        meta = raw.get("meta") if isinstance(raw.get("meta"), Mapping) else {}
        doc_id = str(raw.get("document_id") or "")
        doc_stem = str(raw.get("document") or "")
        if doc_stem not in corpus:
            if doc_id in doc_id_to_stem:
                doc_stem = doc_id_to_stem[doc_id]
            else:
                title = str(raw.get("title") or "")
                if title in corpus:
                    doc_stem = title

        chunk_id = str(raw.get("chunk_id") or "")
        text = str(raw.get("content") or raw.get("text") or "")
        chunk_type = str(raw.get("chunk_type") or meta.get("chunk_type") or "text")
        heading_path = str(raw.get("heading_path") or meta.get("heading_path") or "")

        explicit_start = raw.get("start")
        explicit_end = raw.get("end")
        explicit_parent = raw.get("parent_span")
        parent_span: tuple[int, int] | None = None
        if isinstance(explicit_parent, (list, tuple)) and len(explicit_parent) == 2:
            parent_span = (int(explicit_parent[0]), int(explicit_parent[1]))

        start_val: int | None = int(explicit_start) if explicit_start is not None else None
        end_val: int | None = int(explicit_end) if explicit_end is not None else None

        if doc_stem in corpus:
            doc_text = corpus[doc_stem]
            if doc_stem not in cache:
                cache[doc_stem] = derive_heading_spans(doc_text)
            region = cache[doc_stem].get(heading_path) if heading_path else None

            if chunk_type == "table_row":
                if parent_span is None:
                    r_start = region.start if region is not None else 0
                    r_end = region.end if region is not None else len(doc_text)
                    parent_span = _pick_table_span_for_row(
                        doc_text, text, region_start=r_start, region_end=r_end
                    )
                    if parent_span is None and region is not None:
                        parent_span = (region.start, region.end)
            elif start_val is None or end_val is None:
                located = _locate_text_span(doc_text, text, region=region)
                if located is not None:
                    start_val, end_val = located

        converted.append(
            RetrievedChunk(
                chunk_id=chunk_id,
                document=doc_stem,
                text=text,
                start=start_val,
                end=end_val,
                chunk_type=chunk_type,
                parent_span=parent_span,
                heading_path=heading_path,
            )
        )
    return tuple(converted)


def _percentile(values: Sequence[float], pct: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    idx = (len(ordered) - 1) * pct
    lo = int(idx)
    hi = min(lo + 1, len(ordered) - 1)
    frac = idx - lo
    return ordered[lo] * (1.0 - frac) + ordered[hi] * frac


def _fmt_metric(value: float | None, *, digits: int = 4) -> str:
    if value is None:
        return "N/A"
    return f"{value:.{digits}f}"


def render_stage_report(
    *,
    spec: StageSpec,
    dataset_id: str,
    summary: ScoreSummary,
    operational: Mapping[str, Any],
    environment: Mapping[str, Any],
) -> str:
    """渲染单阶段评测 Markdown 归档报告。"""
    k = summary.k
    lines = [
        f"# {spec.name} 评测报告",
        "",
        f"- **评测集**：`{dataset_id}`（语料哈希 `{environment.get('corpus_hash', '')}`）",
        f"- **隔离空间**：租户 `{environment.get('tenant_id', '')}` · 知识库 `{environment.get('kb_id', '')}` · 索引 `{environment.get('index_name', '')}`",
        f"- **切块配置**：`{spec.split_strategy}`（`chunk_size={spec.chunk_size}`, `overlap={spec.chunk_overlap}`）",
        f"- **检索配置**：`mode={spec.mode}`, `top_k={k}`, `rerank={spec.rerank}`, `fold_to_sections={spec.fold_to_sections}`, `query_variant={spec.query_variant}`",
        "",
        "## 核心指标",
        "",
        "| 类别 | 指标 | 数值 | 说明 |",
        "| --- | --- | --- | --- |",
        f"| 直观排序指标 | `hit@1` | {_fmt_metric(summary.hit_at_1)} | 首条命中率 |",
        f"| 直观排序指标 | `hit@{k}` | {_fmt_metric(summary.hit_at_k)} | Top-{k} 命中率 |",
        f"| 直观排序指标 | `MRR` | {_fmt_metric(summary.mrr)} | 首个命中倒数均值 |",
        f"| 直观排序指标 | `R@{k}` | {_fmt_metric(summary.recall_at_k)} | 答案单元召回率 |",
        f"| 集合门禁指标 | `CP@{k}` | {_fmt_metric(summary.cp_at_k)} | 分母：`{summary.cp_denominator_note}` |",
        f"| 集合门禁指标 | `CR@{k}` | {_fmt_metric(summary.cr_at_k)} | 分母：`{summary.cr_denominator_note}` |",
        f"| 交付上下文体积 | `avg_delivered_chars` | {_fmt_metric(summary.avg_delivered_chars, digits=1)} | 平均交付字符数 |",
        f"| 交付上下文体积 | `avg_delivered_tokens` | {_fmt_metric(summary.avg_delivered_tokens, digits=1)} | 平均交付 token 数 |",
        "",
        "## 性能与运行成本",
        "",
        f"- 有效计分题数：`{summary.count}` / 总题数：`{summary.total_cases}`",
        f"- 延迟：`P50 = {_fmt_metric(operational.get('p50_ms'), digits=1)} ms`，`P95 = {_fmt_metric(operational.get('p95_ms'), digits=1)} ms`，`avg = {_fmt_metric(operational.get('avg_ms'), digits=1)} ms`",
        f"- 降级率：`{_fmt_metric(operational.get('degraded_rate'))}`（`{operational.get('degraded_count', 0)}` 次）",
        f"- 嵌入调用次数：`{operational.get('model_calls', {}).get('embedding', 0)}`",
        "",
        "## 复现命令",
        "",
        "```bash",
        f"uv run python -m app.eval run-stage --stage {spec.stage} --dataset-id {dataset_id}",
        "```",
        "",
    ]
    return "\n".join(lines)


def _archive_run_artifacts(
    output_dir: Path,
    *,
    environment: Mapping[str, Any],
    results_payload: Mapping[str, Any],
    report_markdown: str,
) -> None:
    output_dir.mkdir(parents=True, exist_ok=True)
    (output_dir / "environment.json").write_text(
        json.dumps(environment, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    (output_dir / "results.json").write_text(
        json.dumps(results_payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    (output_dir / "report.md").write_text(report_markdown, encoding="utf-8")


async def run_stage(
    stage: str,
    dataset: EvalDataset,
    corpus: Mapping[str, str],
    *,
    dataset_id: str = "default",
    tenant_id: str | None = None,
    top_k: int | None = None,
    min_overlap: float = 0.3,
    rebuild: bool = False,
    output_dir: Path | None = None,
    db: Any | None = None,
    isolation_backend: EvalIsolationBackend | None = None,
    retrieve_fn: RetrieveCallable | None = None,
) -> StageRunResult:
    """执行单阶段端到端评测（Stage 0 / Stage 1）：准备隔离空间 → 检索 → 算分 → 归档。"""
    spec = get_stage_spec(stage)
    resolved_top_k = top_k if top_k is not None else dataset.k
    scope = build_eval_scope(
        dataset_id,
        spec.split_strategy,
        tenant_id=tenant_id,
        chunk_size=spec.chunk_size,
    )

    backend = isolation_backend
    if backend is None:
        if db is None:
            raise ValueError("必须提供 db 会话或 isolation_backend 替身")
        backend = PostgresElasticsearchIsolationBackend(db)

    prepared = await prepare_eval_scope(backend, scope, corpus, rebuild=rebuild)

    if retrieve_fn is None:
        if db is None:
            raise ValueError("必须提供 db 会话或 retrieve_fn 替身")
        from app.services import rag_service

        async def _default_retrieve(
            *,
            tenant_id: str,
            kb_ids: list[str],
            query: str,
            options: RetrievalOptions,
            query_variant: str,
            index_name: str,
        ) -> dict[str, Any]:
            with pinned_eval_index(index_name):
                return await rag_service.retrieve(
                    db,
                    tenant_id=tenant_id,
                    kb_ids=kb_ids,
                    query=query,
                    options=options,
                    query_variant=query_variant,  # type: ignore[arg-type]
                    write_trace=False,
                )

        active_retrieve = _default_retrieve
    else:
        active_retrieve = retrieve_fn

    options = RetrievalOptions(
        mode=spec.mode,
        top_k=resolved_top_k,
        fold_to_sections=spec.fold_to_sections,
        expand_table_rows=spec.expand_table_rows,
        max_unit_chars=MAX_UNIT_CHARS_DEFAULT,
        rerank=spec.rerank,
    )

    heading_spans_cache: dict[str, dict[str, CharSpan]] = {}
    cases: list[EvalCase] = []
    case_scores: list[CaseScore] = []
    case_records: list[dict[str, Any]] = []
    latencies_ms: list[float] = []
    degraded_count = 0

    for question in dataset.questions:
        t0 = time.perf_counter()
        resp = await active_retrieve(
            tenant_id=scope.tenant_id,
            kb_ids=[scope.kb_id],
            query=question.query,
            options=options,
            query_variant=spec.query_variant,
            index_name=scope.index_name,
        )
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        latencies_ms.append(elapsed_ms)

        retrieval_meta = (resp.get("metadata") or {}).get("retrieval") or {}
        is_degraded = bool(retrieval_meta.get("degraded"))
        if is_degraded:
            degraded_count += 1

        raw_chunks = resp.get("retrieved_chunks") or []
        returned = convert_retrieved_chunks(
            raw_chunks,
            corpus=corpus,
            doc_id_to_stem=prepared.doc_id_to_stem,
            heading_spans_cache=heading_spans_cache,
        )
        eval_case = EvalCase(
            id=question.id,
            type=question.type,
            relevant=question.relevant,
            trap=question.trap,
            returned=returned,
        )
        cases.append(eval_case)
        c_score = score_case(eval_case, k=resolved_top_k, min_overlap=min_overlap)
        case_scores.append(c_score)
        case_records.append(
            {
                **asdict(c_score),
                "latency_ms": round(elapsed_ms, 2),
                "degraded": is_degraded,
                "returned": [
                    {
                        "chunk_id": ch.chunk_id,
                        "document": ch.document,
                        "chunk_type": ch.chunk_type,
                        "start": ch.start,
                        "end": ch.end,
                        "parent_span": list(ch.parent_span) if ch.parent_span else None,
                        "heading_path": ch.heading_path,
                    }
                    for ch in returned
                ],
            }
        )

    summary = score_cases(cases, k=resolved_top_k, min_overlap=min_overlap)
    total_q = len(dataset.questions)
    operational: dict[str, Any] = {
        "p50_ms": _percentile(latencies_ms, 0.50),
        "p95_ms": _percentile(latencies_ms, 0.95),
        "avg_ms": (sum(latencies_ms) / len(latencies_ms)) if latencies_ms else None,
        "degraded_count": degraded_count,
        "degraded_rate": (degraded_count / total_q) if total_q else 0.0,
        "model_calls": {
            "embedding": total_q,
            "rerank": 0,
            "llm": 0,
        },
    }

    corpus_hash = dataset.corpus_hash or compute_corpus_hash(corpus)
    environment: dict[str, Any] = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "stage": spec.stage,
        "stage_name": spec.name,
        "dataset_id": dataset_id,
        "corpus_hash": corpus_hash,
        "tenant_id": scope.tenant_id,
        "kb_id": scope.kb_id,
        "index_name": scope.index_name,
        "split_strategy": spec.split_strategy,
        "chunk_size": spec.chunk_size,
        "chunk_overlap": spec.chunk_overlap,
        "mode": spec.mode,
        "top_k": resolved_top_k,
        "min_overlap": min_overlap,
        "fold_to_sections": spec.fold_to_sections,
        "expand_table_rows": spec.expand_table_rows,
        "rerank": spec.rerank,
        "query_variant": spec.query_variant,
        "reused_index": prepared.reused,
        "indexed_docs": prepared.indexed_docs,
        "embedding_model": settings.EMBEDDING_MODEL,
        "embedding_provider": settings.EMBEDDING_PROVIDER,
    }

    if output_dir is not None:
        results_payload = {
            "stage": spec.stage,
            "dataset_id": dataset_id,
            "summary": summary.to_dict(),
            "operational": operational,
            "cases": case_records,
        }
        report_md = render_stage_report(
            spec=spec,
            dataset_id=dataset_id,
            summary=summary,
            operational=operational,
            environment=environment,
        )
        _archive_run_artifacts(
            output_dir,
            environment=environment,
            results_payload=results_payload,
            report_markdown=report_md,
        )

    return StageRunResult(
        stage=spec.stage,
        stage_name=spec.name,
        dataset_id=dataset_id,
        split_strategy=spec.split_strategy,
        prepared_scope=prepared,
        summary=summary,
        case_scores=tuple(case_scores),
        operational=operational,
        environment=environment,
        output_dir=output_dir,
    )
