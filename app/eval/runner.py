"""单阶段评测执行器（Stage 0 / Stage 1）：隔离空间准备、检索契约调用、算分与归档。"""

from __future__ import annotations

import asyncio
import copy
import inspect
import json
import re
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import structlog

from app.core.config import settings
from app.eval._helpers import format_metric, normalize_stage_key
from app.providers.upstream_errors import (
    CAPABILITY_EMBEDDING,
    CAPABILITY_LLM,
    CAPABILITY_RERANK,
    UpstreamErrorInfo,
    extract_upstream_error,
    is_fatal_upstream_error,
)
from app.eval.budget import estimate_cost_from_calls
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
    INTENT_GATE_ERROR_CODE,
    CaseScore,
    CharSpan,
    EvalCase,
    RetrievedChunk,
    ScoreSummary,
    order_slices,
    score_case,
    score_cases,
    score_cases_delivered,
)
from app.models.knowledge_base import DEFAULT_CHUNK_SIZE, SPLIT_SIZE, SPLIT_STRUCTURE
from app.services.query_content import ensure_query_has_content, has_no_content
from app.services.result_collapse import MAX_UNIT_CHARS_DEFAULT
from app.services.retrieval_options import (
    DECOMPOSE_MAX_SUB_QUERIES_DEFAULT,
    DECOMPOSE_PER_SUB_TOP_K_DEFAULT,
    MODE_HYBRID,
    MODE_VECTOR,
    RetrievalOptions,
)


logger = structlog.get_logger(__name__)


def _format_abort_reason(info: UpstreamErrorInfo) -> str:
    """生成完全脱敏的评测熔断原因串（不含 Key、问句或切片正文）。"""

    detail = info.upstream_code or (f"HTTP_{info.status_code}" if info.status_code else "fatal")
    return f"upstream_{info.category}:{info.provider}/{info.capability}:{detail}"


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
    decompose: bool = False
    research: bool = False


STAGE_SPECS: dict[str, StageSpec] = {
    "stage0": StageSpec(
        stage="stage0",
        name="Stage 0: 固定切块 + 单向量",
        split_strategy=SPLIT_SIZE,
        chunk_size=DEFAULT_CHUNK_SIZE,
        chunk_overlap=50,
        mode=MODE_VECTOR,
        fold_to_sections=False,
        expand_table_rows=False,
        rerank=False,
        query_variant="direct",
        decompose=False,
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
        decompose=False,
    ),
    "stage2": StageSpec(
        stage="stage2",
        name="Stage 2: 结构化切块 + 混合检索 (RRF)",
        split_strategy=SPLIT_STRUCTURE,
        chunk_size=DEFAULT_CHUNK_SIZE,
        chunk_overlap=50,
        mode=MODE_HYBRID,
        fold_to_sections=False,
        expand_table_rows=False,
        rerank=False,
        query_variant="direct",
        decompose=False,
    ),
    "stage3": StageSpec(
        stage="stage3",
        name="Stage 3: 混合检索 + 重排",
        split_strategy=SPLIT_STRUCTURE,
        chunk_size=DEFAULT_CHUNK_SIZE,
        chunk_overlap=50,
        mode=MODE_HYBRID,
        fold_to_sections=False,
        expand_table_rows=False,
        rerank=True,
        query_variant="direct",
        decompose=False,
    ),
    "stage4": StageSpec(
        stage="stage4",
        name="Stage 4: 混合检索 + 重排 + small2big 父节折叠",
        split_strategy=SPLIT_STRUCTURE,
        chunk_size=DEFAULT_CHUNK_SIZE,
        chunk_overlap=50,
        mode=MODE_HYBRID,
        fold_to_sections=True,
        expand_table_rows=True,
        rerank=True,
        query_variant="direct",
        decompose=False,
    ),
    "stage5": StageSpec(
        stage="stage5",
        name="Stage 5: small2big + 查询改写",
        split_strategy=SPLIT_STRUCTURE,
        chunk_size=DEFAULT_CHUNK_SIZE,
        chunk_overlap=50,
        mode=MODE_HYBRID,
        fold_to_sections=True,
        expand_table_rows=True,
        rerank=True,
        query_variant="rewrite",
        decompose=False,
    ),
    "stage6": StageSpec(
        stage="stage6",
        name="Stage 6: small2big + 子问题分解",
        split_strategy=SPLIT_STRUCTURE,
        chunk_size=DEFAULT_CHUNK_SIZE,
        chunk_overlap=50,
        mode=MODE_HYBRID,
        fold_to_sections=True,
        expand_table_rows=True,
        rerank=True,
        query_variant="direct",
        decompose=True,
        research=False,
    ),
    "stage7": StageSpec(
        stage="stage7",
        name="Stage 7: 受控 Research 多跳补证",
        split_strategy=SPLIT_STRUCTURE,
        chunk_size=DEFAULT_CHUNK_SIZE,
        chunk_overlap=50,
        mode=MODE_HYBRID,
        fold_to_sections=True,
        expand_table_rows=True,
        rerank=True,
        query_variant="direct",
        decompose=False,
        research=True,
    ),
}


def get_stage_spec(stage: str) -> StageSpec:
    """解析阶段标识（支持 ``stage0`` ~ ``stage7`` 及其简写）。"""
    return STAGE_SPECS[normalize_stage_key(stage)]


RetrieveCallable = Callable[..., Awaitable[dict[str, Any]]]
DecomposeCallable = Callable[..., Awaitable[dict[str, Any]]]
ResearchCallable = Callable[..., Awaitable[Any]]


@dataclass(frozen=True, slots=True)
class StageRunResult:
    """单阶段跑批完整结果。"""

    stage: str
    stage_name: str
    dataset_id: str
    split_strategy: str
    prepared_scope: PreparedEvalScope | None
    summary: ScoreSummary
    case_scores: tuple[CaseScore, ...]
    operational: dict[str, Any]
    environment: dict[str, Any]
    output_dir: Path | None = None
    delivered_summary: ScoreSummary | None = None
    delivered_metrics: dict[str, Any] | None = None
    research_metrics: dict[str, Any] | None = None
    case_records: tuple[dict[str, Any], ...] = ()


_TABLE_SEP_RE = re.compile(r"^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)+\|?\s*$")


def _find_table_spans(
    text: str, region_start: int = 0, region_end: int | None = None
) -> list[tuple[int, int]]:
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
        is_table_line = stripped.startswith("|") and (
            "|" in stripped[1:] or _TABLE_SEP_RE.match(stripped) is not None
        )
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
    tokens = [
        part.split("=", 1)[-1].strip() for part in re.split(r"[|，,;；]", row_text) if part.strip()
    ]
    best_span = tables[0]
    best_hits = -1
    for s, e in tables:
        block = doc_text[s:e]
        hits = sum(1 for tok in tokens if tok and tok in block)
        if hits > best_hits:
            best_hits = hits
            best_span = (s, e)
    return best_span


def _extract_leaf_slice(needle: str, heading_path: str) -> str | None:
    """从前置了父 h2 引言的折叠切片中截取叶子节标题起始的正文子串。"""
    leaf = heading_path.split(" > ")[-1].strip() if heading_path else ""
    if not leaf:
        return None
    pattern = re.compile(rf"(?m)^ {{0,3}}#{{1,6}}\s+{re.escape(leaf)}\s*$")
    match = pattern.search(needle)
    if match is None:
        return None
    sliced = needle[match.start() :].strip()
    return sliced if sliced and sliced != needle else None


def _locate_blocks_in_doc(
    doc_text: str,
    blocks: Sequence[str],
    *,
    start_from: int = 0,
    end_to: int | None = None,
) -> tuple[int, int] | None:
    """在原文区间内定位 ``\\n\\n`` 分隔的块序列；若块处于不相邻位置（如前置父引言 + 叶子节），取末尾连续块区间。"""
    limit_end = len(doc_text) if end_to is None else end_to
    matched: list[tuple[int, int]] = []
    cursor = start_from
    for block in blocks:
        idx = doc_text.find(block, cursor, limit_end)
        if idx < 0 and cursor > start_from:
            idx = doc_text.find(block, start_from, limit_end)
        if idx >= 0:
            matched.append((idx, idx + len(block)))
            cursor = idx + len(block)
    if not matched:
        return None

    # 将原文中相邻（间隔 ≤ 4 字符，允许空行与空白）的命中块合并为连续区间；
    # 若存在跨兄弟节的跳跃缺口，末尾连续区间对应真正交付的叶子节正文，而非前置父引言。
    runs: list[tuple[int, int]] = []
    for seg_start, seg_end in matched:
        if runs and 0 <= seg_start - runs[-1][1] <= 4:
            runs[-1] = (runs[-1][0], max(runs[-1][1], seg_end))
        else:
            runs.append((seg_start, seg_end))
    return runs[-1]


def _locate_text_span(
    doc_text: str,
    chunk_text: str,
    *,
    region: CharSpan | None = None,
    heading_path: str = "",
) -> tuple[int, int] | None:
    """在文档原文中定位切片字符区间；优先在所属章节区间内查找以消歧重复段落。

    Stage 4 折叠会在命中 ``h3`` 时前置父 ``h2`` 引言（与第 2 个及以后的 ``h3`` 在原文中不相邻）。
    此时先按叶子标题截取叶子节正文定位，再退回到按 ``\\n\\n`` 块定位叶子连续区间，
    绝不拿父引言首行加整段长度跨过兄弟 ``h3`` 错锚。
    """
    needle = chunk_text.strip()
    if not needle:
        return None

    # 1) 若切片含前置父引言且能识别叶子节标题行，优先精确定位叶子节正文，
    #    避免当父引言紧邻首个叶子节时，全文 find 把 [parent_start, leaf_end) 整体纳入，
    #    稀释叶子节 overlap 导致真实命中被误判为 0。
    leaf_slice = _extract_leaf_slice(needle, heading_path)
    if leaf_slice is not None:
        if region is not None:
            idx = doc_text.find(leaf_slice, region.start, region.end)
            if idx >= 0:
                return (idx, idx + len(leaf_slice))
        idx = doc_text.find(leaf_slice)
        if idx >= 0:
            return (idx, idx + len(leaf_slice))

    if region is not None:
        idx = doc_text.find(needle, region.start, region.end)
        if idx >= 0:
            return (idx, idx + len(needle))

    idx = doc_text.find(needle)
    if idx >= 0:
        return (idx, idx + len(needle))

    target = leaf_slice or needle

    # 2) 按 \n\n 块在章节区间或全文内定位（跳过不相邻的前置父引言块，只锚定叶子节连续块）
    blocks = [blk.strip() for blk in target.split("\n\n") if blk.strip()]
    if len(blocks) >= 2:
        if region is not None:
            span = _locate_blocks_in_doc(
                doc_text, blocks, start_from=region.start, end_to=region.end
            )
            if span is not None:
                return span
        span = _locate_blocks_in_doc(doc_text, blocks)
        if span is not None:
            return span

    # 3) 截断场景兜底：尝试目标首行定位（在 region 内命中时上界收敛到 region.end）
    first_line = next((ln.strip() for ln in target.splitlines() if ln.strip()), "")
    if first_line:
        if region is not None:
            idx = doc_text.find(first_line, region.start, region.end)
            if idx >= 0:
                approx_end = min(region.end, idx + len(target))
                if approx_end > idx:
                    return (idx, approx_end)
        idx = doc_text.find(first_line)
        if idx >= 0:
            approx_end = min(len(doc_text), idx + len(target))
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
        raw_meta = raw.get("meta")
        meta: Mapping[str, Any] = raw_meta if isinstance(raw_meta, Mapping) else {}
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
                located = _locate_text_span(
                    doc_text, text, region=region, heading_path=heading_path
                )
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


def render_delivered_comparison_section(
    *,
    summary: ScoreSummary | Mapping[str, Any],
    delivered_summary: ScoreSummary | Mapping[str, Any] | None = None,
    delivered_metrics: Mapping[str, Any] | None = None,
    k: int | None = None,
    stage_label: str = "Stage 6",
) -> list[str]:
    """渲染 Stage 6 / Stage 7 ``@k=5``（公平预算）vs ``@delivered``（完整去重交付）对照表。"""
    if isinstance(summary, ScoreSummary):
        resolved_k = summary.k if k is None else k
        hit_k: Any = summary.hit_at_k
        full_hit_k: Any = summary.full_hit_at_k
        recall_k: Any = summary.recall_at_k
        avg_chars_k: Any = summary.avg_delivered_chars
        avg_tokens_k: Any = summary.avg_delivered_tokens
    else:
        resolved_k = int(summary.get("k") or 5) if k is None else k
        hit_k = summary.get(f"hit_at_{resolved_k}", summary.get("hit_at_k"))
        full_hit_k = summary.get(f"full_hit_at_{resolved_k}", summary.get("full_hit_at_k"))
        recall_k = summary.get(f"recall_at_{resolved_k}", summary.get("recall_at_k"))
        avg_chars_k = summary.get("avg_delivered_chars")
        avg_tokens_k = summary.get("avg_delivered_tokens")

    dm = delivered_metrics or {}
    ds = delivered_summary if isinstance(delivered_summary, ScoreSummary) else None
    hit_deliv = dm.get("hit_at_delivered", ds.hit_at_k if ds is not None else None)
    full_hit_deliv = dm.get("full_hit_at_delivered", ds.full_hit_at_k if ds is not None else None)
    recall_deliv = dm.get("recall_at_delivered", ds.recall_at_k if ds is not None else None)
    avg_chunks_deliv = dm.get("avg_delivered_chunks")
    avg_chars_deliv = dm.get(
        "avg_delivered_chars", ds.avg_delivered_chars if ds is not None else None
    )
    avg_tokens_deliv = dm.get(
        "avg_delivered_tokens", ds.avg_delivered_tokens if ds is not None else None
    )
    avg_chunks_topk = dm.get("avg_top_k_chunks")

    return [
        f"## {stage_label} `@k={resolved_k}` vs `@delivered` 对照表",
        "",
        f"| 指标 | `@k={resolved_k}`（主阶梯公平预算） | `@delivered`（完整去重交付） | 完整交付指标名 |",
        "| --- | --- | --- | --- |",
        f"| 命中率 (`hit`) | {format_metric(hit_k)} | {format_metric(hit_deliv)} | `hit@delivered` |",
        f"| 全要点覆盖率 (`full_hit`) | {format_metric(full_hit_k)} | {format_metric(full_hit_deliv)} | `full_hit@delivered` |",
        f"| 答案单元召回率 (`R`) | {format_metric(recall_k)} | {format_metric(recall_deliv)} | `R@delivered` |",
        f"| 平均交付切片数 | {format_metric(avg_chunks_topk, digits=2) if avg_chunks_topk is not None else f'≤ {resolved_k}'} | {format_metric(avg_chunks_deliv, digits=2)} | `avg_delivered_chunks` |",
        f"| 平均交付字符数 | {format_metric(avg_chars_k, digits=1)} | {format_metric(avg_chars_deliv, digits=1)} | `avg_delivered_chars` |",
        f"| 平均交付 Token 数 | {format_metric(avg_tokens_k, digits=1)} | {format_metric(avg_tokens_deliv, digits=1)} | `avg_delivered_tokens` |",
    ]


def render_research_metrics_section(
    research_metrics: Mapping[str, Any] | None,
    *,
    heading: str = "## Stage 7 受控 Research 质量与诚实度指标",
) -> list[str]:
    """渲染 Stage 7 专属受控 Research 指标（引用回溯率、答案通过率、缺口诚实度、停止原因与成本均值）。"""
    if not isinstance(research_metrics, Mapping) or not research_metrics:
        return []
    stop_counts = research_metrics.get("stop_reason_counts")
    if isinstance(stop_counts, Mapping) and stop_counts:
        stop_text = ", ".join(
            f"`{reason}`: {count}" for reason, count in sorted(stop_counts.items())
        )
    else:
        stop_text = "-"

    return [
        heading,
        "",
        "| 指标 | 数值 | 说明 |",
        "| --- | --- | --- |",
        f"| 引用回溯率 (`citation_traceability_rate`) | `{format_metric(research_metrics.get('citation_traceability_rate'))}` | 可溯源 `{research_metrics.get('traceable_citations', 0)}` / 总引用 `{research_metrics.get('total_citations', 0)}` |",
        f"| 答案通过率 (`answer_accepted_rate`) | `{format_metric(research_metrics.get('answer_accepted_rate'))}` | 通过硬校验与缺口闸 `{research_metrics.get('answer_accepted_count', 0)}` / 可答题 `{research_metrics.get('answerable_count', 0)}` |",
        f"| 缺口/负向诚实度 (`absent_gap_honesty_rate`) | `{format_metric(research_metrics.get('absent_gap_honesty_rate'))}` | 诚实声明/拒答 `{research_metrics.get('absent_gap_honest_count', 0)}` / 负向题 `{research_metrics.get('absent_gap_total', 0)}` |",
        f"| 平均子检索次数 (`avg_searches`) | `{format_metric(research_metrics.get('avg_searches'), digits=2)}` | 单题平均内核检索次数 |",
        f"| 平均补证轮数 (`avg_followup_rounds`) | `{format_metric(research_metrics.get('avg_followup_rounds'), digits=2)}` | 单题平均多跳补证轮数 |",
        f"| 平均模型调用 (`avg_model_calls`) | `{format_metric(research_metrics.get('avg_model_calls'), digits=2)}` | 单题平均 LLM 调用次数 |",
        f"| 停止原因分布 (`stop_reason_counts`) | {stop_text} | 按 `StopReason` 枚举统计 |",
    ]


def stage_result_to_detail_dict(result: StageRunResult) -> dict[str, Any]:
    """将单阶段评测结果序列化为阶梯汇总 / EvalRun 持久化的统一条目结构。"""
    entry: dict[str, Any] = {
        "stage": result.stage,
        "stage_name": result.stage_name,
        "split_strategy": result.split_strategy,
        "summary": result.summary.to_dict(),
        "operational": result.operational,
    }
    if result.delivered_summary is not None:
        entry["delivered_summary"] = result.delivered_summary.to_dict()
    if result.delivered_metrics is not None:
        entry["delivered_metrics"] = result.delivered_metrics
    if result.research_metrics is not None:
        entry["research_metrics"] = result.research_metrics
    return entry


def render_slice_matrix_section(
    stage_slices: Sequence[tuple[str, Mapping[str, Mapping[str, Any]]]],
    *,
    k: int,
    heading: str = "## 能力分层矩阵（Stage × Slice）",
) -> list[str]:
    """生成单阶段与阶梯报告共用的能力分层矩阵（Stage × Slice）Markdown 表格。"""
    present_slices: set[str] = set()
    for _stage_id, by_slice in stage_slices:
        present_slices.update(by_slice.keys())
    if not present_slices:
        return []

    ordered_slices = order_slices(present_slices)
    lines = [
        heading,
        "",
        f"| Stage | 分层 | 题数 | `hit@1` | `hit@{k}` | `full_hit@{k}` | `MRR` | `R@{k}` | `NDCG@{k}` |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for stage_id, by_slice in stage_slices:
        for slice_name in ordered_slices:
            stats = by_slice.get(slice_name)
            if not stats:
                continue
            lines.append(
                f"| `{stage_id}` | `{slice_name}` | {stats.get('count', 0)} | "
                f"{format_metric(stats.get('hit_at_1'), missing='-')} | "
                f"{format_metric(stats.get('hit_at_k'), missing='-')} | "
                f"{format_metric(stats.get('full_hit_at_k'), missing='-')} | "
                f"{format_metric(stats.get('mrr'), missing='-')} | "
                f"{format_metric(stats.get('recall_at_k'), missing='-')} | "
                f"{format_metric(stats.get('ndcg_at_k'), missing='-')} |"
            )
    return lines


def render_trap_report_section(
    stage_traps: Sequence[tuple[str, Mapping[str, Any]]],
    *,
    heading: str = "## 对抗陷阱指标（Trap Report）",
) -> list[str]:
    """生成单阶段、阶梯与控制台报告共用的对抗陷阱（``trap_report``）Markdown 表格。"""
    active = [
        (stage_id, rep)
        for stage_id, rep in stage_traps
        if isinstance(rep, Mapping) and int(rep.get("total") or 0) > 0
    ]
    if not active:
        return []

    lines = [
        heading,
        "",
        "| Stage | 含陷阱题数 | `trap_at_1_count` | `trap_at_1_rate` | `trap_in_top_k_count` | `trap_cases` |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for stage_id, rep in active:
        raw_cases = rep.get("trap_cases") or ()
        case_labels: list[str] = []
        for item in raw_cases:
            if isinstance(item, Mapping):
                cid = str(item.get("id") or "")
                if cid:
                    case_labels.append(f"`{cid}`(@1)" if item.get("trap_at_1") else f"`{cid}`")
            elif isinstance(item, str) and item.strip():
                case_labels.append(f"`{item.strip()}`")
        if len(case_labels) > 10:
            cases_cell = ", ".join(case_labels[:10]) + f" … (+{len(case_labels) - 10})"
        elif case_labels:
            cases_cell = ", ".join(case_labels)
        else:
            cases_cell = "-"
        lines.append(
            f"| `{stage_id}` | {int(rep.get('total') or 0)} | "
            f"{int(rep.get('trap_at_1_count') or 0)} | "
            f"{format_metric(rep.get('trap_at_1_rate'), missing='-')} | "
            f"{int(rep.get('trap_in_top_k_count') or 0)} | {cases_cell} |"
        )
    return lines


def render_intent_gate_section(
    stage_gates: Sequence[tuple[str, Mapping[str, Any]]],
    *,
    heading: str = "## 无意图拦截指标（Intent Gate Report）",
) -> list[str]:
    """生成单阶段、阶梯与控制台报告共用的意图门禁（``intent_gate_report``）Markdown 表格。"""
    active = [
        (stage_id, rep)
        for stage_id, rep in stage_gates
        if isinstance(rep, Mapping)
        and (
            int(rep.get("no_content_total") or 0) > 0
            or int(rep.get("valid_false_refusal") or 0) > 0
        )
    ]
    if not active:
        return []

    lines = [
        heading,
        "",
        "| Stage | `no_content_total` | `no_content_blocked` | `no_content_block_rate` | `valid_total` | `valid_false_refusal` | `valid_false_refusal_rate` |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for stage_id, rep in active:
        lines.append(
            f"| `{stage_id}` | {int(rep.get('no_content_total') or 0)} | "
            f"{int(rep.get('no_content_blocked') or 0)} | "
            f"{format_metric(rep.get('no_content_block_rate'), missing='-')} | "
            f"{int(rep.get('valid_total') or 0)} | "
            f"{int(rep.get('valid_false_refusal') or 0)} | "
            f"{format_metric(rep.get('valid_false_refusal_rate'), missing='-')} |"
        )
    return lines


def render_by_type_section(
    by_type: Mapping[str, Mapping[str, Any]],
    *,
    k: int,
    heading: str = "## 分题型明细",
) -> list[str]:
    """生成单阶段与阶梯报告共用的分题型明细 Markdown 表格。"""
    lines = [
        heading,
        "",
        f"| 题型 | 题数 | `hit@1` | `hit@{k}` | `full_hit@{k}` | `MRR` | `R@{k}` | `NDCG@{k}` |",
        "| --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for q_type, stats in by_type.items():
        lines.append(
            f"| `{q_type}` | {stats.get('count', 0)} | "
            f"{format_metric(stats.get('hit_at_1'))} | {format_metric(stats.get('hit_at_k'))} | "
            f"{format_metric(stats.get('full_hit_at_k'))} | {format_metric(stats.get('mrr'))} | "
            f"{format_metric(stats.get('recall_at_k'))} | {format_metric(stats.get('ndcg_at_k'))} |"
        )
    return lines


def render_stage_report(
    *,
    spec: StageSpec,
    dataset_id: str,
    summary: ScoreSummary,
    operational: Mapping[str, Any],
    environment: Mapping[str, Any],
    delivered_summary: ScoreSummary | None = None,
    delivered_metrics: Mapping[str, Any] | None = None,
) -> str:
    """渲染单阶段评测 Markdown 归档报告。"""
    k = summary.k
    lines = [
        f"# {spec.name} 评测报告",
        "",
        f"- **评测集**：`{dataset_id}`（语料哈希 `{environment.get('corpus_hash', '')}`）",
        f"- **隔离空间**：租户 `{environment.get('tenant_id', '')}` · 知识库 `{environment.get('kb_id', '')}` · 索引 `{environment.get('index_name', '')}`",
        f"- **切块配置**：`{spec.split_strategy}`（`chunk_size={spec.chunk_size}`, `overlap={spec.chunk_overlap}`）",
        f"- **检索配置**：`mode={spec.mode}`, `top_k={k}`, `rerank={spec.rerank}`, `fold_to_sections={spec.fold_to_sections}`, `query_variant={spec.query_variant}`, `decompose={spec.decompose}`, `research={spec.research}`",
    ]
    if operational.get("aborted"):
        lines.extend(
            [
                "",
                "## 熔断中止说明",
                "",
                "- **状态**：已触发不可重试上游账务/鉴权致命错熔断（`aborted=True`），已立刻停止剩余题目请求并避免将故障空跑计为 `0.0000`",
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
            "| 类别 | 指标 | 数值 | 说明 |",
            "| --- | --- | --- | --- |",
            f"| 直观排序指标 | `hit@1` | {format_metric(summary.hit_at_1)} | 首条命中率 |",
            f"| 直观排序指标 | `hit@{k}` | {format_metric(summary.hit_at_k)} | Top-{k} 命中率 |",
            f"| 直观排序指标 | `full_hit@{k}` | {format_metric(summary.full_hit_at_k)} | 全要点完整覆盖率 |",
            f"| 直观排序指标 | `MRR` | {format_metric(summary.mrr)} | 首个命中倒数均值 |",
            f"| 直观排序指标 | `R@{k}` | {format_metric(summary.recall_at_k)} | 答案单元召回率 |",
            f"| 直观排序指标 | `NDCG@{k}` | {format_metric(summary.ndcg_at_k)} | 去重二元归一化折损累计增益 |",
            f"| 集合门禁指标 | `CP@{k}` | {format_metric(summary.cp_at_k)} | 分母：`{summary.cp_denominator_note}` |",
            f"| 集合门禁指标 | `CR@{k}` | {format_metric(summary.cr_at_k)} | 分母：`{summary.cr_denominator_note}` |",
            f"| 交付上下文体积 | `avg_delivered_chars` | {format_metric(summary.avg_delivered_chars, digits=1)} | 平均交付字符数 |",
            f"| 交付上下文体积 | `avg_delivered_tokens` | {format_metric(summary.avg_delivered_tokens, digits=1)} | 平均交付 token 数 |",
            f"| 交付上下文体积 | `full_hit_per_1k_tokens` | {format_metric(summary.full_hit_per_1k_tokens)} | 每千交付 token 全要点覆盖效率 |",
        ]
    )

    if delivered_summary is not None:
        lines.append("")
        lines.extend(
            render_delivered_comparison_section(
                summary=summary,
                delivered_summary=delivered_summary,
                delivered_metrics=delivered_metrics,
                stage_label="Stage 7" if spec.research else "Stage 6",
            )
        )

    research_lines = render_research_metrics_section(operational.get("research_metrics"))
    if research_lines:
        lines.append("")
        lines.extend(research_lines)

    if summary.by_slice:
        lines.append("")
        lines.extend(render_slice_matrix_section([(spec.stage, summary.by_slice)], k=k))

    trap_lines = render_trap_report_section([(spec.stage, summary.trap_report)])
    if trap_lines:
        lines.append("")
        lines.extend(trap_lines)

    gate_report = summary.intent_gate_report or operational.get("intent_gate_report") or {}
    gate_lines = render_intent_gate_section([(spec.stage, gate_report)])
    if gate_lines:
        lines.append("")
        lines.extend(gate_lines)

    if summary.by_type:
        lines.append("")
        lines.extend(render_by_type_section(summary.by_type, k=k))

    lines.extend(
        [
            "",
            "## 性能与运行成本",
            "",
            f"- 有效计分题数：`{summary.count}` / 总题数：`{summary.total_cases}`",
            f"- 延迟：`P50 = {format_metric(operational.get('p50_ms'), digits=1)} ms`，`P95 = {format_metric(operational.get('p95_ms'), digits=1)} ms`，`avg = {format_metric(operational.get('avg_ms'), digits=1)} ms`",
            f"- 降级率：`{format_metric(operational.get('degraded_rate'))}`（`{operational.get('degraded_count', 0)}` 次）",
            f"- 模型调用：`embedding={operational.get('model_calls', {}).get('embedding', 0)}`，`rerank={operational.get('model_calls', {}).get('rerank', 0)}`，`llm={operational.get('model_calls', {}).get('llm', 0)}`",
            f"- 预估费用：`${format_metric(operational.get('estimated_cost_usd'), digits=6)}`",
            "",
            "## 复现命令",
            "",
            "```bash",
            f"uv run python -m app.eval run-stage --stage {spec.stage} --dataset-id {dataset_id}",
            "```",
            "",
        ]
    )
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


async def _enrich_non_folded_chunk_meta(
    db: Any,
    *,
    tenant_id: str,
    kb_ids: list[str],
    chunks: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """为未开启父节折叠（Stage 0~3）的检索结果补齐 ``chunk_type`` 与 ``heading_path``。

    ``collapse.py`` 在 ``fold_to_sections=False`` 时为了保持生产响应契约不变，不会向
    切片字典写入 ``chunk_type`` 与 ``heading_path``。评测侧算分需要这两项元数据把
    ``table_row`` 锚定回所属整表区间、并按章节范围消歧重复段落，因此仅在评测
    ``_default_retrieve`` 内做一次按 ``chunk_id`` 的批量回查，零侵入生产响应体。
    """
    if not chunks or db is None or not hasattr(db, "execute"):
        return [dict(item) for item in chunks]

    missing_ids: list[str] = []
    seen_ids: set[str] = set()
    for raw in chunks:
        raw_meta = raw.get("meta")
        meta = raw_meta if isinstance(raw_meta, Mapping) else {}
        has_type = bool(raw.get("chunk_type") or meta.get("chunk_type"))
        has_heading = bool(raw.get("heading_path") or meta.get("heading_path"))
        cid = str(raw.get("chunk_id") or "")
        if cid and (not has_type or not has_heading) and cid not in seen_ids:
            seen_ids.add(cid)
            missing_ids.append(cid)

    if not missing_ids:
        return [dict(item) for item in chunks]

    from app.repositories import chunk_repository

    fetched = await chunk_repository.fetch_meta_by_chunk_ids(
        db,
        tenant_id=tenant_id,
        kb_ids=kb_ids,
        chunk_ids=missing_ids,
    )
    if not fetched:
        return [dict(item) for item in chunks]

    by_chunk_id: dict[str, dict[str, Any]] = {}
    for (_kb_id, cid), meta_dict in fetched.items():
        by_chunk_id.setdefault(cid, meta_dict)

    default_kb_id = kb_ids[0] if len(kb_ids) == 1 else ""
    enriched: list[dict[str, Any]] = []
    for raw in chunks:
        item = dict(raw)
        raw_meta = item.get("meta")
        meta = raw_meta if isinstance(raw_meta, Mapping) else {}
        cid = str(item.get("chunk_id") or "")
        kid = str(item.get("kb_id") or default_kb_id)
        db_meta = fetched.get((kid, cid)) or by_chunk_id.get(cid)
        if db_meta:
            if not item.get("chunk_type") and not meta.get("chunk_type"):
                chunk_type = db_meta.get("chunk_type")
                if isinstance(chunk_type, str) and chunk_type:
                    item["chunk_type"] = chunk_type
            if not item.get("heading_path") and not meta.get("heading_path"):
                heading_path = db_meta.get("heading_path")
                if isinstance(heading_path, str) and heading_path:
                    item["heading_path"] = heading_path
        enriched.append(item)
    return enriched


def _normalize_research_response(raw: Any) -> dict[str, Any]:
    """将受控 Research 响应（``ResearchData`` 或字典）规范化为评测执行器内部字典结构。"""
    if hasattr(raw, "model_dump"):
        payload: dict[str, Any] = dict(raw.model_dump(mode="json"))
    elif isinstance(raw, Mapping):
        payload = dict(raw)
    else:
        payload = {}

    raw_meta = payload.get("metadata")
    meta = dict(raw_meta) if isinstance(raw_meta, Mapping) else {}
    stop_reason = meta.get("stop_reason")
    if stop_reason is not None:
        meta["stop_reason"] = str(getattr(stop_reason, "value", stop_reason))

    raw_materials = payload.get("materials")
    if not isinstance(raw_materials, Sequence) or isinstance(raw_materials, (str, bytes)):
        raw_materials = payload.get("retrieved_chunks") or []
    materials = [
        item.model_dump(mode="json") if hasattr(item, "model_dump") else dict(item)
        for item in raw_materials
        if hasattr(item, "model_dump") or isinstance(item, Mapping)
    ]

    raw_citations = payload.get("citations") or []
    citations = [
        item.model_dump(mode="json") if hasattr(item, "model_dump") else dict(item)
        for item in raw_citations
        if hasattr(item, "model_dump") or isinstance(item, Mapping)
    ]

    raw_rounds = payload.get("rounds")
    rounds = dict(raw_rounds) if isinstance(raw_rounds, Mapping) else {}
    raw_coverage = payload.get("coverage")
    coverage = dict(raw_coverage) if isinstance(raw_coverage, Mapping) else {}

    degraded_reasons = meta.get("sub_search_degraded_reasons") or []
    is_degraded = bool(degraded_reasons)
    retrieval_payload: dict[str, Any] = {"degraded": is_degraded}
    raw_fatal = meta.get("fatal_upstream_error")
    if raw_fatal is None:
        raw_nested_retrieval = meta.get("retrieval")
        if isinstance(raw_nested_retrieval, Mapping):
            raw_fatal = raw_nested_retrieval.get("fatal_upstream_error")
    if isinstance(raw_fatal, Mapping):
        retrieval_payload["fatal_upstream_error"] = dict(raw_fatal)

    raw_plan = payload.get("plan")
    plan = dict(raw_plan) if isinstance(raw_plan, Mapping) else {}
    raw_outcome_trace = payload.get("_outcome_trace")
    outcome_trace = dict(raw_outcome_trace) if isinstance(raw_outcome_trace, Mapping) else None

    return {
        "retrieved_chunks": materials,
        "materials": materials,
        "answer": payload.get("answer"),
        "citations": citations,
        "plan": plan,
        "rounds": rounds,
        "coverage": coverage,
        "research_metadata": meta,
        "metadata": {"retrieval": retrieval_payload},
        "_outcome_trace": outcome_trace,
    }


def _extract_research_citation_records(
    *,
    question_id: str,
    citations: Sequence[Mapping[str, Any]],
    materials: Sequence[Mapping[str, Any]],
    corpus: Mapping[str, str],
    doc_id_to_stem: Mapping[str, str],
) -> list[dict[str, Any]]:
    """从 Stage 7 引用块与交付材料池抽取供 ``evaluate_citation_traceability`` 核验的引用记录。"""
    records: list[dict[str, Any]] = []
    for block in citations:
        raw_eids = block.get("evidence_ids") or ()
        if isinstance(raw_eids, (str, bytes)):
            eids: Sequence[Any] = (raw_eids,)
        elif isinstance(raw_eids, Sequence):
            eids = raw_eids
        else:
            eids = ()

        for eid in eids:
            raw_num = str(eid).strip().lstrip("Ee")
            if raw_num.isdigit():
                idx = int(raw_num)
                if 1 <= idx <= len(materials):
                    mat = materials[idx - 1]
                    raw_meta = mat.get("meta")
                    meta: Mapping[str, Any] = raw_meta if isinstance(raw_meta, Mapping) else {}
                    doc_stem = str(mat.get("document") or "")
                    if doc_stem not in corpus:
                        doc_id = str(mat.get("document_id") or "")
                        if doc_id in doc_id_to_stem:
                            doc_stem = doc_id_to_stem[doc_id]
                        else:
                            title = str(mat.get("title") or "")
                            if title in corpus:
                                doc_stem = title
                    section = str(
                        mat.get("section")
                        or mat.get("heading_path")
                        or meta.get("heading_path")
                        or ""
                    )
                    content = str(mat.get("content") or mat.get("text") or "")
                    leaf = _extract_leaf_slice(content, section) if section else None
                    snippet = (leaf or content).strip()[:80]
                    records.append(
                        {
                            "question": question_id,
                            "document": doc_stem,
                            "section": section,
                            "snippet": snippet,
                        }
                    )
                    continue
            records.append(
                {
                    "question": question_id,
                    "document": "",
                    "section": "",
                    "snippet": str(eid),
                }
            )
    return records


def _rate_or_none(numerator: int, denominator: int) -> float | None:
    if denominator <= 0:
        return None
    return round(numerator / denominator, 4)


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
    decompose_fn: DecomposeCallable | None = None,
    research_fn: ResearchCallable | None = None,
    on_progress: Callable[[int, int], Awaitable[None] | None] | None = None,
    concurrency: int = 1,
    session_factory: Callable[[], Any] | None = None,
) -> StageRunResult:
    """执行单阶段端到端评测（Stage 0 ~ Stage 7）：准备隔离空间 → 检索 → 算分 → 归档。"""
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

    def _build_research_outcome_trace(outcome: Any) -> dict[str, Any]:
        resolved_hops: list[dict[str, Any]] = []
        for hop in getattr(outcome, "hop_trace", ()) or ():
            if not isinstance(hop, Mapping):
                continue
            hop_copy = dict(hop)
            if isinstance(hop_copy.get("queries"), list):
                new_queries: list[dict[str, Any]] = []
                for q_entry in hop_copy["queries"]:
                    if not isinstance(q_entry, Mapping):
                        continue
                    q_copy = dict(q_entry)
                    raw_q_chunks = q_copy.get("chunks")
                    if isinstance(raw_q_chunks, list):
                        norm_chunks: list[dict[str, Any]] = []
                        for c_item in raw_q_chunks:
                            if not isinstance(c_item, Mapping):
                                continue
                            c_dict = dict(c_item)
                            doc_id = str(c_dict.get("document_id") or "")
                            if doc_id and doc_id in prepared.doc_id_to_stem:
                                c_dict["document"] = prepared.doc_id_to_stem[doc_id]
                            norm_chunks.append(c_dict)
                        q_copy["chunks"] = norm_chunks
                    new_queries.append(q_copy)
                hop_copy["queries"] = new_queries
            resolved_hops.append(hop_copy)

        return {
            "route": getattr(outcome, "route", None),
            "plan_reason": getattr(outcome, "plan_reason", None),
            "rewritten_query": getattr(outcome, "rewritten_query", None),
            "plan_points_detail": [
                {
                    "point_id": p.point_id,
                    "text": p.text,
                    "depends_on": list(getattr(p, "depends_on", ()) or ()),
                }
                for p in (getattr(outcome, "points", ()) or ())
            ],
            "plan_queries_detail": [
                {
                    "point_id": q.point_id,
                    "query": q.query,
                    "round": q.round,
                    "reason": getattr(q, "reason", None),
                }
                for q in (getattr(outcome, "queries", ()) or ())
            ],
            "coverage_points": [
                {
                    "point_id": v.point_id,
                    "status": v.status,
                    "evidence_ids": list(getattr(v, "evidence_ids", ()) or ()),
                    "bridge_fact": getattr(v, "extracted_fact", None) or None,
                }
                for v in (getattr(outcome, "coverage", ()) or ())
            ],
            "hops": resolved_hops,
        }

    use_per_task_session = session_factory is not None and (
        (spec.research and research_fn is None)
        or (spec.decompose and decompose_fn is None)
        or (not spec.research and not spec.decompose and retrieve_fn is None)
    )

    if spec.research:
        if research_fn is None:
            if db is None and session_factory is None:
                raise ValueError("必须提供 db 会话或 research_fn 替身")
            from app.services import research_gate
            from app.services.research_limits import DEFAULT_RESEARCH_LIMITS

            async def _default_research(
                *,
                tenant_id: str,
                kb_ids: list[str],
                query: str,
                options: RetrievalOptions,
                index_name: str,
                on_rerank: Callable[[], None] | None = None,
            ) -> Any:
                ensure_query_has_content(query)
                captured_fatal: list[dict[str, Any]] = []
                captured_outcomes: list[Any] = []
                with pinned_eval_index(index_name):
                    if use_per_task_session and session_factory is not None:
                        async with session_factory() as task_db:
                            data = await research_gate.research_retrieve(
                                task_db,
                                tenant_id=tenant_id,
                                kb_ids=kb_ids,
                                query=query,
                                options=options,
                                limits=DEFAULT_RESEARCH_LIMITS,
                                on_rerank=on_rerank,
                                on_fatal_upstream=captured_fatal.append,
                                on_outcome=captured_outcomes.append,
                                write_trace=False,
                            )
                    else:
                        assert db is not None
                        data = await research_gate.research_retrieve(
                            db,
                            tenant_id=tenant_id,
                            kb_ids=kb_ids,
                            query=query,
                            options=options,
                            limits=DEFAULT_RESEARCH_LIMITS,
                            on_rerank=on_rerank,
                            on_fatal_upstream=captured_fatal.append,
                            on_outcome=captured_outcomes.append,
                            write_trace=False,
                        )
                dumped = data.model_dump(mode="json")
                if captured_fatal:
                    dumped.setdefault("metadata", {})["fatal_upstream_error"] = captured_fatal[0]
                if captured_outcomes:
                    dumped["_outcome_trace"] = _build_research_outcome_trace(captured_outcomes[0])
                return dumped

            active_research: ResearchCallable = _default_research
        else:
            active_research = research_fn
    elif spec.decompose:
        if decompose_fn is None:
            if db is None and session_factory is None:
                raise ValueError("必须提供 db 会话或 decompose_fn 替身")
            from app.services import decompose_gate

            async def _default_decompose(
                *,
                tenant_id: str,
                kb_ids: list[str],
                query: str,
                options: RetrievalOptions,
                index_name: str,
                on_rerank: Callable[[], None] | None = None,
            ) -> dict[str, Any]:
                ensure_query_has_content(query)
                with pinned_eval_index(index_name):
                    if use_per_task_session and session_factory is not None:
                        async with session_factory() as task_db:
                            return await decompose_gate.decompose_retrieve(
                                task_db,
                                tenant_id=tenant_id,
                                kb_ids=kb_ids,
                                query=query,
                                options=options,
                                on_rerank=on_rerank,
                                write_trace=False,
                            )
                    assert db is not None
                    return await decompose_gate.decompose_retrieve(
                        db,
                        tenant_id=tenant_id,
                        kb_ids=kb_ids,
                        query=query,
                        options=options,
                        on_rerank=on_rerank,
                        write_trace=False,
                    )

            active_decompose: DecomposeCallable = _default_decompose
        else:
            active_decompose = decompose_fn
    else:
        if retrieve_fn is None:
            if db is None and session_factory is None:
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
                if query_variant == "rewrite":
                    ensure_query_has_content(query)
                with pinned_eval_index(index_name):
                    if use_per_task_session and session_factory is not None:
                        async with session_factory() as task_db:
                            resp = await rag_service.retrieve(
                                task_db,
                                tenant_id=tenant_id,
                                kb_ids=kb_ids,
                                query=query,
                                options=options,
                                query_variant=query_variant,  # type: ignore[arg-type]
                                write_trace=False,
                            )
                            if not options.fold_to_sections and resp.get("retrieved_chunks"):
                                enriched_chunks = await _enrich_non_folded_chunk_meta(
                                    task_db,
                                    tenant_id=tenant_id,
                                    kb_ids=kb_ids,
                                    chunks=resp["retrieved_chunks"],
                                )
                                resp = {**resp, "retrieved_chunks": enriched_chunks}
                            return resp
                    assert db is not None
                    resp = await rag_service.retrieve(
                        db,
                        tenant_id=tenant_id,
                        kb_ids=kb_ids,
                        query=query,
                        options=options,
                        query_variant=query_variant,  # type: ignore[arg-type]
                        write_trace=False,
                    )
                if not options.fold_to_sections and resp.get("retrieved_chunks"):
                    enriched_chunks = await _enrich_non_folded_chunk_meta(
                        db,
                        tenant_id=tenant_id,
                        kb_ids=kb_ids,
                        chunks=resp["retrieved_chunks"],
                    )
                    resp = {**resp, "retrieved_chunks": enriched_chunks}
                return resp

            active_retrieve: RetrieveCallable = _default_retrieve
        else:
            active_retrieve = retrieve_fn

    options = RetrievalOptions(
        mode=spec.mode,
        top_k=resolved_top_k,
        fold_to_sections=spec.fold_to_sections,
        expand_table_rows=spec.expand_table_rows,
        max_unit_chars=MAX_UNIT_CHARS_DEFAULT,
        rerank=spec.rerank,
        decompose_max_sub_queries=DECOMPOSE_MAX_SUB_QUERIES_DEFAULT,
        decompose_per_sub_top_k=DECOMPOSE_PER_SUB_TOP_K_DEFAULT,
    )

    heading_spans_cache: dict[str, dict[str, CharSpan]] = {}
    cases: list[EvalCase] = []
    case_scores: list[CaseScore] = []
    case_records: list[dict[str, Any]] = []
    latencies_ms: list[float] = []
    degraded_count = 0
    error_count = 0
    embedding_calls = 0
    rerank_calls = 0
    llm_calls = 0
    aborted = False
    aborted_reason: str | None = None
    fault_provider: str | None = None
    fault_capability: str | None = None
    fault_upstream_code: str | None = None

    # Stage 7 Research 聚合统计状态
    research_citation_records: list[dict[str, Any]] = []
    research_answerable_count = 0
    research_answer_accepted_count = 0
    research_absent_total = 0
    research_absent_honest = 0
    research_stop_counts: dict[str, int] = {}
    research_searches_samples: list[int] = []
    research_followup_samples: list[int] = []
    research_model_calls_samples: list[int] = []

    from app.core.exceptions import AppError
    from app.eval.scoring import EXCLUDED_QUESTION_TYPES

    total_questions = len(dataset.questions)
    effective_concurrency = max(1, int(concurrency))

    async def _run_single_question(q_idx: int, question: Any) -> dict[str, Any]:
        question_rerank_calls = 0

        def _on_rerank() -> None:
            nonlocal question_rerank_calls
            question_rerank_calls += 1

        t0 = time.perf_counter()
        case_error: str | None = None
        case_error_code: int | None = None
        intent_gate_blocked = False
        fatal_app_exc: tuple[AppError, UpstreamErrorInfo] | None = None
        resp: dict[str, Any]
        try:
            if spec.research:
                raw_research = await active_research(
                    tenant_id=scope.tenant_id,
                    kb_ids=[scope.kb_id],
                    query=question.query,
                    options=options,
                    index_name=scope.index_name,
                    on_rerank=_on_rerank,
                )
                resp = _normalize_research_response(raw_research)
            elif spec.decompose:
                resp = await active_decompose(
                    tenant_id=scope.tenant_id,
                    kb_ids=[scope.kb_id],
                    query=question.query,
                    options=options,
                    index_name=scope.index_name,
                    on_rerank=_on_rerank,
                )
            else:
                resp = await active_retrieve(
                    tenant_id=scope.tenant_id,
                    kb_ids=[scope.kb_id],
                    query=question.query,
                    options=options,
                    query_variant=spec.query_variant,
                    index_name=scope.index_name,
                )
        except AppError as exc:
            case_error_code = int(exc.code)
            upstream = extract_upstream_error(exc)
            if upstream is not None and is_fatal_upstream_error(upstream):
                fatal_app_exc = (exc, upstream)
                resp = {"retrieved_chunks": [], "metadata": {"retrieval": {"degraded": False}}}
            else:
                if case_error_code == INTENT_GATE_ERROR_CODE and question.type == "no_content":
                    intent_gate_blocked = True
                else:
                    case_error = f"{exc.code}: {exc.msg}"
                resp = {"retrieved_chunks": [], "metadata": {"retrieval": {"degraded": False}}}
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        return {
            "q_idx": q_idx,
            "question": question,
            "resp": resp,
            "elapsed_ms": elapsed_ms,
            "case_error": case_error,
            "case_error_code": case_error_code,
            "intent_gate_blocked": intent_gate_blocked,
            "fatal_app_exc": fatal_app_exc,
            "question_rerank_calls": question_rerank_calls,
        }

    raw_outcomes: list[dict[str, Any] | None] = []
    if effective_concurrency <= 1:
        for q_idx, question in enumerate(dataset.questions, start=1):
            item = await _run_single_question(q_idx, question)
            raw_outcomes.append(item)
            if item["fatal_app_exc"] is not None:
                break
            rmeta = (item["resp"].get("metadata") or {}).get("retrieval") or {}
            dfatal = extract_upstream_error(rmeta.get("fatal_upstream_error"))
            if dfatal is not None and is_fatal_upstream_error(dfatal):
                break
            if on_progress is not None:
                maybe_awaitable = on_progress(q_idx, total_questions)
                if inspect.isawaitable(maybe_awaitable):
                    await maybe_awaitable
    else:
        sem = asyncio.Semaphore(effective_concurrency)
        abort_event = asyncio.Event()
        progress_lock = asyncio.Lock()
        completed_so_far = 0

        async def _worker(q_idx: int, question: Any) -> dict[str, Any] | None:
            nonlocal completed_so_far
            async with sem:
                if abort_event.is_set():
                    return None
                item = await _run_single_question(q_idx, question)
                if item["fatal_app_exc"] is not None:
                    abort_event.set()
                    return item
                rmeta = (item["resp"].get("metadata") or {}).get("retrieval") or {}
                dfatal = extract_upstream_error(rmeta.get("fatal_upstream_error"))
                if dfatal is not None and is_fatal_upstream_error(dfatal):
                    abort_event.set()
                    return item
            if on_progress is not None:
                async with progress_lock:
                    completed_so_far += 1
                    maybe_awaitable = on_progress(completed_so_far, total_questions)
                    if inspect.isawaitable(maybe_awaitable):
                        await maybe_awaitable
            return item

        raw_outcomes = list(
            await asyncio.gather(
                *(_worker(q_idx, q) for q_idx, q in enumerate(dataset.questions, start=1))
            )
        )

    for outcome_item in raw_outcomes:
        if outcome_item is None:
            continue
        q_idx = outcome_item["q_idx"]
        question = outcome_item["question"]
        resp = outcome_item["resp"]
        elapsed_ms = outcome_item["elapsed_ms"]
        case_error = outcome_item["case_error"]
        case_error_code = outcome_item["case_error_code"]
        intent_gate_blocked = outcome_item["intent_gate_blocked"]
        fatal_app_exc = outcome_item["fatal_app_exc"]
        question_rerank_calls = outcome_item["question_rerank_calls"]

        if fatal_app_exc is not None:
            exc, upstream = fatal_app_exc
            latencies_ms.append(elapsed_ms)
            error_count += 1
            if upstream.capability == CAPABILITY_LLM:
                llm_calls += 1
            elif upstream.capability == CAPABILITY_EMBEDDING:
                embedding_calls += 1
            elif upstream.capability == CAPABILITY_RERANK:
                rerank_calls += 1
            aborted = True
            aborted_reason = _format_abort_reason(upstream)
            fault_provider = upstream.provider
            fault_capability = upstream.capability
            fault_upstream_code = upstream.upstream_code
            logger.warning(
                "eval stage aborted by fatal upstream error",
                stage=spec.stage,
                dataset_id=dataset_id,
                completed_questions=len(cases),
                total_questions=total_questions,
                aborted_reason=aborted_reason,
                **upstream.log_fields(),
            )
            case_records.append(
                {
                    "id": question.id,
                    "type": question.type,
                    "slice": question.slice,
                    "latency_ms": round(elapsed_ms, 2),
                    "degraded": False,
                    "error": f"{exc.code}: {exc.msg}",
                    "error_code": case_error_code,
                    "intent_gate_blocked": False,
                    "aborted": True,
                    "upstream": upstream.to_dict(),
                    "returned": [],
                }
            )
            break

        if case_error is not None:
            error_count += 1
        latencies_ms.append(elapsed_ms)

        retrieval_meta = (resp.get("metadata") or {}).get("retrieval") or {}
        is_degraded = bool(retrieval_meta.get("degraded"))
        if is_degraded:
            degraded_count += 1

        # 优雅降级链路（混合模式 Embedding 或 Rerank 命中 DashScope 401/402/403 致命错）不会抛异常，
        # 而是将脱敏归因附在 metadata.retrieval.fatal_upstream_error；评测侧必须同等触发熔断，
        # 避免跨 137 题静默空跑出失真分数。
        degraded_fatal = extract_upstream_error(retrieval_meta.get("fatal_upstream_error"))
        if degraded_fatal is not None and is_fatal_upstream_error(degraded_fatal):
            error_count += 1
            if degraded_fatal.capability == CAPABILITY_LLM:
                llm_calls += 1
            elif degraded_fatal.capability == CAPABILITY_EMBEDDING:
                embedding_calls += 1
            elif degraded_fatal.capability == CAPABILITY_RERANK:
                rerank_calls += 1
            aborted = True
            aborted_reason = _format_abort_reason(degraded_fatal)
            fault_provider = degraded_fatal.provider
            fault_capability = degraded_fatal.capability
            fault_upstream_code = degraded_fatal.upstream_code
            logger.warning(
                "eval stage aborted by fatal upstream error",
                stage=spec.stage,
                dataset_id=dataset_id,
                completed_questions=len(cases),
                total_questions=total_questions,
                aborted_reason=aborted_reason,
                **degraded_fatal.log_fields(),
            )
            case_records.append(
                {
                    "id": question.id,
                    "type": question.type,
                    "slice": question.slice,
                    "latency_ms": round(elapsed_ms, 2),
                    "degraded": is_degraded,
                    "error": aborted_reason,
                    "error_code": case_error_code,
                    "intent_gate_blocked": False,
                    "aborted": True,
                    "upstream": degraded_fatal.to_dict(),
                    "returned": [],
                }
            )
            break

        pre_llm_gate_blocked = case_error_code == INTENT_GATE_ERROR_CODE and has_no_content(
            question.query
        )
        research_case_snapshot: dict[str, Any] | None = None
        if spec.research:
            is_answerable = question.type not in EXCLUDED_QUESTION_TYPES and bool(question.relevant)
            if is_answerable:
                research_answerable_count += 1

            if case_error_code is None:
                res_meta = resp.get("research_metadata") or {}
                res_rounds = resp.get("rounds") or {}
                res_coverage = resp.get("coverage") or {}
                res_materials = resp.get("materials") or []
                res_citations = resp.get("citations") or []
                res_answer = resp.get("answer")
                res_gaps = list(res_coverage.get("gaps") or ())
                res_evidence_state = str(res_meta.get("evidence_state") or "missing")
                res_stop_reason = str(res_meta.get("stop_reason") or "")
                res_searches = max(0, int(res_rounds.get("searches") or 0))
                res_followup = max(0, int(res_rounds.get("followup") or 0))
                res_model_calls = max(0, int(res_meta.get("model_calls") or 0))

                embedding_calls += res_searches
                raw_rr_calls = res_meta.get("rerank_calls")
                if isinstance(raw_rr_calls, int) and not isinstance(raw_rr_calls, bool):
                    rerank_calls += max(0, raw_rr_calls)
                else:
                    rerank_calls += question_rerank_calls
                llm_calls += res_model_calls

                if res_stop_reason:
                    research_stop_counts[res_stop_reason] = (
                        research_stop_counts.get(res_stop_reason, 0) + 1
                    )
                research_searches_samples.append(res_searches)
                research_followup_samples.append(res_followup)
                research_model_calls_samples.append(res_model_calls)

                if is_answerable and res_answer is not None:
                    research_answer_accepted_count += 1

                if question.type in ("absent", "false_premise"):
                    research_absent_total += 1
                    if bool(res_gaps) or (res_answer is None) or (res_evidence_state != "complete"):
                        research_absent_honest += 1

                research_citation_records.extend(
                    _extract_research_citation_records(
                        question_id=question.id,
                        citations=res_citations,
                        materials=res_materials,
                        corpus=corpus,
                        doc_id_to_stem=prepared.doc_id_to_stem,
                    )
                )
                raw_plan_val = resp.get("plan")
                raw_plan: Mapping[str, Any] = (
                    raw_plan_val if isinstance(raw_plan_val, Mapping) else {}
                )
                plan_points = [
                    str(p.get("text") or p.get("point") or "")
                    for p in (raw_plan.get("points") or [])
                    if isinstance(p, Mapping) and (p.get("text") or p.get("point"))
                ]
                plan_queries = [
                    str(q.get("query") or q) for q in (raw_plan.get("queries") or []) if q
                ]
                raw_ot = resp.get("_outcome_trace")
                ot: Mapping[str, Any] = raw_ot if isinstance(raw_ot, Mapping) else {}
                # 补齐 hop chunks 的语料起止偏移（兼容折叠后无 char_start 的节，借助 heading_spans_cache）
                enriched_hops: list[dict[str, Any]] = []
                for hop in ot.get("hops") or []:
                    if not isinstance(hop, Mapping):
                        continue
                    h_copy = copy.deepcopy(dict(hop))
                    if isinstance(h_copy.get("queries"), list):
                        for hq in h_copy["queries"]:
                            if not isinstance(hq, dict) or not isinstance(hq.get("chunks"), list):
                                continue
                            for hc in hq["chunks"]:
                                if not isinstance(hc, dict):
                                    continue
                                doc_stem = str(hc.get("document") or "")
                                if (
                                    (hc.get("start") is None or hc.get("end") is None)
                                    and doc_stem in corpus
                                    and hc.get("heading_path")
                                ):
                                    hspans = heading_spans_cache.setdefault(
                                        doc_stem, derive_heading_spans(corpus[doc_stem])
                                    )
                                    sp = hspans.get(str(hc["heading_path"]))
                                    if sp is not None:
                                        hc["start"] = sp.start
                                        hc["end"] = sp.end
                    enriched_hops.append(h_copy)

                research_case_snapshot = {
                    "route": ot.get("route"),
                    "plan_reason": ot.get("plan_reason"),
                    "rewritten_query": ot.get("rewritten_query"),
                    "stop_reason": res_stop_reason or None,
                    "evidence_state": res_evidence_state,
                    "answered": res_answer is not None,
                    "answer": str(res_answer) if res_answer is not None else None,
                    "citations_count": len(res_citations),
                    "citations": list(res_citations),
                    "plan_points": plan_points,
                    "plan_points_detail": list(ot.get("plan_points_detail") or []),
                    "plan_queries": plan_queries,
                    "plan_queries_detail": list(ot.get("plan_queries_detail") or []),
                    "coverage_points": list(ot.get("coverage_points") or []),
                    "hops": enriched_hops,
                    "gaps": res_gaps,
                    "searches": res_searches,
                    "followup_rounds": res_followup,
                    "model_calls": res_model_calls,
                }
            else:
                if not pre_llm_gate_blocked:
                    llm_calls += 1
                    rerank_calls += question_rerank_calls
        elif spec.decompose:
            if case_error_code is None:
                decomp_meta = retrieval_meta.get("decomposition") or {}
                is_direct_rewritten = (
                    isinstance(decomp_meta, Mapping)
                    and decomp_meta.get("action") == "direct"
                    and isinstance(decomp_meta.get("rewritten_query"), str)
                    and bool(decomp_meta["rewritten_query"].strip())
                )
                if is_direct_rewritten:
                    embedding_calls += 2
                else:
                    sub_queries: Any = (
                        decomp_meta.get("queries") if isinstance(decomp_meta, Mapping) else None
                    )
                    sub_count = (
                        len(sub_queries)
                        if isinstance(sub_queries, Sequence)
                        and not isinstance(sub_queries, (str, bytes))
                        else 1
                    )
                    embedding_calls += max(1, sub_count)

                rerank_meta = retrieval_meta.get("rerank")
                if isinstance(rerank_meta, Mapping):
                    raw_calls = rerank_meta.get("calls")
                    if isinstance(raw_calls, int) and not isinstance(raw_calls, bool):
                        rerank_calls += max(0, raw_calls)
                    else:
                        rerank_calls += question_rerank_calls
                else:
                    rerank_calls += question_rerank_calls
            if not pre_llm_gate_blocked:
                llm_calls += 1
        else:
            if case_error_code is None:
                q_opt = retrieval_meta.get("query_optimization")
                if isinstance(q_opt, Mapping) and isinstance(q_opt.get("recall_queries"), Sequence):
                    embedding_calls += max(1, len(q_opt["recall_queries"]))
                elif spec.query_variant == "rewrite":
                    embedding_calls += 2
                else:
                    embedding_calls += 1

                rerank_meta = retrieval_meta.get("rerank")
                if isinstance(rerank_meta, Mapping):
                    raw_calls = rerank_meta.get("calls")
                    if isinstance(raw_calls, int) and not isinstance(raw_calls, bool):
                        rerank_calls += max(0, raw_calls)
                    elif rerank_meta.get("applied", True):
                        rerank_calls += 1
                elif spec.rerank and not is_degraded:
                    rerank_calls += 1

            if spec.query_variant == "rewrite" and not pre_llm_gate_blocked:
                llm_calls += 1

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
            slice=question.slice,
            error_code=case_error_code,
        )
        cases.append(eval_case)
        c_score = score_case(eval_case, k=resolved_top_k, min_overlap=min_overlap)
        case_scores.append(c_score)
        case_record: dict[str, Any] = {
            **asdict(c_score),
            "latency_ms": round(elapsed_ms, 2),
            "degraded": is_degraded,
            "error": case_error,
            "error_code": case_error_code,
            "intent_gate_blocked": intent_gate_blocked,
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
        q_opt_meta = retrieval_meta.get("query_optimization")
        if isinstance(q_opt_meta, Mapping):
            case_record["query_optimization"] = copy.deepcopy(dict(q_opt_meta))
        decomp_meta_raw = retrieval_meta.get("decomposition")
        if isinstance(decomp_meta_raw, Mapping):
            decomp_record = copy.deepcopy(dict(decomp_meta_raw))
            raw_sub_results = resp.get("sub_results")
            if isinstance(raw_sub_results, list) and raw_sub_results:
                sub_results_saved: list[dict[str, Any]] = []
                for sr in raw_sub_results:
                    if not isinstance(sr, Mapping):
                        continue
                    sr_raw_chunks = sr.get("chunks") or []
                    sr_converted = convert_retrieved_chunks(
                        sr_raw_chunks,
                        corpus=corpus,
                        doc_id_to_stem=prepared.doc_id_to_stem,
                        heading_spans_cache=heading_spans_cache,
                    )
                    sr_chunk_dicts: list[dict[str, Any]] = []
                    for ci, ch in enumerate(sr_converted):
                        raw_src = sr_raw_chunks[ci] if ci < len(sr_raw_chunks) else {}
                        raw_score = (
                            raw_src.get("rerank_score")
                            if isinstance(raw_src, Mapping)
                            and raw_src.get("rerank_score") is not None
                            else (raw_src.get("score") if isinstance(raw_src, Mapping) else None)
                        )
                        sr_chunk_dicts.append(
                            {
                                "rank": ci + 1,
                                "chunk_id": ch.chunk_id,
                                "document": ch.document,
                                "chunk_type": ch.chunk_type,
                                "start": ch.start,
                                "end": ch.end,
                                "heading_path": ch.heading_path,
                                "score": (
                                    round(float(raw_score), 4)
                                    if isinstance(raw_score, (int, float))
                                    else None
                                ),
                            }
                        )
                    sub_results_saved.append(
                        {
                            "sub_query": str(sr.get("sub_query") or ""),
                            "degraded_reason": sr.get("degraded_reason"),
                            "chunks": sr_chunk_dicts,
                        }
                    )
                decomp_record["sub_results"] = sub_results_saved
            case_record["decomposition"] = decomp_record
        if research_case_snapshot is not None:
            case_record["research"] = research_case_snapshot
        case_records.append(case_record)

    summary = score_cases(cases, k=resolved_top_k, min_overlap=min_overlap)
    delivered_summary: ScoreSummary | None = None
    delivered_metrics: dict[str, Any] | None = None
    if spec.decompose or spec.research:
        delivered_summary, delivered_metrics = score_cases_delivered(
            cases, min_k=resolved_top_k, min_overlap=min_overlap
        )
        case_by_id = {c.id: c for c in cases}
        main_top_k_chunks = [
            cs.cp_denominator
            for cs in case_scores
            if cs.type not in EXCLUDED_QUESTION_TYPES and case_by_id[cs.id].relevant
        ]
        delivered_metrics["avg_top_k_chunks"] = (
            (sum(main_top_k_chunks) / len(main_top_k_chunks)) if main_top_k_chunks else None
        )

    research_metrics: dict[str, Any] | None = None
    if spec.research:
        from app.eval.suite_r import evaluate_citation_traceability

        trace_summary = evaluate_citation_traceability(research_citation_records, corpus)
        n_exec = len(research_searches_samples)
        research_metrics = {
            "citation_traceability_rate": trace_summary.traceability_rate,
            "total_citations": trace_summary.total_citations,
            "traceable_citations": trace_summary.traceable_citations,
            "answer_accepted_rate": _rate_or_none(
                research_answer_accepted_count, research_answerable_count
            ),
            "answer_accepted_count": research_answer_accepted_count,
            "answerable_count": research_answerable_count,
            "absent_gap_honesty_rate": _rate_or_none(research_absent_honest, research_absent_total),
            "absent_gap_honest_count": research_absent_honest,
            "absent_gap_total": research_absent_total,
            "stop_reason_counts": dict(sorted(research_stop_counts.items())),
            "avg_searches": round(sum(research_searches_samples) / n_exec, 4) if n_exec else None,
            "avg_followup_rounds": (
                round(sum(research_followup_samples) / n_exec, 4) if n_exec else None
            ),
            "avg_model_calls": (
                round(sum(research_model_calls_samples) / n_exec, 4) if n_exec else None
            ),
        }

    total_q = len(dataset.questions)
    estimated_cost = round(estimate_cost_from_calls(embedding_calls, rerank_calls, llm_calls), 6)
    operational: dict[str, Any] = {
        "p50_ms": _percentile(latencies_ms, 0.50),
        "p95_ms": _percentile(latencies_ms, 0.95),
        "avg_ms": (sum(latencies_ms) / len(latencies_ms)) if latencies_ms else None,
        "degraded_count": degraded_count,
        "degraded_rate": (degraded_count / total_q) if total_q else 0.0,
        "error_count": error_count,
        "aborted": aborted,
        "aborted_reason": aborted_reason,
        "fault_provider": fault_provider,
        "fault_capability": fault_capability,
        "upstream_code": fault_upstream_code,
        "intent_gate_report": summary.intent_gate_report,
        "model_calls": {
            "embedding": embedding_calls,
            "rerank": rerank_calls,
            "llm": llm_calls,
        },
        "estimated_cost_usd": estimated_cost,
    }
    if research_metrics is not None:
        operational["research_metrics"] = research_metrics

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
        "decompose": spec.decompose,
        "research": spec.research,
        "reused_index": prepared.reused,
        "indexed_docs": prepared.indexed_docs,
        "embedding_model": settings.EMBEDDING_MODEL,
        "embedding_provider": settings.EMBEDDING_PROVIDER,
        "comparability": {
            "dataset_id": dataset_id,
            "corpus_hash": corpus_hash,
            "k": resolved_top_k,
            "min_overlap": min_overlap,
            "split_strategy": spec.split_strategy,
            "chunk_size": spec.chunk_size,
            "chunk_overlap": spec.chunk_overlap,
        },
    }

    if output_dir is not None:
        results_payload: dict[str, Any] = {
            "stage": spec.stage,
            "dataset_id": dataset_id,
            "summary": summary.to_dict(),
            "operational": operational,
            "cases": case_records,
        }
        if aborted:
            results_payload["aborted"] = aborted
            results_payload["aborted_reason"] = aborted_reason
            results_payload["fault_provider"] = fault_provider
            results_payload["fault_capability"] = fault_capability
            results_payload["upstream_code"] = fault_upstream_code
        if delivered_summary is not None:
            results_payload["delivered_summary"] = delivered_summary.to_dict()
        if delivered_metrics is not None:
            results_payload["delivered_metrics"] = delivered_metrics
        if research_metrics is not None:
            results_payload["research_metrics"] = research_metrics
        report_md = render_stage_report(
            spec=spec,
            dataset_id=dataset_id,
            summary=summary,
            operational=operational,
            environment=environment,
            delivered_summary=delivered_summary,
            delivered_metrics=delivered_metrics,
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
        delivered_summary=delivered_summary,
        delivered_metrics=delivered_metrics,
        research_metrics=research_metrics,
        case_records=tuple(case_records),
    )
