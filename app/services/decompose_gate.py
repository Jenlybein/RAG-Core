"""问题分解后检索的**组合根**（`/rag/decompose`，#246 重构）。

独立于受控 Research：调用极简分解器 ``app.services.query.decompose.plan_decompose`` 判定
``direct``（单问题直查快路径）或 ``decompose``（多子查询并行执行），交付双视图结构
``DecomposeData``：

* ``action == "direct"``：仅执行 1 次检索内核（``top_k = options.top_k``），``sub_results`` 含 1 项，
  ``retrieved_chunks`` 与其一致；当规划器未产出 ``rewritten_query`` 时零冗余召回与重排，当产出
  去噪 ``rewritten_query`` 时复用单通道池内 RRF 与双路并行重排 ``max`` 取优（含单路存活兜底，
  #250），``metadata.retrieval.decomposition`` 如实记录 ``rewritten_query``；
* ``action == "decompose"``：``N`` 条子查询并行执行（每条 ``top_k = options.decompose_per_sub_top_k``），
  通过共享 ``asyncio.Lock`` 串行化共享 ``AsyncSession`` 的数据库读调用（Embedding / ES / Rerank
  全程并行且 PG 回表零并发竞争），再按 ``(section_id, section_part)`` 轮转去重并在每轮内按
  「跨流共识度 + 置信分」排序合成 ``retrieved_chunks``（上限 ``N * options.decompose_per_sub_top_k``，
  保留 ``matched_queries``，``sub_results`` 组内原序不变）。

外层仍严格遵循「一次调用只做一次」纪律：可见性校验、配额记账、归属索引写入与观测提交各一次；
离线评测可传入 ``write_trace=False`` 跳过归属索引与观测旁路写入。
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from typing import Any, cast

import structlog
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.observability import emit_retrieval_trace_off_loop
from app.observability.stage_timing import STAGE_QUERY_OPTIMIZATION, StageTimer
from app.services.decompose import merge_sub_query_results
from app.services.knowledge_base_access import ensure_visible
from app.services.query.context import format_kb_context
from app.services.query.decompose import (
    ACTION_DECOMPOSE,
    ACTION_DIRECT,
    LLMFactory,
    plan_decompose,
)
from app.services.research_gate import build_kernel_search
from app.services.retrieval_options import RetrievalOptions, tenant_policy_echo
from app.services.retrieval_trace import (
    delivered_generations,
    missing_generation_count,
    record_retrieval_trace,
)
from app.services.trace_identity import (
    delivered_chunk_ids,
    delivered_doc_versions,
    tenant_fingerprint,
    trace_id_for,
)
from app.services.usage_meter import current_key_id, current_meter_counts
from app.utils.id_generator import new_retrieval_log_id

logger = structlog.get_logger(__name__)


class _LockedAsyncSession:
    """串行化共享 ``AsyncSession`` 的并发读调用，避免 ``asyncio.gather`` 触发连接竞争。

    仅锁住 ``execute`` / ``scalar`` / ``scalars`` / ``get`` 四个异步数据库读方法，
    让 Embedding、Elasticsearch 与 Rerank 网络 I/O 完全在锁外并行执行，同时保留调用方
    原有事务与测试替身会话的兼容性。

    当底层会话处于真实事务且支持 ``begin_nested()``（PostgreSQL SAVEPOINT）时，每次受保护的
    数据库调用包裹在独立 savepoint 内，防止单条子查询的 SQL 错误将共享事务置入中止态
    （``InFailedSQLTransactionError``）而污染同批兄弟子查询。
    """

    def __init__(self, session: AsyncSession, lock: asyncio.Lock) -> None:
        self._session = session
        self._lock = lock

    def _supports_savepoint(self) -> bool:
        return callable(getattr(self._session, "begin_nested", None))

    async def _run_guarded(self, method_name: str, *args: Any, **kwargs: Any) -> Any:
        async with self._lock:
            method = getattr(self._session, method_name)
            if self._supports_savepoint():
                async with self._session.begin_nested():
                    return await method(*args, **kwargs)
            return await method(*args, **kwargs)

    async def execute(self, *args: Any, **kwargs: Any) -> Any:
        return await self._run_guarded("execute", *args, **kwargs)

    async def scalar(self, *args: Any, **kwargs: Any) -> Any:
        return await self._run_guarded("scalar", *args, **kwargs)

    async def scalars(self, *args: Any, **kwargs: Any) -> Any:
        return await self._run_guarded("scalars", *args, **kwargs)

    async def get(self, *args: Any, **kwargs: Any) -> Any:
        return await self._run_guarded("get", *args, **kwargs)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._session, name)


async def decompose_retrieve(
    db: AsyncSession,
    *,
    tenant_id: str,
    kb_ids: list[str],
    query: str,
    options: RetrievalOptions,
    llm_factory: LLMFactory | None = None,
    on_rerank: Callable[[], None] | None = None,
    write_trace: bool = True,
    kb_context: str | None = None,
) -> dict[str, Any]:
    """跑一次「独立规划 → direct 快路径或 N 路并行内核 → 双视图组装」，返回 ``DecomposeData`` 形状字典。

    * 意图为 ``no_content`` → ``20033``，零下游调用；
    * 规划阶段模型超时 / 抛错 / 非法结构 → 整单 ``50003``；
    * ``on_rerank``：子检索每真跑一次重排报一次，外层据此按实际发生记 rerank 账（ADR-0032）；
    * ``write_trace=False``：跳过归属索引写入与观测旁路提交（供离线评测使用）。
    """

    timer = StageTimer()
    started_at = time.perf_counter()
    log_id = new_retrieval_log_id()
    trace_id = trace_id_for(log_id)

    visible_kbs = [await ensure_visible(db, tenant_id=tenant_id, kb_id=kb_id) for kb_id in kb_ids]
    resolved_kb_context = (
        kb_context.strip() or None
        if kb_context is not None
        else format_kb_context(visible_kbs)
    )

    # ① 独立极简分解规划（与 ResearchPlan 彻底解耦）。
    with timer.measure(STAGE_QUERY_OPTIMIZATION):
        planned = await plan_decompose(
            query=query,
            max_sub_queries=options.decompose_max_sub_queries,
            kb_context=resolved_kb_context,
            llm_factory=llm_factory,
        )

    rerank_count = 0

    def _count_rerank() -> None:
        nonlocal rerank_count
        rerank_count += 1
        if on_rerank is not None:
            on_rerank()

    action = planned.action

    # ② 内核执行：direct 单次直查（top_k=options.top_k）vs decompose N 路并行（top_k=decompose_per_sub_top_k）。
    sub_results: list[dict[str, Any]] = []
    executed_queries: list[str]

    if action == ACTION_DIRECT:
        executed_queries = [query]
        sub_degraded: list[str] = []
        direct_queries: tuple[str, ...] | None = (
            (query, planned.rewritten_query) if planned.rewritten_query is not None else None
        )
        # 双句并发向量召回会同时执行两条 PG 读查询，借同一会话锁消除连接竞争，
        # 同时保持 Embedding / ES / 双路重排全程并发。
        direct_db = (
            cast(AsyncSession, _LockedAsyncSession(db, asyncio.Lock()))
            if direct_queries is not None
            else db
        )
        search = build_kernel_search(
            direct_db,
            tenant_id=tenant_id,
            kb_ids=kb_ids,
            options=options,
            on_degraded=sub_degraded.append,
            on_rerank=_count_rerank,
            stage_timer=timer,
            recall_queries=direct_queries,
            rerank_queries=direct_queries,
        )
        chunks = [dict(row) for row in await search(query)]
        sub_reason = sub_degraded[0] if sub_degraded else None
        sub_results = [
            {
                "sub_query": query,
                "chunks": chunks,
                "degraded_reason": sub_reason,
            }
        ]
        merged: list[dict[str, Any]] = [dict(row) for row in chunks]
    else:
        executed_queries = list(planned.sub_queries)
        per_sub_display_k = options.decompose_per_sub_top_k
        # 内部按 max(per_sub_top_k, options.top_k) 拉取候选（零额外 Embedding/ES/Rerank 调用），
        # sub_results 仍严格按 per_sub_top_k 截取；仅当主池去重后仍不足 options.top_k（重叠欠发）时，
        # 用尾部已重排候选按轮次补齐至 min(options.top_k, N * per_sub_top_k)。
        internal_sub_top_k = max(per_sub_display_k, options.top_k)
        sub_options = replace(options, top_k=internal_sub_top_k)
        # 共享异步会话加锁：仅串行化 PG 读查询，Embedding / ES / Rerank 全程并发。
        locked_db = cast(AsyncSession, _LockedAsyncSession(db, asyncio.Lock()))

        async def _run_sub_query(sub_query: str) -> tuple[str, list[dict[str, Any]], str | None]:
            local_degraded: list[str] = []
            sub_search = build_kernel_search(
                locked_db,
                tenant_id=tenant_id,
                kb_ids=kb_ids,
                options=sub_options,
                on_degraded=local_degraded.append,
                on_rerank=_count_rerank,
                stage_timer=timer,
            )
            sub_rows = [dict(row) for row in await sub_search(sub_query)]
            return sub_query, sub_rows, (local_degraded[0] if local_degraded else None)

        sub_outcomes: list[tuple[str, list[dict[str, Any]], str | None]] = list(
            await asyncio.gather(*(_run_sub_query(sq) for sq in executed_queries))
        )

        rows_for_merge: list[tuple[str, Sequence[Mapping[str, Any]]]] = []
        backfill_for_merge: list[tuple[str, Sequence[Mapping[str, Any]]]] = []
        for sub_query, sub_rows, sub_reason in sub_outcomes:
            primary_rows = sub_rows[:per_sub_display_k]
            overflow_rows = sub_rows[per_sub_display_k:]
            sub_results.append(
                {
                    "sub_query": sub_query,
                    "chunks": primary_rows,
                    "degraded_reason": sub_reason,
                }
            )
            rows_for_merge.append((sub_query, primary_rows))
            backfill_for_merge.append((sub_query, overflow_rows))

        max_total_chunks = len(executed_queries) * per_sub_display_k
        min_fill_k = min(options.top_k, max_total_chunks)
        merged = merge_sub_query_results(
            rows_for_merge,
            top_k=max_total_chunks,
            backfill_results=backfill_for_merge,
            min_fill_k=min_fill_k,
        )

    # 顶层降级原因按子查询顺序取首个非空项（确定性，不随并发完成顺序抖动）。
    degraded_reason = next(
        (item["degraded_reason"] for item in sub_results if item["degraded_reason"] is not None),
        None,
    )

    from app.services.rag_service import _empty_reason

    empty_reason = await _empty_reason(db, tenant_id=tenant_id, kb_ids=kb_ids, chunks=merged)

    decomposition_meta: dict[str, object] = {
        "action": action,
        "queries": executed_queries,
    }
    if planned.rewritten_query is not None:
        decomposition_meta["rewritten_query"] = planned.rewritten_query

    retrieval_meta: dict[str, object] = {
        "mode": options.mode,
        "degraded": degraded_reason is not None,
        "degraded_reason": degraded_reason,
        "empty_reason": empty_reason,
        "rerank": {
            "applied": rerank_count > 0,
            "calls": rerank_count,
            "per_sub_query": True,
        },
        "decomposition": decomposition_meta,
    }

    # ③ 观测与归属索引：仅在 write_trace=True 时写入（离线评测传 write_trace=False）。
    if write_trace:
        await emit_retrieval_trace_off_loop(
            trace_id=trace_id,
            spans=timer.spans(),
            query=query,
            attributes={
                "mode": options.mode,
                "top_k": options.top_k,
                "decompose_action": action,
                "decompose_queries": len(executed_queries),
                "degraded_reason": degraded_reason,
                "empty_reason": empty_reason,
                "tenant": tenant_fingerprint(tenant_id),
            },
        )
        tally = current_meter_counts()
        if tally is not None:
            meter_r, meter_rr, meter_llm = tally
        else:
            meter_r, meter_rr, meter_llm = len(sub_results), rerank_count, 1

        generations = await delivered_generations(db, merged, tenant_id=tenant_id)
        effective_top_k = (
            len(executed_queries) * options.decompose_per_sub_top_k
            if action == ACTION_DECOMPOSE
            else options.top_k
        )
        missing_generation_documents = await missing_generation_count(
            db,
            tenant_id=tenant_id,
            kb_ids=kb_ids,
            delivered_count=len(merged),
            top_k=effective_top_k,
            empty_reason=empty_reason,
        )
        await record_retrieval_trace(
            log_id=log_id,
            trace_id=trace_id,
            tenant_id=tenant_id,
            key_id=current_key_id(),
            endpoint="decompose",
            code=0,
            meter_r=meter_r,
            meter_rr=meter_rr,
            meter_llm=meter_llm,
            kb_ids=list(kb_ids),
            index_generations=generations,
            doc_versions=delivered_doc_versions(merged),
            chunk_ids=delivered_chunk_ids(merged),
            missing_generation_documents=missing_generation_documents,
            top_k=options.top_k,
            latency_ms=int((time.perf_counter() - started_at) * 1000),
            degraded_reason=degraded_reason,
            empty_reason=empty_reason,
        )

    metadata: dict[str, object] = {
        "mode": options.mode,
        "top_k": options.top_k,
        "decompose_max_sub_queries": options.decompose_max_sub_queries,
        "decompose_per_sub_top_k": options.decompose_per_sub_top_k,
        "vector_store": settings.VECTOR_STORE,
        "retrieval": retrieval_meta,
    }
    echo = tenant_policy_echo(options, kb_count=len(kb_ids))
    if echo is not None:
        metadata["tenant_policy"] = echo
    metadata["trace_id"] = trace_id

    return {
        "query": query,
        "kb_ids": list(kb_ids),
        "action": action,
        "sub_results": sub_results,
        "retrieved_chunks": merged,
        "metadata": metadata,
    }


__all__ = ["LLMFactory", "decompose_retrieve"]
